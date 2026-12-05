#!/usr/bin/env python3
"""Inspect IPLab v3 Canvas definitions and convert supported labs for experiment-runner."""

import argparse
from collections import Counter
import ipaddress
import json
from pathlib import Path
import re
import sys

from import_iplab_rpki import convert_rpki
from import_iplab_bgp import bgp_config
from import_iplab_combined import loopback, split_config
from import_iplab_dhcp import convert_dhcp
from import_iplab_dns import convert_dns, missing_glue_warning
from import_iplab_dc import convert_dc
from import_iplab_gateway import convert_pinned_gateway
from import_iplab_ixp import convert_ixp
from contextlib import ExitStack


ADDRESS_FAMILIES = {"ipv4": (4,), "ipv6": (6,), "dual": (4, 6)}
DNS_EXAMPLES = {"dns-lab", "dnssec-lab"}
DNS_APEX = re.compile(r"(?:[A-Za-z0-9_-]+\.)+")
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
    "switch": COMMON_NODE_FIELDS | {"stp", "priority"},
    "router": COMMON_NODE_FIELDS | {"protocols", "fast_timers", "frr_config", "nat", "subinterfaces"},
}
END_FIELDS = {"node_id", "interface_id", "port", "ipv4", "ipv6", "outside", "vlan"}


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


def dns_fqdn(name, apex):
    name = name.strip().lower()
    if name in ("", "@"):
        return apex
    if name.endswith("."):
        return name
    return f"{name}." if apex == "." else f"{name}.{apex}"


def dns_diagnostics(nodes):
    """Check zone names and find in-bailiwick delegations missing address records."""
    warnings = []
    for node in nodes:
        if "dns" not in node:
            continue
        label = f"DNS node {node.get('name')!r}"
        dns = require_object(node["dns"], f"{label} dns")
        for zone in records(dns.get("zones"), f"{label} zones"):
            name = zone.get("name")
            if not isinstance(name, str) or not name.endswith("."):
                raise ValueError(f"{label}: invalid DNS zone apex {name!r}; expected a trailing dot")
            if name != "." and not DNS_APEX.fullmatch(name):
                raise ValueError(f"{label}: invalid DNS zone apex {name!r}; invalid DNS characters or empty label")
            if zone.get("kind") != "primary":
                continue
            apex = name.lower()
            addresses = set()
            delegations = []
            for record in records(zone.get("records"), f"{label} zone {name!r} records"):
                record_type = record.get("type")
                if record_type not in ("NS", "A", "AAAA"):
                    continue
                owner = record.get("name")
                if not isinstance(owner, str):
                    raise ValueError(f"{label} zone {name!r}: expected a text {record_type} record owner")
                owner = dns_fqdn(owner, apex)
                if record_type in ("A", "AAAA"):
                    addresses.add(owner)
                elif owner != apex and (apex == "." or owner.endswith(f".{apex}")):
                    target = record.get("rdata")
                    if not isinstance(target, str) or not target.strip():
                        raise ValueError(f"{label} zone {name!r}: expected a nameserver for {owner!r}")
                    delegations.append((owner, dns_fqdn(target, apex)))
            for owner, target in delegations:
                if (target == owner or target.endswith(f".{owner}")) and target not in addresses:
                    warnings.append(missing_glue_warning(node.get("name"), name, owner, target))
    return warnings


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
        features.update(f"node:{key}" for key in ("nat", "stp", "priority", "subinterfaces") if node.get(key))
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
            features.update(f"end:{key}" for key in ("outside", "vlan") if end.get(key))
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
    directory = (root / seed_path).resolve()
    if directory.is_relative_to(root) and not directory.exists() and not definition["persistent_config"]:
        # Nonpersistent labs such as vlan-lab declare an empty, unshipped seed directory.
        return None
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
        loopback(node)
        if kind == "router":
            protocols = node.get("protocols", [])
            timers = node.get("fast_timers", False)
            if protocols not in ([], ["OSPF"], ["BGP"], ["BGP", "OSPF"], ["OSPF", "BGP"]):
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
    outside = {name: [] for name in interfaces}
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
            mark = end.get("outside", False)
            if type(mark) is not bool or (mark and (nodes[node_id]["type"] != "router" or 4 not in addresses)):
                raise ValueError(f"{label}: NAT outside marking requires a boolean and an IPv4 router port")
            if mark:
                outside[name].append(device)
            interfaces[name][device] = addresses
            converted.update({side: name, f"port_{side}": port})
        if converted["a"] == converted["b"]:
            raise ValueError(f"link {link_id!r} cannot connect a node to itself")
        result.append(converted)
    return result, interfaces, outside


