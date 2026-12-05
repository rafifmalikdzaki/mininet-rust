# Mininet-IPLab compatibility map

The first compatibility target is Mininet-IPLab's **Canvas v3 lab definition**. Translate it into the Rust research runner's scenario format and check the resulting lab with the same reachability, route, service, and teardown assertions used by our native scenarios. Keep the Rust runner as the execution backend.

The reference is IPLab commit `e7350122a5ea40490867be1294066708c4755336`. Its catalog contains **14 entries**, and the checkout contains **14 definitions with the same IDs**. Catalog node counts agree with the definitions. The authoring guide mentions 22 examples, so this inventory uses the files and catalog at the pinned commit. [Catalog](https://github.com/mininet-iplab/mininet-iplab/blob/e7350122a5ea40490867be1294066708c4755336/examples/labs.json) · [Definitions](https://github.com/mininet-iplab/mininet-iplab/tree/e7350122a5ea40490867be1294066708c4755336/examples/definitions) · [Authoring guide](https://github.com/mininet-iplab/mininet-iplab/blob/e7350122a5ea40490867be1294066708c4755336/docs/lab-authoring.md)

## What is different

| Area | Mininet-IPLab | Mininet Rust |
|---|---|---|
| Execution | Extends Python Mininet with routers, services, and a classroom server. The Canvas builder renders a Python lab. | Creates the network in Rust. The experiment runner takes ordered steps and records command results, PCAPs, FRR state, and teardown evidence. |
| Topology | Explicit node roles, stable node and interface IDs, per-endpoint ports and addresses, and optional VLANs, VRFs, and service attachments. | The scenario graph has hosts, switches, and explicit ports. Routers and services run in host namespaces. Configuration comes from typed steps or explicit commands. |
| Routing | A router can select multiple FRR protocols and use a combined config and persistent seed files. | Managed setup starts Zebra with staticd, ospfd, or bgpd per router. Existing native experiments exercise dual-stack eBGP, route withdrawal, ECMP, and VRF isolation. |
| Product | Live browser topology, terminals, packet decoding, lesson authoring, publishing, and group-specific configuration copies. | CLI, topology TUI, run monitor, and MCP. Rootless Podman supports unattended experiments, fault scheduling, and reproducible run evidence. |

The Rust scenario entry point is documented in `example/README.md`. [IPLab builder](https://github.com/mininet-iplab/mininet-iplab/blob/e7350122a5ea40490867be1294066708c4755336/mniplab/webserver/authoring_python.py)

## JSON and package compatibility

| Input | What it contains | Import treatment |
|---|---|---|
| `examples/definitions/*.json` | Canvas schema v3 with `topology.nodes`, `topology.links[].ends`, address family, persistence, and sometimes a checkout-relative `seeds` directory. | Read first. Preserve IDs, ports, names, address family, and interface-to-node associations. Read static and managed routing seeds from the explicitly supplied upstream checkout. |
| Exported Canvas `definition.json` | Canvas topology plus catalog metadata, layout, and optional Code section. | Support the same declarative subset. Carry layout and catalog metadata separately from execution. Reject active Code sections during conversion. |
| Native archive | `iplab-package.json` uses format `mininet-iplab` and **package version 1**. It carries a definition, asset roles, generated files, and optional lesson material. | Add a package reader after the first importer. Verify version, safe relative paths, inventory, and applicable hashes. Route Canvas documents into the same importer. |
| `examples/labs.json` and `examples/layouts/*.json` | Catalog inventory and display coordinates. | Use for discovery and display. The topology and protocol configuration come from the Canvas definition and its assets. |
| Python-source package | The script is the authored source. The portable definition contains metadata rather than equivalent Canvas topology. | Identify this mode and require a Canvas definition or an explicit future migration path. Importing JSON should never execute Python source, generated scripts, arbitrary startup commands, or host file references. |

[IPLab schema](https://github.com/mininet-iplab/mininet-iplab/blob/e7350122a5ea40490867be1294066708c4755336/mniplab/webserver/authoring.py#L89) · [Package writer and reader](https://github.com/mininet-iplab/mininet-iplab/blob/e7350122a5ea40490867be1294066708c4755336/mniplab/webserver/authoring_package.py#L24)

The compiler should return a runnable scenario only when every requested behavior is supported. For an unsupported capability, return a diagnostic with the source field and node or interface ID. Keep preview and execution separate. Preserve upstream author and license notices if we distribute copied example definitions, configs, or guide text. [Upstream license](https://github.com/mininet-iplab/mininet-iplab/blob/e7350122a5ea40490867be1294066708c4755336/LICENSE)

The importer retains names that the Rust runner accepts and uses the source IDs to match link endpoints. Keep the source JSON beside the native scenario. The broader importer needs a deterministic namespace-name mapping for longer names and names with hyphens, plus an import manifest that preserves authored display names and interface IDs for the UI and diagnostics.

## Example-by-example porting order

Counts refer to the pinned Canvas definitions. All 14 inspect and convert. The checklist links the latest completed replay for each lab and distinguishes a strict replay from complete guide coverage. [Compatibility checklist](IPLAB_CHECKLIST.md)

The benchmark protocol tracks work equivalence, performance, and safety evidence for the 14 lessons and six Mininet topology cases. Run `just verify-benchmarks` for the required evidence and `just proof-benchmarks` for the acceptance rules. [Benchmark protocol](IPLAB_BENCHMARK_PLAN.md)

The rootless comparison uses IPLab's exact Mininet pin for all six plain topologies. It accepts 18 of 20 cases for timing. Seventeen case gates are complete. Rust leads on wall time in seven cases and native IPLab leads in two. Nine ranges overlap. The compatibility suite remains at 274 of 297 procedures across both fresh replays. [Verification and performance summary](../../runs/iplab/goal-resume-ueFwuT/verification-and-performance.md) · [Per-case timings and gates](../../runs/iplab/benchmark-resume-2i7Sud/exact-pin-dns-tree-comparison.md) · [Per-case safety receipts](../../runs/iplab/benchmark-resume-2i7Sud/exact-pin-dns-tree-safety.md) · [Compatibility and evidence audit](../../runs/iplab/goal-resume-ueFwuT/completion-audit.md)

| Order | IPLab example | Nodes / links | Reuse and remaining work | Acceptance |
|---:|---|---:|---|---|
| 1 | `static-lab` | 4 / 3 | **Live verified.** Preserves dual-stack endpoint addresses and host gateways and translates static FRR seed routes. | IPv4 and IPv6 echo work in both directions. Use the authored topology and explicit ports. |
| 2 | `ospf-lab` | 18 / 18 | **Live verified.** Imports one managed FRR OSPF seed per router and maps plain switches to native Linux bridges. | Nine expected adjacencies reach Full across backbone area 0 and areas 1–3. All 24 ordered cross-area client pings pass. |
| 3 | `bgp-path-lab` | 8 / 9 | **Live verified.** Imports all four seed configs into managed IPv4 BGP. | All five sessions establish. Both edge routers learn both paths for each remote customer prefix. Router ID, LOCAL_PREF, MED, multipath failover and recovery, and all eight directional client pings are checked. |
| 4 | `vlan-lab` | 8 / 8 | **Live verified.** Imports access and trunk ports, tagged subinterfaces, RSTP, and priority. | Capture confirms tags and RSTP role changes. Forwarding recovers over the remaining trunk. |
| 5 | `bgp-lab` | 15 / 18 | **Live verified.** Starts OSPF and BGP under one managed router lifecycle. | Sessions converge across three ASes. Policy changes appear in FRR, packet captures, and forwarding. |
| 6 | `bgp-dc-lab` | 10 / 13 | **Live verified.** Binds authored links to VRFs and preserves BGP route-server behavior. | Routes stay in their VRFs. FRR 10.5 shows an inactive ECMP next hop during the link cut. |
| 7 | `static-lab-nat` | 4 / 3 | **Live replay.** The exact pinned definition supports an isolated gateway. The proof adds a controlled HTTP endpoint. The opt-in HTTPS replay also passed through the emulated gateway. | Both client subnets route to the approved upstream. External connectivity requires an explicit run option. |
| 8 | `nat-lab` | 9 / 8 | **Live verified.** Imports IPv4 mappings and checks translations, hairpin recovery, and routed IPv6. | Paired captures show translation and return paths. Conntrack entries expire at their measured UDP and TCP timeouts. |
| 9 | `dns-lab` | 7 / 6 | **Live verified.** Runs the authored DNS hierarchy with Knot on `auth1` and BIND on the other DNS nodes. | All 42 procedures passed, including cache and SOA expiry, IXFR, counter reset, transfer denial and restoration, and edited-lab diagnostics. |
| 10 | `dhcp-lab` | 10 / 9 | Runs Kea, DHCP clients, relays, and IPv6 router advertisements; preserves the declared interfaces and MAC settings. | All 34 procedures passed in a targeted rootless replay, including competing DHCP offers and legitimate recovery. [DHCP replay](../../runs/iplab/run-s01ans9x/report.md) |
| 11 | `dnssec-lab` | 7 / 6 | **Live verified.** Runs signed zones, trust anchors, and a validating resolver. | Positive validation, stale parent DS, repaired trust chain, authenticated denial, and rollover prepublication passed in the authored topology. |
| 12 | `bgp-ispixp-lab` | 21 / 23 | **Live verified.** Runs managed ExaBGP speakers, transit gateways, and an IXP route server. | The four peer route maps match the pinned generator. Exact paths, community policy, withdrawal, and failover passed. |
| 13 | `bgp-isp-lab` | 16 / 17 | **Live verified.** Combines ExaBGP, transit/NAT, BFD, and multi-daemon FRR. | Guide checks cover intended routes, packet attributes, and restored forwarding. |
| 14 | `secure-bgp-lab` | 8 / 8 | Runs isolated RPKI CA and validator services, RTR, and FRR route-validation telemetry. | Positive ROA and RTR operation passed. The guide has outstanding policy and invalid-origin procedures. |

Docker-image hosts are a separate IPLab capability. None of the 14 pinned definitions declare a container host. Cover that role with an explicit fixture when a lab needs an image-based workload.

## Implementation sequence

1. **Prove import with the static lab.** Inspect all 14 definitions, lower the supported static subset, and run the emitted scenario through `experiment-runner --validate` and rootless Podman. Assert bidirectional IPv4 and IPv6 reachability, preserved addressing and ports, and cleanup.
2. **Extend the runner where the next fixtures need it.** Add seed handling for OSPF and BGP, then VLAN/RSTP, multi-protocol FRR, and per-VRF attachment. Add one rootless acceptance fixture per example. Use the existing event, PCAP, and telemetry formats for comparison.
3. **Add services as managed processes.** Start with gateways and DNS, then DHCP, DNSSEC, ExaBGP, and RPKI. Each service needs readiness, teardown, bounded evidence, and a clear outcome when a package dependency is unavailable.
4. **Recreate the lab workflow over the same definitions.** Build a single-user preview/start/stop workflow with live topology, terminals, and packet inspection. Then add versioned publishing and per-group runs and configuration copies. Keep schematic layout and lesson files portable across emulators.

Track each example as **inspectable**, **convertible**, or **live verified**. Keep the original definition and source revision alongside the generated native scenario and check results. Use the existing monitor and MCP where they already cover the user's workflow.

## Verify compatibility against the catalog

Run from the repository root with Python 3.12+, Git, and rootless Podman.

```sh
just test-iplab
just test-iplab ospf-lab
IPLAB_PUBLIC_HTTPS=1 just test-iplab static-lab-nat
just iplab-lab static-lab 30
just compare-iplab-ux
just compare-iplab-ux ospf-lab
just compare-iplab-ux dns-lab
```

The test and launch recipes read the pinned revision from `../mininet-iplab`. Set `IPLAB_UPSTREAM` for a different clone or `IPLAB_IMAGE` for a prebuilt research image. Otherwise the test builds and caches a research image keyed to its source inputs. The launch recipe holds the network up for the requested seconds and prints the path to its run artifacts. Existing scenario and runner commands remain available.

Each test invocation writes `report.md` and `report.json` to a fresh directory under `runs/iplab/`. The JSON includes guide source lines, step IDs, output paths, conversion diagnostics, and teardown inventories. A full pass requires all actionable procedures to have verified outcomes and all strict replays to clean up. The assisted BGP replay is diagnostic. The skill's legacy `all` action checks its supported subset and expected diagnostics.

The UX recipe defaults to `static-lab`. It needs `uv` and Chromium, plus a local upstream runtime image such as `localhost/mininet-iplab:e7350122`. Switched labs need Open vSwitch. DNS and DNSSEC need Knot and Unbound upstream. DHCP needs the upstream Kea, dhclient, and dnsmasq packages. ISP and IXP need a working ExaBGP installation and per-node hostname resolution. The Rust data-center comparison uses the FRR 10.5 image. Use `IPLAB_UPSTREAM_IMAGE` and `IPLAB_IMAGE` to select the two runtimes. `IPLAB_UX_PYTHON` selects a Python environment with pexpect, pyte, and Playwright. The recipe builds the Rust research monitor. Evidence includes PTY output, rendered monitor frames, and browser screenshots.

### Verification decisions and findings

| Finding | Observation and response |
|---|---|
| Compatibility gate | The baseline catalog inspected 14 definitions, with three live replays. The pinned guide inventory makes every actionable span visible and prevents unsupported import from counting as a pass. |
| Repeatability | Two fresh rootless sweeps each converted, replayed, and cleaned up all 14 labs. The BIND sweep verified 273 of 297 procedures. The Knot sweep verified 274 of 297 and completed 12 guides. The remaining procedures keep the full-suite exit nonzero. [BIND sweep](../../runs/iplab/run-p_clefck/report.md) · [Knot sweep](../../runs/iplab/run-2z1bmqdh/report.md) |
| Pinned procedure evidence | The verified archive index maps all 297 procedures to their guide lines, screenshots, and evidence from both fresh strict replays. Six DHCP and 17 Secure BGP procedures remain inconclusive. The gap list links the original spans and the passing authorized DHCP and defensive BGP checks. [Verified procedure index](../../runs/iplab/goal-resume-ueFwuT/verified-procedure-index.json) · [Open procedures](../../runs/iplab/strict-resume-0tBaDf/strict-gaps.md) |
| Two fresh strict replays | Both rootless replays verified 274 procedures and 12 complete lessons with matching inputs. All 28 lab runs passed teardown and container removal. Both suites exited 1 with the same six DHCP and 17 Secure BGP procedures inconclusive. Lean agreed with the Python guide and lifecycle decisions on all 56 live verdicts. [Strict comparison](../../runs/iplab/strict-resume-0tBaDf/strict-replay-comparison.md) · [Open procedures](../../runs/iplab/strict-resume-0tBaDf/strict-gaps.md) · [Lean agreement](../../runs/iplab/strict-resume-0tBaDf/live-guide-lean-agreement.json) |
| OVS cleanup bug | The first rootless VLAN replay left `s1`, `s2`, and `s3` in OVSDB. Shell-less OVS switches now enter the started state so runner teardown dispatches to OVS. The repeated replay checks the empty bridge inventory and stopped daemons. |
| ECMP guide discrepancy | The baseline sometimes placed both guide flows on the same next hop while other flows used the second next hop. Keep the forwarding check and report the guide's specific two-flow prediction separately. |
| VLAN guide erratum | The guide describes one Root-role BPDU after alternate-port promotion. Three pinned IPLab runs each captured four. Rust also emits a burst, with the same root path cost and flags. The procedure checks these fields and the continued Designated-role traffic. [Upstream captures](../../runs/iplab/native-vlan/probe-NX7XnEu2/result.json) |
| VLAN loss bound | The guide describes one or two lost probes. The pinned Python lab lost three probes in one of six cuts and recovered in 0.639 s. The Rust gate now checks no more than three 200 ms probes lost and recovery within one second. [Upstream ping and PCAP](../../runs/iplab/native-vlan/ping-YcrD8Ssl/result.json) |
| NAT hairpin guide erratum | The guide describes a timeout before adding hairpin rules. Both the pinned upstream Python lab and the Rust lab return TCP connection refused for the same request. The updated procedure check requires that refusal. [Upstream replay](../../runs/iplab/native-nat/result.json) |
| ISP/IXP guide erratum | The guide says the two sessions from one speaker carry different prefix sets. Running the pinned generator yields equal sets per speaker with different AS paths, 24 routes per TR1 peer and 22 per TR2 peer. FRR on Rust received those exact maps and the stated `24.108.0.0/14` paths. [Pinned generator output](../../runs/iplab/ixp-pinned-reference.json) · [Rust replay](../../runs/iplab/run-1zncd5fn/report.md) |
| Signed delegation recovery | The stale DS is installed and signed on the authored `tld1`. After the cache is flushed, the same live `res1` returns `SERVFAIL`, increments its failed validation counter, and keeps the secure parent DS. Restoring the DS yields an authenticated answer. [DNSSEC replay](../../runs/iplab/run-u29guo5k/report.md) |
| Secondary recovery | The pinned IPLab secondary expired near 600 seconds and recovered after a plain refresh. BIND cached the primary as unreachable after failed TCP fallback during the cut. Disabling that fallback let the Rust secondary return `SERVFAIL` at 599 seconds and recover one second after refresh. [ISC unreachable cache](https://kb.isc.org/docs/aa-00765) · [Upstream replay](../../runs/iplab/native-dns/replay.3xbJdG4b/events.jsonl) · [Rust replay](../../runs/iplab/run-ft9sx_ey/report.md) |
| Transfer denial code | BIND primary ACLs returned `REFUSED`, while the pinned lab expects `NOTAUTH`. The Rust unsigned DNS lab now uses Knot for `auth1` and BIND for the secondary. The secondary logged `NOTAUTH`, scheduled a retry in 60 seconds, kept serving its copy, and replicated after the ACL was restored. [BIND baseline](../../runs/iplab/run-2u86rj6a/report.md) · [Knot Rust replay](../../runs/iplab/run-tmirkw9q/report.md) |
| DNS statistics and startup | `show_dns_stats --reset` clears displayed counters without restarting the authority. A subsequent query increments them again. A rootless replay of the missing-glue variant emitted a startup warning, served the delegation without glue, and returned recursive `SERVFAIL`. Both the authored and edited lab cleaned up. [DNS procedure report](../../runs/iplab/run-tmirkw9q/report.md) |
| Launch friction | `just iplab-lab static-lab 30` resolves the pinned definition, converts it, and launches the existing runner. Existing CLI syntax is unchanged. |
| Catalog discovery | An IPLab Instructor login exposed the catalog of 14 labs. Searching for “Static Routing Lab” returned one result. The launch displayed the guide and all four authored nodes. In the same rootless environment, Stop stayed pending in separate 20- and 65-second checks and completed after 91.48 seconds in the longer replay. Rust listed and launched the ID through its existing recipes and removed the launch container. [Browser and CLI evidence](../../runs/iplab/ux/catalog-static/README.md) |
| Interface discovery | Before this change, the Rust research monitor showed node names and link counts. Its Nodes page now lists both numbered endpoints of every imported link. The paired static-lab run exercises four tasks across IPLab CLI, IPLab web, the Rust CLI, and the Rust monitor. |
| Interactive and scripted workflows | IPLab CLI and Lab Prompt accept immediate node commands. The Rust CLI records repeatable probes and the TUI displays their live output. The paired static-lab comparison checked startup, node and interface lookup, route lookup, ping, invalid-input recovery and shutdown on all four surfaces. The Rust catalog lookup and one-command launch also passed. [UX report](../../runs/iplab/ux/run-gN8S2k2x/evidence/report.json) |
| Routing and service workflows | OSPF checks the inter-area route and its kernel next hop. The exploratory upstream CLI ping timed out before succeeding later in Chromium. DNS checks an authored record and recursive resolution. The terminal and browser runs query IPv4 and IPv6 respectively to keep their observations independent of shared prompt scrollback. [OSPF report](../../runs/iplab/ux/run-M1kbHHgK/evidence/report.json) · [DNS report](../../runs/iplab/ux/run-NvQ3EbYE/evidence/report.json) |
| Paired operator workflows | Fourteen pinned labs passed 420 checks across the IPLab CLI, IPLab Web, Rust CLI, and Rust TUI. The additional cases query an authored link and IPv4 address. In Static NAT, ISP, and IXP, the IPLab CLI exposes gateways through `net`, and the web topology labels them `Internet`. The reports retain the original labels and identify the gateways by their numbered endpoints. [Paired matrix](../../runs/iplab/goal-resume-ueFwuT/ux-report.md) · [322 terminal evidence views](../../runs/iplab/goal-resume-ueFwuT/iplab-terminal-evidence.zip) |
| Secure BGP discovery | The upstream web catalog and Rust CLI identified the lesson. The Rust monitor displayed eight nodes and eight links from the saved defensive replay. The upstream browser comparison covered catalog discovery. [Catalog and saved-run report](../../runs/iplab/ux/secure-catalog.qqPe4oNZ/report.json) |
| Complete operator comparison | The source-matched UX matrix records 30 passing checks per lab across all 14 catalog labs. Secure BGP uses the private defensive fixture and checks interface lookup and lifecycle. The archive includes 70 live browser screenshots with terminal traces and source reports. [UX matrix](../../runs/iplab/goal-resume-ueFwuT/ux-report.md) · [Action comparison](../../runs/iplab/goal-resume-ueFwuT/ux-workflows.md) · [Combined evidence archive](../../runs/iplab/goal-resume-ueFwuT/iplab-guide-and-masked-ux.zip) |
| Packet inspection and export | The IPLab Web interface displayed two ICMP packets, opened request details, and downloaded a PCAPNG file. Rust recorded the corresponding capture window in a PCAP artifact. Independent decodes confirmed one matching echo pair in each file. The upstream image for this comparison included Debian tshark. [Static capture comparison](../../runs/iplab/ux/capture-static-paired/paired-capture.json) |
| Topology performance | All six plain Mininet topologies have five usable pairs. Rust wall-time ranges were lower on `single,3`, `tree,2,2`, and `tree,3,2`. The ranges overlapped on `linear,4`, `linear,10`, and `tree,3,3`. Both standalone CLIs left resources inside all six disposable sandboxes on SIGTERM. Podman removed every container. [Topology timings](../../runs/iplab/benchmark-resume-2i7Sud/mininet-rerun.md) · [Per-topology interruption receipts](../../runs/iplab/benchmark-resume-2i7Sud/mininet-interrupt-audit.md) |
| First paired lesson timings | Static, OSPF, and VLAN each had five usable pairs in the first report. Static wall-time ranges overlapped. Python had lower OSPF wall time at 41.82 s versus 53.00 s for Rust. The separate profile identified readiness as the largest phase difference. VLAN had a lower Rust median and an inconclusive wall-time verdict. [First paired report](../../runs/iplab/benchmark-resume-2i7Sud/report.md) · [OSPF profile](../../runs/iplab/benchmark-resume-2i7Sud/profiles/iplab/ospf-lab/f9c4959fdc/summary.json) |
| OSPF telemetry cost | The Rust runner samples all nodes synchronously between steps. The five OSPF timing runs recorded a median of 2,592 telemetry probes. Verified-workload gaps containing those probes totaled 10.75 s at the median. These gaps include runner bookkeeping and allow routes time to converge. [Telemetry timestamps and counts](../../runs/iplab/benchmark-resume-2i7Sud/ospf-telemetry-diagnostic.json) |
| OSPF parallel sampling experiment | On matched userspace OVS trials, four telemetry workers lowered Rust median wall time from 56.05 s to 40.30 s, compared with 41.65 s for pinned IPLab. The wall ranges overlapped. Each Rust trial preserved all 2,592 telemetry records. Both implementations passed normal, failure, and interruption cleanup. Rust used 42.72 s of CPU compared with 14.38 s for IPLab. [OSPF benchmark and gate](../../runs/iplab/benchmark-resume-2i7Sud/ospf-telemetry-sx5hql2y/report.md) · [Performance follow-up](../../runs/iplab/benchmark-resume-2i7Sud/switch-snapshot-mQnNB5/PERFORMANCE.md) |
| VLAN shared-switch telemetry | The snapshot prototype reused 144 switch records and preserved all 576 telemetry rows. Across five paired sets, Rust CPU fell from 6.21 s to 5.30 s. The two Rust wall-time ranges overlapped. The prototype wall median was 13.34 s versus 15.58 s for pinned IPLab, with a gated Rust lead. [Paired VLAN results](../../runs/iplab/benchmark-resume-2i7Sud/switch-snapshot-mQnNB5/vlan-lab-paired-1t9fmxhu/report.md) |
| Six pinned Mininet topologies | Five verified pairs per topology use the Python Mininet commit pinned by IPLab. Rust leads three wall-time comparisons and three ranges overlap. All timed arms passed the ping and normal cleanup checks. [Pinned topology comparison](../../runs/iplab/benchmark-resume-2i7Sud/pinned-mininet-six-topologies.md) |
| BGP Path timing readiness | Native FRR originally retained two kernel next hops after the configuration returned to one. Both implementations passed the path transitions with classic Zebra route encoding. Five matched timed pairs qualified. Rust originally took 22.74 s. The adopted batching build took 14.59 s against native IPLab's 16.09 s in five fresh pairs and preserved 1,248 telemetry records. [Matched timing and phase profiles](../../runs/iplab/benchmark-resume-2i7Sud/bgp-path-batching-before-after.md) · [Native diagnostic](../../runs/iplab/benchmark-resume-2i7Sud/bgp-path-native-diagnostic-5zsi2lqc/receipt.json) · [Matched warm-ups](../../runs/iplab/benchmark-resume-2i7Sud/bgp-path-nexthop-pilot-4vs71lo8/results.json) |
| DNS service benchmark controls | On the same Knot and Unbound image, Rust and native IPLab each verified unsigned DNS secondary expiry, answer recovery, and cleanup. The original timing series had four usable pairs. Native IPLab failed the first recursive query in pair two. All five pairs in the repeat passed on both sides, with secondary expiry at 599 seconds on Rust and 599–600 seconds on native IPLab. The case gate accepts the full comparison. The independent profiles corroborate native IPLab's wall median of 610.06 s against Rust's 611.96 s. Rust used less peak sampled memory and tore down sooner. Five DNSSEC pairs verified signed results, delegation recovery, and cleanup. The adopted batching build reduced the Rust median from 11.65 s to 7.24 s. Native IPLab led at 5.49 s. [Original unsigned DNS audit](../../runs/iplab/benchmark-resume-2i7Sud/dns-match/expiry-ff4uxg56/progress-audit.json) · [Unsigned DNS repeat](../../runs/iplab/benchmark-resume-2i7Sud/dns-match/expiry-paired-9f75mth8/progress-audit.json) · [DNSSEC timings](../../runs/iplab/benchmark-resume-2i7Sud/release-batching-verified-comparison.md#case-iplab-dnssec-lab) |
| Combined routing timings | Four bounded workers with batched FRR and IP snapshots preserved each scenario's telemetry records. In matched cases, Rust took 27.93 s against 28.39 s for combined OSPF/BGP, 12.09 s against 13.15 s for data-center BGP, and 20.90 s against 21.16 s for ISP BGP. The first two led on wall time, and ISP ranges overlapped. Rust still used more CPU. [Paired routing evidence](../../runs/iplab/benchmark-resume-2i7Sud/batched-routing-dhcp-comparison.md) · [Performance priorities](../../runs/iplab/benchmark-resume-2i7Sud/PERFORMANCE_PRIORITIES.md) |
| Release telemetry batching | The adopted four-worker IP and FRR batching patch passed 74 procedures across five pinned labs. In five fresh combined OSPF/BGP pairs, Rust took 27.87 s and native IPLab took 28.14 s. The ranges overlapped. All 3,972 ordered Rust telemetry rows and all cleanup checks passed. [Release gate](../../runs/iplab/benchmark-resume-2i7Sud/release-batching-comparison.md#case-iplab-bgp-lab) · [Guide regression](../../runs/iplab/benchmark-resume-2i7Sud/ip-plus-frr/catalog-regression-zeysd41b/results.json) |
| IXP benchmark withdrawal | Native IPLab passed on the common ExaBGP 5.0.13 image. The Rust warm-up timed out during verification of the owned fixture prefix withdrawal. A separate native control-client variant received a daemon rejection. Both Rust runs cleaned up. [Scope and evidence](../../runs/iplab/benchmark-resume-2i7Sud/ixp-benchmark-scope/README.md) · [Control-client result](../../runs/iplab/benchmark-resume-2i7Sud/provider-ixp-fifo-pilot-daywk0s0/results.json) |
| DHCP benchmark | Five matched rootless pairs verified authorized IPv4 and IPv6 leases with the same dnsmasq relay and kernel OVS. Batching lowered the Rust wall median from 15.00 s to 9.12 s. Native IPLab took 9.98 s and the ranges overlapped. Both passed normal, forced-failure, and interruption cleanup. [DHCP timing and lifecycle evidence](../../runs/iplab/benchmark-resume-2i7Sud/dhcp-batching-before-after.md) |
| DHCP and Secure BGP startup | Rust readiness traces contain 5.56 s and 6.06 s respectively between steps that record telemetry. Those intervals also include bookkeeping and protocol progress. The four-worker batching candidate is queued to rerun both cases with the same workload and ordered telemetry checks. [Attribution and candidate plan](../../runs/iplab/benchmark-resume-2i7Sud/PERFORMANCE_PRIORITIES.md#startup-work-to-target-first) · [Rootless rerun status](../../runs/iplab/benchmark-resume-2i7Sud/performance-resume-pxeq8_ag/status.json) |
| Secure BGP batching | Five matched defensive pairs qualified. Rust wall time fell from 28.97 s to 24.88 s. Native IPLab took 27.57 s in the new collection and the wall ranges overlapped. All 832 Rust telemetry rows and both runtimes' cleanup checks passed in each applicable run. [Before and after measurements](../../runs/iplab/benchmark-resume-2i7Sud/secure-bgp-readiness-before-after.md) |
| NAT teardown | Native IPLab passed the workload but stalled during cleanup. The parent `/run` mount still contained `/run/dhcpcd`, and out-of-band unmount of the child returned `ENOENT`. The router-terminal diagnostic passed with a child-first teardown. All five measured pairs and the repaired Rust interruption check passed in that modified-native diagnostic. [Diagnostic gate](../../runs/iplab/benchmark-resume-2i7Sud/nat-child-first-paired-y4r1ujla/verification.json) · [Mount and terminal evidence](../../runs/iplab/benchmark-resume-2i7Sud/nat-native-trace/README.md) |
| Screenshot traceability | The combined archive contains 224 guide screenshots and 70 masked browser screenshots. It maps all 297 procedure IDs to their pinned source lines and both fresh strict replays. The browser capture refresh passed 420 checks across 14 labs. [Combined archive](../../runs/iplab/goal-resume-ueFwuT/iplab-guide-and-masked-ux.zip) · [Archive audit](../../runs/iplab/goal-resume-ueFwuT/iplab-guide-and-masked-ux-audit.json) |
| Runner diagnostics | A missing scenario previously produced an operating-system error without the path. Read and JSON parse errors now name the file, and malformed JSON retains the parser's line and column. [CLI evidence](../../runs/iplab/cli-diagnostic.ol3G4hVu/) |
| Failure and interruption | A deliberately failed ping assertion produced a red report and exit 1. Interrupting an active long node command previously forced Podman to kill the container before inventories could be recorded. The runner now cancels that command group and drains queued output. The rootless replay exited 130, retained 128 KiB from each stream, and recorded five empty teardown inventories. [Lifecycle evidence](../../runs/iplab/goal-final-cleanup.json) |
| Current image lifecycle | Normal exit, a deliberately false output assertion, and SIGINT during a live node command produced exits 0, 1, and 130 respectively. All three recorded empty inventories of namespace handles, veths, bridges, FRR pathspaces, and managed processes. Each owned container was removed. [Fresh lifecycle receipts](../../runs/iplab/goal-resume-ueFwuT/lifecycle.json) |
| Clos capture cleanup | The original preset left eight FRR config and runtime directories inside its disposable container. Managed BGP steps archive the four routers' evidence and remove their pathspaces. The rootless replay captured an ICMP exchange before, during, and after the uplink cut. A deliberate failure after the cut stopped tcpdump, retained the baseline capture, and left all teardown inventories empty. [Original replay](../../runs/iplab/clos-ebgp-audit.k92trtp8/capture-check.json) · [Managed replay](../../runs/iplab/clos-ebgp-audit.9pfprt4z/capture-check.json) · [Failure replay](../../runs/iplab/clos-ebgp-audit-failure.fwm73v1g/failure-check.json) |
| Router state cleanup | A node service could recreate the FRR pathspace while the runner was tearing down links and hosts. The runner now stops node services before removing the directory. A bounded writer reproduced the leak in three baseline runs. Three runs after the change cleared it, and the RPKI replay left an empty pathspace inventory. [Baseline probe](../../runs/iplab/cleanup-race/before.json) · [Fixed probe](../../runs/iplab/cleanup-race/after.json) · [RPKI replay](../../runs/iplab/run-h1pjmben/report.md) |
| Latest paired benchmark | The verifier accepts 18 of 20 cases for timing. Rust leads seven wall-time comparisons, native IPLab leads two, and nine observed ranges overlap. NAT teardown and IXP withdrawal lack equivalent outcomes under the original workloads. [Per-example measurements and exclusions](../../runs/iplab/benchmark-resume-2i7Sud/exact-pin-dns-tree-comparison.md) |
| Production DNS polling | Five alternating pairs on the original DNSSEC guide reduced median service startup from 1.409 s to 0.643 s. The complete verifier CLI ranges overlap. All ten runs passed 30 procedures, preserved ordered telemetry probe metadata, and passed teardown. [Before and after receipts](../../runs/iplab/benchmark-resume-2i7Sud/production-dns-poll-mYZ8Tth7/report.md) |
| Remaining compatibility work | Two fresh rootless replays each converted 14 definitions, verified 274 of 297 procedures and 12 guides, and cleared each lab. A subsequent targeted DHCP replay verified all 34 procedures. The integrated count remains to be rerun. The Secure BGP procedures remain open. [Fresh replay comparison](../../runs/iplab/strict-resume-0tBaDf/strict-replay-comparison.md) · [Open procedures](../../runs/iplab/strict-resume-0tBaDf/strict-gaps.md) |

## Run the static compatibility pilot

From the compatibility worktree with `experiment-runner` built, point the importer to a checkout of the pinned IPLab source:

```sh
iplab=/path/to/mininet-iplab
mkdir -p runs
python3 scripts/import_iplab.py inspect "$iplab/examples/definitions/static-lab.json" \
  --catalog "$iplab/examples/labs.json"
python3 scripts/import_iplab.py convert "$iplab/examples/definitions/static-lab.json" \
  --asset-root "$iplab" -o runs/static-iplab.json
target/debug/experiment-runner --validate runs/static-iplab.json
```

The pilot emits a native scenario for the static host/router subset and reads static routes as data. It emits typed static routes for managed Zebra and staticd, which reinstall routes when a link returns. Use the router pathspace with vtysh, for example `vtysh -N mnr-static-lab-r1` on r1. Interactive FRR configuration saves and per-group copies are later work. Use separate research steps to assert connectivity or inject a fault.

All 14 pinned definitions are inspectable. The static pilot validated four nodes and three links. A rootless replay passed all four directional IPv4 and IPv6 checks with 3/3 replies each. The container's post-run inventory showed zero remaining named network namespaces or veth interfaces.


## Replay the pinned OSPF lab under rootless Podman

The importer preserves the authored ports, router IDs, areas, and summaries. It
sets IPv4 forwarding, stages Zebra and ospfd through the runner, and uses Linux
bridges for the three plain switches. Seeded timers are authoritative. For
inline OSPF configurations, Canvas `fast_timers` applies hello 1 s and dead
3 s before any explicitly configured timers. Keep the generated `.json.frr`
directory beside the scenario JSON.

Run from the repository root. Build the research image once for both routing
replays, or use an already loaded image by setting `image` to its tag.

```sh
image=localhost/mininet-research:iplab
podman build -f example/Dockerfile -t "$image" .
```

The following commands extract the pinned upstream assets into a fresh replay directory.

```sh
iplab=/path/to/mininet-iplab
rev=e7350122a5ea40490867be1294066708c4755336
mkdir -p runs
work=$(mktemp -d "$PWD/runs/iplab-ospf.XXXXXX")
mkdir "$work/source"
git -C "$iplab" archive "$rev" LICENSE examples/definitions/ospf-lab.json \
  frr-config/ospf-lab | tar -x -C "$work/source"
printf '%s\n' "$rev" > "$work/source/revision.txt"
python3 scripts/import_iplab.py convert "$work/source/examples/definitions/ospf-lab.json" \
  --asset-root "$work/source" -o "$work/ospf-lab.json"
python3 scripts/tests/verify_iplab_ospf.py "$work/ospf-lab.json" "$work/ospf-lab-verify.json" --traceroute
podman run --rm --network none -v "$work:/runs" \
  --entrypoint /usr/local/bin/experiment-runner "$image" --validate /runs/ospf-lab-verify.json
podman run --rm --init --privileged --network none -v "$work:/runs" \
  --entrypoint /bin/sh "$image" -ec '
    rc=0
    experiment-runner /runs/ospf-lab-verify.json /runs/live || rc=$?
    test -z "$(ip netns list)"
    test -z "$(ip -o link show type veth)"
    test -z "$(ip -o link show type bridge)"
    test -z "$(find /etc/frr /run/frr -maxdepth 1 -name "mnr-ospf-lab-*" -print)"
    if pgrep -ax "zebra|ospfd"; then exit 1; fi
    echo "OSPF namespaces, veths, bridges, daemons and pathspaces cleaned"
    exit "$rc"
  '
```

The verification scenario checks both directions of all nine Full adjacencies,
the expected 2-Way state between non-designated routers on the same LAN,
hello and dead timers, passive client interfaces, and both remote area
summaries on all nine routers. It sends three pings for each of 24 ordered
cross-area client pairs. The runner records step output, FRR state, and
teardown under `$work/live`.

## Replay the pinned BGP path lab under rootless Podman

The importer preserves the authored IPv4 peer addresses, AS numbers, router
IDs, prefix lists, route maps, advertisements, and maximum-path settings.
It starts Zebra and bgpd through the runner. Keep the generated `.json.frr`
directory beside the scenario JSON.

```sh
iplab=/path/to/mininet-iplab
rev=e7350122a5ea40490867be1294066708c4755336
mkdir -p runs
work=$(mktemp -d "$PWD/runs/iplab-bgp.XXXXXX")
mkdir "$work/source"
git -C "$iplab" archive "$rev" LICENSE examples/definitions/bgp-path-lab.json \
  frr-config/bgp-path-lab | tar -x -C "$work/source"
printf '%s\n' "$rev" > "$work/source/revision.txt"
python3 scripts/import_iplab.py convert "$work/source/examples/definitions/bgp-path-lab.json" \
  --asset-root "$work/source" -o "$work/bgp-path-lab.json"
python3 scripts/tests/verify_iplab_bgp_path.py \
  "$work/bgp-path-lab.json" "$work/bgp-path-verify.json" --traceroute
podman run --rm --init --privileged --network none -v "$work:/runs" \
  --entrypoint /bin/sh "$image" -ec '
    experiment-runner --validate /runs/bgp-path-verify.json
    rc=0
    experiment-runner /runs/bgp-path-verify.json /runs/live || rc=$?
    test -z "$(ip netns list)"
    test -z "$(ip -o link show type veth)"
    test -z "$(find /etc/frr /var/run/frr -maxdepth 1 -name "mnr-bgp-path-lab-*")"
    for daemon in bgpd zebra mnexec; do
      if pgrep -ax "$daemon"; then exit 1; fi
    done
    echo "BGP namespaces, veths, daemons and pathspaces cleaned"
    exit "$rc"
  '
python3 scripts/tests/verify_iplab_bgp_path.py --check-run "$work/live" --traceroute
```

The verifier checks all ten directional neighbor advertisements, both expected
AS paths to each remote prefix, r2 as the router-ID tie-break winner, r3 as the
LOCAL_PREF winner, and the split across r2 and r3 after applying MED. It checks
the Linux forwarding table when enabling ECMP and after dropping an r4 link,
then verifies reachability over the survivor and sends three pings for each of
the eight ordered host pairs across the transit AS. The stock replay received
three replies per pair and left no lab-owned interfaces or FRR processes.

Imported BGP routers configure Zebra to write inline kernel next hops. The strict replay checks that Linux restores both hops after the link comes up and returns to one hop after the policy reset. Earlier converted scenarios used kernel next-hop groups. On FRR 8.4.4 these could stay stale after Zebra converged. For those saved scenarios the helper retains `--allow-frr84-recovery`, which records and conditionally repairs the stale group during verification.
