#!/usr/bin/env python3
"""Run pinned IPLab procedures through the importer and rootless research CLI."""

import argparse
from collections import Counter
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

import iplab_guides
from iplab_verdict import guide_complete

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("iplab_driver", ROOT / ".agents/skills/verify/drive.py")
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
DEFAULT_IMAGE = "localhost/mininet-research:iplab-procedures"
BUILD_INPUTS = ["Cargo.toml", "Cargo.lock", "rust-toolchain.toml", ".dockerignore",
                "crates", "example", "apps", "bindings"]
RUNTIME_RECIPES = {"bgp-dc-lab": "frr105", "secure-bgp-lab": "rpki"}


def image_for_run(folder, override):
    if override:
        return override
    # Key the image to build inputs, including staged and untracked source.
    names = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", *BUILD_INPUTS],
        cwd=ROOT).split(b"\0")
    digest = hashlib.sha256()
    for name in sorted(set(filter(None, names))):
        path = ROOT / os.fsdecode(name)
        if path.is_file():
            digest.update(name + b"\0")
            digest.update(path.stat().st_mode.to_bytes(4, "big"))
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    label = "org.mininet-rust.iplab.inputs"
    fingerprint = digest.hexdigest()
    image = f"{DEFAULT_IMAGE}-{fingerprint[:16]}"
    inspect = subprocess.run(["podman", "image", "inspect", image], capture_output=True, text=True)
    if inspect.returncode == 0:
        data = json.loads(inspect.stdout)[0]
        if (data.get("Labels") or {}).get(label) == fingerprint:
            return data["Id"]
    status = driver.output("git", "status", "--porcelain", "--", *BUILD_INPUTS)
    bases = ("docker.io/library/rust:1-bookworm", "docker.io/library/debian:bookworm")
    have_bases = all(subprocess.run(["podman", "image", "exists", base]).returncode == 0
                     for base in bases)
    pull_policy = "never" if have_bases else "missing"
    args = ["podman", "build", f"--pull={pull_policy}", "--label", f"{label}={fingerprint}",
            "--build-arg", "SOURCE_REVISION=" + driver.output("git", "rev-parse", "HEAD"),
            "--build-arg", "SOURCE_DIRTY=" + str(bool(status)).lower(), "-t", image,
            "-f", "example/Dockerfile", "."]
    if driver.record(folder, "image-build", args):
        raise ValueError("image build failed (see image-build.stderr)")
    return image


def image_for_lab(folder, lab, base):
    recipe = RUNTIME_RECIPES[lab]
    dockerfile = ROOT / "example" / f"Dockerfile.{recipe}"
    base_id = driver.output("podman", "image", "inspect", "--format", "{{.Id}}", base)
    # A derived image is valid only for this exact base and recipe.
    fingerprint = hashlib.sha256(base_id.encode() + dockerfile.read_bytes()).hexdigest()
    image = f"{DEFAULT_IMAGE}-{recipe}-{fingerprint[:16]}"
    if subprocess.run(["podman", "image", "exists", image], cwd=ROOT).returncode != 0:
        args = ["podman", "build", "--pull=never", "--build-arg", f"BASE_IMAGE={base_id}",
                "-t", image, "-f", dockerfile, "."]
        if driver.record(folder, f"image-build-{recipe}", args):
            raise ValueError(f"{recipe} image build failed (see image-build-{recipe}.stderr)")
    return image


def save(folder, report):
    driver.dump(folder / "report.json", report)
    lines = ["# IPLab procedure verification", "", f"Upstream `{driver.PIN}`", ""]
    totals = Counter()
    for row in report["labs"].values():
        totals.update(row["counts"])
    if totals:
        lines += ["Procedures covered by this run", ""]
        lines += [f"- {count} {status}" for status, count in sorted(totals.items())]
        lines.append("")
    for reason in report["errors"]:
        lines.extend([reason, ""])
    for lab, row in report["labs"].items():
        lines += [f"## {lab}", "", f"{row['status']} — {row['reason']}", ""]
        if row["category"]:
            lines += [f"Finding **{row['category']}**", ""]
        for section in row["sections"]:
            guide = section["source"]
            heading = (f"https://github.com/mininet-iplab/mininet-iplab/blob/{driver.PIN}/"
                       f"{guide}#L{section['line']}")
            actions = [proc for proc in section["procedures"] if proc["actionable"]]
            if not actions:
                lines.append(f"- [{section['title']}]({heading}) — {section['kind']}")
                continue
            lines.append(f"- [{section['title']}]({heading})")
            for proc in actions:
                reference = heading.rsplit("#L", 1)[0] + f"#L{proc['line']}"
                links = []
                for entry in proc.get("evidence", []):
                    files = ([entry["stdout"]] if "stdout" in entry else []) + entry.get("artifacts", [])
                    for filename in files:
                        path = Path(filename)
                        if path.is_file():
                            label = entry["step_id"] if filename == entry.get("stdout") else path.name
                            links.append(f"[{label}](<{os.path.relpath(path, folder)}>)")
                evidence = " · " + " · ".join(dict.fromkeys(links)) if links else ""
                lines.append(f"  - [`{proc['id']}`]({reference}) **{proc['status']}**. "
                             f"{proc.get('reason', '')}{evidence}")
        lines.append("")
    lines += ["Full command results, guide references and replay evidence paths are in [report.json](report.json).", ""]
    (folder / "report.md").write_text("\n".join(lines))