def validate_next_hop(family, gateway, interfaces, label):
    candidates = []
    for device, addresses in interfaces.items():
        address = addresses.get(family)
        if address is not None and gateway in address.network and gateway != address.ip:
            candidates.append(device)
    if len(candidates) != 1 or gateway.is_multicast or gateway.is_unspecified:
        raise ValueError(f"{label}: next hop {gateway} needs one unambiguous connected interface")
    return candidates[0]


def nat_commands(node, interfaces, outside):
    """Emit namespace-local IPv4 translation rules in IPLab precedence order."""
    label = f"router {node['name']} NAT"
    entries = records(node.get("nat", []), label)
    if entries and len(outside) != 1:
        raise ValueError(f"{label}: explicit mappings require exactly one outside port")
    static, forwards = [], []
    inside_ports = {dev: ips for dev, ips in interfaces.items() if dev not in outside}
    for entry in entries:
        kind = entry.get("kind")
        inside = parse_ip(entry.get("inside"), 4, label, ipaddress.ip_address)
        validate_next_hop(4, inside, inside_ports, label)
        dev = outside[0]
        if kind == "static":
            reject_extra(entry, {"kind", "inside", "outside"}, label)
            mapped = parse_ip(entry.get("outside"), 4, label, ipaddress.ip_address)
            static.extend([f"PREROUTING -i {dev} -d {mapped}/32 -j DNAT --to-destination {inside}",
                           f"POSTROUTING -o {dev} -s {inside}/32 -j SNAT --to-source {mapped}"])
        elif kind == "port_forward":
            reject_extra(entry, {"kind", "inside", "inside_port", "protocol", "outside_port", "hairpin"}, label)
            proto = entry.get("protocol")
            target, port = entry.get("inside_port"), entry.get("outside_port")
            hairpin = entry.get("hairpin", False)
            if (proto not in ("udp", "tcp") or type(hairpin) is not bool or
                    any(type(p) is not int or not 1 <= p <= 65535 for p in (port, target))):
                raise ValueError(f"{label}: invalid port forward")
            dest = interfaces[dev][4].ip
            ingress = "" if hairpin else f" -i {dev}"
            forwards.append(f"PREROUTING{ingress} -d {dest}/32 -p {proto} --dport {port}"
                            f" -j DNAT --to-destination {inside}:{target}")
            if hairpin:
                networks = sorted({ips[4].network for ips in inside_ports.values() if 4 in ips})
                for network in networks:
                    forwards.append(f"POSTROUTING -s {network} -d {inside}/32 -p {proto} --dport {target}"
                                    " -m conntrack --ctstate DNAT -j MASQUERADE")
        else:
            raise ValueError(f"{label}: unsupported mapping kind {kind!r}")
    masquerade = [f"POSTROUTING -o {dev} -j MASQUERADE" for dev in outside]
    return [f"iptables -w -t nat -A {rule}" for rule in static + forwards + masquerade]


def vlan_id(value):
    if type(value) is not int or not 1 <= value <= 4094:
        raise ValueError("VLAN ID must be an integer from 1 to 4094")
    return value


