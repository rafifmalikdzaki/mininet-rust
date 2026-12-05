"""Validate the IPv4 BGP configuration subset used by IPLab's path lab."""

import ipaddress
import re


NAME = r"[A-Za-z][A-Za-z0-9_-]{0,63}"
IP = r"[0-9.]{7,15}"
PREFIX = IP + r"/[0-9]{1,2}"
UINT = r"[0-9]{1,10}"
HEADER = (
    r"frr version [0-9][A-Za-z0-9.+-]*|frr defaults traditional"
    r"|service integrated-vtysh-config"
)

# Each command is parsed within its FRR configuration context. The grammar
# deliberately excludes generic FRR commands and supports only IPv4 unicast.
COMMANDS = {
    "global": {
        "hostname": rf"hostname {NAME}",
        "prefix-list": rf"ip prefix-list ({NAME}) (?:seq ({UINT}) )?(?:permit|deny) ({PREFIX})(?: le ([0-9]{{1,2}}))?",
        "route-map": rf"route-map ({NAME}) (?:permit|deny) ({UINT})",
        "router": rf"router bgp ({UINT})",
    },
    "route-map": {
        "local-preference": rf"set local-preference ({UINT})",
        "match": rf"match ip address prefix-list ({NAME})",
        "exit": "exit",
    },
    "router": {
        "router-id": rf"bgp router-id ({IP})",
        "timers": rf"timers bgp ({UINT}) ({UINT})",
        "connect": rf"neighbor ({IP}) timers connect ({UINT})",
        "advertisement": rf"neighbor ({IP}) advertisement-interval ({UINT})",
        "update-source": rf"neighbor ({IP}) update-source lo",
        "disable-default": "no bgp default ipv4-unicast",
        "remote-as": rf"neighbor ({IP}) remote-as ({UINT})",
        "description": rf"neighbor ({IP}) description {NAME}",
        "address-family": "address-family ipv4 unicast",
        "exit": "exit",
    },
    "address-family": {
        "network": rf"network ({PREFIX})",
        "neighbor": rf"neighbor ({IP}) (activate|next-hop-self|soft-reconfiguration inbound)",
        "neighbor-policy": rf"neighbor ({IP}) route-map ({NAME}) (in|out)",
        "maximum-paths": rf"maximum-paths ({UINT})",
        "exit-address-family": "exit-address-family",
    },
}
DEPTH = {"global": 0, "router": 0, "route-map": 0, "address-family": 1}
BODY = {"timers", "connect", "advertisement", "local-preference", "update-source", "match", "network", "neighbor", "neighbor-policy", "maximum-paths",
        "router-id", "disable-default", "remote-as", "description", "address-family"}


def match_command(context, line):
    for command, pattern in COMMANDS[context].items():
        match = re.fullmatch(pattern, line)
        if match:
            return command, match.groups()
    raise ValueError(f"unsupported BGP directive in {context}")


def in_range(token, maximum):
    if not 1 <= int(token) <= maximum:
        raise ValueError(f"value {token} must be between 1 and {maximum}")


