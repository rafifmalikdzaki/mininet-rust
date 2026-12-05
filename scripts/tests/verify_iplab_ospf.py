#!/usr/bin/env python3
"""Add live assertions to a converted, pinned IPLab ospf-lab scenario."""

import argparse
from itertools import permutations, product
import json
from pathlib import Path


def ospf_steps():
    core_ids = {area: f"{area}.{area}.{area}.{area}" for area in range(1, 4)}
    for area, core_id in core_ids.items():
        leaves = [f"{area}.{area}.{area}.{area}{leaf}" for leaf in (1, 2)]
        peer_cores = [peer for region, peer in core_ids.items() if region != area]
        core_neighbors = [(peer, "Full/DROther") for peer in leaves]
        core_neighbors.extend((peer, "Full/-") for peer in peer_cores)
        for node, expected in (
            (f"r{area}", core_neighbors),
            (f"r{area}1", [(core_id, "Full/DR"), (leaves[1], "2-Way/DROther")]),
            (f"r{area}2", [(core_id, "Full/DR"), (leaves[0], "2-Way/DROther")]),
        ):
            vtysh = f"vtysh -N mnr-ospf-lab-{node}"
            commands = [
                "set -e",
                f"neighbors=$({vtysh} -c 'show ip ospf neighbor')",
                "printf '%s\\n' \"$neighbors\"",
            ]
            for peer, state in expected:
                router_id = peer.replace(".", "[.]")
                commands.append(f"printf '%s\\n' \"$neighbors\" | "
                                f"grep -Eq '^{router_id}[[:space:]].*{state}[[:space:]]'")
            commands.extend([
                f"interfaces=$({vtysh} -c 'show ip ospf interface')",
                "printf '%s\\n' \"$interfaces\"",
                f"printf '%s\\n' \"$interfaces\" | grep -F 'Area 0.0.0.{area}'",
                "printf '%s\\n' \"$interfaces\" | grep -F 'Hello 1s, Dead 3s'",
                f"routes=$({vtysh} -c 'show ip ospf route')",
                "printf '%s\\n' \"$routes\"",
            ])
            if node == f"r{area}":
                commands.append("printf '%s\\n' \"$interfaces\" | grep -F 'State DR, Priority 255'")
                commands.append("printf '%s\\n' \"$interfaces\" | grep -F 'Area 0.0.0.0'")
            else:
                commands.append("printf '%s\\n' \"$interfaces\" | grep -F 'State DROther, Priority 0'")
                commands.append("printf '%s\\n' \"$interfaces\" | grep -F 'No Hellos (Passive interface)'")
            for region in core_ids.keys() - {area}:
                prefix = f"172.{15 + region}.0.0/22"
                commands.extend([
                    f"printf '%s\\n' \"$routes\" | grep -F 'N IA {prefix}'",
                    f"ip -4 route show exact {prefix} | grep -w 'ospf'",
                ])
            yield {"id": f"ospf-{node}", "node": node, "retry_secs": 60,
                   "command": "; ".join(commands)}


def ping_steps():
    for source_area, dest_area in permutations(range(1, 4), 2):
        for source_client, dest_client in product((1, 2), repeat=2):
            source = f"c{source_area}{source_client}"
            dest = f"c{dest_area}{dest_client}"
            address = f"172.{15 + dest_area}.{dest_client}.2"
            yield {"id": f"ping-{source}-{dest}", "node": source,
                   "command": f"ping -n -c 3 -i 0.2 -W 2 {address}",
                   "expect_stdout": "3 received"}


