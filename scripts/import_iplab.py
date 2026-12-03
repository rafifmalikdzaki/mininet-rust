#!/usr/bin/env python3
"""Inspect IPLab v3 Canvas definitions and convert supported labs for experiment-runner."""

import argparse
from collections import Counter
import ipaddress
import json
from pathlib import Path
import re
import sys

from import_iplab_bgp import bgp_config
from contextlib import ExitStack


ADDRESS_FAMILIES = {"ipv4": (4,), "ipv6": (6,), "dual": (4, 6)}
SCENARIO_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
NODE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,8}")
INTERFACE_ID = re.compile(r"if-[0-9a-f]{12}")
ASSET_COMPONENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
IP_TOKEN = r"[0-9A-Fa-f:.]+"
CIDR_TOKEN = IP_TOKEN + r"/[0-9]{1,3}"
FRR_HEADER = re.compile(
    r"frr version [0-9][A-Za-z0-9.+-]*|frr defaults (?:traditional|datacenter)"
    r"|hostname [A-Za-z][A-Za-z0-9_-]*|service integrated-vtysh-config|end"
)
CANVAS_FIELDS = {
    "schema_version", "example", "seeds", "topology", "address_family",
    "persistent_config", "catalog", "layout", "guide", "code_section", "lesson_files",
}
COMMON_NODE_FIELDS = {"id", "name", "type", "startup"}
NODE_FIELDS = {
    "host": COMMON_NODE_FIELDS | {"ipv4_gateway", "ipv6_gateway"},
    "switch": COMMON_NODE_FIELDS,
    "router": COMMON_NODE_FIELDS | {"protocols", "fast_timers", "frr_config"},
}
END_FIELDS = {"node_id", "interface_id", "port", "ipv4", "ipv6"}


def json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field {key!r}")
        result[key] = value
    return result


def read_json(path):
    with path.open(encoding="utf-8") as source:
        return json.load(source, object_pairs_hook=json_object)