def vlan_configuration(nodes, links, interfaces, families):
    """Validate switch ports and resolve 802.1Q parents by Canvas interface ID."""
    switch_settings = []
    parents = {node_id: {} for node_id in nodes}
    for node in nodes.values():
        if "stp" not in node and "priority" not in node:
            continue
        if node.get("stp") != "rstp":
            raise ValueError("only rstp spanning-tree settings are supported")
        setting = f"set Bridge {node['name']} stp_enable=false rstp_enable=true"
        if "priority" in node:
            priority = node["priority"]
            if type(priority) is not int or not 0 <= priority <= 61440 or priority % 4096:
                raise ValueError("RSTP priority must be a multiple of 4096 from 0 to 61440")
            setting += f" other_config:rstp-priority={priority}"
        switch_settings.append(setting)
    for link in links:
        for end in link["ends"]:
            node = nodes[end["node_id"]]
            device = f"{node['name']}-eth{end['port']}"
            parents[node["id"]][end["interface_id"]] = device
            if "vlan" not in end:
                continue
            if node["type"] != "switch":
                raise ValueError("only a switch port can set VLAN access or trunk mode")
            config = require_object(end["vlan"], "switch port VLAN")
            if config.get("mode") == "access":
                reject_extra(config, {"mode", "vlan"}, "access port")
                setting = f"vlan_mode=access tag={vlan_id(config.get('vlan'))}"
            elif config.get("mode") == "trunk":
                reject_extra(config, {"mode", "trunks", "native"}, "trunk port")
                tags = config.get("trunks")
                if not isinstance(tags, list) or not tags or config.get("native") is not None:
                    raise ValueError("tagged trunk requires explicit VLANs and no native VLAN")
                setting = "vlan_mode=trunk trunks=" + ",".join(str(vlan_id(tag)) for tag in tags)
            else:
                raise ValueError("unsupported switch port VLAN mode")
            switch_settings.append(f"set Port {device} {setting}")
    subcommands = {}
    ids = set()
    for node in nodes.values():
        name = node["name"]
        for sub in records(node.get("subinterfaces", []), "router subinterfaces"):
            reject_extra(sub, {"id", "parent_interface_id", "ipv4", "ipv6", "vlan"}, "subinterface")
            identity(sub.get("id"), ids, "subinterface")
            parent_id = sub.get("parent_interface_id")
            if not isinstance(parent_id, str) or parent_id not in parents[node["id"]]:
                raise ValueError(f"{name} subinterface needs a local parent")
            parent = parents[node["id"]][parent_id]
            tag = vlan_id(sub.get("vlan"))
            device = f"{parent}.{tag}"
            if len(device) > 15 or device in interfaces[name]:
                raise ValueError(f"overlong or duplicate VLAN subinterface {device}")
            addresses = {}
            for family in (4, 6):
                value = sub.get(f"ipv{family}")
                if value != "":
                    if family not in families:
                        raise ValueError("subinterface address conflicts with address_family")
                    addresses[family] = parse_ip(value, family, device, ipaddress.ip_interface)
            interfaces[name][device] = addresses
            subcommands.setdefault(name, []).append(
                f"ip link add link {parent} name {device} type vlan id {tag}")
    return switch_settings, subcommands


def configure_node(node, interfaces, families, subcommands, primary_mac=None):
    name = node["name"]
    commands = ["set -e", "ip link set lo up"]
    if primary_mac is not None and f"{name}-eth0" in interfaces:
        device = f"{name}-eth0"
        commands.extend([f"ip link set dev {device} down",
                         f"ip link set dev {device} address {primary_mac}"])
    commands.extend(subcommands)
    for device, addresses in interfaces.items():
        # The research runner assigns its own IPv4 address to the first link.
        commands.extend([f"ip -4 address flush dev {device}", f"ip link set {device} up"])
        for family, address in addresses.items():
            if family == 6:
                commands.append(f"sysctl -qw net/ipv6/conf/{device}/keep_addr_on_down=1")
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
    if definition.get("example") in DNS_EXAMPLES:
        dns_diagnostics(topology["nodes"])
        return convert_dns(definition, name, asset_root, output_path, convert_topology)
    if (definition.get("example") == "static-lab-nat"
            and any(node.get("type") == "nat" for node in topology["nodes"])):
        return convert_pinned_gateway(definition, name, asset_root, output_path, convert)
    if any("dhcp" in n for n in topology["nodes"]):
        return convert_dhcp(definition, name, asset_root, output_path, convert)
    if definition.get("example") in {"bgp-ispixp-lab", "bgp-isp-lab"}:
        return convert_ixp(definition, name, asset_root, output_path, convert, seed_directory, router_config)
    if definition.get("example") == "secure-bgp-lab":
        return convert_rpki(definition, name, asset_root, output_path, convert, seed_directory, router_config)
    if definition.get("example") == "bgp-dc-lab":
        return convert_dc(definition, name, asset_root, output_path, convert, seed_directory, router_config)
    return convert_topology(definition, name, asset_root, output_path)


