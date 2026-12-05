"""Exercise the benchmark evidence gate without running networking workloads."""

from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from verify_benchmarks import CONTROLS, REQUIRED, SAFETY, SIDES, STAGES, audit, inventory


class BenchmarkEvidenceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.manifest = self.directory / "manifest.json"
        self.plan = inventory()["cases"]
        self.lab = "iplab/static-lab"
        self.artifacts = 0

    def artifact(self, content):
        self.artifacts += 1
        path = self.directory / f"artifact-{self.artifacts}"
        path.write_text(json.dumps(content))
        return {"path": path.name, "sha256": sha256(path.read_bytes()).hexdigest()}

    def sample(self, case, side, offset):
        spacing = 2 if side == "rust" else 4
        return self.artifact({
            "case": case, "side": side, "status": "passed", "work_verified": True,
            "cleanup_verified": True, "failures": 0, "retries": 0,
            "evidence": self.artifact({"probe": "synthetic runtime evidence"}),
            "stages_ns": {key: offset + i * spacing for i, key in enumerate(STAGES)},
            "cpu_ns": spacing, "peak_rss_bytes": spacing,
        })

    def case(self, identifier):
        spec = self.plan[identifier]
        controls = dict.fromkeys(CONTROLS, "matched synthetic setting")
        sides = {side: {
            "revision": spec.get("pin", "python-source") if side == "python" else "rust-source",
            "artifact_id": f"{side}-fixture", "command": [f"{side}-fixture"],
            "tool_versions": {"probe": "1.0"}, "controls": controls.copy(),
            "controls_evidence": self.artifact({"controls": controls}),
            "warmup": self.sample(identifier, side, i * 100),
        } for i, side in enumerate(SIDES)}
        pairs = []
        for i in range(5):
            first, second = SIDES if i % 2 == 0 else SIDES[::-1]
            start = (i + 1) * 200
            pairs.append({"first": first, first: self.sample(identifier, first, start),
                          second: self.sample(identifier, second, start + 100)})
        safety = {key: {side: {"finding": "pass", "detail": "synthetic check",
                               "evidence": self.artifact({"property": key, "side": side})}
                        for side in SIDES} for key in SAFETY}
        profiles = {key: {"limiter": "synthetic phase", "evidence": self.artifact({"metric": key})}
                    for key in REQUIRED}
        return {"scope": spec["scope"], "baseline": spec["baseline"], "sides": sides,
                "pairs": pairs, "safety": safety, "profiles": profiles}

    def report(self, cases):
        self.manifest.write_text(json.dumps({"schema_version": 1, "cases": cases}))
        return audit(self.manifest)

    def row(self, case):
        return self.report({self.lab: case})["cases"][self.lab]

    def change_sample(self, pair, side, **changes):
        sample = json.loads((self.directory / pair[side]["path"]).read_text())
        pair[side] = self.artifact({**sample, **changes})

    def test_full_catalog_requires_all_14_lessons_and_6_topologies(self):
        self.assertEqual(sum(key.startswith("iplab/") for key in self.plan), 14)
        self.assertEqual(sum(key.startswith("mininet/") for key in self.plan), 6)
        self.assertEqual(self.plan["iplab/dhcp-lab"]["scope"], "authorized-dhcp")
        self.assertEqual(self.plan["iplab/secure-bgp-lab"]["scope"], "defensive-rpki")
        cases = {identifier: self.case(identifier) for identifier in self.plan}
        report = self.report(cases)
        self.assertTrue(report["complete"], report["cases"])
        del cases[self.lab]
        report = self.report(cases)
        self.assertFalse(report["complete"])
        self.assertEqual(report["cases"][self.lab]["status"], "missing")

    def test_direction_requires_profile_and_uses_action_timestamp(self):
        case = self.case(self.lab)
        row = self.row(case)
        self.assertEqual(row["metrics"]["outcome_ns"]["rust"]["median"], 2)
        self.assertEqual(row["metrics"]["outcome_ns"]["verdict"], "rust-better")
        del case["profiles"]["outcome_ns"]
        row = self.row(case)
        self.assertTrue(row["performance_eligible"])
        self.assertEqual(row["metrics"]["outcome_ns"]["verdict"], "inconclusive")
        self.assertIn("throughput_bps", row["optional_metrics_unmeasured"])
        self.assertFalse(row["complete"])

    def test_optional_metric_requires_both_sides_and_all_pairs(self):
        case = self.case(self.lab)
        self.change_sample(case["pairs"][0], "rust", observations={"throughput_bps": 10})
        row = self.row(case)
        self.assertEqual(row["metrics"]["throughput_bps"]["verdict"], "inconclusive")
        self.assertFalse(row["complete"])

    def test_mismatches_failed_work_and_misordered_trials_block_measurement(self):
        for mutation in ("settings", "work", "cleanup", "order", "duplicate", "warmup"):
            with self.subTest(mutation=mutation):
                case = self.case(self.lab)
                if mutation == "settings":
                    case["sides"]["python"]["controls"]["workload"] = "different fixture"
                elif mutation == "work":
                    self.change_sample(case["pairs"][0], "rust", work_verified=False)
                elif mutation == "cleanup":
                    self.change_sample(case["pairs"][0], "rust", cleanup_verified=False)
                elif mutation == "order":
                    case["pairs"][0]["first"] = "python"
                elif mutation == "duplicate":
                    case["pairs"][0]["rust"] = case["sides"]["rust"]["warmup"]
                elif mutation == "warmup":
                    self.change_sample(case["sides"]["rust"], "warmup", cleanup_verified=False)
                row = self.row(case)
                self.assertFalse(row["performance_eligible"])
                self.assertFalse(row["complete"])

    def test_safety_failure_is_recorded_and_missing_observation_remains_open(self):
        case = self.case(self.lab)
        case["safety"]["mounts"]["python"]["finding"] = "fail"
        row = self.row(case)
        self.assertTrue(row["complete"])
        self.assertEqual(row["safety"]["mounts"]["python"]["finding"], "fail")
        case["safety"]["mounts"]["python"]["finding"] = "unavailable"
        self.assertFalse(self.row(case)["safety_complete"])
        del case["safety"]["mounts"]["python"]
        self.assertFalse(self.row(case)["safety_complete"])

    def test_rejects_wrong_pin_unbound_sample_and_changed_file(self):
        for problem in ("pinned IPLab", "does not match", "hash mismatch", "relative"):
            with self.subTest(problem=problem):
                case = self.case(self.lab)
                if problem == "pinned IPLab":
                    case["sides"]["python"]["revision"] = "different revision"
                elif problem == "does not match":
                    self.change_sample(case["pairs"][0], "rust", case="iplab/ospf-lab")
                elif problem == "hash mismatch":
                    path = self.directory / case["pairs"][0]["rust"]["path"]
                    path.write_text("different bytes")
                elif problem == "relative":
                    case["pairs"][0]["rust"]["path"] = "../outside.json"
                row = self.row(case)
                self.assertEqual(row["status"], "invalid")
                self.assertIn(problem, row["reason"])
