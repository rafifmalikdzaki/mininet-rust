#!/usr/bin/env python3
"""Exercise legitimate clients, the configured server and the relay."""

import sys
from pathlib import Path
from shlex import quote

from iplab_dhcp_capture import verify_capture

from verify_iplab_static import main


def acquire4(node, expectation):
    dev = f"{node}-eth0"
    hook = """#!/bin/sh
case "$reason" in
BOUND|RENEW|REBIND|REBOOT)
    ip addr replace "$new_ip_address/24" dev "$interface" || exit 1
    if [ -n "$new_routers" ]; then ip route replace default via "$new_routers" dev "$interface" || exit 1; fi
    printf '%s %s %s %s\\n' "$new_ip_address" "$new_routers" "$new_domain_name_servers" "$new_dhcp_lease_time" >/tmp/received
    ;;
esac
"""
    inside = ("mount -t tmpfs -o mode=1777,size=8m tmpfs /tmp; cd /tmp; "
              f"printf %s {quote(hook)} > hook; chmod +x hook; "
              f"timeout 20 dhclient -4 -v -1 -pf /tmp/client.pid -lf /tmp/leases -sf /tmp/hook {dev} "
              "> /tmp/exchange 2>&1 || { cat /tmp/exchange; exit 1; }; "
              "cat /tmp/exchange /tmp/received /tmp/leases; "
              "for msg in DHCPDISCOVER DHCPOFFER DHCPREQUEST DHCPACK; do grep -q $msg /tmp/exchange; done; "
              f"grep -E {quote(expectation)} /tmp/received; "
              "test -z \"$(cat /tmp/client.pid 2>/dev/null)\" || kill \"$(cat /tmp/client.pid)\"")
    return "unshare --mount --propagation private sh -ec " + quote(inside)


def acquire6(node, address, preferred, valid):
    dev = f"{node}-eth0"
    hook = """#!/bin/sh
if [ "$reason" = BOUND6 ]; then
    printf '%s %s %s %s\\n' "$new_ip6_address" "$new_preferred_life" "$new_max_life" "$new_dhcp6_name_servers" > /tmp/received
    ip -6 addr replace "$new_ip6_address/128" dev "$interface" valid_lft "$new_max_life" preferred_lft "$new_preferred_life"
fi
"""
    inside = ("mount -t tmpfs -o mode=1777,size=8m tmpfs /tmp; cd /tmp; "
              f"printf %s {quote(hook)} > hook; chmod +x hook; "
              f"timeout 16 dhclient -6 -D {'LL' if node == 'h1' else 'LLT'} -1 -v -pf /tmp/pid -lf /tmp/lease6 -df /tmp/duid -sf /tmp/hook {dev} "
              "> /tmp/exchange 2>&1 || { cat /tmp/exchange; exit 1; }; cat /tmp/exchange /tmp/lease6 /tmp/received; "
              "for msg in Solicit Advertise Request Reply; do grep -iq $msg /tmp/exchange; done; "
              f"grep -F '{address} {preferred} {valid} ' /tmp/received; "
              "test -z \"$(cat /tmp/pid 2>/dev/null)\" || kill \"$(cat /tmp/pid)\" 2>/dev/null || true")
    return "unshare --mount --propagation private sh -ec " + quote(inside)


def edit_h3_pool():
    change = """import json, sys
from pathlib import Path
path = Path('/tmp/kea/server.json')
cfg = json.loads(path.read_text())
pool = next(s for s in cfg['Dhcp4']['subnet4'] if s['subnet'] == '10.51.0.0/24')
pool['valid-lifetime'] = 120
pool['option-data'] = [{'name':'routers','data':'10.51.0.1'}, {'name':'domain-name-servers','data':'8.8.8.8'}]
pool['reservations'] = [{'hostname':'h3','hw-address':sys.argv[1],'ip-address':'10.51.0.50'}]
tmp = path.with_suffix('.new')
tmp.write_text(json.dumps(cfg))
tmp.replace(path)
print(json.dumps(pool))
"""
    get_mac = "import json,sys;print(json.load(sys.stdin)[0]['address'])"
    return (f"mac=$(nsenter --net=/run/netns/h3 ip -j link show h3-eth0 | python3 -c {quote(get_mac)}); "
            "for pid in $(pgrep -x kea-dhcp4); do "
            "if test \"$(readlink /proc/$pid/ns/net)\" = \"$(readlink /proc/self/ns/net)\"; then "
            f"nsenter -t $pid -m python3 -c {quote(change)} \"$mac\"; kill -HUP $pid; exit 0; fi; "
            "done; exit 1")


