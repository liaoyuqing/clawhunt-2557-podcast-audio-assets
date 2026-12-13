"""Synthesise a fictitious test recording with ffmpeg.

The verification suite uses a 180 second sine wave rendered to mp3 so that the
expected duration is known in advance and no media file has to be committed.
"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path


def synthesise_mp3(
    destination: Path,
    seconds: int = 180,
    frequency: int = 440,
    bitrate: str = "128k",
    sample_rate: int = 44100,
) -> Path:
    """Render a mono sine wave to mp3 and return the destination path."""

    destination.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency={frequency}:sample_rate={sample_rate}:duration={seconds}",
        "-ac",
        "1",
        "-b:a",
        bitrate,
        str(destination),
    ]
    subprocess.run(command, check=True)
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description="Render a fictitious test mp3")
    parser.add_argument("--out", default="build/test-180s.mp3")
    parser.add_argument("--seconds", type=int, default=180)
    parser.add_argument("--frequency", type=int, default=440)
    args = parser.parse_args()
    path = synthesise_mp3(Path(args.out), seconds=args.seconds, frequency=args.frequency)
    print(f"wrote {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
