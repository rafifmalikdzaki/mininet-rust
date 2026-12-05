"""Adapt the pinned ISP/IXP lesson to an isolated provider fabric."""

from copy import deepcopy
import hashlib
import ipaddress
import json
from pathlib import Path
from random import Random
import re
import sys
from shlex import quote

from import_iplab_dc import partition_seed
from import_iplab_combined import loopback, split_config


DEFINITION = "59911719c09c036dff2c6a5e36713289f28d79299d83a95eff05f61e3a06499e"
SEEDS = {
    "rc1": "14873d206e587ca48ef41c2875c4536468b10e394073adcee47f4a15345e9bba",
    "rc2": "39cbcea5a3a0a8ca761f5eddb2f444ffc018629a6ef1083ae4147e1ae4df35e6",
    "rc3": "5baf6d7c110e0e80e277bc17c21b338c168c3a9c831060d584a340c352dc34fe",
    "rc4": "3ac1094b045926e2846678e8bade841d3abde45e983a60842089facc05ccaa70",
    "rp1": "3dfe3b11176279edb1f3d7c4f383111e292f03ffb7dd03a0f2fbaaa16afeeb3a",
    "rp2": "929296b4c4ac0e14df02378d3ab505670bf54050e02cdc1c82c120f1ead611f5",
    "rxp": "f2ece8749f527e7d8976163f039cc88ccaadd3fdebb44cda84411066c13ecdd0",
    "up1": "812fbf3370d9b0fbd1dd0dfc87da00ba0a6b60058a4ac60225ea60878d2b2097",
    "up2": "a7c68189756405a1950b0e811b0acbe5349f4286f3aca9625165a04b6f263194"
}


ISP_DEFINITION = "7f8b67cef301a72f2ce9bdbecdbb56ecaf0ab02e7859802fa0069d63e6164f3c"
ISP_SEEDS = {
    "isp1": "4cb1beeb2c04b7b863cb37dd05bf7b023bf9997fe343a946f621441d2e2504ce",
    "isp2": "a96d39b336fae4f8f54174cc8b04fe137256197585ab9003d37212a582dde46e",
    "r1": "6829d31a8200ed7fc9ca6bbefcb188a4cfe655032cf261806c01fd6337de1b60",
    "r11": "572a36eb05031bf949e6ede2b0248c90e8c6ea237bd12b6f7ccf9df215785d8e",
    "r12": "120f7a774ed7a3e951276e35fb2fb1be2a23e358ccce7b183879901f4244787f",
    "r2": "a44041b10bc150d851c3374eaf204e1a9fb88993c1172b6641fa8917c027ac77",
    "r21": "814dd66703711da6a4c9baadee4ec1c494ac1dc378697a16cd0e938938a21861",
    "r22": "7bc35b518b82c49ce7caec59a2a3aa2626bf67d8b3f42abbe6fec9ad0697191a"
}


def speaker_prefixes(speaker, peer):
    """Allocate a distinct 24-prefix benchmark fixture per private session."""
    base = {("tr1", "10.0.5.1"): 0, ("tr1", "10.0.6.1"): 32,
            ("tr2", "10.0.7.1"): 64, ("tr2", "10.0.8.1"): 96,
            ("tr1", "203.0.113.1"): 0, ("tr2", "203.0.113.5"): 64}[speaker, peer]
    return [f"198.18.{base + i}.0/24" for i in range(24)]


def generated_routes(neighbor):
    """Replay the pinned IPv4 route_generator settings without importing IPLab code."""
    generator = neighbor["route_generator"]
    prefixes = Random(generator["prefix_seed"])
    paths = Random(generator["as_path_seed"])
    for _ in range(generator["count"]):
        while True:
            address = ipaddress.IPv4Address(bytes([prefixes.randint(1, 223)] +
                                                 [prefixes.randint(0, 255) for _ in range(3)]))
            if address.is_global and not address.is_multicast:
                break
        network = ipaddress.IPv4Network((address, prefixes.randint(8, 24)), strict=False)
        path = [neighbor["local_as"], *(paths.randint(1, 64511) for _ in range(paths.randint(0, 5)))]
        yield str(network), path
        if network.prefixlen < 24:
            bits = min(prefixes.randint(2, 4), 24 - network.prefixlen)
            for index, child in enumerate(network.subnets(prefixlen_diff=bits)):
                if index == generator["sub_prefixes"]:
                    break
                yield str(child), path


def speaker_config(node, announce=False, *, benchmark=False):
    lines = []
    for neighbor in node["neighbors"]:
        peer = ipaddress.IPv4Address(neighbor["peer"])
        local = ipaddress.IPv4Interface(neighbor["local_address"] + "/30")
        if peer not in local.network or not peer.is_private or peer == local.ip:
            raise ValueError(f"{node['name']}: speaker peer must be on its private link")
        routes = ([(prefix, []) for prefix in speaker_prefixes(node["name"], str(peer))]
                  if benchmark else list(generated_routes(neighbor)))
        if announce and node["name"] == "tr1" and str(peer) == "10.0.5.1":
            routes.append(("203.0.113.0/24", []))
        lines.extend([f"neighbor {peer} {{", f" router-id {local.ip};", f" local-address {local.ip};",
                      f" local-as {neighbor['local_as']};", f" peer-as {neighbor['peer_as']};",
                      " family { ipv4 unicast; }", " static {"])
        for prefix, path in routes:
            attributes = f" as-path [ {' '.join(map(str, path))} ]" if path else ""
            lines.append(f"  route {prefix} next-hop {local.ip}{attributes};")
        lines.extend([" }", "}"])
    return "\n".join(lines) + "\n"


