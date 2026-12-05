"""Regression tests for the pinned RPKI profile boundary."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from import_iplab_rpki import convert_rpki


class RPKIImportTests(unittest.TestCase):
    def test_other_speaker_or_ca_input_cannot_activate_profile(self):
        modified = {"example": "secure-bgp-lab", "topology": {"nodes": [
            {"type": "speaker", "name": "sp1", "neighbors": [], "startup": []}]}}
        def unexpected(*args):
            self.fail("unrecognized lab reached seed lookup or conversion")
        with self.assertRaisesRegex(ValueError, "requires the pinned secure-bgp-lab"):
            convert_rpki(modified, "secure-bgp-lab", Path("."), Path("plan.json"),
                         unexpected, unexpected, unexpected)
