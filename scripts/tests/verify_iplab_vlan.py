#!/usr/bin/env python3
"""Check VLAN forwarding and RSTP reconvergence in the pinned IPLab VLAN lesson."""

from pathlib import Path
from shlex import quote

from verify_iplab_static import main


def eventually(command):
    return (f"for i in $(seq 1 20); do if sh -ec {quote(command)}; then exit 0; fi; "
            "sleep 1; done; exit 1")


# The mount persists original pcaps, ping timestamps and per-capture diagnostics.
# A temporary path also permits standalone verification in a disposable container.
DIRECTORY = "cd /tmp/mnr-vlan-observations"


def capture(name, device, packet_filter=""):
    command = (f"{DIRECTORY}; tcpdump --immediate-mode -Un -Z root -s 65535 -i {device} "
               f"-w {name}.pcap {packet_filter} > /dev/null 2>{name}.log </dev/null & "
               f"echo $! > {name}.pid; for i in $(seq 1 50); do "
               f"grep -q 'listening on' {name}.log && exit 0; sleep .1; done; exit 1")
    return command


def stop_capture(name):
    return (f"{DIRECTORY}; kill -INT $(cat {name}.pid); for i in $(seq 1 30); do "
            f"if grep -Eq 'packets? captured' {name}.log; then cat {name}.log; exit 0; fi; "
            "sleep .1; done; exit 1")


def observe(args):
    return f"{DIRECTORY}; python3 observe.py {args}"


def ping3(target):
    return f"ping -n -c 3 -i 0.2 -W 1 {target} | grep -F '3 packets transmitted, 3 received'"


def start_probe(name, target="192.168.10.3"):
    return (f"{DIRECTORY}; ping -O -D -n -i 0.2 -w 28 {target} > {name}.ping 2>&1 </dev/null & "
            f"echo $! > {name}.pid; for i in $(seq 1 40); do "
            f"grep -q 'icmp_seq=3 ' {name}.ping && exit 0; sleep .1; done; exit 1")


def stop_probe(name, max_loss):
    return (f"{DIRECTORY}; sleep 1; kill -INT $(cat {name}.pid) || true; "
            f"for i in $(seq 1 20); do grep -q 'packets transmitted' {name}.ping && break; "
            f"sleep .1; done; python3 observe.py probe-summary {name} {max_loss}")


