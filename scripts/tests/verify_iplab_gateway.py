#!/usr/bin/env python3
"""Verify local routing and a controlled outside endpoint for static-lab-nat."""

import argparse
import json
from pathlib import Path
from shlex import quote
from tempfile import TemporaryDirectory

from verify_iplab_static import generate, report


def checks(public_https=False):
    for side in (1, 2):
        yield f"h{side}", f"default-h{side}", (
            f"ip -4 route show default | grep -F 'default via 100.64.{side}.1 dev h{side}-eth0'")
    for port, host in [(0, 2), (1, 1), (2, 1)]:
        yield "r1", f"r1-address-{port}", (
            f"ip -4 -o address show dev r1-eth{port} | grep -F ' 100.64.{port}.{host}/24 '")
        yield "r1", f"r1-connected-{port}", (
            f"ip -4 route show exact 100.64.{port}.0/24 | grep -F 'dev r1-eth{port} proto kernel'")
    yield "r1", "default-r1", "ip -4 route show default | grep -F 'default via 100.64.0.1 dev r1-eth0'"
    yield "r1", "frr-kernel-default", (
        "for i in 1 2 3 4 5; do "
        "if vtysh -N mnr-static-lab-nat-r1 -c 'show ip route' | "
        "grep -E '^K[>* ]+0.0.0.0/0 .*via 100[.]64[.]0[.]1, r1-eth0'; then exit 0; fi; sleep 1; done; exit 1")
    for phase in ("initial", "final"):
        if phase == "final" and public_https:
            yield "h1", "public-example-https", public_request()
        elif phase == "final":
            yield "outside", "outside-http-ready", (
                "python3 -m http.server --bind 192.0.2.2 8080 </dev/null >/dev/null 2>&1 & "
                "for i in 1 2 3 4 5; do ss -lnt | grep -F '192.0.2.2:8080 ' && exit 0; sleep 1; done; exit 1")
            yield "h1", "outside-http-head", (
                "python3 -c \"from http.client import HTTPConnection; "
                "c=HTTPConnection('192.0.2.2',8080,timeout=5); c.request('HEAD','/'); "
                "r=c.getresponse(); print(r.status, r.reason); assert r.status == 200\"")
        for side in (1, 2):
            yield f"h{side}", f"ping-{phase}-h{side}", (
                f"ping -n -c 3 -i 0.2 -W 1 100.64.{3-side}.2 | "
                "grep -F '3 packets transmitted, 3 received'")


def public_request():
    client = """
import http.client
import socket
import ssl
host = "example.com"
address = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)[0][4]
with socket.create_connection(address, timeout=5) as raw:
    with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as tls:
        tls.sendall(b"HEAD / HTTP/1.1\\r\\nHost: example.com\\r\\nConnection: close\\r\\n\\r\\n")
        response = http.client.HTTPResponse(tls)
        response.begin()
        print(f"Public HTTPS HEAD https://{host}/ -> {response.status} {response.reason}")
        assert 100 <= response.status <= 599
"""
    return f"python3 -c {quote(client)}"


def prepare(source, output, public_https=False):
    # Preserve the imported four-node graph. The separate verifier fixture
    # connects the gateway to a private server standing in for an outside hop.
    with TemporaryDirectory() as tmp:
        proof = Path(tmp) / "proof.json"
        generate(source, proof, "static-lab-nat", lambda: checks(public_https))
        scenario = json.loads(proof.read_text())
    if public_https:
        scenario["switch"] = "lxbr"
    outside = "s1" if public_https else "outside"
    scenario["nodes"].append({"name": outside, "kind": "switch" if public_https else "host"})
    scenario["links"].append({"a": "nat1", "port_a": 1, "b": outside, "port_b": 1 if public_https else 0})
    scenario["steps"][:0] = [
        {"node": "nat1", "command": "set -e; ip -4 addr flush dev nat1-eth1; "
         "ip addr add 192.0.2.1/24 dev nat1-eth1; ip link set nat1-eth1 up; "
         "iptables -t nat -A POSTROUTING -s 100.64.0.0/23 -o nat1-eth1 -j MASQUERADE"},
        {"node": "outside", "command": "set -e; ip -4 addr flush dev outside-eth0; "
         "ip addr add 192.0.2.2/24 dev outside-eth0; ip link set outside-eth0 up; ip route del default || true"},
    ]
    if public_https:
        # The rootless container provides the WAN. The managed topology
        # still enters through r1 and nat1, with the same inside routes.
        scenario["steps"][0]["command"] += "; ip route replace default via 192.0.2.2 dev nat1-eth1"
        scenario["steps"][1]["node"] = outside
        scenario["steps"][1]["command"] = (
            "set -e; ip addr add 192.0.2.2/24 dev s1; sysctl -qw net.ipv4.ip_forward=1; "
            "wan=$(ip -4 route show default | awk 'NR==1 {print $5}'); test -n \"$wan\"; "
            "iptables -t nat -A POSTROUTING -s 192.0.2.1/32 -o \"$wan\" -j MASQUERADE"
        )
    with output.open("x") as file:
        file.write(json.dumps(scenario, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", type=Path)
    parser.add_argument("output", nargs="?", type=Path)
    parser.add_argument("--check-run", type=Path)
    parser.add_argument("--public-https", action="store_true")
    args = parser.parse_args()
    if args.check_run and not (args.source or args.output):
        raise SystemExit(report(args.check_run, lambda: checks(args.public_https)))
    if not args.source or not args.output or args.check_run:
        parser.error("provide a scenario and new output file, or --check-run DIRECTORY")
    prepare(args.source, args.output, args.public_https)
