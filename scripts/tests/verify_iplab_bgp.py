#!/usr/bin/env python3
"""Verify the three-AS IPLab lesson's OSPF, iBGP, eBGP and forwarding behavior."""

import argparse
from itertools import permutations
import json
from pathlib import Path
import subprocess
from xml.etree import ElementTree
from shlex import quote


def trace_step(identifier, exit_ip, border=False):
    checks = [
        "set -e",
        "t=$(traceroute -n -q 1 -w 1 -m 16 172.18.1.2)",
        'echo "$t"',
        f"""echo "$t" | awk '$1 == 2 && $2 == "{exit_ip}" {{ found=1 }} END {{ exit !found }}'""",
        """echo "$t" | awk '$1 ~ /^[0-9]+$/ && $2 == "172.18.1.2" { found=1 } END { exit !found }'""",
    ]
    if border:
        checks.append("""echo "$t" | awk '$1 == 3 && $2 == "10.0.3.2" { found=1 } END { exit !found }'""")
    return {"node": "c11", "id": identifier, "command": "; ".join(checks), "retry_secs": 20}


def filter_settings(phase):
    for node in ("c11", "c22", "c33", "r12"):
        yield {
            "node": node,
            "id": f"rpf-{phase}-{node}",
            "command": 'for f in /proc/sys/net/ipv4/conf/*/rp_filter; do echo "$f $(cat "$f")"; done',
        }


