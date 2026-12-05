#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["pexpect>=4.9,<5", "playwright>=1.48,<2", "pyte>=0.8,<0.9"]
# ///
"""Compare operator workflows on pinned IPLab lessons with real PTYs and Chromium.

Build research-monitor with cargo build --manifest-path example/tui/Cargo.toml.
Run with uv run --script scripts/compare_iplab_ux.py --help. Both images must
already be loaded in the selected engines. The upstream image supplies runtime
dependencies; a git archive supplies the actual IPLab application and lesson.
Lessons with switches need Open vSwitch upstream. DNS and DNSSEC need Knot
and Unbound upstream and BIND in the Rust research image. The ISP and IXP
lessons need upstream ExaBGP, DHCP needs upstream Kea and dhclient, and the
data-center lesson needs FRR 10.5 in the Rust research image.
"""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

import pexpect
import pyte
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PIN = "e7350122a5ea40490867be1294066708c4755336"


@dataclass(frozen=True)
class Probe:
    cli: str
    expected: str
    rust: str | None = None
    web: tuple[str, str] | None = None
    retry_secs: int = 0


CURATED_PROBES = {
    "static-lab": {
        "route": Probe("r1 ip -4 route show 192.168.2.0/24", "via 10.10.1.2 dev r1-eth1",
                       web=("r1 ip -4 route get 192.168.2.2", "192.168.2.2 via 10.10.1.2 dev r1-eth1")),
        "ping": Probe("h1 ping -n -c 1 -W 2 192.168.2.2", "1 packets transmitted, 1 received",
                      web=("h1 ping -n -c 2 -W 2 192.168.2.2", "2 packets transmitted, 2 received")),
    },
    "ospf-lab": {
        "ospf-route": Probe("r1 vtysh -c 'show ip ospf route'", "N IA 172.17.0.0/22",
                            rust="r1 vtysh -N mnr-ospf-lab-r1 -c 'show ip ospf route'", retry_secs=30),
        "next-hop": Probe("r1 ip -4 route show exact 172.17.0.0/22 proto ospf",
                          "via 10.10.1.2 dev r1-eth1",
                          web=("r1 ip -4 route get 172.17.1.2", "172.17.1.2 via 10.10.1.2 dev r1-eth1"),
                          retry_secs=20),
    },
    "dns-lab": {
        "dns-record": Probe("client1 dig +time=2 +tries=1 @10.0.3.2 web.example.com A +short | grep -Fx 10.0.3.2",
                            "10.0.3.2", retry_secs=15),
        "lookup": Probe("client1 dig +time=3 +tries=1 @10.0.5.2 web.example.com A +short | grep -Fx 10.0.3.2",
                        "10.0.3.2", web=("client1 dig +time=3 +tries=1 @10.0.5.2 web.example.com AAAA +short",
                                         "2001:db8:3::2"), retry_secs=15),
    },
}


# Only these pinned examples may be launched. For the added examples, inspect
# an existing link and its configured IPv4 address without running guide steps.
INTERFACE_PROBES = {
    "bgp-dc-lab": ("isp1", 0),
    "bgp-isp-lab": ("isp1", 0),
    "bgp-ispixp-lab": ("rxp", 0),
    "bgp-lab": ("c11", 0),
    "bgp-path-lab": ("h1", 0),
    "dhcp-lab": ("r1", 0),
    "dnssec-lab": ("root1", 0),
    "nat-lab": ("r1", 0),
    "secure-bgp-lab": ("h1", 0),
    "static-lab-nat": ("h1", 0),
    "vlan-lab": ("h1", 0),
}


@dataclass(frozen=True)
class Topology:
    nodes: dict[str, str]
    links: tuple[tuple[str, str], ...]
    gateways: tuple[str, ...]


def definition_topology(topology):
    # The importer represents these namespace endpoints as runner hosts.
    host_types = {"router", "nat", "transit", "speaker"}
    return Topology(
        {node["name"]: "host" if node["type"] in host_types else node["type"] for node in topology["nodes"]},
        tuple(tuple(f"{end['node_id']}-eth{end['port']}" for end in link["ends"]) for link in topology["links"]),
        tuple(node["name"] for node in topology["nodes"] if node["type"] in {"nat", "transit"}),
    )


