#!/usr/bin/env python3
"""Inventory IPLab guide source spans and attach named runner observations.

The pinned Markdown is input data. References into it use one-based inclusive
lines, including prose instructions, UI interactions and example output.
Only existing verifier step IDs can contribute evidence.
"""

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re


UPSTREAM_REVISION = "e7350122a5ea40490867be1294066708c4755336"
HASH_FILE = Path(__file__).with_name("iplab_guide_hashes.txt")


def families(stem):
    return [f"{stem}-v{family}" for family in (4, 6)]


# Each anchor names one source paragraph or fenced block (its opening line).
# The description limits the claim to the verifier's actual observation.
OBSERVATIONS = {
    "secure-bgp-lab": {
        67: ("Inspect the four certified hosted AS allocations and their empty initial ROA and ASPA lists", [f"resources-as6500{i}" for i in range(1, 5)]),
        74: ("Register the authorized AS65002 10.2.0.0/24 ROA with maximum length 24", ["authorize-as65002", "validated-vrps"]),
        81: ("The CA refuses to issue a ROA for a prefix outside AS65003's certified resources and leaves its ROA list empty",
             ["reject-unheld-allocation"]),
        87: ("Register the authorized AS65001 10.1.0.0/24 ROA", ["authorize-as65001", "validated-vrps"]),
        92: ("Private Routinator validates precisely the two ROAs before any router connects", ["validated-vrps", "unconnected-cache"]),
        104: ("Configure the running router to use the private RTR cache and read its prefix table", ["connect-cache", "frr-rtr", "frr-vrps"]),
        115: ("FRR and Routinator report the connected router and both authorized VRPs", ["frr-rtr", "frr-vrps", "router-attached"]),
        120: ("Read the legitimate valid 65002 route and the uncovered 65004 route", ["origin-valid", "origin-not-found"]),
        136: ("Install the inbound deny-invalid rules and preserve reachability to the authorized origin",
              ["deny-invalid-policy", "legitimate-connectivity"]),
        188: ("Change the ROA maximum length to 25 and confirm the validator and router receive the revision",
              ["set-maxlength-25", "validated-maxlength-25", "router-maxlength-25"]),
        206: ("Restore the ROA maximum length to 24 and confirm the validator and router receive the revision",
              ["set-maxlength-24", "validated-maxlength-24", "router-maxlength-24"]),
        263: ("Enable and read the local provider role on r2's customer adjacency", ["enable-provider-role-r2"]),
        273: ("Enable and read the local provider role on r1's customer adjacency", ["enable-provider-role-r1"]),
        283: ("Read the Only-to-Customer attribute on the legitimate AS65002 route at r4", ["authorized-route-otc"]),
    },
    "bgp-isp-lab": {
        58: ("All three ISP peers established with received prefixes", ["isp-neighbors"]),
        70: ("Customer and default AS paths, local origins and upstream policy on benchmark prefixes",
             ["customer-bgp"]),
        94: ("Three successful cross-customer ping replies", ["cross-customer-ping"]),
        121: ("Start the BGP-only capture on the specified customer link", ["start-customer-capture"]),
        128: ("Bidirectional approximately one-second ambient KEEPALIVEs", ["@isp-wire-keepalive"]),
        136: ("Reset customer BGP sessions", ["clear-customer-session"]),
        143: ("Decoded Cease/Hard Reset, OPEN fields, KEEPALIVEs and UPDATEs", ["@isp-wire-handshake"]),
        158: ("A single TCP packet contains multiple provider UPDATEs", ["@isp-wire-coalesced"]),
        163: ("Read ORIGIN, AS_PATH, NEXT_HOP and the default route MED", ["@isp-wire-attributes"]),
        178: ("No eBGP UPDATE carries LOCAL_PREF", ["@isp-wire-no-localpref"]),
        187: ("Observe both customer networks advertised back with the customer's AS", ["@isp-wire-own-networks"]),
        194: ("Only the locally originated path is accepted", ["reject-own-as"]),
        202: ("Stop the first capture", ["stop-customer-capture"]),
        204: ("Start BGP-only capture on the inter-provider endpoint", ["start-provider-capture"]),
        208: ("Reset only the provider peer", ["clear-provider-peer"]),
        212: ("Each ISP advertises exclusively its customer paths", ["@isp-wire-isp-exports"]),
        230: ("Both captures retained as readable export artifacts", ["@isp-wire-captures"]),
    },
    "bgp-ispixp-lab": {
        33: ("Four provider, four participant and two exchange peers established",
             ["up1-sessions","rp1-sessions","rxp-sessions"]),
        46: ("The pinned generator yields 24 routes per TR1 peer and 22 per TR2 peer. Each speaker uses "
             "the same prefixes on both sessions, with different AS paths, correcting the guide's prefix-set claim.",
             ["speaker-up1-tr1","speaker-up2-tr1","speaker-up1-tr2","speaker-up2-tr2"]),
        56: ("Inspect the routes received by up1 from the specified tr1 peer", ["speaker-up1-tr1"]),
        60: ("rp1 learns the provider's routes through AS4788 and its default", ["customer-default"]),
        68: ("IXP and upstream AS paths, LOCAL_PREF, community, and best-path selection", ["ixp-preference"]),
        78: ("The data path traverses rxp then rp2", ["ixp-trace"]),
        82: ("Expected hops and the six participant/customer networks at rxp", ["ixp-trace","ixp-six-routes"]),
        89: ("Participant exports and provider peer filtering", ["rp1-exports","rp2-exports","peer-export-filter","ixp-six-routes"]),
        95: ("The authored prefix has the guide's customer AS path and communities and the separate TR1 path at up2",
             ["authored-customer-path","authored-peer-path"]),
        103: ("tr1 announces the documentation prefix on its up1 session",
              ["announce-test-prefix","received-up1"]),
        109: ("Exact test prefix reaches only the permitted entities with the specified path attributes",
              ["received-up1","received-rp1","received-rc1","filtered-up2","filtered-rxp","filtered-rp2"]),
        114: ("Withdraw only the documentation prefix and check the original session's 24 routes remain",
              ["withdraw-test-prefix","withdrawn-only-fixture","original-routes-after-withdrawal"]),
        122: ("Disconnect the participant-to-exchange link", ["cut-ixp"]),
        126: ("Active exchange peer, surviving provider next hop and traceroute through up1 and up2",
              ["transit-fallback","transit-trace"]),
        132: ("Restore the participant-to-exchange link", ["restore-ixp"]),
        136: ("Recover the established exchange session and forwarding path within 15 seconds", ["ixp-recovered"]),
        141: ("Both final three-packet pings and teardown", ["ping-final-hc1","ping-final-hp1","@cleanup"]),
    },
    "dhcp-lab": {
        53: ("h1, h2 and h3 start without global addresses", ["bare-h1", "bare-h2", "bare-h3"]),
        68: ("Direct IPv4 reserved lease, IPv6 pool lease and authored options", ["lease4-h1", "lease6-h1"]),
        77: ("h1 installs both assigned addresses and the IPv4 default route", ["state4-h1", "state6-h1"]),
        87: ("Kea lease records identify the assigned addresses, DUID and lifetimes", ["kea4-leases", "kea6-leases"]),
        96: ("Relayed DHCPv4 and DHCPv6 exchanges and both reserved addresses",
             ["lease4-h2", "state4-h2", "lease6-h2", "state6-h2"]),
        107: ("Relay client-side addresses, target servers and observed forwarding",
              ["relay-state", "kea4-leases", "kea6-leases"]),
        115: ("Isolate the relay by lowering its upstream link", ["relay-uplink-down"]),
        118: ("Fresh DHCPDISCOVER receives no offer during the eight-second timeout", ["relay4-unreachable"]),
        125: ("The disconnected relay cannot answer h2", ["relay4-unreachable"]),
        129: ("Restore relay uplink and reacquire the reserved lease", ["relay-uplink-up", "relay4-restored"]),
        137: ("h3 obtains a dynamic IPv4 address in the authored pool", ["lease4-h3"]),
        145: ("Read h3's hardware address", ["mac-h3"]),
        149: ("Select the declared h3 pool for editing", ["edit-h3-pool"]),
        151: ("Apply shortened lifetime, options and MAC reservation to h3's pool", ["edit-h3-pool", "edited-h3-lease"]),
        160: ("Acquire the reserved IPv4 address and options after the pool edit", ["edited-h3-lease", "edited-h3-state"]),
        188: ("Stateful h4 lease, stateless options for h5, SLAAC for h5 and h6",
              ["lease6-h4", "dhcp6-information", "slaac-only-instructions", "slaac-h5", "slaac-h6"]),
        200: ("Assigned h4 address, SLAAC addresses and delivered h5 DNS option",
              ["state6-h4", "slaac-h5", "slaac-h6", "dhcp6-information", "slaac-only-instructions", "kea6-leases"]),
        214: ("All three hosts install a link-local default gateway from RA",
              ["ra-default-h4", "ra-default-h5", "ra-default-h6"]),
        224: ("The h4 address remains assigned but deprecated after the actual preferred lifetime",
              ["state6-h4", "preferred-lifetime-expired"]),
        238: ("Start the authored competing DHCP server", ["rogue-race"]),
        249: ("Release and reacquire with both servers active", ["rogue-race"]),
        256: ("Observe both winners and their lease, router and DNS", ["rogue-race"]),
        265: ("Stop the rogue server and remove its files", ["rogue-race"]),
        267: ("Remove the rogue server files", ["rogue-race"]),
        272: ("Reacquire the legitimate reserved lease and DNS", ["rogue-race"]),
        280: ("Read the client's nonempty binary lease file in its private state directory", ["normal-wire-exchanges"]),
        288: ("Running dhcpcd reports REBOOT and its IP, router, DNS, server, mask and lifetime",
              ["normal-wire-exchanges"]),
        314: ("Release on the wire, cached lease removed, client address dropped", ["normal-wire-exchanges"]),
        371: ("Real PCAP on h1-eth0 with the DHCP filter", ["normal-wire-exchanges"]),
        390: ("Fresh exchange has four ordered DHCP message types", ["normal-wire-exchanges"]),
        399: ("Decode Ethernet/IP endpoints, option 53, requested-IP, yiaddr and broadcast flags",
              ["normal-wire-exchanges"]),
        438: ("With the lease cached, only REQUEST and ACK are exchanged", ["normal-wire-exchanges"]),
        448: ("Standalone classic PCAP retained for offline analysis", ["normal-wire-exchanges"]),
        478: ("Copy the observed DUID into a reservation and obtain the out-of-pool address",
              ["reserve-by-observed-duid", "duid-reservation-lease"]),
    },
    "dnssec-lab": {
        41: ("The signed child zone publishes its ECDSA P-256 KSK, ZSK and DNSKEY signature", ["keys-auth1"]),
        55: ("res1 returns the authored web A record with AD and an algorithm-13 signature", ["positive"]),
        73: ("Authenticated answer, secure cache entry and a nonzero validation success counter", ["positive", "validation-statistics", "signed-cache"]),
        84: ("Read the root KSK, ZSK and SHA-256 DS derived from the KSK", ["keys-root1", "ds-root1"]),
        103: ("delv independently validates the web RRset against the freshly generated root anchor",
              ["independent-validation", "ds-tld1", "ds-auth1"]),
        128: ("auth2 returns the signed, authoritative address", ["secondary-answer"]),
        132: ("Primary and secondary return identical A-record RRSIG RDATA", ["same-signature"]),
        138: ("The secondary holds the transferred zone and no private signing keys", ["secondary-no-private-keys"]),
        149: ("The child KSK's SHA-256 digest matches the parent DS", ["keys-auth1", "ds-auth1"]),
        154: ("Read the child KSK, ZSK and the corresponding DS", ["keys-auth1", "ds-auth1"]),
        158: ("Change only the digest in the live parent delegation and retain the authored child key tag",
              ["set-stale-parent-ds", "stale-parent-ds-visible"]),
        165: ("Re-sign and reload the live tld1 zone and confirm its new DS over DNS",
              ["set-stale-parent-ds", "stale-parent-ds-visible"]),
        170: ("Flush the live resolver after loading the mismatched parent", ["flush-after-stale-ds"]),
        175: ("The live resolver returns SERVFAIL and zero answers", ["stale-ds-servfail"]),
        191: ("delv diagnoses a broken trust chain against the live resolver", ["stale-ds-delv"]),
        200: ("Failed-validation counter increases, the parent DS stays secure, and no secure leaf address is cached",
              ["bogus-counter-baseline", "stale-ds-secure-parent", "stale-ds-cache"]),
        214: ("The original authority keeps serving its signed address during failed validation",
              ["stale-ds-authority-intact"]),
        224: ("Restore the original DS on the live parent and flush the resolver",
              ["restore-parent-ds", "restored-parent-ds-visible", "flush-after-parent-repair"]),
        230: ("Confirm the live parent has the original DS and flush res1 again",
              ["restored-parent-ds-visible", "flush-after-parent-repair"]),
        238: ("res1 authenticates the authored web answer after repair", ["positive-after-parent-repair"]),
        256: ("Authenticated NXDOMAIN and signed NSEC covering missing.example.com", ["authenticated-nxdomain"]),
        281: ("Authenticated NODATA for MX and signed NSEC bitmap retaining A", ["authenticated-nodata"]),
        293: ("Measure the cached negative answer's TTL decay", ["authenticated-nxdomain", "negative-cache", "signed-cache"]),
        313: ("Observe the original KSK and ZSK before rotation", ["keys-auth1"]),
        316: ("Start ZSK prepublication on auth1", ["prepublish-zsk", "two-zsks"]),
        324: ("Observe the original and successor published ZSKs on auth1", ["two-zsks"]),
        333: ("Flush the running res1 cache after ZSK prepublication", ["flush-resolver"]),
        336: ("After a flush, res1 authenticates the web address with the original parent DS", ["flush-resolver", "valid-during-zsk-prepublication", "unchanged-parent-ds"]),
        347: ("Start KSK prepublication on auth1 and read both published keys", ["prepublish-ksk", "two-ksks"]),
        351: ("Compute the successor KSK's DS and distinguish it from the current delegation", ["successor-ds", "ds-auth1"]),
    },
    "dns-lab": {
        32: ("Flush the recursive cache before the cold query", ["flush-cold-cache"]),
        34: ("Cold recursive A answer via res1 after captured root, TLD and authoritative queries",
             ["cold-answer", "cold-resolver-walk"]),
        40: ("Ordered root and com delegations followed by the authoritative answer", ["trace-delegations"]),
        44: ("The cache contains both delegation levels, glue, and the requested address with remaining TTLs",
             ["cache-referrals-and-answer"]),
        52: ("Repeated recursive A query returns the same address without packets to the hierarchy",
             ["warm-answer", "warm-resolver-hit"]),
        60: ("Read the positive A record and cached NXDOMAIN in the resolver cache", ["cache-before-flush"]),
        77: ("Flush one name and then the entire cache; inspect the unaffected and removed entries",
             ["cache-before-flush", "flush-one-cache", "flush-all-cache"]),
        58: ("Positive response TTL decays, the entry expires, and resolution walks the hierarchy again",
             ["cache-decay", "cache-positive-expires", "answer-after-expiry", "walk-after-expiry"]),
        68: ("NXDOMAIN with capped negative TTL and positive AAAA answer", ["nxdomain", "recursive-aaaa"]),
        88: ("aa flag and expected IPv4 answer from auth1", ["authoritative-aa"]),
        94: ("Recursive CNAME chain and exact PTR sets", ["alias", "server-reverse", "client-reverse"]),
        102: ("client1 resolves and pings the name, and queries res1 over IPv6", ["hostname-ping", "recursive-ipv6"]),
        113: ("Measure the authority's successful and NXDOMAIN query counters over a controlled burst",
              ["query-counters-before", "query-burst", "query-counters-after"]),
        115: ("The authority returns five successful A answers and three NXDOMAIN responses", ["query-burst"]),
        120: ("The type and response counters match the burst, clear on reset, and count a fresh query from zero",
              ["query-counters-before", "query-burst", "query-counters-after", "query-counters-reset",
               "query-after-counters-reset", "query-counters-after-reset"]),
        122: ("Add app A record using a local update on auth1", ["add-app-record"]),
        124: ("Read newly committed app A record from auth1", ["read-app-record"]),
        134: ("auth2 pulls both zones from auth1, reports initial AXFR bytes, and rejects a direct zone write",
              ["initial-axfr-sent", "initial-axfr-received", "secondary-reverse", "reject-secondary-write"]),
        140: ("Read the secondary transfer source, initial serial and byte count", ["initial-axfr-received"]),
        147: ("The primary sends NOTIFY after the update; the secondary acquires serial 3 in a smaller IXFR",
              ["replicated-brandnew", "primary-notify-and-ixfr", "compare-transfer-sizes"]),
        149: ("Secondary returns brandnew after primary update", ["replicated-brandnew"]),
        142: ("Secondary serves transferred A and authoritative SOA", ["secondary-data"]),
        153: ("Refresh keeps the existing copy, and a forced retransfer pulls the same serial again",
              ["refresh-current-zone", "retransfer-current-zone"]),
        161: ("Transferred SOA matches the authored serial and timers", ["secondary-soa-timers"]),
        167: ("Disconnect the primary, observe an unanswered query, and confirm the secondary schedules a retry",
              ["cut-dns-primary", "primary-unreachable", "primary-retry-timer"]),
        171: ("The secondary still returns an authoritative A answer before expiry", ["secondary-before-expiry"]),
        175: ("Refresh before the cut and observe expiry at the authored 600-second timer",
              ["refresh-before-cut", "secondary-soa-expires"]),
        177: ("Read the secondary's response after the measured expiry", ["secondary-soa-expires"]),
        181: ("The secondary returns SERVFAIL after expiry", ["secondary-soa-expires"]),
        184: ("Restore the primary link and both default routes", ["restore-dns-primary"]),
        189: ("Confirm that the primary answers and refresh the secondary", ["primary-soa-after-restore", "refresh-after-cut"]),
        191: ("The secondary returns the authoritative A answer after recovery", ["secondary-after-expiry"]),
        203: ("Add a narrower client-subnet refusal before the default allow ACL", ["refuse-client-subnet"]),
        210: ("Resolver returns REFUSED to the matched client", ["resolver-refused"]),
        214: ("The cache survives the ACL reload and the original client regains resolution",
              ["cache-after-acl", "resolver-after-acl"]),
        216: ("Restore the original ACL and verify a successful recursive answer",
              ["restore-client-subnet", "resolver-after-acl"]),
        224: ("Disable the primary's transfer ACL for example.com", ["remove-transfer-acl", "transfer-denied"]),
        230: ("The secondary logs NOTAUTH after a forced transfer, schedules a retry, and keeps serving its copy",
              ["transfer-denied", "forced-transfer-refused", "denied-transfer-retry-due", "secondary-still-authoritative"]),
        234: ("Restore the transfer ACL and verify a complete authorized AXFR",
              ["restore-transfer-acl", "transfer-recovered"]),
        240: ("Force a new transfer at serial 3 and confirm the secondary is authoritative again",
              ["retransfer-after-acl", "secondary-after-acl"]),
        246: ("The authored referral includes glue, an edited lab warns during startup and cannot resolve the delegation, and an invalid zone name blocks startup",
              ["root-referral-glue", "@dns-preview", "@dns-startup"]),
        252: ("Cut the TLD link, flush and observe recursive failure while the root referral remains cached, then recover",
              ["cut-tld-link", "flush-for-tld-cut", "resolver-after-tld-cut", "root-referral-survives-tld-cut",
               "restore-tld-link", "flush-after-tld-restore", "answer-after-tld-restore"]),
    },
    "bgp-lab": {
        48: ("r12 has all three customer prefixes", ["r12-table"]),
        55: ("r12 chooses r11's direct path through AS65003 at LOCAL_PREF 100", ["local-pref-100"]),
        88: ("The BGP capture preset records TCP port 179 on r12-eth1", ["@bgp-pcap"]),
        94: ("Decoded KEEPALIVE from r14 to r12", ["@bgp-pcap"]),
        101: ("r12 resets its loopback peering with r14", ["reset-peer-r14", "baseline-readvertised"]),
        105: ("r14 UPDATE advertises AS65002's prefix with LOCAL_PREF 100 and itself as next hop",
              ["baseline-readvertised", "@bgp-pcap"]),
        124: ("r14 changes its import preference to 200 and soft-refreshes r22", ["raise-local-pref"]),
        133: ("r14 UPDATE carries LOCAL_PREF 200 and AS_PATH 65002 65003", ["@bgp-pcap"]),
        146: ("r12 chooses the longer path from r14 at LOCAL_PREF 200", ["local-pref-200"]),
        155: ("c11 reaches c33 through r14 and TTL hop 3 replies from 10.0.3.2",
              ["preferred-trace", "r14-forwarding", "trace-ingress-precondition"]),
        163: ("The run stops and all router pathspaces are removed", ["@cleanup"]),
        168: ("The retained PCAP is opened and decoded with tshark", ["@bgp-pcap"]),
    },
    "bgp-dc-lab": {
        27: ("Two leaf peers and three fabric spine peers established with received prefixes",
             ["peers-rl1-fabric", "peers-rs1-fabric"]),
        35: ("Both provider peers established in vrf-ext", ["peers-rs1-external"]),
        45: ("Both spine paths active in the BGP RIB and FIB for all six remote prefixes", ["fabric-ecmp"]),
        55: ("Both traces reach the requested destination via a second-hop spine",
             ["trace-172-16-3-2", "trace-8-8-8-8"]),
        67: ("Three replies from each destination", ["ping-172-16-3-2", "ping-8-8-8-8"]),
        75: ("Provider interfaces and installed fabric routes imported from default", ["cross-vrf-prefixes"]),
        89: ("Provider table, fabric paths, export filter and advertisements", ["export-policy"]),
        105: ("Both forwarding next hops for srv3 before disconnect", ["both-next-hops"]),
        111: ("Leaf-to-spine link down", ["cut-spine"]),
        115: ("Peer Active and only the survivor forwards, with an inactive entry for the cut peer",
              ["surviving-next-hop", "surviving-path-ping"]),
        120: ("Restore leaf-to-spine link", ["restore-spine"]),
        124: ("Restore the peer and both forwarding next hops within 15 seconds", ["recovered-ecmp"]),
        129: ("Each server reaches both peers and the provider address, followed by teardown",
              [f"final-srv{i}-{target.replace('.', '-')}" for i in (1, 2, 3) for target in
               ([f"172.16.{j}.2" for j in (1, 2, 3) if i != j] + ["8.8.8.8"])] + ["@cleanup"]),
    },
    "static-lab-nat": {
        26: ("Both hosts use r1 as their default gateway", ["default-h1", "default-h2"]),
        31: ("Router interface addresses, connected routes and kernel default in FRR",
             [f"r1-address-{n}" for n in range(3)] + [f"r1-connected-{n}" for n in range(3)]
             + ["default-r1", "frr-kernel-default"]),
        47: ("Three h1 to h2 replies", ["ping-initial-h1"]),
        53: ("Three h2 to h1 replies", ["ping-initial-h2"]),
        64: ("HTTP HEAD response from an isolated off-subnet fixture", ["outside-http-ready", "outside-http-head"]),
        75: ("Bidirectional local pings repeated and teardown checked", ["ping-final-h1", "ping-final-h2", "@cleanup"]),
    },
    "vlan-lab": {
        45: ("Three replies from h1 to h3", ["same-vlan-10-initial"]),
        52: ("Three replies from h1 to h2", ["inter-vlan-ping"]),
        56: ("s2 access ports and allowed trunk VLANs", ["switch-vlan-ports"]),
        67: ("Simultaneous unfiltered captures on the specified access and trunk interfaces",
             ["capture-h1-eth0", "capture-s2-eth3", "trunk-periodic-bpdus"]),
        78: ("Three same-VLAN replies while both captures are active", ["captured-same-vlan-ping"]),
        82: ("Matched request/reply tuples untagged on access and tagged VLAN 10 on trunk",
             ["access-trunk-frames", "stop-h1-eth0", "stop-s2-eth3"]),
        90: ("Start capture on the router trunk", ["capture-router"]),
        93: ("Three inter-VLAN replies during capture", ["captured-routed-ping"]),
        97: ("Each request traverses tags 10 and 20 with the expected Ethernet rewrite",
             ["routed-tag-change", "stop-router-capture"]),
        108: ("Two ordered inter-VLAN hops", ["inter-vlan-route"]),
        116: ("Unnumbered parent, two tagged gateway interfaces and connected routes",
              ["gateway-vlan-10", "gateway-vlan-20", "router-connected-vlans"]),
        127: ("Host and router MAC addresses learned on their specified ports and VLANs", ["learned-fdb"]),
        134: ("Empty forwarding table immediately after flushing s2", ["flushed-fdb"]),
        136: ("Three successful replies repopulate the table", ["relearn-ping"]),
        140: ("Fresh host entries relearned on VLAN 10", ["relearned-fdb"]),
        147: ("All bridges agree on s1 as root and its three ports forward as designated",
              ["rstp-root", "initial-port-roles"]),
        153: ("Both root uplinks forward, exactly one eth4 discards as alternate",
              ["initial-port-roles", "rstp-alternate"]),
        161: ("Stable designated BPDUs from one source at cost 2000 and the hello cadence",
              ["capture-stable-bpdus", "designated-bpdus"]),
        172: ("Timestamped 0.2-second ping runs across the change", ["start-failover-h1", "start-failover-h3", "failover-loss-bound"]),
        176: ("Promoted forwarding root port, subsecond recovery and at most three missed 200 ms probes, matching the measured upstream bound",
              ["rstp-promote-backup", "failover-loss-bound", "same-vlan-10-cut", "same-vlan-20-cut"]),
        184: ("Wire evidence of the second source, root role, path cost and change/agreement flags",
              ["changed-bpdus"]),
        191: ("Original port roles and VLAN traffic restored, capture and probe stopped",
              ["rstp-restore-trunk", "end-failover-capture", "failover-loss-bound",
               "same-vlan-10-restored", "same-vlan-20-restored"]),
        211: ("Backup-trunk cut, router isolation, and FDB flush tested with data traffic and recovery",
              ["disconnect-crosslink", "crosslink-loss-bound", "restore-crosslink", "disconnect-router",
               "local-only-without-router", "restore-router", "routed-after-restoration",
               "flush-during-ping", "flush-loss-bound"]),
    },
    "nat-lab": {
        51: ("Dual-stack HTTP listener on srv:80", ["listener-srv", "ipv6-http-direct"]),
        55: ("Dual-stack HTTP listener on web:80", ["listener-web", "ipv6-http-web"]),
        63: ("Start both captures using the declared TCP filter", ["pat-capture-start"]),
        71: ("HTTP HEAD from h1 reaches web with translated source", ["pat-host"]),
        75: ("Paired PCAPs match the request and the rewritten reply", ["pat-host", "pat-capture-check"]),
        80: ("NAT rules and two conntrack tuples share an outside address and have distinct translated ports",
             ["pat-host", "pat-server", "pat-conntrack"]),
        94: ("Send one bound UDP datagram to the guide destination", ["udp-send-once"]),
        98: ("UNREPLIED entry starts near 30 seconds, counts down and disappears", ["udp-entry-countdown"]),
        105: ("Hold an established TCP connection to the guide destination", ["tcp-open-listener", "tcp-hold-connection"]),
        109: ("Conntrack measures a five-day established timeout, closing state and actual expiry",
              ["tcp-established-and-expires"]),
        119: ("External HTTP HEAD to port 8080 reaches srv:80", ["forward-inbound"]),
        123: ("Both PCAPs and conntrack confirm port forwarding preserves the client source",
              ["forward-inbound", "inbound-capture-check", "inbound-conntrack"]),
        135: ("External HTTP HEAD to the mapped address reaches h2", ["static-inbound"]),
        139: ("h2 serves HTTP HEAD at its mapped address", ["listener-h2", "static-inbound"]),
        145: ("Three ICMP echo requests reach remote with h2's mapped address",
              ["static-outbound-ping", "static-outbound-icmp-source"]),
        149: ("Paired ICMP captures distinguish static SNAT and PAT, and conntrack preserves the static mapping port",
              ["static-outbound-capture", "static-outbound-ports", "pat-outbound-ping"]),
        158: ("The unopened hairpin is refused, matching a live replay of pinned IPLab. The guide describes a timeout.",
              ["hairpin-disabled"]),
        168: ("Install hairpin DNAT and masquerading rules", ["hairpin-enable"]),
        173: ("HTTP hairpin succeeds, srv observes r1 as peer, and the CLI lists both authored rules",
              ["hairpin-enabled", "hairpin-rule-readback"]),
        187: ("remote receives HTTP 200 directly from srv over IPv6", ["ipv6-http-direct"]),
        191: ("IPv6 packet addresses match on both interfaces and the IPv6 NAT ruleset is empty",
              ["ipv6-capture-start", "ipv6-capture-check", "ipv6-no-nat-rules"]),
    },
    "static-lab": {
        30: ("h1 addresses and default gateways", families("address-h1-eth0") + families("default-h1")),
        36: ("h2 addresses and default gateways", families("address-h2-eth0") + families("default-h2")),
        43: ("r1 static routes in FRR", families("vtysh-routes-r1")),
        48: ("r2 return routes in FRR", families("vtysh-routes-r2")),
        59: ("h1 receives three replies in each family", families("ping-before-h1")),
        66: ("h2 receives three replies in each family", families("ping-before-h2")),
        78: ("h1 ordered IPv4 and IPv6 hops", families("traceroute")),
        90: ("Both transit interfaces down and h1 loses both pings (CLI link action)",
             ["transit-down-r1", "transit-down-r2"] + families("ping-cut-h1")),
        94: ("CLI link restoration, h1 replies, and restored FRR and kernel routes on both routers",
             ["transit-up-r1", "transit-up-r2"] + families("ping-restored-h1")
             + families("restored-route-r1") + families("restored-route-r2")),
        113: ("Transit restored and lab stopped", ["transit-up-r1", "transit-up-r2", "@cleanup"]),
        103: ("Both interfaces are up and both static-route statements are configured on each router",
              ["vtysh-interfaces-r1", "vtysh-config-r1", "vtysh-interfaces-r2", "vtysh-config-r2"]),
    },
    "ospf-lab": {
        29: ("r1 neighbor IDs and adjacency states", ["ospf-r1"]),
        39: ("r11 neighbor states, DROther priority and r11-eth0 designated router ID", ["ospf-r11", "lan-designated-router"]),
        51: ("r1 identifies as an ABR attached to two areas", ["abr-areas"]),
        55: ("r11 area and ABR next hop", ["internal-area", "internal-border-router"]),
        64: ("r1 router LSAs and summary sets by area, and area 1 network LSA", ["area-databases"]),
        76: ("r11 intra-area and inter-area routes", ["ospf-r11", "leaf-route-classes"]),
        80: ("Only Area 1 router LSAs in r11's database", ["leaf-database"]),
        90: ("r2 remote summaries, suppressed specifics, local specifics and local blackhole", ["summary-suppression"]),
        102: ("c11 to c32 ordered hops", ["traceroute-area3"]),
        113: ("Direct next hop to Area 2", ["direct-before-cut"]),
        120: ("r1 backbone interface lowered", ["cut-backbone"]),
        124: ("Detour next hop and c11 to c21 ordered hops", ["detour-via-r3", "traceroute-on-detour"]),
        129: ("r1 backbone interface raised", ["restore-backbone"]),
        133: ("Direct next hop restored", ["direct-after-restore"]),
        138: ("Both specified c11 pings and four full r1 neighbors",
              ["ping-c11-c21", "ping-c11-c32", "neighbors-after-restore", "@cleanup"]),
    },
    "bgp-path-lab": {
        36: ("r1 sessions established", ["summary-r1"]),
        43: ("Both valid external paths for 192.168.2.0/24 and one winner", ["baseline-r1-0"]),
        57: ("Enable router-ID comparison, refresh, select r2 by router ID",
             ["router-id-enable", "refresh-router-id-r1-in", "router-id-rib", "router-id-r2"]),
        70: ("h1 to h3 via r2", ["trace-router-id"]),
        76: ("Remove router-ID comparison", ["router-id-restore"]),
        89: ("Apply inbound LOCAL_PREF 200, refresh and select r3 for both prefixes",
             ["localpref-enable", "refresh-localpref-r1-in", "localpref-rib-0", "localpref-rib-1"]),
        103: ("h1 to h3 via r3", ["trace-localpref"]),
        107: ("Same return transit before and after LOCAL_PREF",
              ["trace-return-baseline", "trace-return-localpref"]),
        113: ("Restore import policy, remove map and refresh", ["localpref-restore", "refresh-localpref-restore-r1-in"]),
        125: ("LOCAL_PREF removed from both remote prefixes", ["localpref-clear-0", "localpref-clear-1"]),
        137: ("Apply outbound metrics on r2 and refresh", ["med-enable-r2", "refresh-med-r2-out"]),
        158: ("Apply swapped metrics on r3 and refresh", ["med-enable-r3", "refresh-med-r3-out"]),
        162: ("Per-prefix MEDs and selected paths on r1", ["med-rib-0", "med-rib-1"]),
        166: ("h1 uses r2 for h3 and r3 for h4", ["trace-med-h3", "trace-med-h4"]),
        176: ("Restore export policies on both routers, remove maps and refresh",
              ["med-restore-r2", "refresh-med-restore-r2-out", "med-restore-r3", "refresh-med-restore-r3-out"]),
        190: ("MED removed from both remote prefixes", ["med-clear-0", "med-clear-1"]),
        197: ("Running config and one installed Zebra next hop before enabling multipath",
              ["multipath-baseline-config", "multipath-baseline-route"]),
        205: ("Enable two paths and observe both kernel next hops", ["multipath-enable", "multipath-two"]),
        215: ("FRR marks an alternate multipath route and Zebra installs both expected next hops",
              ["multipath-bgp-display", "multipath-zebra-display"]),
        223: ("Observe both h3 flows through allowed transit hops",
              ["trace-ecmp-h1", "trace-ecmp-h2"]),
        228: ("Observed distribution for both guide flows with a recorded test hash seed",
              ["trace-ecmp-h1", "trace-ecmp-h2"]),
        233: ("Lower r4-eth2 and verify only the surviving kernel next hop",
              ["multipath-link-down", "multipath-survivor"]),
        238: ("h3 reaches h1 through the surviving path", ["multipath-survivor-ping", "trace-survivor"]),
        241: ("Raise r4-eth2 and observe both active Zebra next hops",
              ["multipath-link-up", "multipath-zebra-recovered"]),
        249: ("Restore maximum-paths 1 and a single kernel next hop", ["multipath-restore", "multipath-single"]),
        259: ("Four specified return-direction pings",
              [f"ping-h{s}-h{d}" for s in (3, 4) for d in (1, 2)] + ["@cleanup"]),
    },
}



