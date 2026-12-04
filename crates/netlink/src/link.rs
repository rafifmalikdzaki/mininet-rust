//! Link operations over rtnetlink — the Rust equivalents of the `ip link`
//! shell-outs in `mininet/util.py` (`makeIntfPair`, `moveIntf`) and
//! `mininet/node.py`/`mininet/link.py` (`ip link set dev ... up`,
//! `ip link set ... name ...`, `ip link set ... address ...`).

use futures::StreamExt;
use netlink_packet_route::link::{LinkAttribute, LinkFlags, LinkInfo as LinkInfoAttr, LinkMessage};
use rtnetlink::{LinkUnspec, LinkVeth};

use crate::{Error, Netlink, Result};

/// Maximum length of an interface name (IFNAMSIZ - 1), like iproute2.
pub const IFNAMSIZ_MAX: usize = 15;

/// Summary of a kernel link (interface), from `RTM_GETLINK` dumps.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LinkInfo {
    /// Kernel interface index.
    pub index: u32,
    /// Interface name (`lo`, `eth0`, `h1-eth0`, ...).
    pub name: String,
    /// Whether `IFF_UP` is set.
    pub is_up: bool,
    /// Kind string (`veth`, `device`, `bridge`, ...) if reported.
    pub kind: Option<String>,
}

impl LinkInfo {
    fn from_message(msg: &LinkMessage) -> Self {
        let name = msg
            .attributes
            .iter()
            .find_map(|a| match a {
                LinkAttribute::IfName(n) => Some(n.clone()),
                _ => None,
            })
            .unwrap_or_default();
        let kind = msg.attributes.iter().find_map(|a| match a {
            LinkAttribute::LinkInfo(infos) => infos.iter().find_map(|i| match i {
                LinkInfoAttr::Kind(k) => Some(k.to_string()),
                _ => None,
            }),
            _ => None,
        });
        Self {
            index: msg.header.index,
            name,
            is_up: msg.header.flags.contains(LinkFlags::Up),
            kind,
        }
    }
}

/// Validate an interface name (IFNAMSIZ rules: ≤ 15 bytes, no `/`, `:`,
/// NUL or whitespace).
pub fn validate_ifname(name: &str) -> Result<()> {
    if name.is_empty() || name.len() > IFNAMSIZ_MAX {
        return Err(Error::InvalidInput(format!(
            "interface name must be 1..={IFNAMSIZ_MAX} bytes: {name:?}"
        )));
    }
    if name
        .bytes()
        .any(|b| matches!(b, b'/' | b':' | b'\0') || b.is_ascii_whitespace())
    {
        return Err(Error::InvalidInput(format!(
            "interface name contains invalid characters: {name:?}"
        )));
    }
    Ok(())
}

/// Parse a MAC address string (`00:11:22:33:44:55`) into 6 bytes.
pub fn parse_mac(s: &str) -> Result<[u8; 6]> {
    let parts: Vec<&str> = s.split(':').collect();
    if parts.len() != 6 {
        return Err(Error::InvalidInput(format!(
            "MAC address must have 6 octets: {s:?}"
        )));
    }
    let mut mac = [0u8; 6];
    for (i, p) in parts.iter().enumerate() {
        if p.len() != 2 {
            return Err(Error::InvalidInput(format!(
                "MAC octet must be 2 hex digits: {s:?}"
            )));
        }
        mac[i] = u8::from_str_radix(p, 16)
            .map_err(|_| Error::InvalidInput(format!("bad MAC hex: {s:?}")))?;
    }
    Ok(mac)
}

impl Netlink {
    /// Dump all links (equivalent of `ip link show`). Works unprivileged.
    pub fn link_list(&self) -> Result<Vec<LinkInfo>> {
        self.run(self.link_list_async())
    }

    /// Async inner of [`link_list`](Self::link_list) — await this (never
    /// `run`) when already inside another `run` future, otherwise tokio
    /// panics with "cannot start a runtime from within a runtime".
    pub(crate) async fn link_list_async(&self) -> Result<Vec<LinkInfo>> {
        let mut stream = self.handle.link().get().execute();
        let mut out = Vec::new();
        while let Some(msg) = stream.next().await {
            out.push(LinkInfo::from_message(&msg?));
        }
        Ok(out)
    }