def automatic_ipv6(node):
    dev = f"{node}-eth0"
    expectation = {
        "h4": "grep -i 'solicit' log; grep -i 'advertise' log; grep -i 'request' log; grep -i 'reply' log; "
              f"ip -6 -o addr show dev {dev} | grep -F '2001:db8:61::100/'",
        "h5": "grep -i 'inform' log; grep -i 'reply' log; grep -Fx 'nameserver 2001:db8:62::1' /etc/resolv.conf; "
              f"ip -6 -o addr show dev {dev} | grep -F ' 2001:db8:62:'",
        "h6": "grep -i 'no DHCPv6 instruction' log; test ! -s /etc/resolv.conf; "
              f"ip -6 -o addr show dev {dev} | grep -F ' 2001:db8:63:'",
    }[node]
    if node in ("h5", "h6"):
        # Confirm both forms of SLAAC address, including the EUI-64 derived
        # from the hardware address actually assigned to this client.
        prefix = 62 if node == "h5" else 63
        check = f"""import ipaddress,json,sys
iface=json.load(sys.stdin)[0]
mac=bytearray.fromhex(iface['address'].replace(':',''))
mac[0] ^= 2
iid=int.from_bytes(mac[:3]+bytes.fromhex('fffe')+mac[3:], 'big')
net=ipaddress.ip_network('2001:db8:{prefix}::/64')
expected=net.network_address+iid
ips={{ipaddress.ip_address(a['local']) for a in iface['addr_info'] if a['family']=='inet6' and a['scope']=='global'}}
print(expected, sorted(map(str,ips)))
assert expected in ips and any(a!=expected and a in net for a in ips)
"""
        expectation += f"; ip -j addr show dev {dev} | python3 -c {quote(check)}"
    else:
        expectation += f"; test $(ip -o -6 addr show dev {dev} scope global | wc -l) -eq 1"
    run = f"dhcpcd -1 -B -d -6 -t 18 {dev} >log 2>&1 || rc=$?"
    if node == "h6":
        # With neither M nor O set there is no DHCPv6 exchange to finish.
        # Observe the running client's RA decision before stopping it.
        run = (f"dhcpcd -B -d -p -6 {dev} >log 2>&1 & client=$!; "
               "trap 'kill -TERM $client 2>/dev/null || true' EXIT; "
               "for i in $(seq 1 60); do grep -iq 'no DHCPv6 instruction' log && break; sleep .2; done")
    body = ("mount -t tmpfs -o mode=1777,size=16m tmpfs /tmp; "
            "mount -t tmpfs -o mode=0755,size=8m tmpfs /run; "
            "mount -t tmpfs -o mode=0755,size=8m tmpfs /var/lib/dhcpcd; cd /tmp; "
            "touch resolv.conf; mount --bind /tmp/resolv.conf /etc/resolv.conf; "
            f"rc=0; {run}; cat log; "
            f"cat /etc/resolv.conf; ip -6 addr show dev {dev}; test $rc -eq 0; " + expectation)
    return "unshare --mount --propagation private sh -ec " + quote(body)


