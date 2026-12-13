"""Helpers shared by the verification suite."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

UPLOAD_URL_PATH = "/api/admin/podcast/audio-assets/upload-url"
ASSET_PATH = "/api/admin/podcast/audio-assets/{asset_id}"


def sha256_of_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ffprobe_duration(path: Path) -> float:
    """Duration as reported by ffprobe directly, used as the AC1 reference."""

    completed = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", str(path)],
        capture_output=True,
        check=True,
    )
    payload = json.loads(completed.stdout.decode("utf-8", "replace"))
    return float(payload["format"]["duration"])


def request_upload_url(
    client, filename: str, size_bytes: int, mime_type: str = "audio/mpeg"
) -> dict:
    response = client.post(
        UPLOAD_URL_PATH,
        json={
            "original_filename": filename,
            "mime_type": mime_type,
            "size_bytes": size_bytes,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def put_object(upload_url: str, payload: bytes, content_type: str = "audio/mpeg") -> httpx.Response:
    return httpx.put(
        upload_url, content=payload, headers={"Content-Type": content_type}, timeout=120.0
    )


def complete_upload(client, asset_id: str) -> httpx.Response:
    return client.post(f"/api/admin/podcast/audio-assets/{asset_id}/complete")


def wait_for_status(
    client, asset_id: str, expected: tuple[str, ...] = ("ready", "failed"), timeout: float = 30.0
) -> dict:
    """Poll the asset until it leaves the transitional states."""

    deadline = time.monotonic() + timeout
    last: dict | None = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/admin/podcast/audio-assets/{asset_id}")
        last = response.json()
        if last.get("status") in expected:
            return last
        time.sleep(0.1)
    raise AssertionError(f"asset stayed in {last}")


def signed_headers(upload_url: str) -> list[str]:
    query = parse_qs(urlsplit(upload_url).query)
    raw = query.get("X-Amz-SignedHeaders", [""])[0]
    return [part for part in raw.split(";") if part]


def upload_ready(client, path: Path, mime_type: str = "audio/mpeg") -> dict:
    """Happy path: presign, PUT the bytes, complete, wait for ready."""

    payload = path.read_bytes()
    issued = request_upload_url(client, path.name, len(payload), mime_type)
    response = put_object(issued["upload_url"], payload, mime_type)
    assert response.status_code == 200, response.text
    completed = complete_upload(client, issued["asset_id"])
    assert completed.status_code == 202, completed.text
    return wait_for_status(client, issued["asset_id"])
