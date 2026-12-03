use crate::{event, timestamp, Result};
use mn_link::{NetemConfig, Tc};
use mn_net::Mininet;
use mn_netlink::{setns_name, Netlink};
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::collections::BTreeMap;
use std::path::Path;
use std::time::Duration;

#[derive(Deserialize, Serialize)]
#[serde(tag = "action", rename_all = "lowercase", deny_unknown_fields)]
pub enum Action {
    Apply {
        interface: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        delay_ms: Option<u64>,
        #[serde(skip_serializing_if = "Option::is_none")]
        loss_percent: Option<f64>,
    },
    Clear {
        interface: String,
    },
}

impl Action {
    pub fn interface(&self) -> &str {
        match self {
            Self::Apply { interface, .. } | Self::Clear { interface } => interface,
        }
    }

    pub fn validate(&self) -> Result<()> {
        if let Self::Apply {
            delay_ms,
            loss_percent,
            ..
        } = self
        {
            if delay_ms.is_none() && loss_percent.is_none() {
                return Err("netem apply requires delay_ms, loss_percent, or both".into());
            }
            // TCA_NETEM_LATENCY64 represents delay as a signed nanosecond count.
            if delay_ms.is_some_and(|ms| ms > i64::MAX as u64 / 1_000_000) {
                return Err("netem delay_ms exceeds the kernel's latency range".into());
            }
            if loss_percent.is_some_and(|loss| !(0.0..=100.0).contains(&loss)) {
                return Err("netem loss_percent must be between 0 and 100".into());
            }
        }
        Ok(())
    }
}

#[derive(Default)]
pub struct Active<'a> {
    interfaces: BTreeMap<(&'a str, &'a str), u32>,
}

impl<'a> Active<'a> {
    pub fn execute(&mut self, net: &Mininet, node: &'a str, action: &'a Action) -> Result<String> {
        let interface = action.interface();
        let key = (node, interface);
        match action {
            Action::Apply {
                delay_ms,
                loss_percent,
                ..
            } => {
                if self.interfaces.contains_key(&key) {
                    return Err(format!("netem already active on {node}/{interface}; clear it before applying again").into());
                }
                let index = in_node_namespace(net, node, |nl| {
                    let tc = Tc;
                    let index = nl.link_index(interface)?.ok_or_else(|| {
                        mn_link::Error::InvalidInput(format!("interface {interface} disappeared"))
                    })?;
                    if let Some(root) = tc
                        .qdisc_list(nl, interface)?
                        .into_iter()
                        .find(|qdisc| qdisc.is_explicit_root())
                    {
                        return Err(mn_link::Error::InvalidInput(format!(
                            "{node}/{interface} already has an explicit {} root qdisc (handle {:#x})",
                            root.kind, root.handle
                        )));
                    }
                    tc.add_netem_index(
                        nl,
                        index,
                        &NetemConfig {
                            delay: delay_ms.map(Duration::from_millis),
                            loss_percent: *loss_percent,
                            ..Default::default()
                        },
                    )?;
                    Ok(index)
                })?;
                self.interfaces.insert(key, index);
                Ok(format!("applied netem on {node}/{interface}\n"))
            }
            Action::Clear { .. } => {
                let index = *self
                    .interfaces
                    .get(&key)
                    .ok_or_else(|| format!("no runner-owned netem on {node}/{interface}"))?;
                let removed = clear(net, node, index)?;
                self.interfaces.remove(&key);
                let status = if removed { "cleared" } else { "already absent" };
                Ok(format!("netem {status} on {node}/{interface}\n"))
            }
        }
    }

    pub fn cleanup(self, net: &Mininet, dir: &Path) -> Vec<String> {
        let mut errors = Vec::new();
        for ((node, interface), index) in self.interfaces {
            let result = clear(net, node, index);
            let error = result.as_ref().err().map(ToString::to_string);
            if let Err(error) = event(
                dir,
                json!({
                    "event": "netem_cleanup",
                    "timestamp_ms": timestamp(),
                    "node": node,
                    "interface": interface,
                    "removed": result.ok(),
                    "error": error,
                }),
            ) {
                errors.push(error.to_string());
            }
            if let Some(error) = error {
                errors.push(format!("netem cleanup on {node}/{interface}: {error}"));
            }
        }
        errors
    }
}

fn clear(net: &Mininet, node: &str, index: u32) -> Result<bool> {
    in_node_namespace(net, node, |nl| Tc.del_netem_index(nl, index))
}

fn in_node_namespace<T: Send>(
    net: &Mininet,
    node: &str,
    operation: impl FnOnce(&Netlink) -> mn_link::Result<T> + Send,
) -> Result<T> {
    let node = net.node(node).ok_or("node disappeared")?;
    if !node.in_namespace {
        return Ok(operation(&Netlink::new()?)?);
    }
    let namespace = node.netns().ok_or("node has no network namespace")?;
    // setns affects only the calling thread. Joining before returning also
    // keeps the runner single-threaded when Mininet next forks.
    std::thread::scope(|scope| {
        let worker = std::thread::Builder::new().spawn_scoped(scope, move || {
            setns_name(namespace)?;
            operation(&Netlink::new()?)
        })?;
        Ok(worker
            .join()
            .map_err(|_| "netem namespace worker panicked")??)
    })
}