def normal_wire():
    # dhcpcd and tcpdump use the client's real network namespace. Their
    # writable state is private to the exercise, including resolv.conf.
    body = r"""
set -eu
mount -t tmpfs -o mode=1777,size=16m tmpfs /tmp
mount -t tmpfs -o mode=0755,size=8m tmpfs /run
mount -t tmpfs -o mode=0755,size=8m tmpfs /var/lib/dhcpcd
cd /tmp
touch resolv.conf
mount --bind /tmp/resolv.conf /etc/resolv.conf
ip -4 addr flush dev h1-eth0 scope global
start_capture() {
tcpdump --immediate-mode -U -Z root -s 0 -i h1-eth0 -w "$1" \
    'udp port 67 or udp port 68 or udp port 546 or udp port 547' >capture.log 2>&1 &
cap=$!
trap 'kill -INT $cap 2>/dev/null || true' EXIT
for i in $(seq 1 40); do grep -q 'listening on h1-eth0' capture.log && break; sleep .1; done
grep 'listening on h1-eth0' capture.log
}
start_capture h1.pcap
dhcpcd -1 -B -d -4 -t 15 h1-eth0
ls -l /var/lib/dhcpcd
test -s /var/lib/dhcpcd/h1-eth0.lease
dhcpcd -1 -B -d -4 -t 15 h1-eth0
kill -INT "$cap"
wait "$cap"
trap - EXIT
cat capture.log
printf 'DHCP_PCAP '; base64 -w0 h1.pcap; echo
dhcpcd -4 -t 15 h1-eth0
dhcpcd -4 -U h1-eth0 > fields
cat fields
for field in reason=REBOOT interface=h1-eth0 host_name=h1 ip_address=10.10.0.50 subnet_mask=255.255.255.0 routers=10.10.0.1 \
             domain_name_servers=8.8.8.8 dhcp_server_identifier=10.10.0.1; do grep -Fx "$field" fields; done
awk -F= '$1=="dhcp_lease_time" && $2>0 && $2<=120 {ok=1} END {exit !ok}' fields
grep -Fx 'nameserver 8.8.8.8' /etc/resolv.conf
ip -4 route show default | grep -F 'default via 10.10.0.1'
start_capture release.pcap
dhcpcd -4 -k h1-eth0
for i in $(seq 1 40); do test ! -e /var/lib/dhcpcd/h1-eth0.lease && break; sleep .1; done
test ! -e /var/lib/dhcpcd/h1-eth0.lease
test -z "$(ip -o -4 addr show dev h1-eth0 scope global)"
kill -INT "$cap"
wait "$cap"
trap - EXIT
printf 'DHCP_RELEASE_PCAP '; base64 -w0 release.pcap; echo
"""
    return "unshare --mount --propagation private sh -ec " + quote(body)


