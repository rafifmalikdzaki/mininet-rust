#!/usr/bin/env python3
"""Inventory benchmark obligations and audit a collected evidence manifest."""

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import statistics
import sys

from benchmark_verdict import case_evidence_complete, metric_verdict, paired_evidence_complete, property_evidence_complete
from iplab_guides import UPSTREAM_REVISION


ROOT = Path(__file__).resolve().parents[1]
SIDES = ("rust", "python")
STAGES = ("launch", "ready", "action", "outcome", "stop_requested", "cleaned")
REQUIRED = ("ready_ns", "outcome_ns", "teardown_ns", "wall_ns", "cpu_ns", "peak_rss_bytes")
OPTIONAL = ("packet_loss_ppm", "rtt_ns", "throughput_bps")
CONTROLS = ("host", "kernel", "cpu_allowance", "container_settings", "topology", "switch_datapath",
            "timers", "capture_options", "telemetry_options", "service_versions", "cache_state", "workload",
            "resource_scope")
SAFETY = ("privileges", "capabilities", "mounts", "host_network", "cleanup_normal", "cleanup_failure",
          "cleanup_interrupt", "input_rejection", "capture_bounds", "log_bounds", "ffi_subprocess_review")
CONDITIONAL = {"capture_bounds", "log_bounds"}
SCOPES = {"dhcp-lab": "authorized-dhcp", "secure-bgp-lab": "defensive-rpki"}


@dataclass(frozen=True)
class Sample:
    usable: bool
    metrics: dict[str, int]
    failures: int
    retries: int
    interval: tuple[int, int] | None
    artifact: Path


def inventory():
    plan = (ROOT / "docs/research/IPLAB_BENCHMARK_PLAN.md").read_text()
    _, _, workloads = plan.partition("\n## Lesson workloads\n")
    lesson_section, _, _ = workloads.partition("\n## ")
    lessons = re.findall(r"^\| `([\w-]+)` \| ([^|\n]+) \|$", lesson_section, re.M)
    catalog = [line.split()[1] for line in (ROOT / "scripts/iplab_guide_hashes.txt").read_text().splitlines()]
    if len(lessons) != len(catalog) or {name for name, _ in lessons} != set(catalog):
        raise ValueError("benchmark plan must cover each locked IPLab lesson exactly once")
    script = (ROOT / "scripts/bench_scenarios.sh").read_text()
    ladder = re.search(r'^BENCH_TOPOS=\$\{BENCH_TOPOS:-"([^"\n]+)"\}$', script, re.M)
    if not ladder:
        raise ValueError("could not read the default Python–Rust topology ladder")
    topologies = ladder[1].split()
    if len(topologies) != len(set(topologies)):
        raise ValueError("benchmark topology ladder has duplicate entries")
    cases = {f"mininet/{name}": {"baseline": "python-mininet", "scope": "standard",
                                "outcome": "Verified pingall on the authored topology"}
             for name in topologies}
    cases.update({f"iplab/{name}": {"baseline": "python-iplab", "pin": UPSTREAM_REVISION,
                                   "scope": SCOPES.get(name, "standard"), "outcome": outcome.strip()}
                  for name, outcome in lessons})
    return {"schema_version": 1, "cases": cases, "required_metrics": REQUIRED, "optional_metrics": OPTIONAL,
            "matched_controls": CONTROLS, "safety_properties": SAFETY}


def object_fields(value, *, required=(), optional=()):
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    missing = set(required) - value.keys()
    extra = value.keys() - set(required) - set(optional)
    if missing or extra:
        raise ValueError(f"missing fields {sorted(missing)}; unexpected fields {sorted(extra)}")
    return value


def text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected nonempty text")
    return value


def count(value):
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError("expected a nonnegative signed 64-bit integer")
    return value


def receipt(record, directory):
    object_fields(record, required=("path", "sha256"))
    relative = Path(text(record["path"]))
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("evidence paths must be relative to the manifest directory")
    path = (directory / relative).resolve()
    if not path.is_relative_to(directory) or not path.is_file() or not path.stat().st_size:
        raise ValueError(f"missing, empty, or out-of-directory evidence file: {relative}")
    with path.open("rb") as opened:
        actual = hashlib.file_digest(opened, "sha256").hexdigest()
    if actual != record["sha256"]:
        raise ValueError(f"evidence hash mismatch: {relative}")
    return path


