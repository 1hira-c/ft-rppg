from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import os
from pathlib import Path
import socket
import struct
import time

import cv2
import numpy as np


class NpcapCaptureError(RuntimeError):
    pass


PAPERTRACKER_CHANNELS = {
    "face": 0,
    "mouth": 0,
    "left-eye": 1,
    "left_eye": 1,
    "right-eye": 2,
    "right_eye": 2,
}

_PROTOCOL_HEADER = struct.Struct("!2sBBBBHHHHH")


@dataclass
class _PendingFrame:
    fragment_count: int
    last_seen: float
    fragments: dict[int, bytes] = field(default_factory=dict)


class PaperTrackerFrameAssembler:
    """Reassemble PaperTracker's 16-byte-header UDP video fragments."""

    def __init__(self, *, stale_seconds: float = 2.0) -> None:
        self.stale_seconds = stale_seconds
        self._pending: dict[tuple[int, int], _PendingFrame] = {}

    def push(self, datagram: bytes, timestamp: float) -> tuple[int, bytes] | None:
        if len(datagram) < _PROTOCOL_HEADER.size:
            return None
        magic, version, message_type, channel, _flags, frame_id, count, index, size, _reserved = (
            _PROTOCOL_HEADER.unpack_from(datagram)
        )
        if magic != b"PT" or version != 1 or message_type != 1:
            return None
        if channel not in (0, 1, 2) or count < 1 or count > 512 or index >= count:
            return None
        payload = datagram[_PROTOCOL_HEADER.size :]
        if size > len(payload):
            return None
        payload = payload[:size]

        stale = [
            key
            for key, state in self._pending.items()
            if timestamp - state.last_seen > self.stale_seconds
        ]
        for key in stale:
            del self._pending[key]

        key = (channel, frame_id)
        state = self._pending.get(key)
        if state is None or state.fragment_count != count:
            state = _PendingFrame(fragment_count=count, last_seen=timestamp)
            self._pending[key] = state
        state.last_seen = timestamp
        state.fragments[index] = payload
        if len(state.fragments) != count or any(part not in state.fragments for part in range(count)):
            return None
        jpeg = b"".join(state.fragments[part] for part in range(count))
        del self._pending[key]
        if not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
            return None
        return channel, jpeg


def extract_udp_payload(packet: bytes, *, destination_port: int = 45454) -> bytes | None:
    """Extract an IPv4/UDP payload from an Ethernet packet."""
    if len(packet) < 14:
        return None
    offset = 14
    ether_type = struct.unpack_from("!H", packet, 12)[0]
    while ether_type in (0x8100, 0x88A8):
        if len(packet) < offset + 4:
            return None
        ether_type = struct.unpack_from("!H", packet, offset + 2)[0]
        offset += 4
    if ether_type != 0x0800 or len(packet) < offset + 20:
        return None
    version_ihl = packet[offset]
    if version_ihl >> 4 != 4 or packet[offset + 9] != 17:
        return None
    ip_header_length = (version_ihl & 0x0F) * 4
    udp_offset = offset + ip_header_length
    if ip_header_length < 20 or len(packet) < udp_offset + 8:
        return None
    _source_port, target_port, udp_length, _checksum = struct.unpack_from("!HHHH", packet, udp_offset)
    if target_port != destination_port or udp_length < 8:
        return None
    payload_end = min(len(packet), udp_offset + udp_length)
    return packet[udp_offset + 8 : payload_end]


