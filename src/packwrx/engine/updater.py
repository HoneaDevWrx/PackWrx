"""Built-in HTTPS self-update checker and installer runner for PackWrx."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packwrx import __version__
from packwrx.engine.receipt import InstallReceipt
from packwrx.engine.remote import _NoHttpsDowngradeRedirectHandler, _create_ssl_context
from packwrx.engine.security import redact_secrets

DEFAULT_DOWNLOADS_API = "https://www.honeadevwrx.com/api/downloads?product=packwrx"
_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_MAX_ASSET_BYTES = 4 * 1024 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class RemoteAsset:
    """Downloadable asset metadata returned by GET /api/downloads."""

    file_name: str
    url: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class UpdateCheckResult:
    """Result of checking for a newer PackWrx release."""

    status: str  # "up_to_date" | "update_available" | "unavailable" | "error"
    current_version: str
    latest_version: str | None = None
    asset: RemoteAsset | None = None
    release_notes_url: str | None = None
    message: str = ""
    install_kind: str = "portable"  # "packwrx" | "portable"
    install_dir: Path | None = None


def parse_version_key(raw: str | None) -> tuple[tuple[int, ...], str]:
    """Parse CalVer (YYYY.MM.DD-N) or SemVer (X.Y.Z) into comparable sort keys."""
    if not raw:
        return ((0,), "")
    clean = raw.strip().lstrip("vV")
    prerelease = ""
    # Treat alphabetic suffix (e.g. -rc.1) as prerelease; numeric suffix (-1) is CalVer build number.
    m = re.match(r"^([0-9]+(?:\.[0-9]+)*(?:-[0-9]+)?)(.*)$", clean)
    if m:
        core, tail = m.group(1), m.group(2).strip("-")
        nums = tuple(int(p) for p in re.findall(r"\d+", core))
        prerelease = tail
    else:
        nums = tuple(int(p) for p in re.findall(r"\d+", clean))
    return (nums or (0,), prerelease)


def is_newer_version(current: str, candidate: str) -> bool:
    """Return True if candidate version is strictly newer than current."""
    cur_nums, cur_pre = parse_version_key(current)
    cand_nums, cand_pre = parse_version_key(candidate)
    max_len = max(len(cur_nums), len(cand_nums))
    cur_pad = cur_nums + (0,) * (max_len - len(cur_nums))
    cand_pad = cand_nums + (0,) * (max_len - len(cand_nums))
    if cand_pad != cur_pad:
        return cand_pad > cur_pad
    if bool(cur_pre) != bool(cand_pre):
        return bool(cur_pre) and not bool(cand_pre)
    return cand_pre > cur_pre


def detect_packwrx_install(search_roots: list[Path] | None = None) -> tuple[str, Path | None, InstallReceipt | None]:
    """Detect whether the running PackWrx installation came from a PackWrx setup receipt."""
    candidates: list[Path] = []
    if search_roots:
        candidates.extend(search_roots)
    env_home = os.environ.get("PACKWRX_HOME")
    if env_home:
        candidates.append(Path(env_home))

    pkg_dir = Path(__file__).resolve().parents[3]
    candidates.extend([pkg_dir, pkg_dir.parent, pkg_dir.parent.parent, Path.cwd()])

    seen: set[Path] = set()
    for base in candidates:
        try:
            resolved = base.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        receipt = InstallReceipt.load(resolved)
        if receipt and receipt.appId == "com.honeadevwrx.packwrx":
            return ("packwrx", resolved, receipt)
    return ("portable", None, None)


def _validate_https_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise ValueError(f"Refusing non-HTTPS update URL: {redact_secrets(url)}")


def _build_https_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        _NoHttpsDowngradeRedirectHandler(),
        urllib.request.HTTPSHandler(context=_create_ssl_context(verify_tls=True)),
    )


def _parse_asset(raw: Any) -> RemoteAsset | None:
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("fileName") or "").strip()
    url = str(raw.get("url") or "").strip()
    sha = str(raw.get("sha256") or "").strip().lower()
    raw_size = raw.get("sizeBytes")
    if isinstance(raw_size, bool) or raw_size is None or (isinstance(raw_size, str) and not raw_size.strip()):
        size = 0
    else:
        try:
            size = int(raw_size)
        except (TypeError, ValueError):
            size = 0
    if not name or not url or not sha or len(sha) != 64:
        return None
    _validate_https_url(url)
    return RemoteAsset(file_name=name, url=url, size_bytes=max(0, size), sha256=sha)


def check_for_updates(
    current_version: str | None = None,
    api_url: str = DEFAULT_DOWNLOADS_API,
    platform_name: str | None = None,
    timeout_sec: float = 15.0,
) -> UpdateCheckResult:
    """Query the HoneaDevWrx downloads manifest endpoint for newer PackWrx builds."""
    install_kind, install_dir, receipt = detect_packwrx_install()
    cur_ver = current_version or (receipt.version if receipt and receipt.version else __version__)
    plat = platform_name or ("windows" if os.name == "nt" else "linux")

    try:
        _validate_https_url(api_url)
        req = urllib.request.Request(
            api_url,
            headers={"Accept": "application/json", "User-Agent": f"PackWrx/{cur_ver}"},
        )
        opener = _build_https_opener()
        with opener.open(req, timeout=timeout_sec) as resp:
            if resp.status != 200:
                return UpdateCheckResult(
                    status="error",
                    current_version=cur_ver,
                    message=f"Update server returned HTTP {resp.status}.",
                    install_kind=install_kind,
                    install_dir=install_dir,
                )
            raw = resp.read(_MAX_MANIFEST_BYTES + 1)
            if len(raw) > _MAX_MANIFEST_BYTES:
                raise ValueError(f"Update manifest exceeds {_MAX_MANIFEST_BYTES} byte limit")
            payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            return UpdateCheckResult(
                status="unavailable",
                current_version=cur_ver,
                message="Update server returned an unexpected manifest format.",
                install_kind=install_kind,
                install_dir=install_dir,
            )
        release = payload.get("release")
        if not payload or not payload.get("configured") or not isinstance(release, dict):
            return UpdateCheckResult(
                status="unavailable",
                current_version=cur_ver,
                message="No direct-download PackWrx release is currently published on the server.",
                install_kind=install_kind,
                install_dir=install_dir,
            )

        latest_ver = str(release.get("version") or "").strip()
        notes_url = release.get("releaseNotesUrl")
        raw_assets = release.get("assets")
        if raw_assets is None:
            assets = {}
        elif not isinstance(raw_assets, dict):
            return UpdateCheckResult(
                status="unavailable",
                current_version=cur_ver,
                message="Update server returned an unexpected assets format.",
                install_kind=install_kind,
                install_dir=install_dir,
            )
        else:
            assets = raw_assets
        preferred_key = "windowsInstaller" if plat == "windows" else "linuxInstaller"
        fallback_key = "windowsOnlineInstaller" if plat == "windows" else "linuxOnlineInstaller"
        selected = _parse_asset(assets.get(preferred_key)) or _parse_asset(assets.get(fallback_key))
    except urllib.error.URLError as exc:
        return UpdateCheckResult(
            status="error",
            current_version=cur_ver,
            message=f"Unable to reach update server: {redact_secrets(str(exc.reason))}",
            install_kind=install_kind,
            install_dir=install_dir,
        )
    except Exception as exc:
        return UpdateCheckResult(
            status="error",
            current_version=cur_ver,
            message=f"Failed checking for updates: {redact_secrets(str(exc))}",
            install_kind=install_kind,
            install_dir=install_dir,
        )

    if not latest_ver:
        return UpdateCheckResult(
            status="unavailable",
            current_version=cur_ver,
            message="Update manifest did not include a release version.",
            install_kind=install_kind,
            install_dir=install_dir,
        )

    if not is_newer_version(cur_ver, latest_ver):
        return UpdateCheckResult(
            status="up_to_date",
            current_version=cur_ver,
            latest_version=latest_ver,
            asset=selected,
            release_notes_url=notes_url,
            message=f"PackWrx {cur_ver} is up to date.",
            install_kind=install_kind,
            install_dir=install_dir,
        )

    return UpdateCheckResult(
        status="update_available",
        current_version=cur_ver,
        latest_version=latest_ver,
        asset=selected,
        release_notes_url=notes_url,
        message=f"PackWrx {latest_ver} is available (installed: {cur_ver}).",
        install_kind=install_kind,
        install_dir=install_dir,
    )


def download_and_verify_asset(asset: RemoteAsset, dest_dir: Path | None = None, timeout_sec: float = 120.0) -> Path:
    """Download a release asset over HTTPS and verify its SHA-256 digest."""
    _validate_https_url(asset.url)
    target_dir = dest_dir or Path(tempfile.mkdtemp(prefix="packwrx-upd-"))
    target_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(target_dir, 0o700)
        except OSError:
            pass
    safe_name = Path(asset.file_name).name
    dest_path = target_dir / safe_name
    part_path = target_dir / f"{safe_name}.part"

    req = urllib.request.Request(asset.url, headers={"User-Agent": f"PackWrx/{__version__}"})
    opener = _build_https_opener()
    digest = hashlib.sha256()
    total_bytes = 0
    try:
        with opener.open(req, timeout=timeout_sec) as resp, part_path.open("wb") as out:
            while chunk := resp.read(1024 * 64):
                total_bytes += len(chunk)
                if total_bytes > _MAX_ASSET_BYTES:
                    raise ValueError(
                        f"Downloaded asset {safe_name} exceeds maximum permitted size ({_MAX_ASSET_BYTES} bytes)"
                    )
                out.write(chunk)
                digest.update(chunk)

        if asset.size_bytes > 0 and total_bytes != asset.size_bytes:
            raise ValueError(
                f"Size mismatch for {safe_name}: expected {asset.size_bytes} bytes, got {total_bytes}"
            )

        actual_sha = digest.hexdigest().lower()
        if actual_sha != asset.sha256.lower():
            part_path.unlink(missing_ok=True)
            raise ValueError(
                f"SHA-256 verification failed for {safe_name}: expected {asset.sha256}, got {actual_sha}"
            )
        os.replace(part_path, dest_path)
    except Exception:
        part_path.unlink(missing_ok=True)
        raise

    if os.name != "nt":
        os.chmod(dest_path, 0o755)

    return dest_path


def install_update(
    current_version: str | None = None,
    api_url: str = DEFAULT_DOWNLOADS_API,
) -> tuple[bool, str]:
    """Check, download, SHA-256 verify, and apply a PackWrx installer update."""
    res = check_for_updates(current_version=current_version, api_url=api_url)
    if res.status != "update_available":
        return (res.status == "up_to_date", res.message)
    if res.asset is None:
        return (False, f"{res.message} Download from {res.release_notes_url or 'https://www.honeadevwrx.com/downloads#packwrx'}.")

    if not res.asset.file_name.lower().endswith((".exe", ".run")):
        return (
            False,
            f"Latest release ({res.latest_version}) has no self-updating installer asset yet. "
            f"Visit {res.release_notes_url or 'https://www.honeadevwrx.com/downloads#packwrx'}.",
        )

    downloaded = download_and_verify_asset(res.asset)
    try:
        args = [str(downloaded), "--silent", "--close-apps", "--no-launch", "--autoupdate"]
        if res.install_dir:
            args.extend(["--dir", str(res.install_dir)])
            try:
                from packwrx.engine.receipt import InstallReceipt

                rcpt = InstallReceipt.load(res.install_dir)
                if rcpt and rcpt.scope in ("user", "machine"):
                    args.extend(["--scope", rcpt.scope])
            except Exception:
                pass

        proc = subprocess.run(
            args,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            check=False,
        )
        if proc.returncode != 0:
            return (False, f"Installer exited with code {proc.returncode}.")
        return (True, f"Updated PackWrx cleanly to {res.latest_version}.")
    finally:
        shutil.rmtree(downloaded.parent, ignore_errors=True)
