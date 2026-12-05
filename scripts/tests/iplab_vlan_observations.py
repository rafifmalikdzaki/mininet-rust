"""Observation helpers embedded into the VLAN verifier's isolated namespace steps."""

import json
from pathlib import Path
import socket
import struct
import subprocess
import sys


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def packets(name):
    """Read the Ethernet frames recorded by tcpdump -w, including their timestamps."""
    with Path(name + ".pcap").open("rb") as stream:
        endian = {b"\xd4\xc3\xb2\xa1": "<", b"\xa1\xb2\xc3\xd4": ">"}[stream.read(4)]
        header = stream.read(20)
        assert struct.unpack_from(endian + "I", header, 16)[0] == 1
        while record := stream.read(16):
            sec, usec, size, original = struct.unpack(endian + "4I", record)
            data = stream.read(size)
            assert len(data) == size == original
            yield sec + usec / 1_000_000, data


def echoes(name, target):
    rows = {}
    for _, frame in packets(name):
        etype = int.from_bytes(frame[12:14], "big")
        tag, offset = None, 14
        if etype == 0x8100:
            tag = int.from_bytes(frame[14:16], "big") & 0xfff
            etype, offset = int.from_bytes(frame[16:18], "big"), 18
        if etype != 0x0800 or frame[offset + 9] != 1:
            continue
        src, dst = (socket.inet_ntoa(frame[offset + i:offset + i + 4]) for i in (12, 16))
        if {src, dst} != {"192.168.10.2", target}:
            continue
        start = offset + 4 * (frame[offset] & 15)
        kind, _, _, identifier, seq = struct.unpack_from("!BBHHH", frame, start)
        if kind not in (0, 8):
            continue
        key = (src, dst, kind, identifier, seq)
        rows.setdefault(key, []).append((tag, frame[6:12].hex(":"), frame[:6].hex(":")))
    print(name, rows, flush=True)
    return rows


def access_trunk():
    host = echoes("h1-eth0", "192.168.10.3")
    trunk = echoes("s2-eth3", "192.168.10.3")
    assert host.keys() == trunk.keys() and len(host) == 6
    assert {(k[2], k[4]) for k in host} == {(t, s) for t in (0, 8) for s in (1, 2, 3)}
    for k in host:
        assert len(host[k]) == 1 and host[k][0][0] is None
        assert trunk[k] == [(10, *host[k][0][1:])]


def router_tags():
    traffic = echoes("r1-eth0", "192.168.20.2")
    requests = [(key, rows) for key, rows in traffic.items() if key[2] == 8]
    assert len(requests) == 3 and {key[4] for key, _ in requests} == {1, 2, 3}
    r1, h1, h2 = [f"00:00:00:00:00:0{i}" for i in (1, 2, 3)]
    for _, rows in requests:
        assert rows == [(10, h1, r1), (20, r1, h2)]


def role(port):
    return tuple(command("ovs-vsctl", "get", "Port", port, "rstp_status:rstp_port_" + field)
                 .strip('"').lower() for field in ("role", "state"))


def roles():
    for i in (1, 2, 3):
        port = f"s1-eth{i}"
        current = role(port)
        print(port, current)
        assert current == ("designated", "forwarding")
    cross = {}
    for sw in ("s2", "s3"):
        assert role(sw + "-eth3") == ("root", "forwarding")
        cross[sw] = role(sw + "-eth4")
    print(cross)
    assert sorted(cross.values()) == [("alternate", "discarding"), ("designated", "forwarding")]
    x = next(sw for sw in cross if cross[sw][0] == "alternate")
    Path("alternate").write_text(x)


def bpdu_rows(name):
    for timestamp, frame in packets(name):
        if frame[:6] != bytes.fromhex("0180c2000000") or frame[14:21] != bytes.fromhex("42420300000202"):
            continue
        flags = frame[21]
        row = (timestamp, frame[6:12].hex(":"), (flags >> 2) & 3,
               int.from_bytes(frame[30:34], "big"), flags)
        print(name, row)
        yield row


