"""Archive creation, SHA-256 verification, and safe extraction for PackWrx (.7z, .zip, .tar.gz)."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path

import py7zr

ProgressCallback = Callable[[int, int, str], None]


def compute_sha256(file_path: str | Path) -> str:
    """Return lowercase hex SHA-256 digest of a file."""
    h = hashlib.sha256()
    with Path(file_path).open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest().lower()


def verify_sha256(file_path: str | Path, expected_hex: str) -> None:
    """Verify file SHA-256 digest matches expected_hex; raise ValueError on mismatch."""
    expected = expected_hex.strip().lower()
    actual = compute_sha256(file_path)
    if actual != expected:
        raise ValueError(f"Payload SHA-256 mismatch for {file_path}: expected {expected}, got {actual}")


def create_archive_from_dir(
    source_dir: str | Path,
    output_archive: str | Path,
    archive_format: str = "7z",
    compression_level: int = 5,
) -> Path:
    """Compress a directory into a .7z (LZMA2) or .zip archive preserving relative paths and symlinks/modes."""
    src = Path(source_dir).resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"Source directory not found: {src}")

    out = Path(output_archive)
    out.parent.mkdir(parents=True, exist_ok=True)
    fmt = archive_format.lower().lstrip(".")

    if fmt == "zip":
        compresslevel = max(0, min(9, compression_level))
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=compresslevel) as zf:
            for item in sorted(src.rglob("*")):
                if item.is_dir():
                    continue
                rel = item.relative_to(src).as_posix()
                zf.write(item, arcname=rel)
        return out

    if fmt == "7z":
        preset = max(0, min(9, compression_level))
        filters = [{"id": py7zr.FILTER_LZMA2, "preset": preset}]
        with py7zr.SevenZipFile(out, "w", filters=filters) as szf:
            for item in sorted(src.rglob("*")):
                rel = item.relative_to(src).as_posix()
                if item.is_dir():
                    continue
                szf.write(item, arcname=rel)
        return out

    raise ValueError(f"Unsupported archive format '{archive_format}'. Use '7z' or 'zip'.")


def _safe_target_path(dest_dir: Path, rel_name: str) -> Path:
    """Resolve destination path while rejecting absolute paths and '..' traversal."""
    clean = rel_name.replace("\\", "/").lstrip("/")
    parts = [p for p in clean.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError(f"Unsafe archive entry path (traversal detected): {rel_name}")
    target = dest_dir.joinpath(*parts) if parts else dest_dir
    resolved_dest = dest_dir.resolve()
    if resolved_dest != target.resolve() and resolved_dest not in target.resolve().parents:
        raise ValueError(f"Archive entry escapes destination directory: {rel_name}")
    return target


def extract_archive(
    archive_path: str | Path,
    dest_dir: str | Path,
    subpath: str | None = None,
    progress_cb: ProgressCallback | None = None,
) -> list[str]:
    """Extract a .zip, .7z, or .tar.gz archive into dest_dir and return relative installed file paths."""
    arch = Path(archive_path)
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    if not arch.is_file():
        raise FileNotFoundError(f"Payload archive not found: {arch}")

    sub_prefix = subpath.strip("/\\").replace("\\", "/") + "/" if subpath else ""
    installed_files: list[str] = []
    name_low = arch.name.lower()

    if name_low.endswith(".zip"):
        with zipfile.ZipFile(arch, "r") as zf:
            members = [m for m in zf.infolist() if not m.is_dir()]
            total = max(1, len(members))
            for idx, info in enumerate(members, start=1):
                entry_rel = info.filename.replace("\\", "/")
                if sub_prefix:
                    if not entry_rel.startswith(sub_prefix):
                        continue
                    entry_rel = entry_rel[len(sub_prefix):]
                if not entry_rel:
                    continue
                target = _safe_target_path(dest, entry_rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src_f, target.open("wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
                unix_mode = (info.external_attr >> 16) & 0o777
                if os.name != "nt" and unix_mode:
                    os.chmod(target, unix_mode)
                installed_files.append(entry_rel)
                if progress_cb:
                    progress_cb(idx, total, entry_rel)
        return installed_files

    if name_low.endswith(".7z"):
        # py7zr extractall is fast and avoids memory bloat on solid LZMA2 blocks
        with py7zr.SevenZipFile(arch, "r") as szf:
            all_names = szf.getnames()
            for entry in all_names:
                _safe_target_path(dest, entry)
            targets = all_names
            if sub_prefix:
                targets = [n for n in all_names if n.replace("\\", "/").startswith(sub_prefix)]
            if targets:
                if progress_cb:
                    progress_cb(1, max(2, len(targets)), "Extracting compressed archive...")
                szf.extractall(path=dest)
                if sub_prefix:
                    sub_root = dest / Path(sub_prefix.rstrip("/"))
                    if sub_root.is_dir():
                        for p in sorted(sub_root.rglob("*")):
                            if p.is_file():
                                rel = p.relative_to(sub_root)
                                dst = dest / rel
                                dst.parent.mkdir(parents=True, exist_ok=True)
                                shutil.move(str(p), str(dst))
                                installed_files.append(rel.as_posix())
                        shutil.rmtree(sub_root, ignore_errors=True)
                else:
                    for n in targets:
                        rel_norm = n.replace("\\", "/")
                        candidate = _safe_target_path(dest, rel_norm)
                        if candidate.is_file():
                            installed_files.append(rel_norm)
                            if os.name != "nt" and not rel_norm.endswith(".dll"):
                                # Ensure ELF / scripts remain readable; executable bit if already set or script
                                st = candidate.stat().st_mode
                                if st & stat.S_IXUSR:
                                    os.chmod(candidate, st | 0o755)
                if progress_cb:
                    progress_cb(len(targets), len(targets), "Archive extracted")
        return installed_files

    if name_low.endswith((".tar.gz", ".tgz")):
        with tarfile.open(arch, "r:gz") as tf:
            members = [m for m in tf.getmembers() if m.isfile()]
            total = max(1, len(members))
            for idx, m in enumerate(members, start=1):
                entry_rel = m.name.replace("\\", "/")
                if sub_prefix:
                    if not entry_rel.startswith(sub_prefix):
                        continue
                    entry_rel = entry_rel[len(sub_prefix):]
                if not entry_rel:
                    continue
                target = _safe_target_path(dest, entry_rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                src_f = tf.extractfile(m)
                if src_f is not None:
                    with src_f, target.open("wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f)
                if os.name != "nt" and m.mode:
                    os.chmod(target, m.mode & 0o777)
                installed_files.append(entry_rel)
                if progress_cb:
                    progress_cb(idx, total, entry_rel)
        return installed_files

    raise ValueError(f"Unsupported payload archive extension: {arch.name}")
