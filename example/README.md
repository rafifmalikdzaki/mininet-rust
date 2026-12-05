# Rust Mininet research experiments

The runner constructs an arbitrary `mn-topo` graph and starts it with `mn-net`. Hosts (including routers) have separate Linux network namespaces; switch nodes are real Open vSwitch bridges by default (LinuxBridge remains available explicitly). Scenario commands execute as root. Do not run untrusted scenarios: commands are unrestricted shell code and a privileged container has substantial host privileges. Never mount sensitive host paths into it.

## Prerequisites and launch

Use Linux with network namespace, veth and OVS kernel support, Docker or rootless Podman, and permission to start a privileged container. Rootless Podman cannot load the OVS kernel module; the host must already provide it. The image includes FRRouting, Open vSwitch, iproute2, ping, iperf3, tcpdump, the Rust `mnexec`, `mnr`, and the experiment runner. The entrypoint starts OVS before the scenario. Build from the repository root:

```sh
docker build -f example/Dockerfile -t mininet-research .
mkdir -p runs
docker run --rm --init --privileged --network none -v "$PWD/runs:/runs" \
  mininet-research /scenarios/ospf.json /runs/ospf-001
```

Rootless Podman equivalent (the image can be built with Docker and loaded with `docker save ... | podman load`):

```sh
podman run --rm --init --privileged --network none -v "$PWD/runs:/runs" \
  mininet-research /scenarios/ospf.json /runs/ospf-001
```

Choose a **new** run directory for every invocation. To run a custom scenario, mount it read-only, e.g. `-v "$PWD/my-scenario.json:/scenario.json:ro"` and pass `/scenario.json /runs/my-run-001`. The container is disposable; its processes and network state are not intended to persist after the run. `--init` forwards signals and reaps orphaned daemon processes. Monitoring integration is in `example/monitoring/`. Container execution needs the host's kernel networking capabilities; failure to create namespaces or interfaces is an error, not a simulated run.

On systems without the OVS module, run host-only presets such as `clos-ebgp.json` with `--entrypoint /usr/local/bin/experiment-runner` before the image name to skip OVS startup.

The new run directory and its artifacts inherit the numeric owner and group of the run directory's parent, so a bind-mounted `/runs` should be owned by the researcher who will read the results. Copied FRR files keep their original permission modes; new artifacts respect the process umask. Ownership is assigned as artifacts are created, including live event and telemetry files. If the container cannot assign the parent's numeric IDs (for example, due to user-namespace mappings), the runner fails rather than silently leaving inaccessible artifacts. Use a real directory, not a symlink, as the run parent.

Append `--hold-secs 120` after the run directory to retain the network for two minutes after the scenario checks, while collecting repeated telemetry. The default is zero; a run never holds indefinitely. Sampling also runs after startup and after each command attempt. A sample cycle can take longer than a second, and no background sample is taken during a long-running command.

## Presets

Choose a file under `/scenarios/` in the container:

| File | Research scenario |
|---|---|
| `ospf.json` | Two OSPF routers, adjacency, route installation and reachability |
| `isis.json` | Two IS-IS routers, adjacency, route installation and reachability |
| `bgp.json` | eBGP peering between two autonomous systems |
| `bgp-withdraw.json` | Reduced D08 with default-only hub exports and in-session spoke prefix withdrawal and restoration |
| `vlan.json` | Two VLANs with connectivity and isolation checks (legacy LinuxBridge) |
| `vlan-ovs.json` | Same VLAN checks with real OVS access ports |
| `multi-tenant-ovs.json` | Three sites/tenants on OVS, full isolation matrix |
| `multi-tenant-fault-ovs.json` | OVS multi-tenant trunk failure and recovery |
| `ospf-ovs.json` | OSPF adjacency and routes through an OVS switch |
| `dual-home-ovs.json` | Active-backup bond across two OVS ports |
| `clos-l2-ovs.json` | Redundant leaf-spine OVS fabric with STP |
| `ring-isis.json` | Six-router ring with chords, IS-IS, ECMP, and a link cut |
| `ring-isis-netem.json` | D07 ring with typed egress delay and loss, alternate-path reachability, and restoration |
| `clos-ebgp.json` | L3 leaf/spine eBGP, ECMP, and an uplink failure |
| `ospf-multi-area.json` | Reduced D02 with areas 0, 1 and 2, inter-area routes and bidirectional client reachability |
| `d11-ipv6-anycast.json` | Reduced D11 with IPv4 and IPv6 eBGP sessions and two IPv6 anycast sites |
| `vrf-lite.json` | Two PEs, two tenants, overlapping prefixes, VRF isolation |
| `vrf-lite-dns.json` | VRF isolation with a shared authoritative DNS route added and withdrawn |
| `multi-tenant.json` | Three sites and three isolated tenants using overlapping addresses |
| `multi-tenant-fault.json` | Multi-tenant topology with trunk failure and recovery |

