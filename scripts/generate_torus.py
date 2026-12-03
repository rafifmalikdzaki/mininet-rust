#!/usr/bin/env python3
"""Generate a routed D09 torus scenario and its per-router FRR configs."""

import argparse
import json
from ipaddress import IPv4Interface
from pathlib import Path

ACCESS, EAST, WEST, SOUTH, NORTH = range(5)


def configure_interface(node, port, address):
    interface = f"{node}-eth{port}"
    return [
        f"ip -4 addr flush dev {interface}",
        f"ip -4 addr add {address} dev {interface}",
        f"ip link set {interface} up",
    ]


def ospf_config(node, router_id, addresses):
    lines = [f"hostname {node}", "!"]
    for port in (EAST, WEST, SOUTH, NORTH):
        lines.extend([
            f"interface {node}-eth{port}",
            " ip ospf network point-to-point",
            " ip ospf hello-interval 1",
            " ip ospf dead-interval 4",
            "!",
        ])
    lines.extend([
        "router ospf",
        f" ospf router-id {router_id}",
        " passive-interface lo",
        f" passive-interface {node}-eth{ACCESS}",
        f" network {router_id}/32 area 0.0.0.0",
    ])
    for port in sorted(addresses):
        network = IPv4Interface(addresses[port]).network
        lines.append(f" network {network} area 0.0.0.0")
    return "\n".join([*lines, "!", ""])


def readiness(name, expected_neighbors, route_ports):
    return {
        "node": "r00",
        "command": (
            "set -e; "
            f"neighbors=$(vtysh -N mnr-{name}-r00 -c 'show ip ospf neighbor'); "
            """printf '%s\\n' "$neighbors"; """
            f"""printf '%s\\n' "$neighbors" | awk '$3 ~ /^Full\\// {{n++}} END {{exit n != {expected_neighbors}}}'; """
            "route=$(ip -4 route get 10.1.1.2); "
            """printf '%s\\n' "$route"; """
            f"""printf '%s\\n' "$route" | grep -Eq ' dev r00-eth{route_ports} '; """
            "ip -4 route show exact 10.1.1.0/30"
        ),
        "timeout_secs": 5,
        "retry_secs": 30,
    }


def probes(phase, servers, addresses):
    for source in servers:
        targets = [str(IPv4Interface(addresses[node][0]).ip) for node in servers if node != source]
        yield {
            "node": source,
            "command": (
                f"result=0; for destination in {' '.join(targets)}; do "
                'if ping -n -c 1 -W 1 "$destination" >/dev/null; then '
                f"""printf '{phase} {source} %s pass\\n' "$destination"; else """
                f"""printf '{phase} {source} %s fail\\n' "$destination"; result=1; fi; """
                'done; exit "$result"'
            ),
            "timeout_secs": len(targets) + 5,
            "retry_secs": 10,
        }


def generate(side, output):
    name = f"d09-torus-{side}x{side}"
    cells = [(row, col) for row in range(side) for col in range(side)]
    routers = [f"r{row}{col}" for row, col in cells]
    servers = [f"s{row}{col}" for row, col in cells]
    nodes = [{"name": node, "kind": "host"} for node in routers + servers]
    address = {node: {} for node in routers + servers}
    links = []

    def add_link(a, b, port_a, port_b, subnet):
        links.append({"a": a, "b": b, "port_a": port_a, "port_b": port_b})
        address[a][port_a] = f"{subnet}.1/30"
        address[b][port_b] = f"{subnet}.2/30"

    for row, col in cells:
        router = f"r{row}{col}"
        add_link(router, f"r{row}{(col + 1) % side}", EAST, WEST, f"10.0.{len(links)}")
        add_link(router, f"r{(row + 1) % side}{col}", SOUTH, NORTH, f"10.0.{len(links)}")
    for index, (router, server) in enumerate(zip(routers, servers)):
        add_link(router, server, ACCESS, ACCESS, f"10.1.{index}")

    config_dir = output / "frr"
    output.mkdir(parents=True)
    config_dir.mkdir()
    steps = []
    for index, router in enumerate(routers, start=1):
        router_id = f"10.255.0.{index}"
        commands = ["set -e"]
        for port, ip in sorted(address[router].items()):
            commands.extend(configure_interface(router, port, ip))
        commands.extend([
            f"ip -4 addr add {router_id}/32 dev lo",
            "ip link set lo up",
            "sysctl -qw net.ipv4.ip_forward=1",
        ])
        steps.append({"node": router, "command": "; ".join(commands)})
        (config_dir / f"{router}.conf").write_text(
            ospf_config(router, router_id, address[router]), encoding="utf-8"
        )
    for index, server in enumerate(servers):
        commands = configure_interface(server, ACCESS, address[server][ACCESS])
        commands.append(f"ip -4 route replace default via 10.1.{index}.1")
        steps.append({"node": server, "command": "; ".join(["set -e", *commands])})
    for router in routers:
        steps.append({"node": router, "frr": {"protocol": "ospf", "config": f"frr/{router}.conf"}})

    steps.append(readiness(name, 4, "1"))
    steps.extend(probes("before", servers, address))
    steps.append({
        "node": "r00",
        "command": "set -e; ip link set r00-eth1 down; ip -o link show dev r00-eth1",
    })
    steps.append(readiness(name, 3, "[234]"))
    steps.extend(probes("after", servers, address))

    scenario = {"name": name, "nodes": nodes, "links": links, "steps": steps}
    (output / "scenario.json").write_text(json.dumps(scenario, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("size", type=int, choices=(4, 6), help="routers per row and column")
    parser.add_argument("output", type=Path, help="new directory for scenario.json and FRR configs")
    args = parser.parse_args()
    try:
        generate(args.size, args.output)
    except OSError as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