def measured_sample(reference, identifier, side, directory):
    artifact = receipt(reference, directory)
    sample = json.loads(artifact.read_text(), object_pairs_hook=unique_object)
    object_fields(sample, required=("case", "side", "status", "work_verified", "cleanup_verified", "failures", "retries",
                                    "evidence"),
                  optional=("stages_ns", "cpu_ns", "peak_rss_bytes", "observations"))
    if (sample["case"], sample["side"]) != (identifier, side):
        raise ValueError("sample receipt does not match its benchmark case and implementation")
    if sample["status"] not in ("passed", "failed", "interrupted"):
        raise ValueError("invalid attempt status")
    if any(type(sample[key]) is not bool for key in ("work_verified", "cleanup_verified")):
        raise ValueError("verification flags must be booleans")
    failures, retries = count(sample["failures"]), count(sample["retries"])
    if receipt(sample["evidence"], directory) == artifact:
        raise ValueError("a sample receipt must link a separate runtime artifact")
    metrics = {}
    interval = None
    if sample["status"] == "passed":
        stages = object_fields(sample.get("stages_ns"), required=STAGES)
        launch, ready, action, outcome, stop, cleaned = [count(stages[key]) for key in STAGES]
        if not launch <= ready <= action <= outcome <= stop <= cleaned or launch == cleaned:
            raise ValueError("timing stages must be ordered and cover a positive wall interval")
        metrics = {"ready_ns": ready - launch, "outcome_ns": outcome - action, "teardown_ns": cleaned - stop,
                   "wall_ns": cleaned - launch, "cpu_ns": count(sample.get("cpu_ns")),
                   "peak_rss_bytes": count(sample.get("peak_rss_bytes"))}
        if not metrics["peak_rss_bytes"]:
            raise ValueError("a completed attempt requires a positive peak RSS")
        interval = (launch, cleaned)
    for key, value in object_fields(sample.get("observations", {}), optional=OPTIONAL).items():
        metrics[key] = count(value)
    if metrics.get("packet_loss_ppm", 0) > 1_000_000:
        raise ValueError("packet loss exceeds one million parts per million")
    usable = (sample["status"] == "passed" and sample["work_verified"] and sample["cleanup_verified"] and failures == 0)
    return Sample(usable, metrics, failures, retries, interval, artifact)


def sequence_verified(warmups, measured):
    if not all(sample.interval for sample in (*warmups, *measured)) or not measured:
        return False
    warm = sorted(sample.interval for sample in warmups)
    intervals = warm + [sample.interval for sample in measured]
    return all(previous[1] <= following[0] for previous, following in zip(intervals, intervals[1:]))