if os.name == "nt":
    class _Timeval(ctypes.Structure):
        _fields_ = [("seconds", ctypes.c_long), ("microseconds", ctypes.c_long)]

    class _PcapPacketHeader(ctypes.Structure):
        _fields_ = [("timestamp", _Timeval), ("captured_length", ctypes.c_uint), ("length", ctypes.c_uint)]

    class _BpfInstruction(ctypes.Structure):
        _fields_ = [
            ("code", ctypes.c_ushort),
            ("jump_true", ctypes.c_ubyte),
            ("jump_false", ctypes.c_ubyte),
            ("value", ctypes.c_uint),
        ]

    class _BpfProgram(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint), ("instructions", ctypes.POINTER(_BpfInstruction))]

    class _Sockaddr(ctypes.Structure):
        _fields_ = [("family", ctypes.c_ushort), ("data", ctypes.c_ubyte * 14)]

    class _SockaddrIn(ctypes.Structure):
        _fields_ = [
            ("family", ctypes.c_ushort),
            ("port", ctypes.c_ushort),
            ("address", ctypes.c_ubyte * 4),
            ("padding", ctypes.c_ubyte * 8),
        ]

    class _PcapAddress(ctypes.Structure):
        pass

    _PcapAddress._fields_ = [
        ("next", ctypes.POINTER(_PcapAddress)),
        ("address", ctypes.POINTER(_Sockaddr)),
        ("netmask", ctypes.POINTER(_Sockaddr)),
        ("broadcast", ctypes.POINTER(_Sockaddr)),
        ("destination", ctypes.POINTER(_Sockaddr)),
    ]

    class _PcapInterface(ctypes.Structure):
        pass

    _PcapInterface._fields_ = [
        ("next", ctypes.POINTER(_PcapInterface)),
        ("name", ctypes.c_char_p),
        ("description", ctypes.c_char_p),
        ("addresses", ctypes.POINTER(_PcapAddress)),
        ("flags", ctypes.c_uint),
    ]


class _NpcapApi:
    def __init__(self) -> None:
        if os.name != "nt":
            raise NpcapCaptureError("Npcap capture is only available on Windows")
        directory = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "Npcap"
        library = directory / "wpcap.dll"
        if not library.is_file():
            raise NpcapCaptureError(f"Npcap wpcap.dll was not found: {library}")
        self._dll_directory = os.add_dll_directory(str(directory))
        self.library = ctypes.CDLL(str(library))
        self._configure_functions()

    def _configure_functions(self) -> None:
        library = self.library
        library.pcap_findalldevs.argtypes = [
            ctypes.POINTER(ctypes.POINTER(_PcapInterface)),
            ctypes.c_char_p,
        ]
        library.pcap_findalldevs.restype = ctypes.c_int
        library.pcap_freealldevs.argtypes = [ctypes.POINTER(_PcapInterface)]
        library.pcap_open_live.argtypes = [
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_char_p,
        ]
        library.pcap_open_live.restype = ctypes.c_void_p
        library.pcap_compile.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_BpfProgram),
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        library.pcap_compile.restype = ctypes.c_int
        library.pcap_setfilter.argtypes = [ctypes.c_void_p, ctypes.POINTER(_BpfProgram)]
        library.pcap_setfilter.restype = ctypes.c_int
        library.pcap_freecode.argtypes = [ctypes.POINTER(_BpfProgram)]
        library.pcap_next_ex.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.POINTER(_PcapPacketHeader)),
            ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)),
        ]
        library.pcap_next_ex.restype = ctypes.c_int
        library.pcap_datalink.argtypes = [ctypes.c_void_p]
        library.pcap_datalink.restype = ctypes.c_int
        library.pcap_geterr.argtypes = [ctypes.c_void_p]
        library.pcap_geterr.restype = ctypes.c_char_p
        library.pcap_close.argtypes = [ctypes.c_void_p]

    def device_for_ip(self, local_ip: str) -> bytes:
        devices = ctypes.POINTER(_PcapInterface)()
        error = ctypes.create_string_buffer(256)
        if self.library.pcap_findalldevs(ctypes.byref(devices), error) != 0:
            raise NpcapCaptureError(error.value.decode(errors="replace"))
        discovered: list[str] = []
        try:
            current = devices
            while current:
                device = current.contents
                address = device.addresses
                while address:
                    sockaddr = address.contents.address
                    if sockaddr and sockaddr.contents.family == socket.AF_INET:
                        ipv4 = socket.inet_ntoa(
                            bytes(ctypes.cast(sockaddr, ctypes.POINTER(_SockaddrIn)).contents.address)
                        )
                        discovered.append(ipv4)
                        if ipv4 == local_ip:
                            return bytes(device.name)
                    address = address.contents.next
                current = device.next
        finally:
            if devices:
                self.library.pcap_freealldevs(devices)
        raise NpcapCaptureError(
            f"Npcap adapter for local IP {local_ip} was not found; discovered: {sorted(set(discovered))}"
        )


