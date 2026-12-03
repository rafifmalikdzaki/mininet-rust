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
