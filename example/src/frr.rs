use crate::{Result, INTERRUPTED};
use serde::{Deserialize, Serialize};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::net::IpAddr;
use std::os::unix::fs::{FileTypeExt, OpenOptionsExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::Ordering;
use std::thread;
use std::time::{Duration, Instant};

const CONFIG_ROOT: &str = "/etc/frr";
pub(crate) const RUNTIME_ROOT: &str = "/var/run/frr";
const POLL_INTERVAL: Duration = Duration::from_millis(25);

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Protocol {
    Ospf,
    Bgp,
    Static,
    OspfBgp,
}

impl Protocol {
    pub(crate) fn daemons(self) -> &'static [&'static str] {
        match self {
            Self::Ospf => &["ospfd"],
            Self::Bgp => &["bgpd"],
            Self::Static => &["staticd"],
            Self::OspfBgp => &["ospfd", "bgpd"],
        }
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct StaticRoute {
    network: IpAddr,
    prefix_len: u8,
    next_hop: IpAddr,
    #[serde(skip_serializing_if = "Option::is_none")]
    interface: Option<String>,
}

impl StaticRoute {
    fn frr_line(&self) -> Result<String> {
        let (protocol, max_len, host_bits) = match self.network {
            IpAddr::V4(ip) => ("ip", 32, u32::from(ip).trailing_zeros()),
            IpAddr::V6(ip) => ("ipv6", 128, u128::from(ip).trailing_zeros()),
        };
        if self.prefix_len > max_len
            || u32::from(max_len - self.prefix_len) > host_bits
            || self.network.is_ipv4() != self.next_hop.is_ipv4()
            || self.next_hop.is_unspecified()
            || self.next_hop.is_multicast()
        {
            return Err("invalid static FRR route prefix or next hop".into());
        }
        let route = format!(
            "{protocol} route {}/{} {}",
            self.network, self.prefix_len, self.next_hop
        );
        if let Some(interface) = &self.interface {
            mn_netlink::validate_ifname(interface)?;
            return Ok(format!("{route} {interface}\n"));
        }
        Ok(format!("{route}\n"))
    }
}

#[derive(Deserialize, Serialize)]
#[serde(tag = "protocol", rename_all = "lowercase", deny_unknown_fields)]
pub(crate) enum Setup {
    Ospf {
        config: PathBuf,
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        bfd: bool,
    },
    Bgp {
        config: PathBuf,
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        rpki: bool,
    },
    Static {
        routes: Vec<StaticRoute>,
    },
    OspfBgp {
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        bfd: bool,
        ospf_config: PathBuf,
        bgp_config: PathBuf,
    },
}

impl Setup {
    pub(crate) fn protocol(&self) -> Protocol {
        match self {
            Self::Ospf { .. } => Protocol::Ospf,
            Self::Bgp { .. } => Protocol::Bgp,
            Self::OspfBgp { .. } => Protocol::OspfBgp,
            Self::Static { .. } => Protocol::Static,
        }
    }

    fn configs(&self, scenario_dir: &Path) -> Result<Vec<(&'static str, String)>> {
        let read = |path: &Path, protocol| read_config(scenario_dir, path, protocol);
        let mut configs = match self {
            Self::Static { routes } => vec![(
                "staticd",
                routes
                    .iter()
                    .map(StaticRoute::frr_line)
                    .collect::<Result<String>>()?,
            )],
            Self::Ospf { config, .. } => vec![("ospfd", read(config, "ospf")?)],
            Self::Bgp { config, .. } => vec![("bgpd", read(config, "bgp")?)],
            Self::OspfBgp {
                ospf_config,
                bgp_config,
                ..
            } => vec![
                ("ospfd", read(ospf_config, "ospf")?),
                ("bgpd", read(bgp_config, "bgp")?),
            ],
        };
        if self.bfd() {
            configs.insert(0, ("bfdd", "bfd\nexit\n".into()));
        }
        Ok(configs)
    }

    pub(crate) fn bfd(&self) -> bool {
        matches!(
            self,
            Self::Ospf { bfd: true, .. } | Self::OspfBgp { bfd: true, .. }
        )
    }
}

fn read_config(scenario_dir: &Path, path: &Path, protocol: &str) -> Result<String> {
    if path.as_os_str().is_empty()
        || path
            .components()
            .any(|part| !matches!(part, Component::Normal(_) | Component::CurDir))
    {
        return Err("FRR config must be a relative path inside the scenario directory".into());
    }
    let root = scenario_dir.canonicalize()?;
    let source = root.join(path).canonicalize()?;
    if !source.starts_with(&root) {
        return Err("FRR config resolves outside the scenario directory".into());
    }
    let mut file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(source)?;
    if !file.metadata()?.is_file() {
        return Err("FRR config must be a regular file".into());
    }
    let mut config = String::new();
    file.read_to_string(&mut config)?;
    if !config.lines().any(|line| {
        let mut words = line.split_ascii_whitespace();
        words.next() == Some("router") && words.next() == Some(protocol)
    }) {
        return Err(format!("FRR config must contain a router {protocol} statement").into());
    }
    Ok(config)
}

pub(crate) fn pathspace(scenario: &str, node: &str) -> String {
    format!("mnr-{scenario}-{node}")
}

pub(crate) struct Router {
    pub(crate) pathspace: String,
    protocol: Protocol,
    rpki: bool,
    configs: Vec<(&'static str, String)>,
    config_dir: Option<PathBuf>,
    runtime_dir: Option<PathBuf>,
    daemons: Vec<(&'static str, Child)>,
    ready: bool,
}

impl Router {
    pub(crate) fn new(
        scenario: &str,
        node: &str,
        scenario_dir: &Path,
        setup: &Setup,
    ) -> Result<Self> {
        let configs = setup.configs(scenario_dir).map_err(|error| match setup {
            Setup::Static { .. } => format!("FRR static routes for {node}: {error}"),
            Setup::Ospf { config, .. } | Setup::Bgp { config, .. } => {
                format!("FRR config for {node} at {}: {error}", config.display())
            }
            Setup::OspfBgp {
                ospf_config,
                bgp_config,
                ..
            } => format!(
                "FRR configs for {node} at {} and {}: {error}",
                ospf_config.display(),
                bgp_config.display()
            ),
        })?;
        Ok(Self {
            pathspace: pathspace(scenario, node),
            protocol: setup.protocol(),
            rpki: matches!(setup, Setup::Bgp { rpki: true, .. }),
            configs,
            config_dir: None,
            runtime_dir: None,
            daemons: Vec::new(),
            ready: false,
        })
    }

    pub(crate) fn config_dir(&self) -> Option<&Path> {
        self.config_dir.as_deref()
    }

    pub(crate) fn runtime_dir(&self) -> Option<&Path> {
        self.runtime_dir.as_deref()
    }

    pub(crate) fn daemon_names(&self) -> Vec<&str> {
        self.daemons.iter().map(|(name, _)| *name).collect()
    }

    pub(crate) fn active_protocol(&self) -> Option<Protocol> {
        self.ready.then_some(self.protocol)
    }

    pub(crate) fn stage(&mut self, node: &str, timeout_secs: u64) -> Result<()> {
        let dir = Path::new(CONFIG_ROOT).join(&self.pathspace);
        // Fail if the pathspace is already in use, and only clean up directories we create.
        fs::create_dir(&dir).map_err(|error| format!("create {}: {error}", dir.display()))?;
        let dir = self.config_dir.insert(dir);
        write_config(
            &dir.join("zebra.conf"),
            format!("hostname {node}\n").as_bytes(),
        )?;
        write_config(&dir.join("vtysh.conf"), b"")?;
        for (daemon, content) in &self.configs {
            let config = dir.join(format!("{daemon}.conf"));
            write_config(&config, content.as_bytes())?;
            let check = Command::new("timeout")
                .arg("--kill-after=2s")
                .arg(format!("{timeout_secs}s"))
                .args(["vtysh", "-C", "-N", &self.pathspace, "-f"])
                .arg(config)
                .output()?;
            if !check.status.success() {
                return Err(format!(
                    "FRR config validation failed in {} ({}): {}{}",
                    self.pathspace,
                    check.status,
                    String::from_utf8_lossy(&check.stdout),
                    String::from_utf8_lossy(&check.stderr),
                )
                .into());
            }
        }
        assign_frr_owner(dir)?;
        Ok(())
    }

    pub(crate) fn start(&mut self, namespace_pid: u32, timeout_secs: u64) -> Result<()> {
        let config = self
            .config_dir
            .as_deref()
            .ok_or("FRR config was not staged")?;
        let start = Instant::now();
        let timeout = Duration::from_secs(timeout_secs);
        match fs::create_dir(RUNTIME_ROOT) {
            // FRR drops root privileges and needs to traverse the new parent
            // directory even when the caller uses a restrictive umask.
            Ok(()) => fs::set_permissions(RUNTIME_ROOT, fs::Permissions::from_mode(0o755))?,
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
            Err(error) => return Err(error.into()),
        }
        let dir = Path::new(RUNTIME_ROOT).join(&self.pathspace);
        fs::create_dir(&dir).map_err(|error| format!("create {}: {error}", dir.display()))?;
        let dir = self.runtime_dir.insert(dir);
        assign_frr_owner(dir)?;

        let has_mgmtd = Path::new("/usr/lib/frr/mgmtd").try_exists()?;
        let daemons = has_mgmtd
            .then_some("mgmtd")
            .into_iter()
            .chain(std::iter::once("zebra"))
            .chain(self.configs.iter().map(|(daemon, _)| *daemon));
        for daemon in daemons {
            let log = File::create(dir.join(format!("{daemon}.log")))?;
            let mut launch = Command::new("mnexec");
            launch
                .arg("-a")
                .arg(namespace_pid.to_string())
                .arg(format!("/usr/lib/frr/{daemon}"))
                .args(if daemon == "bgpd" && self.rpki {
                    &["-M", "rpki"][..]
                } else {
                    &[]
                })
                .args(["-N", &self.pathspace]);
            if !has_mgmtd {
                launch.arg("-f").arg(config.join(format!("{daemon}.conf")));
            }
            let child = launch
                .arg("-i")
                .arg(dir.join(format!("{daemon}.pid")))
                .arg("-z")
                .arg(dir.join("zserv.api"))
                .args(["-P", "0", "--log", "stdout", "--log-level", "info"])
                .stdin(Stdio::null())
                .stderr(log.try_clone()?)
                .stdout(log)
                .spawn()
                .map_err(|error| format!("start {daemon} in {}: {error}", self.pathspace))?;
            self.daemons.push((daemon, child));
            loop {
                if INTERRUPTED.load(Ordering::SeqCst) {
                    return Err("interrupted".into());
                }
                for (name, child) in &mut self.daemons {
                    if let Some(status) = child.try_wait()? {
                        return Err(format!(
                            "{name} exited during startup in {} ({status})",
                            self.pathspace
                        )
                        .into());
                    }
                }
                if start.elapsed() >= timeout {
                    return Err(format!("timed out starting {daemon} in {}", self.pathspace).into());
                }
                let service_socket = if daemon == "mgmtd" {
                    "mgmtd_be.sock"
                } else {
                    "zserv.api"
                };
                if is_socket(&dir.join(format!("{daemon}.vty")))?
                    && is_socket(&dir.join(service_socket))?
                {
                    break;
                }
                thread::sleep(POLL_INTERVAL);
            }
        }
        if has_mgmtd {
            // Apply each validated file after all management backends have connected.
            for daemon in std::iter::once("zebra").chain(self.configs.iter().map(|(d, _)| *d)) {
                let remaining = timeout
                    .checked_sub(start.elapsed())
                    .ok_or_else(|| format!("configuration timed out in {}", self.pathspace))?;
                let result = Command::new("timeout")
                    .arg("--kill-after=2s")
                    .arg(format!("{:.6}s", remaining.as_secs_f64().max(0.000001)))
                    .args(["mnexec", "-a"])
                    .arg(namespace_pid.to_string())
                    .args(["vtysh", "-N", &self.pathspace, "-f"])
                    .arg(config.join(format!("{daemon}.conf")))
                    .output()?;
                if !result.status.success() {
                    return Err(format!(
                        "configure {daemon} in {} ({}): {}{}",
                        self.pathspace,
                        result.status,
                        String::from_utf8_lossy(&result.stdout),
                        String::from_utf8_lossy(&result.stderr)
                    )
                    .into());
                }
            }
        }
        self.ready = true;
        Ok(())
    }

    pub(crate) fn stop(&mut self) -> Result<()> {
        let mut errors = Vec::new();
        for (daemon, child) in self.daemons.iter_mut().rev() {
            if let Err(error) = stop_child(child) {
                errors.push(format!("stop {daemon} in {}: {error}", self.pathspace));
            }
        }
        if errors.is_empty() {
            self.daemons.clear();
            self.ready = false;
            Ok(())
        } else {
            Err(errors.join("; ").into())
        }
    }

    pub(crate) fn cleanup(&mut self) -> Result<()> {
        let mut errors = Vec::new();
        for dir in [&mut self.runtime_dir, &mut self.config_dir] {
            if let Some(path) = dir {
                match fs::remove_dir_all(path.as_path()) {
                    Ok(()) => *dir = None,
                    Err(error) if error.kind() == io::ErrorKind::NotFound => *dir = None,
                    Err(error) => errors.push(format!("remove {}: {error}", path.display())),
                }
            }
        }
        if errors.is_empty() {
            Ok(())
        } else {
            Err(errors.join("; ").into())
        }
    }
}

impl Drop for Router {
    fn drop(&mut self) {
        let _ = self.stop();
        let _ = self.cleanup();
    }
}

fn is_socket(path: &Path) -> io::Result<bool> {
    match path.symlink_metadata() {
        Ok(metadata) => Ok(metadata.file_type().is_socket()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error),
    }
}

fn write_config(path: &Path, contents: &[u8]) -> io::Result<()> {
    OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o640)
        .open(path)?
        .write_all(contents)
}

fn assign_frr_owner(path: &Path) -> Result<()> {
    let owner = Command::new("chown")
        .args(["-R", "frr:frr"])
        .arg(path)
        .output()?;
    if !owner.status.success() {
        return Err(format!(
            "cannot set FRR owner of {}: {}",
            path.display(),
            String::from_utf8_lossy(&owner.stderr),
        )
        .into());
    }
    Ok(())
}

fn stop_child(child: &mut Child) -> io::Result<()> {
    if child.try_wait()?.is_some() {
        return Ok(());
    }
    // A tracked child cannot have its PID reused before it is reaped.
    let sent = unsafe { libc::kill(child.id() as libc::pid_t, libc::SIGTERM) };
    if sent == 0 {
        let start = Instant::now();
        while start.elapsed() < Duration::from_millis(500) {
            if child.try_wait()?.is_some() {
                return Ok(());
            }
            thread::sleep(POLL_INTERVAL);
        }
    }
    child.kill()?;
    child.wait()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_invalid_inline_static_routes() {
        for (network, prefix_len, next_hop) in [
            ("192.0.2.1", 24, "192.0.2.10"),
            ("192.0.2.0", 33, "192.0.2.10"),
            ("2001:db8::", 64, "192.0.2.10"),
            ("2001:db8::", 64, "ff02::1"),
        ] {
            let route = StaticRoute {
                network: network.parse().unwrap(),
                prefix_len,
                next_hop: next_hop.parse().unwrap(),
                interface: None,
            };
            assert!(route.frr_line().is_err());
        }
    }

    #[test]
    fn scopes_ipv6_link_local_static_routes_to_an_interface() {
        let mut route: StaticRoute = serde_json::from_value(serde_json::json!({
            "network": "2001:db8:2::",
            "prefix_len": 64,
            "next_hop": "fe80::2",
        }))
        .unwrap();
        assert_eq!(
            route.frr_line().unwrap(),
            "ipv6 route 2001:db8:2::/64 fe80::2\n"
        );
        route.interface = Some("r1-eth2".into());
        assert_eq!(
            route.frr_line().unwrap(),
            "ipv6 route 2001:db8:2::/64 fe80::2 r1-eth2\n"
        );
        route.interface = Some("r1-eth2\nend".into());
        assert!(route.frr_line().is_err());
    }

    #[test]
    fn ospf_starts_bfdd_before_ospfd_only_when_requested() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("scenarios");
        for (bfd, expected) in [(false, vec!["ospfd"]), (true, vec!["bfdd", "ospfd"])] {
            let setup = Setup::Ospf {
                config: "frr/ospf-multi-area/cr1.conf".into(),
                bfd,
            };
            let names: Vec<_> = setup
                .configs(&root)
                .unwrap()
                .into_iter()
                .map(|(name, _)| name)
                .collect();
            assert_eq!(names, expected);
        }
    }

    #[test]
    fn rejects_invalid_config_paths() {
        let source = Path::new(env!("CARGO_MANIFEST_DIR")).join("scenarios");
        for invalid in [
            "",
            "/etc/frr/ospfd.conf",
            "../README.md",
            "absent.conf",
            "frr",
        ] {
            let setup = Setup::Ospf {
                config: invalid.into(),
                bfd: false,
            };
            assert!(setup.configs(&source).is_err(), "{invalid}");
        }
    }

    #[test]
    fn rejects_config_for_different_protocol() {
        let source = Path::new(env!("CARGO_MANIFEST_DIR")).join("scenarios");
        let setup = Setup::Bgp {
            rpki: false,
            config: "frr/ospf-multi-area/cr1.conf".into(),
        };
        let error = setup.configs(&source).unwrap_err().to_string();
        assert!(error.contains("router bgp"), "{error}");
    }
}
