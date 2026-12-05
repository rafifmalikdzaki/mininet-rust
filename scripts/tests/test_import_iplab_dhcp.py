import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from import_iplab_dhcp import convert_dhcp, kea_config


class DhcpConfigTests(unittest.TestCase):
    def test_authoring_fields_render_separate_v4_and_v6_options(self):
        ipv4 = {"cidr": "192.0.2.0/24", "start": "192.0.2.10", "end": "192.0.2.100",
                "lease_time": 120, "preferred_lifetime": None, "router": "192.0.2.1",
                "dns_server": "192.0.2.2", "reservations": [
                    {"mac": "00:00:00:00:00:03", "ip": "192.0.2.3", "hostname": "client"}]}
        ipv6 = {"cidr": "2001:db8::/64", "start": "2001:db8::10", "end": "2001:db8::100",
                "lease_time": 600, "preferred_lifetime": 120, "router": "", "dns_server": "2001:db8::1",
                "reservations": [{"mac": "", "duid": "00:03:00:01:11:22:33:44:55:66",
                                  "ip": "2001:db8::3", "hostname": "client"}]}
        data = [ipv4, ipv6]
        subnet = json.loads(kea_config(data, 4, {}))["Dhcp4"]["subnet4"]
        self.assertEqual(len(subnet), 1)
        self.assertEqual(subnet[0]["reservations"][0]["ip-address"], "192.0.2.3")
        self.assertEqual(subnet[0]["valid-lifetime"], 120)
        self.assertEqual([o["name"] for o in subnet[0]["option-data"]], ["routers", "domain-name-servers"])
        subnet = json.loads(kea_config(data, 6, {ipv6["cidr"]: "r1-eth0"}))["Dhcp6"]["subnet6"][0]
        self.assertEqual(subnet["reservations"][0]["duid"], ipv6["reservations"][0]["duid"])
        self.assertEqual(subnet["preferred-lifetime"], 120)
        self.assertEqual(subnet["interface"], "r1-eth0")
        self.assertEqual(subnet["option-data"], [{"name": "dns-servers", "data": "2001:db8::1"}])

    def test_unknown_canvas_never_reaches_shell_generation(self):
        with self.assertRaisesRegex(ValueError, "pinned dhcp-lab"):
            convert_dhcp({"topology": {"nodes": [{"startup": ["false"]}]}}, "dhcp-lab", None, None,
                         lambda *args: self.fail("unknown input dispatched"))


if __name__ == "__main__":
    unittest.main()
