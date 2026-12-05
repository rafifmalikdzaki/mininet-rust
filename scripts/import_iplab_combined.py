"""Parse Canvas loopback declarations and demultiplex integrated OSPF/BGP seeds."""

import ipaddress
import re


def loopback(node):
    entries = node.get("startup", [])
    if entries == []:
        return None
    error = ValueError(f"node {node['name']} uses unsupported startup commands")
    if (
        node["type"] != "router"
        or not isinstance(entries, list)
        or len(entries) != 1
        or not isinstance(entries[0], dict)
    ):
        raise error
    entry = entries[0]
    if (
        set(entry) != {"command", "stage", "timeout", "may_fail"}
        or entry["stage"] != "before-daemons"
        or entry["may_fail"] is not False
        or type(entry["timeout"]) is not int
        or not 1 <= entry["timeout"] <= 300
        or not isinstance(entry["command"], str)
    ):
        raise error
    match = re.fullmatch(r"ip addr add ([0-9.]+)/32 dev lo", entry["command"])
    if not match:
        raise error
    address = ipaddress.IPv4Interface(match[1] + "/32")
    if address.ip.is_multicast or address.ip.is_unspecified or address.ip.is_loopback:
        raise error
    return address


def split_config(config):
    """Route top-level FRR stanzas to their respective strict daemon parser."""
    ospf, bgp = [], []
    in_ospf = False
    for raw in config.splitlines():
        line = raw.strip()
        if line == "router ospf" or line.startswith("interface "):
            in_ospf = True
        if in_ospf:
            ospf.append(raw)
            if line == "exit":
                in_ospf = False
        else:
            bgp.append(raw)
    return "\n".join(ospf), "\n".join(bgp)
