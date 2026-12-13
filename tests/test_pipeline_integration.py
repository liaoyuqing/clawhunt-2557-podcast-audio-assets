"""AC1: a real three minute upload ends up ready with faithful metadata.

The test drives the whole chain over HTTP: presign, PUT the bytes into the
bucket, notify complete, wait for the background probe.  Nothing is stubbed.
"""

from __future__ import annotations

import pytest

from app import storage
from scripts.generate_test_audio import synthesise_mp3
from tests.support import (
    complete_upload,
    ffprobe_duration,
    sha256_of_file,
    upload_ready,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def recording(tmp_path_factory):
    """A fictitious three minute sine wave rendered with ffmpeg."""

    path = tmp_path_factory.mktemp("media") / "episode-180s.mp3"
    synthesise_mp3(path, seconds=180, frequency=440, bitrate="128k", sample_rate=44100)
    return path


def test_upload_probes_duration_bitrate_and_sample_rate(client, s3, recording):
    asset = upload_ready(client, recording)

    assert asset["status"] == "ready", asset
    assert asset["failure_reason"] is None

    reference = ffprobe_duration(recording)
    assert 179.5 <= reference <= 181.0, reference
    assert abs(asset["duration_sec"] - reference) <= 1.0, (asset["duration_sec"], reference)
    assert abs(asset["duration_sec"] - 180.0) <= 1.0
    assert asset["sample_rate"] == 44100
    assert 64 <= asset["bitrate_kbps"] <= 320
    assert asset["sha256"] == sha256_of_file(recording)
    assert asset["size_bytes"] == recording.stat().st_size

    head = storage.head_object(asset["storage_key"])
    assert head is not None
    assert head.size == recording.stat().st_size
    assert head.content_type == "audio/mpeg"


def test_metadata_is_persisted_for_later_reads(client, s3, recording):
    created = upload_ready(client, recording)
    fetched = client.get(f"/api/admin/podcast/audio-assets/{created['id']}").json()
    for field in ("duration_sec", "bitrate_kbps", "sample_rate", "sha256"):
        assert fetched[field] == created[field]
    assert fetched["status"] == "ready"


def test_complete_accepts_the_upload_and_queues_the_probe(client, s3, recording):
    payload = recording.read_bytes()
    from tests.support import put_object, request_upload_url, wait_for_status

    issued = request_upload_url(client, "episode-180s-b.mp3", len(payload))
    response = put_object(issued["upload_url"], payload)
    assert response.status_code == 200, response.text
    completed = complete_upload(client, issued["asset_id"])
    assert completed.status_code == 202, completed.text
    assert completed.json()["status"] == "processing"
    assert len(completed.json()["sha256"]) == 64
    ready = wait_for_status(client, issued["asset_id"])
    assert ready["status"] == "ready"
