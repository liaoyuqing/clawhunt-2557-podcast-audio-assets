"""Request and response payloads."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class UploadUrlRequest(BaseModel):
    """Client declaration used to mint a presigned PUT URL."""

    original_filename: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(min_length=1, max_length=128)
    size_bytes: int = Field(description="Declared object size in bytes; bound into the signature.")
    org_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    created_by: str | None = Field(default=None, max_length=128)


class UploadUrlResponse(BaseModel):
    asset_id: uuid.UUID
    storage_key: str
    upload_url: str
    method: str = "PUT"
    expires_in: int
    required_headers: dict[str, str]


class AudioAssetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    storage_key: str
    original_filename: str
    mime_type: str
    size_bytes: int
    duration_sec: float | None = None
    bitrate_kbps: int | None = None
    sample_rate: int | None = None
    sha256: str | None = None
    status: str
    failure_reason: str | None = None
    created_at: datetime
    created_by: str | None = None
    updated_at: datetime | None = None
    deleted_at: datetime | None = None


class CompleteResponse(BaseModel):
    """Result of notifying the service that an object finished uploading."""

    asset_id: uuid.UUID
    status: str
    deduplicated: bool = False
    duration_sec: float | None = None
    bitrate_kbps: int | None = None
    sample_rate: int | None = None
    sha256: str | None = None
    storage_key: str | None = None


class DedupRequest(BaseModel):
    """Reserved for callers that already know the checksum (not required)."""

    sha256: str | None = Field(default=None, max_length=64)