The `switch` field selects the switch implementation for `switch` nodes. It defaults to `ovs,failMode=standalone`; use `"switch":"lxbr"` for legacy LinuxBridge commands. New scenarios should use OVS and configure ports with `ovs-vsctl` (VLAN tags/trunks) rather than `bridge vlan`.

For a live read-only terminal, start a run with `--hold-secs 120`, then run
`cargo run --manifest-path example/tui/Cargo.toml -- runs/ospf-001` from a
second terminal. The [monitoring guide](monitoring/README.md) covers the
optional Prometheus, Grafana, Alloy and Loki stack.

### D09 routed torus

Generate the 4×4 experiment and 6×6 scale preview from the repository root.
Choose new output directories for each invocation.

```sh
python3 scripts/generate_torus.py 4 runs/torus-4x4-plan
python3 scripts/generate_torus.py 6 runs/torus-6x6-plan
cargo run -p experiment-runner -- --validate runs/torus-4x4-plan/scenario.json
cargo run -p experiment-runner -- --validate runs/torus-6x6-plan/scenario.json
```

The 4×4 plan has 16 routers, 16 servers, and 48 links. The 6×6 plan has 36
routers, 36 servers, and 108 links. Every router has one access link and four
fabric links, including connections that wrap at the row and column edges.
The generator writes one typed OSPF config per router under `frr/`, alongside
the scenario.

Use the runner entrypoint directly for the router-only 4×4 live experiment
in rootless Podman. The image needs the current runner, FRR, and `mnexec`.

```sh
podman run --rm --init --privileged --network none \
  --entrypoint /usr/local/bin/experiment-runner \
  -v "$PWD/runs/torus-4x4-plan:/plan:ro" -v "$PWD/runs:/runs" \
  mininet-research /plan/scenario.json /runs/torus-4x4-001
```

The scenario waits for four Full OSPF neighbors on `r00` and records the
kernel route towards `s01`. It probes all 240 directional server pairs,
cuts the east fabric link at `r00`, then checks for three Full neighbors and
the new route via one of the surviving fabric interfaces. It repeats all 240
probes. Look for `before` and `after` per-pair results and the two route
checks in the step stdout files. Use the 6×6 plan for a count and configuration
preview.

The broader validation report, scenario complexity map, research plans, and
real-switch/rootless evidence live under `docs/research/` (built into the
Sphinx docs as the “Research program” section). See `ROADMAP.md` for the next
designs and benchmarks.

### Shared DNS across VRFs

`vrf-lite-dns.json` requires Linux VRF support on the host. It adds one BIND
server to the two-tenant topology with a separate service link from each of
`p1`'s VRFs. Clients `a2` (`10.20.2.2`) and `b2` (`10.20.2.3`) query
`catalog.d03.test.` on `10.99.0.53`. Both must time out before installation and
after withdrawal of the service `/32`, with no exact route on either PE. A
blackhole route on `p2` silently drops traffic to the service subnet whenever
the specific `/32` is absent. With the `/32` installed, both clients must receive
one authoritative A record for `192.0.2.80`. The same-tenant cross-site pings pass
and all eight ordered cross-tenant pings fail while DNS is reachable. The DNS
server uses a local test zone with recursion disabled and a separate return
route for each client.

To verify the runner cleans up the DNS process, run the scenario and check
inside the container before Podman removes it:

