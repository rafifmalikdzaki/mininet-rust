mod capture;
mod frr;
mod frr_telemetry;
mod ip_telemetry;
mod netem;

use mn_net::{Mininet, MininetOptions};
use mn_topo::{Attrs, Topo, Value};
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::collections::{HashMap, HashSet};
use std::error::Error;
use std::fs::{self, OpenOptions};
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Output, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
type Result<T, E = Box<dyn Error>> = std::result::Result<T, E>;
static INTERRUPTED: AtomicBool = AtomicBool::new(false);
extern "C" fn interrupt(_: libc::c_int) {
    INTERRUPTED.store(true, Ordering::SeqCst);
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Scenario {
    name: String,
    nodes: Vec<Node>,
    links: Vec<Link>,
    steps: Vec<Step>,
    capture: Option<capture::Config>,
    /// `--switch` spec used for `switch` nodes. The default is a real OVS
    /// switch in standalone mode: it forwards without a controller, which is
    /// what the research runner's `controller: None` requires. Use `lxbr`
    /// explicitly for the legacy LinuxBridge scenarios.
    #[serde(default = "default_switch")]
    switch: String,
    #[serde(default)]
    ipv6_telemetry: bool,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Node {
    name: String,
    kind: Kind,
}
#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Kind {
    Host,
    Switch,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Link {
    a: String,
    b: String,
    port_a: Option<i64>,
    port_b: Option<i64>,
}
#[derive(Deserialize)]
#[serde(untagged)]
enum Step {
    Command(CommandStep),
    Frr(FrrStep),
    Netem(NetemStep),
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CommandStep {
    id: Option<String>,
    node: String,
    command: String,
    #[serde(default = "default_timeout")]
    timeout_secs: u64,
    #[serde(default)]
    retry_secs: u64,
    expect_stdout: Option<String>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct FrrStep {
    id: Option<String>,
    node: String,
    frr: frr::Setup,
    #[serde(default = "default_timeout")]
    timeout_secs: u64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct NetemStep {
    id: Option<String>,
    node: String,
    netem: netem::Action,
}
impl Step {
    fn id(&self) -> Option<&str> {
        match self {
            Self::Command(step) => step.id.as_deref(),
            Self::Frr(step) => step.id.as_deref(),
            Self::Netem(step) => step.id.as_deref(),
        }
    }

    fn node(&self) -> &str {
        match self {
            Self::Command(step) => &step.node,
            Self::Frr(step) => &step.node,
            Self::Netem(step) => &step.node,
        }
    }

    fn retry_secs(&self) -> u64 {
        match self {
            Self::Command(step) => step.retry_secs,
            Self::Frr(_) | Self::Netem(_) => 0,
        }
    }

    fn action(&self) -> StepAction<'_> {
        match self {
            Self::Command(step) => StepAction::Command {
                command: &step.command,
            },
            Self::Frr(step) => StepAction::Frr { frr: &step.frr },
            Self::Netem(step) => StepAction::Netem { netem: &step.netem },
        }
    }
}
fn default_timeout() -> u64 {
    30
}
fn default_switch() -> String {
    "ovs,failMode=standalone".to_string()
}

fn validate(s: &Scenario) -> Result<Topo> {
    if s.name.is_empty()
        || s.name.len() > 64
        || !s
            .name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'_' || c == b'-')
        || s.nodes.is_empty()
    {
        return Err("scenario name must contain only ASCII letters, digits, underscores or hyphens (1–64 characters), and nodes must not be empty".into());
    }
    if s.switch.trim().is_empty() {
        return Err("switch spec must not be empty".into());
    }
    let mut nodes = HashMap::new();
    let mut topo = Topo::new();
    for node in &s.nodes {
        if node.name.is_empty()
            || node.name.len() > 9
            || !node
                .name
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || c == b'_')
        {
            return Err(format!(
                "invalid node name {:?}: use 1–9 ASCII letters, digits or underscores",
                node.name
            )
            .into());
        }
        if nodes.insert(node.name.as_str(), node.kind).is_some() {
            return Err(format!("duplicate node {}", node.name).into());
        }
        match node.kind {
            Kind::Host => topo.add_host(&node.name, Attrs::new()),
            Kind::Switch => topo.add_switch(&node.name, Attrs::new()),
        };
    }
    let mut interfaces = HashMap::new();
    for link in &s.links {
        if link.a == link.b
            || !nodes.contains_key(link.a.as_str())
            || !nodes.contains_key(link.b.as_str())
        {
            return Err(format!("invalid link {}--{}", link.a, link.b).into());
        }
        let key = topo.add_link(
            &link.a,
            &link.b,
            link.port_a,
            link.port_b,
            None,
            Attrs::new(),
        );
        let info = topo
            .link_info(&link.a, &link.b, Some(&key))
            .ok_or("topology link disappeared")?;
        for (name, field) in [(&link.a, "port1"), (&link.b, "port2")] {
            let base = i64::from(matches!(nodes[name.as_str()], Kind::Switch));
            let port = info
                .get(field)
                .and_then(Value::as_int)
                .ok_or("topology link port disappeared")?;
            if !(base..=999).contains(&port) {
                return Err(format!("invalid or duplicate port {name}:{port}").into());
            }
            let interface = mn_link::intf_name(name, port as u32);
            if interface.len() > mn_netlink::IFNAMSIZ_MAX {
                return Err(format!(
                    "interface {interface} exceeds the 15-character kernel limit; shorten the node name or use a lower port"
                )
                .into());
            }
            if interfaces.insert(interface, name.as_str()).is_some() {
                return Err(format!("invalid or duplicate port {name}:{port}").into());
            }
        }
    }
    let mut step_ids = HashMap::new();
    let mut frr_nodes = HashSet::new();
    for (index, step) in s.steps.iter().enumerate() {
        match step {
            Step::Command(step)
                if !nodes.contains_key(step.node.as_str())
                    || step.command.is_empty()
                    || step.timeout_secs == 0 =>
            {
                return Err(format!("invalid step for node {}", step.node).into());
            }
            Step::Frr(step) => {
                if !matches!(nodes.get(step.node.as_str()), Some(Kind::Host)) {
                    return Err(format!("FRR setup requires a host node: {}", step.node).into());
                }
                if step.timeout_secs == 0 {
                    return Err(
                        format!("FRR setup timeout must be positive on {}", step.node).into(),
                    );
                }
                if !frr_nodes.insert(step.node.as_str()) {
                    return Err(format!("duplicate FRR setup for node {}", step.node).into());
                }
            }
            Step::Netem(step) => {
                let interface = step.netem.interface();
                if interfaces.get(interface) != Some(&step.node.as_str()) {
                    return Err(format!(
                        "netem interface {interface:?} is not a topology link endpoint on {}",
                        step.node
                    )
                    .into());
                }
                step.netem.validate()?;
            }
            Step::Command(_) => {}
        }
        if let Some(id) = step.id() {
            if id.is_empty()
                || id.len() > 64
                || !id
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || c == b'_' || c == b'-')
                || step_ids.insert(id, index).is_some()
            {
                return Err(format!("invalid or duplicate step ID {id:?}").into());
            }
        }
    }
    if let Some(config) = &s.capture {
        if !matches!(nodes.get(config.node.as_str()), Some(Kind::Host))
            || interfaces.get(config.interface.as_str()) != Some(&config.node.as_str())
        {
            return Err(format!(
                "capture interface {} is not a linked interface on host {}",
                config.interface, config.node
            )
            .into());
        }
        let start = step_ids.get(config.start_step.as_str());
        let end = step_ids.get(config.end_step.as_str());
        if !matches!((start, end), (Some(start), Some(end)) if start <= end) {
            return Err(
                "capture start_step and end_step must name steps in execution order".into(),
            );
        }
    }
    Ok(topo)
}

fn parent_dir(path: &Path) -> &Path {
    path.parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."))
}

fn open_directory(path: &Path) -> Result<fs::File> {
    Ok(OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW)
        .open(path)?)
}