def lesson_steps(traceroute):
    # Check the control plane separately from the kernel's forwarding decision.
    def show(node, command):
        return f"vtysh -N mnr-ospf-lab-{node} -c '{command}'"

    def probe(node, name, command, retry=0):
        return {"node": node, "id": name, "command": command, "retry_secs": retry}

    def inspect(node, name, command, checks):
        parts = ["set -e", f"result=$({show(node, command)})", 'printf "%s\\n" "$result"']
        parts.extend(f'printf "%s\\n" "$result" | {check}' for check in checks)
        return probe(node, name, "; ".join(parts), retry=30)

    yield inspect("r11", "lan-designated-router", "show ip ospf interface r11-eth0", [
        "grep -F 'State DROther, Priority 0'",
        "grep -F 'Designated Router (ID) 1.1.1.1 Interface Address 172.16.0.1/'",
    ])
    yield inspect("r11", "leaf-route-classes", "show ip ospf route", [
        f"awk '$1 == \"N\" && $2 == \"172.16.{n}.0/24\" {{seen=1}} END {{exit !seen}}'"
        for n in range(3)
    ] + [f"grep -F 'N IA 10.10.{n}.0/30'" for n in (1, 2, 3)])
    yield inspect("r1", "abr-areas", "show ip ospf", [
        "grep -F 'This router is an ABR'", "grep -F 'Area ID: 0.0.0.0 (Backbone)'",
        "grep -F 'Area ID: 0.0.0.1'", "grep -F 'Number of areas attached to this router: 2'",
    ])
    yield inspect("r11", "internal-area", "show ip ospf", [
        "grep -F 'Number of areas attached to this router: 1'", "grep -F 'Area ID: 0.0.0.1'",
    ])
    yield inspect("r11", "internal-border-router", "show ip ospf border-routers", [
        "grep -E '^R[[:space:]]+1[.]1[.]1[.]1[[:space:]].*area: 0[.]0[.]0[.]1, ABR'",
        "grep -F 'via 172.16.0.1, r11-eth0'",
    ])

    def router_lsas(area, router_ids):
        # Only count router LSAs in this area's block of the displayed database.
        expected = ",".join(sorted(router_ids))
        return (f"""awk '/Link States/ {{ inside = index($0, "Router Link States (Area {area})") }} """
                """inside && $1 ~ /^[0-9]/ { print $1 }' | sort | paste -sd, - """
                f"| grep -Fx '{expected}'")

    def summary_lsas(area, prefixes):
        expected = ",".join(sorted(prefixes))
        return (f"""awk '/Link States/ {{ inside = index($0, "Summary Link States (Area {area})") }} """
                """inside && $1 ~ /^[0-9]/ { print $NF }' | sort | paste -sd, - """
                f"| grep -Fx '{expected}'")

    yield inspect("r1", "area-databases", "show ip ospf database", [
        router_lsas("0.0.0.0", ["1.1.1.1", "2.2.2.2", "3.3.3.3"]),
        router_lsas("0.0.0.1", ["1.1.1.1", "1.1.1.11", "1.1.1.12"]),
        summary_lsas("0.0.0.0", [f"172.{n}.0.0/22" for n in (16, 17, 18)]),
        summary_lsas("0.0.0.1", [f"10.10.{n}.0/30" for n in (1, 2, 3)]
                     + ["172.17.0.0/22", "172.18.0.0/22"]),
        "grep -F 'Summary Link States (Area 0.0.0.0)'", "grep -F 'Net Link States (Area 0.0.0.1)'",
        """awk '$1 == "172.16.0.1" && $2 == "1.1.1.1" { found=1 } END { exit !found }'""",
    ])
    yield inspect("r11", "leaf-database", "show ip ospf database", [
        router_lsas("0.0.0.1", ["1.1.1.1", "1.1.1.11", "1.1.1.12"]),
        """awk '/Link States/ && $0 !~ /Area 0[.]0[.]0[.]1[)]/ { exit 1 }'""",
    ])
    yield inspect("r2", "summary-suppression", "show ip route ospf", [
        *[f"grep -F '172.17.{n}.0/24'" for n in (0, 1, 2)],
        "grep -F '172.16.0.0/22'", "grep -F '172.18.0.0/22'",
        "grep -F '172.17.0.0/22' | grep -F 'blackhole'",
        """awk '$2 == "172.16.1.0/24" || $2 == "172.16.2.0/24" { exit 1 }'""",
    ])

    def next_hop(name, hop, port):
        zebra = show("r1", "show ip route 172.17.0.0/22")
        return probe("r1", name, f"set -e; {zebra} | grep -F '* {hop}, via r1-eth{port},'; "
                     f"ip -4 route show exact 172.17.0.0/22 proto ospf | grep -F 'via {hop} dev r1-eth{port}'",
                     retry=45)

    def trace(name, destination, hops):
        command = f"traceroute -n -w 1 -q 1 -m 12 {destination}"
        # Compare numbered hop addresses, excluding the destination in the banner.
        return probe("c11", name, f'trace=$({command}) || exit $?; printf "%s\\n" "$trace"; '
                     f"""test "$(printf '%s\\n' "$trace" | awk '$1 ~ /^[0-9]+$/ {{print $2}}' | paste -sd, -)" = '{hops}'""",
                     retry=12)

    yield next_hop("direct-before-cut", "10.10.1.2", 1)
    if traceroute:
        yield trace("traceroute-area3", "172.18.2.2",
                    "172.16.1.1,172.16.0.1,10.10.2.2,172.18.0.32,172.18.2.2")
    yield probe("r1", "cut-backbone", "ip link set r1-eth1 down")
    yield next_hop("detour-via-r3", "10.10.2.2", 2)
    yield {"node": "c11", "id": "ping-on-detour", "command": "ping -n -c 3 -i 0.2 -W 2 172.17.1.2",
           "expect_stdout": "3 received", "retry_secs": 15}
    if traceroute:
        yield trace("traceroute-on-detour", "172.17.1.2",
                    "172.16.1.1,172.16.0.1,10.10.2.2,10.10.3.1,172.17.0.21,172.17.1.2")
    yield probe("r1", "restore-backbone", "ip link set r1-eth1 up")
    yield next_hop("direct-after-restore", "10.10.1.2", 1)
    yield inspect("r1", "neighbors-after-restore", "show ip ospf neighbor", [
        """awk 'index($3, "Full/") == 1 { full++ } END { exit !(full == 4) }'""",
    ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--traceroute", action="store_true",
                        help="also verify the lesson's two ordered traceroutes in an image with traceroute")
    args = parser.parse_args()
    if args.output.parent.resolve() != args.scenario.parent.resolve():
        parser.error("place the verification scenario alongside the original FRR sidecars")
    scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
    if scenario["name"] != "ospf-lab":
        parser.error("expected the pinned IPLab ospf-lab scenario")
    scenario["steps"].extend(ospf_steps())
    scenario["steps"].extend(lesson_steps(args.traceroute))
    scenario["steps"].extend(ping_steps())
    with args.output.open("x", encoding="utf-8") as output:
        output.write(json.dumps(scenario, indent=2) + "\n")


if __name__ == "__main__":
    main()