def rogue_race():
    # Both daemons remain on the authored shared LAN. Mounts isolate all files
    # while nsenter selects the actual rogue and h1 network namespaces.
    body = r"""
set -eu
mount -t tmpfs -o mode=1777,size=16m tmpfs /tmp
mkdir /tmp/netns
mount --rbind /run/netns /tmp/netns
mount -t tmpfs -o mode=0755,size=8m tmpfs /run
mount -t tmpfs -o mode=0755,size=8m tmpfs /var/lib/dhcpcd
cd /tmp
touch resolv.conf
mount --bind /tmp/resolv.conf /etc/resolv.conf
cleanup() {
    test -z "${capture:-}" || kill -INT "$capture" 2>/dev/null || true
    nsenter --net=/tmp/netns/h1 dhcpcd -4 -k h1-eth0 >/dev/null 2>&1 || true
    if test -s /tmp/rogue.pid; then kill "$(cat /tmp/rogue.pid)" 2>/dev/null || true; fi
    rm -f /tmp/rogue.pid /tmp/rogue.leases
    # Restore addresses removed by the IPv4 client, including on failure.
    if test -f /tmp/v6-snapshot; then
        python3 -c 'import json,time
x=json.load(open("/tmp/v6-snapshot")); elapsed=int(time.monotonic()-x["time"])
for a in x["addresses"]:
    def remaining(key):
        n=a[key]
        return "forever" if n==4294967295 else str(max(0,n-elapsed))
    valid=remaining("valid_life_time")
    if valid!="0": print(a["local"]+"/"+str(a["prefixlen"]), remaining("preferred_life_time"), valid)
' >/tmp/v6-restore
        cat /tmp/v6-snapshot /tmp/v6-restore
        while read -r addr preferred valid; do
            nsenter --net=/tmp/netns/h1 ip -6 -o addr show dev h1-eth0 | grep -F " $addr " || \
                nsenter --net=/tmp/netns/h1 ip -6 addr add "$addr" dev h1-eth0 preferred_lft "$preferred" valid_lft "$valid"
        done </tmp/v6-restore
        nsenter --net=/tmp/netns/h1 ip -6 addr show dev h1-eth0 scope global
    fi
}
trap cleanup EXIT
nsenter --net=/tmp/netns/rogue dnsmasq --conf-file=/dev/null --port=0 --interface=rogue-eth0 \
  --bind-interfaces --dhcp-range=10.10.0.201,10.10.0.250,255.255.255.0,120 \
  --dhcp-option=option:router,10.10.0.254 --dhcp-option=option:dns-server,6.6.6.6 \
  --dhcp-leasefile=/tmp/rogue.leases --pid-file=/tmp/rogue.pid
test -s /tmp/rogue.pid
nsenter --net=/tmp/netns/h1 ip -6 -j addr show dev h1-eth0 scope global | \
    python3 -c 'import json,sys,time
print(json.dumps({"time":time.monotonic(),"addresses":[a for a in json.load(sys.stdin)[0]["addr_info"] if a.get("family")=="inet6"]}))' >/tmp/v6-snapshot
nsenter --net=/tmp/netns/h1 tcpdump -l -n -vv -i h1-eth0 'udp port 67 or udp port 68' >offers.log 2>&1 &
capture=$!
for i in $(seq 1 40); do grep -q 'listening on h1-eth0' offers.log && break; sleep .1; done
grep 'listening on h1-eth0' offers.log
for attempt in $(seq 1 6); do
    echo "RACE_ATTEMPT $attempt"
    nsenter --net=/tmp/netns/h1 dhcpcd -4 -k h1-eth0 >/dev/null 2>&1 || true
    rm -f /var/lib/dhcpcd/h1-eth0.lease
    nsenter --net=/tmp/netns/h1 ip addr flush dev h1-eth0 scope global
    nsenter --net=/tmp/netns/h1 dhcpcd -1 -B -d -4 -t 15 h1-eth0 >client.log 2>&1 || { cat client.log; exit 1; }
    cat client.log
    nsenter --net=/tmp/netns/h1 dhcpcd -4 -t 15 h1-eth0
    nsenter --net=/tmp/netns/h1 dhcpcd -4 -U h1-eth0 >fields
    cat fields /etc/resolv.conf
    nsenter --net=/tmp/netns/h1 ip -4 addr show dev h1-eth0
    nsenter --net=/tmp/netns/h1 ip -4 route show default
    if test -f /tmp/rogue.leases; then cat /tmp/rogue.leases; fi
    if grep -q 'offered .* from 10.10.0.1' client.log; then
        grep -Fx 'dhcp_server_identifier=10.10.0.1' fields
        grep -Fx 'ip_address=10.10.0.50' fields
        grep -Fx 'routers=10.10.0.1' fields
        grep -Fx 'domain_name_servers=8.8.8.8' fields
        grep -Fx 'nameserver 8.8.8.8' /etc/resolv.conf
        nsenter --net=/tmp/netns/h1 ip -4 route show default | grep -F 'via 10.10.0.1'
    elif grep -q 'offered .* from 10.10.0.254' client.log; then
        grep -Fx 'dhcp_server_identifier=10.10.0.254' fields
        grep -E '^ip_address=10[.]10[.]0[.](20[1-9]|2[1-4][0-9]|250)$' fields
        sed -n 's/^ip_address=//p' fields >rogue-address
        grep -F "$(cat rogue-address)" /tmp/rogue.leases
        grep -Fx 'routers=10.10.0.254' fields
        grep -Fx 'domain_name_servers=6.6.6.6' fields
        grep -Fx 'nameserver 6.6.6.6' /etc/resolv.conf
        nsenter --net=/tmp/netns/h1 ip -4 route show default | grep -F 'via 10.10.0.254'
    else exit 1; fi
    grep -q 'offered .* from 10.10.0.1' client.log && touch legitimate || true
    grep -q 'offered .* from 10.10.0.254' client.log && touch rogue || true
    test ! -e legitimate || test ! -e rogue || break
done
if test -s rogue-address; then
    rogue_ip=$(cat rogue-address)
    nsenter --net=/tmp/netns/r1 sh -ec 'for pid in $(pgrep -x kea-dhcp4); do
        if test "$(readlink /proc/$pid/ns/net)" = "$(readlink /proc/self/ns/net)"; then
            nsenter -t "$pid" -m cat /tmp/kea/leases.csv >/tmp/kea-observed
            cat /tmp/kea-observed
            ! grep -F "$1" /tmp/kea-observed
            exit $?
        fi
    done; exit 1' sh "$rogue_ip"
    echo ROGUE_ABSENT_FROM_KEA
fi
kill -INT "$capture"
wait "$capture" || true
capture=
cat offers.log
for winner in legitimate rogue; do test ! -e "$winner" || echo "OBSERVED_WINNER $winner"; done
kill "$(cat /tmp/rogue.pid)"
rm -f /tmp/rogue.pid /tmp/rogue.leases
test ! -e /tmp/rogue.pid && test ! -e /tmp/rogue.leases
nsenter --net=/tmp/netns/h1 dhcpcd -4 -k h1-eth0 >/dev/null 2>&1 || true
rm -f /var/lib/dhcpcd/h1-eth0.lease
nsenter --net=/tmp/netns/h1 ip addr flush dev h1-eth0 scope global
nsenter --net=/tmp/netns/h1 dhcpcd -1 -B -d -4 -t 15 h1-eth0
nsenter --net=/tmp/netns/h1 dhcpcd -4 -t 15 h1-eth0
nsenter --net=/tmp/netns/h1 dhcpcd -4 -U h1-eth0 >fields
cat fields /etc/resolv.conf
nsenter --net=/tmp/netns/h1 ip -4 route show default
for field in ip_address=10.10.0.50 routers=10.10.0.1 domain_name_servers=8.8.8.8 dhcp_server_identifier=10.10.0.1; do grep -Fx "$field" fields; done
grep -Fx 'nameserver 8.8.8.8' /etc/resolv.conf
echo ROGUE_RECOVERY_OK
"""
    return "unshare --mount --propagation private sh -ec " + quote(body)


