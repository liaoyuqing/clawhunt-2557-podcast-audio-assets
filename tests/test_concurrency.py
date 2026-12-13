"""AC3 under concurrency: the database keeps exactly one row per digest.

Five clients upload the same bytes at the same moment.  The partial unique
indexes decide the race, the losers resolve to the winner and every response
points at the same asset id.
"""

from __future__ import annotations

import hashlib
import threading
import uuid

import pytest
from sqlalchemy import func, select

from app import storage
from app.main import app
from app.models import AudioAsset
from fastapi.testclient import TestClient
from scripts.generate_test_audio import synthesise_mp3
from tests.support import complete_upload, put_object, request_upload_url

pytestmark = pytest.mark.integration

WORKERS = 5


@pytest.fixture(scope="module")
def recording(tmp_path_factory):
    return synthesise_mp3(
        tmp_path_factory.mktemp("media") / "race-45s.mp3",
        seconds=45,
        frequency=587,
        bitrate="96k",
    )


def test_concurrent_completions_resolve_to_one_asset(client, s3, db, recording):
    payload = recording.read_bytes()
    issued = []
    for index in range(WORKERS):
        item = request_upload_url(client, f"race-{index}.mp3", len(payload))
        upload = put_object(item["upload_url"], payload)
        assert upload.status_code == 200, upload.text
        issued.append(item)

    barrier = threading.Barrier(WORKERS)
    results: list[tuple[int, dict]] = []
    lock = threading.Lock()

    def worker(asset_id: str) -> None:
        with TestClient(app) as local_client:
            barrier.wait(timeout=120)
            response = complete_upload(local_client, asset_id)
        with lock:
            results.append((response.status_code, response.json()))

    threads = [
        threading.Thread(target=worker, args=(item["asset_id"],), daemon=True)
        for item in issued
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=240)
    assert not any(thread.is_alive() for thread in threads), "a worker never finished"

    assert len(results) == WORKERS
    codes = sorted(code for code, _ in results)
    assert set(codes) <= {200, 202}, codes

    accepted = [body for code, body in results if code == 202]
    assert len(accepted) <= 1, codes
    deduplicated = [body for code, body in results if code == 200]
    assert len(deduplicated) == WORKERS - len(accepted), codes
    assert all(body["deduplicated"] is True for body in deduplicated)

    identities = {body["asset_id"] for _, body in results}
    assert len(identities) == 1, (codes, identities)
    owner_id = identities.pop()

    total = db.scalar(select(func.count()).select_from(AudioAsset))
    assert total == 1, total
    owner = db.scalars(select(AudioAsset)).one()
    assert str(owner.id) == owner_id
    assert owner.status == "ready"
    assert owner.failure_reason is None

    remaining = [key for key in (item["storage_key"] for item in issued) if storage.head_object(key)]
    assert len(remaining) == 1, remaining
    assert remaining[0] == owner.storage_key


def test_unique_index_rejects_a_second_ready_row(db):
    """The index itself, independent of the application flow."""

    from sqlalchemy.exc import IntegrityError

    digest = "0" * 64
    first = AudioAsset(
        id=uuid.uuid4(),
        storage_key="podcast/audio/2026/12/index-first.mp3",
        original_filename="first.mp3",
        mime_type="audio/mpeg",
        size_bytes=8,
        sha256=digest,
        status="ready",
    )
    db.add(first)
    db.commit()

    second = AudioAsset(
        id=uuid.uuid4(),
        storage_key="podcast/audio/2026/12/index-second.mp3",
        original_filename="second.mp3",
        mime_type="audio/mpeg",
        size_bytes=8,
        sha256=digest,
        status="ready",
    )
    db.add(second)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    assert db.scalar(select(func.count()).select_from(AudioAsset)) == 1

def test_conflict_is_resolved_when_the_lookup_misses(client, s3, db, recording, monkeypatch):
    """Force the integrity error path: another request already claimed the digest.

    The first lookup is made to miss (the competitor committed its claim a
    moment earlier), so the write really goes through the unique index, hits
    the conflict and the request resolves to the competitor's asset.
    """

    from sqlalchemy.exc import IntegrityError  # noqa: F401  (documents the path)

    from app.api import audio_assets
    from app.models import AudioAsset as Model

    payload = recording.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()

    competitor = Model(
        id=uuid.uuid4(),
        storage_key="podcast/audio/2026/12/claimed-by-another-request.mp3",
        original_filename="claimed.mp3",
        mime_type="audio/mpeg",
        size_bytes=len(payload),
        sha256=digest,
        status="processing",
    )
    db.add(competitor)
    db.commit()

    real_lookup = audio_assets._find_owner
    calls = {"count": 0}

    def lookup_with_one_miss(session, value, exclude):
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return real_lookup(session, value, exclude)

    monkeypatch.setattr(audio_assets, "_find_owner", lookup_with_one_miss)

    issued = request_upload_url(client, "conflict.mp3", len(payload))
    assert put_object(issued["upload_url"], payload).status_code == 200

    response = complete_upload(client, issued["asset_id"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deduplicated"] is True
    assert body["asset_id"] == str(competitor.id)
    assert calls["count"] >= 2, "the conflict path was not exercised"

    rows = db.scalars(select(AudioAsset)).all()
    assert len(rows) == 1
    assert rows[0].id == competitor.id
    assert storage.head_object(issued["storage_key"]) is None