def checks():
    helper = Path(__file__).with_name("iplab_vlan_observations.py").read_text()
    yield "h1", "prepare-observations", (
        "if test -d /artifacts/live; then mkdir /artifacts/live/vlan; "
        "ln -s /artifacts/live/vlan /tmp/mnr-vlan-observations; "
        "else mkdir /tmp/mnr-vlan-observations; fi; "
        f"{DIRECTORY}; printf %s {quote(helper)} > observe.py"
    )
    for tag in (10, 20):
        device = f"r1-eth0.{tag}"
        yield "r1", f"gateway-vlan-{tag}", (
            f"ip -d link show {device} | grep -F 'id {tag} '; "
            f"ip -4 -o address show dev {device} | grep -F '192.168.{tag}.1/24 '"
        )
    yield "r1", "router-connected-vlans", (
        "test -z \"$(ip -4 -o addr show dev r1-eth0)\"; "
        "ip -4 route show | grep -F '192.168.10.0/24 dev r1-eth0.10'; "
        "ip -4 route show | grep -F '192.168.20.0/24 dev r1-eth0.20'"
    )
    yield "s2", "switch-vlan-ports", (
        "for p in 1 2; do test \"$(ovs-vsctl get Port s2-eth$p tag)\" = \"$((10*p))\"; "
        "ovs-vsctl get Port s2-eth$p vlan_mode | grep -x access; done; "
        "for p in 3 4; do ovs-vsctl get Port s2-eth$p vlan_mode | grep -x trunk; "
        "ovs-vsctl get Port s2-eth$p trunks | grep -Fx '[10, 20]'; done"
    )
    yield "s1", "rstp-root", eventually(
        "root=$(ovs-vsctl get Bridge s1 rstp_status:rstp_bridge_id); test -n \"$root\"; "
        "for sw in s1 s2 s3; do current=$(ovs-vsctl get Bridge $sw rstp_status:rstp_root_id); "
        "echo $sw $current; test \"$current\" = \"$root\"; done"
    )
    for phase in ("initial", "cut", "restored"):
        for tag, node in [(10, "h1"), (20, "h2")]:
            yield node, f"same-vlan-{tag}-{phase}", eventually(f"ping -n -c 3 -i 0.2 -W 1 192.168.{tag}.3 | grep -F '3 packets transmitted, 3 received'")
        if phase == "initial":
            yield "h1", "inter-vlan-ping", (
                "ping -n -c 3 -i 0.2 -W 1 192.168.20.2 | grep -F '3 packets transmitted, 3 received'"
            )
            yield "h1", "inter-vlan-route", eventually(
                'trace=$(traceroute -n -w 1 -q 1 -m 2 192.168.20.2); echo "$trace"; '
                'echo "$trace" | awk \'$1=="1" && $2=="192.168.10.1"{gw=1} '
                '$1=="2" && $2=="192.168.20.2"{dest=1} END{exit !(gw && dest)}\''
            )
            for node, dev in (("h1", "h1-eth0"), ("s2", "s2-eth3")):
                yield node, "capture-" + dev, capture(dev, dev)
            yield "h1", "captured-same-vlan-ping", "sleep 6; " + ping3("192.168.10.3")
            for node, dev in (("h1", "h1-eth0"), ("s2", "s2-eth3")):
                yield node, "stop-" + dev, stop_capture(dev)
            yield "s2", "trunk-periodic-bpdus", observe("bpdus trunk")
            yield "s2", "access-trunk-frames", observe("access-trunk")
            yield "r1", "capture-router", capture("r1-eth0", "r1-eth0")
            yield "h1", "captured-routed-ping", ping3("192.168.20.2")
            yield "r1", "stop-router-capture", stop_capture("r1-eth0")
            yield "r1", "routed-tag-change", observe("router-tags")
            yield "s2", "learned-fdb", observe("fdb all")
            yield "s2", "flushed-fdb", observe("fdb empty")
            yield "h1", "relearn-ping", ping3("192.168.10.3")
            yield "s2", "relearned-fdb", observe("fdb relearned")
            yield "s1", "initial-port-roles", eventually(observe("roles"))
            alternate = "$(cat alternate)"
            yield "s1", "capture-stable-bpdus", capture("before", alternate + "-eth4", "stp")
            yield "s1", "end-stable-capture", "sleep 6; " + stop_capture("before")
            yield "s1", "designated-bpdus", observe("bpdus initial")
            yield "s1", "capture-failover-bpdus", capture("during", alternate + "-eth4", "stp")
            for node, sw, target in (("h1", "s2", "192.168.10.3"), ("h3", "s3", "192.168.10.2")):
                yield node, "start-failover-" + node, (
                    f"{DIRECTORY}; if test \"$(cat alternate)\" = {sw}; then "
                    f"echo probe-owner={node}; {start_probe('failover', target)}; "
                    "else echo 'probe belongs to the other access switch'; fi"
                )
            yield "s1", "rstp-alternate", eventually(
                "ovs-vsctl get Port s2-eth4 rstp_status:rstp_port_role "
                "-- get Port s3-eth4 rstp_status:rstp_port_role | grep -ic alternate | grep -x 1"
            )
            yield "s1", "rstp-promote-backup", (
                "for sw in s2 s3; do if ovs-vsctl get Port $sw-eth4 rstp_status:rstp_port_role "
                f"| grep -qi alternate; then {DIRECTORY}; date +%s.%N > failover.change; ip link set $sw-eth3 down; "
                "for i in $(seq 1 20); do if ovs-vsctl get Port $sw-eth4 rstp_status:rstp_port_role "
                "| grep -qi root && ovs-vsctl get Port $sw-eth4 rstp_status:rstp_port_state "
                "| grep -qi forwarding; then exit 0; fi; sleep 1; done; exit 1; fi; done; exit 1"
            )
        elif phase == "cut":
            yield "s1", "rstp-restore-trunk", (
                "for sw in s2 s3; do if test -z \"$(ip -o link show up dev $sw-eth3)\"; then "
                f"sleep 4; {DIRECTORY}; date +%s.%N > failover.restore; ip link set $sw-eth3 up; for i in $(seq 1 20); do "
                "if ovs-vsctl get Port $sw-eth4 rstp_status:rstp_port_role | grep -qi alternate "
                "&& ovs-vsctl get Port $sw-eth3 rstp_status:rstp_port_role | grep -qi root; "
                "then exit 0; fi; sleep 1; done; exit 1; fi; done; exit 1"
            )

    yield "s1", "end-failover-capture", stop_capture("during")
    yield "s1", "changed-bpdus", observe("bpdus cut")
    yield "h1", "failover-loss-bound", stop_probe("failover", 3)
    yield "h1", "start-crosslink-probe", start_probe("crosslink")
    yield "s2", "disconnect-crosslink", (
        f"{DIRECTORY}; date +%s.%N > crosslink.change; ip link set s2-eth4 down; "
        "sleep 1; for p in s2-eth3 s3-eth3; do "
        "ovs-vsctl get Port $p rstp_status:rstp_port_role | grep -qi root; done; "
        "for p in s2-eth4 s3-eth4; do state=$(ovs-vsctl get Port $p rstp_status); "
        "echo $p $state; case $state in *Alternate*) exit 1;; esac; done"
    )
    yield "h1", "crosslink-loss-bound", stop_probe("crosslink", 0)
    yield "s2", "restore-crosslink", "ip link set s2-eth4 up; " + eventually(observe("roles"))
    yield "r1", "disconnect-router", "ip link set r1-eth0 down"
    yield "h1", "local-only-without-router", (
        ping3("192.168.10.3") + "; rc=0; ping -n -c 3 -i .2 -W 1 192.168.20.2 || rc=$?; test $rc = 1"
    )
    yield "r1", "restore-router", "ip link set r1-eth0 up"
    yield "h1", "routed-after-restoration", eventually(ping3("192.168.20.2"))
    yield "h1", "start-flush-probe", start_probe("flush")
    yield "s2", "flush-during-ping", f"{DIRECTORY}; date +%s.%N > flush.change; ovs-appctl fdb/flush s2"
    yield "h1", "flush-loss-bound", stop_probe("flush", 0)


if __name__ == "__main__":
    raise SystemExit(main("vlan-lab", checks, __doc__))
