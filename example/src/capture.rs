use crate::{artifact_file, check_interrupted, event, timestamp, Result};
use serde::Deserialize;
use serde_json::json;
use std::fs;
use std::io;
use std::os::unix::process::{CommandExt, ExitStatusExt};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

const PCAP: &str = "capture.pcap";
const STDERR: &str = "capture.stderr";

#[derive(Default, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Preset {
    #[default]
    Icmp,
    Bgp,
}

impl Preset {
    fn tcpdump_args(&self) -> &'static [&'static str] {
        match self {
            Self::Icmp => &["-s", "128", "-w", "-", "--", "icmp"],
            Self::Bgp => &["-s", "0", "-w", "-", "--", "tcp", "port", "179"],
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Config {
    #[serde(default)]
    preset: Preset,
    pub(crate) node: String,
    pub(crate) interface: String,
    pub(crate) start_step: String,
    pub(crate) end_step: String,
}

pub(crate) struct Capture<'a> {
    child: Option<Child>,
    config: &'a Config,
    dir: &'a Path,
}

impl<'a> Capture<'a> {
    pub(crate) fn start(config: &'a Config, namespace_pid: u32, dir: &'a Path) -> Result<Self> {
        let stderr = dir.join(STDERR);
        // Keep the path and ownership in the runner; tcpdump writes PCAP to
        // the inherited stdout descriptor after entering the host namespace.
        let child = Command::new("timeout")
            .args(["--foreground", "--signal=INT", "--kill-after=2s", "240s"])
            .arg("mnexec")
            .arg("-a")
            .arg(namespace_pid.to_string())
            .args(["tcpdump", "--immediate-mode", "-U", "-i"])
            .arg(&config.interface)
            .args(["-c", "4096"])
            .args(config.preset.tcpdump_args())
            .env("LC_ALL", "C")
            .stdin(Stdio::null())
            .stdout(artifact_file(&dir.join(PCAP), false)?)
            .stderr(artifact_file(&stderr, false)?)
            .process_group(0)
            .spawn()?;
        let mut capture = Self {
            child: Some(child),
            config,
            dir,
        };

        // tcpdump reports this only after it activates the interface,
        // installs the filter, and opens the capture output.
        let marker = format!("tcpdump: listening on {},", config.interface);
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            check_interrupted()?;
            if let Some(status) = capture.child.as_mut().unwrap().try_wait()? {
                return Err(
                    format!("tcpdump exited during startup ({status}); see {STDERR}").into(),
                );
            }
            if fs::read_to_string(&stderr)?
                .lines()
                .any(|line| line.starts_with(&marker))
            {
                break;
            }
            if Instant::now() >= deadline {
                return Err(format!("tcpdump did not become ready within 5s; see {STDERR}").into());
            }
            thread::sleep(Duration::from_millis(10));
        }
        event(
            dir,
            json!({"event":"capture_ready", "timestamp_ms":timestamp(), "node":config.node,
                "interface":config.interface, "pcap":PCAP}),
        )?;
        Ok(capture)
    }

    pub(crate) fn end_step(&self) -> &str {
        &self.config.end_step
    }

    pub(crate) fn stop(&mut self) -> Result<()> {
        let Some(mut child) = self.child.take() else {
            return Ok(());
        };
        let early_exit = child.try_wait()?.is_some();
        // timeout forwards SIGINT to tcpdump, reaps it, and escalates to
        // SIGKILL after two seconds if tcpdump does not finish flushing.
        let mut signal_error = None;
        if !early_exit && unsafe { libc::kill(child.id() as libc::pid_t, libc::SIGINT) } != 0 {
            let error = io::Error::last_os_error();
            if error.raw_os_error() != Some(libc::ESRCH) {
                signal_error = Some(error);
            }
        }
        let status = child.wait()?;
        event(
            self.dir,
            json!({"event":"capture_stopped", "timestamp_ms":timestamp(), "node":self.config.node,
                "interface":self.config.interface, "pcap":PCAP, "exit_code":status.code(),
                "signal":status.signal(), "early_exit":early_exit}),
        )?;
        if let Some(error) = signal_error {
            return Err(error.into());
        }
        if early_exit || !status.success() {
            return Err(format!(
                "tcpdump exited before the capture could be stopped ({status}); see {STDERR}"
            )
            .into());
        }
        Ok(())
    }
}

impl Drop for Capture<'_> {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}
