"""Materialize the pinned private RPKI tree and its legitimate origin routes."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from shlex import quote
import sys


SCRIPTS = Path(__file__).with_name("rpki")
PIN = "1e9be493fcf25b7b97d4c743568dd2bcc8cc5d250ddfdb2b6ce8aebd0ef6cc1a"
SEEDS = {"r1": "12651722b87430543e7da2dfd478865b694bb095be45a4f8fbc481256dc5c8b2",
         "r2": "867e068192ea0f6d2060c5d6e311af1e76e608266a3cc572e7ddbc8abc6ae293",
         "r4": "c7713be6cbf5eb6cc5fb202499122767c3e4fc18e123df7f6d1ff6dbbb4d568e"}


def ca_command(state, command):
    # Only ca's mount namespace contains its private signing state and API credentials.
    find_ca = ("pid=$(ss -Hlntp 'sport = :3000' | "
               r"""sed -n 's/.*"krill",pid=\([0-9]*\),.*/\1/p' | head -1); """
               'test -n "$pid"; test "$(readlink /proc/$pid/ns/net)" = "$(readlink /proc/self/ns/net)"; ')
    return find_ca + 'nsenter -t "$pid" -m sh -ec ' + quote(f"cd {state}/ca; " + command)


def convert_rpki(definition, name, asset_root, output_path, convert, seed_directory, router_config):
    content = json.dumps(definition, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(content).hexdigest() != PIN or output_path is None:
        raise ValueError("private RPKI adapter requires the pinned secure-bgp-lab definition and --output")
    seeds = seed_directory(definition, asset_root)
    normalized = deepcopy(definition)
    del normalized["example"], normalized["seeds"]
    services, configs = [], {}
    for node in normalized["topology"]["nodes"]:
        router = node["name"]
        if router in SEEDS:
            text, label = router_config(node, seeds)
            if hashlib.sha256(text.encode()).hexdigest() != SEEDS[router]:
                raise ValueError(f"{label}: secure BGP seed does not match reviewed revision")
            lines = []
            for line in text.splitlines():
                if line.startswith("ip route "):
                    _, _, network, route_type = line.split()
                    if route_type != "blackhole":
                        raise ValueError(f"{label}: expected a local discard route")
                    services.append({"node": router, "command": f"ip -4 route add blackhole {network}"})
                else:
                    lines.append(line)
            configs[f"{router}.conf"] = "\n".join(lines) + "\n"
            node["protocols"] = []
            services.append({"node": router, "frr": {"protocol": "bgp", "rpki": router == "r1",
                             "config": f"{output_path.name}.frr/{router}.conf"}})
        elif router == "sp1":
            for key in ("neighbors", "routes", "local_as"):
                del node[key]
            node.update(type="host", startup=[])
        elif router == "rv":
            del node["validator"]
        elif router == "ca":
            del node["rpki_ca"]
    scenario, _ = convert(normalized, name, asset_root, output_path)
    state = f"/run/frr/mnr-{name}-r1/rpki"
    for node, script in (("ca", "ca.sh"), ("ca", "hosted_cas.py"), ("rv", "validator.sh")):
        body = (SCRIPTS / script).read_text()
        if script.endswith(".sh"):
            command = f"state={state} unshare -m --propagation private sh -ec " + quote(body)
        else:
            command = ca_command(state, "python3 -c " + quote(body))
        services.append({"node": node, "command": command, "timeout_secs": 90})
    scenario["steps"] = [s for s in scenario["steps"] if "frr" not in s] + services
    print("warning: defensive secure-bgp profile retains the sp1 link as an idle endpoint; "
          "only the authored legitimate router origins are enabled.", file=sys.stderr)
    return scenario, configs
