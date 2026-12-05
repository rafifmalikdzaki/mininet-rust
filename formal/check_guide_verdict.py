"""Compare the production Python guide gate with the executable Lean model."""

import itertools
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from iplab_verdict import guide_complete, replay_events_complete


def small_lists(elements, max_len=2):
    return [list(row) for length in range(max_len + 1) for row in itertools.product(elements, repeat=length)]


def lean_list(values):
    return "[" + ", ".join(values) + "]"


def lean_bool(value):
    return "true" if value else "false"


def evaluate(expressions):
    # Small batches keep Lean's evaluator and pretty-printer within their defaults.
    source = ["import MnrProofs.GuideVerdict", "open MnrProofs"]
    for n in range(0, len(expressions), 64):
        terms = lean_list(expressions[n:n + 64])
        source.append(f'#eval String.ofList ({terms}.map fun v => if v then \'1\' else \'0\')')
    with tempfile.TemporaryDirectory(prefix="iplab-lean-gate-") as tmp:
        model = Path(tmp) / "GuideCases.lean"
        model.write_text("\n".join(source) + "\n")
        result = subprocess.run(["lake", "env", "lean", model], cwd=ROOT / "formal/lean",
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=True)
    verdicts = "".join(json.loads(line) for line in result.stdout.splitlines() if line.startswith('"'))
    if len(verdicts) != len(expressions):
        raise ValueError("Lean returned the wrong number of verdicts")
    return verdicts


def main():
    identifiers = ["one", "two"]
    statuses = ["VERIFIED", "NOT VERIFIED", "INCONCLUSIVE"]
    flags = (False, True)
    recorded = small_lists(list(itertools.product(identifiers, statuses)))
    cases = list(itertools.product(small_lists(identifiers), recorded, flags, flags))
    expressions = []
    for expected, observed, strict, clean in cases:
        ids = lean_list(map(json.dumps, expected))
        rows = lean_list(f"({json.dumps(identifier)}, {lean_bool(verdict == 'VERIFIED')})"
                         for identifier, verdict in observed)
        expressions.append(f"guideVerdict {ids} {rows} {lean_bool(strict)} {lean_bool(clean)}")

    events = list(itertools.product(range(4), small_lists(range(3), max_len=3), flags, flags))
    for expected, indices, start, finish in events:
        inputs = lean_list(map(str, indices))
        expressions.append(f"replayEvents {expected} {inputs} {lean_bool(start)} {lean_bool(finish)}")

    verdicts = evaluate(expressions)
    for (expected, observed, strict, clean), token in zip(cases, verdicts[:len(cases)], strict=True):
        actual = guide_complete(expected, observed, strict_passed=strict, teardown_verified=clean)
        if actual != (token == "1"):
            raise ValueError(f"gate disagrees for {expected=}, {observed=}, {strict=}, {clean=}")
    print(f"Guide gate agrees with Lean on {len(cases)} cases.")
    for (expected, indices, start, finish), token in zip(events, verdicts[len(cases):], strict=True):
        actual = replay_events_complete(expected, indices, correct_start=start, successful_finish=finish)
        if actual != (token == "1"):
            raise ValueError(f"replay gate disagrees for {expected=}, {indices=}, {start=}, {finish=}")
    print(f"Replay lifecycle gate agrees with Lean on {len(events)} cases.")


if __name__ == "__main__":
    main()
