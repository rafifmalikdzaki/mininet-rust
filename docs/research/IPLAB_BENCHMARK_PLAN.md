# Mininet Rust performance and safety comparison

The comparison will report a verdict for each example and metric. Time and resource use matter only after both implementations complete the same work and pass its checks. Safety findings describe concrete properties of the tested launch configuration and lifecycle.

## Reference implementations

- Compare the Rust CLI with the original Python Mininet reference in `legacy/` on the existing built-in topology ladder. Pin the Mininet revision and record which `mnexec` binary each side uses. The existing ladder measures startup, `pingall`, and teardown together. Its historical OVS and LinuxBridge results warrant a fresh comparison. [Topology benchmarks](../migration/BENCHMARKS.md)
- Compare the Rust research runner with Python Mininet-IPLab at `e7350122` for the 14 lesson definitions. The Python classroom supplies the service and routing fixtures for this comparison. Record exact image digests, tool versions, and fixture differences. [Pinned catalog and verification reports](IPLAB_CHECKLIST.md)

## Measurements

Use one idle Linux host with the same kernel, CPU allowance, rootless container settings, topology, switch datapath, timer settings, and capture and telemetry options. Match FRR and service versions wherever both implementations support them. Record each mismatch and qualify the affected result. Build release binaries, separate image preparation from runtime, and record whether each run uses warm or cold service state.

Warm up both sides, then collect at least five alternating measured runs per side. Balance which implementation goes first. Time launch to first verified readiness, the lesson action to its verified outcome, and teardown to confirmed disappearance of owned resources. Record peak memory and CPU time with the process or cgroup scope specified. Where useful, measure packet loss, RTT, or throughput with a fixed local workload. Include the successful-run count, failures and retries, median, and range for each result. When a difference is measurable, use a separate profiling run to identify the limiting phase.

## Lesson workloads

| Lesson | Outcome to time after startup |
|---|---|
| `static-lab` | Correct IPv4 and IPv6 reachability and recovery after route restoration |
| `ospf-lab` | Adjacency and inter-area route readiness, then reachability recovery |
| `bgp-path-lab` | Authored best-path selection and convergence after a path change |
| `vlan-lab` | RSTP failover or trunk recovery, with isolation checks |
| `bgp-lab` | OSPF and BGP readiness and the verified path after a policy change |
| `bgp-dc-lab` | Route readiness in the authored VRFs and first successful probe in each |
| `static-lab-nat` | Translated connection and response from a controlled endpoint |
| `nat-lab` | Translation and hairpin recovery with the same local endpoints |
| `dns-lab` | First authoritative and recursive answers, plus secondary recovery |
| `dhcp-lab` | First authorized direct and relayed leases, including IPv6 |
| `dnssec-lab` | First validated answer and recovery after restoring the delegation |
| `bgp-ispixp-lab` | Expected peer routes and convergence after an authored withdrawal |
| `bgp-isp-lab` | Expected provider paths and BFD convergence |
| `secure-bgp-lab` | RPKI validator readiness, authorized ROA propagation, and valid-route recognition in a paired defensive fixture |

Keep control-plane timing visible alongside dataplane timing. Record unavailable comparisons explicitly. The DHCP and Secure BGP measurements cover legitimate service operation and defensive behavior. Their remaining original guide exercises retain their existing verification status.

## Safety evidence

Compare the effective privileges, capabilities, mounts, and access to host networking under matched launch settings. Check that a lab creates only its intended resources and removes them on normal exit, a deliberate benign failure, and interruption. Check how the importers reject invalid inputs and how the runtimes bound captures and logs where those features exist. Record the actual resource inventories and the outcome for each property. Keep implementation review of Rust FFI and subprocess boundaries separate from the observed runtime behavior.

## Deliverables

Keep command lines, fixture and image identifiers, individual samples, correctness receipts, and cleanup inventories beside the report. Rank phase-level differences per example and say when variation prevents a verdict. Start with Static, VLAN, and BGP Path to establish that the comparisons measure equivalent work before expanding to the service and provider cases.

## Verification

Run `just verify-benchmarks` to print the 14 pinned IPLab lessons, the six Python Mininet topology cases, and their evidence requirements. Give the command an evidence manifest to audit a campaign. The audit emits JSON and exits `0` for complete evidence, `1` for missing or insufficient case evidence, and `2` for an invalid manifest.

```sh
just verify-benchmarks runs/iplab/benchmark-001/manifest.json
just proof-benchmarks
```

The manifest uses `schema_version` `1` and a `cases` object keyed by the emitted case IDs. An evidence reference contains `path` and `sha256`. Resolve paths relative to the manifest directory. Retain raw logs and inventories alongside the manifest.

| Case field | What to record |
|---|---|
| `baseline`, `scope` | Use the values from the inventory. The Python IPLab revision must match the full pinned SHA. |
| `sides` | Record `rust` and `python` with `revision`, `artifact_id`, `command` as argv, `tool_versions`, `controls`, `controls_evidence`, and a `warmup` reference. Include the exact CPU and memory accounting scope in `resource_scope`. |
| `pairs` | List trials in actual execution order. Each pair has `first`, `rust`, and `python`. The latter two are sample references. Alternate the first side and retain at least five pairs after two verified warm-ups. Use one monotonic clock for non-overlapping trials. |
| `profiles` | For a directional claim, record a `limiter` and an `evidence` reference under that metric's name. |
| `safety` | For every listed property, record both sides with `finding`, `detail`, and `evidence`. Use `pass`, `fail`, or `unavailable`. Use `not_applicable` for capture or log bounds only, with the reason and supporting evidence. |

Each sample is a JSON file with `case`, `side`, `status` (`passed`, `failed`, or `interrupted`), `work_verified`, `cleanup_verified`, `failures`, `retries`, and an `evidence` reference to a separate runtime artifact. A passed sample also needs `stages_ns` with `launch`, `ready`, `action`, `outcome`, `stop_requested`, and `cleaned`, along with `cpu_ns` and `peak_rss_bytes`. Add `observations` with `packet_loss_ppm`, `rtt_ns`, or `throughput_bps` when measured. Report optional metrics as unmeasured when they are absent. Partial measurements are inconclusive.

Each directional verdict requires separated observed ranges and a recorded profile. Overlapping ranges are a complete measured result with no directional verdict. An observed safety failure is a complete finding and remains visible in the report. A missing or unavailable safety observation leaves the case incomplete. The audit checks receipts, ordering, and acceptance criteria. Campaign collection and validation of the underlying observations happen through the production commands and runtime checks.