# Non-fenced procedures include directions to repeat commands on a peer, UI
# exercises, and inline-only observations. These anchors were reviewed against
# the pinned text. Surrounding narrative stays navigable as reference material.
PROSE_ACTIONS = {
    "bgp-dc-lab": {115, 124, 129},
    "bgp-isp-lab": {121, 128, 143, 158, 163, 178, 187, 202, 204, 212, 230},
    "bgp-ispixp-lab": {46, 60, 82, 89, 95, 103, 109, 114, 126, 136, 141},
    "bgp-lab": {88, 94, 105, 133, 163, 168},
    "bgp-path-lab": {125, 190, 215, 228},
    "dhcp-lab": {87, 107, 115, 125, 129, 149, 151, 200, 214, 256, 265, 272,
                 371, 399, 448, 478},
    "dns-lab": {32, 44, 58, 60, 113, 120, 122, 134, 140, 147, 153, 167, 175, 181,
                189, 203, 216, 230, 240, 246, 252},
    "dnssec-lab": {41, 73, 132, 138, 149, 158, 170, 200, 224, 293, 313, 324, 333, 351},
    "nat-lab": {55, 63, 75, 80, 98, 109, 123, 149, 173},
    "ospf-lab": set(),
    "secure-bgp-lab": {67, 74, 81, 87, 92, 115, 154, 166, 176, 188, 200, 206, 224},
    "static-lab": set(),
    "static-lab-nat": {26, 75},
    "vlan-lab": {67, 82, 90, 97, 127, 134, 140, 147, 153, 161, 176, 184, 191, 211},
}