def convert_ixp(definition, name, asset_root, output_path, convert, seed_directory, router_config):
    payload = json.dumps(definition, sort_keys=True, separators=(",", ":")).encode()
    two_isp = definition["example"] == "bgp-isp-lab"
    definition_hash, seed_hashes = (ISP_DEFINITION, ISP_SEEDS) if two_isp else (DEFINITION, SEEDS)
    if hashlib.sha256(payload).hexdigest() != definition_hash:
        raise ValueError("ISP/IXP adapter requires its pinned provider definition")
    if output_path is None:
        raise ValueError("managed FRR conversion requires --output for the config sidecars")
    seeds = seed_directory(definition, asset_root)
    normalized = deepcopy(definition)
    del normalized["example"], normalized["seeds"]
    topology = normalized["topology"]
    services, configs = [], {}
    gateways = {}
    transit_steps = []
    for node in topology["nodes"]:
        router = node["name"]
        if node["type"] == "router":
            source, label = router_config(node, seeds)
            if hashlib.sha256(source.encode()).hexdigest() != seed_hashes[router]:
                raise ValueError(f"{label}: ISP/IXP seed differs from reviewed revision")
            if "OSPF" in node["protocols"]:
                address = loopback(node)
                node["startup"] = []
                transit_steps.append({"node": router, "command": f"ip address add {address} dev lo"})
                # The seed's BFD block only enables the daemon. ospfd requests each session
                # through the pinned "ip ospf bfd" per-interface declarations.
                ospf, bgp = split_config(source.replace("\nbfd\nexit\n", "\n"))
                ospf_filename = f"{router}.ospf.conf"
                configs[ospf_filename] = ospf
                ospf_path = str(Path(f"{output_path.name}.frr") / ospf_filename)
                if "BGP" in node["protocols"]:
                    filename = f"{router}.bgp.conf"
                    configs[filename] = bgp
                    setup = {"protocol": "ospfbgp", "bfd": True, "ospf_config": ospf_path,
                             "bgp_config": str(Path(f"{output_path.name}.frr") / filename)}
                else:
                    setup = {"protocol": "ospf", "bfd": True, "config": ospf_path}
            else:
                config, kernel, zebra = partition_seed(source)
                if kernel or zebra:
                    raise ValueError("unexpected ISP/IXP kernel or zebra configuration")
                # Debian FRR 8 uses insertion order for standard community lists.
                # Each pinned list contains exactly one rule.
                config = re.sub(r"^(bgp community-list standard \S+) seq 5 (permit )",
                                r"\1 \2", config, flags=re.M)
                filename = f"{router}.conf"
                configs[filename] = config
                setup = {"protocol": "bgp", "config": str(Path(f"{output_path.name}.frr") / filename)}
            services.append({"node": router, "frr": setup})
            node["protocols"] = []
        elif node["type"] == "speaker":
            directory = f"/tmp/mnr-{name}-{router}"
            baseline = speaker_config(node, benchmark=two_isp)
            command = (f"set -e; mkdir -m 755 {directory}; cd {directory}; "
                       f"printf %s {quote(baseline)} > baseline.conf; cp baseline.conf active.conf; ")
            if not two_isp and router == "tr1":
                command += f"printf %s {quote(speaker_config(node, True))} > announcement.conf; "
            command += ("env exabgp.api.cli=false exabgp.daemon.user=nobody exabgp.log.level=INFO "
                        "exabgp ./active.conf > speaker.log 2>&1 </dev/null & echo $! > pid")
            services.append({"node": router, "command": command})
            for key in ("neighbors", "routes", "local_as"):
                del node[key]
            node["type"] = "host"
        elif node["type"] == "transit":
            gateways[node["id"]] = node.pop("ip")
            for link in topology["links"]:
                ends = link["ends"]
                if node["id"] not in [e["node_id"] for e in ends]:
                    continue
                speaker_end = next(e for e in ends if e["node_id"] != node["id"])
                speaker = speaker_end["node_id"]
                facing_gateway = f"{speaker}-eth{speaker_end['port']}"
                gateway = ipaddress.IPv4Interface(gateways[node["id"]]).ip
                transit_steps.append({"node": speaker, "command":
                    f"set -e; sysctl -qw net.ipv4.ip_forward=1; ip route add default via {gateway}; "
                    f"iptables -w -t nat -A POSTROUTING -o {facing_gateway} -j MASQUERADE"})
                for downstream in node["downstream_ids"]:
                    pair = next(l["ends"] for l in topology["links"]
                                if {e["node_id"] for e in l["ends"]} == {downstream, speaker})
                    peer = next(e for e in pair if e["node_id"] == speaker)
                    port = next(e["port"] for e in pair if e["node_id"] == downstream)
                    via = ipaddress.IPv4Interface(peer["ipv4"]).ip
                    transit_steps.append({"node": downstream, "command":
                        f"set -e; ip route append default via {via} dev {downstream}-eth{port}; "
                        f"iptables -w -t nat -A POSTROUTING -o {downstream}-eth{port} -j MASQUERADE"})
            del node["subnet"], node["downstream_ids"]
            node["type"] = "host"
    for link in topology["links"]:
        for end in link["ends"]:
            if end["node_id"] in gateways:
                end["ipv4"] = gateways[end["node_id"]]
    scenario, _ = convert(normalized, name, asset_root, output_path)
    scenario["steps"] = [step for step in scenario["steps"] if "frr" not in step] + transit_steps + services
    if two_isp:
        print("warning: ISP speaker sessions use 24 isolated benchmark prefixes in place of generated public NLRI.",
              file=sys.stderr)
    print("warning: provider transit gateways terminate inside the lab.", file=sys.stderr)
    return scenario, configs
