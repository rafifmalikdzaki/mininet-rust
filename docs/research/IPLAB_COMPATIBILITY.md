# Mininet-IPLab compatibility map

The first compatibility target is Mininet-IPLab's **Canvas v3 lab definition**. Translate it into the Rust research runner's scenario format and check the resulting lab with the same reachability, route, service, and teardown assertions used by our native scenarios. Keep the Rust runner as the execution backend.

The reference is IPLab commit `e7350122a5ea40490867be1294066708c4755336`. Its catalog contains **14 entries**, and the checkout contains **14 definitions with the same IDs**. Catalog node counts agree with the definitions. The authoring guide mentions 22 examples, so this inventory uses the files and catalog at the pinned commit. [Catalog](https://github.com/mininet-iplab/mininet-iplab/blob/e7350122a5ea40490867be1294066708c4755336/examples/labs.json) · [Definitions](https://github.com/mininet-iplab/mininet-iplab/tree/e7350122a5ea40490867be1294066708c4755336/examples/definitions) · [Authoring guide](https://github.com/mininet-iplab/mininet-iplab/blob/e7350122a5ea40490867be1294066708c4755336/docs/lab-authoring.md)

## What is different

| Area | Mininet-IPLab | Mininet Rust |
|---|---|---|
| Execution | Extends Python Mininet with routers, services, and a classroom server. The Canvas builder renders a Python lab. | Creates the network in Rust. The experiment runner takes ordered steps and records command results, PCAPs, FRR state, and teardown evidence. |
| Topology | Explicit node roles, stable node and interface IDs, per-endpoint ports and addresses, and optional VLANs, VRFs, and service attachments. | The scenario graph has hosts, switches, and explicit ports. Routers and services run in host namespaces. Configuration comes from typed steps or explicit commands. |
| Routing | A router can select multiple FRR protocols and use a combined config and persistent seed files. | Managed setup starts Zebra with staticd, ospfd, or bgpd per router. Existing native experiments exercise dual-stack eBGP, route withdrawal, ECMP, and VRF isolation. |
| Product | Live browser topology, terminals, packet decoding, lesson authoring, publishing, and group-specific configuration copies. | CLI, topology TUI, run monitor, and MCP. Rootless Podman supports unattended experiments, fault scheduling, and reproducible run evidence. |

The Rust scenario entry point is documented in `example/README.md`. [IPLab builder](https://github.com/mininet-iplab/mininet-iplab/blob/e7350122a5ea40490867be1294066708c4755336/mniplab/webserver/authoring_python.py)

## JSON and package compatibility

| Input | What it contains | Import treatment |
|---|---|---|
| `examples/definitions/*.json` | Canvas schema v3 with `topology.nodes`, `topology.links[].ends`, address family, persistence, and sometimes a checkout-relative `seeds` directory. | Read first. Preserve IDs, ports, names, address family, and interface-to-node associations. Read static and managed routing seeds from the explicitly supplied upstream checkout. |
| Exported Canvas `definition.json` | Canvas topology plus catalog metadata, layout, and optional Code section. | Support the same declarative subset. Carry layout and catalog metadata separately from execution. Reject active Code sections during conversion. |
| Native archive | `iplab-package.json` uses format `mininet-iplab` and **package version 1**. It carries a definition, asset roles, generated files, and optional lesson material. | Add a package reader after the first importer. Verify version, safe relative paths, inventory, and applicable hashes. Route Canvas documents into the same importer. |
| `examples/labs.json` and `examples/layouts/*.json` | Catalog inventory and display coordinates. | Use for discovery and display. The topology and protocol configuration come from the Canvas definition and its assets. |
| Python-source package | The script is the authored source. The portable definition contains metadata rather than equivalent Canvas topology. | Identify this mode and require a Canvas definition or an explicit future migration path. Importing JSON should never execute Python source, generated scripts, arbitrary startup commands, or host file references. |

[IPLab schema](https://github.com/mininet-iplab/mininet-iplab/blob/e7350122a5ea40490867be1294066708c4755336/mniplab/webserver/authoring.py#L89) · [Package writer and reader](https://github.com/mininet-iplab/mininet-iplab/blob/e7350122a5ea40490867be1294066708c4755336/mniplab/webserver/authoring_package.py#L24)

The compiler should return a runnable scenario only when every requested behavior is supported. For an unsupported capability, return a diagnostic with the source field and node or interface ID. Keep preview and execution separate. Preserve upstream author and license notices if we distribute copied example definitions, configs, or guide text. [Upstream license](https://github.com/mininet-iplab/mininet-iplab/blob/e7350122a5ea40490867be1294066708c4755336/LICENSE)

The importer retains names that the Rust runner accepts and uses the source IDs to match link endpoints. Keep the source JSON beside the native scenario. The broader importer needs a deterministic namespace-name mapping for longer names and names with hyphens, plus an import manifest that preserves authored display names and interface IDs for the UI and diagnostics.

## Example-by-example porting order

Counts refer to the pinned Canvas definitions. The order reflects shared implementation work and research value. All 14 are inspectable. Three are convertible and live verified under rootless Podman.

| Order | IPLab example | Nodes / links | Reuse and remaining work | Acceptance |
|---:|---|---:|---|---|
| 1 | `static-lab` | 4 / 3 | **Live verified.** Preserves dual-stack endpoint addresses and host gateways and translates static FRR seed routes. | IPv4 and IPv6 echo work in both directions. Use the authored topology and explicit ports. |
| 2 | `ospf-lab` | 18 / 18 | **Live verified.** Imports one managed FRR OSPF seed per router and maps plain switches to native Linux bridges. | Nine expected adjacencies reach Full across backbone area 0 and areas 1–3. All 24 ordered cross-area client pings pass. |
| 3 | `bgp-path-lab` | 8 / 9 | **Live verified.** Imports all four seed configs into managed IPv4 BGP. | All five sessions establish. Both edge routers learn both paths for each remote customer prefix. Router ID, LOCAL_PREF, MED, multipath failover and recovery, and all eight directional client pings are checked. |
| 4 | `vlan-lab` | 8 / 8 | Reuse OVS, VLAN, and redundant fabric scenarios. Map access/trunk ports, tagged subinterfaces, RSTP, and switch priority. | VLAN isolation and routed access match the definition. Failover uses the remaining trunk. |
| 5 | `bgp-lab` | 15 / 18 | Add simultaneous OSPF and BGP under one router lifecycle. Model trusted startup behavior explicitly or substitute declarative equivalents for the shipped fixture. | Internal and external sessions converge across the three ASes with expected path policy. |
| 6 | `bgp-dc-lab` | 10 / 13 | Reuse Clos, BGP, and VRF-lite. Bind links to imported VRFs and preserve FRR route-server behavior. | Expected routes appear in each VRF and tenant isolation holds. |
| 7 | `static-lab-nat` | 4 / 3 | Add a typed gateway role. Validate first against a simulated upstream in the rootless container. | Both client subnets route to the approved upstream. External connectivity requires an explicit run option. |
| 8 | `nat-lab` | 9 / 8 | Extend the gateway with the declared SNAT, port forwarding, static mappings, and uplink selection. | Translation and return traffic match the lesson's allowed and denied flows. |
| 9 | `dns-lab` | 7 / 6 | Reuse the managed-service and cleanup pattern from VRF-lite DNS. Add authoritative hierarchy, primary/secondary transfer, and recursive caching. | Recursion, cache behavior, zone transfer, and SOA expiry are observable. |
| 10 | `dhcp-lab` | 10 / 9 | Add managed Kea, DHCP clients, relay, IPv6 router advertisements, and explicit interface/MAC handling. | Direct and relayed leases and expected RA outcomes appear on the intended subnets. |
| 11 | `dnssec-lab` | 7 / 6 | Depend on DNS support. Add signed zones, trust anchors, and a validating resolver. | Validation, authenticated denial, and rollover match the lesson. |
| 12 | `bgp-ispixp-lab` | 21 / 23 | Add managed ExaBGP speakers and a transit gateway to the BGP route-server support. | Expected AS paths and announcements form through the IXP. |
| 13 | `bgp-isp-lab` | 16 / 17 | Combine ExaBGP, transit/NAT, and multi-daemon FRR. Add BFD and reproduce the fixture's startup effects declaratively. | Both ISPs learn the intended routes and the expected recovery path remains available. |
| 14 | `secure-bgp-lab` | 8 / 8 | Add isolated RPKI CA/validator services, RTR, and FRR route-validation telemetry after speakers work. | Validation distinguishes the fixture's valid, invalid, and unknown routes. Preserve evidence of policy acceptance and rejection. |

Docker-image hosts are a separate IPLab capability. None of the 14 pinned definitions declare a container host. Cover that role with an explicit fixture when a lab needs an image-based workload.

## Implementation sequence

1. **Prove import with the static lab.** Inspect all 14 definitions, lower the supported static subset, and run the emitted scenario through `experiment-runner --validate` and rootless Podman. Assert bidirectional IPv4 and IPv6 reachability, preserved addressing and ports, and cleanup.
2. **Extend the runner where the next fixtures need it.** Add seed handling for OSPF and BGP, then VLAN/RSTP, multi-protocol FRR, and per-VRF attachment. Add one rootless acceptance fixture per example. Use the existing event, PCAP, and telemetry formats for comparison.
3. **Add services as managed processes.** Start with gateways and DNS, then DHCP, DNSSEC, ExaBGP, and RPKI. Each service needs readiness, teardown, bounded evidence, and a clear outcome when a package dependency is unavailable.
4. **Recreate the lab workflow over the same definitions.** Build a single-user preview/start/stop workflow with live topology, terminals, and packet inspection. Then add versioned publishing and per-group runs and configuration copies. Keep schematic layout and lesson files portable across emulators.

Track each example as **inspectable**, **convertible**, or **live verified**. Keep the original definition and source revision alongside the generated native scenario and check results. Use the existing monitor and MCP where they already cover the user's workflow.

## Verify compatibility against the catalog

From the repository root, run `.agents/skills/verify/drive.py catalog --upstream ../mininet-iplab --evidence runs/iplab-catalog`. Use `all` with the current research image to replay each supported lesson under rootless Podman. The project-local `verify` skill documents the image build and the output layout. Each invocation requires a fresh evidence directory.

## Run the static compatibility pilot

From the compatibility worktree with `experiment-runner` built, point the importer to a checkout of the pinned IPLab source:

```sh
iplab=/path/to/mininet-iplab
mkdir -p runs
python3 scripts/import_iplab.py inspect "$iplab/examples/definitions/static-lab.json" \
  --catalog "$iplab/examples/labs.json"
python3 scripts/import_iplab.py convert "$iplab/examples/definitions/static-lab.json" \
  --asset-root "$iplab" -o runs/static-iplab.json
target/debug/experiment-runner --validate runs/static-iplab.json
```

The pilot emits a native scenario for the static host/router subset and reads static routes as data. It emits typed static routes for managed Zebra and staticd, which reinstall routes when a link returns. Use the router pathspace with vtysh, for example `vtysh -N mnr-static-lab-r1` on r1. Interactive FRR configuration saves and per-group copies are later work. Use separate research steps to assert connectivity or inject a fault.

All 14 pinned definitions are inspectable. The static pilot validated four nodes and three links. A rootless replay passed all four directional IPv4 and IPv6 checks with 3/3 replies each. The container's post-run inventory showed zero remaining named network namespaces or veth interfaces.


## Replay the pinned OSPF lab under rootless Podman

The importer preserves the authored ports, router IDs, areas, and summaries. It
sets IPv4 forwarding, stages Zebra and ospfd through the runner, and uses Linux
bridges for the three plain switches. Seeded timers are authoritative. For
inline OSPF configurations, Canvas `fast_timers` applies hello 1 s and dead
3 s before any explicitly configured timers. Keep the generated `.json.frr`
directory beside the scenario JSON.

Run from the repository root. Build the research image once for both routing
replays, or use an already loaded image by setting `image` to its tag.

```sh
image=localhost/mininet-research:iplab
podman build -f example/Dockerfile -t "$image" .
```

The following commands extract the pinned upstream assets into a fresh replay directory.

```sh
iplab=/path/to/mininet-iplab
rev=e7350122a5ea40490867be1294066708c4755336
mkdir -p runs
work=$(mktemp -d "$PWD/runs/iplab-ospf.XXXXXX")
mkdir "$work/source"
git -C "$iplab" archive "$rev" LICENSE examples/definitions/ospf-lab.json \
  frr-config/ospf-lab | tar -x -C "$work/source"
printf '%s\n' "$rev" > "$work/source/revision.txt"
python3 scripts/import_iplab.py convert "$work/source/examples/definitions/ospf-lab.json" \
  --asset-root "$work/source" -o "$work/ospf-lab.json"
python3 scripts/tests/verify_iplab_ospf.py "$work/ospf-lab.json" "$work/ospf-lab-verify.json" --traceroute
podman run --rm --network none -v "$work:/runs" \
  --entrypoint /usr/local/bin/experiment-runner "$image" --validate /runs/ospf-lab-verify.json
podman run --rm --init --privileged --network none -v "$work:/runs" \
  --entrypoint /bin/sh "$image" -ec '
    rc=0
    experiment-runner /runs/ospf-lab-verify.json /runs/live || rc=$?
    test -z "$(ip netns list)"
    test -z "$(ip -o link show type veth)"
    test -z "$(ip -o link show type bridge)"
    test -z "$(find /etc/frr /run/frr -maxdepth 1 -name "mnr-ospf-lab-*" -print)"
    if pgrep -ax "zebra|ospfd"; then exit 1; fi
    echo "OSPF namespaces, veths, bridges, daemons and pathspaces cleaned"
    exit "$rc"
  '
```

The verification scenario checks both directions of all nine Full adjacencies,
the expected 2-Way state between non-designated routers on the same LAN,
hello and dead timers, passive client interfaces, and both remote area
summaries on all nine routers. It sends three pings for each of 24 ordered
cross-area client pairs. The runner records step output, FRR state, and
teardown under `$work/live`.

## Replay the pinned BGP path lab under rootless Podman

The importer preserves the authored IPv4 peer addresses, AS numbers, router
IDs, prefix lists, route maps, advertisements, and maximum-path settings.
It starts Zebra and bgpd through the runner. Keep the generated `.json.frr`
directory beside the scenario JSON.

```sh
iplab=/path/to/mininet-iplab
rev=e7350122a5ea40490867be1294066708c4755336
mkdir -p runs
work=$(mktemp -d "$PWD/runs/iplab-bgp.XXXXXX")
mkdir "$work/source"
git -C "$iplab" archive "$rev" LICENSE examples/definitions/bgp-path-lab.json \
  frr-config/bgp-path-lab | tar -x -C "$work/source"
printf '%s\n' "$rev" > "$work/source/revision.txt"
python3 scripts/import_iplab.py convert "$work/source/examples/definitions/bgp-path-lab.json" \
  --asset-root "$work/source" -o "$work/bgp-path-lab.json"
python3 scripts/tests/verify_iplab_bgp_path.py \
  "$work/bgp-path-lab.json" "$work/bgp-path-verify.json" --traceroute
podman run --rm --init --privileged --network none -v "$work:/runs" \
  --entrypoint /bin/sh "$image" -ec '
    experiment-runner --validate /runs/bgp-path-verify.json
    rc=0
    experiment-runner /runs/bgp-path-verify.json /runs/live || rc=$?
    test -z "$(ip netns list)"
    test -z "$(ip -o link show type veth)"
    test -z "$(find /etc/frr /var/run/frr -maxdepth 1 -name "mnr-bgp-path-lab-*")"
    for daemon in bgpd zebra mnexec; do
      if pgrep -ax "$daemon"; then exit 1; fi
    done
    echo "BGP namespaces, veths, daemons and pathspaces cleaned"
    exit "$rc"
  '
python3 scripts/tests/verify_iplab_bgp_path.py --check-run "$work/live" --traceroute
```

The verifier checks all ten directional neighbor advertisements, both expected
AS paths to each remote prefix, r2 as the router-ID tie-break winner, r3 as the
LOCAL_PREF winner, and the split across r2 and r3 after applying MED. It checks
the Linux forwarding table when enabling ECMP and after dropping an r4 link,
then verifies reachability over the survivor and sends three pings for each of
the eight ordered host pairs across the transit AS. The stock replay received
three replies per pair and left no lab-owned interfaces or FRR processes.

Imported BGP routers configure Zebra to write inline kernel next hops. The strict replay checks that Linux restores both hops after the link comes up and returns to one hop after the policy reset. Earlier converted scenarios used kernel next-hop groups. On FRR 8.4.4 these could stay stale after Zebra converged. For those saved scenarios the helper retains `--allow-frr84-recovery`, which records and conditionally repairs the stale group during verification.
