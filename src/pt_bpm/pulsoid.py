from __future__ import annotations

from dataclasses import dataclass
import csv
import json
import threading
import time
from typing import Any, TextIO
from urllib.parse import urlencode


PULSOID_WEBSOCKET_ENDPOINT = "wss://dev.pulsoid.net/api/v1/data/real_time"


@dataclass(frozen=True)
class PulsoidSample:
    measured_at_ms: int
    received_at_unix_ms: int
    heart_rate: int


def parse_pulsoid_message(message: str, *, received_at_unix_ms: int) -> PulsoidSample:
    payload: Any = json.loads(message)
    if not isinstance(payload, dict):
        raise ValueError("Pulsoid message must be a JSON object")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("Pulsoid message has no data object")

    measured_at = payload.get("measured_at")
    heart_rate = data.get("heart_rate")
    if isinstance(measured_at, bool) or not isinstance(measured_at, (int, float)):
        raise ValueError("Pulsoid measured_at is not numeric")
    if isinstance(heart_rate, bool) or not isinstance(heart_rate, (int, float)):
        raise ValueError("Pulsoid heart_rate is not numeric")

    measured_at_ms = int(measured_at)
    bpm = int(round(heart_rate))
    if measured_at_ms <= 0:
        raise ValueError("Pulsoid measured_at must be positive")
    if not 20 <= bpm <= 260:
        raise ValueError("Pulsoid heart_rate is outside the supported range")
    return PulsoidSample(
        measured_at_ms=measured_at_ms,
        received_at_unix_ms=received_at_unix_ms,
        heart_rate=bpm,
    )


class PulsoidCollector:
    """Collect Pulsoid BPM values on a background thread without logging the token."""

    def __init__(self, access_token: str) -> None:
        if not access_token.strip():
            raise ValueError("Pulsoid access token is empty")
        self._access_token = access_token.strip()
        self._samples: list[PulsoidSample] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._error_type: str | None = None

    @property
    def error_type(self) -> str | None:
        with self._lock:
            return self._error_type

    def samples(self) -> list[PulsoidSample]:
        with self._lock:
            return list(self._samples)

    def latest(self) -> PulsoidSample | None:
        with self._lock:
            return self._samples[-1] if self._samples else None

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("Pulsoid collector has already been started")
        self._thread = threading.Thread(target=self._run, name="pulsoid-websocket", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)

    def _run(self) -> None:
        try:
            from websockets.sync.client import connect

            query = urlencode({"access_token": self._access_token})
            # Never retain or print the URL because its query contains the access token.
            with connect(
                f"{PULSOID_WEBSOCKET_ENDPOINT}?{query}",
                open_timeout=10,
                close_timeout=2,
            ) as websocket:
                while not self._stop.is_set():
                    try:
                        message = websocket.recv(timeout=1.0)
                    except TimeoutError:
                        continue
                    if not isinstance(message, str):
                        continue
                    try:
                        sample = parse_pulsoid_message(
                            message, received_at_unix_ms=time.time_ns() // 1_000_000
                        )
                    except (json.JSONDecodeError, ValueError, TypeError):
                        continue
                    with self._lock:
                        self._samples.append(sample)
        except Exception as exc:  # The exception text may contain the secret URL.
            with self._lock:
                self._error_type = type(exc).__name__


def write_pulsoid_csv(samples: list[PulsoidSample], csv_file: TextIO) -> None:
    writer = csv.DictWriter(
        csv_file,
        fieldnames=["measured_at_unix_ms", "received_at_unix_ms", "heart_rate"],
    )
    writer.writeheader()
    for sample in samples:
        writer.writerow(
            {
                "measured_at_unix_ms": sample.measured_at_ms,
                "received_at_unix_ms": sample.received_at_unix_ms,
                "heart_rate": sample.heart_rate,
            }
        )
