# BGP path selection

## Sub-features

Inspect five established sessions and route advertisements, apply router-ID, LOCAL_PREF and MED policy changes, enable ECMP, cut and restore one link, return to single-path forwarding, and check both directions between customer hosts.

## How to get to it (user POV)

Convert `examples/definitions/bgp-path-lab.json` with the four original seeds. Use `show bgp` in a router pathspace and `ip route` in the corresponding Linux namespace to compare policy and forwarding.

## Driving it with the CLI

Run `"$verify" bgp-path-lab --upstream "$iplab" --image "$image" --evidence "$session/bgp"`. Inspect the strict and assisted rows independently. The strict run must restore both forwarding hops after the fault and exactly one after resetting multipath. Check BGP's winner, actual end-host traces, the surviving path's ping, and all eight cross-AS reachability checks.

## Gotchas

On older generated scenarios FRR could recover both BGP paths while the kernel retained a stale next-hop group. An assisted replay records whether it used a recovery action. A passing assisted run does not certify the strict run. Flow hashing can choose different equal-cost next hops.

## Three-AS lesson

Run `"$verify" bgp-lab --upstream "$iplab" --image "$image" --evidence "$session/bgp-three-as"`
with `tshark` available on the host. The integrated seeds start ospfd and bgpd
sharing one Zebra process on each router. The importer recognizes the authored
IPv4 /32 loopback additions before daemon startup.

Inspect `artifacts/live/capture.pcap` for TCP port 179 on r12-eth1 and
`assertions.stdout` for KEEPALIVEs and individual UPDATEs from r14. Compare
r12's route to 172.18.1.0/24 before and after r14 raises LOCAL_PREF. The
customer traceroute and r14's forwarding lookup are separate step artifacts.

The guide replay records the inherited reverse-path settings on all customer
hosts and r12. For the traceroute exercise it sets only r12-eth1's IPv4
`rp_filter` to 0 inside r12's disposable network namespace. With the commonly
inherited value 2, r12 drops ICMP replies sourced from r22's transit interface,
which has no reverse route in r12's FIB. Before applying the BGP policy, the
replay checks that r12 keeps the same OSPF/BGP peers, best route and customer
exit hop. It then requires a TTL reply from 10.0.3.2 after the policy change and
checks that the three customer namespaces kept their original settings.