def convert_topology(definition, name, asset_root, output_path):
    topology = definition["topology"]
    families = ADDRESS_FAMILIES[definition["address_family"]]
    nodes = convert_nodes(topology["nodes"])
    links, interfaces, outside = convert_links(topology["links"], nodes, families)
    seeds = seed_directory(definition, asset_root)
    routers = [node for node in nodes.values() if node["type"] == "router"]
    switch_settings, subcommands = vlan_configuration(nodes, topology["links"], interfaces, families)
    # The pinned VLAN Python launcher sets autoSetMacs before adding the
    # router and hosts. Its Canvas definition omits those implicit addresses.
    lesson_macs = ({node: f"00:00:00:00:00:{index:02x}"
                    for index, node in enumerate(("r1", "h1", "h2", "h3", "h4"), 1)}
                   if definition.get("example") == "vlan-lab" else {})
    steps = [configure_node(node, interfaces[node["name"]], families, subcommands.get(node["name"], []),
                            lesson_macs.get(node["name"]))
             for node in nodes.values() if node["type"] != "switch"]
    loopbacks = {}
    for node in routers:
        address = loopback(node)
        if address is None:
            continue
        if 4 not in families or address.ip in loopbacks:
            raise ValueError(f"router {node['name']}: incompatible or duplicate IPv4 loopback")
        loopbacks[address.ip] = node["name"]
        steps.append({"node": node["name"], "command": f"ip -4 address add {address} dev lo",
                      "timeout_secs": node["startup"][0]["timeout"]})
    if switch_settings:
        switch_name = next(node["name"] for node in nodes.values() if node["type"] == "switch")
        steps.insert(0, {"node": switch_name,
                         "command": "ovs-vsctl --timeout=10 -- " + " -- ".join(switch_settings)})
    sidecars = {}
    for node in routers:
        name_router = node["name"]
        rules = nat_commands(node, interfaces[name_router], outside[name_router])
        if rules:
            steps.append({"node": name_router, "command": "; ".join(["set -e", *rules])})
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
        devices = dict(interfaces[name_router])
        if (address := loopback(node)) is not None:
            devices["lo"] = {4: address}
        if len(node["protocols"]) == 2:
            ospf, bgp = split_config(config)
            ospf_file, bgp_file = f"{name_router}.ospf.conf", f"{name_router}.bgp.conf"
            sidecars[ospf_file] = ospf_config(ospf, label, devices, families, False)
            sidecars[bgp_file] = bgp_config(bgp, label, devices, families, loopbacks)
            directory = Path(f"{output_path.name}.frr")
            steps.append({"node": name_router, "frr": {"protocol": "ospfbgp",
                          "ospf_config": str(directory / ospf_file), "bgp_config": str(directory / bgp_file)}})
            continue
        protocol = node["protocols"][0].lower()
        filename = f"{name_router}.conf"
        if protocol == "ospf":
            # A persistent Canvas seed already contains the authored timer configuration.
            fast_timers = seeds is None and node.get("fast_timers", False)
            sidecars[filename] = ospf_config(config, label, devices, families,
                                            fast_timers)
        else:
            sidecars[filename] = bgp_config(config, label, devices, families)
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
        scenario["switch"] = "ovs,failMode=standalone" if switch_settings else "lxbr"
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
    warnings = []
    try:
        definition = read_canvas(args.definition)
        example = example_id(definition, args.definition)
        if args.action == "inspect":
            if example in DNS_EXAMPLES:
                warnings = dns_diagnostics(definition["topology"]["nodes"])
            result = inspect(definition, example, args.catalog)
        else:
            if example in DNS_EXAMPLES and "example" not in definition:
                raise ValueError(f"DNS adapter requires the pinned {example} definition")
            name = args.name if args.name is not None else example
            result, sidecars = convert(definition, name, args.asset_root, args.output)
        output = json.dumps(result, indent=2) + "\n"
        if args.output is None:
            print(output, end="")
        else:
            write_conversion(args.output, output, sidecars)
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
        if args.action == "convert" and definition["persistent_config"]:
            print("warning: IPLab persistent_config seeds the initial routing configuration. "
                  "Interactive FRR config persistence is outside this conversion.",
                  file=sys.stderr)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