def audit_case(identifier, case, plan, directory):
    object_fields(case, required=("baseline", "scope", "sides", "pairs", "safety"), optional=("profiles",))
    if (case["baseline"], case["scope"]) != (plan["baseline"], plan["scope"]):
        raise ValueError("evidence baseline and workload scope must match the plan")
    sides = object_fields(case["sides"], required=SIDES)
    warmups = []
    for name, side in sides.items():
        object_fields(side, required=("revision", "artifact_id", "command", "tool_versions", "controls",
                                     "controls_evidence", "warmup"))
        text(side["revision"])
        text(side["artifact_id"])
        if name == "python" and "pin" in plan and side["revision"] != plan["pin"]:
            raise ValueError("Python lesson baseline does not match the pinned IPLab revision")
        if not isinstance(side["command"], list) or not side["command"]:
            raise ValueError("record the actual command as an argument list")
        for arg in side["command"]:
            text(arg)
        if not isinstance(side["tool_versions"], dict) or not side["tool_versions"]:
            raise ValueError("record runtime tool versions")
        for key, version in side["tool_versions"].items():
            text(key)
            text(version)
        for value in object_fields(side["controls"], required=CONTROLS).values():
            text(value)
        receipt(side["controls_evidence"], directory)
        warmups.append(measured_sample(side["warmup"], identifier, name, directory))
    warmups_verified = all(sample.usable for sample in warmups)
    mismatches = [key for key in CONTROLS if sides["rust"]["controls"][key] != sides["python"]["controls"][key]]

    pairs = []
    ordered_samples = []
    samples = {side: [] for side in SIDES}
    if not isinstance(case["pairs"], list):
        raise ValueError("paired trials must be an ordered list")
    for pair in case["pairs"]:
        object_fields(pair, required=("first", *SIDES))
        if pair["first"] not in SIDES:
            raise ValueError("first must name the implementation run first in the pair")
        rust, python = (measured_sample(pair[name], identifier, name, directory) for name in SIDES)
        samples["rust"].append(rust)
        samples["python"].append(python)
        rust_first = pair["first"] == "rust"
        pairs.append((rust_first, rust.usable, python.usable))
        ordered_samples.extend((rust, python) if rust_first else (python, rust))
    distinct_receipts = len({sample.artifact for sample in (*warmups, *ordered_samples)}) == len(warmups) + len(ordered_samples)
    ordered = sequence_verified(warmups, ordered_samples)
    eligible = paired_evidence_complete(pairs, conditions_match=not mismatches and distinct_receipts and ordered,
                                        warmups_verified=warmups_verified)
    profiles = object_fields(case.get("profiles", {}), optional=(*REQUIRED, *OPTIONAL))
    for profile in profiles.values():
        object_fields(profile, required=("limiter", "evidence"))
        text(profile["limiter"])
        receipt(profile["evidence"], directory)
    metrics = {}
    for key in (*REQUIRED, *OPTIONAL):
        arrays = [[sample.metrics[key] for sample in samples[side] if sample.usable and key in sample.metrics]
                  for side in SIDES]
        if key in OPTIONAL and not any(arrays):
            continue
        verdict = metric_verdict(*arrays, eligible=eligible and all(len(a) == len(pairs) for a in arrays),
                                 profile_verified=key in profiles, lower_is_better=key != "throughput_bps")
        metrics[key] = {"verdict": verdict, **{side: describe(values) for side, values in zip(SIDES, arrays)}}
        if key in profiles:
            metrics[key]["profile"] = profiles[key]

    safety = object_fields(case["safety"], optional=SAFETY)
    findings = {}
    evidence_rows = []
    for key in SAFETY:
        reports = object_fields(safety.get(key, {}), optional=SIDES)
        results = {}
        substantive = []
        for side in SIDES:
            if side not in reports:
                results[side] = "missing"
                substantive.append(False)
                continue
            row = object_fields(reports[side], required=("finding", "detail", "evidence"))
            text(row["detail"])
            receipt(row["evidence"], directory)
            finding = row["finding"]
            if finding not in ("pass", "fail", "unavailable", "not_applicable"):
                raise ValueError(f"invalid finding for safety property {key}")
            if finding == "not_applicable" and key not in CONDITIONAL:
                raise ValueError(f"safety property {key} requires a finding on both implementations")
            results[side] = row
            substantive.append(finding != "unavailable")
        findings[key] = results
        evidence_rows.append((key, *substantive))
    safety_complete = property_evidence_complete(list(SAFETY), evidence_rows)
    complete = case_evidence_complete(eligible, safety_complete, [row["verdict"] for row in metrics.values()])
    return {"pair_count": len(pairs), "performance_eligible": eligible, "warmups_verified": warmups_verified,
            "recorded_order_verified": ordered, "distinct_sample_receipts": distinct_receipts,
            "control_mismatches": mismatches, "safety_complete": safety_complete, "safety": findings,
            "metrics": metrics, "optional_metrics_unmeasured": [key for key in OPTIONAL if key not in metrics],
            "samples": {side: {"usable": sum(sample.usable for sample in values), "attempted": len(values),
                               "failures": sum(sample.failures for sample in values),
                               "retries": sum(sample.retries for sample in values)}
                        for side, values in samples.items()},
            "complete": complete}


def describe(values):
    if not values:
        return {"count": 0}
    return {"count": len(values), "median": statistics.median(values), "min": min(values), "max": max(values)}


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key in the evidence manifest")
    return result


def audit(path):
    plan = inventory()
    data = json.loads(path.read_text(), object_pairs_hook=unique_object)
    object_fields(data, required=("schema_version", "cases"))
    if type(data["schema_version"]) is not int or data["schema_version"] != plan["schema_version"]:
        raise ValueError("unsupported evidence schema version")
    submitted = object_fields(data["cases"], optional=plan["cases"])
    cases = {}
    for identifier, spec in plan["cases"].items():
        if identifier not in submitted:
            cases[identifier] = {"status": "missing", "complete": False}
            continue
        try:
            cases[identifier] = audit_case(identifier, submitted[identifier], spec, path.parent.resolve())
        except (OSError, ValueError) as error:
            cases[identifier] = {"status": "invalid", "reason": str(error), "complete": False}
    return {"cases": cases, "complete": all(row["complete"] for row in cases.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, nargs="?", help="benchmark evidence manifest to audit")
    args = parser.parse_args()
    try:
        report = audit(args.evidence) if args.evidence else inventory()
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return int(args.evidence is not None and not report["complete"])


if __name__ == "__main__":
    sys.exit(main())
