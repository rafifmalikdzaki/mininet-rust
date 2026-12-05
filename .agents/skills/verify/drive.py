#!/usr/bin/env python3
"""Drive the IPLab Canvas importer and the rootless experiment runner."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from iplab_verdict import replay_events_complete

PIN = "e7350122a5ea40490867be1294066708c4755336"
LABS = {
    "bgp-isp-lab": "verify_iplab_isp.py",
    "bgp-ispixp-lab": "verify_iplab_ixp.py",
    "dhcp-lab": "verify_iplab_dhcp.py",
    "dns-lab": "verify_iplab_dns.py",
    "dnssec-lab": "verify_iplab_dnssec.py",
    "static-lab": "verify_iplab_static.py",
    "secure-bgp-lab": "verify_iplab_rpki.py",
    "bgp-dc-lab": "verify_iplab_bgp_dc.py",
    "static-lab-nat": "verify_iplab_gateway.py",
    "nat-lab": "verify_iplab_nat.py",
    "vlan-lab": "verify_iplab_vlan.py",
    "ospf-lab": "verify_iplab_ospf.py",
    "bgp-path-lab": "verify_iplab_bgp_path.py",
    "bgp-lab": "verify_iplab_bgp.py",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def output(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True, timeout=60).strip()


def record(folder, name, args, *, timeout=900):
    with (folder / (name + ".stdout")).open("w") as stdout, (folder / (name + ".stderr")).open("w") as stderr:
        return subprocess.run(args, cwd=ROOT, stdout=stdout, stderr=stderr, timeout=timeout).returncode


def dump(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def doctor(upstream, image):
    require(output("podman", "info", "--format", "{{.Host.Security.Rootless}}") == "true",
            "rootless Podman required")
    require(output("git", "-C", upstream, "rev-parse", PIN + "^{commit}") == PIN,
            "missing pinned IPLab source")
    image_id = output("podman", "image", "inspect", "--format", "{{.Id}}", image)
    # A stock image built before staticd support also validates the native OSPF sample.
    static = {"name": "verify-static", "nodes": [{"name": "r1", "kind": "host"}],
              "links": [], "steps": [{"node": "r1", "frr": {"protocol": "static", "routes": []}}]}
    result = output("podman", "run", "--pull=never", "--rm", "--network", "none",
                    "--entrypoint", "sh", image_id, "-ec",
                    'command -v traceroute >/dev/null; dpkg-query -W frr; '
                    'experiment-runner --validate /scenarios/ospf.json; '
                    'printf "%s" "$1" >/tmp/static.json; experiment-runner --validate /tmp/static.json',
                    "doctor", json.dumps(static))
    env = json.loads(output("podman", "image", "inspect", "--format", "{{json .Config.Env}}", image_id))
    revisions = dict(item.split("=", 1) for item in env if item.startswith("EXPERIMENT_SOURCE_"))
    return {"upstream": PIN, "checkout": output("git", "rev-parse", "HEAD"), "image_source": revisions,
            "working_tree": output("git", "status", "--short"), "image": image_id,
            "rootless": True, "native_validation": result}


def snapshot(upstream, dest):
    dest.mkdir()
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "-C", upstream, "archive", PIN, "LICENSE", "examples/definitions",
                        "examples/labs.json", "examples/guides", "frr-config"], stdout=archive, check=True)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as assets:
            assets.extractall(dest, filter="data")


def snapshot_verifier(folder):
    shutil.copytree(ROOT / "scripts", folder / "verifier", ignore=shutil.ignore_patterns("__pycache__"))


def dns_preview_checks(folder, importer, definition):
    canvas = json.loads(definition.read_text())
    root = next(node for node in canvas["topology"]["nodes"] if node["name"] == "root1")
    zone = next(zone for zone in root["dns"]["zones"] if zone["name"] == ".")
    zone["records"] = [record for record in zone["records"]
                       if not (record["name"] == "ns.com." and record["type"] in {"A", "AAAA"})]
    warning = folder / "missing-glue.json"
    dump(warning, canvas)
    warning_rc = record(folder, "missing-glue", [*importer, "inspect", warning])
    warning_text = (folder / "missing-glue.stderr").read_text()

    zone["name"] = "example..com."
    invalid = folder / "invalid-zone.json"
    dump(invalid, canvas)
    invalid_plan = folder / "invalid-scenario.json"
    preview_rc = record(folder, "invalid-zone-preview", [*importer, "inspect", invalid])
    convert_rc = record(folder, "invalid-zone-convert", [*importer, "convert", invalid, "-o", invalid_plan])
    diagnostic = "invalid DNS zone apex 'example..com.'"
    checks = {
        "authored_preview": not (folder / "inspect.stderr").stat().st_size,
        "missing_glue_warning": (warning_rc == 0 and "delegation 'com.' to 'ns.com.'" in warning_text
                                 and "missing a glue A or AAAA record" in warning_text),
        "invalid_apex_rejected": (preview_rc == convert_rc == 2 and not invalid_plan.exists()
                                  and all(diagnostic in (folder / f"invalid-zone-{action}.stderr").read_text()
                                          for action in ("preview", "convert"))),
    }
    artifacts = [str(folder / name) for name in ("missing-glue.stderr", "invalid-zone-preview.stderr",
                                                 "invalid-zone-convert.stderr")]
    dump(folder / "dns-preview-checks.json", {"checks": checks, "artifacts": artifacts})


def catalog(source, folder, *, selected=None):
    importer = [sys.executable, folder.parent / "verifier/import_iplab.py"]
    definitions = source / "examples/definitions"
    index = source / "examples/labs.json"
    rows = json.loads(index.read_text())
    names = [row["id"] for row in rows]
    require(len(set(names)) == len(rows) and set(names) == LABS.keys()
            and set(names) == {p.stem for p in definitions.glob("*.json")}, "catalog inventory drift")
    results = {}
    for row in rows:
        name = row["id"]
        if selected is not None and name not in selected:
            continue
        out = folder / name
        out.mkdir()
        definition = definitions / (name + ".json")
        graph = json.loads(definition.read_text())["topology"]
        try:
            rc = record(out, "inspect", [*importer, "inspect", definition, "--catalog", index])
            require(rc == 0, "inspect failed")
            info = json.loads((out / "inspect.stdout").read_text())
            require(info["example"] == name and info["node_count"] == len(graph["nodes"])
                    == row["node_count"] and info["link_count"] == len(graph["links"])
                    and info["catalog_protocols"] == row["protocols"], "preview disagrees with source")
            if name == "dns-lab":
                dns_preview_checks(out, importer, definition)
            rc = record(out, "convert", [*importer, "convert", definition, "--asset-root", source,
                                         "-o", out / "scenario.json"])
            log = (out / "convert.stderr").read_text().strip()
            if rc == 2:
                require(log and not (out / "convert.stdout").stat().st_size
                        and not list(out.glob("scenario.json*")), "expected clean conversion failure")
                results[name] = {"status": "unsupported", "diagnostic": log}
                continue
            require(rc == 0, log)
            scenario = json.loads((out / "scenario.json").read_text())
            nodes = {n["id"]: n["name"] for n in graph["nodes"]}
            expected = [[(nodes[e["node_id"]], e["port"]) for e in link["ends"]]
                        for link in graph["links"]]
            actual = [[(link[k], link["port_" + k]) for k in ("a", "b")] for link in scenario["links"]]
            require(expected == actual and sorted(n["name"] for n in scenario["nodes"])
                    == sorted(nodes.values()), "converted nodes or numbered ports differ")
            if name == "static-lab":
                preview = out / "preview.json"
                require(record(out, "inspect-file", [*importer, "inspect", definition,
                        "--catalog", index, "-o", preview]) == 0
                        and json.loads(preview.read_text()) == info, "file preview differs from stdout")
                require(record(out, "renamed", [*importer, "convert", definition, "--asset-root",
                        source, "--name", "static-renamed"]) == 0, "stdout conversion failed")
                renamed = json.loads((out / "renamed.stdout").read_text())
                require(renamed == {**scenario, "name": "static-renamed"}, "renamed output differs")
                before = preview.read_bytes()
                require(record(out, "collision", [*importer, "convert", definition, "--asset-root",
                        source, "-o", preview]) == 2 and preview.read_bytes() == before,
                        "output collision did not preserve existing file")
            results[name] = {"status": "converted", "nodes": len(nodes), "links": len(actual)}
        except (ValueError, KeyError, OSError) as err:
            results[name] = {"status": "failed", "reason": str(err)}
    return results


IN_CONTAINER = """
set -eu
experiment-runner --validate /plan/scenario.json
experiment-runner --validate /plan/proof.json
rc=0
if [ "$1" = "vlan-lab" ]; then
    /usr/local/bin/mininet-research-entrypoint.sh /plan/proof.json /artifacts/live &
