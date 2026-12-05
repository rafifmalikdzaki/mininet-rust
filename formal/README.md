# Formal proofs for the pure topology model

This directory contains a proof-carrying specification pilot for the pure
topology layer. It is not linked into `mnr`; the shipped implementation remains
Rust. The proofs cover the abstract model, not the Rust compiler, `std`, netlink,
OVS, FRR, or the Rust translation.

## What is checked

- `formal/lean/MnrProofs/EdgeKey.lean`: the automatic edge key is
  `max(0, existing int keys) + 1`, so it is positive and fresh. This includes the
  negative-key regression (`-1 -> 1`) that the old Rust code returned as `0`.
- `formal/lean/MnrProofs/Ports.lean`: the automatic port scan returns the first
  free port at or above its starting point. A self-link reservation counts as
  occupied. Reciprocal bindings are preserved in the insert-only model.
- `formal/lean/MnrProofs/Graph.lean`: undirected edge lookup is symmetric,
  including self-loops.
- `formal/bend/*.bend`: an executable sign-magnitude edge-key model with Bend
  checks for the negative-key case, positivity, and rejection of zero.

The Rust fixes are in `crates/topo/src/graph.rs` and
`crates/topo/src/topo.rs`; the Rust regression tests are the executable bridge
between these models and the shipped code.

## Boundary and deliberate divergences

- `add_port` preserves explicitly requested ports, including a reused port.
  The insert-only reciprocal model applies to Rust when the chosen endpoints
  use available port slots. The research runner rejects duplicate assignments
  and validates interface names using the ports in the topology plan.
- Automatic ports advance past occupied explicit ports. This intentionally stops
  copying the legacy Python overwrite collision; ordinary dense numbering is
  unchanged.
- Lean uses unbounded `Int`. When `max + 1` exceeds Rust's `i64` edge-key range,
  Rust uses the smallest unused positive key. A Rust regression test covers
  this fallback.

## Prerequisites

```sh
elan toolchain install leanprover/lean4:v4.34.0
curl -fsSL https://bend-lang.com/install.sh -o /tmp/install-bend.sh
sh /tmp/install-bend.sh
```

Bend 2.0.40's `--verdict` mode requires Lean 4.34.0 exactly. The proof script
therefore invokes Bend with that elan toolchain first on `PATH`; it does not use
the ambient Lean toolchain.

## Run

```sh
just proof
```

Use `just proof-topology` to run the proofs and the bounded Rust port-allocation
check together. The [topology-ports skill](../.agents/skills/topology-ports/SKILL.md)
maps the claims to code and describes the regression check.

Equivalent commands:

```sh
(cd formal/lean && lake build)
PATH="$HOME/.elan/toolchains/leanprover--lean4---v4.34.0/bin:$HOME/.bend/bin:$PATH" \
  BEND_NO_TELEMETRY=1 bend --verdict formal/bend/PROOF.bend
```

The proof gate is optional; `just check` and `just test` do not require Lean or
Bend.