def service_table(family):
    # Read the Kea daemon's own lease journal, newest row per address. Use
    # the same network namespace check as for live edits of the active pool.
    read = r"""
import csv, json
from pathlib import Path
rows = {r['address']: r for r in csv.DictReader(Path('/tmp/kea/leases.csv').open())}
print(json.dumps(rows, sort_keys=True))
"""
    if family == 4:
        read += """
for ip, mac, seconds in [('10.10.0.50','00:00:00:00:00:03',120),('10.20.0.50','00:00:00:00:00:05',600)]:
    r=rows[ip]
    assert r['hwaddr']==mac and int(r['valid_lifetime'])==seconds
"""
    else:
        read += """
for ip, pref in [('2001:db8:10::100',300),('2001:db8:20::50',300),('2001:db8:61::100',120)]:
    r=rows[ip]
    assert r['duid'] and int(r['pref_lifetime'])==pref and int(r['valid_lifetime'])==600
assert not any(a.startswith(('2001:db8:62:', '2001:db8:63:')) for a in rows)
"""
    return (f"for pid in $(pgrep -x kea-dhcp{family}); do "
            "if test \"$(readlink /proc/$pid/ns/net)\" = \"$(readlink /proc/self/ns/net)\"; then "
            f"nsenter -t $pid -m python3 -c {quote(read)}; exit $?; fi; done; exit 1")


