"""Probe classification without object storage."""

from __future__ import annotations

import subprocess
import uuid

import pytest

from app import pipeline
from app.db import get_session_factory
from app.models import AudioAsset
from app.probe import ProbeFailure, parse_metadata, run_ffprobe

FFPROBE_DOCUMENT = {
    "streams": [
        {"codec_type": "audio", "sample_rate": "44100", "bit_rate": "128000"},
    ],
    "format": {"duration": "180.048000", "bit_rate": "128123"},
}


def make_processing_row(status: str = "processing") -> uuid.UUID:
    factory = get_session_factory()
    session = factory()
    try:
        asset = AudioAsset(
            id=uuid.uuid4(),
            storage_key=f"podcast/audio/2026/12/{uuid.uuid4()}.mp3",
            original_filename="unit.mp3",
            mime_type="audio/mpeg",
            size_bytes=16,
            status=status,
        )
        session.add(asset)
        session.commit()
        return asset.id
    finally:
        session.close()


def reload_asset(asset_id: uuid.UUID) -> AudioAsset:
    factory = get_session_factory()
    session = factory()
    try:
        return session.get(AudioAsset, asset_id)
    finally:
        session.close()


def test_parse_metadata_reads_duration_bitrate_and_sample_rate():
    metadata = parse_metadata(FFPROBE_DOCUMENT)
    assert metadata.duration_sec == 180.048
    assert metadata.bitrate_kbps == 128
    assert metadata.sample_rate == 44100


def test_parse_metadata_without_duration_is_a_probe_failure():
    with pytest.raises(ProbeFailure) as info:
        parse_metadata({"streams": [{"codec_type": "audio"}], "format": {}})
    assert info.value.code == "PROBE_FAILED"


def test_parse_metadata_without_audio_stream_is_a_probe_failure():
    with pytest.raises(ProbeFailure) as info:
        parse_metadata({"streams": [{"codec_type": "video"}], "format": {"duration": "12.0"}})
    assert info.value.code == "PROBE_FAILED"


def test_ffprobe_timeout_is_classified(monkeypatch, tmp_path):
    def explode(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="ffprobe", timeout=1)

    monkeypatch.setattr(subprocess, "run", explode)
    with pytest.raises(ProbeFailure) as info:
        run_ffprobe(tmp_path / "clip.mp3", "ffprobe", 1)
    assert info.value.code == "PROBE_TIMEOUT"


def test_missing_ffprobe_binary_is_classified(monkeypatch, tmp_path):
    def explode(*args, **kwargs):
        raise FileNotFoundError("ffprobe")

    monkeypatch.setattr(subprocess, "run", explode)
    with pytest.raises(ProbeFailure) as info:
        run_ffprobe(tmp_path / "clip.mp3", "ffprobe-missing", 5)
    assert info.value.code == "PROBE_FAILED"


def test_probe_timeout_leaves_the_row_failed(db, monkeypatch, tmp_path):
    asset_id = make_processing_row()
    staged = tmp_path / "staged.bin"
    staged.write_bytes(b"\x00" * 16)

    def explode(*args, **kwargs):
        raise ProbeFailure("PROBE_TIMEOUT", "simulated timeout")

    monkeypatch.setattr(pipeline, "probe_audio", explode)
    pipeline.process_asset(str(asset_id), str(staged))

    row = reload_asset(asset_id)
    assert row.status == "failed"
    assert row.failure_reason == "PROBE_TIMEOUT"
    assert not staged.exists(), "the staged copy must be deleted"


def test_unexpected_error_leaves_the_row_failed(db, monkeypatch, tmp_path):
    asset_id = make_processing_row()
    staged = tmp_path / "staged.bin"
    staged.write_bytes(b"\x00" * 16)

    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(pipeline, "probe_audio", explode)
    pipeline.process_asset(str(asset_id), str(staged))

    row = reload_asset(asset_id)
    assert row.status == "failed"
    assert row.failure_reason == "PROBE_FAILED"


def test_ready_asset_is_not_reprocessed(db, monkeypatch, tmp_path):
    asset_id = make_processing_row(status="ready")
    staged = tmp_path / "staged.bin"
    staged.write_bytes(b"\x00" * 16)

    called = {"probe": False}

    def spy(*args, **kwargs):
        called["probe"] = True
        raise ProbeFailure("PROBE_FAILED", "should not run")

    monkeypatch.setattr(pipeline, "probe_audio", spy)
    pipeline.process_asset(str(asset_id), str(staged))

    row = reload_asset(asset_id)
    assert row.status == "ready"
    assert called["probe"] is False