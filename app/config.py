"""Runtime settings.

Every value is read from the process environment (optionally seeded from a
local .env file that is never committed).  Credentials, endpoints and bucket
names have no code defaults: a deployment without them fails fast at start up
instead of silently talking to a storage system nobody configured.
"""

from __future__ import annotations

import tempfile
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

#: Accepted upload content types mapped to the storage key extension.
ALLOWED_MIME_TYPES: dict[str, str] = {
    "audio/mpeg": "mp3",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
}

#: 300 MiB, the documented ceiling for a single audio asset.
MAX_UPLOAD_BYTES: int = 300 * 1024 * 1024


class Settings(BaseSettings):
    """Application settings sourced from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # persistence
    database_url: str

    # object storage
    s3_endpoint_url: str
    s3_bucket: str
    s3_access_key: str
    s3_secret_key: str
    s3_region: str = "us-east-1"
    s3_addressing_style: str = "path"

    # upload contract
    presign_expires_seconds: int = Field(default=900, ge=60, le=3600)
    max_upload_bytes: int = Field(default=MAX_UPLOAD_BYTES, gt=0)

    # probing
    ffprobe_bin: str = "ffprobe"
    probe_timeout_seconds: int = Field(default=30, gt=0)
    probe_temp_dir: str = ""
    download_chunk_bytes: int = Field(default=1024 * 1024, gt=0)

    # logging
    log_level: str = "INFO"

    @property
    def probe_scratch_dir(self) -> Path:
        """Directory holding the transient local copy of an uploaded object."""

        if self.probe_temp_dir:
            return Path(self.probe_temp_dir)
        return Path(tempfile.gettempdir()) / "podcast-audio-probe"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process wide settings singleton."""

    return Settings()


def reset_settings_cache() -> None:
    """Drop the cached settings (tests change the environment between runs)."""

    get_settings.cache_clear()
