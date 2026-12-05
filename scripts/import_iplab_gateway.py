"""Offline gateway adapter for the pinned static-lab-nat Canvas definition."""

from copy import deepcopy
import hashlib
import json
import sys


PINNED_DEFINITION = "105903c6afb2600a72591ba43a0e2cb8c4e6c14ae44e33be065f7414e83fcfe5"


def convert_pinned_gateway(definition, name, asset_root, output_path, convert):
    payload = json.dumps(definition, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(payload).hexdigest() != PINNED_DEFINITION:
        raise ValueError("offline gateway adapter requires the pinned static-lab-nat definition")

    normalized = deepcopy(definition)
    topology = normalized["topology"]
    gateway = topology["nodes"][0]
    address = gateway.pop("ip")
    gateway.pop("subnet")
    gateway["type"] = "host"
    topology["links"][0]["ends"][0]["ipv4"] = address
    scenario, sidecars = convert(normalized, name, asset_root, output_path)
    scenario["steps"].extend([
        {"node": "r1", "command": "ip -4 route replace default via 100.64.0.1 dev r1-eth0"},
        {"node": "nat1", "command": "set -e; sysctl -qw net.ipv4.ip_forward=1; "
         "ip route replace 100.64.1.0/24 via 100.64.0.2 dev nat1-eth0; "
         "ip route replace 100.64.2.0/24 via 100.64.0.2 dev nat1-eth0"},
    ])
    print("warning: static-lab-nat uses an isolated gateway. Public Internet access is unavailable.",
          file=sys.stderr)
    return scenario, sidecars
