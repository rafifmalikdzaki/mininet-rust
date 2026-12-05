"""Convert the pinned DHCP service and relay into isolated namespace daemons."""

from copy import deepcopy
from hashlib import sha256
from ipaddress import ip_network
import json
from shlex import join, quote


PIN = "1ae52072da4e86def83af4690d32b6b27ca163eed377e594cd72abb50a7581de"


def pool_config(pool, identifier):
    config = {"id": identifier, "subnet": pool["cidr"], "pools": [
        {"pool": f'{pool["start"]} - {pool["end"]}'}]}
    if pool["lease_time"]:
        config["valid-lifetime"] = pool["lease_time"]
    if pool["preferred_lifetime"]:
        config["preferred-lifetime"] = pool["preferred_lifetime"]
    options = []
    if pool["router"]:
        options.append({"name": "routers", "data": pool["router"]})
    if pool["dns_server"]:
        key = "domain-name-servers" if ip_network(pool["cidr"]).version == 4 else "dns-servers"
        options.append({"name": key, "data": pool["dns_server"]})
    if options:
        config["option-data"] = options
    if pool["reservations"]:
        v4 = ip_network(pool["cidr"]).version == 4
        config["reservations"] = [
            {"hw-address" if row["mac"] else "duid": row["mac"] or row["duid"],
             "hostname": row["hostname"],
             "ip-address" if v4 else "ip-addresses": row["ip"] if v4 else [row["ip"]]}
            for row in pool["reservations"]]
    return config


def kea_config(pools, family, interfaces):
    subnets = []
    for i, pool in enumerate(pools, 1):
        if ip_network(pool["cidr"]).version != family:
            continue
        subnet = pool_config(pool, i)
        if family == 6 and pool["cidr"] in interfaces:
            subnet["interface"] = interfaces[pool["cidr"]]
        subnets.append(subnet)
    # Kea listens on the link-local multicast socket by default. The relay
    # unicasts to the transit address and needs an explicitly bound socket.
    transit = "r1-eth1/2001:db8::1" if family == 6 else "r1-eth1"
    data = {"interfaces-config": {"interfaces": sorted(set(interfaces.values()) | {transit})},
            "lease-database": {"type": "memfile", "persist": True, "name": "/tmp/kea/leases.csv",
                               "lfc-interval": 0},
            "valid-lifetime": 3600, f"subnet{family}": subnets}
    if family == 6:
        data["mac-sources"] = ["client-link-addr-option", "duid"]
    return json.dumps({f"Dhcp{family}": data})


def daemon(node, identifier, body, readiness):
    # Each daemon owns its own temporary filesystem. Network teardown kills
    # the process and releases that mount on failures or interruption.
    inside = "mount -t tmpfs -o mode=1777,size=32m tmpfs /tmp; cd /tmp; " + body
    command = (f"log=$(mktemp); unshare --mount --propagation private sh -ec {quote(inside)} "
               "</dev/null >\"$log\" 2>&1 & pid=$!; for i in $(seq 1 40); do "
               f"if grep -Fq {quote(readiness)} \"$log\"; then cat \"$log\"; rm \"$log\"; exit 0; fi; "
               "kill -0 $pid 2>/dev/null || break; sleep .25; done; cat \"$log\"; rm \"$log\"; exit 1")
    return {"node": node, "id": identifier, "command": command}


def convert_dhcp(definition, name, asset_root, output_path, convert):
    payload = json.dumps(definition, sort_keys=True, separators=(",", ":")).encode()
    if sha256(payload).hexdigest() != PIN:
        raise ValueError("DHCP adapter requires the pinned dhcp-lab definition")
    normalized = deepcopy(definition)
    graph = normalized["topology"]
    nodes = {n["name"]: n for n in graph["nodes"]}
    pools = nodes["r1"].pop("dhcp")["pools"]
    relay = nodes["r2"].pop("relay")
    ra_steps = []
    for router in ("r1", "r2"):
        config = nodes[router]["frr_config"]
        # Restrict vtysh to the RA directives from this digest-pinned lesson.
        cmds = [line.strip() for line in config.splitlines() if line.strip() == "exit"
                or line.strip().startswith(("interface ", "ipv6 nd ", "no ipv6 nd "))]
        args = ["vtysh", "-N", f"mnr-{name}-{router}", "-d", "zebra", "-c", "configure terminal"]
        for cmd in [*cmds, "end"]:
            args.extend(["-c", cmd])
        ra_steps.append({"node": router, "id": f"advertisements-{router}", "command": join(args)})
        nodes[router]["frr_config"] = "\n".join(line for line in config.splitlines()
                                                 if line.startswith(("ip route ", "ipv6 route ")))
    macs = []
    for link in graph["links"]:
        for end in link["ends"]:
            # The guide starts clients manually on these initially bare ports.
            end.pop("dhcp4", None)
            end.pop("dhcp6", None)
            if "mac" in end:
                node = end["node_id"]
                dev = f"{node}-eth{end['port']}"
                macs.append({"node": node, "command": f"set -e; ip link set {dev} down; "
                             f"ip link set {dev} address {end.pop('mac')}; ip link set {dev} up"})
    scenario, sidecars = convert(normalized, name, asset_root, output_path)
    scenario["steps"].extend(macs)
    def server_step(family, interfaces):
        cfg = kea_config(pools, family, interfaces)
        # Kea stores its DHCPv6 server ID under /var/lib. Isolate that state
        # alongside the leases, config and pid files for this daemon.
        state = ("mount -t tmpfs -o mode=0755,size=4m tmpfs /var/lib; mkdir -p /var/lib/kea /var/lib/dhcp; "
                 if family == 6 else "")
        body = (state + "mkdir -p /tmp/kea; export KEA_PIDFILE_DIR=/tmp/kea KEA_LOCKFILE_DIR=/tmp/kea; "
                f"printf %s {quote(cfg)} >/tmp/kea/server.json; exec kea-dhcp{family} -d -c /tmp/kea/server.json")
        return daemon("r1", f"kea{family}-start", body, f"DHCP{family}_STARTED")

    scenario["steps"].append(server_step(4, {"10.10.0.0/24": "r1-eth0", "10.51.0.0/24": "r1-eth2"}))
    server = relay["servers"][0]
    scenario["steps"].append(daemon("r2", "relay4-start",
        f"exec dhcrelay -4 -d -pf /tmp/relay.pid -id r2-eth1 -iu r2-eth0 {server}", "Socket/fallback"))
    scenario["steps"].extend(ra_steps)
    scenario["steps"].append(server_step(6, {"2001:db8:10::/64": "r1-eth0", "2001:db8:61::/64": "r1-eth3",
                                            "2001:db8:62::/64": "r1-eth4"}))
    scenario["steps"].append(daemon("r2", "relay6-start",
        f"exec dhcrelay -6 -d -pf /tmp/relay.pid -l r2-eth1 -u {relay['servers'][1]}%r2-eth0", "Listening on"))
    return scenario, sidecars
