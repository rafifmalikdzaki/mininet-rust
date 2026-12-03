# Routing and tenancy research workflow

The December 2026 validation combined seven changes on one rootless Podman runtime and replayed an existing Open vSwitch scenario. The workspace checks reported 463 passing tests and 29 ignored. The replay used a release build with the Bookworm research runtime on one Linux host.

| Preset | What the live run verified |
|---|---|
| `clos-ebgp` | Six packets in a 708-byte PCAP. Echo replies aligned with the baseline, failover, and recovery checks. Tcpdump exited before teardown on success, a failed step, and SIGTERM. |
| `ospf-multi-area` | Five Full adjacencies across three OSPF areas and two inter-area routes. All 22 steps passed, including in a separate restrictive-umask run. |
| `ring-isis-netem` | Traffic took an alternate path after a silent cut. Clearing both qdiscs restored the primary path. The forced-failure run removed the impairment before teardown. |
| `bgp-withdraw` | The target prefix left the BGP and kernel tables and returned after re-announcement. Both sessions stayed established and the control spoke stayed reachable. |
| `d11-ipv6-anycast` | The client switched to the surviving IPv6 origin and returned to the preferred origin after restoration. IPv4 reachability passed in all three phases. |
| Generated 4×4 torus | All 240 directed server pairs passed before and after one fabric cut. The 6×6 preview validated 72 nodes and 108 links. |
| `vrf-lite-dns` | Both tenants resolved the authoritative record during the deliberate leak. Queries timed out before and after it, and the tenancy isolation checks passed. |
| `ospf-ovs` | The existing OVS preset reached Full adjacency and passed the post-convergence probes. |

## Run and inspect

Build and load the research image as described in the rootless runbook, then use a fresh run directory for each attempt.

```sh
just research-rootless clos-ebgp clos-capture-001
tcpdump -nn -tt -r runs/clos-capture-001/capture.pcap
just research-rootless vrf-lite-dns vrf-dns-001
```

The runner writes command intervals and lifecycle events to `events.jsonl`, per-attempt results to `steps/`, and FRR configs and logs to `frr/`. Keep these files with the capture so packet timestamps can be compared with the link and reachability checks. [Rootless runbook](REAL_SWITCHES_ROOTLESS.md)

To preview the torus, generate its scenario and accompanying FRR files into a new directory. From the repository root with the Rust workspace built, run:

```sh
python3 scripts/generate_torus.py 4 runs/torus4-plan
target/debug/experiment-runner --validate runs/torus4-plan/scenario.json
```

The validator checks the graph and typed config references before a live run. Mount the whole generated directory to keep its relative FRR paths available. [Torus design and validation](TOPOLOGY_DESIGNS.md#d09-torus)

## Timing and coverage

The seven matched regression comparisons each used three successful parent runs and three successful candidate runs of the same rootless OSPF preset. The largest candidate median increase was about 0.56 seconds, within the predefined threshold of the larger of 2 seconds or 20% of the parent median. The live 6×6 torus and the full-scale variants of the reduced routing and tenancy designs remain follow-up experiments.
