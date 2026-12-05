#!/usr/bin/env python3
"""Check translated HTTP peers and routed IPv6 in the pinned IPLab NAT lesson."""

from shlex import quote

from verify_iplab_static import main


def http_check(target, port, receiver, peer, source=None):
    client = (
        "import http.client, ipaddress\n"
        f"c=http.client.HTTPConnection({target!r}, {port}, timeout=3, source_address={source!r})\n"
        "c.request('HEAD', '/')\nr=c.getresponse()\n"
        "print(r.status, r.getheader('X-Receiver'), r.getheader('X-Peer'))\n"
        f"assert r.status==200 and r.getheader('X-Receiver')=={receiver!r}\n"
        f"assert ipaddress.ip_address(r.getheader('X-Peer'))==ipaddress.ip_address({peer!r})\n"
    )
    return f"python3 -c {quote(client)}"


CAPTURES = "/artifacts/live/nat-captures"


def capture_start(phase, expression):
    setup = [f"mkdir -p {CAPTURES}"]
    for side in (0, 1):
        path = f"{CAPTURES}/{phase}-eth{side}"
        setup.append(
            f"timeout --foreground -s INT -k 2s 10s "
            f"tcpdump -Z root --immediate-mode -U -i r1-eth{side} -c 256 -s 128 "
            f"-w {path}.pcap -- {quote(expression)} </dev/null > /dev/null 2>{path}.log &"
            f" for i in 1 2 3 4 5; do grep -q 'listening on' {path}.log && break; sleep .2; done;"
            f" grep 'listening on' {path}.log"
        )
    return "; ".join(setup)


def capture_check(phase, patterns):
    checks = []
    for side, fragments in enumerate(patterns):
        path = f"{CAPTURES}/{phase}-eth{side}"
        checks += [
            f"for i in $(seq 1 60); do grep -q 'packets captured' {path}.log && break; sleep .2; done",
            f"grep 'packets captured' {path}.log",
            f"tcpdump -nn -r {path}.pcap > {path}.txt",
            f"cat {path}.txt",
        ]
        checks += [f"grep -Eq {quote(fragment)} {path}.txt" for fragment in fragments]
    return "; ".join(checks)


def pat_entries():
    check = """from pathlib import Path
rows = {}
for line in Path('/proc/net/nf_conntrack').read_text().splitlines():
    if ' tcp ' not in line or 'dst=198.51.100.10 sport=42080 dport=80 ' not in line:
        continue
    fields = [token for token in line.split() if '=' in token]
    src = [token[4:] for token in fields if token.startswith('src=')]
    dst = [token[4:] for token in fields if token.startswith('dst=')]
    ports = [token[6:] for token in fields if token.startswith('dport=')]
    if len(src) == len(dst) == len(ports) == 2 and src[1] == '198.51.100.10' and dst[1] == '203.0.113.2':
        rows[src[0]] = ports[1]
        print(line)
assert set(rows) == {'192.168.1.10', '192.168.1.20'} and len(set(rows.values())) == 2, rows
"""
    rules = ("-o r1-eth1 -j MASQUERADE", "--dport 8080 -j DNAT --to-destination 192.168.1.20:80",
             "-j SNAT --to-source 203.0.113.5")
    assertions = "; ".join(f"printf '%s\\n' \"$rules\" | grep -F -- {quote(rule)}" for rule in rules)
    return f"rules=$(iptables -t nat -S); printf '%s\\n' \"$rules\"; {assertions}; python3 -c {quote(check)}"


