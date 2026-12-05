"""Launch the pinned Secure BGP topology with private RPKI services."""

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mniplab import mnIPLab, parse_lab_args, run_lab
from mniplab.rpki import HostedCA, RPKICAService, ValidatorService


def build_network():
    definition = ROOT / "examples/definitions/secure-bgp-lab.json"
    topology = json.loads(definition.read_text())["topology"]
    net = mnIPLab(topo=None, autoSetMacs=True, controller=None)
    routers = ("r1", "r2", "r4")
    gateways = {"h1": "10.1.0.1", "h2": "10.2.0.1", "rv": "10.1.0.65", "ca": "10.99.0.1"}
    nodes = {
        name: net.addRouter(name, proto="BGP", frr_dir="./frr-config/secure-bgp-lab/%(name)s")
        for name in routers
    }
    nodes.update({name: net.addHost(name, defaultRoute=f"via {gateway}")
                  for name, gateway in gateways.items()})
    nodes["sp1"] = net.addHost("sp1")
    nodes["rv"].addService(ValidatorService())
    nodes["ca"].addService(RPKICAService([
        HostedCA(65000 + number, [f"10.{number}.0.0/24"]) for number in range(1, 5)
    ]))
    for link in topology["links"]:
        left, right = link["ends"]
        net.addLink(nodes[left["node_id"]], nodes[right["node_id"]],
                    port1=left["port"], port2=right["port"],
                    params1={"ip": left["ipv4"]}, params2={"ip": right["ipv4"]})
    return net


if __name__ == "__main__":
    args = parse_lab_args("Secure BGP defensive verification")
    run_lab(build_network(), enable_web=args.enable_web, web_host=args.web_host,
            web_port=args.web_port, log_level=args.log_level)
