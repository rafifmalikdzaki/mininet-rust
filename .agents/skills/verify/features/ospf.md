# Multi-area OSPF

## Sub-features

Inspect DR and neighbor states on the shared LANs, area-border routers, link-state databases, area summaries, cross-area reachability and backbone failure recovery.

## How to get to it (user POV)

Convert `examples/definitions/ospf-lab.json` with its nine seed files. Keep the generated router directory beside the scenario. In the runner, inspect `r1` and its regional peers through their individual FRR pathspaces.

## Driving it with the CLI

Run `"$verify" ospf-lab --upstream "$iplab" --image "$image" --evidence "$session/ospf"`. The proof checks the direct route through r2, cuts the r1 backbone interface, checks the new next hop through r3 in Zebra and Linux, and verifies the ordered traceroute. Restore the link and check its original route, adjacencies and all 24 directed cross-area client pairs.

## Gotchas

Two non-designated routers on a shared LAN should reach 2-Way with each other. Waiting for Full there would give a false failure. The helper polls for route convergence; a missing traceroute executable or wrong path fails the lesson.
