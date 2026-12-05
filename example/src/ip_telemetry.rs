use serde_json::Value;
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;
use std::process::{Child, ChildStderr, ChildStdout, Command, Output, Stdio};

pub(crate) const PROBES: [(&str, &str); 2] = [
    ("ip_addr", "ip -j address"),
    ("ip_route", "ip -j route show table all"),
];

pub(crate) fn capture(mut command: Command) -> io::Result<Output> {
    let mut child = command
        .args(["ip", "-j", "-batch", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;
    // The fixed request fits in the pipe before the child reads it. Taking
    // ownership of stdin here closes it before waiting on either output.
    let written = child
        .stdin
        .take()
        .ok_or_else(|| io::Error::other("IP batch stdin was not piped"))
        .and_then(|mut stdin| stdin.write_all(b"address\nroute show table all\n"));
    finish_capture(&mut child, written)
}

fn finish_capture(child: &mut Child, written: io::Result<()>) -> io::Result<Output> {
    let streams = match (written, child.stdout.take(), child.stderr.take()) {
        (Ok(()), Some(stdout), Some(stderr)) => drain_output(stdout, stderr),
        (Ok(()), _, _) => Err(io::Error::other("IP batch output was not piped")),
        (Err(error), _, _) => Err(error),
    };
    // The readers are closed on every drain outcome. Reap the timeout
    // wrapper even if writing the request or reading either pipe failed.
    let status = child.wait();
    let [stdout, stderr] = streams?;
    Ok(Output {
        status: status?,
        stdout,
        stderr,
    })
}

fn drain_output(mut stdout: ChildStdout, mut stderr: ChildStderr) -> io::Result<[Vec<u8>; 2]> {
    super::set_nonblocking(&stdout)?;
    super::set_nonblocking(&stderr)?;
    let mut ready = [stdout.as_raw_fd(), stderr.as_raw_fd()].map(|fd| libc::pollfd {
        fd,
        events: libc::POLLIN,
        revents: 0,
    });
    let mut readers: [&mut dyn Read; 2] = [&mut stdout, &mut stderr];
    let mut outputs = [Vec::new(), Vec::new()];

    while ready.iter().any(|entry| entry.fd >= 0) {
        // The timeout wrapper bounds the command. POLLHUP also wakes poll
        // so the reader can consume any final bytes and then observe EOF.
        if unsafe { libc::poll(ready.as_mut_ptr(), ready.len() as libc::nfds_t, -1) } == -1 {
            let error = io::Error::last_os_error();
            if error.kind() == io::ErrorKind::Interrupted {
                continue;
            }
            return Err(error);
        }
        for ((entry, reader), output) in ready.iter_mut().zip(&mut readers).zip(&mut outputs) {
            if entry.revents != 0 && super::read_step_pipe(reader, output)? == Some(0) {
                entry.fd = -1;
            }
        }
    }
    Ok(outputs)
}

pub(crate) fn split(stdout: &[u8]) -> Option<[&[u8]; 2]> {
    let mut values = serde_json::Deserializer::from_slice(stdout).into_iter::<Vec<Value>>();
    values.next()?.ok()?;
    let first_end = values.byte_offset();
    values.next()?.ok()?;
    let second_end = values.byte_offset();
    if !stdout[second_end..].iter().copied().all(json_whitespace) {
        return None;
    }
    // ip emits its newline after each array. Keep it with that probe's bytes.
    let second_start = first_end
        + stdout[first_end..second_end]
            .iter()
            .position(|&byte| !json_whitespace(byte))?;
    Some([&stdout[..second_start], &stdout[second_start..]])
}

fn json_whitespace(byte: u8) -> bool {
    matches!(byte, b' ' | b'\t' | b'\r' | b'\n')
}

#[cfg(test)]
mod tests {
    use super::{capture, finish_capture, split};
    use std::io;
    use std::process::{Command, Stdio};

    #[test]
    fn closes_readers_and_reaps_on_capture_errors() {
        for written in [Err(io::Error::from(io::ErrorKind::BrokenPipe)), Ok(())] {
            let (stderr, expected) = if written.is_err() {
                (Stdio::piped(), io::ErrorKind::BrokenPipe)
            } else {
                (Stdio::null(), io::ErrorKind::Other)
            };
            let mut child = Command::new("timeout")
                .args([
                    "--kill-after=1s",
                    "5s",
                    "/bin/sh",
                    "-c",
                    "head -c 1048576 /dev/zero >&2; head -c 1048576 /dev/zero; exit 7",
                ])
                .stdout(Stdio::piped())
                .stderr(stderr)
                .spawn()
                .unwrap();
            let pid = child.id() as libc::pid_t;

            assert_eq!(
                finish_capture(&mut child, written).unwrap_err().kind(),
                expected
            );
            assert!(child.stdout.is_none());
            assert!(child.stderr.is_none());
            assert_eq!(
                unsafe { libc::waitpid(pid, std::ptr::null_mut(), libc::WNOHANG) },
                -1
            );
            assert_eq!(
                io::Error::last_os_error().raw_os_error(),
                Some(libc::ECHILD)
            );
            assert_eq!(child.wait().unwrap().code(), Some(7));
        }
    }

    #[test]
    fn closes_stdin_and_drains_both_outputs_under_pipe_pressure() {
        let mut command = Command::new("timeout");
        command.args([
            "--kill-after=1s",
            "5s",
            "/bin/sh",
            "-c",
            "cat; head -c 1048576 /dev/zero >&2; head -c 1048576 /dev/zero; exit 7",
        ]);
        let output = capture(command).unwrap();
        let request = b"address\nroute show table all\n";
        assert_eq!(output.status.code(), Some(7));
        assert_eq!(&output.stdout[..request.len()], request);
        assert_eq!(&output.stdout[request.len()..], vec![0; 1048576]);
        assert_eq!(output.stderr, vec![0; 1048576]);
    }

    #[test]
    fn keeps_original_bytes_and_each_newline() {
        let addr = &br#"[{"ifname":"x]","addr_info":[{"family":"inet"}]}]
"#[..];
        let route = &br#"[{"dst":"default","dev":"x]"}]
"#[..];
        assert_eq!(split(&[addr, route].concat()), Some([addr, route]));
    }

    #[test]
    fn accepts_empty_arrays_with_or_without_line_breaks() {
        assert_eq!(split(b"[]\n[]\n"), Some([&b"[]\n"[..], &b"[]\n"[..]]));
        assert_eq!(split(b"[][]"), Some([&b"[]"[..], &b"[]"[..]]));
    }

    #[test]
    fn rejects_missing_or_incomplete_arrays() {
        for output in [b"".as_slice(), b"[]\n", b"[]\n[", b"[]\n[tru]"] {
            assert_eq!(split(output), None);
        }
    }

    #[test]
    fn rejects_non_array_values_in_either_position() {
        for output in [
            b"4\n[]\n".as_slice(),
            b"[]\n\"route\"",
            b"null\n[]",
            b"[]\n{}",
        ] {
            assert_eq!(split(output), None);
        }
    }

    #[test]
    fn rejects_trailing_values_or_garbage() {
        for output in [b"[][][]".as_slice(), b"[][]\nfalse", b"[][]\nwarning"] {
            assert_eq!(split(output), None);
        }
    }
}