def conntrack_timeouts():
    udp = r"^ipv4[[:space:]]+2 udp[[:space:]]+17.*src=192[.]168[.]1[.]10 dst=198[.]51[.]100[.]20 sport=42081 dport=5000 "
    tcp = r"^ipv4[[:space:]]+2 tcp[[:space:]]+6.*src=192[.]168[.]1[.]10 dst=198[.]51[.]100[.]20 sport=42082 dport=5001 "
    table = "/proc/net/nf_conntrack"
    send = ("import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); "
            "s.bind(('192.168.1.10',42081)); s.sendto(b'hi',('198.51.100.20',5000)); s.close()")
    yield "h1", "udp-send-once", f"python3 -c {quote(send)}"
    yield "r1", "udp-entry-countdown", (
        f"entry() {{ grep -E {quote(udp)} {table}; }}; "
        "before=$(entry); printf '%s\\n' \"$before\"; "
        """echo "$before" | grep -F '[UNREPLIED]'; """
        """left=$(echo "$before" | awk '{print $5}'); test "$left" -ge 20; test "$left" -le 30; """
        "sleep 3; after=$(entry); printf '%s\\n' \"$after\"; "
        """test "$(echo "$after" | awk '{print $5}')" -lt "$left"; """
        """for _ in $(seq 1 32); do if ! entry; then echo 'UDP tuple expired'; exit 0; fi; sleep 1; done; exit 1"""
    )

    listen = """
import socket
with socket.create_server(('198.51.100.20', 5001)) as listener:
    listener.settimeout(20)
    conn, _ = listener.accept()
    with conn:
        conn.settimeout(20)
        while conn.recv(4096):
            pass
"""
    connect = """
import socket
import time
with socket.create_connection(('198.51.100.20', 5001), timeout=5, source_address=('192.168.1.10', 42082)):
    time.sleep(12)
"""
    yield "remote", "tcp-open-listener", (
        f"python3 -c {quote(listen)} </dev/null >/dev/null 2>&1 & "
        "for i in 1 2 3 4 5; do if ss -H -lnt 'sport = :5001' | grep -F '198.51.100.20:5001'; "
        "then exit 0; fi; sleep .2; done; exit 1"
    )
    yield "h1", "tcp-hold-connection", (
        f"python3 -c {quote(connect)} </dev/null >/dev/null 2>&1 & "
        "for i in 1 2 3 4 5; do if ss -H -nt state established 'sport = :42082' | grep -F '198.51.100.20:5001'; "
        "then exit 0; fi; sleep .2; done; exit 1"
    )
    yield "r1", "tcp-established-and-expires", (
        f"entry() {{ grep -E {quote(tcp)} {table}; }}; "
        "row=$(entry); printf '%s\\n' \"$row\"; "
        """echo "$row" | awk '$6 == "ESTABLISHED" && $5 >= 431980 && $5 <= 432000 {ok=1} END {exit !ok}'; """
        """for _ in $(seq 1 16); do row=$(entry); state=$(echo "$row" | awk '{print $6}'); """
        """if test "$state" != ESTABLISHED; then break; fi; sleep 1; done; """
        """printf '%s\\n' "$row"; """
        """echo "$row" | awk '$6 ~ /^(FIN_WAIT|CLOSE_WAIT|LAST_ACK|TIME_WAIT|CLOSE)$/ && $5 <= 120 {ok=1} END {exit !ok}'; """
        """for _ in $(seq 1 121); do if ! entry; then echo 'TCP tuple expired'; exit 0; fi; sleep 1; done; exit 1"""
    )