def relay_state():
    return r"""
ip -4 -o addr show dev r2-eth1 | grep -F ' 10.20.0.1/24 '
ip -6 -o addr show dev r2-eth1 | grep -F ' 2001:db8:20::1/64 '
for pid in $(pgrep -x dhcrelay); do
    if test "$(readlink /proc/$pid/ns/net)" != "$(readlink /proc/self/ns/net)"; then continue; fi
    args=$(tr '\0' ' ' </proc/$pid/cmdline)
    echo "$args"
    case "$args" in
        *" -4 "*) echo "$args" | grep -F '10.0.0.1'; grep -Fi 'Forwarded BOOTREQUEST for 00:00:00:00:00:05 to 10.0.0.1' /proc/$pid/fd/1; four=1 ;;
        *" -6 "*) echo "$args" | grep -E '2001:db8:0::1[% ]r2-eth0'; grep -F 'Relaying Solicit' /proc/$pid/fd/1; six=1 ;;
    esac
done
test "${four:-0}${six:-0}" = 11
"""


def reserve_client_duid():
    # The operator reads the DUID from the service's actual lease table.
    # DUID-LL keeps the same client identity across our private lease stores.
    edit = r"""
import csv, json
from pathlib import Path
lease = next(r for r in reversed(list(csv.DictReader(Path('/tmp/kea/leases.csv').open())))
             if r['address']=='2001:db8:10::100' and int(r['valid_lifetime'])>0)
path = Path('/tmp/kea/server.json')
cfg = json.loads(path.read_text())
pool = next(s for s in cfg['Dhcp6']['subnet6'] if s['subnet']=='2001:db8:10::/64')
pool['reservations']=[{'duid': lease['duid'], 'ip-addresses':['2001:db8:10::50']}]
tmp=path.with_suffix('.new')
tmp.write_text(json.dumps(cfg))
tmp.replace(path)
print(pool['reservations'])
"""
    return ("for pid in $(pgrep -x kea-dhcp6); do "
            "if test \"$(readlink /proc/$pid/ns/net)\" = \"$(readlink /proc/self/ns/net)\"; then "
            f"nsenter -t $pid -m python3 -c {quote(edit)}; kill -HUP $pid; exit 0; fi; done; exit 1")


