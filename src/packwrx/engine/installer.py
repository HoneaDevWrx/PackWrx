"""Core installation and uninstallation engines for PackWrx (hardened, atomic, scope & online aware)."""

from __future__ import annotations

import atexit
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from packwrx import __version__
from packwrx.engine.archive import extract_archive, verify_sha256
from packwrx.engine.dependencies import DependencyStatus, evaluate_dependencies
from packwrx.engine.existing import (
    ExistingInstallation,
    detect_existing_installations,
    remove_linux_install_index,
    write_linux_install_index,
)
from packwrx.engine.hooks import InstallContext, load_hooks
from packwrx.engine.os_integration import (
    add_windows_path,
    cleanup_legacy_inno_files,
    close_running_processes,
    create_windows_shortcut,
    install_linux_desktop_integration,
    register_windows_uninstall,
    remove_linux_path_integration,
    remove_windows_path,
    slugify,
    unregister_windows_uninstall,
)
from packwrx.engine.receipt import RECEIPT_FILENAME, InstallReceipt
from packwrx.engine.remote import (
    RemoteReleaseManifest,
    RuntimeCredentials,
    create_remote_client,
    select_asset,
)
from packwrx.engine.scheduler import register_update_scheduler, unregister_update_scheduler
from packwrx.engine.security import (
    acquire_install_lock,
    make_staging_dir,
    redact_secrets,
    safe_subpath,
    seal_secret_payload,
    unseal_bundle_credentials,
    validate_safe_install_dir,
    windows_system32_exe,
)
from packwrx.schema.manifest import PackWrxManifest


def _move_with_retry(src: Path, dst: Path, attempts: int = 5) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    for idx in range(attempts):
        try:
            if dst.is_symlink():
                dst.unlink()
            shutil.move(str(src), str(dst))
            return
        except PermissionError:
            if idx + 1 >= attempts:
                raise
            time.sleep(0.2)


def _build_windows_self_delete_ps(
    target_file: Path | str,
    install_dir: Path | str,
    remove_empty_dir: bool = True,
    wait_pid: int | None = None,
) -> str:
    """Build a PowerShell retry script that deletes a running Windows exe/ps1 and optionally its empty dir."""
    exe_lit = str(target_file).replace("'", "''")
    dir_lit = str(install_dir).replace("'", "''")
    wait_prefix = (
        f"Wait-Process -Id {int(wait_pid)} -Timeout 60 -ErrorAction SilentlyContinue; "
        if wait_pid is not None and int(wait_pid) > 0
        else ""
    )
    dir_cleanup = (
        f"; for ($j = 0; $j -lt 10; $j++) {{ "
        f"if (-not (Test-Path -LiteralPath '{dir_lit}')) {{ break }}; "
        f"$rem = Get-ChildItem -LiteralPath '{dir_lit}' -Force -ErrorAction SilentlyContinue; "
        f"if (-not $rem) {{ Remove-Item -LiteralPath '{dir_lit}' -Force -ErrorAction SilentlyContinue }}; "
        f"if (-not (Test-Path -LiteralPath '{dir_lit}')) {{ break }}; "
        "Start-Sleep -Milliseconds 300 }"
        if remove_empty_dir
        else ""
    )
    return (
        f"{wait_prefix}$exe = '{exe_lit}'; "
        "for ($i = 0; $i -lt 40; $i++) { "
        "Start-Sleep -Milliseconds 500; "
        "Remove-Item -LiteralPath $exe -Force -ErrorAction SilentlyContinue; "
        "if (-not (Test-Path -LiteralPath $exe)) { break } "
        "}"
        f"{dir_cleanup}"
    )


def _normalize_windows_install_acls(install_dir: Path, log_cb=None) -> None:
    """Reset NTFS ACLs under install_dir so files inherit parent permissions (fixes CVE-2024-4030 DACLs)."""
    if os.name != "nt" or sys.platform != "win32" or not install_dir.is_dir():
        return
    try:
        icacls = windows_system32_exe("icacls.exe")
        proc = subprocess.run(
            [icacls, str(install_dir), "/reset", "/T", "/C", "/Q"],
            capture_output=True,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=False,
        )
        if proc is not None and proc.returncode != 0 and log_cb:
            detail = (proc.stderr or proc.stdout or "").strip()
            log_cb(f"Warning: icacls ACL reset returned {proc.returncode}: {detail}")
    except OSError as exc:
        if log_cb:
            log_cb(f"Warning: failed to normalize Windows ACLs: {exc}")


def _cleanup_superseded_os_artifacts(
    target_dir: Path,
    old_receipt: InstallReceipt | None,
    *,
    shortcuts: list[str],
    symlinks: list[str],
    path_entries: list[str],
    reg_key: str,
    desktop_file: str,
    icon_file: str,
    update_task_name: str,
    update_sched_files: list[str],
    linux_profile_files: list[str],
    fallback_app_id: str,
    old_scope: str,
    effective_scope: str,
    platform_name: str,
    auto_upd_active: bool,
    log_cb=None,
) -> None:
    """Remove OS integration entries from old_receipt that are not present in the new installation state."""
    if old_receipt is None:
        return
    new_shortcuts = {s.lower() for s in shortcuts}
    new_symlinks = {s for s in symlinks}
    new_paths = {p.lower() if platform_name == "windows" else p for p in path_entries}
    new_sched_files = {f for f in update_sched_files}
    new_profile_files = {f for f in linux_profile_files}
    filtered = InstallReceipt(
        **{
            **old_receipt.__dict__,
            "shortcuts": [s for s in old_receipt.shortcuts if s.lower() not in new_shortcuts],
            "symlinks": [s for s in old_receipt.symlinks if s not in new_symlinks],
            "pathEntries": [
                p
                for p in old_receipt.pathEntries
                if (p.lower() if platform_name == "windows" else p) not in new_paths
            ],
            "uninstallRegistryKey": "" if old_receipt.uninstallRegistryKey == reg_key else old_receipt.uninstallRegistryKey,
            "desktopFile": "" if old_receipt.desktopFile == desktop_file else old_receipt.desktopFile,
            "iconFile": "" if old_receipt.iconFile == icon_file else old_receipt.iconFile,
            "updateTaskName": "" if old_receipt.updateTaskName == update_task_name else old_receipt.updateTaskName,
            "updateSchedulerFiles": [f for f in old_receipt.updateSchedulerFiles if f not in new_sched_files],
            "linuxProfileFiles": [f for f in old_receipt.linuxProfileFiles if f not in new_profile_files],
        }
    )
    _cleanup_receipt_artifacts(
        target_dir,
        filtered,
        fallback_app_id=fallback_app_id,
        scope=old_scope,
        platform_name=platform_name,
        log_cb=log_cb,
        remove_os_integrations=True,
        remove_files=False,
        remove_linux_index=(old_scope != effective_scope),
        remove_scheduler_fallback=False,
        remove_user_profile_block=(old_scope == "user" and not (effective_scope == "user" and bool(path_entries))),
        remove_user_cron=(old_scope == "user" and not (effective_scope == "user" and auto_upd_active)),
    )


def _normalize_linux_machine_metadata(install_dir: Path) -> None:
    """Ensure Linux machine-scope install directories and non-secret metadata are world-readable/traversable."""
    if os.name == "nt" or not install_dir.is_dir():
        return
    try:
        os.chmod(install_dir, 0o755)
    except OSError:
        pass
    for root, dirs, files in os.walk(install_dir):
        root_p = Path(root)
        for d in dirs:
            dp = root_p / d
            if not dp.is_symlink():
                try:
                    os.chmod(dp, 0o755)
                except OSError:
                    pass
        if root_p.name == ".packwrx" or ".packwrx" in root_p.parts:
            for fname in files:
                fp = root_p / fname
                if fp.is_symlink():
                    continue
                try:
                    if fname == "credentials.dat":
                        os.chmod(fp, 0o600)
                    elif bool(os.stat(fp).st_mode & 0o111):
                        os.chmod(fp, 0o755)
                    else:
                        os.chmod(fp, 0o644)
                except OSError:
                    pass
    receipt_p = install_dir / RECEIPT_FILENAME
    if receipt_p.is_file() and not receipt_p.is_symlink():
        try:
            os.chmod(receipt_p, 0o644)
        except OSError:
            pass


def _spawn_windows_detached_delete(target_file: Path, working_dir: Path, wait_pid: int | None = None) -> None:
    if os.name != "nt":
        return
    ps_script = _build_windows_self_delete_ps(
        target_file,
        working_dir,
        remove_empty_dir=False,
        wait_pid=wait_pid,
    )
    b64 = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    ps_exe = shutil.which("powershell") or "powershell.exe"
    cwd = working_dir if working_dir.is_dir() else Path(tempfile.gettempdir())
    subprocess.Popen(
        [ps_exe, "-NoProfile", "-NonInteractive", "-EncodedCommand", b64],
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
    )


def _cleanup_stale_old_binaries(install_dir: Path) -> None:
    """Best-effort removal of orphaned .old-<pid>-* binaries left by prior Windows self-updates."""
    if not install_dir.is_dir():
        return
    for entry in install_dir.glob(".old-*"):
        if entry.is_file() and not entry.is_symlink():
            try:
                entry.unlink(missing_ok=True)
            except OSError:
                pass


