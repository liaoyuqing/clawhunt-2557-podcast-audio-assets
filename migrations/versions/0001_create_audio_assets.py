"""create audio_assets

Revision ID: 0001_audio_assets
Revises:
Create Date: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_audio_assets"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "audio_assets",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("site_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("created_by", sa.String(length=128), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=True,
            server_default=sa.func.now(),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("duration_sec", sa.Numeric(precision=10, scale=3), nullable=True),
        sa.Column("bitrate_kbps", sa.Integer(), nullable=True),
        sa.Column("sample_rate", sa.Integer(), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default="uploading",
        ),
        sa.Column("failure_reason", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "status IN ('uploading','processing','ready','failed')",
            name="ck_audio_assets_status",
        ),
        sa.CheckConstraint(
            "mime_type IN ('audio/mpeg','audio/mp4','audio/x-m4a')",
            name="ck_audio_assets_mime_type",
        ),
        sa.CheckConstraint("size_bytes >= 0", name="ck_audio_assets_size_bytes"),
        sa.PrimaryKeyConstraint("id", name="pk_audio_assets"),
        sa.UniqueConstraint("storage_key", name="uq_audio_assets_storage_key"),
    )
    op.create_index("ix_audio_assets_org_id", "audio_assets", ["org_id"])
    op.create_index("ix_audio_assets_site_id", "audio_assets", ["site_id"])
    op.create_index("ix_audio_assets_status", "audio_assets", ["status"])
    op.create_index("ix_audio_assets_sha256", "audio_assets", ["sha256"])
    op.create_index("ix_audio_assets_deleted_at", "audio_assets", ["deleted_at"])


def downgrade() -> None:
    op.drop_index("ix_audio_assets_deleted_at", table_name="audio_assets")
    op.drop_index("ix_audio_assets_sha256", table_name="audio_assets")
    op.drop_index("ix_audio_assets_status", table_name="audio_assets")
    op.drop_index("ix_audio_assets_site_id", table_name="audio_assets")
    op.drop_index("ix_audio_assets_org_id", table_name="audio_assets")
    op.drop_table("audio_assets")
