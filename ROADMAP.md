# Roadmap

**Status:** real OVS switches and rootless execution are working. This roadmap
turns the design catalogue into executable, tested scenarios and then into
research results. It is ordered by risk and dependency, not by feature count.

## North star

A researcher can start from a clean Linux host with rootless Podman, run a
reproducible multi-switch / multi-tenant / routed topology, inject faults, and
recover evidence without host root. Every design has explicit acceptance tests,
a benchmark, and a report.

## What is working now

| Capability | Evidence |
|---|---|
| Real OVS switch per scenario | `vlan-ovs`, `multi-tenant-ovs`, `multi-tenant-fault-ovs`, `ospf-ovs`, `dual-home-ovs`, `clos-l2-ovs` |
| L3 Clos/eBGP | `clos-ebgp`: 2 spines, 2 leaves, 2 servers, ECMP, uplink cut |
| VRF-lite tenancy | `vrf-lite`: 2 PEs, 2 tenants, overlapping prefixes, negative matrix |
| Ring/chord routing | `ring-isis`: six routers, 3 chords, ECMP, single-link cut |
| Rootless Podman | `mnr` `single,3` 6/6; research scenarios; rootless MCP lifecycle; artifacts owned by invoking user |
| OVS VLAN isolation | same-VLAN pass, cross-VLAN fail |
| Multi-tenant isolation | full positive + negative matrices across 3 tenants and 3 sites |
| Trunk fault/recovery | down/up cycle preserves isolation and restores reachability |
| Routing over OVS | OSPF adjacency, routes, loopback pings |
| Link redundancy | active-backup bond failover and recovery |
| Redundant fabric | 2 spine + 2 leaf OVS switches, STP convergence, full reachability |
| Differential benchmark | full 6-topology ladder, 3 samples, 12/12 cells 0% loss |
| Rootless report | `docs/research/REAL_SWITCHES_ROOTLESS.md` |

### Current design status

| Design | Status | Next action |
|---|---|---|
| D01 Clos L3 eBGP | **implemented (reduced)** — `clos-ebgp` (2 spines, 2 leaves, 2 servers, ECMP, uplink cut and PCAP) | expand to 4 leaves/8 servers and leaf failure |
| D02 three-tier hierarchy | **implemented (reduced)** — managed FRR and OSPF areas 0, 1, and 2 | add VLAN access, summaries, and dual-homed aggregation |
| D03 VRF-lite tenancy | **implemented (reduced)** — two tenants, isolation, and a reversible shared DNS route leak | expand to 4 tenants and add OVS trunks |
| D04 multi-site VLAN | **implemented** (OVS) | add independent per-tenant fault and restore tests |
| D05 VXLAN overlay | planned | two-VTEP kernel VXLAN smoke, then tenant overlay |
| D06 dual-homed links | **partial** — active-backup implemented | OVS LACP experiment; document reference platform |
| D07 ring/chords | **implemented** — `ring-isis` and `ring-isis-netem` | add two-link partition and expand convergence measurements |
| D08 hub-spoke BGP | **implemented (reduced)** — `bgp-withdraw` (2 spokes, default-only exports, prefix withdrawal and restoration) | add third spoke, server hosts, link failure and rejected-prefix checks |
| D09 torus scale | **implemented (4×4)** — generator, live 16-router cut, and a 36-router preview | run the 6×6 fabric and establish leak and timing budgets |
| D10 service chain | planned | firewall/NAT tenant policy matrix |
| D11 IPv6 anycast | **implemented (reduced)** — dual-stack eBGP, anycast failover and recovery, IPv6 route probes | expand to the full design and compare OSPFv3 |
| D12 chaos | **partial** — timeouts, nonzero exits, trunk failure, managed FRR startup failure, and fixture cleanup under loss or signal | expand signal, daemon kill, repeated start/stop, and leak checks |

## Workstreams

### P0 — Real-switch foundation (done)

- per-scenario switch spec, default real OVS standalone;
- OVS daemons in the research image;
- rootless wrapper without `keep-id`, with `--nolistenport`;
- OVS VLAN, tenant, fault, routed, bonded, and leaf-spine scenarios;
- OVS benchmark defaults.

**Remaining P0 hardening:**

- add `command -v ovs-vsctl` / `ovs-vsctl show` readiness checks inside scenarios;
- add a shell regression test for the wrapper's switch-default and module-preflight branches.

### P1 — Routing and complex topologies

1. **D07 ring IS-IS** — use `ring-isis` for link cuts and `ring-isis-netem`
   for silent link loss. Add two-link partition and repeat timing samples.
2. **D01 Clos eBGP** — implemented as `clos-ebgp` with 2 leaves/2 servers; expand
   to 4 leaves/8 servers and add leaf failure.
3. **D08 hub-spoke BGP** — `bgp-withdraw` checks default-only route export and
   withdrawal with both sessions up. Expand to three spokes and test link failures
   and rejected announcements.
4. **D02 three-tier OSPF** — the reduced preset covers areas 0, 1, and 2.
   Add access VLANs, summaries, and dual-homed aggregation.
5. **D09 torus** — the generator validates 4×4 and 6×6 plans. The 4×4
   fabric passed the reachability matrix before and after a cut. Run 6×6 next.

**Acceptance for each:** all positive pairs pass, failure blast radius matches
the design, convergence attempts stay within a documented bound, artifacts
complete, teardown leaves no namespaces/veths/FRR processes.

