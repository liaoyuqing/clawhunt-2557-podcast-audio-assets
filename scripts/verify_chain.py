"""Manual end to end check of the upload chain.

Renders a fictitious episode with ffmpeg, registers it, PUTs the bytes through
the presigned URL, notifies the service and prints the probed metadata next to
the value ffprobe reports for the same local file.

    python -m scripts.verify_chain --seconds 180

The command needs a configured environment (.env) and a running object storage
service; see the README for the compose based setup.
"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import tempfile
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.main import app
from scripts.generate_test_audio import synthesise_mp3

UPLOAD_URL_PATH = "/api/admin/podcast/audio-assets/upload-url"


def ffprobe_duration(path: Path) -> float:
    completed = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", str(path)],
        capture_output=True,
        check=True,
    )
    return float(json.loads(completed.stdout.decode("utf-8", "replace"))["format"]["duration"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=180)
    parser.add_argument("--frequency", type=int, default=440)
    args = parser.parse_args()

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("botocore").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    with tempfile.TemporaryDirectory(prefix="verify-chain-") as workspace:
        media = Path(workspace) / f"episode-{args.seconds}s.mp3"
        synthesise_mp3(media, seconds=args.seconds, frequency=args.frequency)
        payload = media.read_bytes()

        with TestClient(app) as client:
            issued = client.post(
                UPLOAD_URL_PATH,
                json={
                    "original_filename": media.name,
                    "mime_type": "audio/mpeg",
                    "size_bytes": len(payload),
                },
            )
            issued.raise_for_status()
            registration = issued.json()

            upload = httpx.put(
                registration["upload_url"],
                content=payload,
                headers={"Content-Type": "audio/mpeg"},
                timeout=120.0,
            )
            upload.raise_for_status()

            completed = client.post(
                f"/api/admin/podcast/audio-assets/{registration['asset_id']}/complete"
            )
            completed.raise_for_status()
            asset_id = completed.json()["asset_id"]

            asset = client.get(f"/api/admin/podcast/audio-assets/{asset_id}").json()

        reference = ffprobe_duration(media)

    report = {
        "asset_id": asset["id"],
        "status": asset["status"],
        "duration_sec_api": asset["duration_sec"],
        "duration_sec_ffprobe": round(reference, 3),
        "delta_sec": round(abs(float(asset["duration_sec"]) - reference), 3),
        "bitrate_kbps": asset["bitrate_kbps"],
        "sample_rate": asset["sample_rate"],
        "size_bytes": asset["size_bytes"],
        "sha256": asset["sha256"],
        "storage_key": asset["storage_key"],
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if asset["status"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())