def _cleanup_receipt_artifacts(
    target_dir: Path,
    receipt: InstallReceipt | None,
    fallback_app_id: str,
    scope: str,
    platform_name: str,
    log_cb=None,
    *,
    remove_os_integrations: bool = True,
    remove_files: bool = True,
    remove_linux_index: bool = True,
    remove_scheduler_fallback: bool = True,
    remove_user_profile_block: bool = True,
    remove_user_cron: bool = True,
) -> None:
    """Unregister OS integrations and/or remove tracked receipt files under target_dir."""
    if receipt is None:
        return
    if remove_os_integrations:
        app_id = receipt.appId or fallback_app_id
        unregister_update_scheduler(
            app_id,
            task_name=receipt.updateTaskName,
            scheduler_files=receipt.updateSchedulerFiles,
            scope=scope,
            platform_name=platform_name,
            log_cb=log_cb,
            allow_windows_fallback=remove_scheduler_fallback,
            remove_user_cron=remove_user_cron,
        )
        for sc in receipt.shortcuts:
            p = Path(sc)
            if p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass
            if p.parent.is_dir() and not any(p.parent.iterdir()):
                try:
                    p.parent.rmdir()
                except OSError:
                    pass
        for sym in receipt.symlinks:
            p = Path(sym)
            if p.is_symlink() or p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass
        if receipt.pathEntries and platform_name == "windows":
            remove_windows_path(receipt.pathEntries, scope=scope)
        if platform_name == "linux":
            remove_linux_path_integration(
                app_id,
                receipt.linuxProfileFiles,
                scope=scope,
                remove_user_profile_block=remove_user_profile_block,
            )
            if remove_linux_index:
                remove_linux_install_index(app_id, scope=scope)
        if receipt.uninstallRegistryKey and platform_name == "windows":
            unregister_windows_uninstall(receipt.uninstallRegistryKey)
        for f_str in (receipt.desktopFile, receipt.iconFile):
            if f_str:
                fp = Path(f_str)
                if fp.is_file():
                    try:
                        fp.unlink()
                    except OSError:
                        pass

    if remove_files:
        current_exe = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None
        for rel in receipt.files:
            try:
                fp = safe_subpath(target_dir, rel)
            except ValueError:
                continue
            if fp.is_file() or fp.is_symlink():
                if os.name == "nt" and current_exe and fp.resolve() == current_exe:
                    continue
                try:
                    fp.unlink()
                except OSError:
                    pass