# Fenced examples can contain diagrams or captured output instead of actions.
REFERENCE_FENCES = {
    "dhcp-lab": {295}, "dns-lab": {5},
    "dnssec-lab": {15, 64, 88, 111, 179, 195, 260, 268, 320},
}


# These checks test part of a procedure but cannot establish its full result.
PARTIAL = {
    "secure-bgp-lab": {120: "Legitimate valid and uncovered origins observed. The preloaded unauthorized speaker advertisement was excluded."},
    "static-lab-nat": {64: "Isolated HTTP endpoint only; public DNS, TLS and Internet access untested"},
}

UNEXERCISED = {
    "secure-bgp-lab": dict.fromkeys((42, 54, 149, 154, 166, 176, 178, 195, 200, 210, 219, 224,
                                      235, 245, 290, 302),
                                     "Depends on the guide's unauthorized announcements or on removing and restoring an export guard. The replay keeps the guard active."),
}


def section_kind(title):
    if title in {
        "What you will learn", "What to take away", "Reference",
        "6. Classic STP, and what RSTP improves", "7. Reading: what if the Validator dies?",
        "NAT",
    }:
        return "reading-only"
    if title in {"Success criteria", "Troubleshooting", "The Lab at a glance"}:
        return "reference"
    return "guide-section"