def lesson_probes(lab, topology):
    if lab in CURATED_PROBES:
        return CURATED_PROBES[lab]

    node, port = INTERFACE_PROBES[lab]
    endpoint, = (end for link in topology["links"] for end in link["ends"]
                 if end["node_id"] == node and end["port"] == port)
    cidr = endpoint["ipv4"]
    if not cidr:
        raise ValueError(f"{lab}: {node} port {port} has no authored IPv4 address")
    device = f"{node}-eth{port}"
    link = f"{node} ip -o link show dev {shlex.quote(device)}"
    address = f"{node} ip -o -4 addr show dev {shlex.quote(device)}"
    # The browser sees the upstream PTY's earlier CLI scrollback. Include
    # actual kernel output in a line whose marker only the browser produces.
    return {
        "interface-link": Probe(
            link, device + "@",
            web=(link + """ | awk '{split($2, name, "@"); printf "ux-web-%s: %s\\n", "link", name[1]}'""",
                 f"ux-web-link: {device}"),
        ),
        "interface-address": Probe(
            address, f"inet {cidr}",
            web=(address + """ | awk '{printf "ux-web-%s: %s %s\\n", "address", $3, $4}'""",
                 f"ux-web-address: inet {cidr}"),
        ),
    }


def link_pairs(links):
    return sorted(tuple(sorted(link)) for link in links)


def save(path, obj):
    path.write_text(json.dumps(obj, indent=2) + "\n")


def result(rows, task, actions, matches, evidence):
    rows[task] = {"status": "passed" if matches else "failed",
                  "actions": actions, "evidence": evidence}


def run(argv, *, env=None):
    return subprocess.check_output(argv, stderr=subprocess.STDOUT, text=True, timeout=90, env=env).strip()


def rejected(argv):
    completed = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30)
    return completed.returncode != 0, completed.stdout


@contextmanager
def terminal(argv, log, env=None, redact=None, height=36):
    with log.open("w") as stream:
        proc = pexpect.spawn(str(argv[0]), list(map(str, argv[1:])), encoding="utf-8",
                             codec_errors="replace", timeout=45, dimensions=(height, 120), env=env)
        proc.logfile_read = stream
        try:
            yield proc
        finally:
            proc.close(force=True)
            if redact:
                stream.flush()
                log.write_text(log.read_text().replace(redact, "[redacted]"))


@contextmanager
def container(engine):
    name = "iplab-ux-" + uuid.uuid4().hex
    try:
        yield name
    finally:
        subprocess.run([engine, "rm", "-f", "--ignore", name] if engine == "podman"
                       else [engine, "rm", "-f", name], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30)


def browser_panel(page, task, expected):
    if task == "ospf-route":
        page.locator("#tools-btn").click()
        page.locator("#tab-routing").click()
        page.locator("#route-node").select_option("r1")
        page.locator("#ospf-show-btn").click()
        output = page.locator("#route-output")
        expect(output).to_contain_text(expected, timeout=30000)
        return ["Network Tools", "Routing", "select r1", "OSPF"], output.inner_text(), "#tools-modal-close"
    if task == "dns-record":
        node = page.locator(".node").filter(has=page.locator(".node-label", has_text=re.compile(r"^auth1$")))
        node.get_by_role("button", name=re.compile("DNS", re.IGNORECASE)).click()
        page.locator("#dns-zone-select").select_option("example.com.")
        record = page.locator("#dns-records-tbody tr").filter(has_text="web.example.com.").filter(
            has=page.get_by_role("cell", name=expected, exact=True))
        expect(record).to_be_visible(timeout=15000)
        expect(record.get_by_role("cell", name="A", exact=True)).to_be_visible()
        return ["auth1 DNS badge", "select example.com.", "read A record"], record.inner_text(), "#dns-modal-close"
    raise ValueError(f"no web panel for {task}")


def browser_screenshot(page, path, password):
    rows = page.locator(".xterm-rows > div:visible")
    login = rows.filter(has_text="Login username:")
    continuation = login.locator("xpath=following-sibling::*[1]")
    # The terminal can wrap the password and later scroll past the first row.
    # A suffix on its own row is still part of the login banner.
    suffixes = "|".join(re.escape(password[index:]) for index in range(len(password)))
    wrapped = rows.filter(has_text=re.compile(rf"^\s*(?:{suffixes})\s*$"))
    page.screenshot(path=path, mask=[login, continuation, rows.filter(has_text=password), wrapped],
                    mask_color="#111111")