def checks():
    for node in ("h1", "h2", "h3"):
        dev = f"{node}-eth0"
        yield node, f"bare-{node}", (
            f"ip -br addr show dev {dev}; test -z \"$(ip -o -4 addr show dev {dev})\"; "
            f"test -z \"$(ip -o -6 addr show dev {dev} scope global)\"")
    for node, net, lifetime in (("h1", "10.10.0", 120), ("h2", "10.20.0", 600)):
        address = f"{net}.50"
        gateway = f"{net}.1"
        yield node, f"lease4-{node}", acquire4(node, f"^{address} {gateway} 8[.]8[.]8[.]8 {lifetime}$")
        yield node, f"state4-{node}", (
            f"ip -o -4 addr show dev {node}-eth0 | grep -F ' {address}/24 '; "
            f"ip -4 route show default | grep -F 'default via {gateway} dev {node}-eth0'")
    yield "r2", "relay-uplink-down", "ip link set r2-eth0 down"
    silent = ("mount -t tmpfs -o mode=1777,size=8m tmpfs /tmp; cd /tmp; rc=0; "
              "timeout 8 dhclient -4 -1 -v -pf /tmp/pid -lf /tmp/lease -sf /bin/true h2-eth0 "
              ">/tmp/exchange 2>&1 || rc=$?; cat /tmp/exchange; test $rc -eq 124; "
              "grep -F DHCPDISCOVER /tmp/exchange; ! grep -E 'DHCPOFFER|DHCPACK' /tmp/exchange")
    yield "h2", "relay4-unreachable", (
        "ip -4 address flush dev h2-eth0 scope global; unshare --mount --propagation private sh -ec "
        + quote(silent))
    yield "r2", "relay-uplink-up", "ip link set r2-eth0 up"
    yield "h2", "relay4-restored", acquire4("h2", "^10[.]20[.]0[.]50 10[.]20[.]0[.]1 8[.]8[.]8[.]8 600$")
    yield "h3", "lease4-h3", acquire4("h3", r"^10[.]51[.]0[.](1[0-9][0-9]|200) ")
    yield "h3", "mac-h3", "ip link show dev h3-eth0 | grep -F link/ether"

    yield "r1", "edit-h3-pool", edit_h3_pool()
    yield "h3", "edited-h3-lease", (
        "ip -4 addr flush dev h3-eth0 scope global; "
        + acquire4("h3", "^10[.]51[.]0[.]50 10[.]51[.]0[.]1 8[.]8[.]8[.]8 120$"))
    yield "h3", "edited-h3-state", (
        "ip -4 addr show dev h3-eth0 | grep -F 10.51.0.50/24; "
        "ip route show default | grep -F 'default via 10.51.0.1'")
    for node, prefix, suffix, pref in (("h1", 10, "100", 300), ("h2", 20, "50", 300), ("h4", 61, "100", 120)):
        addr = f"2001:db8:{prefix}::{suffix}"
        yield node, f"lease6-{node}", automatic_ipv6(node) if node == "h4" else acquire6(node, addr, pref, 600)
        yield node, f"state6-{node}", f"ip -o -6 addr show dev {node}-eth0 | grep -F ' {addr}/'"

    yield "h5", "dhcp6-information", automatic_ipv6("h5")
    yield "h6", "slaac-only-instructions", automatic_ipv6("h6")
    for node, prefix in (("h5", 62), ("h6", 63)):
        # Linux assigns these addresses from the prefixes advertised by Zebra.
        yield node, f"slaac-{node}", (
            f"ip -o -6 addr show dev {node}-eth0 scope global | grep -F ' 2001:db8:{prefix}:' | grep -F '/64 '")
    for node in ("h4", "h5", "h6"):
        yield node, f"ra-default-{node}", (
            f"ip -6 route show default dev {node}-eth0 | grep -F 'default via fe80:' | grep -w ra")
    yield "r2", "relay-state", relay_state()
    yield "r1", "kea4-leases", service_table(4)
    yield "r1", "kea6-leases", service_table(6)
    yield "rogue", "rogue-race", rogue_race()
    yield "h1", "normal-wire-exchanges", normal_wire()
    yield "r1", "reserve-by-observed-duid", reserve_client_duid()
    yield "h1", "duid-reservation-lease", (
        "ip -6 address del 2001:db8:10::100/128 dev h1-eth0; " + acquire6("h1", "2001:db8:10::50", 300, 600))
    yield "h4", "preferred-lifetime-expired", (
        "for i in $(seq 1 132); do if ip -6 -o addr show dev h4-eth0 | "
        "grep -F '2001:db8:61::100/' | grep -F deprecated | grep -F 'preferred_lft 0sec'; "
        "then exit 0; fi; sleep 1; done; ip -6 addr show dev h4-eth0; exit 1")


if __name__ == "__main__":
    status = main("dhcp-lab", checks, __doc__, timeouts={"preferred-lifetime-expired": 150, "normal-wire-exchanges": 80, "rogue-race": 180})
    if "--check-run" in sys.argv:
        run = Path(sys.argv[sys.argv.index("--check-run") + 1])
        try:
            verify_capture(run)
        except (ValueError, OSError) as err:
            print(f"DHCP packet verification failed: {err}", file=sys.stderr)
            status = 1
    raise SystemExit(status)