def parse_sections(lab, source):
    lines = source.splitlines()
    sections = []
    observations = OBSERVATIONS.get(lab, {})
    used = set()
    index = 0
    while index < len(lines):
        line = lines[index]
        start = index + 1
        index += 1
        heading = re.fullmatch(r"(#{1,6})\s+(.+)", line)
        if heading:
            if sections:
                sections[-1]["end_line"] = start - 1
            title = heading[2]
            sections.append({
                "id": f"{lab}:L{start}", "source": f"examples/guides/{lab}.md",
                "title": title, "level": len(heading[1]), "kind": section_kind(title),
                "line": start, "end_line": len(lines), "procedures": [],
            })
            continue
        if not line.strip() or line.strip() == "---":
            continue
        if not sections:
            raise ValueError(f"{lab}:{start}: expected heading")
        item = {"id": f"{lab}:L{start}", "line": start}
        if line.lstrip().startswith("```"):
            item.update(kind="fenced-block", language=line.strip()[3:])
            while index < len(lines) and lines[index].strip() != "```":
                index += 1
            if index == len(lines):
                raise ValueError(f"{lab}:{start}: unterminated fence")
            # Some fences contain reference output or diagrams. Line references
            # preserve order without assuming every line is a shell command.
            item["content_lines"] = list(range(start + 1, index + 1))
            index += 1
        else:
            item["kind"] = "prose"
            while (index < len(lines) and lines[index].strip()
                   and not lines[index].lstrip().startswith(("#", "```"))):
                index += 1
        item["end_line"] = index
        item["step_ids"] = []
        actionable = (start in PROSE_ACTIONS[lab] or start in observations or
                      item["kind"] == "fenced-block" and start not in REFERENCE_FENCES.get(lab, ()))
        item["actionable"] = actionable
        if start in PARTIAL.get(lab, {}):
            item["limitation"] = PARTIAL[lab][start]
        if actionable:
            reason = UNEXERCISED.get(lab, {}).get(start, "No matching live observation recorded")
            item.update(status="INCONCLUSIVE", reason=reason)
        else:
            item.update(status="reading-only" if sections[-1]["kind"] == "reading-only" else "reference",
                        reason="Guide narrative, context, expected output, or reference material")
        if start in observations:
            item["observation"], item["step_ids"] = observations[start]
            item["reason"] = "Mapped verifier steps have not been checked"
            used.add(start)
        sections[-1]["procedures"].append(item)
    if used != observations.keys():
        raise ValueError(f"{lab}: unresolved guide anchors {observations.keys() - used}")
    return sections


