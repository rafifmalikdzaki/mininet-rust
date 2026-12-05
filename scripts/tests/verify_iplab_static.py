#!/usr/bin/env python3
"""Exercise the pinned IPLab static routing guide and report each observed capability."""

import argparse
import json
from pathlib import Path
from shlex import quote


def checks():
    """Return (node, check ID, shell assertion) in the order of the lesson."""
    for side in (1, 2):
        peer = 3 - side
        router = f"r{side}"
        host = f"h{side}"
        for family, subnet, transit in (
            (4, f"192.168.{side}.", "10.10.1."),
            (6, f"2001:db8:{side}::", "2001:db8:10::"),
        ):
            remote = f"192.168.{peer}.0/24" if family == 4 else f"2001:db8:{peer}::/64"
            lan_bits, transit_bits = (24, 30) if family == 4 else (64, 64)
            for node, port, address in (
                (host, 0, f"{subnet}2/{lan_bits}"),
                (router, 0, f"{subnet}1/{lan_bits}"),
                (router, 1, f"{transit}{side}/{transit_bits}"),
            ):
                device = f"{node}-eth{port}"
                yield node, f"address-{device}-v{family}", (
                    f"ip -{family} -o address show dev {device} | grep -F ' {address} '"
                )
            yield host, f"default-{host}-v{family}", (
                f"ip -{family} route show default | grep -F 'default via {subnet}1 dev {host}-eth0'"
            )
            yield router, f"static-route-{router}-v{family}", (
                f"ip -{family} route show exact {remote} | "
                f"grep -F 'via {transit}{peer} dev {router}-eth1'"
            )
            table = "ip" if family == 4 else "ipv6"
            yield router, f"vtysh-routes-{router}-v{family}", (
                f"vtysh -N mnr-static-lab-{router} -c 'show {table} route' | grep -F 'S>* {remote}' | "
                f"grep -F 'via {transit}{peer}, {router}-eth1'"
            )

    yield from pings("before")
    for family, hops in (
        (4, ("192.168.1.1", "10.10.1.2", "192.168.2.2")),
        (6, ("2001:db8:1::1", "2001:db8:10::2", "2001:db8:2::2")),
    ):
        command = f"trace=$(traceroute -{family} -n -w 1 -q 1 -m 4 {hops[-1]}); echo \"$trace\""
        for index, hop in enumerate(hops, 1):
            command += (f"; echo \"$trace\" | awk -v hop={index} -v addr={hop} "
                        "'$1 == hop && $2 == addr { found=1 } END { exit !found }'")
        yield "h1", f"traceroute-v{family}", command

    for state in ("down", "up"):
        for router in ("r1", "r2"):
            device = f"{router}-eth1"
            yield router, f"transit-{state}-{router}", (
                f"ip link set dev {device} {state}; ip -o link show dev {device}; "
                f"up=$(ip -o link show up dev {device}); "
                f"test {'-n' if state == 'up' else '-z'} \"$up\""
            )
        yield from pings("cut" if state == "down" else "restored")

    for side in (1, 2):
        router = f"r{side}"
        peer = 3 - side
        for family, prefix, gateway in (
            (4, f"192.168.{peer}.0/24", f"10.10.1.{peer}"),
            (6, f"2001:db8:{peer}::/64", f"2001:db8:10::{peer}"),
        ):
            yield router, f"restored-route-{router}-v{family}", (
                f"ip -{family} route show exact {prefix} | "
                f"grep -F 'via {gateway} dev {router}-eth1' && "
                f"vtysh -N mnr-static-lab-{router} -c 'show {'ip' if family == 4 else 'ipv6'} route' | "
                f"grep -F 'S>* {prefix}' | grep -F 'via {gateway}, {router}-eth1'"
            )
        yield router, f"vtysh-interfaces-{router}", (
            f"state=$(vtysh -N mnr-static-lab-{router} -c 'show interface'); echo \"$state\"; "
            + "; ".join(f"echo \"$state\" | grep -F 'Interface {router}-eth{port} is up'"
                        for port in (0, 1))
        )
        yield router, f"vtysh-config-{router}", (
            f"config=$(vtysh -N mnr-static-lab-{router} -c 'show running-config'); echo \"$config\"; "
            f"echo \"$config\" | grep -Fx 'ip route 192.168.{peer}.0/24 10.10.1.{peer}'; "
            f"echo \"$config\" | grep -Fx 'ipv6 route 2001:db8:{peer}::/64 2001:db8:10::{peer}'"
        )