else
    experiment-runner /plan/proof.json /artifacts/live &
fi
runner=$!
trap 'kill -TERM "$runner" 2>/dev/null || true; wait "$runner" || true; rc=130' INT TERM
wait "$runner" || rc=$?
trap - INT TERM
if [ "$1" = "vlan-lab" ]; then
    ovs-vsctl --timeout=5 list-br > /artifacts/ovs.after
    ovs-appctl -t ovs-vswitchd exit
    ovs-appctl -t ovsdb-server exit
fi
ip netns list > /artifacts/namespaces.after
ip -o link show type veth > /artifacts/veths.after
ip -o link show type bridge > /artifacts/bridges.after
for directory in /etc/frr /run/frr; do
    if [ -d "$directory" ]; then find "$directory" -maxdepth 1 -name 'mnr-*' -print; fi
done > /artifacts/pathspaces.after
# Network::stop signals namespace-held descendants after the network teardown.
# Give the container's init a bounded interval to reap them before recording leaks.
for attempt in 1 2 3 4 5 6 7 8 9 10; do
    ps -A -o pid=,comm= > /artifacts/processes.snapshot
    test -s /artifacts/processes.snapshot
    awk '$2 ~ /^(mgmtd|zebra|bgpd|ospfd|staticd|bfdd|dhcpcd|mnexec|python3|ovs-vswitchd|ovsdb-server|tcpdump|named|knotd|dhcpd|dhcrelay|dhclient|kea-dhcp[46]|exabgp|krill|routinator)$/ { print }' /artifacts/processes.snapshot > /artifacts/processes.after
    test -s /artifacts/processes.after || break
    sleep 0.2