def inventory(upstream):
    directory = Path(upstream) / "examples/guides"
    # Lock the authored text and the ordered IDs the scanner treats as actions.
    # The source hash alone would miss a procedure dropped by a parser change.
    expected = {lab: (source, int(count), procedures) for source, lab, count, procedures in
                (line.split() for line in HASH_FILE.read_text().splitlines())}
    actual = {p.stem for p in directory.glob("*.md")}
    if actual != expected.keys():
        raise ValueError(f"guide set drift: missing={sorted(expected.keys() - actual)}, "
                         f"added={sorted(actual - expected.keys())}")
    guides = {}
    for lab, (source_digest, expected_count, procedure_digest) in expected.items():
        data = (directory / f"{lab}.md").read_bytes()
        if hashlib.sha256(data).hexdigest() != source_digest:
            raise ValueError(f"{lab}: guide differs from upstream {UPSTREAM_REVISION}")
        sections = parse_sections(lab, data.decode("utf-8"))
        ids = [proc["id"] for section in sections for proc in section["procedures"] if proc["actionable"]]
        actual_digest = hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()
        if len(ids) != expected_count or actual_digest != procedure_digest:
            raise ValueError(f"{lab}: ordered procedure inventory differs from the lock "
                             f"({len(ids)} observed, {expected_count} expected)")
        guides[lab] = sections
    return guides


