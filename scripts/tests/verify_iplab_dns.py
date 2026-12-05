#!/usr/bin/env python3
"""Assert DNS responses, cache TTLs and secondary data in the pinned DNS guide."""

from shlex import quote

from verify_iplab_static import main


def client_resolver(command):
    # The runner shares the filesystem across hosts. Give only this client
    # invocation its Canvas resolv.conf in a private mount namespace.
    setup = ("f=$(mktemp); printf 'nameserver 10.0.5.2\\n' > \"$f\"; "
             "mount --bind \"$f\" /etc/resolv.conf; rm \"$f\"; ")
    return "unshare --mount --propagation private sh -ec " + quote(setup + command)


def dns_control(command):
    # The daemon's key and control files are private to its mount namespace.
    daemon_pid = ("pid=$(ss -Hlunp 'sport = :53' | "
                  r"""sed -n 's/.*"named",pid=\([0-9][0-9]*\),.*/\1/p' | head -1); """
                  'test -n "$pid"; ')
    setup = "ctl() { rndc -k /tmp/control.key -s 127.0.0.1 \"$@\"; }; "
    return daemon_pid + 'nsenter --mount="/proc/$pid/ns/mnt" -- sh -ec ' + quote(setup + command)


def knot_control(command):
    daemon_pid = ("pid=$(ss -Hlunp 'sport = :53' | "
                  r"""sed -n 's/.*"knotd",pid=\([0-9][0-9]*\),.*/\1/p' | head -1); """
                  'test -n "$pid"; ')
    setup = 'ctl() { knotc -s /tmp/knot.sock "$@"; }; '
    return daemon_pid + 'nsenter --mount="/proc/$pid/ns/mnt" -- sh -ec ' + quote(setup + command)


def knot_zone_add(owner, address):
    zone = "example.com."
    return knot_control(
        f"ctl zone-begin {zone}; trap 'ctl zone-abort {zone}' EXIT; "
        f"ctl zone-set {zone} {owner}.{zone} 300 A {address}; ctl zone-commit {zone}; trap - EXIT"
    )


def knot_transfer_acl(change):
    field = quote("zone[example.com.].acl")
    return knot_control(
        "ctl conf-begin; trap 'ctl conf-abort' EXIT; "
        f"ctl {change.format(field=field)}; ctl conf-commit; trap - EXIT"
    )


def cache_assertion(action, assertion="cat /tmp/named.cache"):
    return dns_control(
        action + "; rm -f /tmp/named.cache; ctl dumpdb -cache; "
        "for i in 1 2 3 4 5; do if grep -q 'Dump complete' /tmp/named.cache; then break; fi; sleep .2; done; "
        f"grep 'Dump complete' /tmp/named.cache; {assertion}"
    )


def resolver_capture(label):
    path = f"/artifacts/live/{label}"
    return (
        "timeout --foreground -s INT -k 2s 7s tcpdump -Z root --immediate-mode -U -c 128 "
        f"-s 256 -i res1-eth0 -w {path}.pcap -- 'port 53' </dev/null >/dev/null 2>{path}.log & "
        f"for i in 1 2 3 4 5; do grep -q 'listening on' {path}.log && break; sleep .2; done; "
        f"grep 'listening on' {path}.log"
    )


def resolver_packets(label, *, upstream):
    path = f"/artifacts/live/{label}"
    client = r"10[.]0[.]6[.]2[.][0-9]+ > 10[.]0[.]5[.]2[.]53"
    checks = [
        f"for i in $(seq 1 50); do grep -q 'packets captured' {path}.log && break; sleep .2; done",
        f"grep 'packets captured' {path}.log",
        f"trace=$(tcpdump -nn -r {path}.pcap); printf '%s\\n' \"$trace\"",
        f"printf '%s\\n' \"$trace\" | grep -E {quote(client)}",
    ]
    if upstream:
        for part in ("1", "2", "(3|4)"):
            request = (rf"(10[.]0[.]5[.]2[.][0-9]+ > 10[.]0[.]{part}[.]2"
                       rf"|2001:db8:5::2[.][0-9]+ > 2001:db8:{part}::2)[.]53")
            checks.append(f"printf '%s\\n' \"$trace\" | grep -E {quote(request)}")
    else:
        checks.append("""! printf '%s\\n' "$trace" | grep -E '(10[.]0[.]5[.]2|2001:db8:5::2)[.][0-9]+ > [0-9a-f:.]+[.]53'""")
    return "; ".join(checks)