def require_object(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def records(value, label):
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    return [require_object(item, f"{label}[{index}]") for index, item in enumerate(value)]


def reject_extra(value, allowed, label):
    extra = value.keys() - allowed
    if extra:
        raise ValueError(f"{label} uses unsupported fields: {', '.join(sorted(extra))}")


def read_canvas(path):
    definition = require_object(read_json(path), "definition")
    version = definition.get("schema_version")
    if type(version) is not int or version != 3:
        raise ValueError("expected an IPLab schema_version 3 definition")
    if definition.get("kind") == "python" or "python" in definition or "topology" not in definition:
        raise ValueError("expected a Canvas topology; Python lab definitions are unsupported")
    topology = require_object(definition["topology"], "topology")
    records(topology.get("nodes"), "topology.nodes")
    for link in records(topology.get("links"), "topology.links"):
        ends = records(link.get("ends"), "link.ends")
        if len(ends) != 2:
            raise ValueError("each link must have exactly two ends")
    family = definition.get("address_family")
    if not isinstance(family, str) or family not in ADDRESS_FAMILIES:
        raise ValueError("address_family must be ipv4, ipv6 or dual")
    if not isinstance(definition.get("persistent_config"), bool):
        raise ValueError("persistent_config must be a boolean")
    return definition


def example_id(definition, path):
    catalog = require_object(definition.get("catalog", {}), "catalog")
    example = definition.get("example", catalog.get("id") or path.stem)
    if not isinstance(example, str) or not example:
        raise ValueError("example must be a nonempty string")
    return example


def inspect(definition, example, catalog_path):
    topology = definition["topology"]
    nodes, links = topology["nodes"], topology["links"]
    catalog = definition.get("catalog", {})
    if catalog_path is not None:
        rows = records(read_json(catalog_path), "catalog")
        catalog = next((row for row in rows if row.get("id") == example), catalog)

    kinds = Counter()
    features = {f"ipv{family}" for family in ADDRESS_FAMILIES[definition["address_family"]]}
    if definition["persistent_config"]:
        features.add("persistent-router-config")
    if definition.get("code_section"):
        features.add("code-section")
    lesson_files = require_object(definition.get("lesson_files", {}), "lesson_files")
    inline_frr = []
    for node in nodes:
        kind = node.get("type")
        if not isinstance(kind, str):
            raise ValueError("node.type must be a string")
        kinds[kind] += 1
        features.update(f"node:{field}" for field in node.keys() - NODE_FIELDS.get(
            kind, COMMON_NODE_FIELDS
        ) if node[field])
        protocols = node.get("protocols", [])
        if not isinstance(protocols, list) or not all(isinstance(p, str) for p in protocols):
            raise ValueError("node.protocols must be a list of strings")
        features.update(f"routing:{protocol.lower()}" for protocol in protocols)
        if node.get("startup"):
            features.add("startup-commands")
        if node.get("fast_timers"):
            features.add("fast-timers")
        if node.get("frr_config"):
            inline_frr.append(node.get("name"))
            features.add("frr-configuration")
    features.update(f"node-kind:{kind}" for kind in kinds)
    for link in links:
        features.update(f"link:{field}" for field in link.keys() - {"id", "ends"} if link[field])
        for end in link["ends"]:
            features.update(f"end:{field}" for field in end.keys() - END_FIELDS if end[field])
    if definition.get("seeds"):
        features.add("frr-configuration")

    return {
        "schema_version": definition["schema_version"],
        "example": example,
        "address_family": definition["address_family"],
        "node_count": len(nodes),
        "link_count": len(links),
        "node_kinds": dict(sorted(kinds.items())),
        "required_features": sorted(features),
        "catalog_protocols": catalog.get("protocols", []),
        "assets": {
            "seed_root": definition.get("seeds"),
            "inline_frr_nodes": inline_frr,
            "lesson_files": sorted(lesson_files),
            **{field: catalog[field] for field in ("assets", "file", "guide", "layout")
               if field in catalog},
        },
    }


def identity(value, seen, label):
    if not isinstance(value, str) or not value or len(value) > 80:
        raise ValueError(f"{label} needs a nonempty id of at most 80 characters")
    if value in seen:
        raise ValueError(f"duplicate {label} id {value!r}")
    seen.add(value)
    return value


def parse_ip(value, family, label, parser):
    token_pattern = IP_TOKEN if parser is ipaddress.ip_address else CIDR_TOKEN
    if not isinstance(value, str) or not re.fullmatch(token_pattern, value):
        raise ValueError(f"{label} is not a valid IPv{family} value")
    try:
        result = parser(value)
    except ValueError as error:
        raise ValueError(f"{label}: {error}") from error
    if result.version != family:
        raise ValueError(f"{label} must use IPv{family}")
    return result


def static_routes(config, label, families):
    """Accept only global static prefix-to-next-hop routes and generated FRR headers."""
    routes = set()
    for line_number, line in enumerate(config.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("!") or FRR_HEADER.fullmatch(line):
            continue
        location = f"{label}:{line_number}"
        words = line.split()
        if len(words) != 4 or words[1] != "route" or words[0] not in {"ip", "ipv6"}:
            raise ValueError(f"{location}: only 'ip route PREFIX NEXT_HOP' and "
                             "'ipv6 route PREFIX NEXT_HOP' are supported")
        family = 4 if words[0] == "ip" else 6
        if family not in families:
            raise ValueError(f"{location}: IPv{family} route conflicts with address_family")
        prefix = parse_ip(words[2], family, location, ipaddress.ip_network)
        gateway = parse_ip(words[3], family, location, ipaddress.ip_address)
        if prefix in routes:
            raise ValueError(f"{location}: duplicate static route prefix {prefix}")
        routes.add(prefix)
        yield family, prefix, gateway


def ospf_area(value, location):
    if re.fullmatch(r"[0-9]{1,10}", value) and int(value) <= 0xFFFFFFFF:
        return ipaddress.IPv4Address(int(value))
    return parse_ip(value, 4, location, ipaddress.ip_address)


def ospf_config(config, label, interfaces, families, fast_timers):
    """Validate the supported OSPFv2 FRR seed grammar before staging a daemon file."""
    if 4 not in families:
        raise ValueError(f"{label}: OSPF requires IPv4")
    devices = {name: addresses[4] for name, addresses in interfaces.items() if 4 in addresses}
    section = None
    router_id = None
    networks = {}
    output = []
    for line_number, raw in enumerate(config.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("!"):
            continue
        location = f"{label}:{line_number}"
        words = line.split()
        match words:
            case ["interface", device]:
                if device not in devices:
                    raise ValueError(f"{location}: OSPF interface {device!r} needs an IPv4 topology port")
                section = "interface"
            case ["router", "ospf"]:
                if "router ospf" in output:
                    raise ValueError(f"{location}: duplicate router ospf stanza")
                section = "router"
            case ["line", "vty"] | ["exit"] | ["end"]:
                section = None
            case _ if section is None and FRR_HEADER.fullmatch(line):
                pass
            case ["description", *_] if section == "interface" and re.fullmatch(
                    r"description [A-Za-z0-9 ()_./:-]+", line):
                pass
            case ["ip", "ospf", "network", mode] if (
                    section == "interface" and mode in {"broadcast", "point-to-point"}):
                pass
            case ["ip", "ospf", setting, number] if section == "interface" and setting in {
                    "hello-interval", "dead-interval", "priority"}:
                minimum, maximum = (0, 255) if setting == "priority" else (1, 65535)
                if not re.fullmatch(r"[0-9]{1,5}", number) or not minimum <= int(number) <= maximum:
                    raise ValueError(f"{location}: invalid OSPF {setting} {number!r}")
            case ["ospf", "router-id", address] if section == "router":
                if router_id is not None:
                    raise ValueError(f"{location}: duplicate OSPF router-id")
                router_id = parse_ip(address, 4, location, ipaddress.ip_address)
                if router_id.is_unspecified or router_id.is_multicast:
                    raise ValueError(f"{location}: invalid OSPF router-id {router_id}")
            case ["network", prefix, "area", area] if section == "router":
                network = parse_ip(prefix, 4, location, ipaddress.ip_network)
                if not any(address.ip in network for address in devices.values()):
                    raise ValueError(f"{location}: OSPF network {prefix} matches no IPv4 topology port")
                area_id = ospf_area(area, location)
                if network in networks and networks[network] != area_id:
                    raise ValueError(f"{location}: conflicting areas for OSPF network {prefix}")
                networks[network] = area_id
            case ["area", area, "range", prefix] if section == "router":
                ospf_area(area, location)
                parse_ip(prefix, 4, location, ipaddress.ip_network)
            case ["passive-interface", device] if section == "router":
                if device not in devices:
                    raise ValueError(f"{location}: OSPF passive interface {device!r} needs an IPv4 topology port")
            case _:
                raise ValueError(f"{location}: unsupported OSPF configuration line {line!r}")
        indent = " " if section in {"interface", "router"} and words[0] not in {
            "interface", "router"} else ""
        output.append(indent + (line if words[0] == "description" else " ".join(words)))
    if router_id is None or not networks:
        raise ValueError(f"{label}: OSPF seed requires a router-id and at least one topology network")
    if fast_timers:
        defaults = []
        for device in devices:
            defaults.extend([f"interface {device}", " ip ospf hello-interval 1",
                             " ip ospf dead-interval 3", "exit", "!"])
        # IPLab applies its defaults first, so a seed's explicit settings take precedence.
        index = next(index for index, line in enumerate(output)
                     if line.startswith(("interface ", "router ospf")))
        output[index:index] = defaults
    return "\n".join(output) + "\n"


def seed_directory(definition, asset_root):
    if "seeds" not in definition:
        return None
    seed_path = definition["seeds"]
    if not isinstance(seed_path, str):
        raise ValueError("seeds must be a relative frr-config directory")
    parts = seed_path.split("/")
    if parts[0] != "frr-config" or not all(ASSET_COMPONENT.fullmatch(part) for part in parts):
        raise ValueError("seeds must be a relative frr-config directory")
    if asset_root is None:
        raise ValueError("shipped FRR seeds require an explicit --asset-root")
    root = asset_root.resolve(strict=True)
    directory = (root / seed_path).resolve(strict=True)
    if not directory.is_relative_to(root) or not directory.is_dir():
        raise ValueError("seeds must resolve to a directory inside --asset-root")
    return directory


def router_config(node, seeds):
    config = node.get("frr_config", "")
    name = node["name"]
    if not isinstance(config, str):
        raise ValueError(f"router {name} frr_config must be text")
    if seeds is None:
        return config, f"router {name} frr_config"
    if config.strip():
        raise ValueError(f"router {name} has both inline frr_config and a seed directory")
    path = (seeds / name / "frr.conf").resolve(strict=True)
    if not path.is_relative_to(seeds) or not path.is_file():
        raise ValueError(f"router {name} seed must be a regular file inside the seed directory")
    with path.open(encoding="utf-8") as source:
        config = source.read(150_001)
    if len(config) > 150_000:
        raise ValueError(f"router {name} seed exceeds 150,000 characters")
    return config, str(path)


def convert_nodes(nodes):
    by_id = {}
    names = set()
    ids = set()
    for node in nodes:
        node_id = identity(node.get("id"), ids, "node")
        name = node.get("name")
        kind = node.get("type")
        if not isinstance(kind, str) or kind not in NODE_FIELDS:
            raise ValueError(f"node {node_id!r} has unsupported type {kind!r}; use host, router or switch")
        if not isinstance(name, str) or not NODE_NAME.fullmatch(name):
            raise ValueError(f"node {node_id!r} needs a runner-compatible name: a letter followed "
                             "by up to eight ASCII letters, digits or underscores")
        if name.lower() in names:
            raise ValueError(f"duplicate node name {name!r}")
        reject_extra(node, NODE_FIELDS[kind], f"{kind} {name}")
        if node.get("startup", []) != []:
            raise ValueError(f"node {name} uses unsupported startup commands")
        if kind == "router":
            protocols = node.get("protocols", [])
            timers = node.get("fast_timers", False)
            if protocols not in ([], ["OSPF"], ["BGP"]):
                raise ValueError(f"router {name} uses unsupported dynamic routing protocols")
            if type(timers) is not bool or (timers and protocols != ["OSPF"]):
                raise ValueError(f"router {name} uses unsupported fast_timers")
        by_id[node_id] = node
        names.add(name.lower())
    if not by_id:
        raise ValueError("topology must contain at least one node")
    return by_id


def convert_links(links, nodes, families):
    result = []
    interfaces = {node["name"]: {} for node in nodes.values()}
    link_ids = set()
    interface_ids = set()
    for link in links:
        link_id = identity(link.get("id"), link_ids, "link")
        reject_extra(link, {"id", "ends"}, f"link {link_id!r}")
        converted = {}
        for side, end in zip(("a", "b"), link["ends"]):
            label = f"link {link_id!r} end {side}"
            reject_extra(end, END_FIELDS, label)
            node_id = end.get("node_id")
            if not isinstance(node_id, str) or node_id not in nodes:
                raise ValueError(f"{label} references an unknown node")
            interface_id = identity(end.get("interface_id"), interface_ids, "interface")
            if not INTERFACE_ID.fullmatch(interface_id):
                raise ValueError(f"{label} has an invalid interface_id")
            name = nodes[node_id]["name"]
            port = end.get("port")
            first_port = 1 if nodes[node_id]["type"] == "switch" else 0
            if type(port) is not int or not first_port <= port <= 255:
                raise ValueError(f"{label} requires an explicit integer port from {first_port} to 255")
            device = f"{name}-eth{port}"
            if len(device) > 15 or device in interfaces[name]:
                raise ValueError(f"{label} has an overlong or duplicate interface name {device}")
            addresses = {}
            for family in (4, 6):
                field = f"ipv{family}"
                if field not in end:
                    raise ValueError(f"{label} requires {field}; use an empty string for no address")
                value = end[field]
                if value == "":
                    continue
                label_ip = f"{label} {field}"
                if family not in families:
                    raise ValueError(f"{label_ip} conflicts with address_family")
                addresses[family] = parse_ip(value, family, label_ip, ipaddress.ip_interface)
            if addresses and nodes[node_id]["type"] == "switch":
                raise ValueError(f"{label} gives a plain switch port an IP address")
            interfaces[name][device] = addresses
            converted.update({side: name, f"port_{side}": port})
        if converted["a"] == converted["b"]:
            raise ValueError(f"link {link_id!r} cannot connect a node to itself")
        result.append(converted)
    return result, interfaces


def validate_next_hop(family, gateway, interfaces, label):
    candidates = []
    for device, addresses in interfaces.items():
        address = addresses.get(family)
        if address is not None and gateway in address.network and gateway != address.ip:
            candidates.append(device)
    if len(candidates) != 1 or gateway.is_multicast or gateway.is_unspecified:
        raise ValueError(f"{label}: next hop {gateway} needs one unambiguous connected interface")
    return candidates[0]


def configure_node(node, interfaces, families):
    name = node["name"]
    commands = ["set -e", "ip link set lo up"]
    for device, addresses in interfaces.items():
        # The research runner assigns its own IPv4 address to the first link.
        commands.extend([f"ip -4 address flush dev {device}", f"ip link set {device} up"])
        for family, address in addresses.items():
            if family == 6:
                commands.append(f"sysctl -qw net.ipv6.conf.{device}.keep_addr_on_down=1")
            nodad = " nodad" if family == 6 else ""
            commands.append(f"ip -{family} address add {address} dev {device}{nodad}")

    if node["type"] == "router":
        if 4 in families:
            commands.append("sysctl -qw net.ipv4.ip_forward=1")
        if 6 in families:
            commands.append("sysctl -qw net.ipv6.conf.all.forwarding=1")
    else:
        for family in (4, 6):
            field = f"ipv{family}_gateway"
            value = node.get(field, "")
            if value == "":
                continue
            label = f"host {name} {field}"
            if family not in families:
                raise ValueError(f"{label} conflicts with address_family")
            gateway = parse_ip(value, family, label, ipaddress.ip_address)
            if not interfaces:
                raise ValueError(f"{label}: host has no interface for its default gateway")
            device = min(interfaces, key=lambda dev: int(dev.rsplit("-eth", 1)[1]))
            if family == 6 and gateway.is_link_local:
                commands.append(f"ip -6 route add default via {gateway} dev {device} proto static")
            else:
                validate_next_hop(family, gateway, {device: interfaces[device]}, label)
                commands.append(f"ip -{family} route add default via {gateway} dev {device} proto static")
    return {"node": name, "command": "; ".join(commands)}


def convert(definition, name, asset_root, output_path):
    if not SCENARIO_NAME.fullmatch(name):
        raise ValueError("invalid runner scenario name; use --name with 1–64 ASCII "
                         "letters, digits, underscores or hyphens")
    reject_extra(definition, CANVAS_FIELDS, "definition")
    if not isinstance(definition.get("code_section", ""), str) or definition.get("code_section", "").strip():
        raise ValueError("Canvas code_section is unsupported")
    if definition.get("lesson_files", {}) != {}:
        raise ValueError("Canvas supporting lesson_files are unsupported")
    topology = definition["topology"]
    reject_extra(topology, {"nodes", "links"}, "topology")
    families = ADDRESS_FAMILIES[definition["address_family"]]
    nodes = convert_nodes(topology["nodes"])
    links, interfaces = convert_links(topology["links"], nodes, families)
    seeds = seed_directory(definition, asset_root)
    routers = [node for node in nodes.values() if node["type"] == "router"]
    steps = [configure_node(node, interfaces[node["name"]], families)
             for node in nodes.values() if node["type"] != "switch"]
    sidecars = {}
    for node in routers:
        name_router = node["name"]
        config, label = router_config(node, seeds)
        if not node.get("protocols", []):
            routes = []
            for family, prefix, gateway in static_routes(config, label, families):
                device = validate_next_hop(family, gateway, interfaces[name_router], label)
                route = {"network": str(prefix.network_address), "prefix_len": prefix.prefixlen,
                         "next_hop": str(gateway)}
                if family == 6 and gateway.is_link_local:
                    route["interface"] = device
                routes.append(route)
            steps.append({"node": name_router, "frr": {"protocol": "static", "routes": routes}})
            continue
        if output_path is None:
            raise ValueError("managed FRR conversion requires --output for the config sidecars")
        protocol = node["protocols"][0].lower()
        filename = f"{name_router}.conf"
        if protocol == "ospf":
            # A persistent Canvas seed already contains the authored timer configuration.
            fast_timers = seeds is None and node.get("fast_timers", False)
            sidecars[filename] = ospf_config(config, label, interfaces[name_router], families,
                                            fast_timers)
        else:
            sidecars[filename] = bgp_config(config, label, interfaces[name_router], families)
        relative = Path(f"{output_path.name}.frr") / filename
        steps.append({"node": name_router, "frr": {"protocol": protocol, "config": str(relative)}})
        if protocol == "bgp":
            # Inline Linux next hops follow FRR's ECMP changes across veth down/up.
            # Reused kernel nexthop groups can retain the survivor after both peers return.
            steps.append({
                "node": name_router,
                "command": f"vtysh -N mnr-{name}-{name_router} -d zebra "
                           "-c 'configure terminal' -c 'no zebra nexthop kernel enable' -c end",
            })

    scenario = {
        "name": name,
        "ipv6_telemetry": 6 in families,
        "nodes": [{"name": node["name"], "kind": "switch" if node["type"] == "switch" else "host"}
                  for node in nodes.values()],
        "links": links,
        "steps": steps,
    }
    if any(node["type"] == "switch" for node in nodes.values()):
        scenario["switch"] = "lxbr"
    return scenario, sidecars


def write_conversion(output_path, output, sidecars):
    with ExitStack() as rollback:
        if sidecars:
            directory = output_path.parent / f"{output_path.name}.frr"
            directory.mkdir()
            rollback.callback(directory.rmdir)
            for filename, config in sidecars.items():
                path = directory / filename
                with path.open("x", encoding="utf-8") as destination:
                    rollback.callback(path.unlink)
                    destination.write(config)
        with output_path.open("x", encoding="utf-8") as destination:
            rollback.callback(output_path.unlink)
            destination.write(output)
        rollback.pop_all()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    inspector = subparsers.add_parser("inspect", help="report Canvas topology and prerequisites")
    inspector.add_argument("--catalog", type=Path, help="optional IPLab examples/labs.json")
    converter = subparsers.add_parser("convert", help="emit a native experiment-runner scenario")
    converter.add_argument("--asset-root", type=Path, help="checkout root for shipped FRR seeds")
    converter.add_argument("--name", help="runner scenario name (defaults to example identifier)")
    for command in (inspector, converter):
        command.add_argument("definition", type=Path, help="IPLab v3 Canvas definition JSON")
        command.add_argument("-o", "--output", type=Path, help="new JSON file (defaults to stdout)")
    args = parser.parse_args()
    sidecars = {}
    try:
        definition = read_canvas(args.definition)
        example = example_id(definition, args.definition)
        if args.action == "inspect":
            result = inspect(definition, example, args.catalog)
        else:
            name = args.name if args.name is not None else example
            result, sidecars = convert(definition, name, args.asset_root, args.output)
        output = json.dumps(result, indent=2) + "\n"
        if args.output is None:
            print(output, end="")
        else:
            write_conversion(args.output, output, sidecars)
        if args.action == "convert" and definition["persistent_config"]:
            print("warning: IPLab persistent_config seeds the initial routing configuration. "
                  "Interactive FRR config persistence is outside this conversion.",
                  file=sys.stderr)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
