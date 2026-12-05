#!/usr/bin/env python3
"""Observe the IPv4 VRF, ECMP and export-policy outcomes of the pinned DC fabric."""

from shlex import quote

from verify_iplab_static import main


def frr(node, body, wait=0):
    script = """import json, subprocess, time
def query(command):
    text = subprocess.check_output(['vtysh','-N', PATHSPACE,'-c',command+' json'],text=True)
    data = json.loads(text)
    print(command, text, flush=True)
    return data
def peers(command):
    data = query(command)
    return data.get('ipv4Unicast', data)['peers']
def paths(command, prefix):
    route = query(command)[prefix][0]
    assert route['selected'] and route['installed']
    zebra = {(x['ip'], x['interfaceName']) for x in route['nexthops'] if x.get('active') and x.get('fib')}
    kernel = json.loads(subprocess.check_output(['ip','-j','-4','route','show','exact',prefix], text=True))
    print('kernel', prefix, kernel)
    assert len(kernel) == 1 and kernel[0]['protocol'] == 'bgp'
    hops = kernel[0].get('nexthops', kernel)
    assert {(x['gateway'], x['dev']) for x in hops if 'linkdown' not in x.get('flags', [])} == zebra
    return zebra
def verify():
"""
    script = f"PATHSPACE = 'mnr-bgp-dc-lab-{node}'\n" + script
    script += "\n".join("    " + line for line in body.strip().splitlines())
    script += f"""
deadline = time.monotonic() + {wait}
while True:
    try:
        verify()
        break
    except (AssertionError, KeyError, IndexError):
        if time.monotonic() >= deadline:
            raise
        time.sleep(.3)
"""
    return "python3 -c " + quote(script)


HOPS = "{('10.11.1.1','rl1-eth0'),('10.12.1.1','rl1-eth1')}"
LEAF = "172.16.3.0/24"
EXTERNAL = ["1.1.1.0/24", "2.2.2.0/24", "8.8.8.0/24", "9.9.9.0/24"]
FABRIC = [f"172.16.{i}.0/24" for i in (1, 2, 3)]


def pings(target):
    return f"ping -n -c 3 -i .2 -W 1 {target} | grep -F '3 packets transmitted, 3 received'"


def checks():
    for node, instance, neighbors in [
        ("rl1", "", ["10.11.1.1", "10.12.1.1"]),
        ("rs1", "", [f"10.11.{i}.2" for i in (1, 2, 3)]),
        ("rs1", " vrf vrf-ext ipv4 unicast", ["10.101.1.1", "10.102.1.1"]),
    ]:
        body = (f"p = peers('show bgp{instance} summary')\n"
                f"assert set(p)==set({neighbors!r})\n"
                "assert all(row['state']=='Established' and row['pfxRcd'] > 0 for row in p.values())")
        yield node, f"peers-{node}-{'external' if instance else 'fabric'}", frr(node, body, 20)

    yield "rl1", "fabric-ecmp", frr("rl1", f"""
table=query('show bgp ipv4 unicast')['routes']
for prefix in {EXTERNAL + FABRIC[1:]!r}:
    routes=table[prefix]
    assert {{r['peerId'] for r in routes if r['valid']}} == {{'10.11.1.1','10.12.1.1'}}
    assert any(r.get('multipath') for r in routes)
    assert paths('show ip route bgp', prefix)=={HOPS}
""", 15)
    for target in ("172.16.3.2", "8.8.8.8"):
        yield "srv1", f"trace-{target.replace('.', '-')}", (
            f"trace=$(traceroute -n -q 1 -w 1 -m 6 {target}); echo \"$trace\"; "
            f"echo \"$trace\" | awk '$1==2 && ($2==\"10.11.1.1\" || $2==\"10.12.1.1\") {{spine=1}} "
            f"$1~/^[0-9]+$/ && $2==\"{target}\" {{dest=1}} END{{exit !(spine && dest)}}'"
        )
        yield "srv1", f"ping-{target.replace('.', '-')}", pings(target)
    yield "rs1", "cross-vrf-prefixes", frr("rs1", f"""
routes=query('show ip route vrf vrf-ext')
for p in {EXTERNAL!r}:
    iface = 'rs1-eth0' if p in ('1.1.1.0/24','8.8.8.0/24') else 'rs1-eth1'
    route=routes[p][0]
    assert route['table']==10 and route['vrfName']=='vrf-ext' and route['installed']
    assert any(n.get('active') and n.get('fib') and n['interfaceName']==iface for n in route['nexthops'])
for p in {FABRIC!r}:
    route=routes[p][0]
    assert route['table']==10 and route['installed'] and route['protocol']=='bgp'
    assert any(n.get('vrf')=='default' and n.get('fib') for n in route['nexthops'])
""")
    yield "isp1", "export-policy", frr("isp1", f"""
table=query('show bgp ipv4 unicast')['routes']
allowed=set({FABRIC + ['1.1.1.0/24','8.8.8.0/24']!r})
assert set(table)==allowed
for p in {FABRIC!r}:
    assert {{r['peerId'] for r in table[p] if r['valid']}}=={{'10.101.1.2','10.101.2.2'}}
advertised=query('show bgp ipv4 unicast neighbors 10.101.1.2 advertised-routes')['advertisedRoutes']
assert {{'1.1.1.0/24','8.8.8.0/24'}}<=set(advertised)<=allowed
""")
    yield "rl1", "both-next-hops", frr("rl1", f"assert paths('show ip route {LEAF}', '{LEAF}')=={HOPS}")
    yield "rl1", "cut-spine", "ip link set rl1-eth0 down; test -z \"$(ip -o link show up dev rl1-eth0)\""
    yield "rl1", "surviving-next-hop", frr("rl1", f"""
assert paths('show ip route {LEAF}', '{LEAF}')=={{('10.12.1.1','rl1-eth1')}}
p=peers('show bgp summary')
assert p['10.11.1.1']['state']=='Active' and p['10.12.1.1']['state']=='Established'
r=query('show ip route {LEAF}')['{LEAF}'][0]
text=subprocess.check_output(['vtysh','-N',PATHSPACE,'-c','show ip route {LEAF}'], text=True)
print(text)
inactive=any(n.get('ip')=='10.11.1.1' and not n.get('active') for n in r['nexthops'])
printed=any('10.11.1.1,' in line and 'inactive' in line.replace(',', ' ').split() for line in text.splitlines())
print('inactive-next-hop=' + str(inactive and printed))
""", 12)
    yield "srv1", "surviving-path-ping", pings("172.16.3.2")
    yield "rl1", "restore-spine", (
        "date +%s.%N > /tmp/mnr-bgp-dc-restore; ip link set rl1-eth0 up; "
        "test -n \"$(ip -o link show up dev rl1-eth0)\""
    )
    yield "rl1", "recovered-ecmp", frr("rl1", f"""
assert all(p['state']=='Established' for p in peers('show bgp summary').values())
assert paths('show ip route {LEAF}', '{LEAF}')=={HOPS}
elapsed=time.time()-float(open('/tmp/mnr-bgp-dc-restore').read())
print('recovery-seconds', elapsed)
assert elapsed <= 15
""", 15)
    for i in (1, 2, 3):
        for target in ([f"172.16.{j}.2" for j in (1, 2, 3) if i != j] + ["8.8.8.8"]):
            yield f"srv{i}", f"final-srv{i}-{target.replace('.', '-')}", pings(target)


if __name__ == "__main__":
    raise SystemExit(main("bgp-dc-lab", checks, __doc__))
