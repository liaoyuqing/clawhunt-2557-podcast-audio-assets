"""AC3: identical bytes are stored once and the existing asset is returned."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app import storage
from app.models import AudioAsset
from scripts.generate_test_audio import synthesise_mp3
from tests.support import (
    complete_upload,
    put_object,
    request_upload_url,
    upload_ready,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def recording(tmp_path_factory):
    path = tmp_path_factory.mktemp("media") / "dedup-180s.mp3"
    synthesise_mp3(path, seconds=180, frequency=523, bitrate="128k")
    return path


def test_second_upload_of_identical_bytes_returns_the_first_asset(client, s3, db, recording):
    first = upload_ready(client, recording)
    payload = recording.read_bytes()

    second = request_upload_url(client, "episode-copy.mp3", len(payload))
    uploaded = put_object(second["upload_url"], payload)
    assert uploaded.status_code == 200, uploaded.text

    response = complete_upload(client, second["asset_id"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deduplicated"] is True
    assert body["asset_id"] == first["id"]
    assert body["status"] == "ready"
    assert body["sha256"] == first["sha256"]

    rows = db.scalars(select(AudioAsset)).all()
    assert len(rows) == 1, [str(row.id) for row in rows]
    assert rows[0].id == uuid.UUID(first["id"])

    # the duplicate object is removed from the bucket
    assert storage.head_object(second["storage_key"]) is None
    # the duplicate identifier does not resolve any more
    gone = client.get(f"/api/admin/podcast/audio-assets/{second['asset_id']}")
    assert gone.status_code == 422
    assert gone.json()["detail"]["code"] == "ASSET_NOT_FOUND"


def test_different_bytes_produce_a_second_row(client, s3, db, recording):
    first = upload_ready(client, recording)

    other = synthesise_mp3(
        recording.parent / "dedup-60s.mp3", seconds=60, frequency=660, bitrate="128k"
    )
    second = upload_ready(client, other)

    assert second["id"] != first["id"]
    assert second["sha256"] != first["sha256"]
    rows = db.scalars(select(AudioAsset)).all()
    assert len(rows) == 2
