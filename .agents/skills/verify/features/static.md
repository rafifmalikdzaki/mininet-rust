# Dual-stack static routing

## Sub-features

Inspect addresses and defaults, follow IPv4 and IPv6 routes and traces, cut the transit link, and restore bidirectional connectivity from the original seeds.

## How to get to it (user POV)

Convert `examples/definitions/static-lab.json` using the upstream checkout as the asset root. Run the emitted JSON with `experiment-runner`. Query the two host namespaces and each router's managed FRR pathspace.

## Driving it with the CLI

Run `"$verify" static-lab --upstream "$iplab" --image "$image" --evidence "$session/static"`. Read the per-probe results in `static-lab/assertions.stdout`. Inspect both families' seeded routes, three-hop traces, failed pings during the cut and successful pings after reconnection. Retain the step output from each phase.

## Gotchas

The transit cut affects both router interfaces. Replaying the initial configuration during recovery would conceal lost routes. The evidence must show the routers recovered without that intervention. Interactive saves and classroom copies are outside the imported scenario.
