"""Thin R2/S3 client wrapper.

R2 is S3-compatible, so this is `boto3` plus an endpoint URL. Key construction
is centralized here so that separate callers can't drift into different
prefixes and silently create parallel paths in the bucket.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Protocol

import boto3
from botocore.exceptions import ClientError

from src.common import config

_NOT_FOUND_CODES = frozenset({"404", "NoSuchKey", "NotFound"})


class S3LikeClient(Protocol):
    """The subset of boto3's S3 client surface this module depends on —
    lets tests inject a fake without needing a real boto3 client instance.
    """

    def upload_file(
        self, Filename: str, Bucket: str, Key: str, ExtraArgs: dict | None = None
    ) -> None: ...
    def head_object(self, Bucket: str, Key: str) -> dict: ...


def get_client() -> S3LikeClient:
    """Construct a boto3 S3 client pointed at the configured R2 endpoint.

    Raises error if any required R2 config is missing.
    """
    missing = [
        name
        for name, value in (
            ("R2_ACCESS_KEY_ID", config.R2_ACCESS_KEY_ID),
            ("R2_SECRET_ACCESS_KEY", config.R2_SECRET_ACCESS_KEY),
            ("R2_BUCKET", config.R2_BUCKET),
            ("R2_ENDPOINT_URL", config.R2_ENDPOINT_URL),
        )
        if not value
    ]
    if missing:
        raise RuntimeError(
            f"Missing R2 config: {', '.join(missing)}. Set these in "
            "data-pipeline/.env (see .env.example)."
        )
    return boto3.client(
        "s3",
        endpoint_url=config.R2_ENDPOINT_URL,
        aws_access_key_id=config.R2_ACCESS_KEY_ID,
        aws_secret_access_key=config.R2_SECRET_ACCESS_KEY,
    )


def compute_checksum(path: str | Path) -> str:
    """sha256 of a local file's contents."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def slugify_municipality(name: str) -> str:
    """Stable key component, e.g. "Niagara-on-the-Lake" -> "niagara-on-the-lake"."""
    return name.strip().lower().replace(" ", "-")


def build_raw_key(municipality_name: str, tile_id: int, capture_date: str) -> str:
    """`raw/{municipality}/{tile_id}/{capture_date}.tif` — vintage-qualified
    so a newer capture never overwrites an older one.

    Slugifies `municipality_name` internally rather than trusting the
    caller to have done it. If slugification were
    each caller's own responsibility, one forgetting it would silently
    produce `raw/Burlington/...` and `raw/burlington/...` as two different keys for
    the same municipality.
    """
    return f"raw/{slugify_municipality(municipality_name)}/{tile_id}/{capture_date}.tif"


def build_chip_key(municipality_name: str, tile_id: int, chip_id: str) -> str:
    """`chips/{municipality}/{tile_id}/{chip_id}.tif` — for smaller
    images cut from a full tile. Slugifies the name like `build_raw_key`.
    """
    return f"chips/{slugify_municipality(municipality_name)}/{tile_id}/{chip_id}.tif"


def upload_file(
    local_path: str | Path,
    key: str,
    client: S3LikeClient | None = None,
    bucket: str | None = None,
) -> str:
    """Upload `local_path` to R2 at `key`, tagged with its own sha256 as
    object metadata (retrievable later via `head_object` without a
    re-download). Returns the key on success.
    """
    client = client or get_client()
    bucket = bucket or config.R2_BUCKET
    checksum = compute_checksum(local_path)
    client.upload_file(
        Filename=str(local_path),
        Bucket=bucket,
        Key=key,
        ExtraArgs={"Metadata": {"sha256": checksum}},
    )
    return key


def object_exists(
    key: str, client: S3LikeClient | None = None, bucket: str | None = None
) -> bool:
    """Checks whether `key` already exists in the bucket. Used to avoid a
    redundant re-upload of a vintage-qualified key that was already pulled.

    Only a confirmed 404/NoSuchKey/NotFound counts as "doesn't exist" —
    anything else (expired credentials, network timeout, wrong bucket,
    permissions) re-raises error.
    """
    client = client or get_client()
    bucket = bucket or config.R2_BUCKET
    try:
        client.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        if code in _NOT_FOUND_CODES:
            return False
        raise
