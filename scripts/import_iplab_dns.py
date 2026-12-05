"""Render isolated authoritative and recursive DNS services."""

from copy import deepcopy
import hashlib
from ipaddress import ip_interface
import json
from shlex import quote


PINNED_DNS = "9cfc9d4797b83ff64ce521e787b1a06c801cdc6ba673683ec771097be8bf51ea"
# The pinned dns-lab with only the A and AAAA for ns.com. removed from root1's root zone.
PINNED_DNS_MISSING_GLUE = "859ebdbd442e6e0756f2c6eff4362705fb87e7e5b594cad5ca4bf3db0149eb28"
PINNED_DNSSEC = "5563e101780132c2e36e3af78484b67f1a7b7cc27a60280c4bcb9d38845d1143"

# Poll every 50 ms for one second of sleep, then every 250 ms for nine seconds.
DNS_START_POLL = (
    "</dev/null >/dev/null 2>&1 & pid=$!; for i in $(seq 1 56); do "
    "if {readiness}; then exit 0; fi; kill -0 $pid || exit 1; "
    'if [ "$i" -le 20 ]; then sleep 0.05; else sleep 0.25; fi; done; exit 1'
)


def missing_glue_warning(node, apex, owner, target):
    return (f"DNS node {node!r} zone {apex!r}: delegation {owner!r} to {target!r} "
            "is missing a glue A or AAAA record in the parent zone")


def zone_file(zone):
    records = zone["records"]
    master = next(row["rdata"] for row in records if row["type"] == "NS")
    lines = [f'$ORIGIN {zone["name"]}', f'$TTL {zone["default_ttl"]}',
             f'@ IN SOA {master} admin.{zone["name"].lstrip(".")} (1 3600 60 600 300)']
    lines.extend(f'{r["name"]} {r["ttl"]} IN {r["type"]} {r["rdata"]}' for r in records)
    return "\n".join(lines) + "\n"


def sign_zone(zone, filename, public_dir, name):
    owner = zone["name"]
    setup = []
    for child in zone.get("ds_delegations", []):
        setup.append(f"cat {public_dir}/{child['node_id']}.ds >> {filename}")
    setup += [
        f"ksk=$(dnssec-keygen -q -a ECDSAP256SHA256 -f KSK {quote(owner)})",
        f"dnssec-keygen -q -a ECDSAP256SHA256 {quote(owner)}",
        f"dnssec-signzone -n 1 -S -o {quote(owner)} -f {filename}.signed {filename}",
        f"dnssec-dsfromkey -2 \"$ksk.key\" > {public_dir}/{name}.ds",
    ]
    if owner == ".":
        setup.append(f"""awk '{{printf "trust-anchors {{ . static-ds %s %s %s \\"%s\\"; }};\\n", $(NF-3),$(NF-2),$(NF-1),$NF}}' """
                     f"{public_dir}/root1.ds > {public_dir}/root.anchor")
    return setup