def browser(url, password, out, rows, chromium, topology, probes, client, prefix):
    with sync_playwright() as pw:
        chromium_app = pw.chromium.launch(executable_path=chromium)
        page = chromium_app.new_page(viewport={"width": 1440, "height": 900})
        page.set_default_timeout(15000)
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(url + "/") else route.abort())
        try:
            page.goto(url)
            page.locator("#username").fill("uxobserver")
            page.locator("#password").fill(password)
            page.locator("#login-btn").click()
            nodes = page.wait_for_function(
                """count => {
                    const labels = Array.from(document.querySelectorAll(".node-label")).filter(label => {
                        const rect = label.getBoundingClientRect();
                        return rect.width > 0 && rect.height > 0 && getComputedStyle(label).visibility === "visible";
                    });
                    return labels.length === count ? labels.map(label => label.textContent) : null;
                }""",
                arg=len(topology.nodes),
            ).json_value()
            result(rows, "launch", ["open running lab URL", "log in"], True, "browser-topology.png")
            toggle = page.locator("#toggle-interfaces")
            if not toggle.is_checked():
                page.locator("#view-options-btn").click()
                toggle.check()
                page.locator("#view-options-btn").click()
            groups = page.locator(".link-label-group:visible")
            expect(groups).to_have_count(len(topology.links))
            links = [group.locator(".link-label:visible").all_text_contents() for group in groups.all()]
            logical_links = [[end.split()[0].removeprefix(prefix) for end in link] for link in links]
            save(out / "browser-labels.json", {"nodes": nodes, "links": links, "logical_links": logical_links})
            links_match = link_pairs(logical_links) == link_pairs(topology.links)
            result(rows, "links", ["View", "Node Interfaces", "read endpoint pairs"], links_match,
                   "browser-labels.json")
            expected = sorted(topology.nodes)
            if topology.gateways and nodes.count("Internet") == len(topology.gateways):
                named = [label for label in nodes if label != "Internet"]
                result(rows, "nodes", ["login", "read topology labels", "identify Internet nodes by interface labels"],
                       links_match and sorted([*named, *topology.gateways]) == expected, "browser-labels.json")
                rows["nodes"]["display_alias"] = {"Internet": list(topology.gateways)}
                rows["nodes"]["screenshot"] = "browser-topology.png"
            else:
                result(rows, "nodes", ["login", "read topology labels"], sorted(nodes) == expected,
                       "browser-topology.png")
            browser_screenshot(page, out / "browser-topology.png", password)
            for task, probe in probes.items():
                if probe.web is not None:
                    continue
                actions, output, close = browser_panel(page, task, probe.expected)
                (out / f"browser-{task}.txt").write_text(output + "\n")
                browser_screenshot(page, out / f"browser-{task}.png", password)
                page.locator(close).click()
                result(rows, task, actions, True, f"browser-{task}.png")

            page.locator("#lab-prompt-btn").click()
            page.locator(".xterm-helper-textarea:visible").last.focus()

            # Distinct output keeps the shared prompt's CLI scrollback from
            # satisfying an assertion before the browser command runs.
            def browser_command(command, expected):
                page.keyboard.type(command)
                page.keyboard.press("Enter")
                output = page.wait_for_function(
                    """expected => Array.from(document.querySelectorAll('.xterm-rows'))
                       .filter(el => el.offsetWidth)
                       .flatMap(el => Array.from(el.children, row => row.textContent))
                       .find(line => line.includes(expected))""", arg=expected)
                return output.json_value()

            for task, probe in probes.items():
                if probe.web is None:
                    continue
                command, expected = probe.web
                output = browser_command(command, expected)
                (out / f"browser-{task}.txt").write_text(output + "\n")
                browser_screenshot(page, out / f"browser-{task}.png", password)
                result(rows, task, ["Lab Prompt", command], True, f"browser-{task}.png")
            browser_command(f"{client} /iplab-ux-missing-web", "/iplab-ux-missing-web: No such file or directory")
            browser_screenshot(page, out / "browser-error.png", password)
            browser_command(f"{client} printf 'ux-web-%s\\n' recovered", "ux-web-recovered")
            browser_screenshot(page, out / "browser-recovery.png", password)
            result(rows, "recovery", ["enter invalid program", "read shell error", "enter corrected command"],
                   True, "browser-recovery.png")
        finally:
            if not (out / "browser-topology.png").exists():
                browser_screenshot(page, out / "browser-topology.png", password)
            chromium_app.close()


