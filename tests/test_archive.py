"""Tests for PackWrx archive packing, SHA-256 verification, and path-traversal protection."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from packwrx.engine.archive import (
    compute_sha256,
    create_archive_from_dir,
    extract_archive,
    verify_sha256,
)


@pytest.mark.parametrize("fmt", ["7z", "zip"])
def test_pack_verify_and_extract_roundtrip(tmp_path: Path, fmt: str) -> None:
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "hello.txt").write_text("hello world", encoding="utf-8")
    (src / "sub" / "nested.bin").write_bytes(b"\x01\x02\x03\x04")

    arch = create_archive_from_dir(src, tmp_path / f"payload.{fmt}", archive_format=fmt)
    assert arch.is_file()

    digest = compute_sha256(arch)
    verify_sha256(arch, digest)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        verify_sha256(arch, "0" * 64)

    dest = tmp_path / "out"
    files = extract_archive(arch, dest)
    assert "hello.txt" in files
    assert "sub/nested.bin" in files
    assert (dest / "hello.txt").read_text(encoding="utf-8") == "hello world"
    assert (dest / "sub" / "nested.bin").read_bytes() == b"\x01\x02\x03\x04"


def test_zip_path_traversal_rejected(tmp_path: Path) -> None:
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../../outside.txt", "bad")

    with pytest.raises(ValueError, match="traversal"):
        extract_archive(evil_zip, tmp_path / "safe_dest")