fn inherit_owner(file: &fs::File, parent: &Path) -> Result<()> {
    let owner = open_directory(parent)?.metadata()?;
    if unsafe { libc::fchown(file.as_raw_fd(), owner.uid(), owner.gid()) } != 0 {
        return Err(std::io::Error::last_os_error().into());
    }
    Ok(())
}

fn create_owned_dir(path: &Path) -> Result<()> {
    fs::create_dir(path)?;
    let dir = open_directory(path)?;
    inherit_owner(&dir, parent_dir(path))
}

fn artifact_file(path: &Path, append: bool) -> Result<fs::File> {
    let mut options = OpenOptions::new();
    options.write(true).custom_flags(libc::O_NOFOLLOW);
    if append {
        options.create(true).append(true);
    } else {
        options.create_new(true);
    }
    let file = options.open(path)?;
    inherit_owner(&file, parent_dir(path))?;
    Ok(file)
}

fn write_artifact(path: &Path, contents: &[u8]) -> Result<()> {
    artifact_file(path, false)?.write_all(contents)?;
    Ok(())
}

fn timestamp() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
}
fn event(dir: &Path, value: serde_json::Value) -> Result<()> {
    let line = serde_json::to_string(&value)?;
    let mut file = artifact_file(&dir.join("events.jsonl"), true)?;
    writeln!(file, "{line}")?;
    writeln!(std::io::stdout(), "{line}")?;
    Ok(())
}

fn check_interrupted() -> Result<()> {
    if INTERRUPTED.load(Ordering::SeqCst) {
        return Err("interrupted".into());
    }
    Ok(())
}

#[derive(Serialize)]
struct StepResult<'a> {
    #[serde(skip_serializing_if = "Option::is_none")]
    step_id: Option<&'a str>,
    node: &'a str,
    #[serde(flatten)]
    action: StepAction<'a>,
    exit_code: Option<i32>,
    duration_ms: u128,
    started_at_ms: u128,
    ended_at_ms: u128,
    attempt: u64,
    success: bool,
}

#[derive(Serialize)]
#[serde(untagged)]
enum StepAction<'a> {
    Command { command: &'a str },
    Frr { frr: &'a frr::Setup },
    Netem { netem: &'a netem::Action },
}

#[derive(Default)]
struct StepAttempt {
    stdout: Vec<u8>,
    stderr: Vec<u8>,
    exit_code: Option<i32>,
    success: bool,
}

// Keep a reference to the namespace before Mininet removes its named mount;
// after stop, kill processes (notably daemonized FRR) still holding that namespace.
struct Network {
    net: Mininet,
    namespaces: Vec<PathBuf>,
}
impl Network {
    fn stop(&mut self) -> Result<()> {
        let result = self.net.stop().map_err(|e| e.to_string());
        for entry in fs::read_dir("/proc")? {
            let entry = entry?;
            let Ok(pid) = entry.file_name().to_string_lossy().parse::<i32>() else {
                continue;
            };
            if pid == std::process::id() as i32 {
                continue;
            }
            if let Ok(ns) = fs::read_link(entry.path().join("ns/net")) {
                if self.namespaces.contains(&ns) {
                    unsafe {
                        libc::kill(pid, libc::SIGKILL);
                    }
                }
            }
        }
        self.namespaces.clear();
        result.map_err(Into::into)
    }
}
/// Keep only records belonging to `node` (plus loopback and records without
/// the scope key, e.g. blackhole routes). Switches share the container network
/// namespace, so an unfiltered sample would attribute every switch's ports to
/// whichever switch was sampled. Returns `(bytes, scoped)`; `scoped` is false
/// when the probe output is not a JSON array and is passed through unchanged.
fn scope_interfaces(node: &str, raw: &[u8], key: &str) -> (Vec<u8>, bool) {
    let Ok(serde_json::Value::Array(items)) = serde_json::from_slice(raw) else {
        return (raw.to_vec(), false);
    };
    let prefix = format!("{node}-eth");
    let filtered: Vec<_> = items
        .into_iter()
        .filter(
            |item| match item.get(key).and_then(|value| value.as_str()) {
                Some(value) => value == node || value == "lo" || value.starts_with(&prefix),
                None => true,
            },
        )
        .collect();
    match serde_json::to_vec(&filtered) {
        Ok(bytes) => (bytes, true),
        Err(_) => (raw.to_vec(), false),
    }
}

type FrrRouters<'a> = HashMap<&'a str, frr::Router>;

const SAMPLE_NODE_CONCURRENCY: usize = 4;

struct NodeSample<'a> {
    name: &'a str,
    namespace_pid: Option<String>,
    pathspace: String,
    probes: Vec<(&'static str, &'static str)>,
}

struct ProbeSample {
    record: serde_json::Value,
    error_event: Option<serde_json::Value>,
}

impl NodeSample<'_> {
    fn collect(&self, samples: &mut Vec<ProbeSample>) -> io::Result<()> {
        let first_frr = self
            .probes
            .partition_point(|(probe, _)| probe.starts_with("ip_"));
        let (ip, frr) = self.probes.split_at(first_frr);
        let ip = match ip.split_first() {
            Some((&(probe, query), rest)) if rest.starts_with(&ip_telemetry::PROBES) => {
                samples.push(self.single(probe, query)?);
                if let Some(group) = self.ip_batch()? {
                    samples.extend(group);
                    &rest[ip_telemetry::PROBES.len()..]
                } else {
                    rest
                }
            }
            _ => ip,
        };
        for &(probe, query) in ip {
            samples.push(self.single(probe, query)?);
        }
        if frr.len() > 1 {
            Self::check_interrupt()?;
            if let Some(group) = self.batch(frr)? {
                samples.extend(group);
                return Ok(());
            }
        }
        for &(probe, query) in frr {
            samples.push(self.single(probe, query)?);
        }
        Ok(())
    }

    fn check_interrupt() -> io::Result<()> {
        if INTERRUPTED.load(Ordering::SeqCst) {
            return Err(io::Error::other("interrupted"));
        }
        Ok(())
    }

    fn command(&self) -> Command {
        let mut cmd = Command::new("timeout");
        cmd.args(["--kill-after=1s", "5s"]);
        if let Some(pid) = &self.namespace_pid {
            cmd.args(["mnexec", "-a", pid]);
        }
        cmd
    }

    fn batch(&self, probes: &[(&str, &str)]) -> io::Result<Option<Vec<ProbeSample>>> {
        let mut cmd = self.command();
        cmd.args(["vtysh", "-N", &self.pathspace, "-E"]);
        let commands: Vec<_> = probes.iter().map(|(_, query)| *query).collect();
        for query in &commands {
            cmd.args(["-c", query]);
        }
        let output = cmd.output()?;
        let sampled_at = timestamp();
        Self::check_interrupt()?;
        if !output.status.success() || !output.stderr.is_empty() {
            return Ok(None);
        }
        let Some(stdout) = frr_telemetry::split(&output.stdout, &commands) else {
            return Ok(None);
        };
        let samples = probes.iter().zip(stdout).map(|(&(probe, query), stdout)| {
            let mut sample = self.record((probe, query), sampled_at, output.status, stdout, &[]);
            sample.record["sampling"] = json!("frr_batch");
            sample
        });
        Ok(Some(samples.collect()))
    }

    fn ip_batch(&self) -> io::Result<Option<[ProbeSample; 2]>> {
        Self::check_interrupt()?;
        let output = ip_telemetry::capture(self.command());
        let sampled_at = timestamp();
        Self::check_interrupt()?;
        let Ok(output) = output else {
            return Ok(None);
        };
        if !output.status.success() || !output.stderr.is_empty() {
            return Ok(None);
        }
        let Some(stdout) = ip_telemetry::split(&output.stdout) else {
            return Ok(None);
        };
        Ok(Some(std::array::from_fn(|index| {
            let mut sample = self.record(
                ip_telemetry::PROBES[index],
                sampled_at,
                output.status,
                stdout[index],
                &[],
            );
            sample.record["sampling"] = json!("ip_batch");
            sample
        })))
    }

    fn single(&self, probe: &str, query: &str) -> io::Result<ProbeSample> {
        Self::check_interrupt()?;
        let mut cmd = self.command();
        if probe.starts_with("ip_") {
            cmd.arg("/bin/sh").arg("-c").arg(query);
        } else {
            cmd.args(["vtysh", "-N", &self.pathspace, "-c", query]);
        }
        let output = cmd.output()?;
        Ok(self.record(
            (probe, query),
            timestamp(),
            output.status,
            &output.stdout,
            &output.stderr,
        ))
    }

    fn record(
        &self,
        (probe, query): (&str, &str),
        sampled_at: u128,
        status: std::process::ExitStatus,
        raw_stdout: &[u8],
        stderr: &[u8],
    ) -> ProbeSample {
        let filtered = self.namespace_pid.is_none();
        let (stdout, scoped) = match probe {
            "ip_link" | "ip_addr" if filtered => scope_interfaces(self.name, raw_stdout, "ifname"),
            "ip_route" | "ip_route6" if filtered => scope_interfaces(self.name, raw_stdout, "dev"),
            _ => (raw_stdout.to_vec(), false),
        };
        let record = json!({"timestamp_ms":sampled_at, "node":self.name, "probe":probe, "command":query,
            "stdout_scope": if scoped {"node"} else {"raw"}, "exit_code":status.code(),
            "stdout":String::from_utf8_lossy(&stdout), "stderr":String::from_utf8_lossy(stderr)});
        let error_event = (!status.success()).then(|| {
            json!({"event":"telemetry_error", "timestamp_ms":sampled_at, "node":self.name,
                "probe":probe, "exit_code":status.code(), "stderr":String::from_utf8_lossy(stderr)})
        });
        ProbeSample {
            record,
            error_event,
        }
    }
}