def start_knot_primary(name, node, addresses, secondaries):
    ip4, ip6 = addresses[name]
    files = {}
    remotes = []
    acls = []
    zones = []
    configured_remotes = set()
    for index, zone in enumerate(node["dns"]["zones"]):
        owner = zone["name"]
        filename = f"zone-{index}"
        files[filename] = zone_file(zone)
        zones.extend([f"  - domain: {owner}", f"    file: /tmp/{filename}"])
        replicas = secondaries.get((name, owner), [])
        if not replicas:
            continue
        for replica in replicas:
            if replica not in configured_remotes:
                # BIND's configured refresh and transfer primary is IPv4.
                remotes.extend([f"  - id: {replica}", f"    address: {addresses[replica][0]}"])
                configured_remotes.add(replica)
        acl = "transfer_" + owner.rstrip(".").replace(".", "_").replace("-", "_")
        peers = ", ".join(address for replica in replicas for address in addresses[replica])
        acls.extend([f"  - id: {acl}", f"    address: [{peers}]", "    action: transfer"])
        zones.extend([f"    notify: [{', '.join(replicas)}]", f"    acl: {acl}"])

    config = [
        "server:",
        f"    listen: [127.0.0.1, {ip4}, {ip6}]",
        "    rundir: /tmp",
        "    pidfile: /tmp/knot.pid",
        "    automatic-acl: off",
        "control:",
        "    listen: /tmp/knot.sock",
        "database:",
        "    storage: /tmp",
        "log:",
        "  - target: /tmp/knot.log",
        "    any: info",
        "mod-stats:",
        "  - id: default",
        "    query-type: on",
        "    response-code: on",
        "template:",
        "  - id: default",
        "    journal-content: changes",
        "    global-module: mod-stats/default",
    ]
    if remotes:
        config.extend(["remote:", *remotes, "acl:", *acls])
    config.extend(["zone:", *zones])
    files["knot.conf"] = "\n".join(config) + "\n"

    setup = ["mount -t tmpfs -o mode=0700,size=16m tmpfs /tmp", "cd /tmp"]
    setup.extend(f"printf %s {quote(data)} > {file}" for file, data in files.items())
    setup.extend(["knotc -c /tmp/knot.conf conf-check", "exec knotd -c /tmp/knot.conf"])
    readiness = (
        f"ss -Hlun | grep -Fq '{ip4}:53 ' && "
        'nsenter --mount="/proc/$pid/ns/mnt" -- knotc -s /tmp/knot.sock status >/dev/null 2>&1'
    )
    command = (
        "command -v knotd >/dev/null && command -v knotc >/dev/null || { "
        "echo 'dns-lab auth1 requires Knot DNS. Rebuild the research image with example/Dockerfile.' >&2; exit 127; }; "
        f"unshare --mount --propagation private sh -ec {quote('; '.join(setup))} "
        + DNS_START_POLL.format(readiness=readiness)
    )
    return {"node": name, "id": f"dns-start-{name}", "command": command}


def start_dns(name, node, addresses, secondaries, public_dir=None, *, warning=None):
    ip4, ip6 = addresses[name]
    files = {}
    signing = []
    options = [f'listen-on {{ 127.0.0.1; {ip4}; }}', f'listen-on-v6 {{ {ip6}; }}',
               'directory "/tmp"', 'pid-file "/tmp/named.pid"', 'session-keyfile "/tmp/session.key"',
               "dnssec-validation yes" if public_dir and "resolver" in node else "dnssec-validation no",
               "empty-zones-enable no", "minimal-responses no",
               'statistics-file "/tmp/named.stats"', 'dump-file "/tmp/named.cache"']
    zones = []
    if "resolver" in node:
        resolver = node["resolver"]
        root = addresses[resolver["root_hints"][0]["node_id"]]
        files["hints"] = f". 300 NS root1.\nroot1. 300 A {root[0]}\nroot1. 300 AAAA {root[1]}\n"
        zones.append('zone "." { type hint; file "hints"; };')
        clients = " ".join(rule["subnet"] + ";" for rule in resolver["access_control"])
        options += ["recursion yes", "stale-cache-enable no", f"allow-recursion {{ {clients} }}",
                    f'max-cache-ttl {resolver["max_ttl"]}', f'max-ncache-ttl {resolver["max_negative_ttl"]}']
    else:
        options.append("recursion no")
        for index, zone in enumerate(node["dns"]["zones"]):
            owner = zone["name"]
            filename = f"zone-{index}"
            if zone["kind"] == "primary":
                files[filename] = zone_file(zone)
                if public_dir:
                    signing.extend(sign_zone(zone, filename, public_dir, name))
                    filename += ".signed"
                replicas = secondaries.get((name, owner), [])
                transfer = " ".join(f"{ip};" for n in replicas for ip in addresses[n]) or "none;"
                body = f'type primary; file "{filename}"; allow-transfer {{ {transfer} }};'
            else:
                primary = addresses[zone["primary_node_id"]][0]
                body = f'type secondary; file "{filename}"; primaries {{ {primary}; }};'
                if not public_dir:
                    # BIND clamps effective expiry to at least refresh + retry.
                    # Keep the wire SOA while allowing its authored 600s expiry.
                    # A cut should fail the UDP SOA probe without caching the
                    # restored primary as unreachable after a TCP fallback.
                    body += " max-refresh-time 540; min-retry-time 60; try-tcp-refresh no;"
            zones.append(f'zone "{owner}" {{ {body} }};')
    controls = ('include "/tmp/control.key";\n'
                'controls { inet 127.0.0.1 port 953 allow { 127.0.0.1; } keys { "iplab-control"; }; };\n')
    files["named.conf"] = controls + "options {\n" + ";\n".join(options) + ";\n};\n" + "\n".join(zones)
    log_transfers = not public_dir and "dns" in node
    if log_transfers:
        files["named.conf"] += (
            '\nlogging { channel transfers { file "/tmp/transfers.log" versions 1 size 256k; '
            'print-time yes; print-category yes; severity info; }; '
            'category xfer-in { transfers; }; category xfer-out { transfers; }; '
            'category notify { transfers; }; };\n'
        )
    if public_dir and "resolver" in node:
        files["named.conf"] += f'\ninclude "{public_dir}/root.anchor";\n'
    # A private tmpfs stores zone journals, keys and pid files for this one
    # daemon. Namespace teardown reclaims its mounts even on interrupted runs.
    setup = ["mount -t tmpfs -o mode=0700,size=16m tmpfs /tmp", "cd /tmp"]
    setup += [f"printf %s {quote(data)} > {file}" for file, data in files.items()]
    setup += ["umask 077; tsig-keygen -a hmac-sha256 iplab-control > /tmp/control.key"]
    setup += signing
    foreground = "-f" if log_transfers else "-g"
    setup += [f"exec named {foreground} -n 1 -U 1 -c /tmp/named.conf"]
    readiness = f"ss -Hlun | grep -Fq '{ip4}:53 '"
    command = (
        f"unshare --mount --propagation private sh -ec {quote('; '.join(setup))} "
        + DNS_START_POLL.format(readiness=readiness)
    )
    if warning is not None:
        command = f"printf '%s\\n' {quote(f'warning: {warning}')}; {command}"
    return {"node": name, "id": f"dns-start-{name}", "command": command}


