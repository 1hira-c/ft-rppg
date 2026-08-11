import socket
import struct

from pt_bpm.npcap_source import PaperTrackerFrameAssembler, extract_udp_payload


def _fragment(channel: int, frame_id: int, count: int, index: int, payload: bytes) -> bytes:
    return struct.pack(
        "!2sBBBBHHHHH", b"PT", 1, 1, channel, 0, frame_id, count, index, len(payload), 0
    ) + payload


def test_reassembles_out_of_order_jpeg_fragments() -> None:
    assembler = PaperTrackerFrameAssembler()
    parts = [b"\xff\xd8abc", b"def", b"ghi\xff\xd9"]
    assert assembler.push(_fragment(2, 77, 3, 1, parts[1]), 1.0) is None
    assert assembler.push(_fragment(2, 77, 3, 0, parts[0]), 1.1) is None
    result = assembler.push(_fragment(2, 77, 3, 2, parts[2]), 1.2)
    assert result == (2, b"".join(parts))


def test_rejects_invalid_protocol_header() -> None:
    assembler = PaperTrackerFrameAssembler()
    assert assembler.push(b"not a PaperTracker packet", 1.0) is None


def test_extracts_udp_payload_from_ethernet_ipv4() -> None:
    payload = b"papertracker"
    ethernet = b"\0" * 12 + struct.pack("!H", 0x0800)
    total_length = 20 + 8 + len(payload)
    ip = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        total_length,
        1,
        0,
        64,
        17,
        0,
        # RFC 5737 TEST-NET-1 addresses; these do not identify the test network.
        socket.inet_aton("192.0.2.157"),
        socket.inet_aton("192.0.2.9"),
    )
    udp = struct.pack("!HHHH", 49152, 45454, 8 + len(payload), 0)
    assert extract_udp_payload(ethernet + ip + udp + payload) == payload