```sh
mkdir -p runs
podman run --rm --init --privileged --network none -v "$PWD/runs:/runs" \
  --entrypoint /bin/sh mininet-research -ec '
    rc=0
    /usr/local/bin/mininet-research-entrypoint.sh \
      /scenarios/vrf-lite-dns.json /runs/vrf-lite-dns-001 || rc=$?
    timeout 5s sh -c "while pgrep -x named >/dev/null; do sleep 0.1; done" || {
      pgrep -ax named >&2
      exit 1
    }
    echo "DNS teardown confirmed"
    exit "$rc"
  '
```

## Scenario format

Run `experiment-runner --validate SCENARIO.json` to read the scenario, check
the topology and typed FRR config paths and protocol statements, and print
the scenario name and node and link counts as JSON. This mode needs neither
root nor FRR installed. The live runner checks FRR syntax during staging
before starting the network and runs scenario commands in the network.

JSON object: `name`, optional `switch` and `ipv6_telemetry`, `nodes`, `links`, and `steps`. Nodes have `name` (1–9 ASCII letters, digits or underscores) and `kind` (`host` or `switch`). Links have endpoint names `a`, `b` and optional integer `port_a`, `port_b`. Host port numbering starts at 0, switch numbering at 1; interface names are `<node>-eth<port>` and must fit the kernel's 15-character limit, so a nine-character node name cannot use a three-digit port. Ports can be explicit; omitted ports use Mininet's allocation order. Duplicate names and ports, missing endpoints, self-links, and unknown fields are rejected.

The scenario name must be 1–64 ASCII letters, digits, underscores or hyphens. FRR pathspaces are named `mnr-<scenario>-<node>`. For routing presets that start FRR through shell commands, the runner discovers daemon config files named `ospfd.conf`, `isisd.conf`, or `bgpd.conf` in the runtime pathspace under `/var/run/frr`.

A command step has `node`, `command`, optional `timeout_secs` (default 30), optional `retry_secs` (default 0), and optional `expect_stdout` (literal substring). The command is passed to `/bin/sh -c`; for hosts it runs in the node's network namespace, while switch commands run in the container namespace. Zero exit status and, if specified, the stdout match are required. An unsuccessful step is retried until the retry window expires, with one-second intervals; each attempt is bounded by the timeout. A timeout is a failure. Commands share the container filesystem, so use distinct per-router paths for FRR configuration, PID files and zebra/VTY sockets. Redirect daemon output when starting background processes, so they do not keep capture pipes open. FRR and other namespace processes are terminated during teardown; graceful handling of SIGINT and SIGTERM is attempted. SIGKILL, host failure, or container-engine failure cannot be handled by the runner; `--rm` disposes of the container when it exits.

An FRR setup step starts Zebra and the selected routing daemons on a host node. Place it after the commands that configure that router's interfaces and forwarding.

```json
{"node":"r1","frr":{"protocol":"ospf","config":"frr/ospf-multi-area/cr1.conf"}}
```

For `ospf` and `bgp`, the daemon-specific configuration must contain the matching `router ospf` or `router bgp` statement. The path is relative to the scenario JSON directory. Mount that directory when running a custom typed scenario so its config files are available. The runner checks all typed configs for readability and syntax before starting the scenario, then stages them under `/etc/frr/mnr-<scenario>-<node>/`. Each host accepts one FRR setup step, with a single attempt and optional `timeout_secs` (default 30). A successful setup means the requested daemons started and their sockets are ready. Use subsequent command steps to check protocol convergence.

Use `ospfbgp` when one router runs both protocols. Each daemon reads its own config and uses the same Zebra instance and router pathspace.

```json
{"node":"r12","frr":{"protocol":"ospfbgp","ospf_config":"frr/r12.ospf.conf","bgp_config":"frr/r12.bgp.conf"}}
```

For static routing, supply typed routes inline. The runner starts Zebra and
staticd in the router's namespace. Staticd retains the configured route and
Zebra reinstalls it when the next hop becomes reachable after a link outage.

```json
{"node":"r1","frr":{"protocol":"static","routes":[{"network":"192.168.2.0","prefix_len":24,"next_hop":"10.10.1.2"}]}}
```

