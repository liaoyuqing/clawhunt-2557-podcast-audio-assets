"""SQLAlchemy models for podcast audio assets."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

#: Lifecycle of one uploaded audio object.
ASSET_STATUSES = ("uploading", "processing", "ready", "failed")

#: Content types accepted by the upload endpoint.
ALLOWED_MIME_TYPES_SQL = "('audio/mpeg','audio/mp4','audio/x-m4a')"

#: One object per content digest, enforced by the database itself.
READY_INDEX_PREDICATE = "sha256 IS NOT NULL AND status = 'ready' AND deleted_at IS NULL"
INFLIGHT_INDEX_PREDICATE = (
    "sha256 IS NOT NULL AND status = 'processing' AND deleted_at IS NULL"
)


class Base(DeclarativeBase):
    """Declarative base for every table of this service."""


class AudioAsset(Base):
    """One uploaded podcast audio object plus its probed metadata.

    Rows are soft deleted through deleted_at; the audit columns mirror the
    platform wide convention (id / org_id / site_id / created_at / created_by /
    updated_at / deleted_at).
    """

    __tablename__ = "audio_assets"
    __table_args__ = (
        CheckConstraint(
            "status IN ('uploading','processing','ready','failed')",
            name="ck_audio_assets_status",
        ),
        CheckConstraint(
            "mime_type IN " + ALLOWED_MIME_TYPES_SQL,
            name="ck_audio_assets_mime_type",
        ),
        CheckConstraint("size_bytes >= 0", name="ck_audio_assets_size_bytes"),
        Index(
            "ux_audio_assets_sha256_ready",
            "sha256",
            unique=True,
            sqlite_where=text(READY_INDEX_PREDICATE),
            postgresql_where=text(READY_INDEX_PREDICATE),
        ),
        Index(
            "ux_audio_assets_sha256_inflight",
            "sha256",
            unique=True,
            sqlite_where=text(INFLIGHT_INDEX_PREDICATE),
            postgresql_where=text(INFLIGHT_INDEX_PREDICATE),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )

    # audit columns shared by every business table of the platform
    org_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, index=True
    )
    site_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    # object storage identity
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False, unique=True)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)

    # probed metadata
    duration_sec: Mapped[object | None] = mapped_column(Numeric(10, 3), nullable=True)
    bitrate_kbps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sample_rate: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)

    # lifecycle
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="uploading", server_default="uploading", index=True
    )
    failure_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"<AudioAsset {self.id} {self.status}>"