    /// Look up the kernel index of interface `name` (`ip link show dev <name>`).
    pub fn link_index(&self, name: &str) -> Result<Option<u32>> {
        self.run(self.link_index_async(name))
    }

    /// Async inner of [`link_index`](Self::link_index).
    pub(crate) async fn link_index_async(&self, name: &str) -> Result<Option<u32>> {
        Ok(self.link_get_async(name).await?.map(|link| link.index))
    }

    /// Full [`LinkInfo`] for `name`, or `None` if it does not exist.
    pub fn link_get(&self, name: &str) -> Result<Option<LinkInfo>> {
        self.run(self.link_get_async(name))
    }

    /// Async inner of [`link_get`](Self::link_get).
    pub(crate) async fn link_get_async(&self, name: &str) -> Result<Option<LinkInfo>> {
        if validate_ifname(name).is_err() {
            return Ok(None);
        }
        let mut result = self.handle.link().get().match_name(name).execute();
        match result.next().await {
            Some(Ok(message)) => {
                let link = LinkInfo::from_message(&message);
                Ok((link.name == name).then_some(link))
            }
            Some(Err(rtnetlink::Error::NetlinkError(err))) if err.raw_code() == -libc::ENODEV => {
                Ok(None)
            }
            Some(Err(err)) => Err(err.into()),
            None => Ok(None),
        }
    }

    fn require_index(&self, name: &str) -> Result<u32> {
        self.link_index(name)?
            .ok_or_else(|| Error::Other(format!("no such interface: {name:?}")))
    }

    /// Create a veth pair (equivalent of
    /// `ip link add name <name> type veth peer name <peer>`).
    ///
    /// Fails if either name already exists. Optionally set MAC addresses on
    /// both ends, like `makeIntfPair(..., addr1, addr2)` in
    /// `mininet/util.py`.
    pub fn veth_create(
        &self,
        name: &str,
        peer: &str,
        mac: Option<[u8; 6]>,
        peer_mac: Option<[u8; 6]>,
    ) -> Result<()> {
        validate_ifname(name)?;
        validate_ifname(peer)?;
        if name == peer {
            return Err(Error::InvalidInput(
                "veth pair ends must have different names".to_string(),
            ));
        }
        self.run(async {
            let msg = LinkVeth::new(name, peer).build();
            self.handle.link().add(msg).execute().await?;
            Ok::<(), rtnetlink::Error>(())
        })?;
        if let Some(mac) = mac {
            self.link_set_mac(name, mac)?;
        }
        if let Some(peer_mac) = peer_mac {
            self.link_set_mac(peer, peer_mac)?;
        }
        Ok(())
    }

    /// Create a veth pair, deleting any pre-existing interfaces with the
    /// same names first — mirrors `makeIntfPair(..., deleteIntfs=True)` which
    /// runs `ip link del <intf>` before creating the pair.
    pub fn veth_create_replacing(
        &self,
        name: &str,
        peer: &str,
        mac: Option<[u8; 6]>,
        peer_mac: Option<[u8; 6]>,
    ) -> Result<()> {
        for intf in [name, peer] {
            if self.link_index(intf)?.is_some() {
                self.link_delete(intf)?;
            }
        }
        self.veth_create(name, peer, mac, peer_mac)
    }

    /// Delete an interface (equivalent of `ip link del <name>`).
    pub fn link_delete(&self, name: &str) -> Result<()> {
        let idx = self.require_index(name)?;
        self.run(async { self.handle.link().del(idx).execute().await })?;
        Ok(())
    }

    /// Bring an interface up or down (equivalent of
    /// `ip link set dev <name> up|down`).
    pub fn link_set_up(&self, name: &str, up: bool) -> Result<()> {
        let idx = self.require_index(name)?;
        self.run(async {
            let builder = LinkUnspec::new_with_index(idx);
            let builder = if up { builder.up() } else { builder.down() };
            let msg = builder.build();
            self.handle.link().set(msg).execute().await
        })?;
        Ok(())
    }

    /// Rename an interface (equivalent of `ip link set <name> name <new>`).
    pub fn link_rename(&self, name: &str, new_name: &str) -> Result<()> {
        validate_ifname(new_name)?;
        let idx = self.require_index(name)?;
        self.run(async {
            let msg = LinkUnspec::new_with_index(idx).name(new_name).build();
            self.handle.link().set(msg).execute().await
        })?;
        Ok(())
    }

