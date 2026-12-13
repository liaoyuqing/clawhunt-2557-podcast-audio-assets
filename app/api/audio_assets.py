"""Audio asset endpoints: presigned upload and upload completion."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import storage
from app.config import ALLOWED_MIME_TYPES, MAX_UPLOAD_BYTES, get_settings
from app.db import get_db
from app.errors import api_error
from app.models import AudioAsset
from app.pipeline import process_asset, stage_object
from app.probe import ProbeFailure
from app.schemas import (
    AudioAssetOut,
    CompleteResponse,
    UploadUrlRequest,
    UploadUrlResponse,
)

router = APIRouter(prefix="/api/admin/podcast", tags=["podcast-audio-assets"])


def canonical_mime(raw: str) -> str:
    """Lowercase the media type and drop any parameter list."""

    return raw.split(";")[0].strip().lower()


def _asset_out(asset: AudioAsset) -> CompleteResponse:
    return CompleteResponse(
        asset_id=asset.id,
        status=asset.status,
        deduplicated=False,
        duration_sec=float(asset.duration_sec) if asset.duration_sec is not None else None,
        bitrate_kbps=asset.bitrate_kbps,
        sample_rate=asset.sample_rate,
        sha256=asset.sha256,
        storage_key=asset.storage_key,
    )


@router.post("/audio-assets/upload-url", response_model=UploadUrlResponse, status_code=201)
def create_upload_url(payload: UploadUrlRequest, db: Session = Depends(get_db)) -> UploadUrlResponse:
    """Validate the declaration and mint a 15 minute presigned PUT URL."""

    settings = get_settings()
    mime_type = canonical_mime(payload.mime_type)
    if mime_type not in ALLOWED_MIME_TYPES:
        raise api_error(
            422,
            "MIME_NOT_ALLOWED",
            "mime_type must be one of the accepted audio content types",
            allowed=sorted(ALLOWED_MIME_TYPES),
        )

    if payload.size_bytes <= 0:
        raise api_error(422, "FILE_EMPTY", "size_bytes must be greater than zero")

    ceiling = min(settings.max_upload_bytes, MAX_UPLOAD_BYTES)
    if payload.size_bytes > ceiling:
        raise api_error(
            422,
            "FILE_TOO_LARGE",
            "size_bytes exceeds the configured upload ceiling",
            limit_bytes=ceiling,
            requested_bytes=payload.size_bytes,
        )

    asset_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    extension = ALLOWED_MIME_TYPES[mime_type]
    storage_key = f"podcast/audio/{now:%Y}/{now:%m}/{asset_id}.{extension}"

    upload_url = storage.presign_put(
        storage_key, mime_type, payload.size_bytes, settings.presign_expires_seconds
    )

    asset = AudioAsset(
        id=asset_id,
        org_id=payload.org_id,
        site_id=payload.site_id,
        storage_key=storage_key,
        original_filename=payload.original_filename,
        mime_type=mime_type,
        size_bytes=payload.size_bytes,
        status="uploading",
        created_by=payload.created_by,
    )
    db.add(asset)
    db.commit()

    return UploadUrlResponse(
        asset_id=asset.id,
        storage_key=storage_key,
        upload_url=upload_url,
        method="PUT",
        expires_in=settings.presign_expires_seconds,
        required_headers={
            "Content-Type": mime_type,
            "Content-Length": str(payload.size_bytes),
        },
    )


@router.post("/audio-assets/{asset_id}/complete", response_model=CompleteResponse)
def complete_upload(
    asset_id: uuid.UUID,
    response: Response,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> CompleteResponse:
    """Verify the object landed, claim the digest and queue the probe.

    Deduplication is arbitrated by the two partial unique indexes on sha256:
    this request claims the digest by moving its row to processing, and any
    concurrent request with the same bytes gets an integrity error, resolves to
    the winner and answers with that asset.

    Response codes:
      200  already ready, or deduplicated into the asset that owns the bytes
      202  accepted, ffprobe runs in the background
      422  classified failure (the row is marked failed where one exists)
    """

    asset = db.get(AudioAsset, asset_id)
    if asset is None or asset.deleted_at is not None:
        raise api_error(422, "ASSET_NOT_FOUND", "no audio asset with this id")
    if asset.status == "ready":
        response.status_code = 200
        return _asset_out(asset)
    if asset.status == "processing":
        response.status_code = 202
        return _asset_out(asset)
    if asset.status != "uploading":
        raise api_error(
            422,
            "ASSET_NOT_UPLOADING",
            "the asset is not waiting for an upload",
            status=asset.status,
            failure_reason=asset.failure_reason,
        )

    head = storage.head_object(asset.storage_key)
    failure = _verify_head(asset, head)
    if failure is not None:
        code, message = failure
        asset.status = "failed"
        asset.failure_reason = code
        db.commit()
        raise api_error(422, code, message, asset_id=str(asset.id))

    try:
        staged, size, digest = stage_object(asset.storage_key, asset.id)
    except ProbeFailure as exc:
        asset.status = "failed"
        asset.failure_reason = exc.code
        db.commit()
        raise api_error(422, exc.code, str(exc), asset_id=str(asset.id)) from exc

    if size == 0:
        staged.unlink(missing_ok=True)
        asset.status = "failed"
        asset.failure_reason = "EMPTY_OBJECT"
        db.commit()
        raise api_error(422, "EMPTY_OBJECT", "the uploaded object is empty", asset_id=str(asset.id))

    owner = _find_owner(db, digest, asset.id)
    if owner is not None:
        return _deduplicate(db, asset, staged, owner, response)

    # claim the digest: the partial unique index on processing rows decides the
    # race, so a second request with the same bytes cannot keep its row
    asset.sha256 = digest
    asset.status = "processing"
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        owner = _find_owner(db, digest, asset.id)
        if owner is None:
            staged.unlink(missing_ok=True)
            raise api_error(
                503,
                "DEDUP_CONFLICT",
                "a concurrent upload of the same bytes could not be resolved, retry the call",
            ) from None
        current = db.get(AudioAsset, asset_id)
        if current is None:
            staged.unlink(missing_ok=True)
            response.status_code = 200
            return _asset_out(owner).model_copy(update={"deduplicated": True})
        return _deduplicate(db, current, staged, owner, response)

    background_tasks.add_task(process_asset, str(asset.id), str(staged))
    response.status_code = 202
    return _asset_out(asset)


def _find_owner(db: Session, digest: str, exclude_id: uuid.UUID) -> AudioAsset | None:
    """Return the asset that already owns these bytes, if any."""

    return db.scalars(
        select(AudioAsset)
        .where(
            AudioAsset.sha256 == digest,
            AudioAsset.status.in_(("processing", "ready")),
            AudioAsset.deleted_at.is_(None),
            AudioAsset.id != exclude_id,
        )
        .order_by(AudioAsset.status.desc(), AudioAsset.created_at.asc())
        .limit(1)
    ).first()


def _deduplicate(
    db: Session, asset: AudioAsset, staged: Path, owner: AudioAsset, response: Response
) -> CompleteResponse:
    """Drop this upload, row and object, and answer with the owning asset."""

    staged.unlink(missing_ok=True)
    try:
        storage.delete_object(asset.storage_key)
    except storage.StorageError:
        pass
    db.delete(asset)
    db.commit()
    response.status_code = 200
    duplicate = _asset_out(owner)
    return duplicate.model_copy(update={"deduplicated": True})


def _verify_head(asset: AudioAsset, head: storage.ObjectHead | None) -> tuple[str, str] | None:
    """Return (failure_code, message) when the stored object is not acceptable."""

    if head is None:
        return "OBJECT_MISSING", "the object is not present in the bucket"
    if head.size == 0:
        return "EMPTY_OBJECT", "the uploaded object is empty"
    if head.size != asset.size_bytes:
        return (
            "SIZE_MISMATCH",
            "the stored object size does not match the declared size",
        )
    stored_type = canonical_mime(head.content_type) if head.content_type else ""
    if stored_type != asset.mime_type:
        return (
            "CONTENT_TYPE_MISMATCH",
            "the stored content type does not match the declared type",
        )
    return None


@router.get("/audio-assets/{asset_id}", response_model=AudioAssetOut)
def get_audio_asset(asset_id: uuid.UUID, db: Session = Depends(get_db)) -> AudioAsset:
    """Fetch one asset; used by clients that poll for the ready status."""

    asset = db.get(AudioAsset, asset_id)
    if asset is None or asset.deleted_at is not None:
        raise api_error(422, "ASSET_NOT_FOUND", "no audio asset with this id")
    return asset


@router.get("/audio-assets", response_model=list[AudioAssetOut])
def list_audio_assets(
    limit: int = 50, db: Session = Depends(get_db)
) -> list[AudioAsset]:
    """List recent assets (newest first); the verification suite reads this."""

    limit = max(1, min(limit, 200))
    rows = db.scalars(
        select(AudioAsset)
        .where(AudioAsset.deleted_at.is_(None))
        .order_by(AudioAsset.created_at.desc())
        .limit(limit)
    ).all()
    return list(rows)