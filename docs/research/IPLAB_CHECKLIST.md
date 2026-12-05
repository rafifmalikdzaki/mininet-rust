# Mininet-IPLab compatibility checklist

Track compatibility with the 14 examples at upstream revision `e7350122a5ea40490867be1294066708c4755336`. Check a box when the corresponding behavior has passing evidence. Each lab needs a successful import, a strict rootless replay, verified guide procedures, and clean teardown before it is complete.

The first full sweep verified **69 of 295 procedures**. Two fresh rootless replays on the locked inventory each verified **274 of 297 procedures** and **12 of 14 guides**. All 14 definitions converted and passed the teardown check. The remaining 23 procedures kept both full-suite exits nonzero. [Initial baseline](../../runs/iplab/run-ho6lhg5l/report.md) · [Fresh replay comparison](../../runs/iplab/strict-resume-0tBaDf/strict-replay-comparison.md) · [Open procedures](../../runs/iplab/strict-resume-0tBaDf/strict-gaps.md)

The two fresh strict replays each verified **274 of 297 procedures**, with teardown verified for all 14 labs. The verified archive indexes both runs, the procedure screenshots, and the paired UX evidence. The same 23 procedures remain inconclusive in both runs. [Strict replay comparison](../../runs/iplab/strict-resume-0tBaDf/strict-replay-comparison.md) · [Verified procedure index](../../runs/iplab/goal-resume-ueFwuT/verified-procedure-index.json)

## Example checklist

A checked replay means the assertions implemented for that example passed. For an open example, the final column lists the remaining guide checks or the first import blocker and its follow-up checks.

| Example | Inspect | Convert | Strict replay | Guide complete | Teardown | Evidence and remaining checks |
|---|---|---|---|---|---|---|
| `static-lab` | ✓ | ✓ | ✓ | ✓ 11/11 | ✓ | Dual-stack IP routes, probes, ordered traces, and link recovery. [Report](../../runs/iplab/run-apv0wpu3/report.md) |
| `ospf-lab` | ✓ | ✓ | ✓ | ✓ 15/15 | ✓ | Neighbor states, area databases, summaries, detour, and recovery. [Report](../../runs/iplab/run-ho6lhg5l/report.md) |
| `bgp-path-lab` | ✓ | ✓ | ✓ | ✓ 26/26 | ✓ | BGP RIB and kernel ECMP, both authored flows, fault, and recovery. The proof records the hash seed. [Report](../../runs/iplab/run-0m3j7s07/report.md) |
| `vlan-lab` | ✓ | ✓ | ✓ | ✓ 23/23 | ✓ | VLAN tags, MAC learning and flooding, RSTP BPDUs and recovery. [Report](../../runs/iplab/run-7ktulagh/report.md) |
| `static-lab-nat` | ✓ | ✓ | ✓ | ✓ 6/6 | ✓ | Local translations and a public `example.com` HTTPS request through the gateway. [Report](../../runs/iplab/run-k9lj_qqs/report.md) |
| `nat-lab` | ✓ | ✓ | ✓ | ✓ 21/21 | ✓ | Paired captures, conntrack tuple and expiry checks, and hairpin behavior. [Report](../../runs/iplab/run-ixfm1aco/report.md) |
| `bgp-lab` | ✓ | ✓ | ✓ | ✓ 12/12 | ✓ | OSPF and BGP share a lifecycle. LOCAL_PREF changes appear in forwarding and captured BGP UPDATEs. [Report](../../runs/iplab/run-i21l_zf1/report.md) |
| `bgp-dc-lab` | ✓ | ✓ | ✓ | ✓ 13/13 | ✓ | VRF reachability, isolation, and inactive next hop using the automatically selected FRR 10.5 profile. [Report](../../runs/iplab/run-_ekv4elr/report.md) |
| `bgp-ispixp-lab` | ✓ | ✓ | ✓ | ✓ 17/17 | ✓ | All four peer route maps match the pinned generator. Exact customer and alternate AS paths, policy, withdrawal and recovery passed. [Report](../../runs/iplab/run-1zncd5fn/report.md) |
| `bgp-isp-lab` | ✓ | ✓ | ✓ | ✓ 17/17 | ✓ | Provider policy, BFD, and observed BGP wire behavior. [Report](../../runs/iplab/run-wxeswf_k/report.md) |
| `dhcp-lab` | ✓ | ✓ | ✓ | 34/34 | ✓ | Both DHCP servers won, and the legitimate lease returned after cleanup. Direct and relayed leases, IPv6, captured exchanges, and lease timers passed. [Report](../../runs/iplab/run-s01ans9x/report.md) |
| `dns-lab` | ✓ | ✓ | ✓ | ✓ 42/42 | ✓ | Counter reset, edited-lab warning, secondary expiry after 599 seconds, refresh recovery, and exact `NOTAUTH` with ACL restoration. [Report](../../runs/iplab/run-tmirkw9q/report.md) |
| `dnssec-lab` | ✓ | ✓ | ✓ | ✓ 30/30 | ✓ | The live parent edit caused validation failure, and restoring the delegation recovered authenticated answers. Signed denial and rollover also passed. [Report](../../runs/iplab/run-u29guo5k/report.md) |
| `secure-bgp-lab` | ✓ | ✓ | ✓ | 13/30 | ✓ | The CA rejected an out-of-allocation request and published both maxLength changes. FRR applied deny-invalid rules and provider roles, and r4 displayed the Only-to-Customer attribute. Remaining rows include unauthorized-origin and route-leak exercises. [Report](../../runs/iplab/run-h1pjmben/report.md) |