class PaperTrackerUdpCapture:
    """Read PaperTracker's raw JPEG stream passively through Npcap."""

    def __init__(
        self,
        *,
        channel: str | int = "face",
        device_ip: str | None = None,
        receive_port: int = 45454,
        fps: float = 40.0,
    ) -> None:
        if isinstance(channel, str):
            try:
                self.channel = PAPERTRACKER_CHANNELS[channel.casefold()]
            except KeyError as exc:
                raise ValueError(f"unknown PaperTracker channel: {channel}") from exc
        elif channel in (0, 1, 2):
            self.channel = channel
        else:
            raise ValueError(f"unknown PaperTracker channel: {channel}")
        if device_ip is None:
            from .papertracker import inspect_papertracker

            device_ip = inspect_papertracker().latest_device_ip
        if not device_ip:
            raise NpcapCaptureError("PaperTracker device IP could not be determined from its logs")
        self.device_ip = device_ip
        self.receive_port = receive_port
        self.fps = fps
        self._api = _NpcapApi()
        self._handle: int | None = None
        self._assembler = PaperTrackerFrameAssembler()
        self._open()

    def _open(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route_probe:
            route_probe.connect((self.device_ip, self.receive_port))
            local_ip = route_probe.getsockname()[0]
        device = self._api.device_for_ip(local_ip)
        error = ctypes.create_string_buffer(256)
        handle = self._api.library.pcap_open_live(device, 65535, 0, 50, error)
        if not handle:
            raise NpcapCaptureError(error.value.decode(errors="replace"))
        self._handle = handle
        if self._api.library.pcap_datalink(handle) != 1:
            self.release()
            raise NpcapCaptureError("PaperTracker Npcap adapter is not Ethernet (DLT_EN10MB)")
        expression = f"src host {self.device_ip} and udp dst port {self.receive_port}".encode("ascii")
        program = _BpfProgram()
        if self._api.library.pcap_compile(handle, ctypes.byref(program), expression, 1, 0xFFFFFFFF) != 0:
            message = self._error()
            self.release()
            raise NpcapCaptureError(f"Npcap filter compile failed: {message}")
        try:
            if self._api.library.pcap_setfilter(handle, ctypes.byref(program)) != 0:
                message = self._error()
                self.release()
                raise NpcapCaptureError(f"Npcap filter install failed: {message}")
        finally:
            self._api.library.pcap_freecode(ctypes.byref(program))

    def _error(self) -> str:
        if not self._handle:
            return "capture is closed"
        message = self._api.library.pcap_geterr(self._handle)
        return message.decode(errors="replace") if message else "unknown Npcap error"

    def read(self) -> tuple[bool, np.ndarray]:
        if not self._handle:
            raise NpcapCaptureError("Npcap capture is closed")
        deadline = time.monotonic() + 5.0
        header = ctypes.POINTER(_PcapPacketHeader)()
        data = ctypes.POINTER(ctypes.c_ubyte)()
        while time.monotonic() < deadline:
            result = self._api.library.pcap_next_ex(
                self._handle, ctypes.byref(header), ctypes.byref(data)
            )
            if result == 0:
                continue
            if result < 0:
                raise NpcapCaptureError(f"Npcap read failed: {self._error()}")
            packet = ctypes.string_at(data, header.contents.captured_length)
            datagram = extract_udp_payload(packet, destination_port=self.receive_port)
            if datagram is None:
                continue
            completed = self._assembler.push(datagram, time.monotonic())
            if completed is None or completed[0] != self.channel:
                continue
            image = cv2.imdecode(np.frombuffer(completed[1], dtype=np.uint8), cv2.IMREAD_COLOR)
            if image is not None:
                return True, image
        channel_name = ("face", "left-eye", "right-eye")[self.channel]
        raise NpcapCaptureError(f"no complete {channel_name} frame received for 5 seconds")

    def get(self, property_id: int) -> float:
        if property_id == cv2.CAP_PROP_FPS:
            return self.fps
        return 0.0

    def release(self) -> None:
        if self._handle:
            self._api.library.pcap_close(self._handle)
            self._handle = None

    def __enter__(self) -> "PaperTrackerUdpCapture":
        return self

    def __exit__(self, *_args: object) -> None:
        self.release()
