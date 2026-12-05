---
name: verify
description: Drive the Mininet Rust IPLab Canvas importer and rootless experiment-runner CLI to verify catalog compatibility, routing lessons, fault recovery, and teardown after changes.
---

# Verify Mininet-IPLab compatibility

Run from the repository root. The user surfaces here are `scripts/import_iplab.py inspect`, `convert`, and `experiment-runner`. The upstream web classroom, package exchange and interactive configuration saves are outside these CLI journeys. See the [feature index](features/README.md) and [compatibility map](../../../docs/research/IPLAB_COMPATIBILITY.md).

## Launch

Use Python 3.12+, Git, and a Linux user with working rootless Podman, user namespaces, veth and bridge support. The full matrix runs on Debian Bookworm with FRR and traceroute from the research image. No server, host sudo, credential, or port is needed. Keep an existing IPLab clone or create one. The driver reads the pinned commit through Git even if the clone has another branch checked out.

```sh
iplab=../mininet-iplab
# If the source clone is missing:
# git clone https://github.com/mininet-iplab/mininet-iplab.git "$iplab"
image=localhost/mininet-research:iplab-verify
podman build --build-arg SOURCE_REVISION="$(git rev-parse HEAD)" \
  -t "$image" -f example/Dockerfile .
verify=.agents/skills/verify/drive.py
mkdir -p runs
session=$(mktemp -d "$PWD/runs/iplab-verify.XXXXXX")
```

Rebuild after a runner or image change. Use a clean checkout to attribute an image to a commit. The driver records both the image ID and source checkout status. Each emulator instance runs in its own disposable container with networking disabled. The scenario and FRR inputs are mounted read-only.

## Doctor

```sh
"$verify" doctor --upstream "$iplab" --image "$image"
```

This checks rootless mode, resolves the pinned commit and image ID, checks traceroute and the FRR package, and validates the packaged OSPF scenario and a staticd configuration. A runner predating managed static routes fails this check. A successful doctor exits zero. It does not create an emulated network.

## Guide parity

Run `just test-iplab` for the strict procedure matrix or `just test-iplab ospf-lab`
for a single lesson. The default builds a source-matched image and derives the
FRR 10.5 image for `bgp-dc-lab` and the CA and validator image for `secure-bgp-lab`
when selected. The bundled RPKI image recipe requires Debian Bookworm on amd64.
Use `--image IMAGE` to supply a base runtime or `--lab-image LAB=IMAGE` to override
a specific lab. Explicit `--image` uses the supplied runtime for every lab that
lacks a `--lab-image` override.

Use `IPLAB_PUBLIC_HTTPS=1 just test-iplab static-lab-nat`
to verify the public `example.com` request through the emulated gateway.
This case uses a rootless Pasta network. All other replays keep networking
inside the lab container. A resolver-expiry replay takes about 13 minutes
because it waits for the guide's actual 120-second TTL and 600-second SOA expiry.
The unsigned DNS lab uses Knot on `auth1` to preserve the guide's transfer
denial response. Its secondary and resolver use BIND. The research image
provides `show_dns_stats [--reset]` for the node's DNS counters.

The matrix copies its importer and verification helpers once into the run's
`verifier/` directory and checks the pinned sources and ordered procedure IDs
for all 14 guides. It checks mapped
live outcomes, preserves strict and assisted BGP runs, and exits nonzero if
any applicable procedure lacks passing evidence. Read `runs/iplab/run-*/report.md`
and `report.json` for source locations and diagnostics.

Run `just proof-iplab` after changing the verdict logic. Lean models the
ordered guide records, teardown gate, and successful step events between a
matching start and a successful finish. The bounded check compares the model
with the Python gate. Run `just test-iplab` for live evidence.

For the paired Python–Rust performance and safety comparison, run
`just verify-benchmarks` to print the full case and property inventory.
Pass a manifest to audit collected evidence and run `just proof-benchmarks`
to check the verdict model and Python agreement. Follow the
[benchmark protocol](../../../docs/research/IPLAB_BENCHMARK_PLAN.md) for
paired trials, work and cleanup receipts, and safety observations.

## Drive

```sh
"$verify" all --upstream "$iplab" --image "$image" --evidence "$session/all"
```

Use `catalog` for the 14-definition CLI matrix without Podman. Use `static-lab`, `ospf-lab`, or `bgp-path-lab` to repeat one lesson in a **new** evidence directory. BGP runs the strict and compatibility-workaround modes in separate containers. Read both results. The [feature pages](features/README.md) list the input actions and the expected observations.

## Evidence

Open `report.json` inside the chosen directory. It identifies every inspected lab and distinguishes a successful conversion, an expected unsupported diagnostic, and a failed check. For each replay, inspect `plan/proof.json`, `command.json`, `runner.stdout`, `runner.stderr`, and `artifacts/live/{events.jsonl,steps,telemetry.jsonl}`. A failed runner or post-run assertion fails the overall run even if the other lessons pass. Compare route state in both FRR and the kernel around faults. A successful ping alone cannot establish path selection.

## Cleanup

Each replay checks for residual namespaces, veths, bridges, FRR processes and pathspaces **inside** its container after the runner exits. It saves those inventories under `artifacts/*.after`. Podman removes the container. The driver checks the unique name and removes its own instance if needed. After a host interruption, read the name from that replay's `command.json`, check it with `podman container exists`, and remove that exact instance if still present. Keep the evidence directory, including failed attempts.

## Helpers

`drive.py` is the executable entry point. Run `.agents/skills/verify/drive.py --help` for its arguments. It calls the repository's lesson-specific proof generators and checks their outputs through the public runner. Each invocation needs its own evidence directory.