def pings(phase):
    for side in (1, 2):
        peer = 3 - side
        for family, target in ((4, f"192.168.{peer}.2"), (6, f"2001:db8:{peer}::2")):
            command = f"ping -{family} -n -i 0.2 -c 3 -W 1 {target}"
            if phase == "cut":
                # Only status 1 with actual transmitted packets proves loss.
                assertion = (f"rc=0; reply=$({command}) || rc=$?; echo \"$reply\"; test \"$rc\" = 1; "
                             "echo \"$reply\" | grep -F '3 packets transmitted, 0 received'")
            else:
                assertion = (f"reply=$({command}); echo \"$reply\"; echo \"$reply\" | "
                             "grep -F '3 packets transmitted, 3 received'")
            if phase == "restored":
                # Zebra reinstalls routes asynchronously when both links are up.
                assertion = (f"for attempt in 1 2 3 4 5; do echo attempt=$attempt; "
                             f"if sh -ec {quote(assertion)}; then exit 0; fi; sleep 1; done; exit 1")
            yield f"h{side}", f"ping-{phase}-h{side}-v{family}", assertion


def generate(scenario_path, output, scenario_name="static-lab", lesson_checks=checks, timeouts=None):
    scenario = json.loads(scenario_path.read_text())
    if scenario["name"] != scenario_name:
        raise ValueError(f"expected the pinned {scenario_name} scenario")
    for node, identifier, assertion in lesson_checks():
        marker = f"IPLAB_CHECK {identifier}"
        # Collect all outcomes even when a missing command or a failed recovery
        # would otherwise stop the runner before a different family is tested.
        command = (f"if LC_ALL=C sh -ec {quote(assertion)}; then echo '{marker} pass'; "
                   f"else echo '{marker} fail'; fi")
        step = {"node": node, "id": identifier, "command": command}
        if timeouts and identifier in timeouts:
            step["timeout_secs"] = timeouts[identifier]
        scenario["steps"].append(step)
    with output.open("x", encoding="utf-8") as f:
        json.dump(scenario, f, indent=2)
        f.write("\n")


def report(run, lesson_checks=checks):
    checks_by_id = {identifier: "missing" for _, identifier, _ in lesson_checks()}
    events = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()]
    for event in events:
        identifier = event.get("step_id")
        if event["event"] != "step" or identifier not in checks_by_id:
            continue
        stem = f"{event['index']:04}-attempt-{event['attempt']:04}"
        output = (run / "steps" / f"{stem}.stdout").read_text().splitlines()
        checks_by_id[identifier] = (
            "pass" if event["success"] and output[-1:] == [f"IPLAB_CHECK {identifier} pass"] else "fail"
        )
    complete = bool(events and events[-1]["event"] == "finish" and events[-1]["success"])
    passed = complete and all(value == "pass" for value in checks_by_id.values())
    print(json.dumps({"complete": complete, "passed": passed, "checks": checks_by_id}, indent=2))
    return 0 if passed else 1


def main(scenario_name="static-lab", lesson_checks=checks, description=__doc__, *, timeouts=None):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("scenario", type=Path, nargs="?")
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--check-run", type=Path)
    args = parser.parse_args()
    if args.check_run is not None:
        if args.scenario or args.output:
            parser.error("--check-run takes only a completed run directory")
        return report(args.check_run, lesson_checks)
    if not args.scenario or not args.output:
        parser.error(f"provide the imported {scenario_name} scenario and a new output file")
    generate(args.scenario, args.output, scenario_name, lesson_checks, timeouts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
