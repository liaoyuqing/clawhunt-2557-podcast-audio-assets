"""AC2: the upload contract rejects unsupported types and oversized objects.

These cases never touch the network: presigning is a local signature
computation, so the validation surface is verified without object storage.
"""

from __future__ import annotations

import re
import uuid

import pytest
from sqlalchemy import select

from app.models import AudioAsset
from tests.support import UPLOAD_URL_PATH, signed_headers

KEY_PATTERN = re.compile(r"^podcast/audio/\d{4}/\d{2}/[0-9a-f-]{36}\.(mp3|m4a)$")


def test_presigned_url_contract(client):
    payload = {
        "original_filename": "episode-0001.mp3",
        "mime_type": "audio/mpeg",
        "size_bytes": 4_194_304,
    }
    response = client.post(UPLOAD_URL_PATH, json=payload)
    assert response.status_code == 201, response.text
    body = response.json()

    assert KEY_PATTERN.match(body["storage_key"]), body["storage_key"]
    assert body["expires_in"] == 900
    assert body["method"] == "PUT"
    assert "X-Amz-Expires=900" in body["upload_url"]
    assert "X-Amz-Signature=" in body["upload_url"]
    assert body["required_headers"] == {
        "Content-Type": "audio/mpeg",
        "Content-Length": "4194304",
    }

    signed = signed_headers(body["upload_url"])
    assert "content-type" in signed, signed
    assert "content-length" in signed, signed


def test_storage_key_extension_follows_the_content_type(client):
    cases = {"audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/x-m4a": ".m4a"}
    for mime_type, suffix in cases.items():
        response = client.post(
            UPLOAD_URL_PATH,
            json={
                "original_filename": f"clip{suffix}",
                "mime_type": mime_type,
                "size_bytes": 2048,
            },
        )
        assert response.status_code == 201, response.text
        assert response.json()["storage_key"].endswith(suffix)


def test_content_type_parameters_and_case_are_normalised(client):
    response = client.post(
        UPLOAD_URL_PATH,
        json={
            "original_filename": "Ep-Mixed.MP3",
            "mime_type": "Audio/MPEG; charset=binary",
            "size_bytes": 1024,
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["required_headers"]["Content-Type"] == "audio/mpeg"


@pytest.mark.parametrize(
    "mime_type",
    ["audio/ogg", "audio/wav", "video/mp4", "application/octet-stream", ""],
)
def test_unsupported_content_type_is_rejected(client, mime_type):
    response = client.post(
        UPLOAD_URL_PATH,
        json={"original_filename": "x.mp3", "mime_type": mime_type, "size_bytes": 1024},
    )
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] in {"MIME_NOT_ALLOWED", "VALIDATION_ERROR"}, detail
    if detail["code"] == "MIME_NOT_ALLOWED":
        assert detail["allowed"] == ["audio/mp4", "audio/mpeg", "audio/x-m4a"]


def test_oversized_declaration_is_rejected(client):
    response = client.post(
        UPLOAD_URL_PATH,
        json={
            "original_filename": "huge.mp3",
            "mime_type": "audio/mpeg",
            "size_bytes": 314_572_801,
        },
    )
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "FILE_TOO_LARGE"
    assert detail["limit_bytes"] == 314_572_800
    assert detail["requested_bytes"] == 314_572_801


def test_size_ceiling_is_inclusive(client):
    response = client.post(
        UPLOAD_URL_PATH,
        json={
            "original_filename": "ceiling.mp3",
            "mime_type": "audio/mpeg",
            "size_bytes": 314_572_800,
        },
    )
    assert response.status_code == 201, response.text


def test_zero_size_is_rejected(client):
    response = client.post(
        UPLOAD_URL_PATH,
        json={"original_filename": "empty.mp3", "mime_type": "audio/mpeg", "size_bytes": 0},
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "FILE_EMPTY"


def test_missing_field_reports_validation_error(client):
    response = client.post(UPLOAD_URL_PATH, json={"mime_type": "audio/mpeg"})
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "VALIDATION_ERROR"


def test_uploading_row_is_persisted_before_the_client_uploads(client, db):
    response = client.post(
        UPLOAD_URL_PATH,
        json={"original_filename": "pending.mp3", "mime_type": "audio/mpeg", "size_bytes": 4096},
    )
    assert response.status_code == 201, response.text
    body = response.json()

    asset = db.scalars(
        select(AudioAsset).where(AudioAsset.id == uuid.UUID(body["asset_id"]))
    ).one()
    assert asset.status == "uploading"
    assert asset.storage_key == body["storage_key"]
    assert asset.sha256 is None
    assert asset.size_bytes == 4096
    assert asset.duration_sec is None