## Shared compatibility and runtime

- [x] Match all 14 pinned catalog IDs to Canvas v3 definitions and guides.
- [x] Reject a changed or missing guide or a changed sequence of its procedure IDs.
- [x] Preserve authored node names and numbered link endpoints in all 14 converted definitions.
- [x] Warn on missing in-bailiwick DNS glue during preview and reject malformed zone names before launch. [CLI evidence](../../runs/iplab/swarm-evidence/dns-diagnostics/cli-results.log)
- [x] Build the research image with the default recipe. Reuse it for the NAT and VLAN replays.
- [x] Pass dual-stack static routing, OSPF convergence, and the implemented BGP path-selection checks.
- [x] Pass VLAN access and trunk forwarding, inter-VLAN routing, RSTP failover, and restored traffic.
- [x] Pass IPv4 PAT, port forwarding, static mappings, hairpin recovery, and routed IPv6 HTTP probes.
- [x] Verify teardown in individual replays, after OVS bridge removal, and after a failed assertion or interrupted active command. [Lifecycle evidence](../../runs/iplab/goal-final-cleanup.json)
- [x] Verify multi-protocol FRR, VRF route exchange, and provider policy.
- [x] Repeat the full catalog in a fresh evidence directory and verify teardown for all 14 labs.
- [ ] Verify the 23 outstanding DHCP and Secure BGP procedures. [Procedure list](../../runs/iplab/outstanding-procedures.md)
- [ ] Verify native IPLab archive import, including asset inventory and safe paths. This check is outside the 14-example count.
- [ ] Verify configuration save and reload, Canvas layouts, and Docker-image hosts with dedicated fixtures. These checks are outside the 14-example count.

## CLI and TUI

- [x] Launch `static-lab` by catalog ID with `just iplab-lab static-lab`.
- [x] Select one lab or run the full catalog with `just test-iplab`. Check that outstanding procedures produce a nonzero exit.
- [x] Compare node lookup, link endpoints, route output, ping, startup, invalid-input recovery, and shutdown across the four static-lab surfaces. The rootless run passed 28 checks. Rust catalog listing and one-command launch added two more checks. [UX evidence](../../runs/iplab/ux/run-gN8S2k2x/evidence/report.json)
- [x] Find and launch `static-lab` in the upstream classroom catalog and the Rust CLI. The IPLab search returned one result from 14 entries. It displayed the topology and guide, and cleared the lab after Stop. Rust ran all six setup steps and removed its launch container. [Catalog and launch evidence](../../runs/iplab/ux/catalog-static/README.md)
- [x] Repeat the paired workflows on OSPF and DNS. Both passed 30 live checks, covering the learned inter-area route and next hop, and authoritative and recursive DNS answers. [OSPF report](../../runs/iplab/ux/run-M1kbHHgK/evidence/report.json) · [DNS report](../../runs/iplab/ux/run-NvQ3EbYE/evidence/report.json)
- [x] Run paired CLI, TUI, and browser checks on 13 labs. The fresh matrix passed 390 checks. The 10 added labs check launch, node and link discovery, assigned interface addresses, error recovery, and stop. [Paired matrix](../../runs/iplab/ux/paired-coverage.json)
- [x] Verify Secure BGP catalog discovery in the IPLab web interface and Rust CLI, and inspect eight nodes and eight links in the Rust TUI using its saved defensive replay. This comparison is limited to catalog discovery and saved-run inspection. [Secure BGP evidence](../../runs/iplab/ux/secure-catalog.qqPe4oNZ/report.json)
- [x] Inspect and export a paired packet capture in Static Routing. The IPLab Web UI and Rust runner each captured one ICMP echo request and its matching reply on `h1-eth0`. Both exports were decoded independently and both sessions cleaned up. [Capture evidence](../../runs/iplab/ux/capture-static-paired/paired-capture.json)
- [x] Audit the Git-ignored screenshot archive. All 14 lab overviews and 297 procedure rows have indexed screenshots. Each of the 274 verified rows links to the original recorded evidence. [Archive](../../runs/iplab/screenshots-updated.zip) · [Coverage audit](../../runs/iplab/screenshot-coverage-audit.json)
- [ ] Verify lesson authoring, publishing, and per-group configuration copies if these workflows enter the compatibility scope.

## Rerun and update

```sh
just test-iplab
just test-iplab ospf-lab
just compare-iplab-ux
just compare-iplab-ux ospf-lab
just compare-iplab-ux dns-lab
```

Use the newest `runs/iplab/` report for each status change. Keep strict and assisted BGP results separate. Inspect the procedure's step output and cleanup inventory before checking it off. The full catalog passes when all 14 examples can convert and all applicable procedures and teardown checks pass.
