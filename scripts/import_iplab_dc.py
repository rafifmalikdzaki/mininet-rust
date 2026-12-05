"""Adapt the reviewed BGP data-center topology and seed set at the pinned IPLab revision."""

from copy import deepcopy
import hashlib
import ipaddress
import json
from pathlib import Path
import re


DEFINITION = "81f84ac79935d88ebc18bf8ce6f67f1b2d278032211d3bf57a872a563303e942"
SEEDS = {
    "isp1": "ccb176eb0b33ee651726e5fea9463f2e640f58e3295a021631f369e2d4325af1",
    "isp2": "b429ef8d9ddb65a0ad2d740b489826d0c6bf7b18d85319a7bbf2888dffc23f16",
    "rl1": "79ca54865b74097c220ff0162f8341cb705a6913af0fb8151e31c7d267a598b3",
    "rl2": "012624106f913e801160b0719e82890874ba2b3f1fc828ada7d1ad0f001c16ce",
    "rl3": "6f81b12fdeb6825f7d46c9200270e3afd1c1c39fb372d0db71a6d562d3cb8a3b",
    "rs1": "feece0dc5b5de564455b18a0f256ee5ea20dd09567f44eeac88e5b1173b88f71",
    "rs2": "21e98ad6eaafe9f2cd15654d319d6a4495d46bae232af2cd58ea9d07881c672a",
}


def partition_seed(text):
    """Place integrated config in its owner: namespace, zebra or bgpd."""
    bgp, kernel, zebra = [], [], []
    section = None
    relax_first_as = False
    for line in text.splitlines():
        words = line.split()
        if not words or words[0] == "!":
            continue
        if words[:2] == ["router", "bgp"]:
            relax_first_as = False
            bgp.append(line)
        elif words == ["no", "bgp", "enforce-first-as"]:
            # FRR 8.4 exposes this control per peer, rather than per BGP instance.
            relax_first_as = True
        elif relax_first_as and words[0] == "neighbor" and words[2] == "remote-as":
            bgp.extend([line, f" no neighbor {ipaddress.IPv4Address(words[1])} enforce-first-as"])
        elif words == ["no", "ipv6", "forwarding"]:
            kernel.append("sysctl -qw net.ipv6.conf.all.forwarding=0")
        elif words == ["interface", "lo"]:
            section = "lo"
        elif section == "lo" and words[:2] == ["ip", "address"]:
            address = ipaddress.IPv4Interface(words[2])
            kernel.append(f"ip -4 address add {address} dev lo")
        elif section == "lo" and words == ["exit"]:
            section = None
        elif words[:2] == ["ip", "route"] and words[-1] == "Null0":
            prefix = ipaddress.IPv4Network(words[2])
            kernel.append(f"ip -4 route add blackhole {prefix}")
        elif words[0] == "vrf":
            section = "vrf"
            zebra.append(line.strip())
        elif section == "vrf" and words[0] == "vni":
            zebra.append(f"vni {int(words[1])}")
        elif section == "vrf" and words == ["exit-vrf"]:
            section = None
            zebra.append("exit-vrf")
        elif section is not None:
            raise ValueError(f"unsupported pinned {section} stanza")
        else:
            bgp.append(line)
    return "\n".join(bgp) + "\n", kernel, zebra


def convert_dc(definition, name, asset_root, output_path, convert, seed_directory, router_config):
    payload = json.dumps(definition, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(payload).hexdigest() != DEFINITION:
        raise ValueError("BGP data-center adapter requires the pinned bgp-dc-lab definition")
    if output_path is None:
        raise ValueError("managed FRR conversion requires --output for the config sidecars")
    seeds = seed_directory(definition, asset_root)
    normalized = deepcopy(definition)
    del normalized["example"], normalized["seeds"]
    topology = normalized["topology"]
    setup, bgp_steps, configs = [], [], {}
    routers = {}
    for node in topology["nodes"]:
        if node["type"] != "router":
            continue
        router = node["name"]
        text, label = router_config(node, seeds)
        if hashlib.sha256(text.encode()).hexdigest() != SEEDS[router]:
            raise ValueError(f"{label}: BGP data-center seed differs from reviewed revision")
        config, namespace, zebra = partition_seed(text)
        node["protocols"] = []
        vrfs = {}
        for vrf in node.pop("vrfs", []):
            device, table = vrf["name"], vrf["table"]
            if not re.fullmatch(r"[a-z][a-z0-9-]{0,14}", device) or type(table) is not int or not 1 <= table < 253:
                raise ValueError(f"{router}: invalid VRF name or routing table")
            vrfs[device] = table
            namespace.extend([f"ip link add {device} type vrf table {table}", f"ip link set {device} up"])
        routers[node["id"]] = (router, vrfs, namespace)
        filename = f"{router}.conf"
        configs[filename] = config
        relative = Path(f"{output_path.name}.frr") / filename
        bgp_steps.append({"node": router, "frr": {"protocol": "bgp", "config": str(relative)}})
        zebra_cli = ["configure terminal", "no zebra nexthop kernel enable", *zebra, "end"]
        bgp_steps.append({"node": router, "command": f"vtysh -N mnr-{name}-{router} "
                          + " ".join(f"-c '{line}'" for line in zebra_cli)})
    for link in topology["links"]:
        for end in link["ends"]:
            if "vrf" in end:
                router, vrfs, namespace = routers[end["node_id"]]
                device = end.pop("vrf")
                if device not in vrfs:
                    raise ValueError(f"{router}: unknown VRF {device}")
                namespace.append(f"ip link set {router}-eth{end['port']} master {device}")
    for router, _, commands in routers.values():
        setup.append({"node": router, "command": "; ".join(["set -e", *commands])})
    scenario, _ = convert(normalized, name, asset_root, output_path)
    scenario["steps"] = setup + [step for step in scenario["steps"] if "frr" not in step] + bgp_steps
    return scenario, configs
