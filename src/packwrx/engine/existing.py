"""Existing installation discovery and clean-replacement metadata for PackWrx."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from packwrx.engine.os_integration import default_install_dir
from packwrx.engine.receipt import InstallReceipt
from packwrx.engine.updater import is_newer_version
from packwrx.schema.manifest import PackWrxManifest


@dataclass(frozen=True, slots=True)
class ExistingInstallation:
    """Represents a previously installed version of an application detected on the system."""

    app_id: str
    app_name: str
    installed_version: str
    install_dir: Path
    scope: str  # "user" | "machine" | "unknown"
    receipt: InstallReceipt | None
    source: str  # "receipt" | "registry" | "linux_index" | "legacy_inno"
    relation: str  # "upgrade" | "reinstall" | "downgrade" | "unknown"
    file_count: int = 0


def _safe_app_filename(app_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", app_id)


def linux_install_index_path(app_id: str, scope: str = "user", root_prefix: Path | None = None) -> Path:
    """Return path to the per-user or system-wide Linux PackWrx installation index file."""
    fname = f"{_safe_app_filename(app_id)}.json"
    if scope == "machine":
        base = root_prefix if root_prefix is not None else Path("/")
        return base / "var" / "lib" / "packwrx" / "installed" / fname
    return Path.home() / ".local" / "share" / "packwrx" / "installed" / fname


def write_linux_install_index(receipt: InstallReceipt, root_prefix: Path | None = None) -> Path | None:
    """Persist a lightweight Linux installation pointer so future runs find custom install dirs."""
    if receipt.platform != "linux" and os.name == "nt":
        return None
    if not receipt.appId:
        return None
    index_path = linux_install_index_path(receipt.appId, receipt.scope or "user", root_prefix=root_prefix)
    try:
        index_path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt" and receipt.scope == "machine":
            for d in (index_path.parent.parent, index_path.parent):
                try:
                    os.chmod(d, 0o755)
                except OSError:
                    pass
        payload = {
            "appId": receipt.appId,
            "appName": receipt.appName,
            "version": receipt.version,
            "scope": receipt.scope or "user",
            "installDir": receipt.installDir,
            "updaterPath": receipt.updaterPath,
            "uninstallerPath": receipt.uninstallerPath,
        }
        tmp = index_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        if os.name != "nt":
            os.chmod(tmp, 0o644)
        os.replace(tmp, index_path)
        return index_path
    except OSError:
        return None


def remove_linux_install_index(app_id: str, scope: str = "user", root_prefix: Path | None = None) -> None:
    if not app_id:
        return
    p = linux_install_index_path(app_id, scope, root_prefix=root_prefix)
    try:
        p.unlink(missing_ok=True)
    except OSError:
        pass


def _compute_relation(installed_version: str | None, new_version: str) -> str:
    if not installed_version or installed_version == "unknown":
        return "unknown"
    if installed_version.strip().lstrip("vV") == new_version.strip().lstrip("vV"):
        return "reinstall"
    if is_newer_version(installed_version, new_version):
        return "upgrade"
    if is_newer_version(new_version, installed_version):
        return "downgrade"
    return "reinstall"


def _probe_windows_registry(app_id: str) -> list[tuple[Path, str, str]]:
    """Query HKCU and HKLM Uninstall keys for existing installations."""
    if os.name != "nt" or not app_id:
        return []
    import winreg

    subkey = f"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{app_id}"
    found: list[tuple[Path, str, str]] = []
    for scope, hive in (("user", winreg.HKEY_CURRENT_USER), ("machine", winreg.HKEY_LOCAL_MACHINE)):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                try:
                    loc, _ = winreg.QueryValueEx(key, "InstallLocation")
                except FileNotFoundError:
                    loc = ""
                try:
                    ver, _ = winreg.QueryValueEx(key, "DisplayVersion")
                except FileNotFoundError:
                    ver = ""
                if loc:
                    found.append((Path(str(loc)), str(ver or "unknown"), scope))
        except OSError:
            continue
    return found


def detect_existing_installations(
    manifest: PackWrxManifest,
    target_dir: Path | None = None,
    platform_name: str | None = None,
    linux_root_prefix: Path | None = None,
) -> list[ExistingInstallation]:
    """Detect existing installations via receipts, default dirs, Windows Registry, and Linux index."""
    plat = platform_name or ("windows" if os.name == "nt" else "linux")
    app_id = manifest.app.id
    new_ver = manifest.app.version

    # Tuple of (path, hint_scope, source, hint_version)
    candidates: list[tuple[Path, str, str, str]] = []

    user_default = default_install_dir(manifest, plat, scope="user")
    machine_default = default_install_dir(manifest, plat, scope="machine")

    if target_dir is not None:
        try:
            target_res = target_dir.expanduser().resolve()
            machine_res = machine_default.expanduser().resolve()
            hint_scope = "machine" if target_res == machine_res else manifest.install.scope
        except OSError:
            hint_scope = manifest.install.scope
        candidates.append((target_dir, hint_scope, "receipt", ""))

    candidates.append((user_default, "user", "receipt", ""))
    candidates.append((machine_default, "machine", "receipt", ""))

    if plat == "windows":
        for reg_dir, reg_ver, reg_scope in _probe_windows_registry(app_id):
            candidates.append((reg_dir, reg_scope, "registry", reg_ver))
    else:
        for idx_scope in ("user", "machine"):
            idx_path = linux_install_index_path(app_id, idx_scope, root_prefix=linux_root_prefix)
            if idx_path.is_file():
                try:
                    data = json.loads(idx_path.read_text(encoding="utf-8-sig"))
                    loc = data.get("installDir")
                    if loc:
                        candidates.append(
                            (Path(str(loc)), str(data.get("scope") or idx_scope), "linux_index", str(data.get("version") or ""))
                        )
                except Exception:
                    pass

    results: list[ExistingInstallation] = []
    seen_dirs: set[Path] = set()

    for cand_dir, hint_scope, source, hint_ver in candidates:
        try:
            resolved = cand_dir.expanduser().resolve()
        except OSError:
            continue
        if resolved in seen_dirs:
            continue

        if not resolved.is_dir():
            continue

        receipt = InstallReceipt.load(resolved)
        if receipt is not None:
            if receipt.appId and receipt.appId != app_id:
                continue
            seen_dirs.add(resolved)
            inst_ver = receipt.version or hint_ver or "unknown"
            results.append(
                ExistingInstallation(
                    app_id=receipt.appId or app_id,
                    app_name=receipt.appName or manifest.app.effective_display_name,
                    installed_version=inst_ver,
                    install_dir=resolved,
                    scope=receipt.scope or hint_scope or "user",
                    receipt=receipt,
                    source="receipt",
                    relation=_compute_relation(inst_ver, new_ver),
                    file_count=len(receipt.files),
                )
            )
            continue

        # Check legacy Inno uninstaller or existing directory populated with main executable / registry hit
        has_legacy_inno = any(resolved.glob("unins*.exe"))
        main_exe = resolved / manifest.payload.executable_for_platform(plat)
        if has_legacy_inno or source in ("registry", "linux_index") or main_exe.is_file():
            seen_dirs.add(resolved)
            src_label = "legacy_inno" if has_legacy_inno else source
            inst_ver = hint_ver or "unknown"
            results.append(
                ExistingInstallation(
                    app_id=app_id,
                    app_name=manifest.app.effective_display_name,
                    installed_version=inst_ver,
                    install_dir=resolved,
                    scope=hint_scope or "unknown",
                    receipt=None,
                    source=src_label,
                    relation=_compute_relation(inst_ver, new_ver),
                    file_count=0,
                )
            )

    return results


def format_existing_install_notice(existing: ExistingInstallation, new_version: str) -> str:
    """Build a clear user-facing explanation that existing packages must be removed and replaced."""
    ver_label = f"v{existing.installed_version}" if existing.installed_version != "unknown" else "an existing version"
    scope_label = "System-wide (All Users)" if existing.scope == "machine" else "Per-User"
    return (
        f"A previous installation of {existing.app_name} ({ver_label}, {scope_label}) was detected at:\n"
        f"  {existing.install_dir}\n\n"
        f"To install v{new_version} cleanly, PackWrx needs to remove the old packages, shortcuts, "
        f"and tracked files and replace them with the new version."
    )