fn sample(net: &Mininet, s: &Scenario, dir: &Path, routers: &FrrRouters<'_>) -> Result<()> {
    let mut file = artifact_file(&dir.join("telemetry.jsonl"), true)?;
    let mut nodes = Vec::new();
    for node in &s.nodes {
        let Some(n) = net.get(&node.name) else {
            continue;
        };
        let namespace_pid = if n.node().in_namespace {
            let Some(pid) = n.node().pid() else {
                continue;
            };
            Some(pid.to_string())
        } else {
            None
        };
        let pathspace = frr::pathspace(&s.name, &node.name);
        let base = Path::new(frr::RUNTIME_ROOT).join(&pathspace);
        let has_daemon = |daemon| match routers.get(node.name.as_str()) {
            Some(router) => router
                .active_protocol()
                .is_some_and(|p| p.daemons().contains(&daemon)),
            None => base.join(format!("{daemon}.conf")).exists(),
        };
        let mut probes = vec![("ip_link", "ip -j -s link")];
        probes.extend(ip_telemetry::PROBES);
        if s.ipv6_telemetry {
            probes.push(("ip_route6", "ip -j -6 route show table all"));
        }
        if has_daemon("ospfd") {
            probes.extend([
                ("ospf_neighbor", "show ip ospf neighbor"),
                ("ospf_routes", "show ip ospf route"),
            ]);
        }
        if has_daemon("isisd") {
            probes.extend([
                ("isis_neighbor", "show isis neighbor"),
                ("isis_routes", "show isis route"),
            ]);
        }
        if has_daemon("bgpd") {
            probes.extend([
                ("bgp_summary", "show bgp summary"),
                ("bgp_routes", "show bgp ipv4 unicast"),
            ]);
            if s.ipv6_telemetry {
                probes.push(("bgp_routes6", "show bgp ipv6 unicast"));
            }
        }
        nodes.push(NodeSample {
            name: &node.name,
            namespace_pid,
            pathspace,
            probes,
        });
    }
    for chunk in nodes.chunks(SAMPLE_NODE_CONCURRENCY) {
        std::thread::scope(|scope| -> Result<()> {
            let mut workers = Vec::with_capacity(chunk.len());
            let spawned = chunk.iter().try_for_each(|node| {
                let worker = std::thread::Builder::new().spawn_scoped(scope, move || {
                    let mut samples = Vec::with_capacity(node.probes.len());
                    let result = node.collect(&mut samples);
                    (samples, result)
                })?;
                workers.push((node.name, worker));
                Ok(())
            });
            finish_sample_workers(workers, spawned, |sample| {
                writeln!(file, "{}", serde_json::to_string(&sample.record)?)?;
                if let Some(error_event) = sample.error_event {
                    event(dir, error_event)?;
                }
                Ok(())
            })
        })?;
    }
    Ok(())
}

type SampleWorker<'scope> =
    std::thread::ScopedJoinHandle<'scope, (Vec<ProbeSample>, io::Result<()>)>;

