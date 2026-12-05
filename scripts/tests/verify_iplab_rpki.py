#!/usr/bin/env python3
"""Check local certification, validation, RTR synchronization and legitimate BGP origins."""

import json
from pathlib import Path
from shlex import quote
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from import_iplab_rpki import ca_command

from verify_iplab_static import main


STATE = "/run/frr/mnr-secure-bgp-lab-r1/rpki"
BASE = "http://127.0.0.1:8323"
VTY = "vtysh -N mnr-secure-bgp-lab-r1"
CA_HTTP = 'curl -sS --unix-socket krill.sock -H "Authorization: Bearer $(cat token)"'
CA_API = CA_HTTP + " --fail"


def eventually(command):
    return f"for n in $(seq 1 35); do if sh -ec {quote(command)}; then exit 0; fi; sleep 1; done; exit 1"


def json_check(command, expression):
    code = "import json,sys; d=json.load(sys.stdin); print(d); assert " + expression
    return f"{command} | python3 -c {quote(code)}"


def checks():
    yield "sp1", "idle-speaker", ("test -z \"$(ss -Hltn 'sport = :179')\"; ip -br addr show dev sp1-eth0; "
                                   "ip -o addr show dev sp1-eth0 | grep -F '10.0.13.2/30'")
    for idx in range(1, 5):
        ca = f"http://localhost/api/v1/cas/as6500{idx}"
        resource = f"d['resources']['ipv4']=='10.{idx}.0.0/24' and d['resources']['asn']=='AS6500{idx}'"
        yield "ca", f"resources-as6500{idx}", ca_command(STATE, "; ".join([
            json_check(f"{CA_API} {ca}", resource), json_check(f"{CA_API} {ca}/routes", "d==[]"),
            json_check(f"{CA_API} {ca}/aspas", "d==[]")]))
    yield "rv", "private-signing-state", f"test ! -e {STATE}/ca/token; test ! -e {STATE}/ca/data; test -s {STATE}/tals/registry.tal"
    yield "rv", "validator-empty", eventually(json_check(f"curl -fsS {BASE}/json", "d['roas']==[]"))
    for idx in (2, 1):
        url = f"http://localhost/api/v1/cas/as6500{idx}/routes"
        payload = '{"added":[{"asn":6500%d,"prefix":"10.%d.0.0/24","max_length":24}],"removed":[]}' % (idx, idx)
        publication = f"{CA_API} -H 'Content-Type: application/json' --data-binary {quote(payload)} {url}"
        registered = json_check(f"{CA_API} {url}", f"len(d)==1 and d[0]['asn']==6500{idx} and "
                                f"d[0]['prefix']=='10.{idx}.0.0/24' and d[0]['max_length']==24 and d[0]['roa_objects']")
        yield "ca", f"authorize-as6500{idx}", ca_command(STATE, publication + "; " + registered)
        if idx == 2:
            other_ca = "http://localhost/api/v1/cas/as65003/routes"
            request = '{"added":[{"asn":65003,"prefix":"10.2.0.0/24","max_length":24}],"removed":[]}'
            yield "ca", "reject-unheld-allocation", ca_command(STATE,
                f"status=$({CA_HTTP} -o unheld.json -w '%{{http_code}}' -H 'Content-Type: application/json' "
                f"--data-binary {quote(request)} {other_ca}); test \"$status\" = 400; "
                + json_check("cat unheld.json", "any(r['prefix']=='10.2.0.0/24' and r['asn']==65003 "
                             "for r in d['delta_error']['notheld'])") + "; "
                + json_check(f"{CA_API} {other_ca}", "d==[]"))
    vrps = "{(r['prefix'],r['maxLength'],str(r['asn']).removeprefix('AS')) for r in d['roas']}"
    yield "rv", "validated-vrps", eventually(json_check(f"curl -fsS {BASE}/json", vrps + "=={('10.2.0.0/24',24,'65002'),('10.1.0.0/24',24,'65001')}"))
    yield "rv", "unconnected-cache", json_check(f"curl -fsS {BASE}/api/v1/status",
        "d['lastUpdateDone'] and not any(c.get('connections',0) for c in d['rtr']['clients'].values())")
    yield "r1", "connect-cache", (f"{VTY} -c 'configure terminal' -c rpki -c 'rpki polling_period 10' "
                                 "-c 'rpki cache 10.1.0.66 3323 preference 1' -c end")
    yield "r1", "frr-rtr", eventually(f"{VTY} -c 'show rpki cache-connection' | tee /dev/stderr | grep -F '(connected)'")
    yield "r1", "frr-vrps", eventually(f"{VTY} -c 'show rpki prefix-table' | tee /dev/stderr | "
                "awk '/10.1.0.0/ && /65001/ {a=1} /10.2.0.0/ && /65002/ {b=1} END {exit !(a && b)}'")
    yield "rv", "router-attached", eventually(json_check(f"curl -fsS {BASE}/api/v1/status",
        "d['rtr']['clients']['10.1.0.65']['connections']>0"))
    for idx, status in ((2, "valid"), (4, "not found")):
        show = f"{VTY} -c 'show bgp ipv4 unicast 10.{idx}.0.0/24'"
        yield "r1", f"origin-{status.replace(' ', '-')}", eventually(
            f"data=$({show}); echo \"$data\"; echo \"$data\" | grep -Fx '  6500{idx}'; "
            f"echo \"$data\" | grep -Ei 'rpki validation-state: {status}$'")
    yield "r1", "deny-invalid-policy", (
        f"{VTY} -c 'configure terminal' -c 'route-map FROM-PEER deny 5' -c 'match rpki invalid' -c exit "
        "-c 'route-map FROM-CUSTOMER deny 5' -c 'match rpki invalid' -c end; "
        f"{VTY} -c 'show running-config' | awk '/^route-map / {{scope=$0}} "
        "/^ match rpki invalid$/ {rules[scope]=1; print scope; print} "
        "END {exit !(rules[\"route-map FROM-PEER deny 5\"] && rules[\"route-map FROM-CUSTOMER deny 5\"])}'")
    yield "h1", "legitimate-connectivity", "ping -c 2 -W 2 10.2.0.2 | grep -F '2 packets transmitted, 2 received'"
    url = "http://localhost/api/v1/cas/as65002/routes"
    for length, previous in ((25, 24), (24, 25)):
        allocation = {"asn": 65002, "prefix": "10.2.0.0/24"}
        update = json.dumps({"added": [{**allocation, "max_length": length}],
                             "removed": [{**allocation, "max_length": previous}]})
        yield "ca", f"set-maxlength-{length}", ca_command(STATE,
            f"{CA_API} -H 'Content-Type: application/json' --data-binary {quote(update)} {url}; "
            + json_check(f"{CA_API} {url}", f"len(d)==1 and d[0]['max_length']=={length}"))
        yield "rv", f"validated-maxlength-{length}", eventually(json_check(f"curl -fsS {BASE}/json",
            vrps + f"=={{('10.2.0.0/24',{length},'65002'),('10.1.0.0/24',24,'65001')}}"))
        yield "r1", f"router-maxlength-{length}", eventually(
            f"{VTY} -c 'show rpki prefix-table' | tee /dev/stderr | "
            f"grep -E '10[.]2[.]0[.]0 +24 *- *{length} +65002'")
    for node, asn, peer in (("r2", 65002, "10.0.24.2"), ("r1", 65001, "10.0.14.2")):
        vty = f"vtysh -N mnr-secure-bgp-lab-{node}"
        yield node, f"enable-provider-role-{node}", (
            f"{vty} -c 'configure terminal' -c 'router bgp {asn}' -c 'neighbor {peer} local-role provider' "
            f"-c end -c 'clear bgp {peer}'; "
            + eventually(f"{vty} -c 'show bgp neighbors {peer}' | tee /dev/stderr | grep -F 'Local Role: provider'"))
    yield "r4", "authorized-route-otc", eventually(
        "output=$(vtysh -N mnr-secure-bgp-lab-r4 -c 'show bgp ipv4 unicast 10.2.0.0/24'); "
        'echo "$output"; echo "$output" | grep -Fx \'  65002\'; '
        'echo "$output" | grep -Ei \'otc[ :]+65002\'')


if __name__ == "__main__":
    raise SystemExit(main("secure-bgp-lab", checks, __doc__,
                          timeouts={name: 45 for _, name, _ in checks()}))
