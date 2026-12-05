#!/usr/bin/env python3
"""Verify signed delegations, transfers and denial proofs on the pinned private DNS tree."""

from shlex import quote

from verify_iplab_dns import cache_assertion, dns_control
from verify_iplab_static import main


PUBLIC = "/run/frr/mnr-dnssec-lab-r1/dnssec-public"
DIG = "dig +time=2 +tries=1 +nosplit +dnssec"
RES = "@10.0.5.2"


def query(server, question, assertions):
    """Retain the complete DNS reply and check each part of it."""
    return "; ".join([f"answer=$({DIG} {server} {question})", 'echo "$answer"',
                      *[f'echo "$answer" | {check}' for check in assertions]])


AD = "grep -E '^;; flags: [^;]* ad[ ;]'"
AA = "grep -E '^;; flags: [^;]* aa[ ;]'"
OK = "grep -F 'status: NOERROR'"
SIGNED_A = """awk '$4=="A" && $5=="10.0.6.100" {a=1} $4=="RRSIG" && $5=="A" && $6==13 {s=1} END{exit !(a && s)}'"""
DELEGATION = "example.com. DS"
ZERO_DIGEST = "0" * 64
BOGUS_COUNT = """awk '/DNSSEC validation failed/ {n=$1} END {print n+0}' /tmp/named.stats"""


NAMED_PID = r"""pid=$(ss -Hlunp 'sport = :53' | sed -n 's/.*"named",pid=\([0-9]*\),.*/\1/p' | head -1); test -n "$pid"; test "$(readlink /proc/$pid/ns/net)" = "$(readlink /proc/self/ns/net)" """


def install_parent_ds(serial, digest):
    # Edit the authorized lab parent's original unsigned zone, retain its key
    # tag, and use its existing signer. Re-sign with a new SOA on every reload.
    return dns_control(
        f"cd /tmp; awk -v serial={serial} -v digest={quote(digest)} '"
        '$3=="SOA" {$6="(" serial; soa=1} '
        '$1=="example.com." {for(i=2;i<=NF-4;i++) if($i=="DS" && $(i+2)==13 && $(i+3)==2) '
        '{if(digest!="") $(i+4)=digest; ds=1}} '
        "{print} END {exit !(soa && ds)}' zone-0 > zone-delegation; "
        "dnssec-signzone -n 1 -S -o com. -f zone-0.next zone-delegation; "
        "mv zone-0.next zone-0.signed; ctl reload com."
    )


def parent_ds(serial, stale):
    expected = f"{PUBLIC}/auth1.ds"
    digest_source = ZERO_DIGEST if stale else f"$(awk '{{print $NF}}' {expected})"
    return (
        f"tag=$(awk '{{print $(NF-3)}}' {expected}); digest={digest_source}; "
        f"soa=$({DIG} @10.0.2.2 com. SOA +short); echo \"$soa\"; "
        f"echo \"$soa\" | awk '$3=={serial} {{ok=1}} END{{exit !ok}}'; "
        f"reply=$({DIG} @10.0.2.2 {DELEGATION} +noall +answer); echo \"$reply\"; "
        """echo "$reply" | awk -v tag="$tag" -v digest="$digest" '$4=="DS" && $5==tag && """
        """$6==13 && $7==2 && toupper($8)==toupper(digest) {ok=1} END{exit !ok}'"""
    )


def prepublish(role):
    # The current key stays active while the successor is published for
    # validators to cache. Private material stays inside auth1's mount.
    flag = "-f KSK " if role == "ksk" else ""
    publish = ("cd /tmp; "
               f"key=$(dnssec-keygen -q -a ECDSAP256SHA256 {flag}-P now -A +1d example.com.); "
               f'echo "$key" > {PUBLIC}/new-{role}.name; '
               f'dnssec-dsfromkey -A -2 "$key.key" > {PUBLIC}/new-{role}.ds; '
               "dnssec-signzone -n 1 -S -N unixtime -o example.com. -f zone-0.next zone-0; "
               "mv zone-0.next zone-0.signed")
    return NAMED_PID + f'; nsenter -t "$pid" -m sh -ec {quote(publish)}; kill -HUP "$pid"'


def wait_keys(role, flags):
    # Print the key identifiers as computed from the DNSKEY response. Serial
    # polling handles BIND's asynchronous HUP and transfer completion.
    return (f"new=$(awk '{{print $(NF-3)}}' {PUBLIC}/new-{role}.ds); "
            f"for i in $(seq 1 15); do reply=$({DIG} @10.0.3.2 example.com DNSKEY +noall +answer); "
            f"""count=$(echo "$reply" | awk '$4=="DNSKEY" && $5=={flags} {{n++}} END{{print n+0}}'); """
            'if test "$count" -eq 2 && echo "$reply" | dnssec-dsfromkey -A -2 -f - example.com. | '
            """awk -v want="$new" '$(NF-3)==want {found=1} END{exit !found}'; then """
            'echo "$reply"; echo "successor tag $new"; exit 0; fi; sleep 1; done; exit 1')