def launch(lab, folder, report, sections):
    expected = [proc["id"] for section in sections for proc in section["procedures"]
                if proc["actionable"]]
    catalog = report["catalog"][lab]
    variants = {}
    runtime = (report["lab_runtimes"].get(lab) if lab in report["lab_images"] else report.get("doctor"))
    if catalog["status"] == "converted" and lab in driver.LABS and runtime:
        if lab == "dns-lab":
            try:
                variants["startup-diagnostics"] = driver.dns_diagnostic_replay(folder, runtime["image"])
            except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as err:
                variants["startup-diagnostics"] = {"status": "failed", "reason": str(err)}
        for assisted in ([False, True] if lab == "bgp-path-lab" else [False]):
            name = "assisted" if assisted else "strict"
            try:
                variants[name] = driver.replay(folder, lab, assisted, runtime["image"],
                                               public_https=report["public_https"])
            except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as err:
                variants[name] = {"status": "failed", "reason": str(err)}
    strict = variants.get("strict", {})
    category = None
    passed = strict.get("status") == "passed"
    if catalog["status"] != "converted":
        category = "incompatibility" if catalog["status"] == "unsupported" else "CLI discrepancy"
        reason = catalog.get("diagnostic", catalog.get("reason", "conversion failed"))
    elif lab not in driver.LABS:
        category = "verification gap"
        reason = "No live lesson driver"
    elif not strict:
        category = "environment issue"
        reason = "Runtime prerequisites failed"
    elif not passed:
        category = "runtime or verification failure"
        reason = strict.get("reason", "Strict replay failed; inspect runner and assertions logs")
    else:
        reason = "Strict replay and teardown passed"
    live = folder / lab / "artifacts/live"
    if (live / "events.jsonl").is_file():
        try:
            sections = iplab_guides.attach_evidence(sections, live, passed,
                                                    teardown_verified=strict.get("cleanup_verified") is True,
                                                    public_https=strict.get("public_https") is True)
        except (ValueError, OSError, KeyError) as err:
            reason += f"; invalid replay artifacts: {err}"
            passed = False
    counts = Counter()
    observed = []
    for section in sections:
        for proc in section["procedures"]:
            if not proc["actionable"]:
                continue
            if not strict:
                proc["status"] = "NOT VERIFIED" if catalog["status"] != "converted" else "INCONCLUSIVE"
                proc["reason"] = reason
            counts[proc["status"]] += 1
            observed.append((proc["id"], proc["status"]))
    verified = guide_complete(expected, observed, strict_passed=passed,
                              teardown_verified=strict.get("cleanup_verified"))
    if passed and not verified:
        category = "guide procedure gap"
        reason += "; guide coverage incomplete"
    return {"status": "VERIFIED" if verified else ("INCONCLUSIVE" if not strict and
            catalog["status"] == "converted" else "NOT VERIFIED"), "reason": reason,
            "category": category, "variants": variants, "sections": sections, "counts": dict(counts)}