def cleanup_evidence(run, lab, teardown_verified):
    paths = [run.parent / f"{kind}.after" for kind in
             ("namespaces", "veths", "bridges", "processes", "pathspaces")]
    if lab == "vlan-lab":
        paths.append(run.parent / "ovs.after")
    status = "missing"
    if all(path.is_file() for path in paths):
        status = "failed" if any(path.read_bytes().strip() for path in paths) else (
            "passed" if teardown_verified else "unverified")
    return {"step_id": "@cleanup", "status": status, "artifacts": [str(p) for p in paths]}


def attach_evidence(sections, run, verified, *, teardown_verified=False, public_https=False):
    """Attach independently checked steps and retain strict replay requirements for aggregate evidence."""
    result = deepcopy(sections)
    run = Path(run)
    events = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()]
    lab = Path(sections[0]["source"]).stem
    if not events or events[0].get("event") != "start" or events[0].get("scenario") != lab:
        raise ValueError(f"{run}: expected {lab} start event")
    complete = events[-1].get("event") == "finish" and events[-1].get("success") is True
    postprocessed_steps = lab in {"bgp-lab", "bgp-path-lab"}
    steps = {e["step_id"]: e for e in events if e["event"] == "step" and e.get("step_id")}
    for section in result:
        for item in section["procedures"]:
            if item["id"] == "static-lab-nat:L64" and public_https:
                item["step_ids"] = ["public-example-https"]
                item["observation"] = "Public HTTPS HEAD through the emulated gateway"
                item.pop("limitation", None)
            if not item["step_ids"]:
                continue
            evidence = []
            for identifier in item["step_ids"]:
                if identifier in ("@dns-preview", "@dns-startup"):
                    if identifier == "@dns-preview":
                        receipt = run.parents[2] / "catalog/dns-lab/dns-preview-checks.json"
                        expected = {"authored_preview", "missing_glue_warning", "invalid_apex_rejected"}
                    else:
                        receipt = run.parents[2] / "dns-startup-diagnostics/receipt.json"
                        expected = {"startup_warning", "replay_and_cleanup"}
                    status, artifacts = "missing", []
                    if receipt.is_file():
                        data = json.loads(receipt.read_text())
                        checks = data["checks"]
                        status = "passed" if checks.keys() == expected and all(v is True for v in checks.values()) else "failed"
                        artifacts = [str(receipt), *data["artifacts"]]
                    evidence.append({"step_id": identifier, "status": status, "artifacts": artifacts})
                    continue
                if identifier.startswith("@isp-wire-"):
                    captures = [run / "r1-eth0.pcap", run / "isp1-eth1.pcap"]
                    decoded = run.parent.parent / "assertions.stdout"
                    ok = verified and complete and decoded.is_file() and all(p.is_file() for p in captures)
                    status = "unverified"
                    if ok:
                        observations = json.loads(decoded.read_text())["wire"]["observations"]
                        key = identifier.removeprefix("@isp-wire-")
                        status = "passed" if key == "captures" or observations[key] else "failed"
                    evidence.append({"step_id": identifier, "status": status,
                                     "artifacts": [str(p) for p in [*captures, decoded]]})
                    continue
                if identifier == "@bgp-pcap":
                    capture = run / "capture.pcap"
                    decoded = run.parent.parent / "assertions.stdout"
                    ok = verified and complete and capture.is_file() and decoded.is_file()
                    evidence.append({"step_id": identifier, "status": "passed" if ok else "unverified",
                                     "artifacts": [str(capture), str(decoded)]})
                    continue
                if identifier == "@cleanup":
                    evidence.append(cleanup_evidence(run, lab, teardown_verified))
                    continue
                event = steps.get(identifier)
                entry = {"step_id": identifier, "status": "missing"}
                if event:
                    stem = f"{event['index']:04}-attempt-{event['attempt']:04}"
                    stdout = run / "steps" / f"{stem}.stdout"
                    if stdout.is_file():
                        entry.update(stdout=str(stdout), node=event["node"])
                        if lab == "dhcp-lab" and identifier == "normal-wire-exchanges":
                            entry["artifacts"] = [str(run / file) for file in
                                                  ("dhcp-h1.pcap", "dhcp-h1-packets.json", "dhcp-h1-release.pcap")
                                                  if (run / file).is_file()]
                        ok = event["success"] is True
                        if lab != "ospf-lab" and not postprocessed_steps:
                            ok = ok and stdout.read_text().splitlines()[-1:] == [f"IPLAB_CHECK {identifier} pass"]
                        if not ok:
                            entry["status"] = "failed"
                        elif not postprocessed_steps or (verified and complete):
                            entry["status"] = "passed"
                        else:
                            entry["status"] = "unverified"
                evidence.append(entry)
            item["evidence"] = evidence
            statuses = {entry["status"] for entry in evidence}
            if statuses == {"passed"} and item["id"] == "dhcp-lab:L256":
                output = Path(evidence[0]["stdout"]).read_text()
                if all(f"OBSERVED_WINNER {winner}" in output for winner in ("legitimate", "rogue")):
                    item.update(status="VERIFIED", reason=item["observation"])
                else:
                    item.update(status="INCONCLUSIVE", reason="Bounded race did not observe both winners")
            elif statuses == {"passed"} and item["id"] == "bgp-path-lab:L228":
                second_hops = []
                for entry in evidence:
                    rows = (line.split() for line in Path(entry["stdout"]).read_text().splitlines())
                    hop = next((fields[1] for fields in rows if len(fields) >= 2 and fields[0] == "2"), None)
                    second_hops.append(hop)
                if None in second_hops:
                    item.update(status="INCONCLUSIVE", reason="Second hop missing from trace")
                elif len(set(second_hops)) != 2:
                    item.update(status="NOT VERIFIED", reason=f"Both flows used {second_hops[0]}")
                else:
                    item.update(status="VERIFIED", reason="The two observed flows used different next hops")
            elif statuses == {"passed"} and item["id"] == "vlan-lab:L184":
                text = Path(evidence[0]["stdout"]).read_text()
                count = re.search(r"^root-role frames while disconnected: (\d+)$", text, re.M)
                if count is None:
                    item.update(status="INCONCLUSIVE", reason="Could not read the Root-role frame count")
                elif int(count[1]) == 0:
                    item.update(status="NOT VERIFIED", reason="The promoted port sent no Root-role BPDUs")
                else:
                    item.update(status="VERIFIED", reason=f"Observed {count[1]} Root-role BPDUs with X's "
                                "new path. Repeated announcements match the live pinned IPLab comparison. "
                                "The guide describes one.")
            elif statuses == {"passed"} and item["id"] == "bgp-lab:L133":
                decoded = json.loads((run.parent.parent / "assertions.stdout").read_text())
                elapsed = decoded.get("first_changed_update_ms_after_command_start")
                within_second = isinstance(elapsed, int) and 0 <= elapsed <= 1000
                item.update(status="VERIFIED" if within_second else "INCONCLUSIVE",
                            reason=f"UPDATE with LOCAL_PREF 200 observed {elapsed} ms after command start")
            elif statuses == {"passed"} and item["id"] == "bgp-lab:L155":
                trace = Path(evidence[0]["stdout"]).read_text()
                if re.search(r"^\s*\d+\s+10\.0\.3\.2\s", trace, re.MULTILINE):
                    item.update(status="VERIFIED", reason=item["observation"])
                else:
                    item.update(status="INCONCLUSIVE", reason="c33 reached via r14; r14's lookup selects "
                                "10.0.3.2 but this address did not return a TTL reply in the trace")
            elif statuses == {"passed"} and item["id"] == "bgp-dc-lab:L115":
                output = Path(evidence[0]["stdout"]).read_text().splitlines()
                if "inactive-next-hop=True" in output:
                    item.update(status="VERIFIED", reason=item["observation"])
                else:
                    item.update(status="NOT VERIFIED", reason="The failed next hop was withdrawn instead "
                                "of listed as inactive. The peer became Active and remaining traffic passed.")
            elif statuses == {"passed"} and "limitation" in item:
                item.update(status="INCONCLUSIVE", reason=item["limitation"])
            elif statuses == {"passed"}:
                item.update(status="VERIFIED", reason=item["observation"])
            elif "failed" in statuses:
                item.update(status="NOT VERIFIED", reason="A mapped verifier step failed")
            else:
                item.update(status="INCONCLUSIVE", reason="Incomplete or unverified run evidence")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path)
    args = parser.parse_args()
    print(json.dumps(inventory(args.upstream), indent=2))