def upstream(args, source, out, report, topology, probes):
    rows = report["iplab_cli"]
    client = next(reversed(probes.values())).cli.split()[0]
    password = secrets.token_urlsafe(24)
    engine = args.upstream_engine
    image = run([engine, "image", "inspect", "--format", "{{.Id}}", args.upstream_image])
    report["upstream_image_id"] = image
    with container(engine) as name:
        argv = [engine, "run", "--pull=never", "--rm", "--init", "--privileged", "-it",
                "--name", name, "-p", "127.0.0.1::8050", "-e", "MNIPLAB_PASSWORD",
                "-e", "MNIPLAB_USERNAME=uxobserver", "-e", "PYTHONUNBUFFERED=1",
                "-v", f"{source}:/mininet-iplab", "-w", "/mininet-iplab"]
        lab = [f"examples/{args.lab}.py", "--enable-web", "--web-host", "0.0.0.0"]
        if "switch" in topology.nodes.values():
            # Start the OVS services needed by the pinned Python examples.
            argv += ["--entrypoint", "sh", image, "-euc",
                     "/usr/share/openvswitch/scripts/ovs-ctl --system-id=random start; exec python3 \"$@\"",
                     "iplab-ux", *lab]
        else:
            argv += ["--entrypoint", "python3", image, *lab]
        env = {**os.environ, "MNIPLAB_PASSWORD": password}
        with terminal(argv, out / "upstream.pty", env, redact=password) as proc:
            prompt = "mininet-iplab> "
            proc.expect_exact(prompt)
            key = re.search(r"\*\*\* Lab key: ([a-f0-9]{4})\b", proc.before)
            result(rows, "launch", ["start selected example with Python", "wait for lab prompt"], True, "upstream.pty")

            def cli(command):
                proc.sendline(command)
                proc.expect_exact(prompt)
                # Omit the echoed command so it cannot satisfy a probe.
                return proc.before.partition("\n")[2]

            nodes = cli("nodes")
            (out / "upstream-nodes.txt").write_text(nodes)
            names = nodes.partition("available nodes are:")[2].split()
            links = cli("net")
            (out / "upstream-links.txt").write_text(links)
            prefix = f"{key.group(1)}-" if key else ""
            # IPLab prefixes root-namespace ports with the running lab key.
            # An unpaired interface is printed with no peer after the colon.
            observed = set()
            for token in links.split():
                left, _, right = token.partition(":")
                if right:
                    observed.add(tuple(sorted((left.removeprefix(prefix), right.removeprefix(prefix)))))
            links_match = observed == set(link_pairs(topology.links))
            result(rows, "links", ["net"], links_match, "upstream-links.txt")
            hidden_gateways = sorted(set(topology.gateways) - set(names))
            if hidden_gateways:
                actions = ["nodes", "net", "identify gateway nodes by interface names"]
                combined = out / "upstream-nodes-and-links.txt"
                combined.write_text(nodes + "\n" + links)
                result(rows, "nodes", actions, links_match and sorted(names + hidden_gateways) == sorted(topology.nodes),
                       combined.name)
                rows["nodes"]["gateways_visible_via_net"] = hidden_gateways
            else:
                result(rows, "nodes", ["nodes"], sorted(names) == sorted(topology.nodes), "upstream-nodes.txt")
            if prefix and any(token.startswith(prefix) or f":{prefix}" in token for token in links.split()):
                save(out / "upstream-link-pairs.json", sorted(observed))
                rows["links"]["normalization"] = "Remove the active lab-key prefix and omit unpaired loopback ports."
                rows["links"]["logical_pairs"] = "upstream-link-pairs.json"
            for task, probe in probes.items():
                output = cli(probe.cli)
                deadline = time.monotonic() + probe.retry_secs
                attempts = 1
                while probe.expected not in output and time.monotonic() < deadline:
                    time.sleep(1)
                    output = cli(probe.cli)
                    attempts += 1
                (out / f"upstream-{task}.txt").write_text(output)
                result(rows, task, [probe.cli], probe.expected in output, f"upstream-{task}.txt")
                if attempts > 1:
                    rows[task]["attempts"] = attempts
            proc.sendline(f"{client} /iplab-ux-missing-cli")
            proc.expect_exact(prompt)
            error = proc.before
            proc.sendline(f"{client} printf 'ux-cli-%s\\n' recovered")
            proc.expect_exact(prompt)
            recovery = proc.before
            (out / "upstream-recovery.txt").write_text(error + recovery)
            result(rows, "recovery", ["enter invalid program", "read shell error", "enter corrected command"],
                   "No such file or directory" in error and "ux-cli-recovered" in recovery, "upstream-recovery.txt")
            try:
                port = run([engine, "port", name, "8050/tcp"]).splitlines()[0].split(":")[-1]
                browser(f"http://127.0.0.1:{int(port)}", password, out, report["iplab_web"], args.chromium,
                        topology, probes, client, prefix)
            except Exception as exc:
                report["iplab_web"]["error"] = str(exc)
            proc.sendline("exit")
            proc.expect(pexpect.EOF)
            proc.close()
            if proc.exitstatus != 0:
                raise RuntimeError(f"upstream exited {proc.exitstatus}, see upstream.pty")
            removed = subprocess.run([engine, "inspect", name], stderr=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, timeout=15).returncode != 0
            result(rows, "stop", ["exit at lab prompt", "observe process and container exit"], removed, "upstream.pty")
            if report["iplab_web"].get("launch", {}).get("status") == "passed":
                result(report["iplab_web"], "stop", ["exit the shared lab from its owner terminal"],
                       removed, "upstream.pty")


