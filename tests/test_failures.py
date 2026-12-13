"""Classified failures: every rejection reaches a terminal state.

No asset may stay in processing after a failed probe, and the failure_reason
column carries a machine readable code.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import update

from app import storage
from app.config import get_settings
from app.models import AudioAsset
from scripts.generate_test_audio import synthesise_mp3
from tests.support import (
    complete_upload,
    put_object,
    request_upload_url,
    upload_ready,
    wait_for_status,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def recording(tmp_path_factory):
    path = tmp_path_factory.mktemp("media") / "failures-180s.mp3"
    synthesise_mp3(path, seconds=180, frequency=392, bitrate="128k")
    return path


def test_unknown_identifier_is_rejected(client, s3):
    response = complete_upload(client, str(uuid.uuid4()))
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "ASSET_NOT_FOUND"


def test_object_never_uploaded_is_classified(client, s3):
    issued = request_upload_url(client, "never-arrived.mp3", 4096)
    response = complete_upload(client, issued["asset_id"])
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "OBJECT_MISSING"

    row = wait_for_status(client, issued["asset_id"], expected=("failed",), timeout=5.0)
    assert row["status"] == "failed"
    assert row["failure_reason"] == "OBJECT_MISSING"


def test_failed_asset_cannot_be_completed_twice(client, s3):
    issued = request_upload_url(client, "twice.mp3", 2048)
    assert complete_upload(client, issued["asset_id"]).status_code == 422
    again = complete_upload(client, issued["asset_id"])
    assert again.status_code == 422
    assert again.json()["detail"]["code"] == "ASSET_NOT_UPLOADING"
    assert again.json()["detail"]["status"] == "failed"


def test_declared_size_mismatch_is_classified(client, s3, db):
    payload = b"\x00" * 4096
    issued = request_upload_url(client, "short.mp3", len(payload))
    assert put_object(issued["upload_url"], payload).status_code == 200

    db.execute(
        update(AudioAsset)
        .where(AudioAsset.id == uuid.UUID(issued["asset_id"]))
        .values(size_bytes=8192)
    )
    db.commit()

    response = complete_upload(client, issued["asset_id"])
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "SIZE_MISMATCH"
    row = wait_for_status(client, issued["asset_id"], expected=("failed",), timeout=5.0)
    assert row["failure_reason"] == "SIZE_MISMATCH"


def test_stored_content_type_mismatch_is_classified(client, s3):
    issued = request_upload_url(client, "type-mismatch.mp3", 4096)
    settings = get_settings()
    storage.get_client().put_object(
        Bucket=settings.s3_bucket,
        Key=issued["storage_key"],
        Body=b"\x00" * 4096,
        ContentType="audio/x-m4a",
    )
    response = complete_upload(client, issued["asset_id"])
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "CONTENT_TYPE_MISMATCH"


def test_empty_object_is_classified(client, s3, db):
    asset = AudioAsset(
        id=uuid.uuid4(),
        storage_key="podcast/audio/2026/12/empty-object.mp3",
        original_filename="zero.mp3",
        mime_type="audio/mpeg",
        size_bytes=0,
        status="uploading",
    )
    db.add(asset)
    db.commit()
    settings = get_settings()
    storage.get_client().put_object(
        Bucket=settings.s3_bucket,
        Key=asset.storage_key,
        Body=b"",
        ContentType="audio/mpeg",
    )
    response = complete_upload(client, str(asset.id))
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "EMPTY_OBJECT"


def test_payload_that_ffprobe_cannot_read_marks_failed(client, s3):
    payload = b"this is not an audio stream" * 256
    issued = request_upload_url(client, "corrupt.mp3", len(payload))
    assert put_object(issued["upload_url"], payload).status_code == 200

    response = complete_upload(client, issued["asset_id"])
    assert response.status_code == 202, response.text
    row = wait_for_status(client, issued["asset_id"], expected=("failed",))
    assert row["status"] == "failed"
    assert row["failure_reason"] == "PROBE_FAILED"
    assert row["duration_sec"] is None
    assert row["sample_rate"] is None


def test_completing_a_ready_asset_is_idempotent(client, s3, recording):
    asset = upload_ready(client, recording)
    again = complete_upload(client, asset["id"])
    assert again.status_code == 200
    body = again.json()
    assert body["status"] == "ready"
    assert body["deduplicated"] is False
    assert body["asset_id"] == asset["id"]
