#!/usr/bin/env python3
"""Append runnable checks for the original IPLab bgp-path-lab scenario."""

import argparse
import json
from pathlib import Path
import shlex


PEERS = {
    "r1": {"10.10.0.2": 65002, "10.10.0.6": 65002},
    "r2": {"10.10.0.1": 65001, "10.10.0.10": 65002, "10.10.0.14": 65003},
    "r3": {"10.10.0.5": 65001, "10.10.0.9": 65002, "10.10.0.18": 65003},
    "r4": {"10.10.0.13": 65002, "10.10.0.17": 65002},
}
LEFT = ["192.168.0.0/24", "192.168.1.0/24"]
RIGHT = ["192.168.2.0/24", "192.168.3.0/24"]


def append_checks(scenario, allow_frr84_recovery=False, traceroute=False):
    def add(node, identifier, command, retry=0):
        scenario["steps"].append({
            "node": node, "id": identifier, "command": command, "retry_secs": retry,
        })

    def trace(node, identifier, destination):
        if traceroute:
            add(node, identifier, f"traceroute -n -m 6 -q 1 -w 2 {destination}")

    def vty(node, *commands, daemon="bgpd"):
        pathspace = f"mnr-{scenario['name']}-{node}"
        args = ["vtysh", "-N", pathspace, "-d", daemon]
        for command in commands:
            args.extend(["-c", command])
        return shlex.join(args)

    def config(node, identifier, *commands):
        add(node, identifier, vty(node, "configure terminal", *commands, "end"))

    def refresh(node, peer, direction, phase):
        add(node, f"refresh-{phase}-{node}-{direction}",
            vty(node, f"clear bgp ipv4 unicast {peer} soft {direction}"))

    def rib(node, identifier, prefix, fields):
        show = vty(node, f"show bgp ipv4 unicast {prefix} json")
        checks = [f"result=$({show})", 'printf "%s\\n" "$result"']
        checks.extend(
            f'printf "%s\\n" "$result" | grep -Eq {shlex.quote(pattern)}' for pattern in fields
        )
        add(node, identifier, "set -eu; " + "; ".join(checks), retry=45)

    def cleared_policy(field, phase):
        # Top-level path attributes differ from nested nexthop metrics.
        for index, prefix in enumerate(RIGHT):
            show = vty("r1", f"show bgp ipv4 unicast {prefix} json")
            check = ("import json, sys; paths=json.load(sys.stdin)['paths']; "
                     f"assert len(paths) == 2 and all({field!r} not in p for p in paths)")
            add("r1", f"{phase}-clear-{index}",
                f'out=$({show}) && printf "%s\\n" "$out" && '
                f'printf "%s\\n" "$out" | python3 -c {shlex.quote(check)}', retry=25)

    def route(node, identifier, prefix, *hops, retry=20):
        checks = [f"route=$(ip -4 route show exact {prefix} proto bgp)",
                  'printf "%s\\n" "$route"']
        checks.extend(f'printf "%s\\n" "$route" | grep -Fq "via {hop} "' for hop in hops)
        checks.append(f'test "$(printf "%s\\n" "$route" | grep -o "via " | wc -l)" -eq {len(hops)}')
        add(node, identifier, "set -eu; " + "; ".join(checks), retry=retry)

    for node, peers in PEERS.items():
        checks = [f'{vty(node, f"show bgp neighbors {peer}")} | grep -F "BGP state = Established"'
                  for peer in peers]
        add(node, f"peers-{node}", "set -eu; " + "; ".join(checks), retry=90)
        add(node, f"summary-{node}", vty(node, "show bgp ipv4 unicast summary json"))

    for node, prefixes, hops in [("r1", RIGHT, PEERS["r1"]), ("r4", LEFT, PEERS["r4"])]:
        for index, prefix in enumerate(prefixes):
            rib(node, f"baseline-{node}-{index}", prefix,
                [rf'"ip"[[:space:]]*:[[:space:]]*"{hop.replace(".", "[.]")}"' for hop in hops])
    for node, peers in PEERS.items():
        for index, peer in enumerate(peers):
            show = vty(node, f"show bgp ipv4 unicast neighbors {peer} advertised-routes json")
            add(node, f"advertised-{node}-{index}", show)

    trace("h3", "trace-return-baseline", "192.168.0.2")
    config("r1", "router-id-enable", "router bgp 65001", "bgp bestpath compare-routerid")
    refresh("r1", "*", "in", "router-id")
    route("r1", "router-id-r2", RIGHT[0], "10.10.0.2")
    rib("r1", "router-id-rib", RIGHT[0], [r'"selectionReason"[[:space:]]*:[[:space:]]*"Router ID"'])
    trace("h1", "trace-router-id", "192.168.2.2")
    config("r1", "router-id-restore", "router bgp 65001", "no bgp bestpath compare-routerid")

    config("r1", "localpref-enable", "route-map PREFER_R3 permit 10",
           "match ip address prefix-list PREFIX_FROM_EBGP", "set local-preference 200", "exit",
           "router bgp 65001", "address-family ipv4 unicast",
           "neighbor 10.10.0.6 route-map PREFER_R3 in")
    refresh("r1", "10.10.0.6", "in", "localpref")
    for index, prefix in enumerate(RIGHT):
        route("r1", f"localpref-r3-{index}", prefix, "10.10.0.6")
        rib("r1", f"localpref-rib-{index}", prefix, [r'"locPrf"[[:space:]]*:[[:space:]]*200'])
    trace("h1", "trace-localpref", "192.168.2.2")
    trace("h3", "trace-return-localpref", "192.168.0.2")
    config("r1", "localpref-restore", "router bgp 65001", "address-family ipv4 unicast",
           "neighbor 10.10.0.6 route-map IMPORT_EBGP in", "exit-address-family", "exit",
           "no route-map PREFER_R3")
    refresh("r1", "10.10.0.6", "in", "localpref-restore")

    cleared_policy("locPrf", "localpref")

    for node, peer, metrics in [("r2", "10.10.0.1", (50, 100)), ("r3", "10.10.0.5", (100, 50))]:
        config(node, f"med-enable-{node}", f"ip prefix-list H3_NET seq 5 permit {RIGHT[0]}",
               f"ip prefix-list H4_NET seq 5 permit {RIGHT[1]}", "route-map MED_TO_R1 permit 10",
               "match ip address prefix-list H3_NET", f"set metric {metrics[0]}", "exit",
               "route-map MED_TO_R1 permit 20", "match ip address prefix-list H4_NET",
               f"set metric {metrics[1]}", "exit", "route-map MED_TO_R1 permit 30", "exit",
               "router bgp 65002", "address-family ipv4 unicast",
               f"neighbor {peer} route-map MED_TO_R1 out")
        refresh(node, peer, "out", "med")
    for index, (prefix, hop) in enumerate(zip(RIGHT, PEERS["r1"])):
        route("r1", f"med-select-{index}", prefix, hop)
        rib("r1", f"med-rib-{index}", prefix,
            [rf'"metric"[[:space:]]*:[[:space:]]*{metric}' for metric in (50, 100)])
    trace("h1", "trace-med-h3", "192.168.2.2")
    trace("h1", "trace-med-h4", "192.168.3.2")
    for node, peer in [("r2", "10.10.0.1"), ("r3", "10.10.0.5")]:
        config(node, f"med-restore-{node}", "router bgp 65002", "address-family ipv4 unicast",
               f"neighbor {peer} route-map EXPORT_EBGP out", "exit-address-family", "exit",
               "no route-map MED_TO_R1", "no ip prefix-list H3_NET", "no ip prefix-list H4_NET")
        refresh(node, peer, "out", "med-restore")

    cleared_policy("metric", "med")
    show_zebra = vty("r4", f"show ip route {LEFT[0]}", daemon="zebra")
    add("r4", "multipath-baseline-config", vty("r4", "show running-config"))
    add("r4", "multipath-baseline-route", show_zebra)
    config("r4", "multipath-enable", "router bgp 65003", "address-family ipv4 unicast",
           "maximum-paths 2")
    route("r4", "multipath-two", LEFT[0], "10.10.0.13", "10.10.0.17")
    collect_bgp = vty("r4", "show bgp ipv4 unicast")
    add("r4", "multipath-bgp-display",
        f'table=$({collect_bgp}) && printf "%s\\n" "$table" && '
        """printf "%s\\n" "$table" | grep -E '^[* ]=[[:space:]].*10[.]10[.]0[.](13|17)([[:space:]]|$)'""",
        retry=25)
    add("r4", "multipath-zebra-display",
        f'route=$({show_zebra}) && printf "%s\\n" "$route" && '
        """printf "%s\\n" "$route" | grep -F '* 10.10.0.13, via r4-eth2' && """
        """printf "%s\\n" "$route" | grep -F '* 10.10.0.17, via r4-eth3'""",
        retry=25)
    if traceroute:
        # Make the guide's two fixed traceroutes reproducible. Linux normally
        # randomizes this per network namespace, so different tuples can
        # collide on one path. Leave the production IPLab conversion alone.
        add("r4", "multipath-seed",
            "set -e; sysctl -w net.ipv4.fib_multipath_hash_seed=1; "
            "ip route get 192.168.0.2 from 192.168.2.2 iif r4-eth0; "
            "ip route get 192.168.1.2 from 192.168.2.2 iif r4-eth0")
    trace("h3", "trace-ecmp-h1", "192.168.0.2")
    trace("h3", "trace-ecmp-h2", "192.168.1.2")
    trace("h4", "trace-ecmp-h4-h1", "192.168.0.2")
    trace("h4", "trace-ecmp-h4-h2", "192.168.1.2")
    if traceroute:
        add("r4", "multipath-seed-restore", "sysctl -w net.ipv4.fib_multipath_hash_seed=0")
    add("r4", "multipath-link-down", "ip link set r4-eth2 down")
    route("r4", "multipath-survivor", LEFT[0], "10.10.0.17")
    add("h3", "multipath-survivor-ping", "ping -n -c 3 -W 2 192.168.0.2", retry=15)
    trace("h3", "trace-survivor", "192.168.0.2")
    add("r4", "multipath-link-up", "ip link set r4-eth2 up")
    next_hops = ("10.10.0.13", "10.10.0.17")
    add("r4", "multipath-zebra-recovered",
        f'route=$({show_zebra}); printf "%s\\n" "$route"; '
        + " && ".join(f'printf "%s\\n" "$route" | grep -F "{hop}," | grep -Fvq inactive'
                         for hop in next_hops),
        retry=150)
    if allow_frr84_recovery:
        check_fib = f'ip -4 route show exact {LEFT[0]} proto bgp'
        set_keep = vty("r4", "configure terminal", "zebra nexthop-group keep 1", "end",
                       daemon="zebra")
        unset_keep = vty("r4", "configure terminal", "no zebra nexthop-group keep 1", "end",
                         daemon="zebra")
        max_paths = ["configure terminal", "router bgp 65003", "address-family ipv4 unicast"]
        single = vty("r4", *max_paths, "maximum-paths 1", "end")
        multiple = vty("r4", *max_paths, "maximum-paths 2", "end")
        add("r4", "multipath-fib-recovery-mode",
            f'set -eu; sleep 5; route=$({check_fib}); printf "%s\\n" "$route"; '
            'if test "$(printf "%s\\n" "$route" | grep -o "via " | wc -l)" -eq 2; '
            'then echo "FIB recovered without assistance"; '
            f'else echo "Applying FRR 8.4.4 nexthop group recovery"; '
            f'{set_keep}; {single}; sleep 3; {multiple}; fi')
        route("r4", "multipath-recovered", LEFT[0], *next_hops, retry=30)
        add("r4", "multipath-restore-zebra-keep", unset_keep)
    else:
        route("r4", "multipath-recovered", LEFT[0], *next_hops, retry=150)
    config("r4", "multipath-restore", "router bgp 65003", "address-family ipv4 unicast",
           "maximum-paths 1")
    add("r4", "multipath-single",
        f"""test "$(ip -4 route show exact {LEFT[0]} proto bgp | grep -o "via " | wc -l)" -eq 1""",
        retry=15)

    for source, destinations in [
        ("h1", (2, 3)), ("h2", (2, 3)), ("h3", (0, 1)), ("h4", (0, 1)),
    ]:
        for destination in destinations:
            add(source, f"ping-{source}-h{destination + 1}",
                f"ping -n -c 3 -W 2 192.168.{destination}.2", retry=15)