def steps():
    cross_as = {
        11: ("10.0.1.2", 65003),
        31: ("10.0.1.1", 65001),
        14: ("10.0.3.2", 65002),
        22: ("10.0.3.1", 65001),
        23: ("10.0.2.1", 65003),
        34: ("10.0.2.2", 65002),
    }
    for area in range(1, 4):
        for member in range(1, 5):
            num = 10 * area + member
            node = f"r{num}"
            prefix = f"172.{area + 15}.1."
            vty = f"vtysh -N mnr-bgp-lab-{node}"
            peers = {
                prefix + str(10 * area + other): 65000 + area for other in range(1, 5) if other != member
            }
            if num in cross_as:
                peer, asn = cross_as[num]
                peers[peer] = asn
            check = (
                "import json,sys; d=json.load(sys.stdin); print(json.dumps(d)); "
                "actual={p:v['remoteAs'] for p,v in d['peers'].items() if v['state']=='Established'}; "
                f"sys.exit(actual != {peers!r})"
            )
            yield {
                "id": f"bgp-{node}",
                "node": node,
                "retry_secs": 90,
                "command": f"{vty} -c 'show bgp ipv4 unicast summary json' | python3 -c {quote(check)}",
            }
            expected_ospf = (2, 3) if member in (1, 4) else (1, 4)
            expected_ids = " ".join(prefix + str(10 * area + peer) for peer in expected_ospf)
            yield {
                "id": f"ospf-{node}",
                "node": node,
                "retry_secs": 20,
                "command": f"set -e; ip -4 -o addr show dev lo | grep -F ' {prefix}{num}/32 '; "
                f"peers=$({vty} -c 'show ip ospf neighbor'); echo \"$peers\"; "
                'ids=$(echo "$peers" | awk \'$3=="Full/-" {print $1}\' | sort | xargs); '
                f'test "$ids" = {quote(expected_ids)}',
            }
    for src, dst in permutations(range(1, 4), 2):
        yield {
            "id": f"ping-{src}-{dst}",
            "node": f"c{src}{src}",
            "retry_secs": 25,
            "command": f"ping -c 2 -i 0.2 -W 2 172.{dst + 15}.1.2",
            "expect_stdout": "2 received",
        }
    check = (
        "import json,sys; d=json.load(sys.stdin); print(json.dumps(d)); "
        "sys.exit(not {'172.16.1.0/24','172.17.1.0/24','172.18.1.0/24'} <= d['routes'].keys())"
    )
    yield {
        "id": "r12-table",
        "node": "r12",
        "retry_secs": 30,
        "command": f"vtysh -N mnr-bgp-lab-r12 -c 'show ip bgp json' | python3 -c {quote(check)}",
    }
    for value, origin, path in [(100, "172.16.1.11", "65003"), (200, "172.16.1.14", "65002 65003")]:
        if value == 200:
            yield from filter_settings("inherited")
            yield trace_step("pre-policy-inherited", "10.1.2.2")
            # r12 has no reverse route to the inter-AS transit network. On
            # hosts defaulting to loose RPF, this ingress drops TTL responses.
            yield {
                "id": "trace-ingress-precondition",
                "node": "r12",
                "command": "set -e; test $(sysctl -n net.ipv4.conf.all.rp_filter) -eq 0; "
                "sysctl -w net.ipv4.conf.r12-eth1.rp_filter=0",
            }
            yield trace_step("pre-policy-normalized", "10.1.2.2")
            yield {
                "id": "baseline-rib-normalized",
                "node": "r12",
                "command": "vtysh -N mnr-bgp-lab-r12 -c 'show ip bgp 172.18.1.0/24 json'",
            }
            yield {
                "id": "normalized-neighbors",
                "node": "r12",
                "command": "set -e; vtysh -N mnr-bgp-lab-r12 -c 'show ip ospf neighbor'; "
                "vtysh -N mnr-bgp-lab-r12 -c 'show bgp ipv4 unicast summary json'",
            }
            yield {
                "id": "reset-peer-r14",
                "node": "r12",
                "command": "vtysh -N mnr-bgp-lab-r12 -c 'clear ip bgp 172.16.1.14'",
            }
            # Wait for r14 to re-advertise the AS65002 prefix before changing its policy.
            ready = (
                "import json,sys; d=json.load(sys.stdin); print(json.dumps(d)); "
                "sys.exit(not any(p['peer']['peerId']=='172.16.1.14' and p['locPrf']==100 "
                "for p in d.get('paths',[])))"
            )
            yield {
                "id": "baseline-readvertised",
                "node": "r12",
                "retry_secs": 30,
                "command": f"vtysh -N mnr-bgp-lab-r12 -c 'show ip bgp 172.17.1.0/24 json' | python3 -c {quote(ready)}",
            }
            yield {
                "id": "raise-local-pref",
                "node": "r14",
                "command": "vtysh -N mnr-bgp-lab-r14 -c 'conf t' -c 'route-map IMPORT-FROM-EBGP permit 10' "
                "-c 'set local-preference 200' -c end -c 'clear ip bgp 10.0.3.2 soft in'",
            }
        check = (
            "import json,sys; d=json.load(sys.stdin); print(json.dumps(d)); "
            "paths=[(p['peer']['peerId'],p['aspath']['string'],p['locPrf']) "
            "for p in d['paths'] if p.get('bestpath',{}).get('overall')]; "
            f"sys.exit(len(d['paths']) != 1 or paths != [{(origin, path, value)!r}])"
        )
        yield {
            "id": f"local-pref-{value}",
            "node": "r12",
            "retry_secs": 30,
            "command": f"vtysh -N mnr-bgp-lab-r12 -c 'show ip bgp 172.18.1.0/24 json' | python3 -c {quote(check)}",
        }
    yield {
        "id": "r14-forwarding",
        "node": "r14",
        "retry_secs": 15,
        "command": "ip -4 route get 172.18.1.2 | grep -F 'via 10.0.3.2'",
    }
    yield trace_step("preferred-trace", "10.1.1.2", border=True)
    yield from filter_settings("final")


