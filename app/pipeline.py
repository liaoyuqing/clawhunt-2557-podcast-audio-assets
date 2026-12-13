"""Background probing pipeline.

complete() stages the object locally (streaming download + sha256, needed for
the deduplication decision), then hands the staged file to this module through
FastAPI BackgroundTasks.  The task runs ffprobe, writes the metadata columns and
moves the row to ready; every failure path writes a classified failure_reason
and sets status=failed so nothing is ever left in processing.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import storage
from app.config import get_settings
from app.db import session_scope
from app.models import AudioAsset
from app.probe import ProbeFailure, probe_audio, sha256_file

logger = logging.getLogger(__name__)


def scratch_path(asset_id: uuid.UUID) -> Path:
    settings = get_settings()
    directory = settings.probe_scratch_dir
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{asset_id}.upload"


def stage_object(storage_key: str, asset_id: uuid.UUID) -> tuple[Path, int, str]:
    """Download an object to a temporary file and return (path, size, sha256)."""

    settings = get_settings()
    path = scratch_path(asset_id)
    try:
        size, digest = storage.download_object(
            storage_key, path, settings.download_chunk_bytes
        )
    except FileNotFoundError as exc:
        raise ProbeFailure("OBJECT_MISSING", "object disappeared before it was staged") from exc
    except storage.StorageError as exc:
        raise ProbeFailure("DOWNLOAD_FAILED", str(exc)) from exc
    return path, size, digest


def _resolve_duplicate(session, asset_id: uuid.UUID, digest: str) -> None:
    """Another upload of the same bytes already owns this digest.

    The unique index rejected our transition to ready, which means a parallel
    completion won the race.  Drop this asset (row and object) so exactly one
    entry per content digest survives.
    """

    owner = session.scalars(
        select(AudioAsset)
        .where(
            AudioAsset.sha256 == digest,
            AudioAsset.status == "ready",
            AudioAsset.deleted_at.is_(None),
            AudioAsset.id != asset_id,
        )
        .limit(1)
    ).first()
    current = session.get(AudioAsset, asset_id)
    if current is None:
        return
    if owner is None:
        current.status = "failed"
        current.failure_reason = "DEDUP_CONFLICT"
        return
    storage_key = current.storage_key
    session.delete(current)
    session.commit()
    try:
        storage.delete_object(storage_key)
    except storage.StorageError:
        pass
    logger.info("asset %s lost the digest race and was dropped", asset_id)


def process_asset(asset_id: str, staged_path: str | None = None) -> None:
    """Probe a staged upload and finalise the row.

    Called by FastAPI BackgroundTasks after the complete response is sent, and
    directly by tests.  A staged_path is passed for the normal flow; when it is
    absent the object is downloaded again (used when a worker restarts).
    """

    settings = get_settings()
    asset_uuid = uuid.UUID(str(asset_id))
    path = Path(staged_path) if staged_path else None
    if path is None:
        path = scratch_path(asset_uuid)

    try:
        with session_scope() as session:
            asset = session.get(AudioAsset, asset_uuid)
            if asset is None:
                logger.warning("probe skipped, asset %s no longer exists", asset_uuid)
                return
            if asset.status != "processing":
                logger.warning(
                    "probe skipped, asset %s is %s", asset_uuid, asset.status
                )
                return
            try:
                if staged_path is None:
                    storage.download_object(
                        asset.storage_key, path, settings.download_chunk_bytes
                    )
                size = path.stat().st_size
                if size == 0:
                    raise ProbeFailure("EMPTY_OBJECT", "the stored object is empty")
                digest = sha256_file(path, settings.download_chunk_bytes)
                if asset.sha256 and digest != asset.sha256:
                    raise ProbeFailure(
                        "CHECKSUM_MISMATCH", "staged copy does not match the recorded checksum"
                    )
                metadata = probe_audio(path, settings.ffprobe_bin, settings.probe_timeout_seconds)
                asset.sha256 = digest
                asset.duration_sec = metadata.duration_sec
                asset.bitrate_kbps = metadata.bitrate_kbps
                asset.sample_rate = metadata.sample_rate
                asset.status = "ready"
                asset.failure_reason = None
                try:
                    session.commit()
                except IntegrityError:
                    session.rollback()
                    _resolve_duplicate(session, asset_uuid, digest)
            except ProbeFailure as exc:
                logger.info("probe failed for %s: %s", asset_uuid, exc.code)
                asset.status = "failed"
                asset.failure_reason = exc.code
            except Exception:  # noqa: BLE001 - a crash must not leave the row in processing
                logger.exception("unexpected probe error for %s", asset_uuid)
                asset.status = "failed"
                asset.failure_reason = "PROBE_FAILED"
            session.flush()
    finally:
        path.unlink(missing_ok=True)