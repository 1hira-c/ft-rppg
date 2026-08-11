from __future__ import annotations

import configparser
from dataclasses import dataclass, asdict
import json
import os
from pathlib import Path
import re


@dataclass(frozen=True)
class PaperTrackerInfo:
    installed: bool
    executable: str | None
    version: str | None
    config_file: str | None
    input_source: str | None
    air_device: bool | None
    headset: str | None
    receive_face: bool | None
    receive_left_eye: bool | None
    receive_right_eye: bool | None
    latest_device_ip: str | None
    udp_receive_port: int | None
    notes: list[str]

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _boolean(config: configparser.ConfigParser, section: str, key: str) -> bool | None:
    try:
        return config.getboolean(section, key)
    except (configparser.Error, ValueError):
        return None


def inspect_papertracker() -> PaperTrackerInfo:
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    roaming = Path(os.environ.get("APPDATA", ""))
    install_dir = local / "Programs" / "Paper_Tracker"
    executable = install_dir / "PaperTracker.exe"
    version_file = install_dir / "version.json"
    config_file = roaming / "PaperTracker" / "PaperTracker" / "config.ini"
    logs_dir = local / "PaperTracker" / "PaperTracker" / "logs"
    notes: list[str] = []

    version = None
    if version_file.is_file():
        try:
            version = str(json.loads(version_file.read_text(encoding="utf-8"))["version"]["tag"])
        except (OSError, KeyError, TypeError, json.JSONDecodeError):
            notes.append("version.json could not be parsed")

    config = configparser.ConfigParser(interpolation=None)
    config.optionxform = str
    if config_file.is_file():
        try:
            config.read(config_file, encoding="utf-8")
        except configparser.Error:
            notes.append("config.ini could not be parsed")

    latest_ip = None
    udp_port = None
    log_files = sorted(logs_dir.glob("papertracker-*.log"), reverse=True) if logs_dir.is_dir() else []
    ip_pattern = re.compile(r"connected via wifi(?: ip=)?(?P<ip>\d+\.\d+\.\d+\.\d+)?")
    port_pattern = re.compile(r"UDP diagnostic listener bound: port=(?P<port>\d+)")
    for log_file in log_files[:5]:
        try:
            text = log_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if latest_ip is None:
            matches = [match.group("ip") for match in ip_pattern.finditer(text) if match.group("ip")]
            latest_ip = matches[-1] if matches else None
        if udp_port is None:
            matches = [int(match.group("port")) for match in port_pattern.finditer(text)]
            udp_port = matches[-1] if matches else None
        if latest_ip is not None and udp_port is not None:
            break

    input_source = config.get("FaceTracker", "inputSource", fallback=None)
    if input_source == "0":
        input_source = "wireless/air"
    notes.append("Npcap can passively capture raw PaperTracker JPEGs with the 'papertracker' source")
    notes.append("Use 'papertracker-window' only as a target-window preview fallback")
    notes.append("The dataset collection UI is not treated as a general-purpose video recorder")
    notes.append("Socket rebinding/proxy duplication is disabled; Npcap capture is passive")

    return PaperTrackerInfo(
        installed=executable.is_file(),
        executable=str(executable) if executable.is_file() else None,
        version=version,
        config_file=str(config_file) if config_file.is_file() else None,
        input_source=input_source,
        air_device=_boolean(config, "EyeTracker", "isAirDevice"),
        headset=config.get("VR", "headsetDeviceType", fallback=None),
        receive_face=_boolean(config, "DeviceStreamReceive", "face"),
        receive_left_eye=_boolean(config, "DeviceStreamReceive", "leftEye"),
        receive_right_eye=_boolean(config, "DeviceStreamReceive", "rightEye"),
        latest_device_ip=latest_ip,
        udp_receive_port=udp_port,
        notes=notes,
    )
