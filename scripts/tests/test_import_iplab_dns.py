"""Regressions for DNS import and isolation."""

from copy import deepcopy
from hashlib import sha256
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from shlex import split
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from import_iplab_dns import convert_dns, start_dns, start_knot_primary, zone_file


def dns_canvas(zone):
    return {
        "schema_version": 3,
        "example": "dns-lab",
        "address_family": "dual",
        "persistent_config": False,
        "topology": {
            "nodes": [{"id": "root1", "name": "root1", "type": "host", "dns": {"zones": [zone]}}],
            "links": [],
        },
    }


class DnsImportTests(unittest.TestCase):
    def invoke_cli(self, definition, action, *args):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dns-lab.json"
            path.write_text(json.dumps(definition), encoding="utf-8")
            return subprocess.run(
                [sys.executable, SCRIPTS / "import_iplab.py", action, path, *args],
                check=False, capture_output=True, text=True,
            )

    def test_modified_definition_is_rejected_before_dispatch(self):
        def convert(*args):
            self.fail("unrecognized input reached conversion")
        with self.assertRaisesRegex(ValueError, "pinned dns-lab definition"):
            convert_dns({"example": "dns-lab", "topology": {"nodes": [{"startup": ["false"]}]}},
                        "dns-lab", None, None, convert)

    def test_modified_signed_definition_is_rejected_before_signing(self):
        with self.assertRaisesRegex(ValueError, "pinned dnssec-lab definition"):
            convert_dns({"example": "dnssec-lab", "topology": {"nodes": []}}, "dnssec-lab",
                        None, None, lambda *_: self.fail("unrecognized signed input reached conversion"))

    def test_preview_warns_for_missing_glue_and_convert_keeps_pin(self):
        zone = {"kind": "primary", "name": ".", "records": [
            {"type": "NS", "name": "@", "rdata": "root1."},
            {"type": "NS", "name": "com", "rdata": "ns.com."},
            {"type": "NS", "name": "net", "rdata": "notnet."},
        ]}
        canvas = dns_canvas(zone)
        preview = self.invoke_cli(canvas, "inspect")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(json.loads(preview.stdout)["example"], "dns-lab")
        self.assertEqual(len(preview.stderr.splitlines()), 1)
        self.assertIn("warning: DNS node 'root1' zone '.': delegation 'com.' to 'ns.com.'", preview.stderr)
        self.assertIn("missing a glue A or AAAA record in the parent zone", preview.stderr)
        conversion = self.invoke_cli(canvas, "convert", "--name", "custom-dns")
        self.assertEqual(conversion.returncode, 2)
        self.assertEqual(conversion.stdout, "")
        self.assertIn("requires the pinned dns-lab definition", conversion.stderr)

        zone["records"].append({"type": "AAAA", "name": "NS.COM", "rdata": "2001:db8::2"})
        preview = self.invoke_cli(canvas, "inspect")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(preview.stderr, "")

    def test_pinned_missing_glue_variant_warns_in_root_startup(self):
        original = dns_canvas({"kind": "primary", "name": ".", "default_ttl": 300, "records": [
            {"type": "NS", "name": "@", "rdata": "root1.", "ttl": 300},
            {"type": "NS", "name": "com", "rdata": "ns.com.", "ttl": 300},
            {"type": "A", "name": "ns.com.", "rdata": "10.0.2.2", "ttl": 300},
            {"type": "AAAA", "name": "ns.com.", "rdata": "2001:db8:2::2", "ttl": 300},
        ]})
        original["topology"]["links"] = [{"ends": [
            {"node_id": "root1", "ipv4": "10.0.1.2/24", "ipv6": "2001:db8:1::2/64"},
            {"node_id": "r1", "ipv4": "10.0.1.1/24", "ipv6": "2001:db8:1::1/64"},
        ]}]
        missing_glue = deepcopy(original)
        root = missing_glue["topology"]["nodes"][0]
        del root["dns"]["zones"][0]["records"][2:]

        def digest(definition):
            return sha256(json.dumps(definition, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

        with (patch("import_iplab_dns.PINNED_DNS", digest(original)),
              patch("import_iplab_dns.PINNED_DNS_MISSING_GLUE", digest(missing_glue))):
            def convert(*_):
                return {"steps": []}, {}

            baseline, _ = convert_dns(original, "dns-lab", None, None, convert)
            command = baseline["steps"][0]["command"]
            self.assertFalse(command.startswith("printf"))
            self.assertIn("ns.com. 300 IN A 10.0.2.2", command)
            self.assertIn("ns.com. 300 IN AAAA 2001:db8:2::2", command)

            scenario, _ = convert_dns(missing_glue, "dns-lab", None, None, convert)
            step = scenario["steps"][0]
            self.assertEqual(step["id"], "dns-start-root1")
            command = step["command"]
            warning, _, _ = command.partition("; unshare")
            self.assertEqual(split(warning), [
                "printf", r"%s\n", "warning: DNS node 'root1' zone '.': delegation 'com.' to 'ns.com.' "
                "is missing a glue A or AAAA record in the parent zone",
            ])
            self.assertIn("com 300 IN NS ns.com.", command)
            self.assertNotIn("ns.com. 300 IN A", command)

            root["startup"] = ["false"]
            with self.assertRaisesRegex(ValueError, "requires the pinned dns-lab definition"):
                convert_dns(missing_glue, "dns-lab", None, None,
                            lambda *_: self.fail("modified variant reached conversion"))

    def test_invalid_zone_apex_is_fatal_for_preview_and_conversion(self):
        for name, detail in (("example.com", "trailing dot"), ("example..com.", "empty label"),
                             ("bad!.com.", "invalid DNS characters")):
            for action in ("inspect", "convert"):
                with self.subTest(name=name, action=action):
                    result = self.invoke_cli(dns_canvas({"kind": "secondary", "name": name}), action)
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stdout, "")
                    self.assertIn(f"DNS node 'root1': invalid DNS zone apex {name!r}", result.stderr)
                    self.assertIn(detail, result.stderr)

    def test_removing_services_keeps_named_lab_pinned(self):
        canvas = dns_canvas({"kind": "primary", "name": ".", "records": []})
        del canvas["topology"]["nodes"][0]["dns"]
        for example in ("dns-lab", "dnssec-lab", None):
            with self.subTest(example=example):
                canvas["example"] = example
                if example is None:
                    del canvas["example"]
                conversion = self.invoke_cli(canvas, "convert", "--name", "custom-dns")
                self.assertEqual(conversion.returncode, 2)
                self.assertEqual(conversion.stdout, "")
                self.assertIn(f"requires the pinned {example or 'dns-lab'} definition", conversion.stderr)

    def test_zone_keeps_authored_ttl_and_txt_quoting(self):
        zone = {"name": "example.", "default_ttl": 300, "records": [
            {"name": "@", "ttl": 300, "type": "NS", "rdata": "ns.example."},
            {"name": "info", "ttl": 42, "type": "TXT", "rdata": '"two words"'},
        ]}
        body = zone_file(zone)
        self.assertIn('$ORIGIN example.\n', body)
        self.assertIn('info 42 IN TXT "two words"\n', body)

    def test_secondary_uses_transfers_without_preloaded_answers(self):
        addresses = {"parent": ("192.0.2.1", "2001:db8::1"), "replica": ("192.0.2.2", "2001:db8::2")}
        config = {"dns": {"zones": [{"name": "example.", "kind": "secondary", "primary_node_id": "parent"}]}}
        step = start_dns("replica", config, addresses, {})
        self.assertIn("type secondary", step["command"])
        self.assertIn("primaries { 192.0.2.1; }", step["command"])
        self.assertNotIn("IN SOA", step["command"])
        self.assertIn("--mount --propagation private", step["command"])

    def test_knot_primary_renders_zone_and_scopes_transfer_to_replica(self):
        addresses = {
            "auth1": ("192.0.2.1", "2001:db8::1"),
            "auth2": ("192.0.2.2", "2001:db8::2"),
            "client1": ("192.0.2.3", "2001:db8::3"),
        }
        zone = {"kind": "primary", "name": "example.com.", "default_ttl": 300, "records": [
            {"name": "@", "ttl": 300, "type": "NS", "rdata": "ns1.example.com."},
            {"name": "ns1", "ttl": 300, "type": "A", "rdata": "192.0.2.1"},
        ]}
        step = start_knot_primary("auth1", {"dns": {"zones": [zone]}}, addresses,
                                  {("auth1", "example.com."): ["auth2"]})
        command = step["command"]
        self.assertEqual(step["id"], "dns-start-auth1")
        self.assertIn("--mount --propagation private", command)
        self.assertIn("listen: [127.0.0.1, 192.0.2.1, 2001:db8::1]", command)
        self.assertIn("automatic-acl: off", command)
        self.assertIn("address: [192.0.2.2, 2001:db8::2]\n    action: transfer", command)
        self.assertNotIn("192.0.2.3", command)
        self.assertNotIn("2001:db8::3", command)
        self.assertIn("notify: [auth2]\n    acl: transfer_example_com", command)
        self.assertIn("journal-content: changes", command)
        self.assertIn("global-module: mod-stats/default", command)
        self.assertIn(zone_file(zone), command)


if __name__ == "__main__":
    unittest.main()
