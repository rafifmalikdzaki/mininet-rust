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
IMPORT = [sys.executable, str(ROOT / "scripts/import_iplab.py")]
PIN = "e7350122a5ea40490867be1294066708c4755336"
LABS = {
    "static-lab": "verify_iplab_static.py",
    "ospf-lab": "verify_iplab_ospf.py",
    "bgp-path-lab": "verify_iplab_bgp_path.py",
}
BLOCKERS = {
    "bgp-dc-lab": "vrfs", "bgp-isp-lab": "'transit'", "bgp-ispixp-lab": "'speaker'",
    "bgp-lab": "startup commands", "dhcp-lab": "dhcp", "dns-lab": "subinterfaces",
    "dnssec-lab": "subinterfaces", "nat-lab": "fields: nat", "secure-bgp-lab": "'speaker'",
    "static-lab-nat": "'nat'", "vlan-lab": "stp",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def output(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True).strip()


def record(folder, name, args):
    with (folder / (name + ".stdout")).open("w") as stdout, (folder / (name + ".stderr")).open("w") as stderr:
        return subprocess.run(args, cwd=ROOT, stdout=stdout, stderr=stderr).returncode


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
                        "examples/labs.json", "frr-config"], stdout=archive, check=True)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as assets:
            assets.extractall(dest, filter="data")


def catalog(source, folder):
    definitions = source / "examples/definitions"
    index = source / "examples/labs.json"
    rows = json.loads(index.read_text())
    names = [row["id"] for row in rows]
    require(len(set(names)) == len(rows) and set(names) == LABS.keys() | BLOCKERS.keys()
            and set(names) == {p.stem for p in definitions.glob("*.json")}, "catalog inventory drift")
    results = {}
    for row in rows:
        name = row["id"]
        out = folder / name
        out.mkdir()
        definition = definitions / (name + ".json")
        graph = json.loads(definition.read_text())["topology"]
        try:
            rc = record(out, "inspect", [*IMPORT, "inspect", definition, "--catalog", index])
            require(rc == 0, "inspect failed")
            info = json.loads((out / "inspect.stdout").read_text())
            require(info["example"] == name and info["node_count"] == len(graph["nodes"])
                    == row["node_count"] and info["link_count"] == len(graph["links"])
                    and info["catalog_protocols"] == row["protocols"], "preview disagrees with source")
            rc = record(out, "convert", [*IMPORT, "convert", definition, "--asset-root", source,
                                         "-o", out / "scenario.json"])
            log = (out / "convert.stderr").read_text().strip()
            if name in BLOCKERS:
                require(rc == 2 and BLOCKERS[name] in log and not (out / "convert.stdout").stat().st_size
                        and not list(out.glob("scenario.json*")), "expected clean unsupported diagnostic")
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
                require(record(out, "inspect-file", [*IMPORT, "inspect", definition,
                        "--catalog", index, "-o", preview]) == 0
                        and json.loads(preview.read_text()) == info, "file preview differs from stdout")
                require(record(out, "renamed", [*IMPORT, "convert", definition, "--asset-root",
                        source, "--name", "static-renamed"]) == 0, "stdout conversion failed")
                renamed = json.loads((out / "renamed.stdout").read_text())
                require(renamed == {**scenario, "name": "static-renamed"}, "renamed output differs")
                before = preview.read_bytes()
                require(record(out, "collision", [*IMPORT, "convert", definition, "--asset-root",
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
experiment-runner /plan/proof.json /artifacts/live || rc=$?
ip netns list > /artifacts/namespaces.after
ip -o link show type veth > /artifacts/veths.after
ip -o link show type bridge > /artifacts/bridges.after
find /etc/frr /run/frr -maxdepth 1 -name 'mnr-*' -print > /artifacts/pathspaces.after
ps -A -o pid=,comm= > /artifacts/processes.snapshot
test -s /artifacts/processes.snapshot
awk '$2 ~ /^(zebra|bgpd|ospfd|staticd|mnexec)$/ { print }' /artifacts/processes.snapshot > /artifacts/processes.after
for f in /artifacts/*.after; do test ! -s "$f" || exit 3; done
echo "Cleanup verified"
exit "$rc"
"""


def replay(folder, lab, assisted, image):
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
    helper = [sys.executable, ROOT / "scripts/tests" / LABS[lab]]
    args = [*helper, plan / "scenario.json", plan / "proof.json"]
    if lab in {"ospf-lab", "bgp-path-lab"}:
        args.append("--traceroute")
    if assisted:
        args.append("--allow-frr84-recovery")
    if record(run, "prepare", args):
        return {"status": "failed", "reason": "proof generation", "directory": variant}
    artifacts = run / "artifacts"
    artifacts.mkdir()
    name = "iplab-verify-" + uuid4().hex
    args = ["podman", "run", "--name", name, "--pull=never", "--rm", "--init", "--privileged",
            "--network", "none", "-v", f"{plan}:/plan:ro", "-v", f"{artifacts}:/artifacts",
            "--entrypoint", "/bin/sh", image, "-ec", IN_CONTAINER]
    dump(run / "command.json", args)
    try:
        rc = record(run, "runner", args)
    finally:
        exists = subprocess.run(["podman", "container", "exists", name]).returncode
        if exists == 0:
            subprocess.run(["podman", "rm", "-f", name], check=True)
        elif exists != 1:
            raise RuntimeError(f"cannot verify removal of {name}")
    cleanup = "Cleanup verified" in (run / "runner.stdout").read_text().splitlines()
    event_file = artifacts / "live/events.jsonl"
    steps = json.loads((plan / "proof.json").read_text())["steps"]
    events = [json.loads(line) for line in event_file.read_text().splitlines()] if event_file.exists() else []
    successful = {e["index"] for e in events if e.get("event") == "step" and e.get("success")}
    complete = (bool(events) and events[-1].get("event") == "finish" and events[-1].get("success")
                and successful == set(range(len(steps))))
    check = None
    if lab in {"bgp-path-lab", "static-lab"}:
        options = ["--traceroute"] if lab == "bgp-path-lab" else []
        check = record(run, "assertions", [*helper, "--check-run", artifacts / "live", *options])
    passed = rc == 0 and complete and cleanup and check in (0, None)
    return {"status": "passed" if passed else "failed", "runner_exit": rc,
            "expected_steps": len(steps), "successful_steps": len(successful),
            "complete_events": bool(complete), "assertions_exit": check, "cleanup_verified": cleanup}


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
    if args.action != "catalog":
        report["doctor"] = doctor(upstream, args.image)
    snapshot(upstream, folder / "source")
    (folder / "catalog").mkdir()
    report["catalog"] = catalog(folder / "source", folder / "catalog")
    failed = any(row["status"] == "failed" for row in report["catalog"].values())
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
