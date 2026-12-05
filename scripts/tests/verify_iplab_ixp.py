#!/usr/bin/env python3
"""Verify the pinned ISP/IXP policy and authored routes on private sessions."""

from shlex import quote
from verify_iplab_static import main


# SHA-256 of each sorted prefix-to-AS-path map from the pinned upstream generator.
SPEAKERS = (
    ("up1", "tr1", "10.0.5.2", 24, "4a7a6f9c188f97a5e43f80b115bd014e758f7df4691af2bcb917c27c2dd939d4"),
    ("up2", "tr1", "10.0.6.2", 24, "2add37a4fa29c44e5af0fedb45efaf5076cade44b3d8d7914988b53e5935185f"),
    ("up1", "tr2", "10.0.7.2", 22, "3fe64646c7e30bbf06d75352887e6cc073eaaa0d1f5d816d882d74201cd0a927"),
    ("up2", "tr2", "10.0.8.2", 22, "8227b17980ef4115a37fa7ce9b5e3018a3ee186b3188af3c30388197ee3b360d"),
)


def received_authored_routes(peer, count, digest):
    return f"""
import hashlib
r=query('show bgp ipv4 unicast neighbors {peer} routes')['routes']
assert len(r)=={count}
received={{prefix: next(p['path'] for p in entries if p['valid']) for prefix, entries in r.items()}}
payload=json.dumps(received,sort_keys=True,separators=(',', ':')).encode()
assert hashlib.sha256(payload).hexdigest()=='{digest}'
"""


def observe(node, assertions, seconds=0):
    script = f"""
import json, subprocess, time
def query(cmd):
    blob = subprocess.check_output(['vtysh','-N','mnr-bgp-ispixp-lab-{node}','-c',cmd+' json'],text=True)
    data = json.loads(blob)
    print(cmd, blob, flush=True)
    return data
def peers():
    return query('show bgp summary')['ipv4Unicast']['peers']
def routes():
    return query('show bgp ipv4 unicast')['routes']
def paths(prefix):
    return query('show bgp ipv4 unicast '+prefix).get('paths', [])
def best(prefix):
    return next(p for p in paths(prefix) if p.get('bestpath', {{}}).get('overall'))
def verify():
"""
    script += "\n".join("    " + line for line in assertions.strip().splitlines())
    script += f"""
deadline=time.monotonic()+{seconds}
while True:
    try:
        verify()
        break
    except (AssertionError, KeyError, IndexError, StopIteration):
        if time.monotonic()>=deadline:
            raise
        time.sleep(.3)
"""
    return "python3 -c " + quote(script)


def trace(hops):
    command = 'out=$(traceroute -n -w 1 -q 1 -m 8 10.200.2.2); echo "$out"; '
    return command + '; '.join(
        f"""echo "$out" | awk '$1=={i} && $2=="{ip}" {{seen=1}} END{{exit !seen}}'"""
        for i, ip in enumerate(hops, 1))


def reload_speaker(filename):
    return ("cd /tmp/mnr-bgp-ispixp-lab-tr1; "
            f"cp {filename}.conf pending.conf; mv pending.conf active.conf; kill -USR1 $(cat pid)")


