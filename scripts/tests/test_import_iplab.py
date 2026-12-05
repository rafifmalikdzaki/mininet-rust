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
        host, router = (step["command"] for step in actual["steps"] if "command" in step)
        self.assertIn("ip -4 address flush dev h1-eth7", host)
        self.assertIn("ip -6 address add 2001:db8::2/64 dev h1-eth7 nodad", host)
        self.assertIn("ip -4 route add default via 192.0.2.1 dev h1-eth7", host)
        self.assertIn("ip -6 route add default via 2001:db8::1 dev h1-eth7", host)
        self.assertIn("net.ipv4.ip_forward=1", router)
        self.assertIn("net.ipv6.conf.all.forwarding=1", router)
        self.assertEqual(actual["steps"][2], {"node": "r1", "frr": {"protocol": "static", "routes": [
            {"network": "198.51.100.0", "prefix_len": 24, "next_hop": "192.0.2.2"},
            {"network": "2001:db8:2::", "prefix_len": 64, "next_hop": "2001:db8::2"},
        ]}})

    def test_nat_rules_use_validated_router_ports_and_precede_masquerade(self):
        topology = self.canvas["topology"]
        host, router = topology["nodes"]
        uplink = copy.deepcopy(topology["links"][0])
        uplink["id"] = "uplink"
        for i, end in enumerate(uplink["ends"], 3):
            end.update(port=3, interface_id=f"if-{i:012x}", ipv4=f"198.51.100.{i}/24", ipv6="")
        uplink["ends"][0]["port"] = 8
        uplink["ends"][1]["outside"] = True
        topology["links"].append(uplink)
        forward = {"kind": "port_forward", "inside": "192.0.2.2", "protocol": "tcp",
                   "outside_port": 8080, "inside_port": 80, "hairpin": True}
        router["nat"] = [forward, {"kind": "static", "inside": "192.0.2.2", "outside": "203.0.113.5"}]
        commands = [s["command"] for s in self.result("convert")["steps"] if "command" in s]
        rules = next(c for c in commands if "iptables" in c)
        self.assertLess(rules.index("--to-source 203.0.113.5"), rules.index("--dport 8080"))
        self.assertIn("-s 192.0.2.0/24 -d 192.0.2.2/32", rules)
        self.assertTrue(rules.endswith("POSTROUTING -o r1-eth3 -j MASQUERADE"))
        forward["inside_port"] = "80; true"
        self.reject("invalid port forward")
        forward["inside_port"] = 80
        uplink["ends"][1]["outside"] = False
        self.reject("exactly one outside port")
        uplink["ends"][0]["outside"] = True
        self.reject("IPv4 router port")

    def test_vlan_ports_and_subinterfaces_reference_local_validated_devices(self):
        topology = self.canvas["topology"]
        switch, router = topology["nodes"]
        switch.clear()
        switch.update(id="host-id", name="s1", type="switch", stp="rstp", priority=4096)
        sw_port, router_port = topology["links"][0]["ends"]
        sw_port.update(ipv4="", ipv6="", vlan={"mode": "trunk", "trunks": [10, 20], "native": None})
        router["subinterfaces"] = [{"id": "sub", "parent_interface_id": router_port["interface_id"],
                                    "vlan": 10, "ipv4": "", "ipv6": "2001:db8:10::1/64"}]
        result = self.result("convert")
        self.assertEqual(result["switch"], "ovs,failMode=standalone")
        self.assertIn("trunks=10,20", result["steps"][0]["command"])
        self.assertIn("ip link add link r1-eth2 name r1-eth2.10 type vlan id 10",
                      result["steps"][1]["command"])
        self.assertIn("net/ipv6/conf/r1-eth2.10/keep_addr_on_down", result["steps"][1]["command"])
        router["subinterfaces"][0]["parent_interface_id"] = sw_port["interface_id"]
        self.reject("local parent")
        sw_port["vlan"]["trunks"][0] = "10; true"
        self.reject("VLAN ID")
        switch["priority"] = True
        self.reject("RSTP priority")

    def test_seeded_and_inline_routes_produce_the_same_scenario(self):
        inline = self.result("convert")
        seed = self.setup_seed()
        self.reject("explicit --asset-root")
        self.assertEqual(self.result("convert", "--asset-root", self.root), inline)
        seed.unlink()
        self.reject("frr.conf", "--asset-root", self.root)

    def test_ipv6_link_local_static_route_retains_the_connected_router_port(self):
        topology = self.canvas["topology"]
        host, router = topology["nodes"]
        host["ipv6_gateway"] = "fe80::1"
        router["frr_config"] = "ipv6 route 2001:db8:2::/64 fe80::2"
        access = topology["links"][0]
        other = copy.deepcopy(access)
        other["id"] = "other-link"
        for port, end in enumerate(other["ends"], 10):
            end.update(port=port, interface_id=f"if-{port:012x}", ipv4="")
        topology["links"].append(other)
        for end, address in zip(access["ends"], ("fe80::2/64", "fe80::1/64")):
            end["ipv6"] = address

        self.assertEqual(self.result("convert")["steps"][2]["frr"]["routes"], [
            {"network": "2001:db8:2::", "prefix_len": 64,
             "next_hop": "fe80::2", "interface": "r1-eth2"},
        ])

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
                routes = result["steps"][2]["frr"]["routes"]
                self.assertEqual(len(routes), 1)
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

    def setup_ospf(self):
        self.canvas["address_family"] = "ipv4"
        host, router = self.canvas["topology"]["nodes"]
        host["ipv6_gateway"] = ""
        router.update(protocols=["OSPF"], fast_timers=True, frr_config=(
            "interface r1-eth2\n ip ospf hello-interval 2\nexit\n"
            "router ospf\n ospf router-id 1.1.1.1\n"
            " network 192.0.2.0/24 area 0.0.0.1\n"
            " area 1 range 192.0.2.0/24\n passive-interface r1-eth2\nexit\n"
        ))
        self.canvas["topology"]["nodes"].append({"id": "switch-id", "name": "s1", "type": "switch"})
        switch, router_end = self.canvas["topology"]["links"][0]["ends"]
        switch.update(node_id="switch-id", port=1, ipv4="", ipv6="")
        router_end["ipv6"] = ""
        self.canvas["topology"]["links"].append({"id": "client-link", "ends": [
            {"node_id": "host-id", "interface_id": "if-000000000003",
             "port": 7, "ipv4": "192.0.2.2/24", "ipv6": ""},
            {"node_id": "switch-id", "interface_id": "if-000000000004",
             "port": 2, "ipv4": "", "ipv6": ""},
        ]})
        return router

    def test_ospf_writes_native_setup_with_switch_ports_and_seed_precedence(self):
        self.setup_ospf()
        self.reject("requires --output")
        output = self.root / "ospf.json"
        run = self.invoke("convert", "-o", output)
        self.assertEqual(run.returncode, 0, run.stderr)
        scenario = json.loads(output.read_text())
        self.assertEqual(scenario["switch"], "lxbr")
        self.assertEqual(scenario["nodes"][-1], {"name": "s1", "kind": "switch"})
        self.assertEqual(scenario["links"][0], {"a": "s1", "port_a": 1, "b": "r1", "port_b": 2})
        self.assertEqual([step["node"] for step in scenario["steps"]], ["h1", "r1", "r1"])
        setup = scenario["steps"][-1]["frr"]
        self.assertEqual(setup, {"protocol": "ospf", "config": "ospf.json.frr/r1.conf"})
        config = (self.root / setup["config"]).read_text()
        self.assertLess(config.index("hello-interval 1"), config.index("hello-interval 2"))
        self.assertIn("ip ospf dead-interval 3", config)
        self.assertIn("area 1 range 192.0.2.0/24", config)
        self.assertIn("passive-interface r1-eth2", config)

    def test_managed_conversion_rolls_back_sidecars_when_scenario_exists(self):
        self.setup_ospf()
        output = self.root / "ospf.json"
        output.write_text("existing scenario")
        self.reject("File exists", "-o", output)
        self.assertEqual(output.read_text(), "existing scenario")
        self.assertFalse((self.root / "ospf.json.frr").exists())

    def test_rejects_ospf_lines_without_valid_topology_references(self):
        router = self.setup_ospf()
        original = router["frr_config"]
        output = self.root / "ospf.json"
        for before, after, message in (
            ("interface r1-eth2", "interface r1-eth7", "needs an IPv4 topology port"),
            ("192.0.2.0/24 area", "198.51.100.0/24 area", "matches no IPv4 topology port"),
            ("ip ospf hello-interval 2", "ip ospf hello-interval 0", "invalid OSPF hello-interval"),
            ("ospf router-id 1.1.1.1", "include /tmp/router.conf", "unsupported OSPF configuration"),
        ):
            with self.subTest(after=after):
                router["frr_config"] = original.replace(before, after)
                self.reject(message, "-o", output)
                self.assertFalse(output.exists())

    def test_rejects_routed_or_zero_numbered_plain_switch_ports(self):
        self.setup_ospf()
        switch = self.canvas["topology"]["links"][0]["ends"][0]
        switch["ipv4"] = "192.0.2.5/24"
        self.reject("plain switch port an IP address")
        switch.update(ipv4="", port=0)
        self.reject("explicit integer port from 1 to 255")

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