def checks():
    for name, zone, server in (("root1", ".", "@10.0.1.2"), ("tld1", "com.", "@10.0.2.2"),
                               ("auth1", "example.com.", "@10.0.3.2")):
        yield "client1", f"keys-{name}", query(server, f"{zone} DNSKEY", [
            OK, AA, """awk '$4=="DNSKEY" && $6==3 && $7==13 {k[$5]++} END{exit !(k[256] && k[257])}'""",
            """awk '$4=="RRSIG" && $5=="DNSKEY" && $6==13 {s=1} END{exit !s}'"""])
        # Recompute the SHA-256 fingerprint directly from the published KSK.
        file = f"{PUBLIC}/{name}.ds"
        expected = f"awk '{{print $(NF-3),$(NF-2),$(NF-1),$NF}}' {file}"
        commands = [
            f"keys=$({DIG} {server} {zone} DNSKEY +noall +answer)",
            f'computed=$(echo "$keys" | dnssec-dsfromkey -2 -f - {zone} | '
            "awk '{print $(NF-3),$(NF-2),$(NF-1),$NF}')",
            f'expected=$({expected}); echo "{zone} DS $computed"; '
            'test -n "$expected"; test "$computed" = "$expected"']
        if name != "root1":
            parent = "@10.0.1.2" if name == "tld1" else "@10.0.2.2"
            commands.append(f'delegated=$({DIG} {parent} {zone} DS +short | grep -E "^[0-9]+ 13 2 "); '
                            'test "$delegated" = "$expected"')
        yield "client1", f"ds-{name}", "; ".join(commands)
    yield "client1", "positive", query(RES, "web.example.com A", [OK, AD, SIGNED_A])
    yield "client1", "positive-v6", query("@2001:db8:5::2", "web.example.com A", [OK, AD, SIGNED_A])
    yield "client1", "independent-validation", (
        f'answer=$(delv -a {PUBLIC}/root.anchor {RES} web.example.com A 2>&1); echo "$answer"; '
        'echo "$answer" | grep -F "fully validated"; '
        f'echo "$answer" | {SIGNED_A}')
    yield "client1", "secondary-answer", query("@10.0.4.2", "web.example.com A", [OK, AA, SIGNED_A])
    yield "client1", "same-signature", (
        f'sig() {{ {DIG} "$1" web.example.com A +noall +answer | '
        """awk '$4=="RRSIG" && $5=="A" {$1=$2=$3=$4=""; print}'; }; """
        'a=$(sig @10.0.3.2); b=$(sig @10.0.4.2); echo "$a"; echo "$b"; test -n "$a"; test "$a" = "$b"')
    yield "auth2", "secondary-no-private-keys", (
        r"""pid=$(ss -Hlunp 'sport = :53' | sed -n 's/.*"named",pid=\([0-9]*\),.*/\1/p' | head -1); """
        'test -n "$pid"; test -f /proc/$pid/root/tmp/zone-0; '
        'test -z "$(find /proc/$pid/root/tmp -name \'*.private\' -print -quit)"; echo "secondary stores no private keys"')
    yield "res1", "bogus-counter-baseline", dns_control(f"ctl stats; {BOGUS_COUNT} > /tmp/bogus.before")
    yield "tld1", "set-stale-parent-ds", install_parent_ds(2, ZERO_DIGEST)
    yield "client1", "stale-parent-ds-visible", parent_ds(2, stale=True)
    yield "res1", "flush-after-stale-ds", dns_control("ctl flush")
    yield "client1", "stale-ds-servfail", query(RES, "web.example.com A", [
        "grep -F 'status: SERVFAIL'", "grep -F 'ANSWER: 0'",
    ])
    yield "client1", "stale-ds-delv", (
        f"diagnosis=$(delv +cdflag -a {PUBLIC}/root.anchor {RES} web.example.com A 2>&1 || true); "
        'echo "$diagnosis"; echo "$diagnosis" | grep -F "broken trust chain"')
    yield "client1", "stale-ds-secure-parent", query(RES, DELEGATION, [OK, AD,
        f"awk '$4==\"DS\" && $6==13 && $7==2 && $8==\"{ZERO_DIGEST}\" {{ok=1}} END{{exit !ok}}'",
    ])
    yield "res1", "stale-ds-cache", cache_assertion(
        f'ctl stats; before=$(cat /tmp/bogus.before); after=$({BOGUS_COUNT}); '
        'echo "failed validation counter: $before -> $after"; test "$after" -gt "$before"',
        """awk '/^;/ {secure=($0=="; secure"); next} /^[^[:space:]]/ {owner=$1}
        secure && owner=="example.com." && /[[:space:]]DS[[:space:]]/ {ds=1; print}
        secure && owner=="web.example.com." && /[[:space:]]A[[:space:]]/ {address=1}
        END {exit !(ds && !address)}' /tmp/named.cache""",
    )
    yield "client1", "stale-ds-authority-intact", query("@10.0.3.2", "web.example.com A", [OK, AA, SIGNED_A])
    yield "tld1", "restore-parent-ds", install_parent_ds(3, "")
    yield "client1", "restored-parent-ds-visible", parent_ds(3, stale=False)
    yield "res1", "flush-after-parent-repair", dns_control("ctl flush")
    yield "client1", "positive-after-parent-repair", query(RES, "web.example.com A", [OK, AD, SIGNED_A])
    yield "client1", "authenticated-nxdomain", query(RES, "missing.example.com A", [
        "grep -F 'status: NXDOMAIN'", AD, "grep -F 'ANSWER: 0'",
        """awk '$1=="mail.example.com." && $4=="NSEC" && $5=="ns1.example.com." {n=1} $1=="mail.example.com." && $4=="RRSIG" && $5=="NSEC" && $6==13 {s=1} END{exit !(n && s)}'"""])
    yield "client1", "authenticated-nodata", query(RES, "web.example.com MX", [
        OK, AD, "grep -F 'ANSWER: 0'",
        """awk '$1=="web.example.com." && $4=="NSEC" && / A / && !/ MX( |$)/ {n=1} $1=="web.example.com." && $4=="RRSIG" && $5=="NSEC" {s=1} END{exit !(n && s)}'"""])
    yield "client1", "negative-cache", (
        f'query() {{ {DIG} {RES} missing.example.com A +noall +authority | '
        """awk '$4=="SOA"{print $2}'; }; """
        'a=$(query); sleep 2; b=$(query); echo "negative TTL $a -> $b"; '
        'test "$a" -le 30; test "$b" -gt 0; test "$a" -gt "$b"')
    cache_proofs = """awk '/^;/ {secure=($0=="; secure"); next} /^[^[:space:]]/ {owner=$1}
        secure && owner=="web.example.com." && /[[:space:]]A[[:space:]]10[.]0[.]6[.]100/ {address=1}
        secure && owner=="missing.example.com." && /NXDOMAIN/ {negative=1}
        END {exit !(address && negative)}' /tmp/named.cache"""
    yield "res1", "signed-cache", dns_control(
        "ctl dumpdb -cache; for i in $(seq 1 20); do grep -q 'Dump complete' /tmp/named.cache && break; sleep .1; done; "
        "grep 'Dump complete' /tmp/named.cache; cat /tmp/named.cache; " + cache_proofs)
    yield "auth1", "prepublish-zsk", prepublish("zsk")
    yield "client1", "two-zsks", wait_keys("zsk", 256)
    yield "client1", "unchanged-parent-ds", (
        f"current=$({DIG} @10.0.2.2 example.com DS +short | grep -E '^[0-9]+ 13 2 '); "
        f"expected=$(awk '{{print $(NF-3),$(NF-2),$(NF-1),$NF}}' {PUBLIC}/auth1.ds); "
        'echo "$current"; test "$current" = "$expected"')
    yield "res1", "flush-resolver", dns_control("ctl flush")
    yield "client1", "valid-during-zsk-prepublication", query(RES, "web.example.com A", [OK, AD, SIGNED_A])
    yield "res1", "validation-statistics", dns_control(
        "ctl stats; grep -Ei '[1-9][0-9]* +DNSSEC validation succeeded' /tmp/named.stats")
    yield "auth1", "prepublish-ksk", prepublish("ksk")
    yield "client1", "two-ksks", wait_keys("ksk", 257)
    yield "client1", "successor-ds", (
        f"current=$(awk '{{print $(NF-3),$NF}}' {PUBLIC}/auth1.ds); "
        f"successor=$(awk '{{print $(NF-3),$NF}}' {PUBLIC}/new-ksk.ds); "
        'echo "current: $current"; echo "successor: $successor"; test "$current" != "$successor"')


if __name__ == "__main__":
    raise SystemExit(main("dnssec-lab", checks, __doc__))