def verify_run(run, require_traceroute=False):
    def require(condition, message):
        if not condition:
            raise ValueError(message)

    events = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()]
    require(events[-1]["event"] == "finish" and events[-1]["success"], "runner failed")
    completed = {event["step_id"]: event for event in events
                 if event["event"] == "step" and event["success"] and "step_id" in event}

    def stdout(identifier):
        event = completed[identifier]
        stem = f"{event['index']:04}-attempt-{event['attempt']:04}"
        return (run / "steps" / f"{stem}.stdout").read_text()

    def result(identifier):
        return json.loads(stdout(identifier))

    transit_paths = {prefix: "65001" for prefix in LEFT} | {prefix: "65003" for prefix in RIGHT}
    for node, peers in PEERS.items():
        actual = result(f"summary-{node}")["peers"]
        require({peer: item["remoteAs"] for peer, item in actual.items()
                 if item["state"] == "Established"} == peers, f"{node}: unexpected peers")
        expected_routes = ({prefix: "" for prefix in LEFT} if node == "r1" else
                           {prefix: "" for prefix in RIGHT} if node == "r4" else transit_paths)
        for index, peer in enumerate(peers):
            routes = result(f"advertised-{node}-{index}")["advertisedRoutes"]
            require({prefix: item["path"] for prefix, item in routes.items()} == expected_routes,
                    f"{node} -> {peer}: unexpected advertisements")

    def paths(identifier):
        return {path["peer"]["peerId"]: path for path in result(identifier)["paths"]}

    def winner(choices):
        winners = [peer for peer, path in choices.items() if path.get("bestpath", {}).get("overall")]
        require(len(winners) == 1, f"expected a single best path, got {winners}")
        return winners[0]

    for node, remote_as in (("r1", 65003), ("r4", 65001)):
        prefixes = RIGHT if node == "r1" else LEFT
        for index, prefix in enumerate(prefixes):
            identifier = f"baseline-{node}-{index}"
            require(result(identifier)["prefix"] == prefix, f"{node}: unexpected prefix")
            choices = paths(identifier)
            require(set(choices) == set(PEERS[node]), f"{node} {prefix}: expected two paths")
            require(all(path["valid"] and path["peer"]["type"] == "external"
                        and path["aspath"]["string"] == f"65002 {remote_as}"
                        for path in choices.values()), f"{node} {prefix}: invalid AS paths")
            winner(choices)

    choices = paths("router-id-rib")
    require(winner(choices) == "10.10.0.2", "router-ID tie-break did not select r2")
    for index, preferred in enumerate(PEERS["r1"]):
        local = paths(f"localpref-rib-{index}")
        require(winner(local) == "10.10.0.6" and local["10.10.0.6"]["locPrf"] == 200,
                f"{RIGHT[index]}: LOCAL_PREF did not select r3")
        med = paths(f"med-rib-{index}")
        require(winner(med) == preferred and med[preferred]["metric"] == 50
                and sorted(path["metric"] for path in med.values()) == [50, 100],
                f"{RIGHT[index]}: MED did not select {preferred}")

    baseline_route = stdout("multipath-baseline-route")
    require(sum(f"{hop}," in baseline_route for hop in PEERS["r4"]) == 1,
            "expected one installed Zebra next hop before enabling multipath")
    for action in ("two", "survivor", "survivor-ping", "zebra-recovered", "recovered", "single"):
        require(f"multipath-{action}" in completed, f"missing multipath step {action}")
    require("3 packets transmitted, 3 received" in stdout("multipath-survivor-ping"),
            "expected three replies over the surviving path")
    for source, destinations in [("h1", (3, 4)), ("h2", (3, 4)), ("h3", (1, 2)), ("h4", (1, 2))]:
        for destination in destinations:
            require("3 packets transmitted, 3 received" in stdout(f"ping-{source}-h{destination}"),
                    f"{source} -> h{destination}: expected three replies")
    if require_traceroute or any(identifier.startswith("trace-") for identifier in completed):
        return_hops = set(PEERS["r4"])
        expected = {
            "trace-router-id": ("192.168.2.2", {"10.10.0.2"}),
            "trace-localpref": ("192.168.2.2", {"10.10.0.6"}),
            "trace-med-h3": ("192.168.2.2", {"10.10.0.2"}),
            "trace-med-h4": ("192.168.3.2", {"10.10.0.6"}),
            "trace-return-baseline": ("192.168.0.2", return_hops),
            "trace-return-localpref": ("192.168.0.2", return_hops),
            "trace-ecmp-h1": ("192.168.0.2", return_hops),
            "trace-ecmp-h2": ("192.168.1.2", return_hops),
            "trace-ecmp-h4-h1": ("192.168.0.2", return_hops),
            "trace-ecmp-h4-h2": ("192.168.1.2", return_hops),
            "trace-survivor": ("192.168.0.2", {"10.10.0.17"}),
        }
        second = {}
        for identifier, (destination, allowed) in expected.items():
            require(identifier in completed, f"missing completed traceroute {identifier}")
            hops = [line.split() for line in stdout(identifier).splitlines()]
            addresses = {int(row[0]): row[1] for row in hops
                         if len(row) >= 2 and row[0].isdigit()}
            require(addresses.get(2) in allowed and destination in addresses.values(),
                    f"{identifier}: unexpected traceroute {addresses}")
            second[identifier] = addresses[2]
        require(second["trace-return-baseline"] == second["trace-return-localpref"],
                "LOCAL_PREF on r1 changed the reverse flow through r4")
        print("Verified eleven end-host traces. ECMP transit hops from h3, then h4, to h1/h2:",
              second["trace-ecmp-h1"], second["trace-ecmp-h2"],
              second["trace-ecmp-h4-h1"], second["trace-ecmp-h4-h2"])
    print("Verified 5 sessions, 10 directional advertisements, 4 dual-path prefixes, "
          "router-ID, LOCAL_PREF, MED, multipath failover and recovery, and 8 directional pings")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", type=Path, nargs="?")
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--check-run", type=Path, help="check FRR JSON and steps in a completed run")
    parser.add_argument("--allow-frr84-recovery", action="store_true",
                        help="rebuild a stale Linux nexthop group after Zebra recovers")
    parser.add_argument("--traceroute", action="store_true",
                        help="exercise the guide's end-host traceroutes during policy changes")
    args = parser.parse_args()
    if args.check_run is not None:
        if args.scenario is not None:
            parser.error("--check-run takes only a completed run directory")
        verify_run(args.check_run, args.traceroute)
        return
    if args.scenario is None or args.output is None:
        parser.error("provide the imported scenario and a new output file")
    if args.scenario.resolve().parent != args.output.resolve().parent:
        parser.error("write the proof scenario next to the imported FRR sidecars")
    scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
    if scenario["name"] != "bgp-path-lab":
        parser.error("expected the imported bgp-path-lab scenario")
    append_checks(scenario, args.allow_frr84_recovery, args.traceroute)
    with args.output.open("x", encoding="utf-8") as file:
        file.write(json.dumps(scenario, indent=2) + "\n")


if __name__ == "__main__":
    main()
