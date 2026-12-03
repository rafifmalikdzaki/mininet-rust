import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "import_iplab.py"


def static_canvas():
    return {
        "schema_version": 3,
        "catalog": {"name": "Test static lab", "protocols": ["static"]},
        "layout": {"version": 1, "nodes": {}},
        "address_family": "dual",
        "persistent_config": True,
        "topology": {
            "nodes": [
                {"id": "host-id", "name": "h1", "type": "host", "startup": [],
                 "ipv4_gateway": "192.0.2.1", "ipv6_gateway": "2001:db8::1"},
                {"id": "router-id", "name": "r1", "type": "router", "startup": [],
                 "protocols": [], "fast_timers": False, "frr_config": (
                     "ip route 198.51.100.0/24 192.0.2.2\n"
                     "ipv6 route 2001:DB8:2::/64 2001:DB8::2\n"
                 )},
            ],
            "links": [{"id": "access-link", "ends": [
                {"node_id": "host-id", "interface_id": "if-000000000001",
                 "port": 7, "ipv4": "192.0.2.2/24", "ipv6": "2001:DB8::2/64"},
                {"node_id": "router-id", "interface_id": "if-000000000002",
                 "port": 2, "ipv4": "192.0.2.1/24", "ipv6": "2001:db8::1/64"},
            ]}],
        },
    }


class ImportIplabTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.definition = self.root / "static-lab.json"
        self.canvas = static_canvas()

    def invoke(self, action, *args):
        self.definition.write_text(json.dumps(self.canvas), encoding="utf-8")
        return subprocess.run(
            [sys.executable, SCRIPT, action, self.definition, *args],
            check=False, capture_output=True, text=True,
        )

    def result(self, action, *args):
        run = self.invoke(action, *args)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def reject(self, phrase, *args):
        run = self.invoke("convert", *args)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertEqual(run.stdout, "")
        self.assertIn(phrase, run.stderr)

    def setup_seed(self):
        router = self.canvas["topology"]["nodes"][1]
        self.canvas["seeds"] = "frr-config/static-lab"
        seed = self.root / self.canvas["seeds"] / "r1" / "frr.conf"
        seed.parent.mkdir(parents=True)
        seed.write_text(
            "frr version 8.5.4\nfrr defaults traditional\nhostname r1\n"
            "service integrated-vtysh-config\n!\n" + router.pop("frr_config"),
            encoding="utf-8",
        )
        return seed

    def test_inline_routes_preserve_explicit_ends_and_ports(self):
        run = self.invoke("convert")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Interactive FRR config persistence is outside", run.stderr)
        actual = json.loads(run.stdout)
        self.assertEqual(actual["name"], "static-lab")
        self.assertEqual(actual["nodes"], [
            {"name": "h1", "kind": "host"}, {"name": "r1", "kind": "host"},
        ])
        self.assertEqual(actual["links"], [
            {"a": "h1", "port_a": 7, "b": "r1", "port_b": 2},
        ])
        self.assertTrue(actual["ipv6_telemetry"])
        host, router = (step["command"] for step in actual["steps"])
        self.assertIn("ip -4 address flush dev h1-eth7", host)
        self.assertIn("ip -6 address add 2001:db8::2/64 dev h1-eth7 nodad", host)
        self.assertIn("ip -4 route add default via 192.0.2.1 dev h1-eth7", host)
        self.assertIn("ip -6 route add default via 2001:db8::1 dev h1-eth7", host)
        self.assertIn("net.ipv4.ip_forward=1", router)
        self.assertIn("net.ipv6.conf.all.forwarding=1", router)
        self.assertIn("ip -4 route add 198.51.100.0/24 via 192.0.2.2 dev r1-eth2", router)
        self.assertIn("ip -6 route add 2001:db8:2::/64 via 2001:db8::2 dev r1-eth2", router)

    def test_seeded_and_inline_routes_produce_the_same_scenario(self):
        inline = self.result("convert")
        seed = self.setup_seed()
        self.reject("explicit --asset-root")
        self.assertEqual(self.result("convert", "--asset-root", self.root), inline)
        seed.unlink()
        self.reject("frr.conf", "--asset-root", self.root)

    def test_default_gateway_uses_lowest_numbered_host_port(self):
        topology = self.canvas["topology"]
        second = copy.deepcopy(topology["links"][0])
        second["id"] = "second"
        for port, end, address in zip((3, 4), second["ends"], ("198.51.100.2", "198.51.100.1")):
            end.update(port=port, interface_id=f"if-{port:012x}", ipv4=f"{address}/24", ipv6="")
        topology["links"].append(second)
        host = topology["nodes"][0]
        self.reject("connected interface")
        host.update(ipv4_gateway="198.51.100.1", ipv6_gateway="fe80::1")
        command = self.result("convert")["steps"][0]["command"]
        self.assertIn("default via 198.51.100.1 dev h1-eth3", command)
        self.assertIn("default via fe80::1 dev h1-eth3", command)

    def test_single_family_uses_only_the_requested_forwarding(self):
        for family, other, route_command in ((4, 6, "ip route"), (6, 4, "ipv6 route")):
            with self.subTest(family=family):
                self.canvas = static_canvas()
                self.canvas["address_family"] = f"ipv{family}"
                host, router = self.canvas["topology"]["nodes"]
                host[f"ipv{other}_gateway"] = ""
                for end in self.canvas["topology"]["links"][0]["ends"]:
                    end[f"ipv{other}"] = ""
                self.reject(f"IPv{other} route conflicts with address_family")
                router["frr_config"] = next(
                    line for line in router["frr_config"].splitlines()
                    if line.startswith(route_command + " ")
                )
                result = self.result("convert")
                self.assertEqual(result["ipv6_telemetry"], family == 6)
                router_command = result["steps"][1]["command"]
                self.assertIn(f"ip -{family} route add", router_command)
                self.assertNotIn(f"net.ipv{other}.", router_command)

    def test_both_endpoint_address_fields_are_required(self):
        del self.canvas["topology"]["links"][0]["ends"][0]["ipv6"]
        self.reject("requires ipv6; use an empty string for no address")

    def test_rejects_seed_path_traversal_and_symlink_escape(self):
        seed = self.setup_seed()
        self.canvas["seeds"] = "frr-config/../static-lab"
        self.reject("relative frr-config directory", "--asset-root", self.root)
        self.canvas["seeds"] = "frr-config/static-lab"
        outside_seed_root = self.root / "outside.conf"
        seed.rename(outside_seed_root)
        seed.symlink_to(outside_seed_root)
        self.reject("inside the seed directory", "--asset-root", self.root)

    def test_rejects_bad_seed_lines_and_unusable_next_hop(self):
        seed = self.setup_seed()
        for config, message in (
            ("router ospf\n", "only 'ip route"),
            ("ip route 198.51.100.0/24 192.0.2.2 distance 30\n", "only 'ip route"),
            ("ipv6 route 2001:db8:2::/64 fe80::2%$USER\n", "valid IPv6"),
            ("ip route 198.51.100.0/24 203.0.113.1\n", "connected interface"),
        ):
            with self.subTest(config=config):
                seed.write_text(config, encoding="utf-8")
                self.reject(message, "--asset-root", self.root)

    def test_rejects_opaque_execution_and_unvalidated_shell_inputs(self):
        original = copy.deepcopy(self.canvas)
        for field, value, message, target in (
            ("code_section", "print('opaque')", "code_section", "definition"),
            ("startup", ["true"], "startup commands", "node"),
            ("name", "h1;true", "runner-compatible name", "node"),
            ("ipv4", "192.0.2.2/24;true", "valid IPv4", "end"),
            ("ipv6", "2001:db8::2%$USER/64", "valid IPv6", "end"),
            ("port", True, "explicit integer port", "end"),
            ("condition", {"delay_ms": 25}, "unsupported fields: condition", "link"),
        ):
            with self.subTest(field=field):
                self.canvas = copy.deepcopy(original)
                topology = self.canvas["topology"]
                link = topology["links"][0]
                targets = {"definition": self.canvas, "node": topology["nodes"][0],
                           "link": link, "end": link["ends"][0]}
                targets[target][field] = value
                self.reject(message)

    def test_inspect_reports_unsupported_kinds_features_and_catalog_assets(self):
        node = self.canvas["topology"]["nodes"][0]
        node.update(type="container", image="alpine:3", startup=["true"])
        catalog = self.root / "labs.json"
        catalog.write_text(json.dumps([{
            "id": "static-lab", "protocols": ["static"], "guide": "guide.md",
            "file": "static-lab.py", "assets": [],
        }]), encoding="utf-8")
        report = self.result("inspect", "--catalog", catalog)
        self.assertEqual(report["example"], "static-lab")
        self.assertEqual(report["node_kinds"], {"container": 1, "router": 1})
        self.assertEqual((report["node_count"], report["link_count"]), (2, 1))
        self.assertIn("startup-commands", report["required_features"])
        self.assertIn("node-kind:container", report["required_features"])
        self.assertEqual(report["catalog_protocols"], ["static"])
        self.assertEqual(report["assets"]["guide"], "guide.md")
        self.reject("unsupported type 'container'")


if __name__ == "__main__":
    unittest.main()
