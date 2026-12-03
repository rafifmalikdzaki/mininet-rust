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
        for node, peers, other_leaf in (
            (f"r{area}", leaves + peer_cores, None),
            (f"r{area}1", [core_id], leaves[1]),
            (f"r{area}2", [core_id], leaves[0]),
        ):
            vtysh = f"vtysh -N mnr-ospf-lab-{node}"
            commands = [
                "set -e",
                f"neighbors=$({vtysh} -c 'show ip ospf neighbor')",
                "printf '%s\\n' \"$neighbors\"",
            ]
            expected = [(peer, "Full/") for peer in peers]
            if other_leaf is not None:
                expected.append((other_leaf, "2-Way/DROther"))
            for peer, state in expected:
                router_id = peer.replace(".", "[.]")
                commands.append(f"printf '%s\\n' \"$neighbors\" | "
                                f"grep -Eq '^{router_id}[[:space:]].*{state}'")
            commands.extend([
                f"interfaces=$({vtysh} -c 'show ip ospf interface')",
                "printf '%s\\n' \"$interfaces\"",
                f"printf '%s\\n' \"$interfaces\" | grep -F 'Area 0.0.0.{area}'",
                "printf '%s\\n' \"$interfaces\" | grep -F 'Hello 1s, Dead 3s'",
                f"routes=$({vtysh} -c 'show ip ospf route')",
                "printf '%s\\n' \"$routes\"",
            ])
            if other_leaf is None:
                commands.append("printf '%s\\n' \"$interfaces\" | grep -F 'Area 0.0.0.0'")
            else:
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.parent.resolve() != args.scenario.parent.resolve():
        parser.error("place the verification scenario alongside the original FRR sidecars")
    scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
    if scenario["name"] != "ospf-lab":
        parser.error("expected the pinned IPLab ospf-lab scenario")
    scenario["steps"].extend(ospf_steps())
    scenario["steps"].extend(ping_steps())
    with args.output.open("x", encoding="utf-8") as output:
        output.write(json.dumps(scenario, indent=2) + "\n")


if __name__ == "__main__":
    main()