def convert_dns(definition, name, asset_root, output_path, convert):
    canonical = json.dumps(definition, sort_keys=True, separators=(",", ":")).encode()
    signed = definition.get("example") == "dnssec-lab"
    digest = hashlib.sha256(canonical).hexdigest()
    if signed and digest != PINNED_DNSSEC:
        raise ValueError("DNSSEC adapter requires the pinned dnssec-lab definition")
    if not signed and digest not in {PINNED_DNS, PINNED_DNS_MISSING_GLUE}:
        raise ValueError("DNS adapter requires the pinned dns-lab definition or its missing-glue variant")
    normalized = deepcopy(definition)
    nodes = normalized["topology"]["nodes"]
    services = {}
    secondaries = {}
    for node in nodes:
        services[node["name"]] = {key: node.pop(key) for key in ("dns", "resolver") if key in node}
        node.pop("nameservers", None)
        for zone in services[node["name"]].get("dns", {}).get("zones", []):
            if zone["kind"] == "secondary":
                secondaries.setdefault((zone["primary_node_id"], zone["name"]), []).append(node["name"])
    scenario, sidecars = convert(normalized, name, asset_root, output_path)
    addresses = {end["node_id"]: tuple(str(ip_interface(end[k]).ip) for k in ("ipv4", "ipv6"))
                 for link in normalized["topology"]["links"] for end in link["ends"] if end["node_id"] != "r1"}
    public_dir = None
    ordered = list(services)
    if signed:
        # Children publish only their public DS before their parent signs.
        # Each authority's keys stay inside its private tmpfs. The router's
        # managed pathspace owns the public records for this run's lifetime.
        public_dir = f"/run/frr/mnr-{name}-r1/dnssec-public"
        scenario["steps"].append({"node": "r1", "id": "dnssec-public", "command": f"mkdir -m 0755 {public_dir}"})
        ordered = ["auth1", "auth2", "tld1", "root1", "res1"]
    warning = None
    if digest == PINNED_DNS_MISSING_GLUE:
        warning = missing_glue_warning("root1", ".", "com.", "ns.com.")
    scenario["steps"].extend(
        start_knot_primary(node, services[node], addresses, secondaries)
        if node == "auth1" and not signed
        else start_dns(node, services[node], addresses, secondaries, public_dir,
                       warning=warning if node == "root1" else None)
        for node in ordered if services[node]
    )
    return scenario, sidecars
