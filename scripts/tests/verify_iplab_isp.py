#!/usr/bin/env python3
"""Verify ISP export policy, both customer BFD triangles, and two eBGP restart captures."""

import argparse
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
from shlex import quote
from xml.etree import ElementTree

from verify_iplab_static import generate, report


def vty(node, cmd):
    return f"vtysh -N mnr-bgp-isp-lab-{node} -c {quote(cmd)}"


def read_json(node, cmd, body):
    script = "import json,sys\nd=json.load(sys.stdin)\nprint(json.dumps(d))\n" + body
    return f"{vty(node, cmd + ' json')} | python3 -c {quote(script)}"


def eventually(command, attempts=20):
    return f"for i in $(seq 1 {attempts}); do if sh -ec {quote(command)}; then exit 0; fi; sleep .5; done; exit 1"


def capture(device):
    return (
        f"cd /artifacts/live; tcpdump --immediate-mode -Un -Z root -s 65535 -i {device} "
        f"-w {device}.pcap 'tcp port 179' </dev/null >/dev/null 2>{device}.log & "
        f"echo $! > {device}.pid; for i in $(seq 1 30); do grep -q 'listening on' {device}.log "
        "&& exit 0; sleep .1; done; exit 1"
    )


def stop(device):
    return (
        f"cd /artifacts/live; kill -INT $(cat {device}.pid); for i in $(seq 1 30); do "
        f"grep -Eq 'packets? captured' {device}.log && test -s {device}.pcap && exit 0; sleep .1; done; exit 1"
    )


def checks():
    yield (
        "isp1",
        "isp-neighbors",
        eventually(
            read_json(
                "isp1",
                "show ip bgp summary",
                "p=d['ipv4Unicast']['peers']; assert set(p)=={'203.0.113.0','203.0.113.9','203.0.113.12'}\n"
                "assert all(r['state']=='Established' and r['pfxRcd']>0 for r in p.values())",
            )
        ),
    )
    for node in ("r1", "r11", "r12", "r2", "r21", "r22"):
        yield (
            node,
            f"bfd-{node}",
            eventually(
                read_json(
                    node,
                    "show bfd peers",
                    "assert len(d)==2 and all(p['status']=='up' and p['remote-id'] for p in d)",
                )
            ),
        )
    yield (
        "r1",
        "customer-bgp",
        eventually(
            read_json(
                "r1",
                "show ip bgp",
                """
r=d['routes']
assert r['0.0.0.0/0'][0]['path']=='65001'
assert all(r[f'192.168.{s}.0/24'][0]['path']=='65001 65002 65020' for s in (21,22))
assert all(r[f'198.18.{i}.0/24'][0]['path']=='65001 4200' for i in range(24))
assert all(r[f'192.168.{s}.0/24'][0]['nexthops'][0]['ip']=='0.0.0.0' for s in (11,12))
assert not any('4201' in p['path'].split() for paths in r.values() for p in paths)
""",
            )
        ),
    )
    ping = "ping -n -c 3 -i .2 -W 1 192.168.21.100 | grep -F '3 packets transmitted, 3 received'"
    yield "h11", "cross-customer-ping", ping
    yield "r1", "start-customer-capture", capture("r1-eth0")
    yield "r1", "ambient-keepalives", "sleep 4"
    yield "r1", "clear-customer-session", vty("r1", "clear ip bgp *")
    yield (
        "r1",
        "customer-reestablished",
        eventually(
            read_json(
                "r1", "show ip bgp", "assert d['routes']['192.168.21.0/24'][0]['path']=='65001 65002 65020'"
            )
        ),
    )
    yield (
        "r1",
        "reject-own-as",
        read_json(
            "r1",
            "show ip bgp 192.168.11.0/24",
            "assert len(d['paths'])==1 and d['paths'][0]['aspath']['length']==0",
        ),
    )
    yield "r1", "stop-customer-capture", stop("r1-eth0")
    yield "isp1", "start-provider-capture", capture("isp1-eth1")
    yield "isp1", "clear-provider-peer", vty("isp1", "clear ip bgp 203.0.113.9")
    yield (
        "isp1",
        "provider-reestablished",
        eventually(
            read_json(
                "isp1",
                "show ip bgp 192.168.21.0/24",
                "assert any(p['aspath']['string']=='65002 65020' for p in d['paths'])",
            )
        ),
    )
    yield "isp1", "stop-provider-capture", "sleep 1; " + stop("isp1-eth1")
    yield "h11", "restored-ping", ping
    # A local link fault exercises the BFD/OSPF backup without resetting inter-AS sessions.
    yield "r1", "cut-bfd-link", "ip link set r1-eth1 down"
    yield (
        "r1",
        "bfd-failover",
        eventually(
            read_json(
                "r1",
                "show bfd peers",
                "p={x['peer']:x['status'] for x in d}; assert p.get('10.10.0.2')!='up' and p['10.10.1.2']=='up'",
            )
        ),
    )
    yield "h11", "bfd-backup-ping", eventually(ping)
    yield "r1", "restore-bfd-link", "ip link set r1-eth1 up"
    yield (
        "r1",
        "bfd-recovered",
        eventually(
            read_json("r1", "show bfd peers", "assert len(d)==2 and all(p['status']=='up' for p in d)")
        ),
    )


