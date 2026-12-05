"""Offline decode of the original h1 DHCP capture exercise."""

import base64
import ipaddress
import json
import struct


def require(result, message):
    if not result:
        raise ValueError(message)


def decode(frame):
    require(len(frame) >= 14, "short Ethernet frame")
    if frame[12:14] != b'\x08\x00':
        return None
    require(len(frame) >= 34 and frame[14] >> 4 == 4 and frame[14] & 15 >= 5, "invalid IPv4 header")
    start = 14 + 4 * (frame[14] & 15)
    require(len(frame) >= start + 8 and frame[23] == 17, "expected IPv4 UDP")
    src, dst, length = struct.unpack_from("!HHH", frame, start)
    if {src, dst} != {67, 68}:
        return None
    boot = frame[start + 8:start + length]
    require(len(boot) >= 240 and boot[236:240] == bytes.fromhex("63825363"), "invalid DHCP header")
    opts = {}
    p = 240
    while p < len(boot):
        code = boot[p]
        p += 1
        if code == 255:
            break
        if code:
            require(p < len(boot) and p + 1 + boot[p] <= len(boot), "truncated DHCP option")
            size = boot[p]
            opts[code] = boot[p + 1:p + 1 + size]
            p += 1 + size
    ip = ipaddress.IPv4Address
    require(len(opts.get(53, b"")) == 1, "missing DHCP message type")
    return {
        "type": opts[53][0], "xid": boot[4:8].hex(), "flags": int.from_bytes(boot[10:12], "big"),
        "mac_source": frame[6:12].hex(":"), "mac_destination": frame[:6].hex(":"),
        "udp_source": src, "udp_destination": dst, "client_mac": boot[28:34].hex(":"), "source": str(ip(frame[26:30])),
        "destination": str(ip(frame[30:34])), "yiaddr": str(ip(boot[16:20])),
        "requested_ip": str(ip(opts[50])) if 50 in opts else None,
    }


def read_packets(data):
    formats = {bytes.fromhex(k): v for k, v in (
        ("d4c3b2a1", "<"), ("a1b2c3d4", ">"), ("4d3cb2a1", "<"), ("a1b23c4d", ">"))}
    require(data[:4] in formats and len(data) >= 24, "invalid classic PCAP header")
    endian = formats[data[:4]]
    require(struct.unpack_from(endian + "I", data, 20)[0] == 1, "expected Ethernet capture")
    p = 24
    packets = []
    while p < len(data):
        require(len(data) - p >= 16, "truncated packet header")
        size, original = struct.unpack_from(endian + "II", data, p + 8)
        p += 16
        require(size == original and p + size <= len(data), "truncated packet")
        packet = decode(data[p:p + size])
        if packet:
            packets.append(packet)
        p += size
    return packets


def verify_capture(run):
    events = (run / "events.jsonl").read_text().splitlines()
    event = next((e for e in map(json.loads, events) if e.get("step_id") == "normal-wire-exchanges"
                  and e.get("event") == "step" and e.get("success")), None)
    require(event is not None, "missing h1 capture step")
    stdout = run / "steps" / f"{event['index']:04}-attempt-{event['attempt']:04}.stdout"
    log = stdout.read_text().splitlines()
    lines = [line[10:] for line in log if line.startswith("DHCP_PCAP ")]
    require(len(lines) == 1 and len(lines[0]) < 1_000_000, "missing or oversized h1 capture")
    data = base64.b64decode(lines[0], validate=True)
    path = run / "dhcp-h1.pcap"
    path.write_bytes(data)
    packets = read_packets(data)
    (run / "dhcp-h1-packets.json").write_text(json.dumps(packets, indent=2) + "\n")
    require([p["type"] for p in packets] == [1, 2, 3, 5, 3, 5],
            "expected Discover, Offer, Request, ACK, then cached Request, ACK")
    for phase in (packets[:4], packets[4:]):
        require(len({p["xid"] for p in phase}) == 1, "transaction ID mismatch")
    for p in packets:
        require(p["client_mac"] == "00:00:00:00:00:03", "unexpected DHCP client")
        if p["type"] in (1, 3):
            require((p["udp_source"], p["udp_destination"]) == (68, 67), "unexpected client ports")
            require((p["source"], p["destination"], p["yiaddr"], p["mac_destination"]) ==
                    ("0.0.0.0", "255.255.255.255", "0.0.0.0", "ff:ff:ff:ff:ff:ff"),
                    "unexpected client addresses")
            require(p["flags"] & 0x8000 == 0, "client requested broadcast responses")
        else:
            require((p["udp_source"], p["udp_destination"]) == (67, 68), "unexpected server ports")
            require((p["source"], p["destination"], p["yiaddr"], p["mac_destination"]) ==
                    ("10.10.0.1", "10.10.0.50", "10.10.0.50", "00:00:00:00:00:03"),
                    "unexpected server reply addresses")
        if p["type"] == 3:
            require(p["requested_ip"] == "10.10.0.50", "client requested an unexpected lease")
    release = [line.removeprefix("DHCP_RELEASE_PCAP ") for line in log if line.startswith("DHCP_RELEASE_PCAP ")]
    require(len(release) == 1 and len(release[0]) < 1_000_000, "missing or oversized RELEASE capture")
    data = base64.b64decode(release[0], validate=True)
    (run / "dhcp-h1-release.pcap").write_bytes(data)
    released = read_packets(data)
    require(len(released) == 1 and released[0]["type"] == 7 and released[0]["source"] == "10.10.0.50"
            and released[0]["destination"] == "10.10.0.1" and released[0]["client_mac"] == "00:00:00:00:00:03", "expected DHCPRELEASE to the configured server")
    return path
