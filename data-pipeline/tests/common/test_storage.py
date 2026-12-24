"""storage.py: pure helpers unit-tested directly; get_client/upload_file/
object_exists tested against an injected fake client (no real R2/network).
"""

from __future__ import annotations

import hashlib

import pytest
from botocore.exceptions import ClientError

from src.common import storage

# --- pure helpers ------------------------------------------------------


def test_compute_checksum_matches_hashlib(tmp_path) -> None:
    f = tmp_path / "sample.txt"
    f.write_bytes(b"some tile bytes")
    assert storage.compute_checksum(f) == hashlib.sha256(b"some tile bytes").hexdigest()


def test_compute_checksum_differs_for_different_content(tmp_path) -> None:
    f1 = tmp_path / "a.txt"
    f2 = tmp_path / "b.txt"
    f1.write_bytes(b"content a")
    f2.write_bytes(b"content b")
    assert storage.compute_checksum(f1) != storage.compute_checksum(f2)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Burlington", "burlington"),
        ("Niagara-on-the-Lake", "niagara-on-the-lake"),
        ("Oakville", "oakville"),
        (" Oakville ", "oakville"),
    ],
)
def test_slugify_municipality(name: str, expected: str) -> None:
    assert storage.slugify_municipality(name) == expected


def test_build_raw_key_is_vintage_qualified() -> None:
    key = storage.build_raw_key("Burlington", 42, "2023-05-01")
    assert key == "raw/burlington/42/2023-05-01.tif"


def test_build_raw_key_normalizes_municipality_casing() -> None:
    """Pins down the internal-slugification contract: build_raw_key/
    build_chip_key must produce the same key whether called with the raw
    municipalities.name casing ("Burlington") or an already-slugified string
    ("burlington"), so independent callers never diverge on key format.
    """
    assert storage.build_raw_key(
        "Burlington", 42, "2023-05-01"
    ) == storage.build_raw_key("burlington", 42, "2023-05-01")


def test_build_raw_key_different_vintages_never_collide() -> None:
    key_v1 = storage.build_raw_key("Burlington", 42, "2023-05-01")
    key_v2 = storage.build_raw_key("Burlington", 42, "2024-06-01")
    assert key_v1 != key_v2


def test_build_chip_key() -> None:
    key = storage.build_chip_key("Oakville", 7, "chip-003")
    assert key == "chips/oakville/7/chip-003.tif"


# --- get_client: fail-loud on missing config ----------------------------


def test_get_client_raises_when_one_var_missing(monkeypatch) -> None:
    monkeypatch.setattr(storage.config, "R2_ACCESS_KEY_ID", None)
    monkeypatch.setattr(storage.config, "R2_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setattr(storage.config, "R2_BUCKET", "bucket")
    monkeypatch.setattr(storage.config, "R2_ENDPOINT_URL", "https://example.com")

    with pytest.raises(RuntimeError, match="R2_ACCESS_KEY_ID"):
        storage.get_client()


def test_get_client_error_lists_every_missing_var(monkeypatch) -> None:
    """Covers the `', '.join(missing)` list-building itself, not just the
    single-missing-var case — a regression there (e.g. an off-by-one)
    wouldn't be caught by only ever nulling one variable.
    """
    monkeypatch.setattr(storage.config, "R2_ACCESS_KEY_ID", None)
    monkeypatch.setattr(storage.config, "R2_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setattr(storage.config, "R2_BUCKET", None)
    monkeypatch.setattr(storage.config, "R2_ENDPOINT_URL", "https://example.com")

    with pytest.raises(RuntimeError) as exc_info:
        storage.get_client()
    assert "R2_ACCESS_KEY_ID" in str(exc_info.value)
    assert "R2_BUCKET" in str(exc_info.value)


# --- upload_file / object_exists against a fake client -------------------


class _FakeS3Client:
    def __init__(
        self,
        existing_keys: set[str] | None = None,
        raise_on_head: Exception | None = None,
    ):
        self.existing_keys = existing_keys or set()
        self.raise_on_head = raise_on_head
        self.uploaded: dict[str, dict] = {}

    def upload_file(self, Filename, Bucket, Key, ExtraArgs=None):
        self.uploaded[Key] = {
            "Filename": Filename,
            "Bucket": Bucket,
            "ExtraArgs": ExtraArgs,
        }

    def head_object(self, Bucket, Key):
        if self.raise_on_head is not None:
            raise self.raise_on_head
        if Key not in self.existing_keys:
            raise ClientError(
                {"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject"
            )
        return {"ContentLength": 123}


def test_upload_file_tags_object_with_its_own_checksum(tmp_path) -> None:
    f = tmp_path / "tile.tif"
    f.write_bytes(b"fake tile bytes")
    client = _FakeS3Client()

    key = storage.upload_file(
        f, "raw/burlington/1/2023-05-01.tif", client=client, bucket="test-bucket"
    )

    assert key == "raw/burlington/1/2023-05-01.tif"
    uploaded = client.uploaded[key]
    assert uploaded["Bucket"] == "test-bucket"
    assert uploaded["ExtraArgs"]["Metadata"]["sha256"] == storage.compute_checksum(f)


def test_object_exists_true_when_present() -> None:
    client = _FakeS3Client(existing_keys={"raw/burlington/1/2023-05-01.tif"})
    assert storage.object_exists(
        "raw/burlington/1/2023-05-01.tif", client=client, bucket="test-bucket"
    )


def test_object_exists_false_on_real_404() -> None:
    client = _FakeS3Client(existing_keys=set())
    assert not storage.object_exists(
        "raw/does/not/exist.tif", client=client, bucket="test-bucket"
    )


@pytest.mark.parametrize("code", ["404", "NoSuchKey", "NotFound"])
def test_object_exists_false_on_not_found_variants(code: str) -> None:
    """Different S3-compatible backends (R2 included) don't always return
    the same error code for a missing key — object_exists must treat all
    three as "doesn't exist," not just the literal AWS "404".
    """
    client = _FakeS3Client(
        raise_on_head=ClientError(
            {"Error": {"Code": code, "Message": "..."}}, "HeadObject"
        )
    )
    assert not storage.object_exists("raw/x.tif", client=client, bucket="test-bucket")


def test_object_exists_reraises_on_non_404_client_error() -> None:
    """A permissions/auth/network-class error must NOT be swallowed as
    "doesn't exist" — that would send the caller to re-upload against a
    broken connection instead of surfacing the real problem.
    """
    client = _FakeS3Client(
        raise_on_head=ClientError(
            {"Error": {"Code": "403", "Message": "Forbidden"}}, "HeadObject"
        )
    )
    with pytest.raises(ClientError):
        storage.object_exists(
            "raw/burlington/1/2023-05-01.tif", client=client, bucket="test-bucket"
        )


def test_object_exists_reraises_on_non_client_error() -> None:
    client = _FakeS3Client(raise_on_head=TimeoutError("connection timed out"))
    with pytest.raises(TimeoutError):
        storage.object_exists(
            "raw/burlington/1/2023-05-01.tif", client=client, bucket="test-bucket"
        )