    /// Set the MAC address of an interface (equivalent of
    /// `ip link set dev <name> address <mac>`).
    pub fn link_set_mac(&self, name: &str, mac: [u8; 6]) -> Result<()> {
        let idx = self.require_index(name)?;
        self.run(async {
            let msg = LinkUnspec::new_with_index(idx)
                .address(mac.to_vec())
                .build();
            self.handle.link().set(msg).execute().await
        })?;
        Ok(())
    }

    /// Move an interface into the network namespace of process `pid`
    /// (equivalent of `ip link set <name> netns <pid>`, i.e.
    /// `moveIntf(intf, node)` in `mininet/util.py`).
    pub fn move_to_netns_pid(&self, name: &str, pid: u32) -> Result<()> {
        let idx = self.require_index(name)?;
        self.run(async {
            let msg = LinkUnspec::new_with_index(idx).setns_by_pid(pid).build();
            self.handle.link().set(msg).execute().await
        })?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::root_tests_enabled;

    #[test]
    fn parse_mac_accepts_valid_addresses() {
        assert_eq!(
            parse_mac("00:11:22:33:44:55").unwrap(),
            [0x00, 0x11, 0x22, 0x33, 0x44, 0x55]
        );
        assert_eq!(
            parse_mac("aa:bb:cc:dd:ee:ff").unwrap(),
            [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff]
        );
    }

    #[test]
    fn parse_mac_rejects_invalid_addresses() {
        for bad in [
            "",
            "00:11:22:33:44",
            "00:11:22:33:44:55:66",
            "0:11:22:33:44:55",
            "00:11:22:33:44:5g",
            "00-11-22-33-44-55",
        ] {
            assert!(parse_mac(bad).is_err(), "{bad:?} should be rejected");
        }
    }

    #[test]
    fn validate_ifname_enforces_ifnamsiz() {
        assert!(validate_ifname("h1-eth0").is_ok());
        assert!(validate_ifname("a").is_ok());
        assert!(validate_ifname(&"x".repeat(15)).is_ok());
        assert!(validate_ifname("").is_err());
        assert!(validate_ifname(&"x".repeat(16)).is_err());
        assert!(validate_ifname("a/b").is_err());
        assert!(validate_ifname("a:b").is_err());
        assert!(validate_ifname("a b").is_err());
    }

    // ------------------------------------------------------------------
    // Root-gated tests. These create/move/delete kernel interfaces and
    // must run on a privileged Linux host/CI runner:
    //   MN_RUST_ROOT_TESTS=1 cargo test -p mn-netlink -- --ignored --test-threads=1
    // ------------------------------------------------------------------

    #[test]
    #[ignore = "requires root + netns support on a privileged Linux host/CI; run with MN_RUST_ROOT_TESTS=1 cargo test -p mn-netlink -- --ignored --test-threads=1"]
    fn veth_pair_lifecycle() {
        if !root_tests_enabled() {
            return;
        }
        let nl = Netlink::new().unwrap();
        let name = format!("mveth{}a", std::process::id() % 100000);
        let peer = format!("mveth{}b", std::process::id() % 100000);
        let mac = parse_mac("00:00:00:00:00:42").unwrap();

        nl.veth_create_replacing(&name, &peer, Some(mac), None)
            .expect("veth_create as root");
        let a = nl.link_get(&name).unwrap().expect("veth end exists");
        let b = nl.link_get(&peer).unwrap().expect("peer end exists");
        assert_eq!(a.kind.as_deref(), Some("veth"));
        assert_ne!(a.index, b.index);

        nl.link_set_up(&name, true).unwrap();
        assert!(nl.link_get(&name).unwrap().unwrap().is_up);
        nl.link_set_up(&name, false).unwrap();
        assert!(!nl.link_get(&name).unwrap().unwrap().is_up);

        nl.link_rename(&peer, &format!("{peer}r")).unwrap();
        assert!(nl.link_index(&peer).unwrap().is_none());
        assert!(nl.link_index(&format!("{peer}r")).unwrap().is_some());

        nl.link_delete(&name).unwrap();
        // Deleting one veth end removes the whole pair, so the renamed peer
        // is already gone — the second delete must be best-effort (Python's
        // Intf.delete is likewise a no-op for a missing interface).
        let _ = nl.link_delete(&format!("{peer}r"));
        assert!(nl.link_index(&name).unwrap().is_none());
        assert!(nl.link_index(&format!("{peer}r")).unwrap().is_none());
    }

    #[test]
    #[ignore = "requires root + netns support on a privileged Linux host/CI; run with MN_RUST_ROOT_TESTS=1 cargo test -p mn-netlink -- --ignored --test-threads=1"]
    fn move_intf_to_netns_by_pid() {
        if !root_tests_enabled() {
            return;
        }
        use crate::ns::{
            netns_add, netns_del, netns_path, pipe_pair, run_in_netns, send_ready_byte,
            setns_path_raw, wait_ready_byte,
        };
        use std::ffi::CString;
        use std::os::fd::AsRawFd;
        use std::os::unix::ffi::OsStrExt;
        use std::time::Duration;
        let ns = format!("mnrt{}", std::process::id());
        let _ = netns_del(&ns);
        netns_add(&ns).unwrap();

        // Spawn a child that lives in the new netns so we have a pid to
        // move interfaces to (like a mininet host process). The child
        // setns'es via a pre-allocated path (no allocation after fork) and
        // then writes a readiness byte to the handshake pipe; the parent
        // blocks on that byte before using the pid — otherwise
        // move_to_netns_pid(holder) could race the child's setns and move
        // the interface into the *root* ns instead.
        let c_path = CString::new(netns_path(&ns).unwrap().as_os_str().as_bytes()).unwrap();
        let (rdy_read, rdy_write) = pipe_pair().unwrap();
        // SAFETY: child calls setns_path_raw (open+setns+close on the
        // pre-allocated CString), send_ready_byte/close (raw write), then a
        // pause loop, and _exit on failure — no allocation after fork.
        let holder = unsafe { nix::unistd::fork().unwrap() };
        let holder_pid = match holder {
            nix::unistd::ForkResult::Child => {
                drop(rdy_read);
                if setns_path_raw(&c_path).is_ok() {
                    send_ready_byte(rdy_write.as_raw_fd());
                    // SAFETY: close(2) is async-signal-safe.
                    unsafe { libc::close(rdy_write.as_raw_fd()) };
                    loop {
                        // SAFETY: raw syscall; returns only on a signal.
                        unsafe { libc::pause() };
                    }
                }
                // SAFETY: raw syscall only.
                unsafe { libc::_exit(1) };
            }
            nix::unistd::ForkResult::Parent { child } => {
                drop(rdy_write);
                let ready = wait_ready_byte(rdy_read.as_raw_fd(), Duration::from_secs(10))
                    .expect("holder readiness wait");
                drop(rdy_read);
                assert!(ready, "holder exited before entering the netns");
                child
            }
        };

        let nl = Netlink::new().unwrap();
        let name = format!("mveth{}a", std::process::id() % 100000);
        let peer = format!("mveth{}b", std::process::id() % 100000);
        nl.veth_create(&name, &peer, None, None).unwrap();

        // moveIntf equivalent: move peer into the holder's netns (the
        // handshake above guarantees the holder is already inside it).
        nl.move_to_netns_pid(&peer, holder_pid.as_raw() as u32)
            .expect("move to netns by pid");
        assert!(
            nl.link_index(&peer).unwrap().is_none(),
            "peer must be gone from the current ns after the move"
        );

        // Move it back to our ns. A netdev can only be moved *out of* the
        // namespace it currently lives in, so the request must come from
        // inside the holder's ns — run_in_netns forks a child that setns's
        // into the holder's ns and moves the peer to our pid from there.
        let self_pid = std::process::id();
        let peer_in_ns = peer.clone();
        run_in_netns(holder_pid.as_raw() as u32, move |nl| {
            nl.move_to_netns_pid(&peer_in_ns, self_pid)
        })
        .expect("move back from holder ns");
        assert!(nl.link_index(&peer).unwrap().is_some());

        nl.link_delete(&name).unwrap();
        // Deleting one veth end removes the pair — the peer delete is
        // best-effort.
        let _ = nl.link_delete(&peer);
        // SAFETY: kill the holder child.
        unsafe { libc::kill(holder_pid.as_raw(), libc::SIGKILL) };
        nix::sys::wait::waitpid(holder_pid, None).ok();
        netns_del(&ns).unwrap();
    }
}