def bgp_config(config, label, interfaces, families, loopbacks=()):
    """Return native bgpd config after checking syntax and local references."""
    if 4 not in families:
        raise ValueError(f"{label}: BGP requires IPv4")
    attached = [addresses[4] for addresses in interfaces.values() if 4 in addresses]
    contexts = ["global"]
    output = []
    prefix_lists = set()
    route_maps = set()
    peers = set()
    activated = set()
    indirect_peers = set()
    loopback_sources = set()
    references = []
    singleton = set()
    for number, raw in enumerate(config.split("\n"), 1):
        location = f"{label}:{number}"
        raw = raw.removesuffix("\r")
        if any(not character.isascii() or (ord(character) < 32 and character != "\t")
               or ord(character) == 127 for character in raw):
            raise ValueError(f"{location}: BGP config contains unsupported characters")
        line = " ".join(raw.split())
        if not line or line.startswith("!"):
            continue
        context = contexts[-1]
        if context == "global" and re.fullmatch(HEADER, line):
            if line == "frr defaults traditional":
                output.append(line)
            continue
        try:
            command, args = match_command(context, line)
            if command in {"router", "router-id", "address-family", "maximum-paths",
                           "disable-default", "hostname"}:
                if command in singleton:
                    raise ValueError(f"duplicate {command} directive")
                singleton.add(command)
            if command == "prefix-list":
                name, sequence, prefix, upper_length = args
                if sequence is not None:
                    in_range(sequence, 4294967295)
                network = ipaddress.IPv4Network(prefix)
                if upper_length is not None and not network.prefixlen < int(upper_length) <= 32:
                    raise ValueError("prefix-list le must exceed the prefix length and be at most 32")
                prefix_lists.add(name)
            elif command == "route-map":
                in_range(args[1], 65535)
                route_maps.add(args[0])
            elif command == "match":
                references.append((location, args[0], prefix_lists, "prefix-list"))
            elif command in {"router", "remote-as", "maximum-paths"}:
                in_range(args[-1], 64 if command == "maximum-paths" else 4294967295)
                if command == "remote-as":
                    peer = ipaddress.IPv4Address(args[0])
                    attached_count = sum(
                        peer in address.network and peer != address.ip
                        and (address.network.prefixlen >= 31
                             or peer not in (address.network.network_address, address.network.broadcast_address))
                        for address in attached
                    )
                    if (peer.is_multicast or peer.is_unspecified or any(peer == a.ip for a in attached)
                            or (attached_count != 1 and peer not in loopbacks)):
                        raise ValueError(f"neighbor {peer} needs one connected IPv4 interface or an authored loopback")
                    if attached_count == 0:
                        indirect_peers.add(args[0])
                    if args[0] in peers:
                        raise ValueError(f"duplicate remote-as for neighbor {peer}")
                    peers.add(args[0])
            elif command == "timers":
                for value in args:
                    in_range(value, 65535)
            elif command == "local-preference":
                if int(args[0]) > 4294967295:
                    raise ValueError("invalid local preference")
            elif command in {"update-source", "connect", "advertisement"}:
                references.append((location, args[0], peers, "neighbor"))
                if command == "update-source" and (
                        "lo" not in interfaces or ipaddress.IPv4Address(args[0]) not in loopbacks):
                    raise ValueError("unsupported loopback peering without local and remote authored loopbacks")
                if command == "update-source":
                    loopback_sources.add(args[0])
                if command == "connect":
                    in_range(args[1], 65535)
                if command == "advertisement" and int(args[1]) > 600:
                    raise ValueError("advertisement-interval exceeds 600")
            elif command == "router-id":
                router_id = ipaddress.IPv4Address(args[0])
                if router_id.is_multicast or router_id.is_unspecified:
                    raise ValueError("BGP router ID must be an IPv4 unicast address")
            elif command == "network":
                network = ipaddress.IPv4Network(args[0])
                if not any(network == address.network for address in attached):
                    raise ValueError(f"network {network} needs a connected IPv4 prefix")
            elif command in {"description", "neighbor", "neighbor-policy"}:
                references.append((location, args[0], peers, "neighbor"))
                if command == "neighbor" and args[1] == "activate":
                    activated.add(args[0])
                if command == "neighbor-policy":
                    references.append((location, args[1], route_maps, "route-map"))
        except ValueError as error:
            raise ValueError(f"{location}: {error}") from error
        output.append(" " * (DEPTH[context] + (command in BODY)) + line)
        if command in {"route-map", "router", "address-family"}:
            contexts.append(command)
        elif command in {"exit", "exit-address-family"}:
            contexts.pop()
    required = {"router", "router-id", "disable-default", "address-family"}
    if contexts != ["global"] or not required.issubset(singleton) or not peers:
        raise ValueError(f"{label}: expected a closed IPv4 unicast BGP configuration")
    for location, name, defined, kind in references:
        if name not in defined:
            raise ValueError(f"{location}: undefined {kind} {name}")
    if not indirect_peers.issubset(loopback_sources):
        raise ValueError(f"{label}: nonconnected neighbors require update-source lo")
    if peers != activated:
        raise ValueError(f"{label}: every BGP neighbor must be explicitly activated")
    return "\n".join(output) + "\n"
