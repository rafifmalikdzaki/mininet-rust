pub(super) fn split<'a>(stdout: &'a [u8], commands: &[&str]) -> Option<Vec<&'a [u8]>> {
    let mut framed = Vec::with_capacity(commands.len());
    let mut cursor = 0;
    let mut prefix = None;
    let mut output_start = None;
    let mut expected = commands.iter();
    for line in stdout.split_inclusive(|byte| *byte == b'\n') {
        if let Some((prompt, command)) = header(line) {
            if *prefix.get_or_insert(prompt) != prompt || command != expected.next()?.as_bytes() {
                return None;
            }
            if let Some(start) = output_start {
                framed.push(&stdout[start..cursor]);
            }
            output_start = Some(cursor + line.len());
        } else if output_start.is_none() {
            return None;
        }
        cursor += line.len();
    }
    framed.push(&stdout[output_start?..]);
    (expected.next().is_none() && framed.len() == commands.len()).then_some(framed)
}

fn header(line: &[u8]) -> Option<(&[u8], &[u8])> {
    let separator = line.iter().position(|byte| matches!(byte, b'#' | b'>'))?;
    let hostname = &line[..separator];
    if hostname.is_empty()
        || !hostname
            .iter()
            .all(|byte| byte.is_ascii_alphanumeric() || b"._-".contains(byte))
    {
        return None;
    }
    let command = line[separator + 1..].strip_suffix(b"\n")?;
    let command = command.strip_prefix(b" ").unwrap_or(command);
    command
        .starts_with(b"show ")
        .then_some((&line[..=separator], command))
}

#[cfg(test)]
mod tests {
    use super::split;

    const COMMANDS: &[&str] = &["show ospf", "show bgp"];

    #[test]
    fn preserves_empty_lines_and_non_utf8_in_the_command_output() {
        let output = b"r12# show ospf\n\nfirst\xff\n\nr12# show bgp\nsecond\n";
        let split = split(output, COMMANDS).unwrap();
        assert_eq!(split, vec![&b"\nfirst\xff\n\n"[..], &b"second\n"[..]]);
    }

    #[test]
    fn rejects_missing_repeated_reordered_or_unexpected_boundaries() {
        for malformed in [
            &b"r12# show ospf\nfirst\n"[..],
            &b"r12# show ospf\nr12# show bgp\nr12# show bgp\n"[..],
            &b"r12# show bgp\nr12# show ospf\n"[..],
            &b"r12# show ospf\nr13# show bgp\n"[..],
            &b"initial warning\nr12# show ospf\nr12# show bgp\n"[..],
            &b"r12# show ospf\nr12# show other\nr12# show bgp\n"[..],
        ] {
            assert!(split(malformed, COMMANDS).is_none());
        }
    }
}
