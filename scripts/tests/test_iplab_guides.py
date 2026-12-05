"""Exercise procedure evidence when different checks have different outcomes."""

from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from iplab_guides import attach_evidence, inventory


class ProcedureEvidenceTests(unittest.TestCase):
    def test_pinned_guide_text_does_not_hide_procedure_inventory_drift(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            guide = root / "examples/guides/demo.md"
            guide.parent.mkdir(parents=True)
            guide.write_text("# Demo\n")
            locks = root / "locks.txt"
            original = ["demo:L4", "demo:L10"]
            digest = sha256("\n".join(original).encode()).hexdigest()
            locks.write_text(f"{sha256(guide.read_bytes()).hexdigest()} demo 2 {digest}\n")
            with patch("iplab_guides.HASH_FILE", locks), patch("iplab_guides.parse_sections") as parse:
                cases = [original, original[:1], original[::-1], ["demo:L4", "demo:L11"]]
                for ids in cases:
                    with self.subTest(ids=ids):
                        parse.return_value = [{"procedures": [{"id": value, "actionable": True} for value in ids]}]
                        if ids == original:
                            self.assertEqual(inventory(root), {"demo": parse.return_value})
                        else:
                            with self.assertRaisesRegex(ValueError, "ordered procedure inventory differs"):
                                inventory(root)

    def test_preserves_passing_observation_before_later_failure(self):
        with TemporaryDirectory() as folder:
            run = Path(folder)
            (run / "steps").mkdir()
            events = [{"event": "start", "scenario": "nat-lab"}]
            procedures = []
            for index, (identifier, marker) in enumerate((("first", "pass"), ("second", "fail"))):
                events.append({"event": "step", "index": index, "attempt": 1,
                               "step_id": identifier, "node": "r1", "success": True})
                (run / "steps" / f"{index:04}-attempt-0001.stdout").write_text(
                    f"IPLAB_CHECK {identifier} {marker}\n")
                procedures.append({"id": identifier, "step_ids": [identifier],
                                   "observation": "Observed independently", "status": "INCONCLUSIVE"})
            events.append({"event": "finish", "success": False})
            (run / "events.jsonl").write_text("\n".join(map(json.dumps, events)) + "\n")
            sections = [{"source": "examples/guides/nat-lab.md", "procedures": procedures}]
            rows = attach_evidence(sections, run, verified=False)[0]["procedures"]
            self.assertEqual([row["status"] for row in rows], ["VERIFIED", "NOT VERIFIED"])

    def test_missing_glue_procedure_requires_startup_and_cleanup_evidence(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            run = root / "dns-lab/artifacts/live"
            (run / "steps").mkdir(parents=True)
            (run / "steps/0000-attempt-0001.stdout").write_text("IPLAB_CHECK root-referral-glue pass\n")
            events = [{"event": "start", "scenario": "dns-lab"},
                      {"event": "step", "index": 0, "attempt": 1, "node": "client1",
                       "step_id": "root-referral-glue", "success": True},
                      {"event": "finish", "success": True}]
            (run / "events.jsonl").write_text("\n".join(map(json.dumps, events)) + "\n")
            preview = root / "catalog/dns-lab/dns-preview-checks.json"
            preview.parent.mkdir(parents=True)
            preview.write_text(json.dumps({"checks": dict.fromkeys(
                ("authored_preview", "missing_glue_warning", "invalid_apex_rejected"), True), "artifacts": []}))
            receipt = root / "dns-startup-diagnostics/receipt.json"
            receipt.parent.mkdir()
            sections = [{"source": "examples/guides/dns-lab.md", "procedures": [
                {"id": "dns-lab:L246", "observation": "Startup and preview diagnostics",
                 "step_ids": ["root-referral-glue", "@dns-preview", "@dns-startup"], "status": "INCONCLUSIVE"},
            ]}]

            cases = [(None, "INCONCLUSIVE"),
                     ({"startup_warning": False, "replay_and_cleanup": True}, "NOT VERIFIED"),
                     ({"startup_warning": True, "replay_and_cleanup": False}, "NOT VERIFIED"),
                     ({"startup_warning": True, "replay_and_cleanup": True}, "VERIFIED")]
            for checks, expected in cases:
                with self.subTest(checks=checks):
                    if checks is not None:
                        receipt.write_text(json.dumps({"checks": checks, "artifacts": []}))
                    rows = attach_evidence(sections, run, verified=True)[0]["procedures"]
                    self.assertEqual(rows[0]["status"], expected)
