# BGP path selection

## Sub-features

Inspect five established sessions and route advertisements, apply router-ID, LOCAL_PREF and MED policy changes, enable ECMP, cut and restore one link, return to single-path forwarding, and check both directions between customer hosts.

## How to get to it (user POV)

Convert `examples/definitions/bgp-path-lab.json` with the four original seeds. Use `show bgp` in a router pathspace and `ip route` in the corresponding Linux namespace to compare policy and forwarding.

## Driving it with the CLI

Run `"$verify" bgp-path-lab --upstream "$iplab" --image "$image" --evidence "$session/bgp"`. Inspect the strict and assisted rows independently. The strict run must restore both forwarding hops after the fault and exactly one after resetting multipath. Check BGP's winner, actual end-host traces, the surviving path's ping, and all eight cross-AS reachability checks.

## Gotchas

On older generated scenarios FRR could recover both BGP paths while the kernel retained a stale next-hop group. An assisted replay records whether it used a recovery action. A passing assisted run does not certify the strict run. Flow hashing can choose different equal-cost next hops.