Use `vtysh -N mnr-static-lab-r1 -c 'show ip route'` for the static lesson's
r1 terminal. The pathspace selects the router's VTY sockets in the shared
container filesystem. The same convention applies to IPv6 and running-config queries.

The runner owns the typed daemons and their config and runtime pathspaces. It stops the daemons on teardown, copies their logs and configs into `frr/<pathspace>/`, then removes the pathspaces, including after a detected partial start. To run the reduced D02 preset in rootless Podman without OVS, use the runner directly:

```sh
podman run --rm --init --privileged --network none \
  --entrypoint /usr/local/bin/experiment-runner -v "$PWD/runs:/runs" \
  mininet-research /scenarios/ospf-multi-area.json /runs/d02-001
```

A netem step applies or clears an egress impairment on one topology link endpoint in the specified node's network namespace. Use a topology interface name such as `r1-eth0`.

```json
{"node":"r1","netem":{"action":"apply","interface":"r1-eth0","delay_ms":20,"loss_percent":100}}
{"node":"r1","netem":{"action":"clear","interface":"r1-eth0"}}
```

Apply requires at least one of `delay_ms` (nonnegative integer milliseconds) or `loss_percent` (number from 0 to 100). Each action runs once. The runner reserves netem handle `a0:` on an interface from successful apply until clear, and checks for an existing explicit root qdisc before applying. Clear requires a prior successful apply on the same interface. The runner removes outstanding impairments before network teardown, including after a failed step or graceful interruption. Each automatic clear emits a `netem_cleanup` event with its removal result or error. To impair both directions, apply a step at each endpoint.

The D07 netem preset captures a 20 ms delay and kernel qdisc readback, then applies 100% egress loss without lowering the link. It first checks loss of traffic bound to the impaired egress. It then applies 100% egress loss at the peer so that neither router receives IS-IS hellos over that link. It retries the alternate-path and loopback reachability checks for up to 75 seconds to allow for the adjacency hold timers. After clearing both qdiscs, it checks their absence, direct reachability, and return to the primary path.

Steps may also have a unique `id` of 1–64 ASCII letters, digits, underscores or hyphens. The optional `capture` object names a host `node`, one of its linked interfaces (`interface`), and the IDs of two steps in execution order (`start_step` and `end_step`). The runner waits for tcpdump before the first start-step attempt and stops it after the successful end-step attempt or on failure or interruption. The `clos-ebgp` preset captures ICMP on `lf1-eth2` across the baseline, failover and recovery pings while the scenario takes `lf1-eth0` down and brings it back up.

The four Clos routers use managed FRR steps with configs under
`frr/clos-ebgp/` relative to the preset. Query the first leaf with
`vtysh -N mnr-clos-ebgp-lf1 -d bgpd`. The runner archives FRR evidence before
removing the config and runtime directories.

### BGP prefix withdrawal and restoration

Run the router-only D08 preset directly under rootless Podman:

```sh
mkdir -p runs
podman run --rm --init --privileged --network none \
  --entrypoint /usr/local/bin/experiment-runner -v "$PWD/runs:/runs" \
  mininet-research /scenarios/bgp-withdraw.json /runs/d08-001
```

The three routers peer over two veth links. Each spoke announces its own
loopback prefix, and the hub advertises only a default route to each spoke.
Both spokes can exchange traffic through the hub using that default. The
preset checks the hub's advertised routes and both spokes' BGP and kernel
tables for leaks of spoke-specific routes.

The first spoke removes its `network 198.18.41.1/32` statement in the running
FRR configuration and then restores it. The hub checks the selected BGP path
and matching Linux route in all three phases. Both sessions must show one
establishment and zero drops. A ping from the second spoke to the first must
succeed, fail during withdrawal, and succeed after restoration. The hub
checks the second spoke's route and reachability throughout.

### IPv6 anycast failover

The D11 preset also runs directly without OVS. Use the same command with
`/scenarios/d11-ipv6-anycast.json /runs/d11-001`. Two routers advertise
`fd00:1::53/128` and a client behind `r1` initially reaches `srv1`.
The fault withdraws the advertisement and static route on `r1`, then removes
the address from `srv1`. The runner checks that `r2` no longer receives the
prefix from `r1`, that `r1` forwards via `r2`, and that the client gets an
IPv6 echo reply within 30 seconds of the withdrawal step.
The client also checks IPv4 reachability before the fault, during failover,
and after the local IPv6 route and advertisement are restored.

