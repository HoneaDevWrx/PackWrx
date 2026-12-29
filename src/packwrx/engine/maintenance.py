"""Component inspection, planning, and atomic modification engine for PackWrx Maintenance Tool."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packwrx.engine.archive import extract_archive, verify_sha256
from packwrx.engine.elevation import is_dir_writable_by_current_user
from packwrx.engine.existing import ExistingInstallation, write_linux_install_index
from packwrx.engine.hooks import InstallContext, load_hooks
from packwrx.engine.installer import (
    InstallEngine,
    _cleanup_superseded_os_artifacts,
    _move_with_retry,
    _normalize_linux_machine_metadata,
    _normalize_windows_install_acls,
)
from packwrx.engine.online_updater import load_installed_credentials
from packwrx.engine.os_integration import close_running_processes
from packwrx.engine.receipt import InstallReceipt
from packwrx.engine.remote import (
    RemoteReleaseManifest,
    RuntimeCredentials,
    create_remote_client,
    select_asset,
)
from packwrx.engine.security import (
    acquire_install_lock,
    make_staging_dir,
    redact_secrets,
    resolve_bundle_file,
    safe_subpath,
)
from packwrx.schema.manifest import PackWrxManifest

MAINTENANCE_STATE_FILENAME = "maintenance-state.json"


@dataclass(frozen=True, slots=True)
class ComponentState:
    """Resolved installation status for a single manifest package component."""

    id: str
    name: str
    description: str
    required: bool
    default_selected: bool
    installed: bool
    version: str
    size_mb: float | None


@dataclass(frozen=True, slots=True)
class ComponentChangePlan:
    """Computed diff between currently installed components and target selection."""

    installed_ids: set[str]
    target_ids: set[str]
    to_add: list[str]
    to_remove: list[str]
    unchanged: list[str]
    has_changes: bool
    requires_online: bool
    requires_full_reconcile: bool


def _user_maintenance_state_file(install_dir: Path, app_id: str = "") -> Path:
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", app_id) or "app"
    dir_tag = hashlib.sha256(str(install_dir.resolve()).encode("utf-8")).hexdigest()[:10]
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "PackWrx" / "state"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state")) / "packwrx"
    return base / f"{safe_id}-{dir_tag}-maintenance.json"


def _resolve_scope_and_id(install_dir: Path) -> tuple[str, str]:
    scope = "user"
    app_id = ""
    receipt = InstallReceipt.load(install_dir)
    if receipt:
        scope = receipt.scope or "user"
        app_id = receipt.appId or ""
    if not app_id:
        mp = install_dir / ".packwrx" / "manifest.json"
        if mp.is_file():
            try:
                m = PackWrxManifest.from_file(mp)
                scope = receipt.scope if receipt else m.install.scope
                app_id = m.app.id
            except Exception:
                pass
    return scope, app_id


def load_maintenance_state(install_dir: str | Path) -> dict[str, Any]:
    """Load persisted maintenance status from install metadata or per-user fallback state."""
    inst_dir = Path(install_dir)
    _scope, app_id = _resolve_scope_and_id(inst_dir)
    candidates = [
        inst_dir / ".packwrx" / MAINTENANCE_STATE_FILENAME,
        _user_maintenance_state_file(inst_dir, app_id=app_id),
    ]
    for path in candidates:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                continue
    return {}


def save_maintenance_state(install_dir: str | Path, state: dict[str, Any]) -> None:
    """Atomically save maintenance status so elevated runs can report detailed errors to parent UI."""
    inst_dir = Path(install_dir)
    _scope, app_id = _resolve_scope_and_id(inst_dir)
    inst_sf = inst_dir / ".packwrx" / MAINTENANCE_STATE_FILENAME
    targets = [inst_sf] if is_dir_writable_by_current_user(inst_sf.parent) else []
    user_sf = _user_maintenance_state_file(inst_dir, app_id=app_id)
    if not targets:
        targets.append(user_sf)
    payload = json.dumps(state, indent=2) + "\n"
    for target in targets:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f"{target.name}.tmp")
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, target)
            if os.name != "nt":
                try:
                    os.chmod(target, 0o644)
                except OSError:
                    pass
        except OSError:
            continue


def _effective_installed_ids(manifest: PackWrxManifest, receipt: InstallReceipt | None) -> set[str]:
    req_ids = {c.id for c in manifest.packages if c.required}
    if receipt and receipt.selectedComponents:
        valid_ids = {c.id for c in manifest.packages}
        return req_ids | {cid for cid in receipt.selectedComponents if cid in valid_ids}
    return req_ids | {c.id for c in manifest.packages if c.default_selected}


def get_installed_components(
    manifest: PackWrxManifest,
    receipt: InstallReceipt | None,
) -> list[ComponentState]:
    """Return ordered component descriptors paired with installed status and version."""
    installed_ids = _effective_installed_ids(manifest, receipt)
    base_ver = receipt.version if receipt and receipt.version else manifest.app.version
    pkg_vers = receipt.packageVersions if receipt else {}
    return [
        ComponentState(
            id=comp.id,
            name=comp.name,
            description=comp.description,
            required=comp.required,
            default_selected=comp.default_selected,
            installed=comp.id in installed_ids,
            version=pkg_vers.get(comp.id) or comp.version or base_ver,
            size_mb=comp.size_mb,
        )
        for comp in manifest.packages
    ]


def plan_component_changes(
    manifest: PackWrxManifest,
    receipt: InstallReceipt | None,
    target_ids: Iterable[str],
) -> ComponentChangePlan:
    """Validate target component IDs and compute add/remove/reconcile requirements."""
    id_map = {c.id.lower(): c.id for c in manifest.packages}
    req_ids = {c.id for c in manifest.packages if c.required}
    final_target = set(req_ids)
    unknown: list[str] = []
    for raw in target_ids:
        cid = str(raw).strip()
        if not cid:
            continue
        canonical = id_map.get(cid.lower())
        if canonical is None:
            unknown.append(cid)
        else:
            final_target.add(canonical)
    if unknown:
        valid_list = ", ".join(c.id for c in manifest.packages)
        raise ValueError(f"Unknown component id(s): {', '.join(sorted(set(unknown)))}. Valid IDs: {valid_list}")

    installed_ids = _effective_installed_ids(manifest, receipt)
    to_add = [c.id for c in manifest.packages if c.id in final_target and c.id not in installed_ids]
    to_remove = [c.id for c in manifest.packages if c.id in installed_ids and c.id not in final_target]
    unchanged = [c.id for c in manifest.packages if c.id in installed_ids and c.id in final_target]

    can_incremental_remove = all(
        receipt is not None and cid in receipt.componentFiles for cid in to_remove
    )
    requires_full_reconcile = bool(to_remove) and not can_incremental_remove
    all_adds_bundled = all(
        (comp.archive_path and resolve_bundle_file(Path(receipt.installDir) / ".packwrx", comp.archive_path) is not None)
        for comp in manifest.packages
        if comp.id in to_add
    ) if receipt is not None else False
    requires_online = (bool(to_add) and not all_adds_bundled) or requires_full_reconcile

    return ComponentChangePlan(
        installed_ids=installed_ids,
        target_ids=final_target,
        to_add=to_add,
        to_remove=to_remove,
        unchanged=unchanged,
        has_changes=bool(to_add or to_remove),
        requires_online=requires_online,
        requires_full_reconcile=requires_full_reconcile,
    )


def _copy_if_exists(src: Path, dst: Path) -> None:
    if src.is_file():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def _prune_empty_dirs(root: Path) -> None:
    if not root.is_dir():
        return
    for sub in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if sub.is_dir() and sub.name != ".packwrx":
            try:
                if not any(sub.iterdir()):
                    sub.rmdir()
            except OSError:
                pass


def _restore_incremental_backup(backup_dir: Path, install_dir: Path, created_rels: Iterable[str]) -> None:
    for rel in created_rels:
        try:
            target = safe_subpath(install_dir, rel)
            backup_fp = safe_subpath(backup_dir, rel)
            if not backup_fp.is_file() and target.is_file():
                target.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
    for item in backup_dir.rglob("*"):
        if item.is_file():
            rel = item.relative_to(backup_dir).as_posix()
            try:
                dst = safe_subpath(install_dir, rel)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, dst)
            except (OSError, ValueError):
                pass


def _format_summary(to_add: list[str], to_remove: list[str]) -> str:
    parts: list[str] = []
    if to_add:
        parts.append(f"added: {', '.join(to_add)}")
    if to_remove:
        parts.append(f"removed: {', '.join(to_remove)}")
    return f"Components updated ({'; '.join(parts)})." if parts else "No component changes needed."


def _run_delegated_installer(
    delegated_exe: Path,
    install_dir: Path,
    scope: str,
    target_ids: set[str],
    receipt: InstallReceipt | None,
) -> tuple[bool, str]:
    cmd = [
        str(delegated_exe),
        "--silent",
        "--close-apps",
        "--replace-existing",
        "--no-launch",
        "--dir",
        str(install_dir),
        "--scope",
        scope,
        "--components",
        ",".join(sorted(target_ids)) or "none",
    ]
    if receipt is not None:
        cmd.append("--add-to-path" if receipt.pathEntries else "--no-add-to-path")
        has_dt = any(Path(s).parent.name.lower() == "desktop" for s in receipt.shortcuts)
        cmd.append("--desktop-shortcut" if has_dt else "--no-desktop-shortcut")
        cmd.append("--auto-update" if receipt.autoUpdateEnabled else "--no-auto-update")
    proc = subprocess.run(
        cmd,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        check=False,
    )
    if proc.returncode != 0:
        return False, f"Component installer exited with code {proc.returncode}."
    return True, "Components updated successfully."


def apply_component_changes(
    install_dir: str | Path,
    target_components: Iterable[str],
    progress_cb: Callable[[int, str], None] | None = None,
    log_cb: Callable[[str], None] | None = None,
    remote_credentials: RuntimeCredentials | None = None,
) -> tuple[bool, str]:
    """Apply additions/removals of optional components atomically (incremental when possible)."""
    inst_dir = Path(install_dir).resolve()
    bundle_dir = inst_dir / ".packwrx"
    manifest_path = bundle_dir / "manifest.json"
    if not manifest_path.is_file():
        msg = f"PackWrx metadata not found at {manifest_path}"
        return False, msg

    manifest = PackWrxManifest.from_file(manifest_path)
    receipt = InstallReceipt.load(inst_dir)
    if not manifest.packages:
        return False, "This application does not define modular components."

    try:
        plan = plan_component_changes(manifest, receipt, target_components)
    except ValueError as exc:
        save_maintenance_state(inst_dir, {"lastStatus": "error", "lastError": str(exc)})
        return False, str(exc)

    if not plan.has_changes:
        save_maintenance_state(inst_dir, {"lastStatus": "ok", "lastError": ""})
        return True, "No component changes needed."

    scope = receipt.scope if receipt else manifest.install.scope
    plat = receipt.platform if receipt and receipt.platform else ("windows" if os.name == "nt" else "linux")
    comp_map = {c.id: c for c in manifest.packages}

    def _emit_log(text: str) -> None:
        if log_cb:
            log_cb(text)

    def _emit_progress(pct: int, text: str) -> None:
        if progress_cb:
            progress_cb(pct, text)

    secrets_list: list[str] = list(manifest.online.auth.secret_values())
    temp_dl_dir: Path | None = None
    stage_dir: Path | None = None
    backup_dir: Path | None = None
    delegated_installer: Path | None = None

    try:
        with acquire_install_lock(manifest.app.id, scope=scope):
            _emit_progress(5, "Preparing component changes...")
            creds = remote_credentials
            client = None
            remote_rel: RemoteReleaseManifest | None = None

            need_remote_check = plan.requires_full_reconcile or bool(plan.to_add)
            all_adds_bundled = bool(plan.to_add) and all(
                (
                    comp_map[cid].archive_path
                    and resolve_bundle_file(bundle_dir, comp_map[cid].archive_path) is not None
                )
                for cid in plan.to_add
            )
            if need_remote_check and (plan.requires_full_reconcile or not all_adds_bundled):
                if not manifest.online.enabled:
                    err = (
                        "Modifying these components requires an online package source or re-running "
                        "the full installer."
                    )
                    save_maintenance_state(inst_dir, {"lastStatus": "error", "lastError": err})
                    return False, err
                if creds is None:
                    creds = load_installed_credentials(inst_dir, manifest, scope=scope)
                if creds is not None:
                    secrets_list.extend(creds.secret_values())
                _emit_progress(10, "Checking online package source...")
                client = create_remote_client(manifest.online, creds)
                remote_rel = client.fetch_manifest(plat)

            def _can_incremental_add() -> bool:
                if plan.requires_full_reconcile or receipt is None:
                    return False
                if not plan.to_add:
                    return True
                if all_adds_bundled:
                    return True
                if remote_rel is None:
                    return False
                inst_ver = (receipt.version or "").strip().lstrip("vV")
                rem_ver = (remote_rel.version or "").strip().lstrip("vV")
                if inst_ver and rem_ver and inst_ver != rem_ver:
                    return False
                for cid in plan.to_add:
                    comp = comp_map[cid]
                    if remote_rel.packages.get(cid) is None and not comp.remote_path:
                        return False
                return True

            if _can_incremental_add() and receipt is not None:
                # Fast incremental path: offline removals and/or same-version component additions.
                temp_dl_dir = Path(tempfile.mkdtemp(prefix="packwrx-maint-dl-"))
                if os.name != "nt":
                    os.chmod(temp_dl_dir, 0o700)

                to_add_archives: dict[str, tuple[Path, str | None, str]] = {}
                for idx, cid in enumerate(plan.to_add):
                    comp = comp_map[cid]
                    if all_adds_bundled and comp.archive_path:
                        bundled = resolve_bundle_file(bundle_dir, comp.archive_path)
                        if bundled is None or not bundled.is_file():
                            raise FileNotFoundError(f"Bundled archive for component '{cid}' not found.")
                        if comp.sha256:
                            verify_sha256(bundled, comp.sha256)
                        to_add_archives[cid] = (bundled, comp.subpath, comp.version or receipt.version)
                        continue
                    assert client is not None and remote_rel is not None
                    rem_pkg = remote_rel.packages.get(cid)
                    pct_base = 15 + int((idx / max(1, len(plan.to_add))) * 30)
                    _emit_progress(pct_base, f"Downloading component {comp.name}...")
                    _emit_log(f"Downloading component '{comp.id}'...")
                    if rem_pkg is not None:
                        dl_path = client.download_file(
                            location=rem_pkg.asset.location,
                            dest_dir=temp_dl_dir,
                            file_name=rem_pkg.asset.file_name,
                            expected_sha256=rem_pkg.asset.sha256,
                            expected_size=rem_pkg.asset.size_bytes,
                        )
                        to_add_archives[cid] = (dl_path, comp.subpath, rem_pkg.version)
                    elif comp.remote_path:
                        dl_path = client.download_file(
                            location=comp.remote_path,
                            dest_dir=temp_dl_dir,
                            file_name=Path(comp.remote_path).name,
                            expected_sha256=comp.sha256 or "",
                        )
                        to_add_archives[cid] = (dl_path, comp.subpath, comp.version or receipt.version)
                    else:
                        raise FileNotFoundError(f"Component '{cid}' is missing from remote manifest.")

                # Stage new component archives before modifying install_dir.
                stage_dir = make_staging_dir(inst_dir.parent, prefix=".packwrx-maint-stage-")
                backup_dir = make_staging_dir(inst_dir.parent, prefix=".packwrx-maint-bak-")
                machine_scope = scope == "machine"
                added_files_by_comp: dict[str, list[str]] = {}
                new_staged_set: set[str] = set()
                for cid in plan.to_add:
                    comp = comp_map[cid]
                    arch_path, subpath, _ver = to_add_archives[cid]
                    _emit_log(f"Staging component: {comp.name}")
                    c_files = extract_archive(
                        arch_path,
                        stage_dir,
                        subpath=subpath,
                        machine_scope=machine_scope,
                    )
                    added_files_by_comp[cid] = sorted(set(c_files))
                    new_staged_set.update(c_files)

                _emit_progress(55, "Closing running application processes...")
                close_running_processes(manifest.payload.close_processes, install_dir=inst_dir, log_cb=_emit_log)

                protected_names = {
                    Path(p).name.lower()
                    for p in (receipt.uninstallerPath, receipt.updaterPath)
                    if p
                }
                kept_comp_files: set[str] = set()
                for cid in plan.target_ids:
                    if cid not in plan.to_add:
                        kept_comp_files.update(receipt.componentFiles.get(cid, []))

                files_to_delete: list[str] = []
                for cid in plan.to_remove:
                    for rel in receipt.componentFiles.get(cid, []):
                        if (
                            rel not in kept_comp_files
                            and rel not in new_staged_set
                            and rel.lower() not in protected_names
                        ):
                            files_to_delete.append(rel)
                files_to_delete = sorted(set(files_to_delete))

                # Backup files being removed or overwritten so any failure rolls back cleanly.
                for rel in sorted(set(files_to_delete) | new_staged_set):
                    try:
                        _copy_if_exists(safe_subpath(inst_dir, rel), safe_subpath(backup_dir, rel))
                    except (OSError, ValueError):
                        pass

                mutated = False
                moved_rels: list[str] = []
                try:
                    mutated = True
                    if files_to_delete:
                        _emit_progress(68, f"Removing {len(files_to_delete)} file(s) from deselected components...")
                        for rel in files_to_delete:
                            fp = safe_subpath(inst_dir, rel)
                            if fp.is_file() or fp.is_symlink():
                                fp.unlink(missing_ok=True)
                        _prune_empty_dirs(inst_dir)

                    if new_staged_set:
                        _emit_progress(78, "Deploying added component files...")
                        for rel in sorted(new_staged_set):
                            src_fp = safe_subpath(stage_dir, rel)
                            dst_fp = safe_subpath(inst_dir, rel)
                            if src_fp.is_file():
                                _move_with_retry(src_fp, dst_fp)
                                moved_rels.append(rel)

                    # Compute updated receipt file/component tables.
                    new_comp_files = dict(receipt.componentFiles)
                    for cid in plan.to_remove:
                        new_comp_files.pop(cid, None)
                    for cid, c_files in added_files_by_comp.items():
                        new_comp_files[cid] = c_files

                    removed_set = set(files_to_delete)
                    new_files = sorted((set(receipt.files) - removed_set) | set(moved_rels))
                    new_pkg_versions = dict(receipt.packageVersions)
                    for cid in plan.to_remove:
                        new_pkg_versions.pop(cid, None)
                    for cid, (_arch, _sub, ver) in to_add_archives.items():
                        new_pkg_versions[cid] = ver

                    add_to_path = bool(receipt.pathEntries)
                    desktop_sc = any(Path(s).parent.name.lower() == "desktop" for s in receipt.shortcuts)
                    ctx = InstallContext(
                        manifest=manifest,
                        bundle_dir=bundle_dir,
                        install_dir=inst_dir,
                        selected_components=set(plan.target_ids),
                        is_silent=True,
                        add_to_path=add_to_path,
                        create_desktop_shortcut=desktop_sc,
                        platform=plat,
                        scope=scope,
                        enable_auto_update=bool(receipt.autoUpdateEnabled),
                        replace_existing_confirmed=True,
                        installed_files=list(new_files),
                        log_callback=_emit_log,
                    )

                    _emit_progress(86, "Running post-extract hooks...")
                    hooks, _ = load_hooks(manifest, bundle_dir)
                    hooks.after_extract(ctx)
                    for extra in ctx.installed_files:
                        if extra not in new_files:
                            new_files.append(extra)
                    new_files = sorted(set(new_files))

                    _emit_progress(92, "Refreshing shortcuts and system integration...")
                    engine = InstallEngine(manifest, bundle_dir)
                    (
                        shortcuts,
                        symlinks,
                        path_entries,
                        reg_key,
                        desktop_file,
                        icon_file,
                        linux_profile_files,
                    ) = engine.refresh_os_integration(
                        effective_manifest=manifest,
                        install_dir=inst_dir,
                        old_receipt=receipt,
                        installed_files=new_files,
                        ctx=ctx,
                    )

                    updated_receipt = InstallReceipt(
                        **{
                            **receipt.__dict__,
                            "selectedComponents": sorted(plan.target_ids),
                            "componentFiles": new_comp_files,
                            "packageVersions": new_pkg_versions,
                            "files": new_files,
                            "shortcuts": shortcuts,
                            "symlinks": symlinks,
                            "pathEntries": path_entries,
                            "uninstallRegistryKey": reg_key,
                            "desktopFile": desktop_file,
                            "iconFile": icon_file,
                            "linuxProfileFiles": linux_profile_files,
                        }
                    )
                    updated_receipt.save(inst_dir)

                    _cleanup_superseded_os_artifacts(
                        inst_dir,
                        receipt,
                        shortcuts=shortcuts,
                        symlinks=symlinks,
                        path_entries=path_entries,
                        reg_key=reg_key,
                        desktop_file=desktop_file,
                        icon_file=icon_file,
                        update_task_name=receipt.updateTaskName,
                        update_sched_files=receipt.updateSchedulerFiles,
                        linux_profile_files=linux_profile_files,
                        fallback_app_id=manifest.app.id,
                        old_scope=scope,
                        effective_scope=scope,
                        platform_name=plat,
                        auto_upd_active=bool(receipt.autoUpdateEnabled),
                        log_cb=_emit_log,
                    )

                    _emit_progress(97, "Running post-install hooks...")
                    hooks.after_install(ctx)
                    if plat == "windows":
                        _normalize_windows_install_acls(inst_dir, log_cb=_emit_log)
                    elif plat == "linux":
                        if scope == "machine":
                            _normalize_linux_machine_metadata(inst_dir)
                        write_linux_install_index(updated_receipt)

                    summary = _format_summary(plan.to_add, plan.to_remove)
                    save_maintenance_state(inst_dir, {"lastStatus": "ok", "lastError": ""})
                    _emit_progress(100, summary)
                    _emit_log(summary)
                    return True, summary
                except Exception:
                    if mutated:
                        _emit_log("Component change failed — restoring previous files...")
                        _restore_incremental_backup(backup_dir, inst_dir, moved_rels)
                        try:
                            receipt.save(inst_dir)
                        except OSError:
                            pass
                    raise

            # Full reconciliation path (legacy receipt without componentFiles, or remote version changed).
            if not manifest.online.enabled or client is None or remote_rel is None:
                err = (
                    "Modifying these components requires an online package source or re-running "
                    "the full installer."
                )
                save_maintenance_state(inst_dir, {"lastStatus": "error", "lastError": err})
                return False, err

            selected_asset = select_asset(remote_rel, manifest.online.asset_preference)
            if selected_asset is None:
                err = f"No downloadable package found in remote manifest v{remote_rel.version} for '{plat}'."
                save_maintenance_state(inst_dir, {"lastStatus": "error", "lastError": err})
                return False, err

            temp_dl_dir = Path(tempfile.mkdtemp(prefix="packwrx-maint-reconcile-"))
            if os.name != "nt":
                os.chmod(temp_dl_dir, 0o700)

            _emit_progress(15, f"Downloading {selected_asset.file_name}...")
            _emit_log(f"Downloading base package v{remote_rel.version} for full component reconciliation...")
            downloaded = client.download_file(
                location=selected_asset.location,
                dest_dir=temp_dl_dir,
                file_name=selected_asset.file_name,
                expected_sha256=selected_asset.sha256,
                expected_size=selected_asset.size_bytes,
                progress_cb=lambda rec, tot, name: _emit_progress(
                    15 + int((rec / tot) * 30), f"Downloading {name}..."
                )
                if tot > 0
                else None,
            )

            low_name = downloaded.name.lower()
            if selected_asset.kind == "installer" or low_name.endswith((".exe", ".run")):
                if os.name != "nt":
                    os.chmod(downloaded, 0o755)
                delegated_installer = downloaded
            else:
                temp_bundle = temp_dl_dir / "bundle"
                shutil.copytree(bundle_dir, temp_bundle, dirs_exist_ok=True)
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

                comp_downloads: dict[str, tuple[Path, str | None, str | None, str]] = {}
                for comp in manifest.packages:
                    if not comp.required and comp.id not in plan.target_ids:
                        continue
                    rem_pkg = remote_rel.packages.get(comp.id)
                    if rem_pkg is not None:
                        _emit_log(f"Downloading component '{comp.id}' v{rem_pkg.version}...")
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
                            comp.version or remote_rel.version,
                        )
                    elif not comp.required:
                        raise FileNotFoundError(
                            f"Selected component '{comp.id}' is missing from remote manifest and has no remote_path."
                        )

                updated_manifest = manifest.model_copy(deep=True)
                updated_manifest.app.version = remote_rel.version
                updated_manifest.payload.sha256 = None

                existing_targets: list[ExistingInstallation] = []
                if receipt is not None:
                    existing_targets.append(
                        ExistingInstallation(
                            app_id=receipt.appId or manifest.app.id,
                            app_name=receipt.appName or manifest.app.effective_display_name,
                            installed_version=receipt.version or manifest.app.version,
                            install_dir=inst_dir,
                            scope=scope,
                            receipt=receipt,
                            source="receipt",
                            relation="reinstall",
                            file_count=len(receipt.files),
                        )
                    )

                add_to_path = bool(receipt and receipt.pathEntries)
                desktop_sc = bool(receipt and any(Path(s).parent.name.lower() == "desktop" for s in receipt.shortcuts))
                ctx = InstallContext(
                    manifest=updated_manifest,
                    bundle_dir=temp_bundle,
                    install_dir=inst_dir,
                    selected_components=set(plan.target_ids),
                    is_silent=True,
                    is_autoupdate=True,
                    add_to_path=add_to_path,
                    create_desktop_shortcut=desktop_sc,
                    platform=plat,
                    scope=scope,
                    enable_auto_update=bool(
                        receipt.autoUpdateEnabled if receipt else manifest.online.auto_update.enabled
                    ),
                    replace_existing_confirmed=True,
                    existing_installations=existing_targets,
                    remote_credentials=creds,
                    persist_remote_credentials=True,
                    pre_downloaded_payload=downloaded,
                    pre_downloaded_components=comp_downloads,
                    log_callback=_emit_log,
                    progress_callback=lambda pct, msg: _emit_progress(45 + int(pct * 0.55), msg),
                )
                engine = InstallEngine(updated_manifest, temp_bundle)
                engine.run_install(ctx, launch_after=False, lock_held=True)
                summary = _format_summary(plan.to_add, plan.to_remove)
                save_maintenance_state(inst_dir, {"lastStatus": "ok", "lastError": ""})
                return True, summary

        # Delegated standalone installer runs OUTSIDE acquire_install_lock to avoid self-deadlock.
        if delegated_installer is not None:
            ok, msg = _run_delegated_installer(delegated_installer, inst_dir, scope, plan.target_ids, receipt)
            save_maintenance_state(inst_dir, {"lastStatus": "ok" if ok else "error", "lastError": "" if ok else msg})
            return ok, msg

        return False, "No component modification path executed."
    except Exception as exc:
        safe_err = redact_secrets(str(exc), secrets_list)
        save_maintenance_state(inst_dir, {"lastStatus": "error", "lastError": safe_err})
        return False, f"Component modification failed: {safe_err}"
    finally:
        if temp_dl_dir is not None:
            shutil.rmtree(temp_dl_dir, ignore_errors=True)
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)
        if backup_dir is not None:
            shutil.rmtree(backup_dir, ignore_errors=True)