def bpdus(phase):
    if phase == "trunk":
        times = [row[0] for row in bpdu_rows("s2-eth3") if row[2] == 3]
        assert any(1.5 <= b - a <= 2.5 for a, b in zip(times, times[1:]))
        return
    before = list(bpdu_rows("before"))
    assert len(before) >= 2
    alternate = Path("alternate").read_text()
    other = "s3" if alternate == "s2" else "s2"
    def port_mac(switch):
        return json.loads(command("ip", "-j", "link", "show", switch + "-eth4"))[0]["address"]
    assert {r[1] for r in before} == {port_mac(other)}
    assert all(r[2:4] == (3, 2000) for r in before)
    assert any(1.5 <= b[0] - a[0] <= 2.5 for a, b in zip(before, before[1:]))
    if phase == "cut":
        cut = float(Path("failover.change").read_text())
        restore = float(Path("failover.restore").read_text())
        after = [r for r in bpdu_rows("during") if cut <= r[0] < restore]
        peer = before[0][1]
        changed = [r for r in after if r[1] != peer]
        assert changed and {r[1] for r in changed} == {port_mac(alternate)}
        assert all(r[2:4] == (2, 4000) for r in changed)
        assert any(r[4] & 0x41 == 0x41 for r in changed)
        assert any(r[1] == peer and r[2:4] == (3, 2000) and r[0] > changed[0][0]
                   for r in after)
        # The guide explicitly says the previously silent switch speaks once.
        # Preserve the exact observed count for the procedure verdict.
        print("root-role frames while disconnected:", len(changed))


def fdb(mode):
    if mode == "empty":
        # Background neighbor discovery can relearn an entry between flush and read.
        # Observe a genuinely empty table before the deliberate learning traffic.
        for attempt in range(5):
            print(command("ovs-appctl", "fdb/flush", "s2"))
            rows = command("ovs-appctl", "fdb/show", "s2").splitlines()[1:]
            print("post-flush rows", rows)
            if not rows:
                return
        raise AssertionError("did not observe an empty FDB")
    rows = command("ovs-appctl", "fdb/show", "s2").splitlines()[1:]
    print(rows)
    entries = {(int(p), int(v), mac): int(age) for p, v, mac, age in (r.split() for r in rows)}
    expected = [(1, 10, "00:00:00:00:00:02"), (3, 10, "00:00:00:00:00:04")]
    if mode == "all":
        expected += [(3, v, "00:00:00:00:00:01") for v in (10, 20)]
    assert all(k in entries for k in expected)
    if mode == "relearned":
        assert all(entries[k] < 10 for k in expected)


def probe_summary(name, max_lost):
    import re
    text = Path(name + ".ping").read_text()
    print(text)
    sent, received = map(int, re.search(r"(\d+) packets transmitted, (\d+) received", text).groups())
    assert sent >= 5 and received >= 2
    replies = [(float(ts), int(seq)) for ts, seq in re.findall(r"\[(\d+\.\d+)\] .*?bytes from .*?icmp_seq=(\d+)", text)]
    cut = float(Path(name + ".change").read_text())
    pre_cut = [r for r in replies if r[0] < cut]
    assert pre_cut
    first_after = next(stamp for stamp, _ in replies if stamp > cut)
    if name == "failover":
        restore = float(Path("failover.restore").read_text())
        spanning = [pre_cut[-1], *(r for r in replies if cut <= r[0] < restore)]
        assert len(spanning) >= 5 and any(stamp > restore for stamp, _ in replies)
        lost = spanning[-1][1] - spanning[0][1] + 1 - len(spanning)
        print("cut interval sequence range", spanning[0][1], spanning[-1][1])
    else:
        lost = sent - received
    print(f"first post-change reply after {first_after-cut:.3f}s, {lost} lost")
    assert lost <= int(max_lost) and first_after - cut <= 1.0


if __name__ == "__main__":
    operations = {"access-trunk": access_trunk, "router-tags": router_tags, "fdb": fdb,
                  "roles": roles, "bpdus": bpdus, "probe-summary": probe_summary}
    operations[sys.argv[1]](*sys.argv[2:])