def secondary_retry_due():
    return ("status=$(ctl zonestatus example.com); echo \"$status\"; "
            "next=$(echo \"$status\" | sed -n 's/^next refresh: //p'); test -n \"$next\"; "
            'remaining=$(($(date -d "$next" +%s) - $(date +%s))); '
            'echo "retry due in $remaining seconds"; test "$remaining" -ge 45; test "$remaining" -le 65')


def reported_stats(queries, noerror, nxdomain):
    expected = (f"A {queries}", f"NOERROR {noerror}", f"NXDOMAIN {nxdomain}")
    return 'stats=$(show_dns_stats); echo "$stats"; ' + "; ".join(
        f'echo "$stats" | grep -Fx {quote(line)}' for line in expected
    )


def checks():
    resolver = "@10.0.5.2"
    cmd = "dig +time=2 +tries=1"
    short = f"{cmd} +short"
    yield "res1", "flush-cold-cache", dns_control("ctl flush")
    yield "res1", "start-cold-trace", resolver_capture("dns-cold")
    yield "client1", "cold-answer", f"{short} {resolver} web.example.com A | grep -Fx 10.0.3.2"
    yield "res1", "cold-resolver-walk", resolver_packets("dns-cold", upstream=True)
    yield "client1", "trace-delegations", client_resolver(
        f"trace=$({cmd} {resolver} +trace web.example.com A); echo \"$trace\"; "
        "printf '%s\\n' \"$trace\" | awk '$1==\"com.\" && $4==\"NS\" {t=NR} "
        "$1==\"example.com.\" && $4==\"NS\" && t && NR>t {d=NR} "
        "$1==\"web.example.com.\" && $5==\"10.0.3.2\" && d && NR>d {ok=1} END {exit !ok}'")
    yield "res1", "cache-referrals-and-answer", cache_assertion(":", """awk '
        /^[^;[:space:]]/ {owner=$1}
        owner=="com." && /[[:space:]]NS[[:space:]]/ && /ns[.]com[.]/ {tld=1; print}
        owner=="example.com." && /[[:space:]]NS[[:space:]]/ && /ns[12][.]example[.]com[.]/ {child=1; print}
        owner=="ns.com." && /[[:space:]]A[[:space:]]/ && /10[.]0[.]2[.]2/ {glue=1; print}
        owner=="web.example.com." && /[[:space:]]A[[:space:]]/ && /10[.]0[.]3[.]2/ {answer=1; print}
        END {exit !(tld && child && glue && answer)}' /tmp/named.cache""")
    yield "res1", "start-warm-trace", resolver_capture("dns-warm")
    yield "client1", "warm-answer", f"{short} {resolver} web.example.com A | grep -Fx 10.0.3.2"
    yield "res1", "warm-resolver-hit", resolver_packets("dns-warm", upstream=False)
    extract = f"{cmd} {resolver} web.example.com A +noall +answer | awk '$5==\"10.0.3.2\" {{print $2}}'"
    yield "client1", "cache-decay", (
        f"first=$({extract}); sleep 2; second=$({extract}); echo \"TTL $first -> $second\"; "
        'test "$first" -le 120; test "$second" -gt 0; test "$second" -lt "$first"')
    yield "res1", "cache-positive-expires", (
        "sleep 122; " + cache_assertion(":", "! grep -E '^web[.]example[.]com[.].*[[:space:]]A[[:space:]]' /tmp/named.cache")
    )
    yield "res1", "start-expiry-trace", resolver_capture("dns-after-expiry")
    yield "client1", "answer-after-expiry", f"{short} {resolver} web.example.com A | grep -Fx 10.0.3.2"
    yield "res1", "walk-after-expiry", resolver_packets("dns-after-expiry", upstream=True)
    yield "client1", "nxdomain", (
        f"output=$({cmd} {resolver} nosuch.example.com A); echo \"$output\"; "
        "echo \"$output\" | grep -F 'status: NXDOMAIN'; "
        "echo \"$output\" | awk '$4==\"SOA\" && $2<=30 && $2>0 {ok=1} END {exit !ok}'")
    yield "client1", "recursive-aaaa", f"{short} {resolver} web.example.com AAAA | grep -Fx 2001:db8:3::2"
    yield "res1", "cache-before-flush", (
        cache_assertion(":") + " | "
        "awk '/^web[.]example[.]com[.]/ && $3 == \"A\" && $4 == \"10.0.3.2\" {print; web=1} "
        "/^nosuch[.]example[.]com[.]/ && /NXDOMAIN/ {print; denial=1} END {exit !(web && denial)}'"
    )
    yield "res1", "flush-one-cache", cache_assertion(
        "ctl flushname web.example.com",
        "grep -F 'nosuch.example.com.' /tmp/named.cache; ! grep -E '^web[.]example[.]com[.]' /tmp/named.cache",
    )
    yield "res1", "flush-all-cache", cache_assertion(
        "ctl flush", "! grep -E '^(web|nosuch)[.]example[.]com[.]' /tmp/named.cache",
    )
    yield "client1", "authoritative-aa", (
        f"output=$({cmd} @10.0.3.2 ns1.example.com A); echo \"$output\"; "
        "echo \"$output\" | grep -F 'flags: qr aa'; "
        "echo \"$output\" | awk '$4==\"A\" && $5==\"10.0.3.2\" {ok=1} END {exit !ok}'")
    for identifier, query, answers in (
        ("alias", "alias.example.com A", ["web.example.com.", "10.0.3.2"]),
        ("server-reverse", "-x 10.0.3.2", ["ns1.example.com.", "web.example.com.", "mail.example.com."]),
        ("client-reverse", "-x 10.0.6.2", ["client1.example.com."]),
    ):
        expected = " ".join(sorted(answers))
        yield "client1", identifier, (
            f"reply=$({short} {resolver} {query} | sort | paste -sd' ' -); echo \"$reply\"; "
            f'test "$reply" = {quote(expected)}')
    yield "client1", "hostname-ping", client_resolver(
        "ping -4 -n -c 3 -i .2 -W 1 web.example.com | grep -F '3 packets transmitted, 3 received'")
    yield "client1", "recursive-ipv6", f"{short} @2001:db8:5::2 web.example.com AAAA | grep -Fx 2001:db8:3::2"
    yield "auth1", "query-counters-before", "show_dns_stats --reset; " + reported_stats(0, 0, 0)
    yield "client1", "query-burst", (
        f"for i in $(seq 1 5); do {short} @10.0.3.2 web.example.com A | grep -Fx 10.0.3.2; done; "
        f"for i in $(seq 1 3); do {cmd} @10.0.3.2 missing.example.com A | grep -F 'status: NXDOMAIN'; done"
    )
    yield "auth1", "query-counters-after", reported_stats(8, 5, 3)
    yield "auth1", "query-counters-reset", "show_dns_stats --reset; " + reported_stats(0, 0, 0)
    yield "client1", "query-after-counters-reset", (
        f"{short} @10.0.3.2 web.example.com A | grep -Fx 10.0.3.2"
    )
    yield "auth1", "query-counters-after-reset", reported_stats(1, 1, 0)

    yield "auth1", "add-app-record", knot_zone_add("app", "10.0.3.99")
    yield "client1", "read-app-record", f"{short} @10.0.3.2 app.example.com A | grep -Fx 10.0.3.99"
    secondary = f"{cmd} @10.0.4.2"
    yield "client1", "secondary-data", (
        f"for i in $(seq 1 20); do if {secondary} app.example.com A +short | grep -Fx 10.0.3.99; "
        "then break; fi; sleep 1; done; "
        f"{secondary} app.example.com A +short | grep -Fx 10.0.3.99; "
        f"{secondary} web.example.com A +short | grep -Fx 10.0.3.2; "
        f"{secondary} example.com SOA +noall +comments | grep -F 'flags: qr aa'")
    yield "client1", "secondary-soa-timers", (
        f"{secondary} example.com SOA +short | grep -E ' [1-9][0-9]* 3600 60 600 300$'")
    yield "client1", "secondary-reverse", (
        f"{secondary} -x 10.0.6.2 +short | grep -Fx client1.example.com.")
    yield "auth1", "initial-axfr-sent", knot_control(
        "cat /tmp/knot.log; grep -E '\\[example[.]com[.]\\] AXFR, outgoing, remote 10[.]0[.]4[.]2@.*started, serial 1$' "
        "/tmp/knot.log")
    yield "auth2", "initial-axfr-received", dns_control(
        "cat /tmp/transfers.log; grep -F \"transfer of 'example.com/IN' from 10.0.3.2#53\" /tmp/transfers.log; "
        "grep -E 'example[.]com/IN.*Transfer completed: .* [1-9][0-9]* bytes.*[(]serial 1[)]' /tmp/transfers.log")
    request = ("server 127.0.0.1\nzone example.com.\n"
               "update add secondary-only.example.com. 300 A 10.0.4.99\nsend\n")
    yield "auth2", "reject-secondary-write", (
        f"out=$(printf %s {quote(request)} | nsupdate -v 2>&1) && exit 1; echo \"$out\"; "
        'echo "$out" | grep -E "(NOTAUTH|REFUSED)"')

    yield "auth1", "add-brandnew-record", knot_zone_add("brandnew", "10.0.3.100")
    yield "client1", "replicated-brandnew", (
        f"for i in $(seq 1 30); do if {secondary} brandnew.example.com A +short | grep -Fx 10.0.3.100; "
        f"then {secondary} example.com SOA +short | awk '$3>=3 {{ok=1;print}} END {{exit !ok}}'; exit $?; "
        "fi; sleep 1; done; exit 1")
    yield "auth1", "primary-notify-and-ixfr", knot_control(
        "cat /tmp/knot.log; "
        "grep -E '\\[example[.]com[.]\\] notify, outgoing, remote .*serial 3' /tmp/knot.log; "
        "grep -E '\\[example[.]com[.]\\] IXFR, outgoing, remote 10[.]0[.]4[.]2@.*serial 2 -> 3' /tmp/knot.log")
    yield "auth2", "compare-transfer-sizes", dns_control(
        r"""awk '/example[.]com\/IN/ && /Transfer completed: / && /serial [13][)]/ {
            for(i=2;i<=NF;i++) if($i ~ /^bytes[,]?$/) {
                if(/serial 1[)]/) full=$(i-1); else incremental=$(i-1)
            }
        } END {print "AXFR bytes",full,"IXFR bytes",incremental; exit !(incremental>0 && full>incremental)}' /tmp/transfers.log"""
    )
    yield "auth2", "refresh-current-zone", dns_control(
        "before=$(grep -c 'Transfer completed:' /tmp/transfers.log); "
        "ctl refresh example.com; sleep 2; ctl zonestatus example.com; "
        'test "$(grep -c \'Transfer completed:\' /tmp/transfers.log)" -eq "$before"')
    yield "auth2", "retransfer-current-zone", dns_control(
        "before=$(grep -Ec 'Transfer completed: .*[(]serial 3[)]' /tmp/transfers.log); "
        "ctl retransfer example.com; for i in $(seq 1 20); do "
        'after=$(grep -Ec \'Transfer completed: .*[(]serial 3[)]\' /tmp/transfers.log); '
        'if test "$after" -gt "$before"; then tail -n 8 /tmp/transfers.log; exit 0; fi; sleep .2; done; exit 1')

    # Refresh the real 600-second SOA expiry clock before removing the primary.
    yield "auth2", "refresh-before-cut", dns_control("ctl refresh example.com; sleep 2; ctl zonestatus example.com")
    yield "auth1", "cut-dns-primary", "ip link set auth1-eth0 down; ip -br link show auth1-eth0 | grep -F DOWN"
    yield "auth2", "primary-unreachable", (
        f"out=$({cmd} @10.0.3.2 example.com SOA 2>&1) && exit 1; echo \"$out\"; "
        'echo "$out" | grep -E "timed out|no servers could be reached"'
    )
    yield "auth2", "primary-retry-timer", dns_control(
        "ctl refresh example.com; for i in $(seq 1 15); do status=$(ctl zonestatus example.com); "
        "next=$(echo \"$status\" | sed -n 's/^next refresh: //p'); "
        'if test -n "$next"; then remaining=$(($(date -d "$next" +%s) - $(date +%s))); '
        'if test "$remaining" -ge 45 && test "$remaining" -le 65; then echo "$status"; '
        'echo "retry due in $remaining seconds"; exit 0; fi; fi; sleep 1; done; echo "$status"; exit 1')
    secondary = f"{cmd} @10.0.4.2 web.example.com A"
    yield "client1", "secondary-before-expiry", (
        f"out=$({secondary}); echo \"$out\"; echo \"$out\" | grep -F 'flags: qr aa'; "
        """echo "$out" | grep -F '10.0.3.2'"""
    )
    yield "client1", "secondary-soa-expires", (
        f"first=$(date +%s); for i in $(seq 1 125); do out=$({secondary}); "
        'if echo "$out" | grep -qE "status: SERVFAIL"; then '
        'elapsed=$(($(date +%s) - first)); echo "$out"; echo "Elapsed since first query: $elapsed seconds"; '
        'test "$elapsed" -ge 565 && test "$elapsed" -le 620; exit $?; fi; sleep 5; done; exit 1'
    )
    yield "auth1", "restore-dns-primary", (
        "ip link set auth1-eth0 up; ip route replace default via 10.0.3.1 dev auth1-eth0; "
        "ip -6 route replace default via 2001:db8:3::1 dev auth1-eth0; ip route show default; ip -6 route show default"
    )
    yield "auth2", "primary-soa-after-restore", (
        f"for i in $(seq 1 8); do soa=$({cmd} @10.0.3.2 example.com SOA +short); "
        'if echo "$soa" | awk \'$3==3 {found=1; print} END {exit !found}\'; then exit 0; fi; sleep 1; done; exit 1')
    yield "auth2", "refresh-after-cut", dns_control("ctl refresh example.com")
    yield "client1", "secondary-after-expiry", (
        f"""start=$(date +%s); while test $(($(date +%s) - start)) -lt 75; do out=$({secondary}); """
        """if echo "$out" | grep -q 'flags: qr aa' && echo "$out" | grep -q '10.0.3.2'; then """
        """echo "$out"; echo "recovered in $(($(date +%s) - start)) seconds"; exit 0; """
        'fi; sleep 1; done; echo "$out"; exit 1'
    )
    # Keep later ACL checks independent if refresh did not recover the zone.
    yield "auth2", "acl-fixture-ready", (
        f"out=$({secondary}); if echo \"$out\" | grep -q 'flags: qr aa' && "
        "echo \"$out\" | grep -q '10.0.3.2'; then exit 0; fi; "
        + dns_control("ctl retransfer example.com; tail -n 16 /tmp/transfers.log") + "; "
        + f"for i in $(seq 1 18); do out=$({secondary}); if echo \"$out\" | grep -q 'flags: qr aa' && "
        "echo \"$out\" | grep -q '10.0.3.2'; then echo \"$out\"; exit 0; fi; sleep 1; done; echo \"$out\"; exit 1"
    )

    yield "client1", "prime-access-cache", f"{short} {resolver} web.example.com A | grep -Fx 10.0.3.2"
    yield "res1", "refuse-client-subnet", dns_control(
        "cp /tmp/named.conf /tmp/named.allowed; "
        r"""sed -i 's@allow-recursion {@allow-recursion { !10.0.6.0/24;@' /tmp/named.conf; """
        "grep -F 'allow-recursion { !10.0.6.0/24;' /tmp/named.conf; ctl reconfig"
    )
    yield "client1", "resolver-refused", (
        f"out=$({cmd} {resolver} web.example.com A); echo \"$out\"; echo \"$out\" | grep -F 'status: REFUSED'"
    )
    yield "res1", "restore-client-subnet", dns_control(
        "mv /tmp/named.allowed /tmp/named.conf; ctl reconfig"
    )
    yield "res1", "cache-after-acl", (
        cache_assertion(":") + " | awk '/^web[.]example[.]com[.]/ && $3==\"A\" && $4==\"10.0.3.2\" {print; ok=1} END {exit !ok}'"
    )
    yield "client1", "resolver-after-acl", f"{short} {resolver} web.example.com A | grep -Fx 10.0.3.2"

    transfer = f"{cmd} @10.0.3.2 example.com AXFR"
    yield "auth2", "authorized-transfer", f"out=$({transfer}); echo \"$out\"; echo \"$out\" | grep -F 'XFR size:'"
    yield "auth1", "remove-transfer-acl", knot_transfer_acl("conf-unset {field}")
    yield "auth2", "transfer-denied", (
        f"""out=$({transfer}) || :; printf '%s\\n' "$out"; """
        """echo "$out" | grep -F 'Transfer failed'; if echo "$out" | grep -F 'XFR size:'; then exit 1; fi; """
        f"out=$({cmd} @10.0.3.2 web.example.com A); echo \"$out\"; "
        """echo "$out" | grep -F 'flags: qr aa'; """
        """echo "$out" | awk '$4=="A" && $5=="10.0.3.2" {ok=1} END {exit !ok}'"""
    )
    yield "auth2", "forced-transfer-refused", dns_control(
        'offset=$(wc -l < /tmp/transfers.log); ctl retransfer example.com; '
        'for i in $(seq 1 15); do log=$(tail -n +$((offset+1)) /tmp/transfers.log); '
        'if echo "$log" | grep -E "example[.]com/IN.*Transfer status: NOTAUTH"; '
        'then exit 0; fi; sleep 1; done; echo "$log"; exit 1')
    yield "auth2", "denied-transfer-retry-due", dns_control(secondary_retry_due())
    yield "client1", "secondary-still-authoritative", (
        f"out=$({cmd} @10.0.4.2 web.example.com A); echo \"$out\"; "
        """echo "$out" | grep -F 'status: NOERROR'; echo "$out" | grep -F 'flags: qr aa'; """
        """echo "$out" | grep -F '10.0.3.2'"""
    )
    yield "auth1", "restore-transfer-acl", knot_transfer_acl("conf-set {field} transfer_example_com")
    yield "auth2", "transfer-recovered", f"out=$({transfer}); echo \"$out\"; echo \"$out\" | grep -F 'XFR size:'"
    yield "auth2", "retransfer-after-acl", dns_control(
        'offset=$(wc -l < /tmp/transfers.log); '
        "ctl retransfer example.com; for i in $(seq 1 15); do "
        'log=$(tail -n +$((offset+1)) /tmp/transfers.log); '
        'if echo "$log" | grep -E "example[.]com/IN.*Transfer completed: .* [1-9][0-9]* bytes.*[(]serial 3[)]"; '
        'then ctl zonestatus example.com | grep -Fx "serial: 3"; exit $?; fi; sleep 1; done; '
        'tail -n 16 /tmp/transfers.log; ctl zonestatus example.com; exit 1')
    yield "client1", "secondary-after-acl", (
        f"out=$({secondary}); echo \"$out\"; echo \"$out\" | grep -F 'status: NOERROR'; "
        "echo \"$out\" | grep -F 'flags: qr aa'; echo \"$out\" | grep -F '10.0.3.2'")

    yield "client1", "root-referral-glue", (
        f"out=$({cmd} @10.0.1.2 com NS +norecurse); echo \"$out\"; "
        """echo "$out" | awk '$1=="com." && $4=="NS" && $5=="ns.com." {ns=1} """
        """$1=="ns.com." && $4=="A" && $5=="10.0.2.2" {glue=1} END {exit !(ns && glue)}'"""
    )
    yield "tld1", "cut-tld-link", "ip link set tld1-eth0 down; test -z \"$(ip -o link show up dev tld1-eth0)\""
    yield "res1", "flush-for-tld-cut", dns_control("ctl flush")
    yield "client1", "resolver-after-tld-cut", (
        f"out=$(dig +time=14 +tries=1 {resolver} web.example.com A); echo \"$out\"; "
        "echo \"$out\" | grep -F 'status: SERVFAIL'"
    )
    yield "res1", "root-referral-survives-tld-cut", cache_assertion(":", """awk '
        /^[^;[:space:]]/ {owner=$1}
        owner=="com." && /[[:space:]]NS[[:space:]]/ && /ns[.]com[.]/ {referral=1; print}
        owner=="web.example.com." && /[[:space:]]A[[:space:]]/ {answer=1}
        END {exit !(referral && !answer)}' /tmp/named.cache""")
    yield "tld1", "restore-tld-link", (
        "ip link set tld1-eth0 up; ip route replace default via 10.0.2.1 dev tld1-eth0; "
        "ip -6 route replace default via 2001:db8:2::1 dev tld1-eth0")
    yield "res1", "flush-after-tld-restore", dns_control("ctl flush")
    yield "client1", "answer-after-tld-restore", f"{short} {resolver} web.example.com A | grep -Fx 10.0.3.2"


if __name__ == "__main__":
    raise SystemExit(main("dns-lab", checks, __doc__, timeouts={"cache-positive-expires": 135,
                                                               "secondary-soa-expires": 655,
                                                               "secondary-after-expiry": 80,
                                                               "acl-fixture-ready": 60}))