## Results

`provenance.json` records the runner package version, UTC epoch milliseconds, the output of `date -u`, `uname -a`, `/usr/lib/frr/zebra -v`, `mnexec -v`, and `mnr --version`. Each command records stdout, stderr, exit code and an `ok`, `nonzero`, or `unavailable` status; unsupported version flags are not presented as versions. The runner and package versions describe the container image; `uname` reports the shared host kernel and the container's UTS-namespace hostname, not necessarily the host hostname. The clock is the container's view of the host clock.

Source revision and dirty state are null unless supplied explicitly; they are user-provided build provenance, not independently verified. To embed them in the image when building from a Git checkout:

```sh
revision=$(git rev-parse HEAD)
if [ -n "$(git status --porcelain)" ]; then dirty=true; else dirty=false; fi
docker build -f example/Dockerfile -t mininet-research \
  --build-arg SOURCE_REVISION="$revision" --build-arg SOURCE_DIRTY="$dirty" .
```

For a native run, `EXPERIMENT_SOURCE_REVISION` and `EXPERIMENT_SOURCE_DIRTY` supply the same optional fields. Record the actual source context used to build the image, including uncommitted changes; the revision alone cannot identify dirty content.

The runner exits nonzero on invalid scenarios, failed steps, startup or teardown errors. It records a copy of the input in `scenario.json`, append-only lifecycle and per-attempt events in `events.jsonl` (also emitted to stdout), and `steps/NNNN-attempt-MMMM.stdout`, `.stderr`, and `.json` for every attempt. Step indices start at zero and attempt numbers at one. Step JSON includes node, the `command`, `frr`, or `netem` settings, exit code (`null` when a command is signalled), duration in milliseconds, attempt number, success, and `step_id` if configured. Typed steps record an orchestration failure with exit code 1 and the error in the step's stderr. `started_at_ms` and `ended_at_ms` bound the step invocation in Unix epoch milliseconds. Event `timestamp_ms` uses the same clock. The `start` event includes the scenario name, `step` includes the step index and result, and `finish` includes success and any error. Preserve the complete run directory to reproduce and analyze an experiment. A missing `finish` indicates abrupt interruption or an output failure, not success.

Configured capture produces `capture.pcap` and `capture.stderr` in the run directory. Tcpdump captures at most 4,096 packets with a 240-second watchdog. The default `icmp` preset uses a 128-byte snap length (589,848 bytes at most for a classic PCAP). Set `"preset":"bgp"` in the capture object to retain full TCP port 179 packets for BGP message decoding. An early capture exit fails the run. The `capture_ready` and `capture_stopped` events mark capture readiness and process exit, respectively. Read the recorded packets as an unprivileged user with `tcpdump -nn -tt -r /path/to/run/capture.pcap`.

`telemetry.jsonl` contains timestamped per-node command samples: `timestamp_ms`, `node`, `probe`, `command`, `stdout_scope`, `exit_code`, `stdout`, and `stderr`. Host probes run inside the host's network namespace and are recorded raw (`stdout_scope: "raw"`). Switches share the container namespace, so their JSON IP probes are narrowed to the sampled switch's bridge and `<node>-eth*` interfaces (`stdout_scope: "node"`); records without the scoping field (for example blackhole routes) are retained, and non-JSON output falls back to raw. Recognized FRR pathspaces add neighbor and protocol-route probes. A failed probe emits a `telemetry_error` event and retains its output; a probe failure is visible but does not itself fail a scenario. Raw files in each recognized FRR pathspace (including configs and logs) are copied to `frr/` before network teardown. For historical log collection, configure FRR `log file` directives; stdout redirection alone does not capture daemonized logging.

Set `"ipv6_telemetry": true` to collect Linux IPv6 routes (`ip_route6`)
on every node and IPv6 unicast routes (`bgp_routes6`) on nodes running BGP.
`ip_route6` uses the same interface scoping as `ip_route`. The option
defaults to false. D11 enables it.
