#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
LEAN_BIN="$HOME/.elan/toolchains/leanprover--lean4---v4.34.0/bin"
BEND_BIN="$HOME/.bend/bin"

test -x "$LEAN_BIN/lean" || {
  echo "Lean 4.34.0 missing: elan toolchain install leanprover/lean4:v4.34.0" >&2
  exit 1
}
test -x "$BEND_BIN/bend" || {
  echo "Bend missing: curl -fsSL https://bend-lang.com/install.sh | sh" >&2
  exit 1
}

cd "$ROOT/formal/lean"
"$LEAN_BIN/lake" build

cd "$ROOT"
PATH="$LEAN_BIN:$BEND_BIN:$PATH" BEND_NO_TELEMETRY=1 \
  bend --verdict formal/bend/PROOF.bend
