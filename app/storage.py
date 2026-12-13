"""S3 compatible object storage access."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import boto3
from botocore.client import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from app.config import get_settings

#: Storage error codes that mean "the object is not there".
_NOT_FOUND_CODES = {"404", "NoSuchKey", "NotFound"}


class StorageError(RuntimeError):
    """Raised when the object storage rejects an operation."""


@dataclass(frozen=True)
class ObjectHead:
    size: int
    content_type: str | None


@lru_cache(maxsize=1)
def get_client() -> Any:
    """Build the boto3 client from environment supplied settings."""

    settings = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        region_name=settings.s3_region,
        config=BotoConfig(
            signature_version="s3v4",
            s3={"addressing_style": settings.s3_addressing_style},
            retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=5,
            read_timeout=30,
        ),
    )


def reset_client() -> None:
    get_client.cache_clear()


def presign_put(
    storage_key: str, content_type: str, content_length: int, expires_in: int
) -> str:
    """Return a presigned PUT URL bound to Content-Type and Content-Length.

    Both headers become part of the SigV4 signature, so a client that uploads a
    different content type or a different byte count gets a signature error
    from the storage server instead of a silently accepted oversized object.
    """

    settings = get_settings()
    client = get_client()
    return client.generate_presigned_url(
        ClientMethod="put_object",
        Params={
            "Bucket": settings.s3_bucket,
            "Key": storage_key,
            "ContentType": content_type,
            "ContentLength": content_length,
        },
        ExpiresIn=expires_in,
        HttpMethod="PUT",
    )


def head_object(storage_key: str) -> ObjectHead | None:
    """Return size and content type of an object, or None when it is absent."""

    settings = get_settings()
    try:
        response = get_client().head_object(Bucket=settings.s3_bucket, Key=storage_key)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in _NOT_FOUND_CODES:
            return None
        raise StorageError(f"head_object failed: {code}") from exc
    return ObjectHead(
        size=int(response.get("ContentLength", 0)),
        content_type=response.get("ContentType"),
    )


def delete_object(storage_key: str) -> None:
    settings = get_settings()
    try:
        get_client().delete_object(Bucket=settings.s3_bucket, Key=storage_key)
    except (ClientError, BotoCoreError) as exc:
        raise StorageError("delete_object failed") from exc


def download_object(storage_key: str, destination: Path, chunk_bytes: int) -> tuple[int, str]:
    """Stream an object to disk while hashing it.

    Returns the number of bytes written and the hex sha256 digest.  Streaming
    keeps memory flat regardless of the object size.
    """

    settings = get_settings()
    digest = hashlib.sha256()
    written = 0
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        response = get_client().get_object(Bucket=settings.s3_bucket, Key=storage_key)
        body = response["Body"]
        with destination.open("wb") as handle:
            for chunk in body.iter_chunks(chunk_size=chunk_bytes):
                if not chunk:
                    continue
                digest.update(chunk)
                handle.write(chunk)
                written += len(chunk)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in _NOT_FOUND_CODES:
            raise FileNotFoundError(storage_key) from exc
        raise StorageError(f"get_object failed: {code}") from exc
    finally:
        if "body" in locals():
            body.close()
    return written, digest.hexdigest()


def ensure_bucket() -> None:
    """Create the configured bucket when it does not exist yet."""

    settings = get_settings()
    client = get_client()
    try:
        client.head_bucket(Bucket=settings.s3_bucket)
        return
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code not in _NOT_FOUND_CODES and code != "403":
            raise StorageError(f"head_bucket failed: {code}") from exc
    client.create_bucket(Bucket=settings.s3_bucket)