def decode(path):
    pdml = subprocess.check_output(["tshark", "-n", "-r", path, "-Y", "bgp", "-T", "pdml"], timeout=30)

    def values(node, field):
        return [f.get("show") for f in node.iter("field") if f.get("name") == field]

    messages = []
    for packet in ElementTree.fromstring(pdml).findall("packet"):
        for proto in packet.findall("proto[@name='bgp']"):

            def first(field):
                return next(iter(values(proto, field)), None)

            attr = "bgp.update.path_attribute."
            messages.append(
                {
                    "frame": int(values(packet, "frame.number")[0]),
                    "src": values(packet, "ip.src")[0],
                    "time": float(values(packet, "frame.time_epoch")[0]),
                    "kind": first("bgp.type"),
                    "asn": first("bgp.open.myas"),
                    "hold": first("bgp.open.holdtime"),
                    "id": first("bgp.open.identifier"),
                    "major": first("bgp.notify.major_error"),
                    "cease": first("bgp.notify.minor_error_cease"),
                    "origin": first(attr + "origin"),
                    "next": first(attr + "next_hop"),
                    "localpref": first(attr + "local_pref"),
                    "med": first(attr + "multi_exit_disc"),
                    "path": values(proto, attr + "as_path_segment.as4")
                    or values(proto, attr + "as_path_segment.as2"),
                    "nlri": [
                        f"{ip}/{n}"
                        for ip, n in zip(
                            values(proto, "bgp.nlri_prefix"), values(proto, "bgp.prefix_length"), strict=True
                        )
                    ],
                }
            )
    if not messages:
        raise ValueError(f"{path}: no decoded BGP messages")
    return messages


def wire_observations(run):
    cust, peer = (decode(run / (dev + ".pcap")) for dev in ("r1-eth0", "isp1-eth1"))
    events = {
        x.get("step_id"): x
        for x in map(json.loads, (run / "events.jsonl").read_text().splitlines())
        if x.get("event") == "step"
    }
    reset = events["clear-customer-session"]["started_at_ms"] / 1000
    r1, isp = "203.0.113.12", "203.0.113.13"
    windows = {
        src: [x["time"] for x in cust if x["src"] == src and x["kind"] == "4" and x["time"] < reset]
        for src in (r1, isp)
    }
    after = [x for x in cust if x["time"] >= reset]
    updates = [x for x in after if x["kind"] == "2" and x["nlri"]]
    own = {p for x in updates if x["src"] == isp and x["path"] == ["65001", "65010"] for p in x["nlri"]}
    peer_updates = [
        x
        for x in peer
        if x["kind"] == "2"
        and x["nlri"]
        and x["time"] >= events["clear-provider-peer"]["started_at_ms"] / 1000
    ]
    directions = [
        ("203.0.113.8", ["65001", "65010"], {11, 12}),
        ("203.0.113.9", ["65002", "65020"], {21, 22}),
    ]
    reset_index = next(
        (
            i
            for i, x in enumerate(after)
            if x["src"] == r1 and x["kind"] == "3" and x["major"] == "6" and x["cease"] == "9"
        ),
        None,
    )

    def ordered_handshake(src, asn, rid):
        if reset_index is None:
            return False
        source = [x for x in after[reset_index + 1 :] if x["src"] == src]
        for i, message in enumerate(source):
            if message["kind"] != "1" or (message["asn"], message["hold"], message["id"]) != (asn, "3", rid):
                continue
            following = [x["kind"] for x in source[i + 1 :]]
            if "4" in following and "2" in following[following.index("4") + 1 :]:
                return True
        return False

    observations = {
        "keepalive": all(any(0.6 < b - a < 1.6 for a, b in zip(ts, ts[1:])) for ts in windows.values()),
        "handshake": ordered_handshake(r1, "65010", "192.0.2.1")
        and ordered_handshake(isp, "65001", "203.0.113.100"),
        "coalesced": any(
            sum(x["frame"] == y["frame"] and x["src"] == isp for y in updates) > 1
            for x in updates
            if x["src"] == isp
        ),
        "attributes": any(
            x["src"] == isp
            and x["origin"] == "0"
            and x["path"] == ["65001", "65002", "65020"]
            and x["next"] == isp
            and "192.168.21.0/24" in x["nlri"]
            for x in updates
        )
        and any("0.0.0.0/0" in x["nlri"] and x["src"] == isp and x["med"] == "0" for x in updates),
        "no-localpref": bool(updates) and all(x["localpref"] is None for x in after if x["kind"] == "2"),
        "own-networks": {"192.168.11.0/24", "192.168.12.0/24"} <= own,
        "isp-exports": all(
            {p for x in peer_updates if x["src"] == src for p in x["nlri"]}
            == {f"192.168.{i}.0/24" for i in nets}
            and all(x["path"] == aspath for x in peer_updates if x["src"] == src)
            for src, aspath, nets in directions
        ),
    }
    return {"observations": observations, "messages": {"customer": cust, "provider": peer}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", type=Path)
    parser.add_argument("--check-run", type=Path)
    args = parser.parse_args()
    if args.check_run and not args.paths:
        output = io.StringIO()
        with redirect_stdout(output):
            rc = report(args.check_run, checks)
        result = json.loads(output.getvalue())
        if rc == 0:
            result["wire"] = wire_observations(args.check_run)
        print(json.dumps(result, indent=2))
        return rc
    if args.check_run or len(args.paths) != 2:
        parser.error("supply scenario and output or --check-run DIR")
    generate(*args.paths, "bgp-isp-lab", checks)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
