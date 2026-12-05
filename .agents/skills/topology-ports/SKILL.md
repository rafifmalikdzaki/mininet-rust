---
name: topology-ports
description: Formally verify Mininet Rust automatic port allocation and check Rust conformance when changing Topo link planning, PortMap, or self-link numbering.
---

# Verify topology port allocation

An automatic endpoint takes the first free port from `len(ports[node]) + base`, where the host base is zero and the switch base is one. On a self-link, the other endpoint's port is reserved. Filling the wrong slot can overwrite a binding or change the Linux interface name used by a scenario.

## Run the gate

From the repository root, run `just proof-topology`. It checks the Lean model, the existing Bend edge-key gate, and a bounded test through Rust's public `Topo::add_port`. It needs the workspace Rust toolchain, Lean 4.34.0 under elan, and Bend 2.0.40. Check the installed Bend version with `~/.bend/bin/bend version`. The installation paths and proof commands are in [formal/README.md](../../../formal/README.md).

Expect `ALL PROOFS CHECK` and a passing `automatic_endpoints_use_first_free_ports_and_preserve_bindings` test. No Linux namespaces, simulator, or network access are needed with the toolchains and Cargo dependencies installed.

## Coverage and limits

| Verified property | Implementation | Check |
|---|---|---|
| The scan returns a free port at or above the start. Every lower candidate at or above the start is occupied. | `Topo::next_free_port` in [topo.rs](../../../crates/topo/src/topo.rs) | Lean `nextFree_first` for any finite occupancy list and natural-number start. A reservation is an additional occupied slot. |
| A self-link keeps an explicitly requested endpoint and allocates a distinct automatic endpoint. Installing two free endpoints preserves the previous bindings. | `Topo::add_port`, `Ports::insert`, and `PortMap::insert` in [topo.rs](../../../crates/topo/src/topo.rs) | Lean `nextFree_reserved` and `addPort_reciprocal` in the [insert-only model](../../../formal/lean/MnrProofs/Ports.lean), with a [generated Rust check](../../../crates/topo/tests/port_model.rs) exercising the combined operation. |

Lean uses unbounded natural port numbers and represents the port table as an insert-only list. Its reciprocity theorem assumes the old table is reciprocal. The Rust test covers 256 sparse occupancy masks over eight signed slots, including `i64::MAX`. It pairs each mask with a deterministic second mask and enumerates host and switch roles, distinct nodes and self-links, and five choices per endpoint. Explicit requests that reuse an occupied slot or both choose the same slot on a self-link are outside the insert-only contract. The proof does not cover all Rust inputs, machine arithmetic, explicit overwrites, graph construction, or Linux interface creation.

## Diagnose and maintain

A Lean error identifies a model or proof mismatch. Check the scan branch and theorem statement before changing either. A Rust assertion prints the occupied ports, endpoint requests, and actual versus expected pair. Reproduce that case with `Topo::add_port` and compare the actual bindings. Keep the failing case when it represents a real defect.

To check that the gate detects regressions, use a disposable checkout with the current skill, proof, and Rust test. Make one change at a time and run `just proof-topology`.

- In `Topo::next_free_port`, add one to the starting port. Rust should report a skipped free port.
- In `Topo::add_port`, pass `None` instead of `dport.filter(|_| src == dst)` for the source reservation. Rust should report an automatic source taking an explicitly reserved port.
- Remove the second `self.ports.insert` in `Topo::add_port`. Rust should report the missing reverse binding.

Lean and Bend should still pass in each case because their models are unchanged. Restore the source after each case and confirm the complete gate passes again.

The model was checked against runtime commit `17abbd90d156040fc60c55e738b048a98c5087da`. Compare changes since that commit in `crates/topo/src/topo.rs` before trusting a changed allocator. Move the sync commit forward only after checking the mapping, rerunning the gate, and confirming that the intended property still fails on a broken variant. Use `/maintain-formal-verification-skill` for a coverage update.