class InstallEngine:
    """Executes a full installation given a manifest, bundle dir, and user options."""

    def __init__(self, manifest: PackWrxManifest, bundle_dir: str | Path) -> None:
        self.manifest = manifest
        self.bundle_dir = Path(bundle_dir)
        self.hooks, _ = load_hooks(manifest, self.bundle_dir)

    def check_dependencies(self, ctx: InstallContext) -> list[DependencyStatus]:
        statuses = evaluate_dependencies(self.manifest.dependencies, ctx.platform)
        extra = self.hooks.check_dependencies(ctx) or []
        for item in extra:
            from packwrx.schema.manifest import DependencyRule

            rule = DependencyRule(
                id=str(item.get("id", "hook-dep")),
                name=str(item.get("name", "Custom Check")),
                kind="python",
                target=str(item.get("target", "sys")),
                required=bool(item.get("required", False)),
                install_hint=item.get("install_hint"),
            )
            statuses.append(
                DependencyStatus(
                    rule=rule,
                    satisfied=bool(item.get("satisfied", True)),
                    detected_detail=str(item.get("detail", "")),
                )
            )
        return statuses

    def _load_bundle_credentials(self) -> RuntimeCredentials:
        seal_file = self.bundle_dir / "credentials.seal"
        if seal_file.is_file():
            data = unseal_bundle_credentials(seal_file.read_bytes(), self.manifest.app.id)
            return RuntimeCredentials.from_dict(data)
        return RuntimeCredentials()

    def _merge_credentials(self, ctx: InstallContext) -> RuntimeCredentials:
        bundled = self._load_bundle_credentials()
        base = bundled.merge(self.manifest.online.auth)
        if isinstance(ctx.remote_credentials, RuntimeCredentials):
            return ctx.remote_credentials.merge(base)
        return base

    def _has_bundled_payload(self) -> bool:
        if self.manifest.payload.archive_path:
            p = self._resolve_bundle_file(self.manifest.payload.archive_path)
            if p and p.is_file():
                return True
        bundled_dir = self.bundle_dir / "payload"
        if bundled_dir.is_dir():
            for ext in ("*.7z", "*.zip", "*.tar.gz"):
                if list(bundled_dir.glob(ext)):
                    return True
        return False

    def _resolve_payload_archive(self) -> Path:
        if self.manifest.payload.archive_path:
            p = self._resolve_bundle_file(self.manifest.payload.archive_path)
            if p and p.is_file():
                return p
        bundled_dir = self.bundle_dir / "payload"
        if bundled_dir.is_dir():
            for ext in ("*.7z", "*.zip", "*.tar.gz"):
                matches = sorted(bundled_dir.glob(ext))
                if matches:
                    return matches[0]
        raise FileNotFoundError(f"Could not locate payload archive inside {self.bundle_dir}")

    def _resolve_bundle_file(self, rel_or_abs: str) -> Path | None:
        p = Path(rel_or_abs)
        bundle_resolved = self.bundle_dir.resolve()
        bundle_candidates = [
            self.bundle_dir / rel_or_abs,
            self.bundle_dir / "payload" / p.name,
            self.bundle_dir / "assets" / p.name,
        ]
        for cand in bundle_candidates:
            try:
                resolved_cand = cand.resolve()
            except OSError:
                continue
            if resolved_cand != bundle_resolved and bundle_resolved not in resolved_cand.parents:
                continue
            if resolved_cand.is_file():
                return resolved_cand

        if not getattr(sys, "frozen", False) and p.is_file():
            return p
        return None

    def _resolve_bundled_asset(self, rel_or_abs: str | None) -> Path | None:
        if not rel_or_abs:
            return None
        return self._resolve_bundle_file(rel_or_abs)

    def _backup_and_remove_existing(
        self,
        existing: ExistingInstallation,
        install_dir: Path,
        rollback_root: Path,
        idx: int,
        ctx: InstallContext,
        backups: list[tuple[ExistingInstallation, Path]] | None = None,
    ) -> Path:
        """Back up an existing installation to rollback_root and cleanly remove old packages."""
        backup_dir = rollback_root / f"existing_{idx}"
        backup_dir.mkdir(parents=True, exist_ok=True)
        src_dir = existing.install_dir
        receipt = existing.receipt

        ctx.log(
            f"Removing previous {existing.app_name} (v{existing.installed_version}) from {src_dir}..."
        )

        # Back up tracked files or full directory snapshot
        if receipt and receipt.files:
            for rel in receipt.files:
                try:
                    fp = safe_subpath(src_dir, rel)
                except ValueError:
                    continue
                if fp.is_file() and not fp.is_symlink():
                    dst = backup_dir / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(fp, dst)
        elif src_dir.is_dir():
            for item in src_dir.rglob("*"):
                if item.is_file() and not item.is_symlink():
                    rel = item.relative_to(src_dir)
                    if rel.parts and rel.parts[0] in (".packwrx",):
                        continue
                    dst = backup_dir / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, dst)

        mp = src_dir / RECEIPT_FILENAME
        if mp.is_file():
            shutil.copy2(mp, backup_dir / RECEIPT_FILENAME)
        meta_folder = src_dir / ".packwrx"
        if meta_folder.is_dir():
            shutil.copytree(meta_folder, backup_dir / ".packwrx", dirs_exist_ok=True)

        # Register backup before deleting existing files so mid-removal failures still roll back.
        if backups is not None:
            backups.append((existing, backup_dir))

        # Remove tracked files first; OS integrations are unregistered only after new files deploy cleanly
        if receipt:
            _cleanup_receipt_artifacts(
                src_dir,
                receipt,
                fallback_app_id=self.manifest.app.id,
                scope=(existing.scope if existing.scope in ("user", "machine") else ctx.scope),
                platform_name=ctx.platform,
                log_cb=ctx.log,
                remove_os_integrations=False,
                remove_files=True,
            )
        else:
            # No receipt (e.g., legacy install): clear legacy Inno files and executable artifacts in src_dir
            cleanup_legacy_inno_files(src_dir, log_cb=ctx.log)

        if src_dir.resolve() != install_dir.resolve():
            (src_dir / RECEIPT_FILENAME).unlink(missing_ok=True)
            old_meta = src_dir / ".packwrx"
            if old_meta.is_dir():
                shutil.rmtree(old_meta, ignore_errors=True)

        if src_dir.is_dir():
            for sub in sorted(src_dir.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                if sub.is_dir() and not any(sub.iterdir()):
                    try:
                        sub.rmdir()
                    except OSError:
                        pass
            if src_dir.resolve() != install_dir.resolve() and not any(src_dir.iterdir()):
                try:
                    src_dir.rmdir()
                except OSError:
                    pass

        return backup_dir

    def _restore_backups(
        self,
        backups: list[tuple[ExistingInstallation, Path]],
        install_dir: Path,
        new_files: list[str],
    ) -> None:
        """Best-effort rollback restoring previous files if installation fails mid-flight."""
        for rel in new_files:
            try:
                fp = safe_subpath(install_dir, rel)
                if fp.is_file() or fp.is_symlink():
                    fp.unlink()
            except Exception:
                pass
        (install_dir / RECEIPT_FILENAME).unlink(missing_ok=True)
        shutil.rmtree(install_dir / ".packwrx", ignore_errors=True)

        current_exe = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None
        for existing, bdir in backups:
            if not bdir.is_dir():
                continue
            target = existing.install_dir
            target.mkdir(parents=True, exist_ok=True)
            for item in bdir.rglob("*"):
                if item.is_file():
                    rel = item.relative_to(bdir)
                    dst = target / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if os.name == "nt" and current_exe and dst.exists() and dst.resolve() == current_exe:
                        continue
                    try:
                        shutil.copy2(item, dst)
                    except OSError:
                        pass

    def run_install(
        self,
        ctx: InstallContext,
        launch_after: bool | None = None,
        lock_held: bool = False,
    ) -> InstallReceipt:
        effective_scope = ctx.scope if ctx.scope in ("user", "machine") else self.manifest.install.scope
        install_dir = validate_safe_install_dir(ctx.install_dir, ctx.platform)
        ctx.install_dir = install_dir
        ctx.scope = effective_scope

        if lock_held:
            res = self._run_install_locked(ctx, install_dir, effective_scope, launch_after=launch_after)
        else:
            with acquire_install_lock(self.manifest.app.id, scope=effective_scope):
                res = self._run_install_locked(ctx, install_dir, effective_scope, launch_after=launch_after)

        if isinstance(res, InstallReceipt):
            return res

        # Delegated installer runs OUTSIDE the parent install lock to avoid self-deadlock
        delegated_cmd, temp_dl_dir, eff_manifest = res
        try:
            ctx.set_progress(55, "Running verified remote setup package...")
            proc = subprocess.run(
                delegated_cmd,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"Remote setup package exited with code {proc.returncode}.")
            rec = InstallReceipt.load(install_dir)
            if rec is not None:
                return rec
            return InstallReceipt(
                appId=eff_manifest.app.id,
                appName=eff_manifest.app.effective_display_name,
                version=eff_manifest.app.version,
                platform=ctx.platform,
                scope=effective_scope,
                installMode="online",
                installDir=str(install_dir),
            )
        finally:
            shutil.rmtree(temp_dl_dir, ignore_errors=True)

    def _run_install_locked(
        self,
        ctx: InstallContext,
        install_dir: Path,
        effective_scope: str,
        launch_after: bool | None,
    ) -> InstallReceipt | tuple[list[str], Path, PackWrxManifest]:
        # 1. Detect existing installations while preserving any caller-supplied cross-dir targets
        existing_list: list[ExistingInstallation] = list(ctx.existing_installations)
        seen_dirs: set[Path] = {ex.install_dir.resolve() for ex in existing_list}
        if self.manifest.install.detect_existing_install:
            for ex in detect_existing_installations(
                self.manifest,
                target_dir=install_dir,
                platform_name=ctx.platform,
            ):
                resolved_ex = ex.install_dir.resolve()
                if resolved_ex not in seen_dirs:
                    existing_list.append(ex)
                    seen_dirs.add(resolved_ex)
        ctx.existing_installations = existing_list

        if existing_list:
            policy = self.manifest.install.replace_existing_policy
            if policy == "abort" and not ctx.is_autoupdate:
                first = existing_list[0]
                raise RuntimeError(
                    f"Existing installation detected at {first.install_dir} (v{first.installed_version}) "
                    "and manifest policy is set to 'abort'."
                )
            if (
                policy == "prompt"
                and not ctx.replace_existing_confirmed
                and not ctx.is_silent
                and not ctx.is_autoupdate
            ):
                raise RuntimeError(
                    "Existing installation requires user confirmation to remove old packages and replace with the new version."
                )

        effective_manifest = self.manifest.model_copy(deep=True)
        merged_creds = self._merge_credentials(ctx)
        secrets_list = [*effective_manifest.online.auth.secret_values(), *merged_creds.secret_values()]

        temp_dl_dir: Path | None = None
        stage_dir: Path | None = None
        rollback_root: Path | None = None
        backups: list[tuple[ExistingInstallation, Path]] = []
        extracted_into_target: list[str] = []
        shortcuts: list[str] = []
        symlinks: list[str] = []
        path_entries: list[str] = []
        linux_profile_files: list[str] = []
        reg_key = ""
        desktop_file = ""
        icon_file = ""
        update_task_name = ""
        update_sched_files: list[str] = []

        delegated_to_child = False
        try:
            # 2. Resolve or download payload + optional components BEFORE modifying existing files
            payload_archive: Path | None = None
            comp_archives: dict[str, tuple[Path, str | None, str | None]] = {}
            install_mode = "offline"
            pkg_versions: dict[str, str] = {}

            if ctx.pre_downloaded_payload and ctx.pre_downloaded_payload.is_file():
                payload_archive = ctx.pre_downloaded_payload
                if effective_manifest.payload.sha256:
                    verify_sha256(payload_archive, effective_manifest.payload.sha256)
                install_mode = "online" if effective_manifest.online.enabled else "offline"
                for comp_id, comp_tuple in ctx.pre_downloaded_components.items():
                    c_path, c_sub, c_sha, c_ver = comp_tuple
                    if c_path.is_file():
                        comp_archives[comp_id] = (c_path, c_sub, c_sha)
                        pkg_versions[comp_id] = c_ver
            elif (
                effective_manifest.online.enabled
                and self._has_bundled_payload()
                and effective_manifest.online.fallback_to_bundled_payload
                and not effective_manifest.online.prefer_online_over_bundled
            ):
                payload_archive = self._resolve_payload_archive()
                install_mode = "offline-bundled"
            elif effective_manifest.online.enabled:
                install_mode = "online"
                try:
                    ctx.set_progress(6, "Connecting to online package source...")
                    client = create_remote_client(effective_manifest.online, merged_creds)
                    remote_rel: RemoteReleaseManifest = client.fetch_manifest(ctx.platform)
                    effective_manifest.app.version = remote_rel.version
                    selected_asset = select_asset(remote_rel, effective_manifest.online.asset_preference)
                    if selected_asset is None:
                        raise FileNotFoundError(
                            f"Online manifest v{remote_rel.version} has no downloadable package for '{ctx.platform}'."
                        )

                    temp_dl_dir = Path(tempfile.mkdtemp(prefix="packwrx-dl-"))
                    if os.name != "nt":
                        os.chmod(temp_dl_dir, 0o700)

                    def _on_dl(rec: int, tot: int, fname: str) -> None:
                        if tot > 0:
                            pct = 8 + int((rec / tot) * 20)
                            ctx.set_progress(pct, f"Downloading {fname}...")

                    ctx.set_progress(8, f"Downloading {selected_asset.file_name}...")
                    downloaded_main = client.download_file(
                        location=selected_asset.location,
                        dest_dir=temp_dl_dir,
                        file_name=selected_asset.file_name,
                        expected_sha256=selected_asset.sha256,
                        expected_size=selected_asset.size_bytes,
                        progress_cb=_on_dl,
                    )

                    # If remote manifest served a standalone .exe/.run installer binary, delegate outside lock
                    if selected_asset.kind == "installer" or downloaded_main.name.lower().endswith((".exe", ".run")):
                        if os.name != "nt":
                            os.chmod(downloaded_main, 0o755)
                        close_targets = list(effective_manifest.payload.close_processes)
                        close_running_processes(close_targets, install_dir=install_dir, log_cb=ctx.log)
                        for ex in existing_list:
                            close_running_processes(close_targets, install_dir=ex.install_dir, log_cb=ctx.log)

                        delegated_cmd = [
                            str(downloaded_main),
                            "--silent",
                            "--close-apps",
                            "--replace-existing",
                            "--dir",
                            str(install_dir),
                            "--scope",
                            effective_scope,
                        ]
                        if effective_manifest.packages:
                            delegated_cmd.extend(["--components", ",".join(sorted(ctx.selected_components))])
                        if ctx.is_autoupdate:
                            delegated_cmd.append("--autoupdate")
                        will_launch = (
                            launch_after
                            if launch_after is not None
                            else bool(ctx.is_autoupdate and effective_manifest.install.autoupdate_relaunch)
                        )
                        if not will_launch:
                            delegated_cmd.append("--no-launch")
                        if ctx.add_to_path:
                            delegated_cmd.append("--add-to-path")
                        else:
                            delegated_cmd.append("--no-add-to-path")
                        if ctx.create_desktop_shortcut:
                            delegated_cmd.append("--desktop-shortcut")
                        else:
                            delegated_cmd.append("--no-desktop-shortcut")
                        if ctx.enable_auto_update:
                            delegated_cmd.append("--auto-update")
                        else:
                            delegated_cmd.append("--no-auto-update")

                        delegated_to_child = True
                        return (delegated_cmd, temp_dl_dir, effective_manifest)

                    payload_archive = downloaded_main

                    # Download selected component archives if defined in online manifest or component remote_path
                    for comp in effective_manifest.packages:
                        if not comp.required and comp.id not in ctx.selected_components:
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
                            comp_archives[comp.id] = (comp_dl, comp.subpath, rem_pkg.asset.sha256)
                            pkg_versions[comp.id] = rem_pkg.version
                        elif comp.remote_path:
                            comp_dl = client.download_file(
                                location=comp.remote_path,
                                dest_dir=temp_dl_dir,
                                file_name=Path(comp.remote_path).name,
                                expected_sha256=comp.sha256 or "",
                            )
                            comp_archives[comp.id] = (comp_dl, comp.subpath, comp.sha256)
                            pkg_versions[comp.id] = comp.version or effective_manifest.app.version
                        else:
                            bundled_comp = self._resolve_bundle_file(comp.archive_path) if comp.archive_path else None
                            if bundled_comp is None or not bundled_comp.is_file():
                                if comp.required:
                                    # Required base component may be shipped directly inside platform_archive.
                                    continue
                                raise FileNotFoundError(
                                    f"Selected component '{comp.id}' is missing from remote manifest and has no remote_path or bundled archive."
                                )
                except Exception as exc:
                    safe_err = redact_secrets(str(exc), secrets_list)
                    if effective_manifest.online.fallback_to_bundled_payload and self._has_bundled_payload():
                        ctx.log(f"Online source unavailable ({safe_err}); using bundled payload fallback.")
                        install_mode = "offline-fallback"
                        payload_archive = self._resolve_payload_archive()
                    else:
                        raise RuntimeError(f"Online package fetch failed: {safe_err}") from exc
            else:
                payload_archive = self._resolve_payload_archive()

            if payload_archive is None or not payload_archive.is_file():
                raise FileNotFoundError("No payload archive available for installation.")

            if effective_manifest.payload.sha256 and install_mode != "online":
                ctx.set_progress(16, "Verifying payload SHA-256 checksum...")
                verify_sha256(payload_archive, effective_manifest.payload.sha256)

            # Resolve bundled optional component archives if not downloaded online
            for comp in effective_manifest.packages:
                if not comp.required and comp.id not in ctx.selected_components:
                    continue
                if comp.id in comp_archives:
                    continue
                if comp.archive_path:
                    comp_arch = self._resolve_bundle_file(comp.archive_path)
                    if comp_arch and comp_arch.is_file():
                        if comp.sha256:
                            verify_sha256(comp_arch, comp.sha256)
                        comp_archives[comp.id] = (comp_arch, comp.subpath, comp.sha256)
                        pkg_versions[comp.id] = comp.version or effective_manifest.app.version

            # 3. Extract into isolated staging directory before touching install_dir
            install_dir.parent.mkdir(parents=True, exist_ok=True)
            stage_dir = make_staging_dir(
                install_dir.parent,
                prefix=f".packwrx-stage-{slugify(effective_manifest.app.name)}-",
            )
            rollback_root = make_staging_dir(
                install_dir.parent,
                prefix=f".packwrx-bak-{slugify(effective_manifest.app.name)}-",
            )

            ctx.set_progress(32, "Extracting application files into staging area...")

            def on_extract_progress(idx: int, total: int, current_file: str) -> None:
                pct = 32 + int((idx / max(1, total)) * 36)
                ctx.set_progress(pct, f"Extracting {current_file}")

            machine_scope = effective_scope == "machine"
            base_staged_files = extract_archive(
                payload_archive,
                stage_dir,
                progress_cb=on_extract_progress,
                machine_scope=machine_scope,
            )
            base_staged_set = set(base_staged_files)
            staged_files = list(base_staged_files)
            component_files: dict[str, list[str]] = {}

            for comp in effective_manifest.packages:
                if comp.id in comp_archives:
                    comp_arch, comp_subpath, _ = comp_archives[comp.id]
                    ctx.log(f"Staging component: {comp.name}")
                    c_files = extract_archive(
                        comp_arch,
                        stage_dir,
                        subpath=comp_subpath,
                        machine_scope=machine_scope,
                    )
                    exclusive_c_files = (
                        sorted(set(c_files)) if comp.required else sorted(set(c_files) - base_staged_set)
                    )
                    component_files[comp.id] = exclusive_c_files
                    staged_files.extend(c_files)

            # 4. Close running processes across target and existing installations
            ctx.log(
                f"Installing {effective_manifest.app.effective_display_name} v{effective_manifest.app.version} ({effective_scope}) to {install_dir}"
            )
            ctx.set_progress(70, "Checking running processes...")
            close_running_processes(effective_manifest.payload.close_processes, install_dir=install_dir, log_cb=ctx.log)
            for ex in existing_list:
                if ex.install_dir.resolve() != install_dir.resolve():
                    close_running_processes(
                        effective_manifest.payload.close_processes,
                        install_dir=ex.install_dir,
                        log_cb=ctx.log,
                    )

            # 5. Atomic backup & clean removal of old packages + rollback protection
            install_dir.mkdir(parents=True, exist_ok=True)
            _cleanup_stale_old_binaries(install_dir)
            if existing_list:
                ctx.set_progress(73, "Backing up and removing previous installation...")
                for idx, ex in enumerate(existing_list):
                    self._backup_and_remove_existing(ex, install_dir, rollback_root, idx, ctx, backups=backups)

            if effective_manifest.install.cleanup_legacy_inno:
                cleanup_legacy_inno_files(install_dir, log_cb=ctx.log)

            ctx.set_progress(76, "Running pre-install hooks...")
            self.hooks.before_install(ctx)

            # Move staged files into target install_dir
            ctx.set_progress(80, "Deploying application files...")
            for rel in sorted(set(staged_files)):
                src_file = safe_subpath(stage_dir, rel)
                dst_file = safe_subpath(install_dir, rel)
                if src_file.is_file():
                    _move_with_retry(src_file, dst_file)
                    extracted_into_target.append(rel)

            ctx.installed_files = list(extracted_into_target)
            ctx.set_progress(83, "Running post-extract hooks...")
            self.hooks.after_extract(ctx)
            for extra_rel in ctx.installed_files:
                if extra_rel not in extracted_into_target:
                    extracted_into_target.append(extra_rel)

            # 6. Install metadata, sealed credentials, uninstaller & updater binary (keep prior OS integrations until step 9 succeeds)
            uninstaller_path, updater_path = self._install_uninstaller_and_updater(
                effective_manifest=effective_manifest,
                install_dir=install_dir,
                installed_files=extracted_into_target,
                merged_creds=merged_creds,
                ctx=ctx,
            )

            # 7. OS Integration (user or machine scope)
            ctx.set_progress(88, "Configuring shortcuts and system integration...")
            main_rel = effective_manifest.payload.executable_for_platform(ctx.platform)
            main_exe = install_dir / main_rel
            bundled_icon = self._resolve_bundled_asset(effective_manifest.branding.icon)

            if ctx.platform == "windows":
                shortcuts, path_entries, reg_key = self._configure_windows(
                    manifest=effective_manifest,
                    install_dir=install_dir,
                    main_exe=main_exe,
                    uninstaller_path=uninstaller_path,
                    updater_path=updater_path,
                    bundled_icon=bundled_icon,
                    installed_files=extracted_into_target,
                    ctx=ctx,
                )
            else:
                symlinks, path_entries, desktop_file, icon_file = install_linux_desktop_integration(
                    manifest=effective_manifest,
                    install_dir=install_dir,
                    icon_source=bundled_icon,
                    add_to_path=ctx.add_to_path,
                    log_cb=ctx.log,
                    scope=effective_scope,
                )
                linux_profile_files = [
                    pe for pe in path_entries if pe.endswith(".sh") and "profile.d" in pe
                ]

            # 8. Register periodic update scheduler when online auto-update is enabled
            auto_upd_active = bool(
                effective_manifest.online.enabled
                and effective_manifest.online.auto_update.enabled
                and ctx.enable_auto_update
                and updater_path is not None
            )
            if auto_upd_active and updater_path is not None:
                ctx.set_progress(92, "Registering periodic update check schedule...")
                update_task_name, update_sched_files = register_update_scheduler(
                    manifest=effective_manifest,
                    install_dir=install_dir,
                    updater_path=updater_path,
                    scope=effective_scope,
                    platform_name=ctx.platform,
                    log_cb=ctx.log,
                )

            # 9. Write install receipt atomically
            ctx.set_progress(95, "Writing installation receipt...")
            selected_comp_ids = sorted(
                {
                    c.id
                    for c in effective_manifest.packages
                    if c.required or c.id in ctx.selected_components
                }
            )
            receipt = InstallReceipt(
                schemaVersion=1,
                installer="packwrx",
                packwrxVersion=__version__,
                appId=effective_manifest.app.id,
                appName=effective_manifest.app.effective_display_name,
                version=effective_manifest.app.version,
                platform=ctx.platform,
                scope=effective_scope,
                installMode=install_mode,
                installDir=str(install_dir),
                mainExecutable=main_rel,
                uninstallerPath=str(uninstaller_path) if uninstaller_path else "",
                updaterPath=str(updater_path) if updater_path else "",
                updateTaskName=update_task_name,
                updateSchedulerFiles=update_sched_files,
                linuxProfileFiles=linux_profile_files,
                autoUpdateEnabled=auto_upd_active,
                onlineProvider=effective_manifest.online.provider if effective_manifest.online.enabled else "",
                selectedComponents=selected_comp_ids,
                componentFiles=component_files,
                packageVersions=pkg_versions,
                files=sorted(set(extracted_into_target)),
                shortcuts=shortcuts,
                symlinks=symlinks,
                pathEntries=path_entries,
                uninstallRegistryKey=reg_key,
                desktopFile=desktop_file,
                iconFile=icon_file,
            )
            receipt.save(install_dir)
            if ctx.platform == "linux" and effective_scope == "machine":
                _normalize_linux_machine_metadata(install_dir)
            if ctx.platform == "linux":
                write_linux_install_index(receipt)

            ctx.set_progress(97, "Running post-install hooks...")
            self.hooks.after_install(ctx)
            if ctx.platform == "windows":
                _normalize_windows_install_acls(install_dir, log_cb=ctx.log)

            # Defer superseded OS integration cleanup until after the new receipt AND post-install hooks succeed.
            for ex, _bdir in backups:
                if not ex.receipt:
                    continue
                old_scope = ex.scope if ex.scope in ("user", "machine") else ctx.scope
                _cleanup_superseded_os_artifacts(
                    ex.install_dir,
                    ex.receipt,
                    shortcuts=shortcuts,
                    symlinks=symlinks,
                    path_entries=path_entries,
                    reg_key=reg_key,
                    desktop_file=desktop_file,
                    icon_file=icon_file,
                    update_task_name=update_task_name,
                    update_sched_files=update_sched_files,
                    linux_profile_files=linux_profile_files,
                    fallback_app_id=self.manifest.app.id,
                    old_scope=old_scope,
                    effective_scope=effective_scope,
                    platform_name=ctx.platform,
                    auto_upd_active=auto_upd_active,
                    log_cb=ctx.log,
                )

            ctx.set_progress(100, "Installation complete.")
            ctx.log("Installation completed successfully.")

            should_launch = (
                launch_after
                if launch_after is not None
                else bool(ctx.is_autoupdate and effective_manifest.install.autoupdate_relaunch)
            )
            if should_launch and main_exe.is_file():
                self.launch_installed_app(main_exe, effective_manifest.install.launch_after_install.args, ctx)

            return receipt

        except Exception:
            if backups or extracted_into_target:
                ctx.log("Installation failed — restoring previous installation state...")
                self._restore_backups(backups, install_dir, extracted_into_target)
            has_new_os = any(
                (shortcuts, symlinks, path_entries, linux_profile_files, reg_key, desktop_file, icon_file, update_task_name, update_sched_files)
            )
            if has_new_os:
                old_shortcuts = {s.lower() for ex, _ in backups if ex.receipt for s in ex.receipt.shortcuts}
                old_symlinks = {s for ex, _ in backups if ex.receipt for s in ex.receipt.symlinks}
                old_paths = {
                    (p.lower() if ctx.platform == "windows" else p)
                    for ex, _ in backups
                    if ex.receipt
                    for p in ex.receipt.pathEntries
                }
                old_reg_keys = {ex.receipt.uninstallRegistryKey for ex, _ in backups if ex.receipt and ex.receipt.uninstallRegistryKey}
                old_desktops = {ex.receipt.desktopFile for ex, _ in backups if ex.receipt and ex.receipt.desktopFile}
                old_icons = {ex.receipt.iconFile for ex, _ in backups if ex.receipt and ex.receipt.iconFile}
                old_tasks = {ex.receipt.updateTaskName for ex, _ in backups if ex.receipt and ex.receipt.updateTaskName}
                old_scheds = {f for ex, _ in backups if ex.receipt for f in ex.receipt.updateSchedulerFiles}
                old_profs = {f for ex, _ in backups if ex.receipt for f in ex.receipt.linuxProfileFiles}
                has_same_scope_backup = any(
                    ex.receipt and (ex.scope if ex.scope in ("user", "machine") else ctx.scope) == effective_scope
                    for ex, _ in backups
                )
                has_same_scope_user_path_backup = any(
                    ex.receipt
                    and (ex.scope if ex.scope in ("user", "machine") else ctx.scope) == "user"
                    and bool(ex.receipt.pathEntries)
                    for ex, _ in backups
                )
                has_same_scope_user_autoupdate_backup = any(
                    ex.receipt
                    and (ex.scope if ex.scope in ("user", "machine") else ctx.scope) == "user"
                    and bool(ex.receipt.autoUpdateEnabled)
                    for ex, _ in backups
                )
                partial_new = InstallReceipt(
                    appId=effective_manifest.app.id,
                    shortcuts=[s for s in shortcuts if s.lower() not in old_shortcuts],
                    symlinks=[s for s in symlinks if s not in old_symlinks],
                    pathEntries=[
                        p for p in path_entries
                        if (p.lower() if ctx.platform == "windows" else p) not in old_paths
                    ],
                    uninstallRegistryKey="" if reg_key in old_reg_keys else reg_key,
                    desktopFile="" if desktop_file in old_desktops else desktop_file,
                    iconFile="" if icon_file in old_icons else icon_file,
                    updateTaskName="" if update_task_name in old_tasks else update_task_name,
                    updateSchedulerFiles=[f for f in update_sched_files if f not in old_scheds],
                    linuxProfileFiles=[f for f in linux_profile_files if f not in old_profs],
                )
                try:
                    _cleanup_receipt_artifacts(
                        install_dir,
                        partial_new,
                        fallback_app_id=effective_manifest.app.id,
                        scope=effective_scope,
                        platform_name=ctx.platform,
                        log_cb=ctx.log,
                        remove_os_integrations=True,
                        remove_files=False,
                        remove_linux_index=not has_same_scope_backup,
                        remove_scheduler_fallback=False,
                        remove_user_profile_block=(effective_scope == "user" and not has_same_scope_user_path_backup),
                        remove_user_cron=(effective_scope == "user" and not has_same_scope_user_autoupdate_backup),
                    )
                except Exception:
                    pass
            raise
        finally:
            if temp_dl_dir and not delegated_to_child:
                shutil.rmtree(temp_dl_dir, ignore_errors=True)
            if stage_dir:
                shutil.rmtree(stage_dir, ignore_errors=True)
            if rollback_root:
                shutil.rmtree(rollback_root, ignore_errors=True)

    def _copy_runtime_binary(self, src: Path, dst: Path) -> None:
        if os.name == "nt":
            try:
                shutil.copy2(src, dst)
            except PermissionError:
                tmp_old = dst.with_name(f".old-{os.getpid()}-{dst.name}")
                os.replace(dst, tmp_old)
                shutil.copy2(src, dst)
                _spawn_windows_detached_delete(tmp_old, tmp_old.parent, wait_pid=os.getpid())
        else:
            tmp_new = dst.with_name(f".new-{os.getpid()}-{dst.name}")
            shutil.copy2(src, tmp_new)
            os.chmod(tmp_new, 0o755)
            os.replace(tmp_new, dst)

    def _install_uninstaller_and_updater(
        self,
        effective_manifest: PackWrxManifest,
        install_dir: Path,
        installed_files: list[str],
        merged_creds: RuntimeCredentials,
        ctx: InstallContext,
    ) -> tuple[Path | None, Path | None]:
        mode = effective_manifest.uninstaller.mode
        auto_upd_needed = bool(
            effective_manifest.online.enabled and effective_manifest.online.auto_update.enabled
        )

        # Always store sanitized manifest + hooks + assets under .packwrx when uninstaller or online updater is active
        if mode != "none" or effective_manifest.online.enabled:
            meta_dir = install_dir / ".packwrx"
            meta_dir.mkdir(parents=True, exist_ok=True)
            sanitized_manifest = effective_manifest.model_copy(deep=True)
            sanitized_manifest.online.auth = sanitized_manifest.online.auth.sanitized_copy()
            # Keep manifest.install.scope synchronized with installed scope for uninstaller/updater reference
            sanitized_manifest.install.scope = ctx.scope  # type: ignore[assignment]
            (meta_dir / "manifest.json").write_text(sanitized_manifest.to_json(), encoding="utf-8")

            for folder_name in ("hooks", "assets"):
                src_sub = self.bundle_dir / folder_name
                dst_sub = meta_dir / folder_name
                if src_sub.is_dir() and src_sub.resolve() != dst_sub.resolve():
                    shutil.copytree(src_sub, dst_sub, dirs_exist_ok=True)

            cred_path = meta_dir / "credentials.dat"
            if (
                effective_manifest.online.enabled
                and merged_creds.has_any_secret()
                and ctx.persist_remote_credentials
            ):
                cred_blob = seal_secret_payload(
                    merged_creds.to_dict(),
                    scope=ctx.scope,
                    app_id=effective_manifest.app.id,
                )
                if os.name != "nt":
                    tmp_cred = meta_dir / ".credentials.dat.tmp"
                    fd = os.open(tmp_cred, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    try:
                        os.write(fd, cred_blob)
                    finally:
                        os.close(fd)
                    os.replace(tmp_cred, cred_path)
                else:
                    cred_path.write_bytes(cred_blob)
            else:
                cred_path.unlink(missing_ok=True)

        uninstaller_path: Path | None = None
        updater_path: Path | None = None

        base_name = effective_manifest.uninstaller.executable_name or "uninstall"
        upd_base = effective_manifest.online.auto_update.updater_executable_name or "packwrx-updater"
        current_exe = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None

        if ctx.platform == "windows":
            bundled_uninst = self.bundle_dir / "uninstaller" / f"{base_name}.exe"
            bundled_upd = self.bundle_dir / "uninstaller" / f"{upd_base}.exe"

            if mode == "gui" and bundled_uninst.is_file():
                dest = install_dir / f"{base_name}.exe"
                if not (current_exe and dest.exists() and dest.resolve() == current_exe):
                    self._copy_runtime_binary(bundled_uninst, dest)
                installed_files.append(dest.name)
                uninstaller_path = dest
                updater_path = dest
            elif mode != "none":
                ps_script = self._write_windows_script_uninstaller(
                    install_dir, base_name, effective_manifest, ctx.scope
                )
                installed_files.append(ps_script.name)
                uninstaller_path = ps_script

            if auto_upd_needed and updater_path is None and bundled_upd.is_file():
                dest_upd = install_dir / f"{upd_base}.exe"
                if not (current_exe and dest_upd.exists() and dest_upd.resolve() == current_exe):
                    self._copy_runtime_binary(bundled_upd, dest_upd)
                installed_files.append(dest_upd.name)
                updater_path = dest_upd
        else:
            bundled_uninst = self.bundle_dir / "uninstaller" / base_name
            bundled_upd = self.bundle_dir / "uninstaller" / upd_base

            if mode == "gui" and bundled_uninst.is_file():
                dest = install_dir / base_name
                self._copy_runtime_binary(bundled_uninst, dest)
                installed_files.append(dest.name)
                uninstaller_path = dest
                updater_path = dest
            elif mode != "none":
                sh_script = self._write_linux_script_uninstaller(
                    install_dir, base_name, effective_manifest, ctx.scope
                )
                installed_files.append(sh_script.name)
                uninstaller_path = sh_script

            if auto_upd_needed and updater_path is None and bundled_upd.is_file():
                dest_upd = install_dir / upd_base
                self._copy_runtime_binary(bundled_upd, dest_upd)
                installed_files.append(dest_upd.name)
                updater_path = dest_upd

        return uninstaller_path, updater_path

    def _write_windows_script_uninstaller(
        self,
        install_dir: Path,
        base_name: str,
        manifest: PackWrxManifest,
        scope: str,
    ) -> Path:
        ps_script = install_dir / f"{base_name}.ps1"
        reg_hive = "LocalMachine" if scope == "machine" else "CurrentUser"
        reg_subkey = (
            "SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Environment"
            if scope == "machine"
            else "Environment"
        )
        close_stems: list[str] = []
        for proc_name in manifest.payload.close_processes:
            stem = Path(proc_name).stem.strip()
            if stem and stem not in close_stems:
                close_stems.append(stem)
        stop_proc_lines = []
        if close_stems:
            proc_list_ps = ", ".join("'" + s.replace("'", "''") + "'" for s in close_stems)
            stop_proc_lines = [
                f"foreach ($procName in @({proc_list_ps})) {{",
                "  Get-Process -Name $procName -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue",
                "}",
                "Start-Sleep -Milliseconds 300",
            ]
        ps_script.write_text(
            "\n".join(
                [
                    "$ErrorActionPreference = 'SilentlyContinue'",
                    "$dir = $PSScriptRoot",
                    *stop_proc_lines,
                    "$receiptPath = Join-Path $dir '.hdw-install.json'",
                    "if (Test-Path -LiteralPath $receiptPath) {",
                    "  $r = Get-Content -LiteralPath $receiptPath -Raw | ConvertFrom-Json",
                    "  if ($r.updateTaskName) { schtasks.exe /Delete /TN $r.updateTaskName /F | Out-Null }",
                    "  foreach ($sc in @($r.shortcuts)) { if ($sc -and (Test-Path -LiteralPath $sc)) { Remove-Item -LiteralPath $sc -Force } }",
                    "  $peList = @($r.pathEntries | Where-Object { $_ } | ForEach-Object { $_.TrimEnd('\\/').ToLowerInvariant() })",
                    "  if ($peList.Count -gt 0) {",
                    f"    $rkEnv = [Microsoft.Win32.Registry]::{reg_hive}.OpenSubKey('{reg_subkey}', $true)",
                    "    if ($null -ne $rkEnv) {",
                    "      try {",
                    "        $raw = $rkEnv.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)",
                    "        if ($raw) {",
                    "          $keptParts = @($raw -split ';' | Where-Object { $_ -and ($peList -notcontains $_.TrimEnd('\\/').ToLowerInvariant()) })",
                    "          $removed = @($raw -split ';' | Where-Object { $_ -and ($peList -contains $_.TrimEnd('\\/').ToLowerInvariant()) }).Count -gt 0",
                    "          if ($removed) {",
                    "            $kept = $keptParts -join ';'",
                    "            $rkEnv.SetValue('Path', $kept, [Microsoft.Win32.RegistryValueKind]::ExpandString)",
                    "            Add-Type -Namespace PackWrx -Name NativeMethods -MemberDefinition '[DllImport(\"user32.dll\", SetLastError = true, CharSet = CharSet.Auto)] public static extern IntPtr SendMessageTimeout(IntPtr hWnd, uint Msg, UIntPtr wParam, string lParam, uint fuFlags, uint uTimeout, out UIntPtr lpdwResult);' -ErrorAction SilentlyContinue",
                    "            $res = [UIntPtr]::Zero",
                    "            [PackWrx.NativeMethods]::SendMessageTimeout([IntPtr]0xffff, 0x001A, [UIntPtr]::Zero, 'Environment', 2, 5000, [ref]$res) | Out-Null",
                    "          }",
                    "        }",
                    "      } finally {",
                    "        $rkEnv.Close()",
                    "      }",
                    "    }",
                    "  }",
                    "  if ($r.uninstallRegistryKey) {",
                    "    $rk = $r.uninstallRegistryKey -replace '^HKCU\\\\', 'HKCU:\\' -replace '^HKLM\\\\', 'HKLM:\\'",
                    "    if (Test-Path -LiteralPath $rk) { Remove-Item -LiteralPath $rk -Force }",
                    "  }",
                    "  foreach ($f in @($r.files)) {",
                    "    $fp = Join-Path $dir $f",
                    "    if ((Test-Path -LiteralPath $fp) -and ($fp -ne $PSCommandPath)) { Remove-Item -LiteralPath $fp -Force }",
                    "  }",
                    "}",
                    "Remove-Item -LiteralPath (Join-Path $dir '.packwrx') -Recurse -Force",
                    "Remove-Item -LiteralPath $receiptPath -Force",
                    "Get-ChildItem -LiteralPath $dir -Recurse -File -Filter '.old-*' -Force | Remove-Item -Force",
                    "Get-ChildItem -LiteralPath $dir -Recurse -Directory -Force | Sort-Object { $_.FullName.Length } -Descending | ForEach-Object { if (-not (Get-ChildItem -LiteralPath $_.FullName -Force)) { Remove-Item -LiteralPath $_.FullName -Force } }",
                    "$exeLit = $PSCommandPath -replace \"'\", \"''\"",
                    "$dirLit = $dir -replace \"'\", \"''\"",
                    f"$delTemplate = @'\n{_build_windows_self_delete_ps('__EXE__', '__DIR__')}\n'@",
                    "$delCmd = $delTemplate.Replace('__EXE__', $exeLit).Replace('__DIR__', $dirLit)",
                    "$b64 = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($delCmd))",
                    "$parentDir = Split-Path -Parent $dir",
                    "Start-Process powershell.exe -WindowStyle Hidden -WorkingDirectory $parentDir -ArgumentList @('-NoProfile','-NonInteractive','-EncodedCommand',$b64)",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return ps_script

    def _write_linux_script_uninstaller(
        self,
        install_dir: Path,
        base_name: str,
        manifest: PackWrxManifest,
        scope: str,
    ) -> Path:
        sh_script = install_dir / f"{base_name}.sh"
        safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", manifest.app.id)
        sh_script.write_text(
            "\n".join(
                [
                    "#!/usr/bin/env bash",
                    "set -euo pipefail",
                    'DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"',
                    'RECEIPT="$DIR/.hdw-install.json"',
                    'if [[ -f "$RECEIPT" ]] && command -v python3 >/dev/null 2>&1; then',
                    '  python3 - "$DIR" "$RECEIPT" <<\'PY\'',
                    "import json, pathlib, re, subprocess, shutil, sys",
                    "d, rp = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])",
                    "r = json.loads(rp.read_text(encoding='utf-8'))",
                    "scope = r.get('scope', 'user')",
                    "app_id = r.get('appId', '')",
                    "sched_files = r.get('updateSchedulerFiles', [])",
                    "if shutil.which('systemctl'):",
                    "    flag = [] if scope == 'machine' else ['--user']",
                    "    for sf in sched_files:",
                    "        if str(sf).endswith('.timer'):",
                    "            subprocess.run(['systemctl', *flag, 'disable', '--now', pathlib.Path(sf).name], check=False)",
                    "for sf in sched_files:",
                    "    if sf: pathlib.Path(sf).unlink(missing_ok=True)",
                    "for pf in r.get('linuxProfileFiles', []):",
                    "    if pf: pathlib.Path(pf).unlink(missing_ok=True)",
                    "if scope == 'user' and app_id:",
                    "    prof = pathlib.Path.home() / '.profile'",
                    "    if prof.is_file():",
                    "        txt = prof.read_text(encoding='utf-8')",
                    "        bm, em = f'# >>> packwrx:{app_id} >>>', f'# <<< packwrx:{app_id} <<<'",
                    "        if bm in txt and em in txt:",
                    "            prof.write_text(re.sub(rf'\\n?{re.escape(bm)}[\\s\\S]*?{re.escape(em)}\\n?', '\\n', txt).lstrip('\\n'), encoding='utf-8')",
                    "if app_id:",
                    "    cron_bin = shutil.which('crontab')",
                    "    marker = f'# packwrx-updater:{app_id}'",
                    "    if scope == 'user' and cron_bin:",
                    "        cur = subprocess.run([cron_bin, '-l'], capture_output=True, text=True, check=False)",
                    "        if cur.returncode == 0 and marker in (cur.stdout or ''):",
                    "            kept = [ln for ln in cur.stdout.splitlines() if marker not in ln]",
                    "            subprocess.run([cron_bin, '-'], input=('\\n'.join(kept) + '\\n') if kept else '', text=True, capture_output=True, check=False)",
                    f"    idx_name = '{safe_id}.json'",
                    "    idx_p = (pathlib.Path('/var/lib/packwrx/installed') if scope == 'machine' else pathlib.Path.home() / '.local/share/packwrx/installed') / idx_name",
                    "    idx_p.unlink(missing_ok=True)",
                    "for s in r.get('symlinks', []):",
                    "    p = pathlib.Path(s)",
                    "    if p.is_symlink() or p.is_file(): p.unlink(missing_ok=True)",
                    "for k in ('desktopFile', 'iconFile'):",
                    "    v = r.get(k)",
                    "    if v: pathlib.Path(v).unlink(missing_ok=True)",
                    "for f in r.get('files', []):",
                    "    t = d / f",
                    "    if t.is_file() or t.is_symlink(): t.unlink(missing_ok=True)",
                    "PY",
                    "fi",
                    'rm -rf "$DIR/.packwrx" "$RECEIPT" "$DIR/' + f"{base_name}.sh" + '"',
                    'find "$DIR" -depth -type d -empty -delete 2>/dev/null || true',
                    'rmdir "$DIR" 2>/dev/null || true',
                    "",
                ]
            ),
            encoding="utf-8",
        )
        os.chmod(sh_script, 0o755)
        return sh_script

    def _configure_windows(
        self,
        manifest: PackWrxManifest,
        install_dir: Path,
        main_exe: Path,
        uninstaller_path: Path | None,
        updater_path: Path | None,
        bundled_icon: Path | None,
        installed_files: list[str],
        ctx: InstallContext,
    ) -> tuple[list[str], list[str], str]:
        shortcuts: list[str] = []
        path_entries: list[str] = []
        scope = ctx.scope

        icon_for_shortcut: Path | None = None
        if bundled_icon and bundled_icon.suffix.lower() == ".ico" and bundled_icon.is_file():
            installed_icon = install_dir / ".packwrx" / "assets" / bundled_icon.name
            if installed_icon.is_file():
                icon_for_shortcut = installed_icon
        if icon_for_shortcut is None and main_exe.is_file():
            icon_for_shortcut = main_exe

        sc = manifest.install.shortcuts
        if sc.start_menu and os.name == "nt":
            if scope == "machine":
                start_menu_root = (
                    Path(os.environ.get("ProgramData") or "C:\\ProgramData")
                    / "Microsoft"
                    / "Windows"
                    / "Start Menu"
                    / "Programs"
                )
            else:
                start_menu_root = (
                    Path(os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming"))
                    / "Microsoft"
                    / "Windows"
                    / "Start Menu"
                    / "Programs"
                )
            folder = start_menu_root / (sc.start_menu_folder or manifest.app.name)
            if main_exe.is_file():
                lnk = create_windows_shortcut(
                    folder / f"{manifest.app.effective_display_name}.lnk",
                    main_exe,
                    install_dir,
                    description=manifest.app.tagline or manifest.app.description,
                    icon_path=icon_for_shortcut,
                )
                shortcuts.append(str(lnk))

            if manifest.online.enabled and manifest.online.auto_update.enabled and updater_path and updater_path.suffix.lower() == ".exe":
                upd_lnk = create_windows_shortcut(
                    folder / f"Check for {manifest.app.name} Updates.lnk",
                    updater_path,
                    install_dir,
                    description=f"Check for updates to {manifest.app.effective_display_name}",
                    icon_path=icon_for_shortcut,
                    arguments=f'--update-ui --dir "{install_dir}"',
                )
                shortcuts.append(str(upd_lnk))

            if (manifest.packages or manifest.online.enabled) and uninstaller_path and uninstaller_path.suffix.lower() == ".exe":
                mlnk = create_windows_shortcut(
                    folder / f"{manifest.app.name} Maintenance.lnk",
                    uninstaller_path,
                    install_dir,
                    description=f"Modify, update, or uninstall {manifest.app.effective_display_name}",
                    icon_path=icon_for_shortcut,
                    arguments=f'--maintenance --dir "{install_dir}"',
                )
                shortcuts.append(str(mlnk))

            if uninstaller_path and uninstaller_path.suffix.lower() == ".exe":
                ulnk = create_windows_shortcut(
                    folder / f"Uninstall {manifest.app.name}.lnk",
                    uninstaller_path,
                    install_dir,
                    description=f"Uninstall {manifest.app.effective_display_name}",
                    icon_path=icon_for_shortcut,
                    arguments=f'--uninstall --dir "{install_dir}"',
                )
                shortcuts.append(str(ulnk))

        if sc.desktop and ctx.create_desktop_shortcut and main_exe.is_file() and os.name == "nt":
            if scope == "machine":
                desktop_dir = Path(os.environ.get("PUBLIC") or "C:\\Users\\Public") / "Desktop"
            else:
                desktop_dir = Path(os.environ.get("USERPROFILE") or str(Path.home())) / "Desktop"
            dlnk = create_windows_shortcut(
                desktop_dir / f"{manifest.app.effective_display_name}.lnk",
                main_exe,
                install_dir,
                description=manifest.app.tagline or manifest.app.description,
                icon_path=icon_for_shortcut,
            )
            shortcuts.append(str(dlnk))

        if manifest.install.add_to_path.enabled and ctx.add_to_path:
            subdirs = manifest.install.add_to_path.subdirs
            if subdirs:
                targets = [install_dir / s for s in subdirs if (install_dir / s).is_dir()]
            else:
                targets = [install_dir] if install_dir.is_dir() else []
            if targets:
                path_entries = add_windows_path(targets, scope=scope)

        total_bytes = sum(
            (install_dir / rel).stat().st_size for rel in set(installed_files) if (install_dir / rel).is_file()
        )
        est_kb = manifest.install.estimated_size_kb or max(1, total_bytes // 1024)

        if uninstaller_path and uninstaller_path.suffix.lower() == ".exe":
            uninst_cmd = f'"{uninstaller_path}"'
            quiet_cmd = f'"{uninstaller_path}" --uninstall --silent'
            modify_cmd: str | None = f'"{uninstaller_path}" --maintenance --dir "{install_dir}"'
        elif uninstaller_path and uninstaller_path.suffix.lower() == ".ps1":
            uninst_cmd = f'powershell.exe -ExecutionPolicy Bypass -File "{uninstaller_path}"'
            quiet_cmd = uninst_cmd
            modify_cmd = None
        else:
            uninst_cmd = f'cmd.exe /c rmdir /s /q "{install_dir}"'
            quiet_cmd = uninst_cmd
            modify_cmd = None

        reg_key = register_windows_uninstall(
            manifest=manifest,
            install_dir=install_dir,
            uninstaller_cmd=uninst_cmd,
            quiet_uninstall_cmd=quiet_cmd,
            display_icon=icon_for_shortcut,
            estimated_kb=est_kb,
            scope=scope,
            modify_cmd=modify_cmd,
        )
        return shortcuts, path_entries, reg_key

    def refresh_os_integration(
        self,
        effective_manifest: PackWrxManifest,
        install_dir: Path,
        old_receipt: InstallReceipt | None,
        installed_files: list[str],
        ctx: InstallContext,
    ) -> tuple[list[str], list[str], list[str], str, str, str, list[str]]:
        """Re-apply shortcuts, symlinks, PATH entries, and uninstall metadata for an existing install."""
        main_rel = effective_manifest.payload.executable_for_platform(ctx.platform)
        main_exe = install_dir / main_rel
        uninstaller_path = (
            Path(old_receipt.uninstallerPath)
            if old_receipt and old_receipt.uninstallerPath and Path(old_receipt.uninstallerPath).is_file()
            else None
        )
        updater_path = (
            Path(old_receipt.updaterPath)
            if old_receipt and old_receipt.updaterPath and Path(old_receipt.updaterPath).is_file()
            else None
        )
        bundled_icon = self._resolve_bundled_asset(effective_manifest.branding.icon)

        shortcuts: list[str] = []
        symlinks: list[str] = []
        path_entries: list[str] = []
        reg_key = ""
        desktop_file = ""
        icon_file = ""
        linux_profile_files: list[str] = []

        if ctx.platform == "windows":
            shortcuts, path_entries, reg_key = self._configure_windows(
                manifest=effective_manifest,
                install_dir=install_dir,
                main_exe=main_exe,
                uninstaller_path=uninstaller_path,
                updater_path=updater_path,
                bundled_icon=bundled_icon,
                installed_files=installed_files,
                ctx=ctx,
            )
        else:
            symlinks, path_entries, desktop_file, icon_file = install_linux_desktop_integration(
                manifest=effective_manifest,
                install_dir=install_dir,
                icon_source=bundled_icon,
                add_to_path=ctx.add_to_path,
                log_cb=ctx.log,
                scope=ctx.scope,
            )
            linux_profile_files = [
                pe for pe in path_entries if pe.endswith(".sh") and "profile.d" in pe
            ]

        return shortcuts, symlinks, path_entries, reg_key, desktop_file, icon_file, linux_profile_files

    def run_framework_update(
        self,
        install_dir: str | Path,
        platform_name: str | None = None,
        log_cb=None,
    ) -> InstallReceipt:
        """Update only the PackWrx runtime/maintenance framework in install_dir without touching app payload."""
        inst_dir = Path(install_dir).resolve()
        receipt = InstallReceipt.load(inst_dir)
        if receipt is None:
            raise RuntimeError(f"Install receipt not found at {inst_dir / RECEIPT_FILENAME}")
        if receipt.appId and receipt.appId != self.manifest.app.id:
            raise RuntimeError(
                f"Framework installer app ID '{self.manifest.app.id}' does not match installed app '{receipt.appId}'."
            )

        plat = platform_name or receipt.platform or ("windows" if os.name == "nt" else "linux")
        effective_scope = receipt.scope if receipt.scope in ("user", "machine") else self.manifest.install.scope
        installed_app_ver = receipt.version or self.manifest.app.version

        def _emit(msg: str) -> None:
            if log_cb:
                log_cb(msg)

        with acquire_install_lock(self.manifest.app.id, scope=effective_scope):
            _emit(f"Updating PackWrx framework to v{__version__} for {receipt.appName or self.manifest.app.effective_display_name}...")
            _cleanup_stale_old_binaries(inst_dir)

            # Preserve installed app version & scope so the refreshed Maintenance Tool still detects pending app updates.
            meta_dir = inst_dir / ".packwrx"
            meta_dir.mkdir(parents=True, exist_ok=True)
            updated_manifest = self.manifest.model_copy(deep=True)
            updated_manifest.app.version = installed_app_ver
            updated_manifest.install.scope = effective_scope  # type: ignore[assignment]
            updated_manifest.online.auth = updated_manifest.online.auth.sanitized_copy()
            (meta_dir / "manifest.json").write_text(updated_manifest.to_json(), encoding="utf-8")

            for folder_name in ("hooks", "assets"):
                src_sub = self.bundle_dir / folder_name
                dst_sub = meta_dir / folder_name
                if src_sub.is_dir() and src_sub.resolve() != dst_sub.resolve():
                    shutil.copytree(src_sub, dst_sub, dirs_exist_ok=True)

            # Deploy updated uninstaller / updater helper binaries (preserves credentials.dat untouched).
            mode = updated_manifest.uninstaller.mode
            auto_upd_needed = bool(
                updated_manifest.online.enabled and updated_manifest.online.auto_update.enabled
            )
            base_name = updated_manifest.uninstaller.executable_name or "uninstall"
            upd_base = updated_manifest.online.auto_update.updater_executable_name or "packwrx-updater"
            current_exe = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None
            new_files = list(receipt.files)
            uninstaller_path = Path(receipt.uninstallerPath) if receipt.uninstallerPath else None
            updater_path = Path(receipt.updaterPath) if receipt.updaterPath else None

            if plat == "windows":
                bundled_uninst = self.bundle_dir / "uninstaller" / f"{base_name}.exe"
                bundled_upd = self.bundle_dir / "uninstaller" / f"{upd_base}.exe"
                if mode == "gui" and bundled_uninst.is_file():
                    dest = inst_dir / f"{base_name}.exe"
                    if not (current_exe and dest.exists() and dest.resolve() == current_exe):
                        self._copy_runtime_binary(bundled_uninst, dest)
                    if dest.name not in new_files:
                        new_files.append(dest.name)
                    uninstaller_path = dest
                    updater_path = dest
                if auto_upd_needed and (mode != "gui" or uninstaller_path is None) and bundled_upd.is_file():
                    dest_upd = inst_dir / f"{upd_base}.exe"
                    if not (current_exe and dest_upd.exists() and dest_upd.resolve() == current_exe):
                        self._copy_runtime_binary(bundled_upd, dest_upd)
                    if dest_upd.name not in new_files:
                        new_files.append(dest_upd.name)
                    updater_path = dest_upd
            else:
                bundled_uninst = self.bundle_dir / "uninstaller" / base_name
                bundled_upd = self.bundle_dir / "uninstaller" / upd_base
                if mode == "gui" and bundled_uninst.is_file():
                    dest = inst_dir / base_name
                    self._copy_runtime_binary(bundled_uninst, dest)
                    if dest.name not in new_files:
                        new_files.append(dest.name)
                    uninstaller_path = dest
                    updater_path = dest
                if auto_upd_needed and (mode != "gui" or uninstaller_path is None) and bundled_upd.is_file():
                    dest_upd = inst_dir / upd_base
                    self._copy_runtime_binary(bundled_upd, dest_upd)
                    if dest_upd.name not in new_files:
                        new_files.append(dest_upd.name)
                    updater_path = dest_upd

            interim_receipt = InstallReceipt(
                **{
                    **receipt.__dict__,
                    "packwrxVersion": __version__,
                    "uninstallerPath": str(uninstaller_path) if uninstaller_path else "",
                    "updaterPath": str(updater_path) if updater_path else "",
                    "files": sorted(set(new_files)),
                }
            )
            add_to_path = bool(receipt.pathEntries)
            desktop_sc = any(Path(s).parent.name.lower() == "desktop" for s in receipt.shortcuts)
            ctx = InstallContext(
                manifest=updated_manifest,
                bundle_dir=self.bundle_dir,
                install_dir=inst_dir,
                selected_components=set(receipt.selectedComponents or []),
                is_silent=True,
                add_to_path=add_to_path,
                create_desktop_shortcut=desktop_sc,
                platform=plat,
                scope=effective_scope,
                enable_auto_update=bool(receipt.autoUpdateEnabled),
                replace_existing_confirmed=True,
                installed_files=list(interim_receipt.files),
                log_callback=log_cb,
            )
            (
                shortcuts,
                symlinks,
                path_entries,
                reg_key,
                desktop_file,
                icon_file,
                linux_profile_files,
            ) = self.refresh_os_integration(
                effective_manifest=updated_manifest,
                install_dir=inst_dir,
                old_receipt=interim_receipt,
                installed_files=list(interim_receipt.files),
                ctx=ctx,
            )

            updated_receipt = InstallReceipt(
                **{
                    **interim_receipt.__dict__,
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

            if plat == "windows":
                _normalize_windows_install_acls(inst_dir, log_cb=log_cb)
            elif plat == "linux":
                if effective_scope == "machine":
                    _normalize_linux_machine_metadata(inst_dir)
                write_linux_install_index(updated_receipt)

            _emit(f"PackWrx framework updated cleanly to v{__version__}.")
            return updated_receipt

    def launch_installed_app(self, main_exe: Path, args: list[str], ctx: InstallContext) -> None:
        ctx.log(f"Launching {main_exe}...")
        try:
            if os.name == "nt":
                flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                subprocess.Popen(
                    [str(main_exe), *args],
                    cwd=str(main_exe.parent),
                    creationflags=flags,
                    close_fds=True,
                )
            else:
                subprocess.Popen(
                    [str(main_exe), *args],
                    cwd=str(main_exe.parent),
                    start_new_session=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
        except Exception as exc:
            ctx.log(f"Warning: failed to launch {main_exe}: {exc}")


class UninstallEngine:
    """Executes clean removal based on .hdw-install.json receipt."""

    def __init__(self, manifest: PackWrxManifest, bundle_dir: str | Path, install_dir: str | Path) -> None:
        self.manifest = manifest
        self.bundle_dir = Path(bundle_dir)
        self.install_dir = Path(install_dir)
        self.hooks, _ = load_hooks(manifest, self.bundle_dir)

    def run_uninstall(self, ctx: InstallContext) -> None:
        try:
            receipt = InstallReceipt.load(self.install_dir)
        except Exception:
            receipt = None
        scope = receipt.scope if receipt and receipt.scope else ctx.scope
        ctx.scope = scope
        with acquire_install_lock(self.manifest.app.id, scope=scope):
            self._run_uninstall_locked(ctx, receipt, scope)

    def _run_uninstall_locked(
        self,
        ctx: InstallContext,
        receipt: InstallReceipt | None,
        scope: str,
    ) -> None:
        ctx.log(f"Uninstalling {self.manifest.app.effective_display_name}...")
        if os.name == "nt" and self.install_dir.is_dir():
            try:
                cwd = Path.cwd().resolve()
                resolved_inst = self.install_dir.resolve()
                if cwd == resolved_inst or resolved_inst in cwd.parents:
                    os.chdir(resolved_inst.parent)
            except OSError:
                pass
        ctx.set_progress(10, "Stopping running application processes...")
        close_running_processes(
            self.manifest.payload.close_processes,
            install_dir=self.install_dir,
            log_cb=ctx.log,
        )

        ctx.set_progress(25, "Running pre-uninstall hooks...")
        self.hooks.before_uninstall(ctx)

        if receipt:
            ctx.set_progress(45, "Removing scheduled updates, shortcuts, PATH, and tracked files...")
            _cleanup_receipt_artifacts(
                self.install_dir,
                receipt,
                fallback_app_id=self.manifest.app.id,
                scope=scope,
                platform_name=ctx.platform,
                log_cb=ctx.log,
            )
        else:
            unregister_update_scheduler(
                self.manifest.app.id,
                scope=scope,
                platform_name=ctx.platform,
                log_cb=ctx.log,
            )
            if ctx.platform == "linux":
                remove_linux_path_integration(self.manifest.app.id, (), scope=scope)
                remove_linux_install_index(self.manifest.app.id, scope=scope)
            elif ctx.platform == "windows":
                unregister_windows_uninstall(
                    f"{'HKLM' if scope == 'machine' else 'HKCU'}\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{self.manifest.app.id}"
                )

        # Remove .hdw-install.json, stale .old-* binaries, and .packwrx metadata
        _cleanup_stale_old_binaries(self.install_dir)
        receipt_path = self.install_dir / RECEIPT_FILENAME
        if receipt_path.is_file():
            try:
                receipt_path.unlink()
            except OSError:
                pass
        meta_dir = self.install_dir / ".packwrx"
        if meta_dir.is_dir():
            shutil.rmtree(meta_dir, ignore_errors=True)

        # Prune empty subdirectories bottom-up
        if self.install_dir.is_dir():
            for sub in sorted(self.install_dir.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                if sub.is_dir() and not any(sub.iterdir()):
                    try:
                        sub.rmdir()
                    except OSError:
                        pass

        ctx.set_progress(90, "Running post-uninstall hooks...")
        self.hooks.after_uninstall(ctx)

        # Clean up install_dir (defer self-delete until process exit via atexit + Wait-Process)
        exe_path = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None
        if getattr(sys, "frozen", False) and os.name == "nt" and exe_path is not None and self.install_dir.resolve() in exe_path.parents:
            target_dir = self.install_dir
            parent_pid = os.getpid()

            def _spawn_self_delete_on_exit() -> None:
                ps_script = _build_windows_self_delete_ps(exe_path, target_dir, wait_pid=parent_pid)
                b64 = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
                ps_exe = shutil.which("powershell") or "powershell.exe"
                parent_cwd = target_dir.parent if target_dir.parent.is_dir() else Path(tempfile.gettempdir())
                try:
                    subprocess.Popen(
                        [ps_exe, "-NoProfile", "-NonInteractive", "-EncodedCommand", b64],
                        cwd=str(parent_cwd),
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        close_fds=True,
                        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
                    )
                except OSError:
                    pass

            atexit.register(_spawn_self_delete_on_exit)
        else:
            if self.install_dir.is_dir() and not any(self.install_dir.iterdir()):
                try:
                    self.install_dir.rmdir()
                except OSError:
                    pass

        ctx.set_progress(100, "Uninstall complete.")
        ctx.log("Uninstall complete.")