def checks():
    for node, local, limit in (("srv", "192.168.1.20", 4), ("h2", "192.168.1.30", 2),
                               ("web", "198.51.100.10", 5)):
        server = (
            "from http.server import BaseHTTPRequestHandler, HTTPServer\nfrom socketserver import TCPServer\nimport socket, ipaddress\n"
            "class Server(HTTPServer):\n address_family=socket.AF_INET6\n"
            " def server_bind(self):\n"
            "  self.socket.setsockopt(socket.IPPROTO_IPV6,socket.IPV6_V6ONLY,0)\n"
            "  TCPServer.server_bind(self)\n"
            "class Handler(BaseHTTPRequestHandler):\n"
            " def do_HEAD(self):\n"
            "  self.send_response(200)\n"
            f"  self.send_header('X-Receiver', {node!r})\n"
            "  peer=ipaddress.IPv6Address(self.client_address[0])\n"
            "  self.send_header('X-Peer', str(peer.ipv4_mapped or peer))\n  self.end_headers()\n"
            "server=Server(('::',80),Handler)\nserver.timeout=60\n"
            f"for _ in range({limit}): server.handle_request()\n"
            "server.server_close()"

        )
        yield node, f"listener-{node}", (
            f"python3 -c {quote(server)} </dev/null >/dev/null 2>&1 & "
            f"for i in 1 2 3 4 5; do if {http_check(local, 80, node, local)}; "
            "then exit 0; fi; sleep 1; done; exit 1"
        )

    yield "r1", "pat-capture-start", capture_start("pat", "tcp port 80 or tcp port 8080")
    yield "h1", "pat-host", http_check("198.51.100.10", 80, "web", "203.0.113.2", ("192.168.1.10", 42080))
    yield "srv", "pat-server", http_check("198.51.100.10", 80, "web", "203.0.113.2", ("192.168.1.20", 42080))
    yield "r1", "pat-conntrack", pat_entries()
    yield "r1", "pat-capture-check", capture_check("pat", [
        [r"192[.]168[.]1[.]10[.]42080 > 198[.]51[.]100[.]10[.]80",
         r"198[.]51[.]100[.]10[.]80 > 192[.]168[.]1[.]10[.]42080"],
        [r"203[.]0[.]113[.]2[.][0-9]+ > 198[.]51[.]100[.]10[.]80",
         r"198[.]51[.]100[.]10[.]80 > 203[.]0[.]113[.]2[.][0-9]+"],
    ])

    yield "h2", "static-outbound", http_check("198.51.100.10", 80, "web", "203.0.113.5")
    yield "remote", "static-inbound", http_check("203.0.113.5", 80, "h2", "198.51.100.20")
    yield "h1", "ipv6-http-web", http_check("2001:db8:100::10", 80, "web", "2001:db8:1::10")
    yield "r1", "inbound-capture-start", capture_start("inbound", "tcp port 80 or tcp port 8080")
    yield "remote", "forward-inbound", http_check("203.0.113.2", 8080, "srv", "198.51.100.20")
    yield "r1", "inbound-conntrack", (
        "grep -E 'src=198[.]51[.]100[.]20 dst=203[.]0[.]113[.]2 sport=[0-9]+ dport=8080 "
        "src=192[.]168[.]1[.]20 dst=198[.]51[.]100[.]20 sport=80 dport=[0-9]+' /proc/net/nf_conntrack"
    )
    yield "r1", "inbound-capture-check", capture_check("inbound", [
        [r"198[.]51[.]100[.]20[.][0-9]+ > 192[.]168[.]1[.]20[.]80"],
        [r"198[.]51[.]100[.]20[.][0-9]+ > 203[.]0[.]113[.]2[.]8080"],
    ])
    yield "r1", "ipv6-capture-start", capture_start("ipv6", "ip6 and tcp port 80")
    yield "remote", "ipv6-http-direct", http_check("2001:db8:1::20", 80, "srv", "2001:db8:100::20")
    v6_request = r"2001:db8:100::20[.][0-9]+ > 2001:db8:1::20[.]80"
    v6_reply = r"2001:db8:1::20[.]80 > 2001:db8:100::20[.][0-9]+"
    yield "r1", "ipv6-capture-check", capture_check("ipv6", [[v6_request, v6_reply]] * 2)
    yield "r1", "ipv6-no-nat-rules", (
        "rules=$(ip6tables -t nat -S); printf '%s\\n' \"$rules\"; ! printf '%s\\n' \"$rules\" | grep -E '^-A '"
    )

    yield "remote", "icmp-counter-ready", (
        "iptables -I INPUT -s 203.0.113.5 -d 198.51.100.20 -p icmp --icmp-type echo-request"
    )
    yield "r1", "static-icmp-capture-start", capture_start("static-icmp", "icmp")
    yield "h2", "static-outbound-ping", "ping -n -c 3 -W 1 198.51.100.20 | grep -F '3 packets transmitted, 3 received'"
    yield "h1", "pat-outbound-ping", "ping -n -c 3 -W 1 198.51.100.20 | grep -F '3 packets transmitted, 3 received'"
    yield "r1", "static-outbound-capture", capture_check("static-icmp", [
        [r"192[.]168[.]1[.]30 > 198[.]51[.]100[.]20: ICMP echo request",
         r"192[.]168[.]1[.]10 > 198[.]51[.]100[.]20: ICMP echo request"],
        [r"203[.]0[.]113[.]5 > 198[.]51[.]100[.]20: ICMP echo request",
         r"203[.]0[.]113[.]2 > 198[.]51[.]100[.]20: ICMP echo request"],
    ])
    yield "r1", "static-outbound-ports", (
        "grep -E 'src=192[.]168[.]1[.]30 dst=198[.]51[.]100[.]10 sport=[0-9]+ dport=80 "
        "src=198[.]51[.]100[.]10 dst=203[.]0[.]113[.]5 sport=80 dport=[0-9]+' /proc/net/nf_conntrack "
        "| awk '{orig=reply=\"\"; for(i=1;i<=NF;i++) {if ($i ~ /^sport=/ && orig==\"\") orig=substr($i,7); "
        "if ($i ~ /^dport=/) reply=substr($i,7)} if (orig==reply) {print; ok=1}} END {exit !ok}'"
    )
    yield "remote", "static-outbound-icmp-source", (
        "iptables -nvxL INPUT | awk '$1 == 3 && /icmp/ && /203.0.113.5/ && /198.51.100.20/ "
        "{seen=1; print} END{exit !seen}'"
    )

    refusal = (
        "import http.client\nc=http.client.HTTPConnection('203.0.113.2',8080,timeout=3)\n"
        "try:\n c.request('HEAD','/')\n"
        "except ConnectionRefusedError:\n print('outside port refused from inside')\n"
        "else:\n raise RuntimeError('unexpected hairpin connection')"
    )
    yield "h1", "hairpin-disabled", f"python3 -c {quote(refusal)}"
    yield "r1", "hairpin-enable", (
        "iptables -w -t nat -I PREROUTING -i r1-eth0 -d 203.0.113.2 -p tcp --dport 8080 "
        "-j DNAT --to-destination 192.168.1.20:80; "
        "iptables -w -t nat -I POSTROUTING -s 192.168.1.0/24 -d 192.168.1.20 -p tcp "
        "--dport 80 -m conntrack --ctstate DNAT -j MASQUERADE; iptables -t nat -S"
    )
    yield "r1", "hairpin-rule-readback", (
        "rules=$(iptables -t nat -S); printf '%s\\n' \"$rules\"; "
        "printf '%s\\n' \"$rules\" | grep -F -- '-i r1-eth0' | grep -F -- '--dport 8080 -j DNAT --to-destination 192.168.1.20:80'; "
        "printf '%s\\n' \"$rules\" | grep -F -- '-s 192.168.1.0/24' | grep -F -- '--ctstate DNAT -j MASQUERADE'"
    )
    yield "h1", "hairpin-enabled", http_check("203.0.113.2", 8080, "srv", "192.168.1.1")
    for node, target in [("h1", "2001:db8:100::10"), ("remote", "2001:db8:1::20")]:
        yield node, f"ipv6-routed-{node}", f"ping -6 -n -c 2 -i 0.2 -W 2 {target} | grep -F '2 packets transmitted, 2 received'"

    yield from conntrack_timeouts()


if __name__ == "__main__":
    raise SystemExit(main("nat-lab", checks, __doc__,
                          timeouts={"udp-entry-countdown": 40, "tcp-established-and-expires": 145}))
