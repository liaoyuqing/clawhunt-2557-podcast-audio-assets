"""ffprobe wrapper: duration, bitrate, sample rate and file checksums."""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path


class ProbeFailure(Exception):
    """A classified probing failure that ends up in audio_assets.failure_reason."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class AudioMetadata:
    duration_sec: float
    bitrate_kbps: int | None
    sample_rate: int | None


def sha256_file(path: Path, chunk_bytes: int = 1024 * 1024) -> str:
    """Chunked sha256 of a local file."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_bytes)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _seconds(value: object) -> float | None:
    try:
        seconds = float(str(value))
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    return seconds


def _int(value: object) -> int | None:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return None


def parse_metadata(payload: dict) -> AudioMetadata:
    """Turn ffprobe JSON into the three columns the table stores."""

    fmt = payload.get("format") or {}
    streams = payload.get("streams") or []
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]

    duration = _seconds(fmt.get("duration"))
    if duration is None:
        for stream in audio_streams:
            duration = _seconds(stream.get("duration"))
            if duration is not None:
                break
    if duration is None:
        raise ProbeFailure("PROBE_FAILED", "no duration reported by ffprobe")

    bit_rate = _int(fmt.get("bit_rate"))
    if bit_rate is None:
        for stream in audio_streams:
            bit_rate = _int(stream.get("bit_rate"))
            if bit_rate is not None:
                break

    sample_rate = None
    for stream in audio_streams:
        sample_rate = _int(stream.get("sample_rate"))
        if sample_rate:
            break

    if not audio_streams:
        raise ProbeFailure("PROBE_FAILED", "no audio stream in the probed file")

    return AudioMetadata(
        duration_sec=round(duration, 3),
        bitrate_kbps=round(bit_rate / 1000) if bit_rate else None,
        sample_rate=sample_rate,
    )


def run_ffprobe(path: Path, ffprobe_bin: str, timeout_seconds: int) -> dict:
    """Run ffprobe and return its parsed JSON document."""

    command = [
        ffprobe_bin,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProbeFailure("PROBE_TIMEOUT", f"ffprobe exceeded {timeout_seconds}s") from exc
    except FileNotFoundError as exc:
        raise ProbeFailure("PROBE_FAILED", "ffprobe binary not found") from exc

    if completed.returncode != 0:
        stderr = completed.stderr.decode("utf-8", "replace").strip()
        raise ProbeFailure("PROBE_FAILED", f"ffprobe exit {completed.returncode}: {stderr[:200]}")

    try:
        return json.loads(completed.stdout.decode("utf-8", "replace"))
    except json.JSONDecodeError as exc:
        raise ProbeFailure("PROBE_FAILED", "ffprobe returned malformed json") from exc


def probe_audio(path: Path, ffprobe_bin: str, timeout_seconds: int) -> AudioMetadata:
    """Probe a local file and return its audio metadata."""

    return parse_metadata(run_ffprobe(path, ffprobe_bin, timeout_seconds))
