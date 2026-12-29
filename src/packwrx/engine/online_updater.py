"""Managed online application update checker & applier invoked by PackWrx updater/scheduler."""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from packwrx import __version__
from packwrx.engine.elevation import is_dir_writable_by_current_user
from packwrx.engine.hooks import InstallContext
from packwrx.engine.os_integration import close_running_processes, is_any_process_running
from packwrx.engine.receipt import InstallReceipt
from packwrx.engine.remote import (
    RemoteAssetSpec,
    RemoteReleaseManifest,
    RuntimeCredentials,
    create_remote_client,
    select_asset,
    select_framework_installer,
)
from packwrx.engine.security import acquire_install_lock, redact_secrets, unseal_secret_payload
from packwrx.engine.updater import is_newer_version
from packwrx.schema.manifest import PackWrxManifest

UPDATER_STATE_FILENAME = "updater-state.json"


@dataclass(frozen=True, slots=True)
class AppUpdateStatus:
    """Result of checking an installed PackWrx-managed app for online updates."""

    status: str  # "up_to_date" | "update_available" | "skipped" | "unconfigured" | "error"
    app_id: str
    app_name: str
    current_version: str
    latest_version: str | None = None
    release_notes_url: str | None = None
    asset: RemoteAssetSpec | None = None
    package_updates: dict[str, tuple[str, str]] = field(default_factory=dict)
    message: str = ""
    checked_at_utc: str = ""
    install_dir: Path | None = None
    scope: str = "user"
    current_packwrx_version: str = ""
    latest_packwrx_version: str | None = None
    framework_update_available: bool = False
    framework_asset: RemoteAssetSpec | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "appId": self.app_id,
            "appName": self.app_name,
            "currentVersion": self.current_version,
            "latestVersion": self.latest_version,
            "releaseNotesUrl": self.release_notes_url,
            "asset": asdict(self.asset) if self.asset else None,
            "packageUpdates": {
                k: {"current": v[0], "latest": v[1]} for k, v in self.package_updates.items()
            },
            "message": self.message,
            "checkedAtUtc": self.checked_at_utc,
            "installDir": str(self.install_dir) if self.install_dir else "",
            "scope": self.scope,
            "currentPackwrxVersion": self.current_packwrx_version,
            "latestPackwrxVersion": self.latest_packwrx_version,
            "frameworkUpdateAvailable": self.framework_update_available,
            "frameworkAsset": asdict(self.framework_asset) if self.framework_asset else None,
        }


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _user_state_file(install_dir: Path, app_id: str = "") -> Path:
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", app_id) or "app"
    dir_tag = hashlib.sha256(str(install_dir.resolve()).encode("utf-8")).hexdigest()[:10]
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "PackWrx" / "state"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state")) / "packwrx"
    return base / f"{safe_id}-{dir_tag}.json"


def _state_file(install_dir: Path, scope: str = "user", app_id: str = "", for_write: bool = False) -> Path:
    inst_sf = install_dir / ".packwrx" / UPDATER_STATE_FILENAME
    if scope != "machine" and is_dir_writable_by_current_user(inst_sf.parent):
        return inst_sf
    user_sf = _user_state_file(install_dir, app_id=app_id)
    if for_write or user_sf.is_file() or scope == "machine" or not inst_sf.is_file():
        return user_sf
    return inst_sf


def _resolve_scope_and_id(install_dir: Path, scope: str | None = None, app_id: str = "") -> tuple[str, str]:
    eff_scope = scope or ""
    eff_id = app_id
    if not eff_scope or not eff_id:
        receipt = InstallReceipt.load(install_dir)
        if receipt:
            eff_scope = eff_scope or receipt.scope or "user"
            eff_id = eff_id or receipt.appId or ""
        if not eff_id:
            mp = install_dir / ".packwrx" / "manifest.json"
            if mp.is_file():
                try:
                    m = PackWrxManifest.from_file(mp)
                    eff_scope = eff_scope or m.install.scope
                    eff_id = eff_id or m.app.id
                except Exception:
                    pass
    return (eff_scope or "user"), eff_id