def monitor(binary, live, out, rows, positions, topology, probes):
    invalid, error = rejected([binary, "--unknown-option"])
    (out / "monitor-invalid.txt").write_text(error)
    height = max(36, len(topology.nodes) + len(topology.links) + 17)
    with terminal([binary, live], out / "monitor.pty", {**os.environ, "TERM": "xterm-256color"},
                  height=height) as proc:
        screen = pyte.Screen(120, height)
        stream = pyte.Stream(screen)

        def frame(*markers, expected_stdout=None):
            until = time.monotonic() + 10
            while time.monotonic() < until:
                try:
                    stream.feed(proc.read_nonblocking(65536, timeout=0.2))
                except pexpect.TIMEOUT:
                    pass
                rendered = "\n".join(line.rstrip() for line in screen.display)
                if not all(marker in rendered for marker in markers):
                    continue
                stdout = rendered.partition("── stdout ·")[2].partition("── stderr ·")[0]
                if expected_stdout is None or expected_stdout in stdout:
                    return rendered
            raise TimeoutError(f"monitor did not display {markers!r} with stdout {expected_stdout!r}")

        startup = frame("Run & telemetry", "STARTED / NO FINISH")
        (out / "monitor-launch.txt").write_text(startup + "\n")
        result(rows, "launch", ["pass the live run directory"], True, "monitor-launch.txt")
        result(rows, "recovery", ["start with an invalid option", "read argument error", "open the live run directory"],
               invalid and "unexpected argument" in error, "monitor-invalid.txt")
        proc.send("2")
        output = frame(" ↔ ".join(topology.links[-1]))
        (out / "monitor-nodes.txt").write_text(output + "\n")
        for task, ok in (("nodes", all(re.search(rf"\b{re.escape(name)}\s+{kind}\b", output)
                                      for name, kind in topology.nodes.items())),
                         ("links", all(" ↔ ".join(link) in output for link in topology.links))):
            result(rows, task, ["2 Nodes"], ok, "monitor-nodes.txt")
        proc.send("4")
        selection = 0
        for task, position in positions.items():
            advance = position - selection
            proc.send("l" * advance)
            output = frame(f"ATTEMPT {position + 1} of ", "STARTED / NO FINISH",
                           expected_stdout=probes[task].expected)
            (out / f"monitor-{task}.txt").write_text(output + "\n")
            result(rows, task, ["4 Logs", f"next attempt × {advance}", "read stdout"],
                   True, f"monitor-{task}.txt")
            selection = position
        proc.send("q")
        proc.expect(pexpect.EOF)
        proc.close()
        result(rows, "stop", ["press q to close the monitor"], proc.exitstatus == 0, "monitor.pty")