### P2 — Tenancy

1. **D03 VRF-lite** — reduced version implemented as `vrf-lite`; expand to four
   tenants and add the 48-pair cross-tenant matrix.
2. **Shared-service leak** — the DNS preset verifies the leak and rollback for
   two VRFs. Extend the same checks to the expanded topology.
3. **D10 service chain** — tenant-aware firewall allow/deny matrix and NAT.
4. **Tenant scale** — 10 tenants, artifact-size and runtime budget.

**Acceptance:** no cross-tenant route or packet, explicit leak test proves the
matrix can detect a misconfiguration, and per-VRF evidence is retained.

### P3 — Link and layer resilience

1. **D06b OVS LACP** — determine whether the rootless OVS datapath and host
   bond negotiate LACP; document the supported combination.
2. **D07 ring** under single-link and two-link cuts.
3. **D12 chaos** — SIGINT/SIGTERM, FRR daemon kill, partial startup, repeated
   start/stop, existing-output-directory refusal.
4. **STP timing** — measure root election and forwarding delay; expose a
   readiness probe instead of fixed retries.

### P4 — Observability and evidence

1. Add switch-specific telemetry: OVS port counters, STP state, VLAN/FDB.
2. Extend the Clos PCAP and command timestamp pilot to correlate faults with
   FRR neighbor and route events.
3. Verify Alloy→Loki ingestion for OVS runs, including restart/rescan.
4. Add a machine-readable `summary.json` with matrices and convergence times.
5. Monitor OVS run directories at 100 MB+ without unbounded memory.

### P5 — AI/MCP and rootless

1. MCP rootless lifecycle is verified; add an MCP evaluation script: task success, invalid-call rate, recovery,
   time-to-result.
3. Verify root-gated tools fail closed outside the container.
4. Document single-client stdio semantics and no network transport.

### P6 — Performance and scale

- rerun the ladder with 5–10 samples and a release binary;
- compare OVS vs LinuxBridge vs direct links on the same host;
- extend to 100+ nodes and measure kernel/file-descriptor limits;
- publish CPU, RSS, artifact bytes, and convergence with a host fingerprint;
- keep the current 3-sample OVS table as a historical baseline.

### P7 — Security and reproducibility

- threat model for privileged OVS + arbitrary scenario commands;
- artifact symlink/ownership tests (some already covered);
- pin image digests and record OVS/FRR/kernel versions in provenance;
- rootless build path with a working registry or fully local image import;
- no secrets in scenarios or monitoring configuration.

## 30 / 60 / 90 day plan

### First 30 days

- D01 Clos eBGP is now implemented (reduced); focus on expansion and failure coverage;
- D03 VRF-lite is now implemented in reduced form; expand tenant coverage;
- chaos: signals and daemon kill;
- OVS preflight and wrapper `--switch=ovs` test are done; extend to a shell regression test.
- update benchmark to 5 samples with release build.

### 60 days

- D02 three-tier and D08 hub-spoke expansion;
- D06b LACP support decision;
- D10 service chain;
- OVS telemetry and Loki ingestion;
- MCP rootless lifecycle evaluation.

### 90 days

- D05 VXLAN and full D11 IPv6 anycast topology;
- D09 100-node scale run;
- full chaos matrix and leak budget;
- consolidated research report with reproducibility package.

## Rootless requirements

```console
$ podman info --format '{{.Host.Security.Rootless}}'   # true
$ lsmod | grep openvswitch                             # host module present
$ grep "$USER" /etc/subuid /etc/subgid                 # mappings present
```

- Rootless Podman (preferred) or rootless Docker.
- Host OVS kernel module loaded; the container cannot load it.
- Do not force `--userns=keep-id` for OVS.
- Use `--switch ovs,failMode=standalone` and `--nolistenport` without a
  controller.
- Keep the container `--privileged` only inside the user namespace; use a
  disposable host and trusted scenarios.

## Definition of done for a design

- Scenario JSON committed under `example/scenarios/`.
- Plan validation, rootless live run, positive matrix, negative matrix.
- Fault injection with expected blast radius and recovery bound.
- OVS/FRR/kernel provenance recorded.
- Teardown leak check.
- Benchmark row or scenario timing recorded.
- Report and scenario map updated.

## Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Host lacks OVS kernel module | rootless OVS cannot start | preflight fail with actionable message; LinuxBridge fallback |
| STP convergence variability | false test failures | readiness polling and documented retry budget |
| OVS/FRR version drift | different behavior | pin images; record versions |
| Privileged container | host exposure | disposable host, trusted scenarios, no sensitive mounts |
| Benchmark single-host noise | misleading performance | multiple samples, fingerprint, release build |
| Scenario complexity | long JSON, hand-edited errors | generator + schema validation before execution |

## Document map

- `docs/research/TOPOLOGY_DESIGNS.md` — 12 design blueprints.
- `docs/research/SCENARIO_MAP.md` — complexity ladder.
- `docs/research/RESEARCH_PLANS.md` — ten research programmes.
- `docs/research/REAL_SWITCHES_ROOTLESS.md` — current OVS/rootless evidence.
- `docs/research/ROUTING_WORKFLOW.md` — routing and tenancy runbook with the combined validation snapshot.
- `example/README.md` — runner, scenario schema, presets.
- `docs/testing.rst` — test tiers and validation snapshot.