def load_updater_state(install_dir: Path, scope: str | None = None, app_id: str = "") -> dict[str, Any]:
    eff_scope, eff_id = _resolve_scope_and_id(install_dir, scope=scope, app_id=app_id)
    candidates = [_state_file(install_dir, scope=eff_scope, app_id=eff_id, for_write=False)]
    inst_sf = install_dir / ".packwrx" / UPDATER_STATE_FILENAME
    if inst_sf not in candidates:
        candidates.append(inst_sf)
    for sf in candidates:
        if sf.is_file():
            try:
                data = json.loads(sf.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    return data
            except Exception:
                continue
    return {}


def save_updater_state(install_dir: Path, state: dict[str, Any], scope: str | None = None, app_id: str = "") -> None:
    import uuid

    eff_scope, eff_id = _resolve_scope_and_id(install_dir, scope=scope, app_id=app_id)
    sf = _state_file(install_dir, scope=eff_scope, app_id=eff_id, for_write=True)

    def _write_atomic(target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f"{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, target)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    # Atomic UUID temp file + os.replace avoids deadlocking inside acquire_install_lock()
    # (called by apply_installed_app_update) and never fails on admin-owned ProgramData locks.
    try:
        _write_atomic(sf)
    except OSError:
        fallback = _user_state_file(install_dir, app_id=eff_id)
        if fallback != sf:
            try:
                _write_atomic(fallback)
            except OSError:
                pass


def skip_version(install_dir: Path, version: str) -> None:
    """Persist a user-skipped update version so scheduled prompts do not nag for that version."""
    eff_scope, eff_id = _resolve_scope_and_id(install_dir)
    state = load_updater_state(install_dir, scope=eff_scope, app_id=eff_id)
    state["skippedVersion"] = version.strip().lstrip("vV")
    save_updater_state(install_dir, state, scope=eff_scope, app_id=eff_id)


def load_installed_credentials(
    install_dir: Path,
    manifest: PackWrxManifest,
    scope: str = "user",
) -> RuntimeCredentials | None:
    """Load and unseal DPAPI / POSIX-keyfile protected online credentials for an installed app."""
    cred_file = install_dir / ".packwrx" / "credentials.dat"
    if not cred_file.is_file():
        return None
    raw_dict = unseal_secret_payload(cred_file.read_bytes(), scope=scope, app_id=manifest.app.id)
    return RuntimeCredentials.from_dict(raw_dict)


def _compute_package_updates(
    manifest: PackWrxManifest,
    receipt: InstallReceipt | None,
    remote: RemoteReleaseManifest,
) -> dict[str, tuple[str, str]]:
    if not receipt or not remote.packages:
        return {}
    updates: dict[str, tuple[str, str]] = {}
    selected = set(receipt.selectedComponents or [])
    for comp in manifest.packages:
        if not comp.required and comp.id not in selected:
            continue
        rem_pkg = remote.packages.get(comp.id)
        if rem_pkg is None:
            continue
        cur_pkg_ver = receipt.packageVersions.get(comp.id) or comp.version or receipt.version
        if is_newer_version(cur_pkg_ver, rem_pkg.version):
            updates[comp.id] = (cur_pkg_ver, rem_pkg.version)
    return updates


def check_installed_app_update(
    install_dir: str | Path,
    ignore_skipped: bool = False,
    platform_name: str | None = None,
) -> AppUpdateStatus:
    """Check an installed PackWrx application against its configured remote source."""
    inst_dir = Path(install_dir).resolve()
    manifest_path = inst_dir / ".packwrx" / "manifest.json"
    if not manifest_path.is_file():
        return AppUpdateStatus(
            status="error",
            app_id="",
            app_name="Unknown Application",
            current_version="0.0.0",
            message=f"PackWrx metadata not found at {manifest_path}",
            checked_at_utc=_utc_now(),
            install_dir=inst_dir,
        )

    manifest = PackWrxManifest.from_file(manifest_path)
    receipt = InstallReceipt.load(inst_dir)
    scope = receipt.scope if receipt else manifest.install.scope
    cur_ver = receipt.version if receipt and receipt.version else manifest.app.version
    plat = platform_name or (receipt.platform if receipt and receipt.platform else ("windows" if os.name == "nt" else "linux"))
    now_utc = _utc_now()

    if not manifest.online.enabled:
        return AppUpdateStatus(
            status="unconfigured",
            app_id=manifest.app.id,
            app_name=manifest.app.effective_display_name,
            current_version=cur_ver,
            message="This installation was not configured with an online update source.",
            checked_at_utc=now_utc,
            install_dir=inst_dir,
            scope=scope,
        )

    creds: RuntimeCredentials | None = None
    try:
        creds = load_installed_credentials(inst_dir, manifest, scope=scope)
    except Exception as exc:
        state = load_updater_state(inst_dir)
        state.update({"lastCheckedUtc": now_utc, "lastStatus": "error", "lastError": str(exc)})
        save_updater_state(inst_dir, state)
        return AppUpdateStatus(
            status="error",
            app_id=manifest.app.id,
            app_name=manifest.app.effective_display_name,
            current_version=cur_ver,
            message=f"Could not decrypt stored credentials: {exc}",
            checked_at_utc=now_utc,
            install_dir=inst_dir,
            scope=scope,
        )

    secrets_list = [*manifest.online.auth.secret_values(), *(creds.secret_values() if creds else [])]
    try:
        client = create_remote_client(manifest.online, creds)
        remote = client.fetch_manifest(plat)
    except Exception as exc:
        err_msg = redact_secrets(str(exc), secrets_list)
        state = load_updater_state(inst_dir)
        state.update({"lastCheckedUtc": now_utc, "lastStatus": "error", "lastError": err_msg})
        save_updater_state(inst_dir, state)
        return AppUpdateStatus(
            status="error",
            app_id=manifest.app.id,
            app_name=manifest.app.effective_display_name,
            current_version=cur_ver,
            message=f"Update check failed: {err_msg}",
            checked_at_utc=now_utc,
            install_dir=inst_dir,
            scope=scope,
        )

    asset = select_asset(remote, manifest.online.asset_preference)
    pkg_updates = _compute_package_updates(manifest, receipt, remote)
    app_newer = is_newer_version(cur_ver, remote.version)
    cur_fw_ver = receipt.packwrxVersion if receipt and receipt.packwrxVersion else __version__
    fw_asset = select_framework_installer(remote)
    fw_newer = bool(
        remote.packwrx_version
        and fw_asset is not None
        and is_newer_version(cur_fw_ver, remote.packwrx_version)
    )

    state = load_updater_state(inst_dir)
    skipped_ver = str(state.get("skippedVersion") or "").strip().lstrip("vV")

    if asset is None and not pkg_updates and not fw_newer:
        state.update(
            {
                "lastCheckedUtc": now_utc,
                "latestKnownVersion": remote.version,
                "lastStatus": "up_to_date",
                "lastError": "",
            }
        )
        save_updater_state(inst_dir, state)
        return AppUpdateStatus(
            status="up_to_date",
            app_id=manifest.app.id,
            app_name=manifest.app.effective_display_name,
            current_version=cur_ver,
            latest_version=remote.version,
            release_notes_url=remote.release_notes_url,
            asset=None,
            package_updates={},
            message=f"No release package published yet for platform '{plat}'.",
            checked_at_utc=now_utc,
            install_dir=inst_dir,
            scope=scope,
            current_packwrx_version=cur_fw_ver,
            latest_packwrx_version=remote.packwrx_version,
            framework_update_available=False,
            framework_asset=fw_asset,
        )

    if not app_newer and not pkg_updates and not fw_newer:
        state.update(
            {
                "lastCheckedUtc": now_utc,
                "latestKnownVersion": remote.version,
                "lastStatus": "up_to_date",
                "lastError": "",
            }
        )
        save_updater_state(inst_dir, state)
        return AppUpdateStatus(
            status="up_to_date",
            app_id=manifest.app.id,
            app_name=manifest.app.effective_display_name,
            current_version=cur_ver,
            latest_version=remote.version,
            release_notes_url=remote.release_notes_url,
            asset=asset,
            package_updates={},
            message=f"{manifest.app.effective_display_name} v{cur_ver} is up to date.",
            checked_at_utc=now_utc,
            install_dir=inst_dir,
            scope=scope,
            current_packwrx_version=cur_fw_ver,
            latest_packwrx_version=remote.packwrx_version,
            framework_update_available=False,
            framework_asset=fw_asset,
        )

    if not ignore_skipped and skipped_ver and skipped_ver == remote.version.strip().lstrip("vV") and not fw_newer:
        state.update(
            {
                "lastCheckedUtc": now_utc,
                "latestKnownVersion": remote.version,
                "lastStatus": "skipped",
                "lastError": "",
            }
        )
        save_updater_state(inst_dir, state)
        return AppUpdateStatus(
            status="skipped",
            app_id=manifest.app.id,
            app_name=manifest.app.effective_display_name,
            current_version=cur_ver,
            latest_version=remote.version,
            release_notes_url=remote.release_notes_url,
            asset=asset,
            package_updates=pkg_updates,
            message=f"Update v{remote.version} was skipped by user.",
            checked_at_utc=now_utc,
            install_dir=inst_dir,
            scope=scope,
            current_packwrx_version=cur_fw_ver,
            latest_packwrx_version=remote.packwrx_version,
            framework_update_available=fw_newer,
            framework_asset=fw_asset,
        )

    state.update(
        {
            "lastCheckedUtc": now_utc,
            "latestKnownVersion": remote.version,
            "lastStatus": "update_available",
            "lastError": "",
        }
    )
    save_updater_state(inst_dir, state)
    if fw_newer and not app_newer and not pkg_updates:
        msg = (
            f"PackWrx Maintenance Tool v{remote.packwrx_version} is available "
            f"(installed: v{cur_fw_ver})."
        )
    elif fw_newer:
        msg = (
            f"PackWrx Maintenance Tool v{remote.packwrx_version} (installed: v{cur_fw_ver}) and "
            f"{manifest.app.effective_display_name} v{remote.version} (installed: v{cur_ver}) are available."
        )
    else:
        msg = f"{manifest.app.effective_display_name} v{remote.version} is available (installed: v{cur_ver})."
    return AppUpdateStatus(
        status="update_available",
        app_id=manifest.app.id,
        app_name=manifest.app.effective_display_name,
        current_version=cur_ver,
        latest_version=remote.version,
        release_notes_url=remote.release_notes_url,
        asset=asset,
        package_updates=pkg_updates,
        message=msg,
        checked_at_utc=now_utc,
        install_dir=inst_dir,
        scope=scope,
        current_packwrx_version=cur_fw_ver,
        latest_packwrx_version=remote.packwrx_version,
        framework_update_available=fw_newer,
        framework_asset=fw_asset,
    )


def apply_framework_update(
    install_dir: str | Path,
    status: AppUpdateStatus | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Download, verify, and apply only the PackWrx installer/maintenance framework update."""
    inst_dir = Path(install_dir).resolve()
    manifest_path = inst_dir / ".packwrx" / "manifest.json"
    if not manifest_path.is_file():
        return False, f"PackWrx metadata not found at {manifest_path}"

    manifest = PackWrxManifest.from_file(manifest_path)
    receipt = InstallReceipt.load(inst_dir)
    scope = receipt.scope if receipt else manifest.install.scope
    plat = receipt.platform if receipt and receipt.platform else ("windows" if os.name == "nt" else "linux")

    temp_dl_dir = Path(tempfile.mkdtemp(prefix="packwrx-fw-upd-"))
    if os.name != "nt":
        os.chmod(temp_dl_dir, 0o700)

    delegated_installer: Path | None = None
    target_fw_ver: str | None = None

    try:
        with acquire_install_lock(manifest.app.id, scope=scope):
            cur_status = status or check_installed_app_update(inst_dir, ignore_skipped=True, platform_name=plat)
            if not cur_status.framework_update_available or cur_status.framework_asset is None:
                return True, f"PackWrx Maintenance Tool v{cur_status.current_packwrx_version or __version__} is already up to date."

            creds = load_installed_credentials(inst_dir, manifest, scope=scope)
            client = create_remote_client(manifest.online, creds)

            def _dl_progress(rec: int, tot: int, name: str) -> None:
                if progress_cb and tot > 0:
                    progress_cb(min(55, int((rec / tot) * 55)), f"Downloading {name}...")

            fw_asset = cur_status.framework_asset
            if progress_cb:
                progress_cb(5, f"Downloading {fw_asset.file_name}...")
            if log_cb:
                log_cb(f"Downloading PackWrx framework update from {fw_asset.file_name}...")
            downloaded = client.download_file(
                location=fw_asset.location,
                dest_dir=temp_dl_dir,
                file_name=fw_asset.file_name,
                expected_sha256=fw_asset.sha256,
                expected_size=fw_asset.size_bytes,
                progress_cb=_dl_progress,
            )
            if os.name != "nt":
                os.chmod(downloaded, 0o755)
            delegated_installer = downloaded
            target_fw_ver = cur_status.latest_packwrx_version

        # Run outside acquire_install_lock to prevent child self-deadlock
        if delegated_installer is not None:
            cmd = [
                str(delegated_installer),
                "--update-framework-only",
                "--silent",
                "--dir",
                str(inst_dir),
            ]
            if progress_cb:
                progress_cb(70, "Updating PackWrx Maintenance Tool...")
            if log_cb:
                log_cb("Applying verified PackWrx framework update...")
            proc = subprocess.run(
                cmd,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                check=False,
            )
            if proc.returncode != 0:
                err_msg = f"Framework updater exited with code {proc.returncode}."
                state = load_updater_state(inst_dir)
                state.update({"lastStatus": "error", "lastError": err_msg})
                save_updater_state(inst_dir, state)
                return False, err_msg
            ok_msg = f"Updated PackWrx Maintenance Tool to v{target_fw_ver}."
            if progress_cb:
                progress_cb(100, ok_msg)
            return True, ok_msg
        return False, "Unexpected framework updater state."
    except Exception as exc:
        err_msg = redact_secrets(str(exc), list(manifest.online.auth.secret_values()))
        state = load_updater_state(inst_dir)
        state.update({"lastStatus": "error", "lastError": err_msg})
        save_updater_state(inst_dir, state)
        return False, f"Framework update failed: {err_msg}"
    finally:
        shutil.rmtree(temp_dl_dir, ignore_errors=True)


def apply_installed_app_update(
    install_dir: str | Path,
    status: AppUpdateStatus | None = None,
    scheduled: bool = False,
    progress_cb: Callable[[int, str], None] | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Download, SHA-256 verify, and cleanly apply an online update to an installed app."""
    inst_dir = Path(install_dir).resolve()
    manifest_path = inst_dir / ".packwrx" / "manifest.json"
    if not manifest_path.is_file():
        return False, f"PackWrx metadata not found at {manifest_path}"

    manifest = PackWrxManifest.from_file(manifest_path)
    receipt = InstallReceipt.load(inst_dir)
    scope = receipt.scope if receipt else manifest.install.scope
    plat = receipt.platform if receipt and receipt.platform else ("windows" if os.name == "nt" else "linux")

    temp_dl_dir = Path(tempfile.mkdtemp(prefix="packwrx-app-upd-"))
    if os.name != "nt":
        os.chmod(temp_dl_dir, 0o700)

    delegated_installer: Path | None = None
    delegated_was_running = False
    delegated_version: str | None = None
    delegated_framework_only = False

    try:
        with acquire_install_lock(manifest.app.id, scope=scope):
            cur_status = status or check_installed_app_update(inst_dir, ignore_skipped=not scheduled, platform_name=plat)
            if cur_status.status != "update_available":
                return (cur_status.status in ("up_to_date", "skipped"), cur_status.message)

            cur_ver = receipt.version if receipt and receipt.version else manifest.app.version
            app_or_pkg_newer = bool(
                (cur_status.latest_version and is_newer_version(cur_ver, cur_status.latest_version))
                or cur_status.package_updates
            )
            use_framework_installer = bool(
                cur_status.framework_update_available and cur_status.framework_asset is not None
            )

            was_running = is_any_process_running(manifest.payload.close_processes, install_dir=inst_dir)
            if (
                not (use_framework_installer and not app_or_pkg_newer)
                and scheduled
                and manifest.online.auto_update.defer_if_running
                and was_running
            ):
                return True, "deferred_running"

            if use_framework_installer and cur_status.framework_asset is not None:
                creds = load_installed_credentials(inst_dir, manifest, scope=scope)
                client = create_remote_client(manifest.online, creds)

                def _fw_dl_progress(rec: int, tot: int, name: str) -> None:
                    if progress_cb and tot > 0:
                        pct = min(45, int((rec / tot) * 45))
                        progress_cb(pct, f"Downloading {name}...")

                fw_asset = cur_status.framework_asset
                if progress_cb:
                    progress_cb(5, f"Downloading {fw_asset.file_name}...")
                downloaded = client.download_file(
                    location=fw_asset.location,
                    dest_dir=temp_dl_dir,
                    file_name=fw_asset.file_name,
                    expected_sha256=fw_asset.sha256,
                    expected_size=fw_asset.size_bytes,
                    progress_cb=_fw_dl_progress,
                )
                if os.name != "nt":
                    os.chmod(downloaded, 0o755)
                delegated_installer = downloaded
                delegated_was_running = was_running
                delegated_version = (
                    cur_status.latest_version if app_or_pkg_newer else cur_status.latest_packwrx_version
                )
                delegated_framework_only = not app_or_pkg_newer
            else:
                if cur_status.asset is None:
                    return False, f"No downloadable update package found for platform '{plat}'."

                creds = load_installed_credentials(inst_dir, manifest, scope=scope)
                client = create_remote_client(manifest.online, creds)

                def _dl_progress(rec: int, tot: int, name: str) -> None:
                    if progress_cb and tot > 0:
                        pct = min(45, int((rec / tot) * 45))
                        progress_cb(pct, f"Downloading {name}...")

                if progress_cb:
                    progress_cb(5, f"Downloading {cur_status.asset.file_name}...")
                downloaded = client.download_file(
                    location=cur_status.asset.location,
                    dest_dir=temp_dl_dir,
                    file_name=cur_status.asset.file_name,
                    expected_sha256=cur_status.asset.sha256,
                    expected_size=cur_status.asset.size_bytes,
                    progress_cb=_dl_progress,
                )

                low_name = downloaded.name.lower()
                if cur_status.asset.kind == "installer" or low_name.endswith((".exe", ".run")):
                    if os.name != "nt":
                        os.chmod(downloaded, 0o755)
                    delegated_installer = downloaded
                    delegated_was_running = was_running
                    delegated_version = cur_status.latest_version
                else:
                    # Direct payload archive replacement via InstallEngine (plus any selected remote component updates)
                    from packwrx.engine.installer import InstallEngine

                    temp_bundle = temp_dl_dir / "bundle"
                    shutil.copytree(inst_dir / ".packwrx", temp_bundle, dirs_exist_ok=True)
                    uninst_stage = temp_bundle / "uninstaller"
                    uninst_stage.mkdir(parents=True, exist_ok=True)
                    for bin_cand in (
                        receipt.uninstallerPath if receipt else "",
                        receipt.updaterPath if receipt else "",
                    ):
                        if bin_cand:
                            bp = Path(bin_cand)
                            if bp.is_file():
                                shutil.copy2(bp, uninst_stage / bp.name)

                    selected = (
                        set(receipt.selectedComponents)
                        if receipt is not None
                        else {c.id for c in manifest.packages if c.required or c.default_selected}
                    )
                    comp_downloads: dict[str, tuple[Path, str | None, str | None, str]] = {}
                    if manifest.packages and selected:
                        try:
                            remote_rel = client.fetch_manifest(plat)
                            if (
                                cur_status.latest_version
                                and remote_rel.version.strip().lstrip("vV")
                                != cur_status.latest_version.strip().lstrip("vV")
                            ):
                                raise RuntimeError(
                                    f"Remote manifest version changed mid-update "
                                    f"({cur_status.latest_version} -> {remote_rel.version}); retry update."
                                )
                            for comp in manifest.packages:
                                if not comp.required and comp.id not in selected:
                                    continue
                                rem_pkg = remote_rel.packages.get(comp.id)
                                if rem_pkg is not None:
                                    comp_dl = client.download_file(
                                        location=rem_pkg.asset.location,
                                        dest_dir=temp_dl_dir,
                                        file_name=rem_pkg.asset.file_name,
                                        expected_sha256=rem_pkg.asset.sha256,
                                        expected_size=rem_pkg.asset.size_bytes,
                                    )
                                    comp_downloads[comp.id] = (comp_dl, comp.subpath, rem_pkg.asset.sha256, rem_pkg.version)
                                elif comp.remote_path:
                                    comp_dl = client.download_file(
                                        location=comp.remote_path,
                                        dest_dir=temp_dl_dir,
                                        file_name=Path(comp.remote_path).name,
                                        expected_sha256=comp.sha256 or "",
                                    )
                                    comp_downloads[comp.id] = (
                                        comp_dl,
                                        comp.subpath,
                                        comp.sha256,
                                        comp.version or (cur_status.latest_version or manifest.app.version),
                                    )
                                else:
                                    if comp.required:
                                        continue
                                    raise FileNotFoundError(
                                        f"Selected component '{comp.id}' is missing from remote manifest and has no remote_path."
                                    )
                        except Exception as exc:
                            secrets = [
                                *manifest.online.auth.secret_values(),
                                *(creds.secret_values() if creds is not None else []),
                            ]
                            safe_err = redact_secrets(str(exc), secrets)
                            if log_cb:
                                log_cb(f"Component update download failed (existing install preserved): {safe_err}")
                            return False, f"Component update download failed: {safe_err}"

                    updated_manifest = manifest.model_copy(deep=True)
                    if cur_status.latest_version:
                        updated_manifest.app.version = cur_status.latest_version
                    updated_manifest.payload.sha256 = None

                    add_to_path = bool(receipt and receipt.pathEntries)
                    desktop_sc = bool(receipt and any(Path(s).parent.name.lower() == "desktop" for s in receipt.shortcuts))

                    ctx = InstallContext(
                        manifest=updated_manifest,
                        bundle_dir=temp_bundle,
                        install_dir=inst_dir,
                        selected_components=selected,
                        is_silent=True,
                        is_autoupdate=True,
                        add_to_path=add_to_path,
                        create_desktop_shortcut=desktop_sc,
                        platform=plat,
                        scope=scope,
                        enable_auto_update=bool(receipt.autoUpdateEnabled if receipt else manifest.online.auto_update.enabled),
                        replace_existing_confirmed=True,
                        remote_credentials=creds,
                        persist_remote_credentials=True,
                        pre_downloaded_payload=downloaded,
                        pre_downloaded_components=comp_downloads,
                        log_callback=log_cb,
                        progress_callback=lambda pct, msg: progress_cb(45 + int(pct * 0.55), msg) if progress_cb else None,
                    )
                    engine = InstallEngine(updated_manifest, temp_bundle)
                    should_launch = bool(was_running and manifest.online.auto_update.relaunch_if_was_running)
                    engine.run_install(ctx, launch_after=should_launch, lock_held=True)
                    return True, f"Updated {manifest.app.effective_display_name} to v{cur_status.latest_version}."

        # Run delegated installer OUTSIDE acquire_install_lock to prevent child self-deadlock
        if delegated_installer is not None:
            if delegated_framework_only:
                cmd = [
                    str(delegated_installer),
                    "--update-framework-only",
                    "--silent",
                    "--dir",
                    str(inst_dir),
                ]
                if progress_cb:
                    progress_cb(65, "Updating PackWrx Maintenance Tool...")
                proc = subprocess.run(
                    cmd,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    check=False,
                )
                if proc.returncode != 0:
                    return False, f"Framework updater exited with code {proc.returncode}."
                return True, f"Updated PackWrx Maintenance Tool to v{delegated_version}."

            if delegated_was_running:
                close_running_processes(manifest.payload.close_processes, install_dir=inst_dir, log_cb=log_cb)
            cmd = [
                str(delegated_installer),
                "--silent",
                "--close-apps",
                "--autoupdate",
                "--replace-existing",
                "--dir",
                str(inst_dir),
                "--scope",
                scope,
            ]
            if not (delegated_was_running and manifest.online.auto_update.relaunch_if_was_running):
                cmd.append("--no-launch")
            if receipt is not None:
                cmd.append("--add-to-path" if receipt.pathEntries else "--no-add-to-path")
                has_desktop_sc = any(Path(s).parent.name.lower() == "desktop" for s in receipt.shortcuts)
                cmd.append("--desktop-shortcut" if has_desktop_sc else "--no-desktop-shortcut")
                cmd.append("--auto-update" if receipt.autoUpdateEnabled else "--no-auto-update")
                if receipt.selectedComponents:
                    cmd.extend(["--components", ",".join(receipt.selectedComponents)])
                else:
                    cmd.extend(["--components", ""])
            if progress_cb:
                progress_cb(60, "Running verified installer update...")
            proc = subprocess.run(
                cmd,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                check=False,
            )
            if proc.returncode != 0:
                return False, f"Update installer exited with code {proc.returncode}."
            return True, f"Updated {manifest.app.effective_display_name} to v{delegated_version}."
        return False, "Unexpected updater state."
    finally:
        shutil.rmtree(temp_dl_dir, ignore_errors=True)