def prepare_lab(folder, lab, source):
    assets = folder / "plan"
    assets.mkdir()
    scenario = assets / "scenario.json"
    args = [sys.executable, folder / "verifier/import_iplab.py", "convert", source / f"examples/definitions/{lab}.json",
            "--asset-root", source, "-o", scenario]
    converted = subprocess.run(args, cwd=ROOT)
    if converted.returncode:
        raise ValueError(f"{lab}: conversion failed")
    return scenario


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", nargs="?", default="all", choices=["all", *sorted(driver.LABS)])
    parser.add_argument("--upstream", type=Path, default=os.environ.get("IPLAB_UPSTREAM", ROOT.parent / "mininet-iplab"))
    parser.add_argument("--image", default=os.environ.get("IPLAB_IMAGE"), help="explicit research image override")
    parser.add_argument("--lab-image", metavar="LAB=IMAGE", action="append", default=[],
                        help="override the OCI image for one lab; may be repeated")
    parser.add_argument("--public-https", action="store_true", default=os.environ.get("IPLAB_PUBLIC_HTTPS") == "1",
                        help="exercise the static NAT guide's public example.com HTTPS step")
    parser.add_argument("--list", action="store_true", help="list pinned catalog IDs and exit")
    parser.add_argument("--launch", action="store_true", help="run the imported lab without lesson checks")
    parser.add_argument("--hold-secs", type=int, default=0, help="keep the launched lab up for N seconds")
    args = parser.parse_args()
    if args.list:
        print("\n".join(sorted(driver.LABS)))
        return 0
    if args.launch and (args.lab == "all" or not 0 <= args.hold_secs <= 3600):
        parser.error("--launch needs one lab and a hold duration from 0 to 3600 seconds")
    lab_images = {}
    for value in args.lab_image:
        lab, _, image = value.partition("=")
        if lab not in driver.LABS or not image or lab in lab_images:
            parser.error("--lab-image requires a supported lab and a nonempty image, once per lab")
        lab_images[lab] = image
    parent = ROOT / "runs/iplab"
    parent.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="run-", dir=parent))
    print(f"Evidence: {folder}", flush=True)
    report = {"upstream": driver.PIN, "selection": args.lab, "public_https": args.public_https,
              "errors": [], "labs": {}, "lab_images": lab_images, "lab_runtimes": {}}
    try:
        upstream = args.upstream.resolve()
        driver.snapshot_verifier(folder)
        driver.snapshot(upstream, folder / "source")
        if args.launch:
            scenario = prepare_lab(folder, args.lab, folder / "source")
            override = lab_images.get(args.lab, args.image)
            image = image_for_run(folder, override)
            if override is None and args.lab in RUNTIME_RECIPES:
                image = image_for_lab(folder, args.lab, image)
            runtime = driver.doctor(upstream, image)
            artifacts = folder / "artifacts"
            artifacts.mkdir()
            name = f"iplab-launch-{folder.name}"
            # Let the research image start its dependencies before the runner.
            command = ["podman", "run", "--name", name, "--pull=never", "--rm", "--init",
                       "--privileged", "--network", "none", "-v", f"{scenario.parent}:/plan:ro",
                       "-v", f"{artifacts}:/artifacts", runtime["image"], "/plan/scenario.json",
                       "/artifacts/live", "--hold-secs", str(args.hold_secs)]
            driver.dump(folder / "command.json", command)
            print(f"Artifacts: {artifacts / 'live'}", flush=True)
            try:
                return subprocess.run(command, cwd=ROOT).returncode
            finally:
                driver.remove_container(name)
        guides = iplab_guides.inventory(folder / "source")
        selected = list(guides) if args.lab == "all" else [args.lab]
        (folder / "catalog").mkdir()
        report["catalog"] = driver.catalog(folder / "source", folder / "catalog", selected=selected)
        converted = {lab for lab, row in report["catalog"].items() if row["status"] == "converted"}
        auto = converted.intersection(RUNTIME_RECIPES).difference(lab_images) if args.image is None else set()
        base = None
        if converted.difference(lab_images):
            try:
                base = image_for_run(folder, args.image)
                if converted.difference(lab_images, auto):
                    report["doctor"] = driver.doctor(upstream, base)
            except (OSError, ValueError, subprocess.SubprocessError) as err:
                report["errors"].append(str(err))
        for lab in sorted(auto):
            # Keep failed profile preparation from falling back to an incorrect runtime.
            lab_images[lab] = None
            if base is not None:
                try:
                    lab_images[lab] = image_for_lab(folder, lab, base)
                except (OSError, ValueError, subprocess.SubprocessError) as err:
                    report["errors"].append(f"{lab}: {err}")
        for lab in sorted(converted.intersection(lab_images)):
            if lab_images[lab] is None:
                continue
            try:
                report["lab_runtimes"][lab] = driver.doctor(upstream, lab_images[lab])
            except (OSError, ValueError, subprocess.SubprocessError) as err:
                report["errors"].append(f"{lab}: {err}")
        if set(selected) != report["catalog"].keys():
            raise ValueError("guide and catalog selections differ")
        for lab in selected:
            report["labs"][lab] = launch(lab, folder, report, guides[lab])
            row = report["labs"][lab]
            print(f"{lab}: {row['status']} — {row['reason']}", flush=True)
            save(folder, report)
    except KeyboardInterrupt:
        report["errors"].append("Interrupted")
        return 130
    except (OSError, KeyError, RuntimeError, ValueError, subprocess.SubprocessError) as err:
        report["errors"].append(str(err))
        print(err, file=sys.stderr)
    finally:
        if not args.launch:
            save(folder, report)
    return int(bool(report["errors"]) or not report["labs"]
               or any(row["status"] != "VERIFIED" for row in report["labs"].values()))


if __name__ == "__main__":
    def interrupt(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    sys.exit(main())