fn finish_sample_workers(
    workers: Vec<(&str, SampleWorker<'_>)>,
    spawned: io::Result<()>,
    mut write_sample: impl FnMut(ProbeSample) -> Result<()>,
) -> Result<()> {
    let mut outcome = spawned.map_err(Into::into);
    // Join every worker explicitly so a later panic cannot escape the scope.
    // Emit the same scenario-ordered prefix as before an artifact or probe error.
    for (node, worker) in workers {
        let joined = worker.join();
        if outcome.is_ok() {
            outcome = (|| {
                let (samples, result) = joined.map_err(|_| {
                    io::Error::other(format!("telemetry worker for {node} panicked"))
                })?;
                for sample in samples {
                    write_sample(sample)?;
                }
                result.map_err(Into::into)
            })();
        }
    }
    outcome
}

fn capture_frr(s: &Scenario, dir: &Path, routers: &FrrRouters<'_>) -> Result<()> {
    create_owned_dir(&dir.join("frr"))?;
    for node in &s.nodes {
        let name = frr::pathspace(&s.name, &node.name);
        let legacy_dir = Path::new(frr::RUNTIME_ROOT).join(&name);
        let sources = match routers.get(node.name.as_str()) {
            Some(router) => [router.config_dir(), router.runtime_dir()],
            None => [Some(legacy_dir.as_path()), None],
        };
        let destination = dir.join("frr").join(&name);
        let mut created = false;
        for source in sources.into_iter().flatten() {
            match fs::symlink_metadata(source) {
                Ok(metadata) if metadata.file_type().is_dir() => {}
                Ok(_) => {
                    return Err(format!("FRR path is not a directory: {}", source.display()).into())
                }
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
                Err(error) => return Err(error.into()),
            }
            if !created {
                create_owned_dir(&destination)?;
                created = true;
            }
            for entry in fs::read_dir(source)? {
                let entry = entry?;
                if entry.file_type()?.is_file() {
                    let mut source = OpenOptions::new()
                        .read(true)
                        .custom_flags(libc::O_NOFOLLOW)
                        .open(entry.path())?;
                    let permissions = source.metadata()?.permissions();
                    let mut output = artifact_file(&destination.join(entry.file_name()), false)?;
                    std::io::copy(&mut source, &mut output)?;
                    output.set_permissions(permissions)?;
                }
            }
        }
    }
    Ok(())
}

impl Drop for Network {
    fn drop(&mut self) {
        if !self.namespaces.is_empty() {
            let _ = self.stop();
        }
    }
}

fn set_nonblocking(pipe: &impl AsRawFd) -> io::Result<()> {
    if unsafe { libc::fcntl(pipe.as_raw_fd(), libc::F_SETFL, libc::O_NONBLOCK) } == -1 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

fn read_step_pipe(pipe: &mut impl Read, bytes: &mut Vec<u8>) -> io::Result<Option<usize>> {
    let mut chunk = [0; 8192];
    match pipe.read(&mut chunk) {
        Ok(size) => {
            bytes.extend_from_slice(&chunk[..size]);
            Ok(Some(size))
        }
        Err(error)
            if matches!(
                error.kind(),
                io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted
            ) =>
        {
            Ok(None)
        }
        Err(error) => Err(error),
    }
}

fn read_buffered_output(pipe: &mut (impl Read + AsRawFd), output: &mut Vec<u8>) -> io::Result<()> {
    // Another process may still hold a writer. Read only the bytes already
    // queued instead of waiting for EOF or following subsequent writes.
    let mut available: libc::c_int = 0;
    if unsafe { libc::ioctl(pipe.as_raw_fd(), libc::FIONREAD, &mut available) } == -1 {
        return Err(io::Error::last_os_error());
    }
    pipe.take(available as u64).read_to_end(output)?;
    Ok(())
}

fn kill_step_group(child: &Child) -> io::Result<()> {
    // The group was set up before exec and the leader has not been reaped,
    // so its PID cannot be reused before this signal.
    let pgid = child.id() as libc::pid_t;
    if unsafe { libc::kill(-pgid, libc::SIGKILL) } != 0 {
        let error = io::Error::last_os_error();
        if error.raw_os_error() != Some(libc::ESRCH) {
            return Err(error);
        }
    }
    Ok(())
}

fn command_output(command: &mut Command, interrupted: &AtomicBool) -> io::Result<Output> {
    let mut child = command
        .process_group(0)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;
    let mut stdout_pipe = child.stdout.take().unwrap();
    let mut stderr_pipe = child.stderr.take().unwrap();
    let mut stdout = Vec::new();
    let mut stderr = Vec::new();
    let result = (|| {
        set_nonblocking(&stdout_pipe)?;
        set_nonblocking(&stderr_pipe)?;
        while !interrupted.load(Ordering::SeqCst) {
            let stdout_read = read_step_pipe(&mut stdout_pipe, &mut stdout)?;
            let stderr_read = read_step_pipe(&mut stderr_pipe, &mut stderr)?;
            // Leave the leader unreaped until both pipes are closed so that
            // interruption can still signal its group during inherited output.
            if stdout_read == Some(0) && stderr_read == Some(0) {
                if let Some(status) = child.try_wait()? {
                    return Ok(Some(status));
                }
            }
            if stdout_read.unwrap_or_default() == 0 && stderr_read.unwrap_or_default() == 0 {
                std::thread::sleep(Duration::from_millis(20));
            }
        }
        Ok(None)
    })();
    let status = match result {
        Ok(Some(status)) => status,
        Ok(None) => {
            kill_step_group(&child)?;
            let status = child.wait()?;
            read_buffered_output(&mut stdout_pipe, &mut stdout)?;
            read_buffered_output(&mut stderr_pipe, &mut stderr)?;
            status
        }
        Err(error) => {
            if kill_step_group(&child).is_ok() {
                let _ = child.wait();
            }
            return Err(error);
        }
    };
    Ok(Output {
        status,
        stdout,
        stderr,
    })
}

fn execute_step<'a>(
    net: &Mininet,
    step: &'a Step,
    routers: &mut FrrRouters<'_>,
    impairments: &mut netem::Active<'a>,
) -> Result<StepAttempt> {
    let node = net.get(step.node()).ok_or("node disappeared")?;
    match step {
        Step::Command(step) => {
            let mut command = Command::new("timeout");
            command
                .arg("--kill-after=2s")
                .arg(format!("{}s", step.timeout_secs));
            if node.node().in_namespace {
                command.arg("mnexec").arg("-a").arg(
                    node.node()
                        .pid()
                        .ok_or("node has no namespace process")?
                        .to_string(),
                );
            }
            command.arg("/bin/sh").arg("-c").arg(&step.command);
            let output = command_output(&mut command, &INTERRUPTED)?;
            let success = output.status.success()
                && step.expect_stdout.as_ref().is_none_or(|expected| {
                    String::from_utf8_lossy(&output.stdout).contains(expected)
                });
            Ok(StepAttempt {
                stdout: output.stdout,
                stderr: output.stderr,
                exit_code: output.status.code(),
                success,
            })
        }
        Step::Frr(step) => {
            let router = routers
                .get_mut(step.node.as_str())
                .ok_or("FRR router disappeared")?;
            let result = node
                .node()
                .pid()
                .ok_or_else(|| "node has no namespace process".into())
                .and_then(|pid| router.start(pid, step.timeout_secs));
            Ok(match result {
                Ok(()) => StepAttempt {
                    stdout: format!(
                        "started {} in {}\n",
                        router.daemon_names().join(" and "),
                        router.pathspace
                    )
                    .into_bytes(),
                    exit_code: Some(0),
                    success: true,
                    ..Default::default()
                },
                Err(error) => StepAttempt {
                    stderr: format!("{error}\n").into_bytes(),
                    exit_code: Some(1),
                    ..Default::default()
                },
            })
        }
        Step::Netem(step) => Ok(match impairments.execute(net, &step.node, &step.netem) {
            Ok(message) => StepAttempt {
                stdout: message.into_bytes(),
                exit_code: Some(0),
                success: true,
                ..Default::default()
            },
            Err(error) => StepAttempt {
                stderr: format!("{error}\n").into_bytes(),
                exit_code: Some(1),
                ..Default::default()
            },
        }),
    }
}

fn run(
    s: &Scenario,
    topo: Topo,
    dir: &Path,
    hold_secs: u64,
    mut routers: FrrRouters<'_>,
) -> Result<()> {
    let options = MininetOptions {
        topo: Some(topo),
        build: false,
        controller: None,
        switch_spec: s.switch.clone(),
        ..Default::default()
    };
    let mut net = Network {
        net: Mininet::new(options)?,
        namespaces: Vec::new(),
    };
    let mut packet_capture = None;
    let mut impairments = netem::Active::default();
    let outcome = (|| -> Result<()> {
        for step in &s.steps {
            if let Step::Frr(step) = step {
                routers
                    .get_mut(step.node.as_str())
                    .ok_or("FRR router disappeared")?
                    .stage(&step.node, step.timeout_secs)?;
            }
        }
        let started = net.net.start();
        // Capture namespaces even on partial startup so cleanup covers failures.
        for node in &s.nodes {
            if let Some(n) = net.net.get(&node.name) {
                if n.node().in_namespace {
                    if let Some(pid) = n.node().pid() {
                        if let Ok(ns) = fs::read_link(format!("/proc/{pid}/ns/net")) {
                            net.namespaces.push(ns);
                        }
                    }
                }
            }
        }
        started?;
        sample(&net.net, s, dir, &routers)?;
        for (index, step) in s.steps.iter().enumerate() {
            check_interrupted()?;
            if let Some(config) = s
                .capture
                .as_ref()
                .filter(|config| step.id() == Some(config.start_step.as_str()))
            {
                let pid = net
                    .net
                    .get(&config.node)
                    .and_then(|node| node.node().pid())
                    .ok_or("capture host has no namespace process")?;
                packet_capture = Some(capture::Capture::start(config, pid, dir)?);
            }
            let deadline = Instant::now() + Duration::from_secs(step.retry_secs());
            let mut attempt = 0;
            loop {
                check_interrupted()?;
                attempt += 1;
                let start = Instant::now();
                let started_at_ms = timestamp();
                let output = execute_step(&net.net, step, &mut routers, &mut impairments)?;
                let ended_at_ms = timestamp();
                let result = StepResult {
                    step_id: step.id(),
                    node: step.node(),
                    action: step.action(),
                    exit_code: output.exit_code,
                    duration_ms: start.elapsed().as_millis(),
                    started_at_ms,
                    ended_at_ms,
                    attempt,
                    success: output.success,
                };
                let prefix = dir
                    .join("steps")
                    .join(format!("{index:04}-attempt-{attempt:04}"));
                write_artifact(&prefix.with_extension("stdout"), &output.stdout)?;
                write_artifact(&prefix.with_extension("stderr"), &output.stderr)?;
                write_artifact(
                    &prefix.with_extension("json"),
                    &serde_json::to_vec_pretty(&result)?,
                )?;
                let mut data = serde_json::to_value(&result)?;
                data["event"] = json!("step");
                data["index"] = json!(index);
                data["timestamp_ms"] = json!(timestamp());
                event(dir, data)?;
                if output.success {
                    if let Some(active) = packet_capture
                        .as_mut()
                        .filter(|active| step.id() == Some(active.end_step()))
                    {
                        active.stop()?;
                        packet_capture = None;
                    }
                }
                check_interrupted()?;
                if !matches!(step, Step::Command(_)) && !output.success {
                    return Err(format!(
                        "step {index} on {} failed: {}",
                        step.node(),
                        String::from_utf8_lossy(&output.stderr).trim_end()
                    )
                    .into());
                }
                sample(&net.net, s, dir, &routers)?;
                if output.success {
                    break;
                }
                if Instant::now() >= deadline {
                    return Err(format!(
                        "step {index} on {} failed (exit {:?})",
                        step.node(),
                        output.exit_code
                    )
                    .into());
                }
                std::thread::sleep(
                    Duration::from_secs(1).min(deadline.saturating_duration_since(Instant::now())),
                );
            }
        }
        let until = Instant::now() + Duration::from_secs(hold_secs);
        while Instant::now() < until {
            check_interrupted()?;
            std::thread::sleep(
                Duration::from_secs(1).min(until.saturating_duration_since(Instant::now())),
            );
            sample(&net.net, s, dir, &routers)?;
        }
        check_interrupted()
    })();
    let packet_stopped = packet_capture.map_or(Ok(()), |mut active| active.stop());
    let mut cleanup_errors = impairments.cleanup(&net.net, dir);
    for router in routers.values_mut() {
        if let Err(error) = router.stop() {
            cleanup_errors.push(error.to_string());
        }
    }
    let captured = capture_frr(s, dir, &routers);
    // Node services can share the router runtime directory. Stop those
    // processes before deleting their state.
    let stopped = net.stop();
    for router in routers.values_mut() {
        if let Err(error) = router.cleanup() {
            cleanup_errors.push(error.to_string());
        }
    }
    let stopped = if cleanup_errors.is_empty() {
        stopped
    } else {
        if let Err(error) = stopped {
            cleanup_errors.push(error.to_string());
        }
        Err(cleanup_errors.join("; ").into())
    };
    match (outcome, packet_stopped, captured, stopped) {
        (Err(e), packet_stopped, captured, stopped) => Err(format!(
            "{e}; packet capture: {}; FRR capture: {}; cleanup: {}",
            packet_stopped.err().map_or("ok".into(), |e| e.to_string()),
            captured.err().map_or("ok".into(), |e| e.to_string()),
            stopped.err().map_or("ok".into(), |e| e.to_string())
        )
        .into()),
        (_, Err(e), _, _) | (_, _, Err(e), _) | (_, _, _, Err(e)) => Err(e),
        _ => Ok(()),
    }
}

fn provenance_command(program: &str, args: &[&str]) -> serde_json::Value {
    match Command::new(program).args(args).output() {
        Ok(output) => json!({
            "program": program, "args": args,
            "status": if output.status.success() { "ok" } else { "nonzero" },
            "exit_code": output.status.code(),
            "stdout": String::from_utf8_lossy(&output.stdout),
            "stderr": String::from_utf8_lossy(&output.stderr),
            "error": null
        }),
        Err(error) => json!({
            "program": program, "args": args, "status": "unavailable",
            "exit_code": null, "stdout": null, "stderr": null, "error": error.to_string()
        }),
    }
}

fn write_provenance(dir: &Path) -> Result<()> {
    let source_revision = std::env::var("EXPERIMENT_SOURCE_REVISION")
        .ok()
        .filter(|s| !s.is_empty());
    let source_dirty = std::env::var("EXPERIMENT_SOURCE_DIRTY")
        .ok()
        .filter(|s| !s.is_empty());
    let provenance = json!({
        "timestamp_ms": timestamp(),
        "runner_version": env!("CARGO_PKG_VERSION"),
        "source_revision": source_revision,
        "source_dirty": source_dirty,
        "commands": {
            "utc": provenance_command("date", &["-u", "+%Y-%m-%dT%H:%M:%SZ"]),
            "uname": provenance_command("uname", &["-a"]),
            "frr_version": provenance_command("/usr/lib/frr/zebra", &["-v"]),
            "mnexec_version": provenance_command("mnexec", &["-v"]),
            "mnr_version": provenance_command("mnr", &["--version"])
        }
    });
    write_artifact(
        &dir.join("provenance.json"),
        &serde_json::to_vec_pretty(&provenance)?,
    )?;
    Ok(())
}

fn main() {
    if let Err(e) = real_main() {
        eprintln!("experiment-runner: {e}");
        std::process::exit(1);
    }
}
fn real_main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().collect();
    let (path, run_options) = match args.as_slice() {
        [_, flag, path] if flag == "--validate" => (Path::new(path), None),
        [_, path, dir] => (Path::new(path), Some((Path::new(dir), 0))),
        [_, path, dir, flag, seconds] if path != "--validate" => {
            if flag != "--hold-secs" {
                return Err("expected --hold-secs N".into());
            }
            let hold_secs = seconds
                .to_str()
                .ok_or("invalid hold duration")?
                .parse::<u64>()?;
            (Path::new(path), Some((Path::new(dir), hold_secs)))
        }
        _ => {
            return Err(concat!(
                "usage: experiment-runner SCENARIO.json NEW_RUN_DIRECTORY [--hold-secs N]\n",
                "       experiment-runner --validate SCENARIO.json",
            )
            .into())
        }
    };
    let input =
        fs::read(path).map_err(|error| format!("read scenario {}: {error}", path.display()))?;
    let scenario: Scenario = serde_json::from_slice(&input)
        .map_err(|error| format!("parse scenario {}: {error}", path.display()))?;
    let topo = validate(&scenario)?;
    let mut routers = FrrRouters::new();
    for step in &scenario.steps {
        if let Step::Frr(step) = step {
            routers.insert(
                &step.node,
                frr::Router::new(&scenario.name, &step.node, parent_dir(path), &step.frr)?,
            );
        }
    }
    let Some((dir, hold_secs)) = run_options else {
        println!(
            "{}",
            json!({
                "scenario": scenario.name,
                "nodes": topo.nodes(false).len(),
                "links": topo.links(false, false, false).len(),
            })
        );
        return Ok(());
    };
    create_owned_dir(dir)?;
    create_owned_dir(&dir.join("steps"))?;
    write_artifact(&dir.join("scenario.json"), &input)?;
    write_provenance(dir)?;
    unsafe {
        libc::signal(libc::SIGINT, interrupt as *const () as libc::sighandler_t);
        libc::signal(libc::SIGTERM, interrupt as *const () as libc::sighandler_t);
    }
    event(
        dir,
        json!({"event":"start", "timestamp_ms":timestamp(), "scenario":scenario.name}),
    )?;
    let result = run(&scenario, topo, dir, hold_secs, routers);
    event(
        dir,
        json!({"event":"finish", "timestamp_ms":timestamp(), "success":result.is_ok(), "error":result.as_ref().err().map(|e| e.to_string())}),
    )?;
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn telemetry_joins_later_panics_after_errors() {
        for failure in ["spawn", "probe", "artifact", "panic"] {
            let result = std::thread::scope(|scope| {
                let first = scope.spawn(|| {
                    if failure == "panic" {
                        panic!("first worker");
                    }
                    let samples = vec![ProbeSample {
                        record: json!({}),
                        error_event: None,
                    }];
                    let result = if failure == "probe" {
                        Err(io::Error::other(failure))
                    } else {
                        Ok(())
                    };
                    (samples, result)
                });
                let later = scope.spawn(|| panic!("later worker"));
                let spawned = if failure == "spawn" {
                    Err(io::Error::other(failure))
                } else {
                    Ok(())
                };
                let mut writes = 0;
                let result = finish_sample_workers(
                    vec![("first", first), ("later", later)],
                    spawned,
                    |_| {
                        writes += 1;
                        if failure == "artifact" {
                            return Err(io::Error::other(failure).into());
                        }
                        Ok(())
                    },
                );
                assert_eq!(writes, usize::from(matches!(failure, "probe" | "artifact")));
                result
            });
            let expected = if failure == "panic" {
                "telemetry worker for first panicked"
            } else {
                failure
            };
            assert_eq!(result.unwrap_err().to_string(), expected);
        }
    }

    #[test]
    fn captures_large_command_output_and_preserves_timeout_exit_code() {
        let interrupted = AtomicBool::new(false);
        let mut command = Command::new("timeout");
        command.args([
            "--kill-after=2s",
            "5s",
            "/bin/sh",
            "-c",
            "head -c 131072 /dev/zero; head -c 131072 /dev/zero >&2; exit 7",
        ]);
        let output = command_output(&mut command, &interrupted).unwrap();
        assert_eq!(output.status.code(), Some(7));
        assert_eq!(output.stdout, vec![0; 131072]);
        assert_eq!(output.stderr, vec![0; 131072]);

        let mut command = Command::new("timeout");
        command.args(["--kill-after=2s", "0.1s", "sleep", "30"]);
        let output = command_output(&mut command, &interrupted).unwrap();
        assert_eq!(output.status.code(), Some(124));
    }

    #[test]
    fn captures_delayed_output_from_inherited_pipes() {
        let mut command = Command::new("timeout");
        command.args([
            "--kill-after=2s",
            "5s",
            "/bin/sh",
            "-c",
            "test -p /dev/stdout && test -p /dev/stderr || exit 2; \
             echo immediate; (sleep 0.1; echo deferred; echo stderr-deferred >&2) &",
        ]);
        let output = command_output(&mut command, &AtomicBool::new(false)).unwrap();
        assert!(output.status.success());
        assert_eq!(output.stdout, b"immediate\ndeferred\n");
        assert_eq!(output.stderr, b"stderr-deferred\n");
    }

    #[test]
    fn accepts_arbitrary_host_switch_topology() {
        let s: Scenario = serde_json::from_str(r#"{"name":"test","nodes":[{"name":"r1","kind":"host"},{"name":"s1","kind":"switch"}],"links":[{"a":"r1","b":"s1"}],"steps":[{"node":"r1","command":"true"}]}"#).unwrap();
        assert!(validate(&s).is_ok());
    }

    #[test]
    fn accepts_d02_preset_and_its_relative_configs() {
        let scenario: Scenario =
            serde_json::from_str(include_str!("../scenarios/ospf-multi-area.json")).unwrap();
        validate(&scenario).unwrap();
        assert!(!scenario.ipv6_telemetry);
        let source = Path::new(env!("CARGO_MANIFEST_DIR")).join("scenarios");
        let routers: Vec<_> = scenario
            .steps
            .iter()
            .filter_map(|step| match step {
                Step::Frr(step) => {
                    Some(frr::Router::new(&scenario.name, &step.node, &source, &step.frr).unwrap())
                }
                Step::Command(_) | Step::Netem(_) => None,
            })
            .collect();
        assert_eq!(routers.len(), 6);
    }

    #[test]
    fn accepts_d08_preset_and_its_relative_configs() {
        let scenario: Scenario =
            serde_json::from_str(include_str!("../scenarios/bgp-withdraw.json")).unwrap();
        validate(&scenario).unwrap();
        let source = Path::new(env!("CARGO_MANIFEST_DIR")).join("scenarios");
        let routers: Vec<_> = scenario
            .steps
            .iter()
            .filter_map(|step| match step {
                Step::Frr(step) => {
                    assert!(matches!(step.frr.protocol(), frr::Protocol::Bgp));
                    frr::Router::new(&scenario.name, &step.node, &source, &step.frr).unwrap();
                    Some(step.node.as_str())
                }
                Step::Command(_) | Step::Netem(_) => None,
            })
            .collect();
        assert_eq!(routers, ["hub", "sp1", "sp2"]);
    }

    #[test]
    fn d11_opts_in_to_ipv6_telemetry_and_manages_both_bgp_routers() {
        let scenario: Scenario =
            serde_json::from_str(include_str!("../scenarios/d11-ipv6-anycast.json")).unwrap();
        validate(&scenario).unwrap();
        assert!(scenario.ipv6_telemetry);
        let source = Path::new(env!("CARGO_MANIFEST_DIR")).join("scenarios");
        let routers: Vec<_> = scenario
            .steps
            .iter()
            .filter_map(|step| match step {
                Step::Frr(step) => {
                    assert!(matches!(step.frr.protocol(), frr::Protocol::Bgp));
                    frr::Router::new(&scenario.name, &step.node, &source, &step.frr).unwrap();
                    Some(step.node.as_str())
                }
                Step::Command(_) | Step::Netem(_) => None,
            })
            .collect();
        assert_eq!(routers, ["r1", "r2"]);
    }

    #[test]
    fn typed_setup_does_not_accept_command_fields_or_other_protocols() {
        for step in [
            r#"{"node":"r1","frr":{"protocol":"ospf","config":"r1.conf"},"command":"true"}"#,
            r#"{"node":"r1","frr":{"protocol":"ospf","config":"r1.conf"},"retry_secs":3}"#,
            r#"{"node":"r1","frr":{"protocol":"ospf","config":"r1.conf"},"expect_stdout":"Full"}"#,
            r#"{"node":"r1","frr":{"protocol":"ospf","config":"r1.conf","pathspace":"custom"}}"#,
            r#"{"node":"r1","frr":{"protocol":"isis","config":"r1.conf"}}"#,
        ] {
            assert!(serde_json::from_str::<Step>(step).is_err(), "{step}");
        }
    }

    #[test]
    fn accepts_d07_netem_preset_and_preserves_the_action_in_artifacts() {
        let scenario: Scenario =
            serde_json::from_str(include_str!("../scenarios/ring-isis-netem.json")).unwrap();
        validate(&scenario).unwrap();
        let step = scenario
            .steps
            .iter()
            .find(|step| matches!(step, Step::Netem(_)))
            .unwrap();
        assert_eq!(step.retry_secs(), 0);
        assert_eq!(
            serde_json::to_value(step.action()).unwrap(),
            json!({"netem":{"action":"apply","interface":"r1-eth0","delay_ms":20}}),
        );
    }

    #[test]
    fn validates_netem_parameters_and_link_ownership() {
        let mut input = json!({
            "name":"demo",
            "nodes":[{"name":"r1","kind":"host"},{"name":"s1","kind":"switch"}],
            "links":[{"a":"r1","b":"s1"}],
            "steps":[{"node":"r1","netem":{"action":"apply","interface":"r1-eth0","loss_percent":12.5}}]
        });
        assert!(validate(&serde_json::from_value(input.clone()).unwrap()).is_ok());
        for invalid in [
            json!({"action":"apply","interface":"r1-eth0"}),
            json!({"action":"apply","interface":"r1-eth0","loss_percent":-0.1}),
            json!({"action":"apply","interface":"r1-eth0","loss_percent":100.1}),
            json!({"action":"apply","interface":"r1-eth0","delay_ms":u64::MAX}),
            json!({"action":"apply","interface":"r1-eth01","delay_ms":20}),
            json!({"action":"apply","interface":"s1-eth1","delay_ms":20}),
        ] {
            input["steps"][0]["netem"] = invalid;
            assert!(validate(&serde_json::from_value(input.clone()).unwrap()).is_err());
        }
    }

    #[test]
    fn netem_steps_reject_unknown_or_mixed_fields() {
        for step in [
            r#"{"node":"r1","netem":{"action":"clear","interface":"r1-eth0","delay_ms":20}}"#,
            r#"{"node":"r1","netem":{"action":"apply","interface":"r1-eth0","delay_ms":-1}}"#,
            r#"{"node":"r1","netem":{"action":"clear","interface":"r1-eth0"},"retry_secs":4}"#,
            r#"{"node":"r1","netem":{"action":"clear","interface":"r1-eth0"},"command":"true"}"#,
            r#"{"node":"r1","netem":{"action":"clear","interface":"r1-eth0"},"frr":{"protocol":"ospf","config":"r1.conf"}}"#,
        ] {
            assert!(serde_json::from_str::<Step>(step).is_err(), "{step}");
        }
    }

    #[test]
    fn validates_frr_host_uniqueness_and_timeout() {
        let step = json!({"node":"r1", "frr":{"protocol":"bgp", "config":"r1.conf"}});
        let mut input = json!({
            "name":"demo",
            "nodes":[{"name":"r1","kind":"host"},{"name":"s1","kind":"switch"}],
            "links":[],
            "steps":[step]
        });
        assert!(validate(&serde_json::from_value(input.clone()).unwrap()).is_ok());

        input["steps"] = json!([step, step]);
        assert!(validate(&serde_json::from_value(input.clone()).unwrap()).is_err());

        input["steps"] = json!([step]);
        input["steps"][0]["node"] = json!("s1");
        assert!(validate(&serde_json::from_value(input.clone()).unwrap()).is_err());

        input["steps"][0]["node"] = json!("r1");
        input["steps"][0]["timeout_secs"] = json!(0);
        assert!(validate(&serde_json::from_value(input).unwrap()).is_err());
    }

    #[test]
    fn command_result_preserves_flat_command_field() {
        let step: Step = serde_json::from_value(json!({"node":"r1", "command":"true"})).unwrap();
        let result = StepResult {
            step_id: None,
            node: step.node(),
            action: step.action(),
            exit_code: Some(0),
            duration_ms: 3,
            started_at_ms: 10,
            ended_at_ms: 13,
            attempt: 1,
            success: true,
        };
        assert_eq!(
            serde_json::to_value(&result).unwrap(),
            json!({
                "node":"r1", "command":"true", "exit_code":0, "duration_ms":3,
                "started_at_ms":10, "ended_at_ms":13,
                "attempt":1, "success":true
            })
        );
    }

    #[test]
    fn switch_defaults_to_ovs_standalone() {
        let s: Scenario = serde_json::from_str(
            r#"{"name":"test","nodes":[{"name":"h1","kind":"host"}],"links":[],"steps":[]}"#,
        )
        .unwrap();
        assert_eq!(s.switch, "ovs,failMode=standalone");
        assert!(validate(&s).is_ok());
    }

    #[test]
    fn switch_field_is_parsed_and_empty_is_rejected() {
        let s: Scenario = serde_json::from_str(r#"{"name":"test","switch":"lxbr","nodes":[{"name":"s1","kind":"switch"}],"links":[],"steps":[]}"#).unwrap();
        assert_eq!(s.switch, "lxbr");
        assert!(validate(&s).is_ok());
        let empty: Scenario = serde_json::from_str(r#"{"name":"test","switch":"  ","nodes":[{"name":"s1","kind":"switch"}],"links":[],"steps":[]}"#).unwrap();
        assert!(validate(&empty).is_err());
    }

    #[test]
    fn validates_the_port_allocated_after_an_explicit_port() {
        let mut input = json!({
            "name": "test",
            "nodes": [
                {"name": "r1", "kind": "host"},
                {"name": "r2", "kind": "host"},
                {"name": "r3", "kind": "host"}
            ],
            "links": [{"a": "r1", "b": "r2", "port_a": 1}, {"a": "r1", "b": "r3"}],
            "steps": [{"node": "r1", "netem": {"action": "clear", "interface": "r1-eth2"}}]
        });
        let scenario = serde_json::from_value(input.clone()).unwrap();
        let topo = validate(&scenario).unwrap();
        assert_eq!(
            topo.ports.get("r1").unwrap().get(2),
            Some(&("r3".into(), 0))
        );

        input["links"][1]["port_a"] = json!(1);
        let scenario = serde_json::from_value(input).unwrap();
        assert!(validate(&scenario)
            .unwrap_err()
            .to_string()
            .contains("duplicate port r1:1"));
    }

    #[test]
    fn rejects_interface_name_over_kernel_limit() {
        let s: Scenario = serde_json::from_str(r#"{"name":"test","nodes":[{"name":"abcdefghi","kind":"host"},{"name":"r2","kind":"host"}],"links":[{"a":"abcdefghi","b":"r2","port_a":999}],"steps":[]}"#).unwrap();
        let error = validate(&s).unwrap_err().to_string();
        assert!(error.contains("15-character"), "{error}");
    }

    #[test]
    fn accepts_interface_name_at_kernel_limit() {
        let s: Scenario = serde_json::from_str(r#"{"name":"test","nodes":[{"name":"abcdefgh","kind":"host"},{"name":"r2","kind":"host"}],"links":[{"a":"abcdefgh","b":"r2","port_a":999}],"steps":[]}"#).unwrap();
        assert!(validate(&s).is_ok());
    }

    #[test]
    fn clos_capture_spans_the_ping_and_uplink_steps() {
        let s: Scenario =
            serde_json::from_str(include_str!("../scenarios/clos-ebgp.json")).unwrap();
        validate(&s).unwrap();
        let capture = s.capture.unwrap();
        assert_eq!(
            (capture.node.as_str(), capture.interface.as_str()),
            ("lf1", "lf1-eth2")
        );
        let steps: Vec<_> = s
            .steps
            .iter()
            .filter_map(|step| match step {
                Step::Command(step) => step.id.as_deref().map(|id| (id, step.command.as_str())),
                Step::Frr(_) | Step::Netem(_) => None,
            })
            .collect();
        assert_eq!(
            steps,
            [
                (capture.start_step.as_str(), "ping -c 1 -W 2 10.10.2.2"),
                ("uplink-down", "ip link set dev lf1-eth0 down"),
                ("failover-ping", "ping -c 1 -W 2 10.10.2.2"),
                ("uplink-up", "ip link set dev lf1-eth0 up"),
                (capture.end_step.as_str(), "ping -c 1 -W 2 10.10.2.2"),
            ]
        );
    }

    #[test]
    fn rejects_capture_on_an_unlinked_interface_or_with_invalid_step_ids() {
        let fixture = include_str!("../scenarios/clos-ebgp.json");
        for (field, replacement, error) in [
            (
                r#""interface": "lf1-eth2""#,
                r#""interface": "lf1-eth3""#,
                "not a linked interface",
            ),
            (
                r#""end_step": "recovery-ping""#,
                r#""end_step": "missing""#,
                "execution order",
            ),
            (
                r#""id": "recovery-ping""#,
                r#""id": "baseline-ping""#,
                "duplicate step ID",
            ),
        ] {
            let modified = fixture.replace(field, replacement);
            assert_ne!(modified, fixture);
            let s: Scenario = serde_json::from_str(&modified).unwrap();
            let message = validate(&s).unwrap_err().to_string();
            assert!(message.contains(error), "{message}");
        }

        let reversed = fixture
            .replace(
                r#""end_step": "recovery-ping""#,
                r#""end_step": "baseline-ping""#,
            )
            .replace(
                r#""start_step": "baseline-ping""#,
                r#""start_step": "uplink-up""#,
            );
        let s: Scenario = serde_json::from_str(&reversed).unwrap();
        assert!(validate(&s)
            .unwrap_err()
            .to_string()
            .contains("execution order"));
    }

    #[test]
    fn interface_scope_excludes_other_nodes() {
        let raw = br#"[{"ifname":"s1","x":1},{"ifname":"s2","x":2},{"ifname":"s3","x":3},{"ifname":"s1-eth1","x":4},{"ifname":"s2-eth1","x":5},{"ifname":"lo","x":6}]"#;
        let (bytes, scoped) = scope_interfaces("s1", raw, "ifname");
        assert!(scoped);
        let scoped_json: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
        let names: Vec<_> = scoped_json
            .as_array()
            .unwrap()
            .iter()
            .map(|item| item["ifname"].as_str().unwrap())
            .collect();
        assert_eq!(names, ["s1", "s1-eth1", "lo"]);
    }

    #[test]
    fn interface_scope_keeps_unscoped_records() {
        let raw = br#"[{"dst":"10.0.0.0/8","dev":"s2"},{"dst":"10.1.0.0/16","dev":"s1"},{"dst":"192.0.2.0/24","type":"blackhole"}]"#;
        let (bytes, scoped) = scope_interfaces("s1", raw, "dev");
        assert!(scoped);
        let scoped_json: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
        let routes: Vec<_> = scoped_json
            .as_array()
            .unwrap()
            .iter()
            .map(|item| item["dst"].as_str().unwrap())
            .collect();
        assert_eq!(routes, ["10.1.0.0/16", "192.0.2.0/24"]);
    }

    #[test]
    fn interface_scope_preserves_unparseable_output() {
        let raw = b"not json\n";
        let (bytes, scoped) = scope_interfaces("s1", raw, "ifname");
        assert_eq!(bytes, raw);
        assert!(!scoped);
    }
}
