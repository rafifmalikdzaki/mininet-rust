import ipaddress
from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from import_iplab import convert
from import_iplab_bgp import bgp_config
from test_import_iplab import static_canvas


CONFIG = """frr version 10.5.0
frr defaults traditional
hostname r1
service integrated-vtysh-config
!
ip prefix-list CUST_NET seq 5 permit 192.168.0.0/24
ip prefix-list PREFIX_FROM_EBGP seq 5 permit 0.0.0.0/0 le 24
route-map EXPORT_EBGP permit 10
 match ip address prefix-list CUST_NET
exit
route-map IMPORT_EBGP permit 10
 match ip address prefix-list PREFIX_FROM_EBGP
exit
router bgp 65001
 bgp router-id 10.10.0.1
 no bgp default ipv4-unicast
 neighbor 10.10.0.2 remote-as 65002
 neighbor 10.10.0.2 description R2
 address-family ipv4 unicast
  network 192.168.0.0/24
  neighbor 10.10.0.2 activate
  neighbor 10.10.0.2 soft-reconfiguration inbound
  neighbor 10.10.0.2 route-map IMPORT_EBGP in
  neighbor 10.10.0.2 route-map EXPORT_EBGP out
  maximum-paths 1
 exit-address-family
exit
"""


class BgpConfigTest(unittest.TestCase):
    def parse(self, config, families=(4,)):
        interfaces = {
            "r1-eth0": {4: ipaddress.IPv4Interface("192.168.0.1/24")},
            "r1-eth2": {4: ipaddress.IPv4Interface("10.10.0.1/30")},
        }
        return bgp_config(config, "r1 seed", interfaces, families)

    def test_preserves_ipv4_configuration_and_drops_generated_metadata(self):
        expected = "".join(line for line in CONFIG.splitlines(keepends=True)
                           if not line.startswith(("frr version ", "service ", "!")))
        self.assertEqual(self.parse(CONFIG), expected)

    def test_import_selects_inline_kernel_nexthops_after_starting_bgpd(self):
        canvas = static_canvas()
        router = canvas["topology"]["nodes"][1]
        router.update(protocols=["BGP"], frr_config=CONFIG.replace(
            "10.10.0.2", "192.0.2.2").replace("192.168.0.0/24", "192.0.2.0/24"))
        scenario, _ = convert(canvas, "demo-replay", None, Path("demo.json"))
        setup, forwarding = scenario["steps"][-2:]
        self.assertEqual(setup["frr"]["protocol"], "bgp")
        self.assertEqual(forwarding["node"], "r1")
        self.assertIn("vtysh -N mnr-demo-replay-r1 -d zebra", forwarding["command"])
        self.assertIn("no zebra nexthop kernel enable", forwarding["command"])

    def test_loopback_startup_only_accepts_typed_address_before_daemons(self):
        canvas = static_canvas()
        router = canvas["topology"]["nodes"][1]
        entry = {"stage": "before-daemons", "command": "ip addr add 198.51.100.1/32 dev lo",
                 "timeout": 5, "may_fail": False}
        router["startup"] = [entry]
        scenario, _ = convert(canvas, "demo", None, Path("demo.json"))
        self.assertIn({"node": "r1", "command": "ip -4 address add 198.51.100.1/32 dev lo",
                       "timeout_secs": 5}, scenario["steps"])
        for override in ({"stage": "after-daemons"}, {"may_fail": True}, {"timeout": True},
                         {"command": entry["command"] + "; echo bad"}, {"unknown": 1}):
            router["startup"] = [{**entry, **override}]
            with self.subTest(override=override), self.assertRaisesRegex(ValueError, "startup commands"):
                convert(canvas, "demo", None, Path("demo.json"))

    def test_requires_ipv4(self):
        with self.assertRaisesRegex(ValueError, "BGP requires IPv4"):
            self.parse(CONFIG, (6,))

    def test_rejects_invalid_commands_contexts_and_references(self):
        for old, new, error in (
            ("neighbor 10.10.0.2 description R2", "neighbor 10.10.0.2 update-source lo", "unsupported"),
            ("neighbor 10.10.0.2 description R2", "neighbor 10.10.0.2 description R2;true", "unsupported"),
            ("neighbor 10.10.0.2 description R2", "neighbor 10.10.0.2 description R2\x0b", "characters"),
            ("network 192.168.0.0/24", "network 192.168.1.0/24", "connected IPv4 prefix"),
            ("neighbor 10.10.0.2 remote-as", "neighbor 10.10.0.3 remote-as", "connected IPv4 interface"),
            ("neighbor 10.10.0.2 activate", "neighbor 10.10.0.2 next-hop-self", "explicitly activated"),
            ("IMPORT_EBGP in", "UNDEFINED in", "undefined route-map"),
            ("prefix-list CUST_NET\nexit", "prefix-list UNDEFINED\nexit", "undefined prefix-list"),
            ("address-family ipv4 unicast", "address-family ipv6 unicast", "unsupported"),
            (" exit-address-family\n", "", "unsupported"),
            ("router bgp 65001", "router bgp 4294967296", "between"),
        ):
            with self.subTest(new=new), self.assertRaisesRegex(ValueError, error):
                self.parse(CONFIG.replace(old, new))


if __name__ == "__main__":
    unittest.main()
