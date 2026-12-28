"""Archive creation, SHA-256 verification, and safe extraction for PackWrx (.7z, .zip, .tar.gz)."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tarfile
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path

import py7zr

from packwrx.engine.security import make_staging_dir, safe_subpath

ProgressCallback = Callable[[int, int, str], None]

DEFAULT_MAX_ARCHIVE_FILES = 50_000
DEFAULT_MAX_ARCHIVE_BYTES = 8 * 1024 * 1024 * 1024  # 8 GiB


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
                if item.is_dir() or item.is_symlink():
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
                if item.is_dir() or item.is_symlink():
                    continue
                szf.write(item, arcname=rel)
        return out

    raise ValueError(f"Unsupported archive format '{archive_format}'. Use '7z' or 'zip'.")


def _safe_target_path(dest_dir: Path, rel_name: str) -> Path:
    """Resolve destination path while rejecting absolute paths, drive prefixes, symlinks, and traversal."""
    return safe_subpath(dest_dir, rel_name)


def _apply_extracted_permissions(target: Path, unix_mode: int | None, machine_scope: bool) -> None:
    if os.name == "nt":
        return
    if machine_scope:
        if target.name.lower().endswith(".dll"):
            os.chmod(target, 0o644)
        else:
            is_exec = bool(unix_mode and (unix_mode & stat.S_IXUSR)) or bool(target.stat().st_mode & stat.S_IXUSR)
            os.chmod(target, 0o755 if is_exec else 0o644)
    elif unix_mode:
        os.chmod(target, unix_mode & 0o777)


def _normalize_machine_dirs(dest: Path, machine_scope: bool) -> None:
    if not machine_scope or os.name == "nt":
        return
    try:
        os.chmod(dest, 0o755)
        for root, dirs, _ in os.walk(dest):
            for d in dirs:
                os.chmod(Path(root) / d, 0o755)
    except OSError:
        pass


def _ensure_no_symlink_overwrite(target: Path) -> None:
    if target.is_symlink():
        target.unlink()


def extract_archive(
    archive_path: str | Path,
    dest_dir: str | Path,
    subpath: str | None = None,
    progress_cb: ProgressCallback | None = None,
    max_files: int = DEFAULT_MAX_ARCHIVE_FILES,
    max_total_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES,
    machine_scope: bool = False,
) -> list[str]:
    """Extract a .zip, .7z, or .tar.gz archive into dest_dir with hardening checks and return relative paths."""
    arch = Path(archive_path)
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    if not arch.is_file():
        raise FileNotFoundError(f"Payload archive not found: {arch}")

    sub_prefix = subpath.strip("/\\").replace("\\", "/") + "/" if subpath else ""
    installed_files: list[str] = []
    name_low = arch.name.lower()
    total_extracted_bytes = 0

    if name_low.endswith(".zip"):
        with zipfile.ZipFile(arch, "r") as zf:
            members = [m for m in zf.infolist() if not m.is_dir()]
            if len(members) > max_files:
                raise ValueError(f"Archive contains {len(members)} files, exceeding limit {max_files}.")
            total = max(1, len(members))
            for idx, info in enumerate(members, start=1):
                # Reject symlinks inside ZIP archives
                if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    raise ValueError(f"Refusing symlink entry inside zip archive: {info.filename}")
                entry_rel = info.filename.replace("\\", "/")
                while entry_rel.startswith("./"):
                    entry_rel = entry_rel[2:]
                if sub_prefix:
                    if not entry_rel.startswith(sub_prefix):
                        continue
                    entry_rel = entry_rel[len(sub_prefix) :]
                if not entry_rel:
                    continue
                if total_extracted_bytes + max(0, info.file_size) > max_total_bytes:
                    raise ValueError("Archive exceeds maximum allowed extracted size.")
                target = _safe_target_path(dest, entry_rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                _ensure_no_symlink_overwrite(target)
                with zf.open(info, "r") as src_f, target.open("wb") as dst_f:
                    while chunk := src_f.read(256 * 1024):
                        total_extracted_bytes += len(chunk)
                        if total_extracted_bytes > max_total_bytes:
                            raise ValueError("Archive exceeded maximum extracted byte limit during streaming.")
                        dst_f.write(chunk)
                unix_mode = (info.external_attr >> 16) & 0o777
                _apply_extracted_permissions(target, unix_mode, machine_scope=machine_scope)
                installed_files.append(entry_rel)
                if progress_cb:
                    progress_cb(idx, total, entry_rel)
        _normalize_machine_dirs(dest, machine_scope)
        return installed_files

    if name_low.endswith(".7z"):
        with py7zr.SevenZipFile(arch, "r") as szf:
            file_infos = szf.list()
            non_dir_infos = [fi for fi in file_infos if not fi.is_directory]
            if len(non_dir_infos) > max_files:
                raise ValueError(f"Archive contains {len(non_dir_infos)} files, exceeding limit {max_files}.")
            for fi in file_infos:
                if getattr(fi, "is_symlink", False):
                    raise ValueError(f"Refusing symlink entry inside 7z archive: {fi.filename}")
                _safe_target_path(dest, fi.filename)
                if not fi.is_directory:
                    total_extracted_bytes += max(0, int(getattr(fi, "uncompressed", 0) or 0))
                    if total_extracted_bytes > max_total_bytes:
                        raise ValueError("7z archive uncompressed size exceeds safety limit.")

            all_names = [fi.filename for fi in non_dir_infos]
            targets = [n for n in all_names if n.replace("\\", "/").startswith(sub_prefix)] if sub_prefix else all_names
            if not targets:
                return installed_files

            if progress_cb:
                progress_cb(1, max(2, len(targets)), "Extracting compressed archive...")

            if sub_prefix:
                # Extract into isolated temp directory first so non-matching paths never leak into dest
                tmp_extract = make_staging_dir(dest.parent, prefix=".packwrx-7z-")
                try:
                    szf.extractall(path=tmp_extract)
                    sub_root = safe_subpath(tmp_extract, sub_prefix.rstrip("/"))
                    if sub_root.is_dir():
                        for p in sorted(sub_root.rglob("*")):
                            if p.is_symlink():
                                raise ValueError(f"Refusing symlink created during 7z extraction: {p}")
                            if p.is_file():
                                rel = p.relative_to(sub_root).as_posix()
                                dst = _safe_target_path(dest, rel)
                                dst.parent.mkdir(parents=True, exist_ok=True)
                                _ensure_no_symlink_overwrite(dst)
                                shutil.move(str(p), str(dst))
                                _apply_extracted_permissions(dst, None, machine_scope=machine_scope)
                                installed_files.append(rel)
                finally:
                    shutil.rmtree(tmp_extract, ignore_errors=True)
            else:
                szf.extractall(path=dest)
                for n in targets:
                    rel_norm = n.replace("\\", "/")
                    candidate = _safe_target_path(dest, rel_norm)
                    if candidate.is_symlink():
                        raise ValueError(f"Refusing symlink inside extracted archive: {rel_norm}")
                    if candidate.is_file():
                        installed_files.append(rel_norm)
                        if os.name != "nt":
                            st_mode = candidate.stat().st_mode
                            if rel_norm.lower().endswith(".dll"):
                                if machine_scope:
                                    os.chmod(candidate, 0o644)
                            elif machine_scope:
                                os.chmod(candidate, 0o755 if (st_mode & stat.S_IXUSR) else 0o644)
                            elif st_mode & stat.S_IXUSR:
                                os.chmod(candidate, st_mode | 0o755)

            _normalize_machine_dirs(dest, machine_scope)
            if progress_cb:
                progress_cb(len(targets), len(targets), "Archive extracted")
        return installed_files

    if name_low.endswith((".tar.gz", ".tgz")):
        with tarfile.open(arch, "r:gz") as tf:
            all_members = tf.getmembers()
            for m in all_members:
                if m.issym() or m.islnk():
                    raise ValueError(f"Refusing symlink/hardlink entry inside tar archive: {m.name}")
            members = [m for m in all_members if m.isfile()]
            if len(members) > max_files:
                raise ValueError(f"Archive contains {len(members)} files, exceeding limit {max_files}.")
            total = max(1, len(members))
            for idx, m in enumerate(members, start=1):
                entry_rel = m.name.replace("\\", "/")
                while entry_rel.startswith("./"):
                    entry_rel = entry_rel[2:]
                if sub_prefix:
                    if not entry_rel.startswith(sub_prefix):
                        continue
                    entry_rel = entry_rel[len(sub_prefix) :]
                if not entry_rel:
                    continue
                if total_extracted_bytes + max(0, m.size) > max_total_bytes:
                    raise ValueError("Archive exceeds maximum allowed extracted size.")
                target = _safe_target_path(dest, entry_rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                _ensure_no_symlink_overwrite(target)
                src_f = tf.extractfile(m)
                if src_f is not None:
                    with src_f, target.open("wb") as dst_f:
                        while chunk := src_f.read(256 * 1024):
                            total_extracted_bytes += len(chunk)
                            if total_extracted_bytes > max_total_bytes:
                                raise ValueError("Archive exceeded maximum extracted byte limit.")
                            dst_f.write(chunk)
                _apply_extracted_permissions(target, m.mode, machine_scope=machine_scope)
                installed_files.append(entry_rel)
                if progress_cb:
                    progress_cb(idx, total, entry_rel)
        _normalize_machine_dirs(dest, machine_scope)
        return installed_files

    raise ValueError(f"Unsupported payload archive extension: {arch.name}")