done
for f in /artifacts/*.after; do test ! -s "$f" || exit 3; done
echo "Cleanup verified"
exit "$rc"
"""


def remove_container(name):
    exists = subprocess.run(["podman", "container", "exists", name], timeout=20).returncode
    if exists == 0:
        subprocess.run(["podman", "stop", "--ignore", "--time", "10", name], timeout=20)
        subprocess.run(["podman", "rm", "--force", "--ignore", name], check=True, timeout=20)
    elif exists != 1:
        raise RuntimeError(f"cannot verify removal of {name}")


def replay(folder, lab, assisted, image, *, public_https=False):
    variant = lab + ("-assisted" if assisted else "")
    run = folder / variant
    run.mkdir()
    # Each variant owns its scenario and config sidecars. Only artifacts are writable inside Podman.
    plan = run / "plan"
    plan.mkdir()
    imported = folder / "catalog" / lab
    shutil.copy2(imported / "scenario.json", plan)
    configs = imported / "scenario.json.frr"
    if configs.exists():
        shutil.copytree(configs, plan / configs.name)
    helper = [sys.executable, folder / "verifier/tests" / LABS[lab]]
    args = [*helper, plan / "scenario.json", plan / "proof.json"]
    if lab in {"ospf-lab", "bgp-path-lab"}:
        args.append("--traceroute")
    if assisted:
        args.append("--allow-frr84-recovery")
    public_https = public_https and lab == "static-lab-nat"
    if public_https:
        args.append("--public-https")
    if record(run, "prepare", args):
        return {"status": "failed", "reason": "proof generation", "directory": variant}
    options = ["--traceroute"] if lab == "bgp-path-lab" else []
    if public_https:
        options.append("--public-https")
    return run_prepared(run, lab, image, public_https=public_https,
                        assertions=(*helper, *options) if lab != "ospf-lab" else ())


def run_prepared(run, lab, image, *, public_https=False, assertions=()):
    plan = run / "plan"
    artifacts = run / "artifacts"
    artifacts.mkdir()
    name = "iplab-verify-" + uuid4().hex
    args = ["podman", "run", "--name", name, "--pull=never", "--rm", "--init", "--privileged",
            "--network", "pasta" if public_https else "none", "-v", f"{plan}:/plan:ro", "-v", f"{artifacts}:/artifacts",
            "--entrypoint", "/bin/sh", image, "-ec", IN_CONTAINER, "verify", lab]
    dump(run / "command.json", args)
    try:
        rc = record(run, "runner", args, timeout=1020 if lab == "dns-lab" else 900)
    finally:
        remove_container(name)
    gone = subprocess.run(["podman", "container", "exists", name], timeout=20).returncode == 1
    inventories = [artifacts / f"{kind}.after" for kind in
                   ("namespaces", "veths", "bridges", "pathspaces", "processes")]
    if lab == "vlan-lab":
        inventories.append(artifacts / "ovs.after")
    cleanup = gone and all(path.is_file() and path.stat().st_size == 0 for path in inventories)
    event_file = artifacts / "live/events.jsonl"
    steps = json.loads((plan / "proof.json").read_text())["steps"]
    events = [json.loads(line) for line in event_file.read_text().splitlines()] if event_file.exists() else []
    successful = [e["index"] for e in events if e.get("event") == "step" and e.get("success") is True]
    complete = replay_events_complete(
        len(steps), successful,
        correct_start=bool(events) and events[0].get("event") == "start"
        and events[0].get("scenario") == lab,
        successful_finish=bool(events) and events[-1].get("event") == "finish"
        and events[-1].get("success") is True,
    )
    check = None
    if assertions:
        check = record(run, "assertions", [*assertions, "--check-run", artifacts / "live"])
    passed = rc == 0 and complete and cleanup and check in (0, None)
    return {"status": "passed" if passed else "failed", "runner_exit": rc,
            "expected_steps": len(steps), "successful_steps": len(successful),
            "complete_events": bool(complete), "assertions_exit": check, "cleanup_verified": cleanup,
            "container_removed": gone, "directory": run.name, "public_https": public_https}


def dns_diagnostic_replay(folder, image):
    run = folder / "dns-startup-diagnostics"
    plan = run / "plan"
    plan.mkdir(parents=True)
    fixture = folder / "catalog/dns-lab/missing-glue.json"
    scenario = plan / "scenario.json"
    importer = [sys.executable, folder / "verifier/import_iplab.py"]
    rc = record(run, "convert", [*importer, "convert", fixture, "--asset-root", folder / "source", "-o", scenario])
    if rc:
        return {"status": "failed", "reason": "missing-glue fixture conversion", "directory": run.name}
    proof = json.loads(scenario.read_text())
    proof["steps"].extend([
        {"node": "client1", "id": "missing-glue-referral", "command":
            "set -e; answer=$(dig @10.0.1.2 web.example.com A +norecurse +time=2 +tries=1 "
            "+noall +authority +additional); echo \"$answer\"; "
            "echo \"$answer\" | grep -E '^com[.][[:space:]]+[0-9]+[[:space:]]+IN[[:space:]]+NS[[:space:]]+ns[.]com[.]$'; "
            "! echo \"$answer\" | grep -E '^ns[.]com[.][[:space:]]+.*[[:space:]]A(AAA)?[[:space:]]'"},
        {"node": "client1", "id": "missing-glue-resolution", "timeout_secs": 20, "command":
            "set -e; answer=$(dig @10.0.5.2 web.example.com A +time=15 +tries=1 +noall +comments +answer); "
            "echo \"$answer\"; echo \"$answer\" | grep -F 'status: SERVFAIL'; "
            "echo \"$answer\" | grep -F 'ANSWER: 0,'"},
    ])
    dump(plan / "proof.json", proof)
    result = run_prepared(run, "dns-lab", image)
    live = run / "artifacts/live"
    event_file = live / "events.jsonl"
    evidence = [str(run / "runner.stderr"), str(event_file)]
    events = [json.loads(line) for line in event_file.read_text().splitlines()] if event_file.is_file() else []
    observations = {}
    for event in events:
        identifier = event.get("step_id")
        if identifier in ("dns-start-root1", "missing-glue-referral", "missing-glue-resolution") and event["success"] is True:
            stdout = live / "steps" / f"{event['index']:04}-attempt-{event['attempt']:04}.stdout"
            if stdout.is_file():
                observations[identifier] = stdout.read_text()
                evidence.append(str(stdout))
    warning = "delegation 'com.' to 'ns.com.' is missing a glue A or AAAA record"
    checks = {"startup_warning": warning in observations.get("dns-start-root1", ""),
              "replay_and_cleanup": result["status"] == "passed"}
    dump(run / "receipt.json", {"checks": checks, "artifacts": evidence})
    if result["status"] == "passed" and not checks["startup_warning"]:
        result.update(status="failed", reason="missing startup warning from root1")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["doctor", "catalog", "all", *LABS])
    parser.add_argument("--upstream", required=True, type=Path)
    parser.add_argument("--image", default="localhost/mininet-research:iplab-verify")
    parser.add_argument("--evidence", type=Path, help="new directory (required except for doctor)")
    args = parser.parse_args()
    upstream = args.upstream.resolve()
    if args.action == "doctor":
        print(json.dumps(doctor(upstream, args.image), indent=2))
        return 0
    if args.evidence is None:
        parser.error("--evidence must name a new directory")
    folder = args.evidence.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    report = {"upstream": PIN}
    snapshot_verifier(folder)
    if args.action != "catalog":
        report["doctor"] = doctor(upstream, args.image)
    snapshot(upstream, folder / "source")
    (folder / "catalog").mkdir()
    report["catalog"] = catalog(folder / "source", folder / "catalog")
    failed = any(row["status"] != "converted" for row in report["catalog"].values())
    dump(folder / "report.json", report)
    if args.action != "catalog":
        tests = record(folder, "importer-tests", [sys.executable, "-m", "unittest", "discover", "-v",
                                                 "-s", "scripts/tests", "-p", "test_import_iplab*.py"])
        report["importer_tests_exit"] = tests
        failed |= tests != 0
        report["replays"] = {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = {}
            for lab in LABS if args.action == "all" else [args.action]:
                if report["catalog"][lab]["status"] != "converted":
                    failed = True
                    continue
                for assisted in ([False, True] if lab == "bgp-path-lab" else [False]):
                    key = lab + ("-assisted" if assisted else "")
                    jobs[key] = pool.submit(replay, folder, lab, assisted, report["doctor"]["image"])
            for key, job in jobs.items():
                try:
                    result = job.result()
                except Exception as err:
                    result = {"status": "failed", "reason": str(err)}
                report["replays"][key] = result
                failed |= result["status"] != "passed"
    dump(folder / "report.json", report)
    print(json.dumps(report, indent=2))
    return int(failed)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"IPLab verification failed: {error}")