def check_capture(run):
    """Decode each BGP message separately, including coalesced TCP segments."""
    events = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()]
    if not events or events[-1].get("event") != "finish" or not events[-1].get("success"):
        raise ValueError("incomplete runner events")
    completed = {e.get("step_id"): e for e in events if e.get("event") == "step" and e.get("success")}
    if {step["id"] for step in steps()} - completed.keys():
        raise ValueError("missing successful three-AS probes")

    def output(identifier):
        event = completed[identifier]
        return (run / "steps" / f"{event['index']:04}-attempt-{event['attempt']:04}.stdout").read_text()

    for node in ("r12", "c11", "c22", "c33"):
        before = dict(line.split() for line in output(f"rpf-inherited-{node}").splitlines())
        after = dict(line.split() for line in output(f"rpf-final-{node}").splitlines())
        if node == "r12":
            before["/proc/sys/net/ipv4/conf/r12-eth1/rp_filter"] = "0"
        if before != after:
            raise ValueError(f"unexpected rp_filter change on {node}")

    def path_signature(raw):
        return [
            (p["peer"]["peerId"], p["aspath"]["string"], p["locPrf"], p.get("bestpath", {}).get("overall"))
            for p in json.loads(raw)["paths"]
        ]

    if path_signature(output("local-pref-100")) != path_signature(output("baseline-rib-normalized")):
        raise ValueError("pre-policy r12 route changed after traceroute precondition")
    neighbors, raw = output("normalized-neighbors").split("{", 1)

    def full_peers(raw):
        return {line.split()[0] for line in raw.splitlines() if "Full/-" in line}

    def established(raw):
        return {
            key: value["remoteAs"]
            for key, value in json.loads(raw)["peers"].items()
            if value["state"] == "Established"
        }

    if full_peers(neighbors) != full_peers(output("ospf-r12")) or established("{" + raw) != established(
        output("bgp-r12")
    ):
        raise ValueError("pre-policy r12 neighbors changed after traceroute precondition")
    for kind in ("capture_ready", "capture_stopped"):
        if not any(
            e.get("event") == kind and e.get("node") == "r12" and e.get("interface") == "r12-eth1"
            for e in events
        ):
            raise ValueError(f"missing {kind} on r12-eth1")
    packets = subprocess.check_output(
        [
            "tshark",
            "-n",
            "-r",
            run / "capture.pcap",
            "-Y",
            "bgp && ip.src == 172.16.1.14 && ip.dst == 172.16.1.12",
            "-T",
            "pdml",
        ],
        timeout=60,
    )

    def values(proto, field):
        return [f.get("show") for f in proto.iter("field") if f.get("name") == field]

    updates = []
    keepalives = 0
    for packet in ElementTree.fromstring(packets).findall("packet"):
        for msg in packet.findall("proto[@name='bgp']"):
            kind = values(msg, "bgp.type")
            if kind == ["4"]:
                keepalives += 1
            if kind == ["2"]:
                attr = "bgp.update.path_attribute."
                updates.append(
                    {
                        "frame": values(packet, "frame.number"),
                        "epoch_ms": int(float(values(packet, "frame.time_epoch")[0]) * 1000),
                        "preference": values(msg, attr + "local_pref"),
                        "next_hop": values(msg, attr + "next_hop"),
                        "prefix": [
                            f"{ip}/{n}"
                            for ip, n in zip(
                                values(msg, "bgp.nlri_prefix"), values(msg, "bgp.prefix_length"), strict=True
                            )
                        ],
                        "as_path": values(msg, attr + "as_path_segment.as4")
                        or values(msg, attr + "as_path_segment.as2"),
                    }
                )
    observations = {"keepalives": keepalives, "updates": updates}

    def matches(update, pref, prefix, path):
        return (
            update["preference"] == [pref]
            and update["next_hop"] == ["172.16.1.14"]
            and prefix in update["prefix"]
            and update["as_path"] == path
        )

    reset = completed["reset-peer-r14"]["started_at_ms"]
    change = completed["raise-local-pref"]["started_at_ms"]
    low = [
        i
        for i, u in enumerate(updates)
        if reset <= u["epoch_ms"] <= change and matches(u, "100", "172.17.1.0/24", ["65002"])
    ]
    high = [
        i
        for i, u in enumerate(updates)
        if change <= u["epoch_ms"] and matches(u, "200", "172.18.1.0/24", ["65002", "65003"])
    ]
    if any(reset <= u["epoch_ms"] < change and "172.18.1.0/24" in u["prefix"] for u in updates):
        raise ValueError("r14 unexpectedly advertised the longer AS65003 path before raising LOCAL_PREF")
    if high:
        observations["first_changed_update_ms_after_command_start"] = updates[min(high)]["epoch_ms"] - change
    print(json.dumps(observations, indent=2))
    if not keepalives or not low or not high or min(low) >= max(high):
        raise ValueError("missing ordered baseline and changed BGP attributes or KEEPALIVE")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", type=Path, nargs="?")
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--check-run", type=Path)
    args = parser.parse_args()
    if args.check_run:
        check_capture(args.check_run)
        return
    if not args.scenario or not args.output:
        parser.error("supply input and output scenario paths")
    plan = json.loads(args.scenario.read_text())
    if plan["name"] != "bgp-lab":
        parser.error("requires the converted bgp-lab scenario")
    plan["steps"].extend(steps())
    plan["capture"] = {
        "node": "r12",
        "interface": "r12-eth1",
        "preset": "bgp",
        "start_step": "r12-table",
        "end_step": "preferred-trace",
    }
    with args.output.open("x") as out:
        json.dump(plan, out, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
