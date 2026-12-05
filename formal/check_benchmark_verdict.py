"""Check the production benchmark gates against executable Lean definitions."""

from itertools import product
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from benchmark_verdict import case_evidence_complete, metric_verdict, paired_evidence_complete, property_evidence_complete


FLAGS = (False, True)


def lean_list(items):
    return "[" + ", ".join(items) + "]"


def lean_bool(value):
    return "true" if value else "false"


def lean_row(*items):
    return "(" + ", ".join(items) + ")"


def lean_flags(*flags):
    return " ".join(map(lean_bool, flags))


def pair_cases():
    for length in range(7):
        for starts in product(FLAGS, repeat=length):
            yield from (([(start, True, True) for start in starts], *gates)
                        for gates in product(FLAGS, repeat=2))
    for first, index, unusable in product(FLAGS, range(5), (1, 2)):
        rows = [(first == (i % 2 == 0), True, True) for i in range(5)]
        row = list(rows[index])
        row[unusable] = False
        rows[index] = tuple(row)
        yield rows, True, True


def metric_cases():
    samples = (
        [], [1] * 4, [1] * 5, [2] * 5, [3] * 5,
        [1, 2, 3, 4, 5], [6, 5, 7, 8, 9], [7, 8, 9, 10, 6], [2] * 6,
    )
    yield from product(samples, samples, FLAGS, FLAGS, FLAGS)


def property_cases():
    ids = ("one", "two")
    rows = tuple(product(ids, FLAGS, FLAGS))
    expected = [items for size in range(3) for items in product(ids, repeat=size)]
    observed = [items for size in range(3) for items in product(rows, repeat=size)]
    yield from product(expected, observed)


def evaluate(expressions):
    source = ["import MnrProofs.BenchmarkVerdict", "open MnrProofs"]
    for index in range(0, len(expressions), 32):
        terms = lean_list(expressions[index:index + 32])
        source.append(f'#eval String.intercalate "|" {terms}')
    with tempfile.TemporaryDirectory(prefix="mnr-benchmark-lean-") as temp_dir:
        model = Path(temp_dir) / "BenchmarkCases.lean"
        model.write_text("\n".join(source) + "\n")
        result = subprocess.run(
            ["lake", "env", "lean", str(model)],
            cwd=ROOT / "formal/lean",
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
    if result.returncode:
        raise ValueError(f"Lean benchmark evaluation failed:\n{result.stdout}")
    verdicts = [
        token
        for line in result.stdout.splitlines()
        if line.startswith('"')
        for token in json.loads(line).split("|")
    ]
    if len(verdicts) != len(expressions):
        raise ValueError(f"Lean returned {len(verdicts)} of {len(expressions)} verdicts:\n{result.stdout}")
    return verdicts


def pair_result(case):
    pairs, conditions, warmups = case
    rows = lean_list(lean_row(*map(lean_bool, pair)) for pair in pairs)
    term = f'toString (pairedEvidenceComplete {rows} {lean_flags(conditions, warmups)})'
    verdict = paired_evidence_complete(pairs, conditions_match=conditions, warmups_verified=warmups)
    return term, lean_bool(verdict)


def metric_result(case):
    rust, python, eligible, profile, lower = case
    inputs = " ".join(lean_list(map(str, values)) for values in (rust, python))
    term = f'(metricVerdict {inputs} {lean_flags(eligible, profile, lower)}).label'
    verdict = metric_verdict(rust, python, eligible=eligible, profile_verified=profile,
                             lower_is_better=lower)
    return term, verdict


def property_result(case):
    expected, rows = case
    ids = lean_list(map(json.dumps, expected))
    observed = lean_list(lean_row(json.dumps(identifier), lean_bool(rust), lean_bool(python))
                         for identifier, rust, python in rows)
    term = f'toString (propertyEvidenceComplete {ids} {observed})'
    verdict = property_evidence_complete(expected, rows)
    return term, lean_bool(verdict)


def complete_cases():
    verdicts = ("inconclusive", "rangesOverlap", "rustBetter", "pythonBetter")
    for length in range(3):
        yield from product(FLAGS, FLAGS, product(verdicts, repeat=length))


def complete_result(case):
    eligible, safety, verdicts = case
    labels = {"inconclusive": "inconclusive", "rangesOverlap": "ranges-overlap",
              "rustBetter": "rust-better", "pythonBetter": "python-better"}
    values = lean_list(f".{verdict}" for verdict in verdicts)
    term = f'toString (caseEvidenceComplete {lean_flags(eligible, safety)} {values})'
    return term, lean_bool(case_evidence_complete(eligible, safety, map(labels.get, verdicts)))


def check_python_only():
    # Python input types that Lean rejects at elaboration must fail the runtime gates.
    pairs = [(index % 2 == 0, True, True) for index in range(5)]
    for column in range(3):
        invalid = pairs.copy()
        row = list(invalid[0])
        row[column] = 1
        invalid[0] = tuple(row)
        if paired_evidence_complete(invalid, conditions_match=True, warmups_verified=True):
            raise ValueError(f"Python pair gate accepted a non-Boolean field: {invalid}")

    for value in (True, -1, 1.0):
        for rust, python in (([value] * 5, [2] * 5), ([2] * 5, [value] * 5)):
            if metric_verdict(rust, python, eligible=True, profile_verified=True,
                              lower_is_better=True) != "inconclusive":
                raise ValueError(f"Python metric gate accepted invalid samples: {rust}, {python}")

    if property_evidence_complete(["one"], [("one", 1, True)]):
        raise ValueError("Python property gate accepted a non-Boolean evidence flag")

    print("Python benchmark gates reject values outside the Lean types.")


def main():
    suites = (
        ("Paired evidence", pair_cases, pair_result),
        ("Metric verdict", metric_cases, metric_result),
        ("Property evidence", property_cases, property_result),
        ("Complete case", complete_cases, complete_result),
    )
    checks = [(name, [(case, *result(case)) for case in cases()]) for name, cases, result in suites]
    verdicts = iter(evaluate([term for _, suite in checks for _, term, _ in suite]))
    for name, suite in checks:
        for case, _, python in suite:
            lean = next(verdicts)
            if lean != python:
                raise ValueError(f"{name} disagrees for {case}: Lean={lean}, Python={python}")
        print(f"{name} agrees with Lean on {len(suite)} cases.")
    check_python_only()


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        print(error)
        sys.exit(1)