def rust(args, source, out, report, topology, probes):
    rows = report["rust_cli"]
    scenario = out / f"{args.lab}.json"
    run([sys.executable, ROOT / "scripts/import_iplab.py", "convert",
         source / f"examples/definitions/{args.lab}.json", "--asset-root", source, "-o", scenario])
    plan = json.loads(scenario.read_text())
    result(rows, "nodes", ["convert", "read scenario nodes"],
           {n["name"]: n["kind"] for n in plan["nodes"]} == topology.nodes, scenario.name)
    pairs = [(f"{link['a']}-eth{link['port_a']}", f"{link['b']}-eth{link['port_b']}")
             for link in plan["links"]]
    result(rows, "links", ["convert", "read scenario endpoint ports"], link_pairs(pairs) == link_pairs(topology.links), scenario.name)
    indices = {}
    for task, probe in probes.items():
        node, command = (probe.rust or probe.cli).split(" ", 1)
        indices[task] = len(plan["steps"])
        step = {"node": node, "command": command}
        if probe.retry_secs:
            step.update(expect_stdout=probe.expected, retry_secs=probe.retry_secs)
        plan["steps"].append(step)
    save(out / "workflow.json", plan)
    artifacts = out / "artifacts"
    artifacts.mkdir()
    image = run(["podman", "image", "inspect", "--format", "{{.Id}}", args.image])
    report["rust_image_id"] = image
    listing = run([sys.executable, ROOT / "scripts/test_iplab.py", "--list"])
    (out / "rust-catalog.txt").write_text(listing + "\n")
    result(rows, "catalog", ["run test-iplab --list", f"find {args.lab}"], args.lab in listing.splitlines(), "rust-catalog.txt")
    launch_log = run(["just", "iplab-lab", args.lab, "2"], env={
        **os.environ, "IPLAB_UPSTREAM": str(args.upstream), "IPLAB_IMAGE": image,
    })
    (out / "rust-catalog-launch.txt").write_text(launch_log + "\n")
    launch_artifacts = next((line.removeprefix("Artifacts: ") for line in launch_log.splitlines()
                             if line.startswith("Artifacts: ")), None)
    launched = False
    if launch_artifacts:
        events = [json.loads(line) for line in (Path(launch_artifacts) / "events.jsonl").read_text().splitlines()]
        launched = (bool(events) and events[0].get("scenario") == args.lab and events[-1].get("event") == "finish"
                    and events[-1].get("success") is True)
    result(rows, "catalog-launch", [f"just iplab-lab {args.lab} 2"], launched, "rust-catalog-launch.txt")
    validate = ["podman", "run", "--pull=never", "--rm", "--network", "none", "-v", f"{out}:/plan:ro",
                "--entrypoint", "experiment-runner", image, "--validate"]
    invalid, error = rejected([*validate, "/plan/missing-lab.json"])
    valid = run([*validate, "/plan/workflow.json"])
    (out / "rust-recovery.txt").write_text(error + "\n" + valid + "\n")
    result(rows, "recovery", ["validate missing scenario", "read file error", "validate the existing scenario"],
           invalid and "No such file or directory" in error, "rust-recovery.txt")
    with container("podman") as name:
        argv = ["podman", "run", "--pull=never", "--rm", "--init", "--privileged", "--network", "none",
                "--name", name, "-v", f"{out}:/plan:ro", "-v", f"{artifacts}:/artifacts",
                image, "/plan/workflow.json", "/artifacts/live", "--hold-secs", "15"]
        with terminal(argv, out / "runner.pty") as proc:
            live = artifacts / "live"
            events_path = live / "events.jsonl"
            until = time.monotonic() + 45 + sum(p.retry_secs for p in probes.values())
            positions = {}
            tasks_by_index = {index: task for task, index in indices.items()}
            last_task = next(reversed(probes))
            while True:
                if events_path.exists():
                    # Ignore the final line until the runner finishes writing it.
                    lines = events_path.read_text().split("\n")[:-1]
                    events = (json.loads(line) for line in lines)
                    steps = (event for event in events if event["event"] == "step")
                    for position, event in enumerate(steps):
                        task = tasks_by_index.get(event["index"])
                        if task is not None:
                            positions[task] = position, event
                    if last_task in positions:
                        _, event = positions[last_task]
                        if event["success"] or not probes[last_task].retry_secs:
                            break
                if time.monotonic() > until:
                    raise RuntimeError("live probes did not finish, see runner.pty")
                try:
                    proc.read_nonblocking(65536, timeout=0.2)
                except pexpect.TIMEOUT:
                    pass
                except pexpect.EOF:
                    raise RuntimeError("runner exited before the live probes finished, see runner.pty") from None
            result(rows, "launch", ["convert the pinned lab", "start the runner with the scenario"], True, "runner.pty")
            for task, (_, event) in positions.items():
                output = live / "steps" / f"{event['index']:04}-attempt-{event['attempt']:04}.stdout"
                result(rows, task, ["add scenario step", "run", "read step output"],
                       event["exit_code"] == 0 and probes[task].expected in output.read_text(),
                       str(output.relative_to(out)))
            try:
                monitor(args.monitor, live, out, report["rust_tui"],
                        {task: position for task, (position, _) in positions.items()}, topology, probes)
            except Exception as exc:
                report["rust_tui"]["error"] = str(exc)
            proc.expect(pexpect.EOF)
            proc.close()
            if proc.exitstatus != 0:
                raise RuntimeError(f"runner exited {proc.exitstatus}, see runner.pty")
            removed = subprocess.run(["podman", "container", "exists", name], timeout=15).returncode == 1
            result(rows, "stop", ["let the configured hold end", "observe process and container exit"], removed, "runner.pty")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab", choices=sorted(CURATED_PROBES.keys() | INTERFACE_PROBES.keys()), default="static-lab")
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True, help="new directory")
    parser.add_argument("--upstream-engine", choices=["docker", "podman"], default="podman")
    parser.add_argument("--upstream-image", default="localhost/mininet-iplab:e7350122")
    parser.add_argument("--image", default="localhost/mininet-research:iplab-verify")
    parser.add_argument("--monitor", type=Path, default=ROOT / "example/tui/target/debug/research-monitor")
    parser.add_argument("--chromium", default=shutil.which("chromium"))
    args = parser.parse_args()
    out = args.evidence.resolve()
    out.mkdir(parents=True, exist_ok=False)
    probe_names = CURATED_PROBES.get(args.lab, ("interface-link", "interface-address"))
    tasks = ("nodes", "links", *probe_names, "launch", "recovery", "stop")
    report = {surface: {task: {"status": "unmeasured"} for task in tasks}
              for surface in ("iplab_cli", "iplab_web", "rust_cli", "rust_tui")}
    report.update(upstream_pin=PIN, rust_revision=run(["git", "-C", ROOT, "rev-parse", "HEAD"]),
                  harness_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  lab=args.lab)
    for label, callback in (("rust", rust), ("upstream", upstream)):
        try:
            with tempfile.TemporaryDirectory(prefix="iplab-ux-") as tmp, tempfile.TemporaryFile() as archive:
                subprocess.run(["git", "-C", args.upstream, "archive", PIN], stdout=archive, check=True)
                archive.seek(0)
                with tarfile.open(fileobj=archive) as tar:
                    tar.extractall(tmp, filter="data")
                source = Path(tmp)
                definition = source / f"examples/definitions/{args.lab}.json"
                topology = json.loads(definition.read_text())["topology"]
                if label == "upstream" and args.lab == "secure-bgp-lab":
                    fixture = ROOT / "scripts/fixtures/iplab_secure_bgp_defensive.py"
                    shutil.copyfile(fixture, source / "examples/secure-bgp-lab.py")
                    report["fixture"] = {"scope": "defensive-rpki",
                                         "sha256": hashlib.sha256(fixture.read_bytes()).hexdigest()}
                callback(args, source, out, report, definition_topology(topology), lesson_probes(args.lab, topology))
        except Exception as exc:
            report[label + "_error"] = str(exc)
        save(out / "report.json", report)
    print(out / "report.json")
    required = {key: tasks for key in ("iplab_cli", "rust_cli", "rust_tui", "iplab_web")}
    required["rust_cli"] += ("catalog", "catalog-launch")
    return int(any(report[s][t]["status"] != "passed" for s, tasks in required.items() for t in tasks)
               or any(key.endswith("_error") for key in report))


if __name__ == "__main__":
    raise SystemExit(main())
