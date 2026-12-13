"""Shared fixtures.

Settings come from the process environment, seeded by a local .env file that is
never committed.  The suite runs against SQLite by default; point
TEST_DATABASE_URL at PostgreSQL to run the same tests on the production engine
and S3_ENDPOINT_URL at an object storage service to enable the integration
cases.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import storage
from app.config import get_settings, reset_settings_cache
from app.db import get_engine, get_session_factory, reset_engine
from app.models import Base

ENV_FILE = ROOT / ".env"
REQUIRED = ("DATABASE_URL", "S3_ENDPOINT_URL", "S3_BUCKET", "S3_ACCESS_KEY", "S3_SECRET_KEY")


def load_local_env() -> None:
    """Seed os.environ from .env so fixtures and pydantic agree on one source."""

    if not ENV_FILE.exists():
        return
    for raw in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


load_local_env()

if any(not os.environ.get(name) for name in REQUIRED):
    pytest.exit(
        "environment not configured: copy .env.example to .env and start docker compose",
        returncode=2,
    )


def pytest_collection_modifyitems(config, items):
    if os.environ.get("S3_ENDPOINT_URL"):
        return
    skip = pytest.mark.skip(reason="S3_ENDPOINT_URL is not configured")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def db(tmp_path, monkeypatch):
    """A clean database for one test.

    By default a throwaway SQLite file is used.  When TEST_DATABASE_URL points
    at PostgreSQL the schema is created there and emptied between tests, so the
    exact same suite exercises both engines.
    """

    external = os.environ.get("TEST_DATABASE_URL", "")
    url = external or f"sqlite+pysqlite:///{(tmp_path / 'audio.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    reset_settings_cache()
    reset_engine()
    storage.reset_client()
    engine = get_engine()
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM audio_assets"))

    factory = get_session_factory()
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
        reset_engine()
        reset_settings_cache()


@pytest.fixture
def client(db):
    from app.main import app

    with TestClient(app) as http_client:
        yield http_client


@pytest.fixture(scope="session")
def s3():
    """Guarantee the target bucket exists, or skip the integration cases."""

    try:
        storage.ensure_bucket()
    except Exception as exc:  # noqa: BLE001 - the reason is reported to the user
        pytest.skip(f"object storage unavailable: {type(exc).__name__}")
    return None


@pytest.fixture
def settings():
    return get_settings()