def checks():
    for node, expected in [("up1", ["10.0.3.1", "10.0.5.2", "10.0.7.2", "10.0.9.2"]),
                           ("rp1", ["10.0.1.1", "10.0.3.2", "10.0.11.2", "10.0.12.2"]),
                           ("rxp", ["10.0.1.2", "10.0.2.2"])]:
        yield node, f"{node}-sessions", observe(node,
            f"p=peers()\nassert set(p)==set({expected!r}) and "
            "all(v['state']=='Established' and v['pfxRcd']>0 for v in p.values())", 22)
    for node, speaker, peer, count, digest in SPEAKERS:
        yield node, f"speaker-{node}-{speaker}", observe(node, received_authored_routes(peer, count, digest), 12)
    yield "rp1", "customer-default", observe("rp1", """
r=routes()
assert sum(any(p['path'].split()[:2]==['4788','3356'] for p in entries) for entries in r.values())==24
assert any(p['path']=='4788' for p in r['0.0.0.0/0'])
""", 12)
    yield "rp1", "ixp-preference", observe("rp1", """
r={p['aspath']['string']:p for p in paths('10.200.2.0/24')}
ixp=r['7717 4761']
assert ixp['locPrf']==200 and ixp['bestpath']['overall'] and '7713:3000' in ixp['community']['list']
assert r['4788 9002 4761']['locPrf']==100
""")
    yield "hp1", "ixp-trace", trace(["10.200.1.1", "10.0.1.1", "10.0.2.2", "10.200.2.2"])
    yield "rxp", "ixp-six-routes", observe("rxp",
        "assert set(routes())=={f'10.10.{i}.0/24' for i in range(1,5)} | {'10.200.1.0/24','10.200.2.0/24'}")
    for node, ixp, uplink, local, customer_ids in [
        ("rp1", "10.0.1.1", "10.0.3.2", 1, (1, 2)), ("rp2", "10.0.2.1", "10.0.4.1", 2, (3, 4))]:
        expected = [f"10.200.{local}.0/24"] + [f"10.10.{i}.0/24" for i in customer_ids]
        yield node, f"{node}-exports", observe(node, f"""
for peer in ['{ixp}', '{uplink}']:
    r=query('show bgp ipv4 unicast neighbors '+peer+' advertised-routes')['advertisedRoutes']
    assert set(r)==set({expected!r})
""")
    yield "up1", "peer-export-filter", observe("up1", """
ad=query('show bgp ipv4 unicast neighbors 10.0.9.2 advertised-routes')['advertisedRoutes']
transit={prefix for prefix, entries in routes().items()
         if any(p['path'].split()[:1] in (['3356'],['1299']) for p in entries)}
assert ad and len(transit)>=24 and not transit.intersection(ad)
""")
    yield "rc1", "authored-customer-path", observe("rc1", """
p=best('24.108.0.0/14')
assert p['aspath']['string']=='7713 4788 3356' and set(p['community']['list'])=={'4788:1000','7713:1000'}
""")
    yield "up2", "authored-peer-path", observe("up2", """
r=paths('24.108.0.0/14')
assert len(r)==1 and r[0]['aspath']['string']=='3356 43346 20875 54599 12887'
""")
    yield "tr1", "announce-test-prefix", reload_speaker("announcement")
    for node, path, communities in [
        ("up1", "3356", ["4788:1000"]), ("rp1", "4788 3356", ["4788:1000","7713:1000"]),
        ("rc1", "7713 4788 3356", ["4788:1000","7713:1000"])]:
        condition = " and p['locPrf']==150" if node=="up1" else ""
        yield node, f"received-{node}", observe(node, f"""
p=best('203.0.113.0/24')
assert p['aspath']['string']=={path!r} and set({communities!r})<=set(p['community']['list']){condition}
""", 15)
    for node in ("up2", "rxp", "rp2"):
        yield node, f"filtered-{node}", observe(node, "assert not paths('203.0.113.0/24')")
    yield "tr1", "withdraw-test-prefix", reload_speaker("baseline")
    yield "rc1", "withdrawn-only-fixture", observe("rc1",
        "assert not paths('203.0.113.0/24') and best('24.108.0.0/14')['aspath']['string']=='7713 4788 3356'", 15)
    node, _, peer, count, digest = SPEAKERS[0]
    yield node, "original-routes-after-withdrawal", observe(node, received_authored_routes(peer, count, digest), 12)
    yield "rp1", "cut-ixp", "ip link set rp1-eth0 down; test -z \"$(ip -o link show up dev rp1-eth0)\""
    yield "rp1", "transit-fallback", observe("rp1", """
assert peers()['10.0.1.1']['state']=='Active'
r=query('show ip route 10.200.2.0/24')['10.200.2.0/24'][0]
assert {(h['ip'],h['interfaceName']) for h in r['nexthops'] if h.get('fib')}=={('10.0.3.2','rp1-eth1')}
""", 12)
    yield "hp1", "transit-trace", trace(["10.200.1.1", "10.0.3.2", "10.0.9.2", "10.0.4.2", "10.200.2.2"])
    yield "rp1", "restore-ixp", "date +%s.%N > /tmp/mnr-ixp-up; ip link set rp1-eth0 up"
    yield "rp1", "ixp-recovered", observe("rp1", """
assert peers()['10.0.1.1']['state']=='Established'
r=query('show ip route 10.200.2.0/24')['10.200.2.0/24'][0]
assert {(h['ip'],h['interfaceName']) for h in r['nexthops'] if h.get('fib')}=={('10.0.1.1','rp1-eth0')}
elapsed=time.time()-float(open('/tmp/mnr-ixp-up').read())
print('ixp-recovery-seconds', elapsed)
assert elapsed<=15
""", 15)
    for node, ip in (("hc1","10.10.3.2"), ("hp1","10.200.2.2")):
        yield node, f"ping-final-{node}", f"ping -n -c 3 -i .2 -W 1 {ip} | grep -F '3 packets transmitted, 3 received'"


if __name__ == "__main__":
    raise SystemExit(main("bgp-ispixp-lab", checks, __doc__))
