"""Unique content digest for ready and in-flight assets.

Two partial unique indexes make the database the arbiter of deduplication:

* ux_audio_assets_sha256_ready  - at most one ready row per sha256
* ux_audio_assets_sha256_inflight - at most one processing row per sha256

Together they guarantee that two concurrent completions of the same bytes
cannot both keep their row: the loser hits an integrity error, rolls back and
resolves to the winner.

Revision ID: 0002_sha256_unique
Revises: 0001_audio_assets
"""

from __future__ import annotations

from alembic import op

revision = "0002_sha256_unique"
down_revision = "0001_audio_assets"
branch_labels = None
depends_on = None

READY_PREDICATE = "sha256 IS NOT NULL AND status = 'ready' AND deleted_at IS NULL"
INFLIGHT_PREDICATE = (
    "sha256 IS NOT NULL AND status = 'processing' AND deleted_at IS NULL"
)


def upgrade() -> None:
    op.create_index(
        "ux_audio_assets_sha256_ready",
        "audio_assets",
        ["sha256"],
        unique=True,
        postgresql_where=READY_PREDICATE,
        sqlite_where=READY_PREDICATE,
    )
    op.create_index(
        "ux_audio_assets_sha256_inflight",
        "audio_assets",
        ["sha256"],
        unique=True,
        postgresql_where=INFLIGHT_PREDICATE,
        sqlite_where=INFLIGHT_PREDICATE,
    )


def downgrade() -> None:
    op.drop_index("ux_audio_assets_sha256_inflight", table_name="audio_assets")
    op.drop_index("ux_audio_assets_sha256_ready", table_name="audio_assets")
