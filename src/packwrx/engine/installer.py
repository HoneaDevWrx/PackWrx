"""Core installation and uninstallation engines for PackWrx."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from packwrx import __version__
from packwrx.engine.archive import extract_archive, verify_sha256
from packwrx.engine.dependencies import DependencyStatus, evaluate_dependencies
from packwrx.engine.hooks import InstallContext, load_hooks
from packwrx.engine.os_integration import (
    add_windows_user_path,
    cleanup_legacy_inno_files,
    close_running_processes,
    create_windows_shortcut,
    default_install_dir,
    install_linux_desktop_integration,
    register_windows_uninstall,
    remove_windows_user_path,
    unregister_windows_uninstall,
)
from packwrx.engine.receipt import RECEIPT_FILENAME, InstallReceipt
from packwrx.schema.manifest import PackWrxManifest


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

    def run_install(self, ctx: InstallContext, launch_after: bool = False) -> InstallReceipt:
        install_dir = ctx.install_dir
        install_dir.mkdir(parents=True, exist_ok=True)
        ctx.log(f"Installing {self.manifest.app.effective_display_name} v{self.manifest.app.version} to {install_dir}")
        ctx.set_progress(5, "Checking running processes...")

        close_running_processes(
            self.manifest.payload.close_processes,
            install_dir=install_dir,
            log_cb=ctx.log,
        )

        if self.manifest.install.cleanup_legacy_inno:
            cleanup_legacy_inno_files(install_dir, log_cb=ctx.log)

        ctx.set_progress(12, "Running pre-install hooks...")
        self.hooks.before_install(ctx)

        payload_archive = self._resolve_payload_archive()
        if self.manifest.payload.sha256:
            ctx.set_progress(16, "Verifying payload SHA-256 checksum...")
            verify_sha256(payload_archive, self.manifest.payload.sha256)

        ctx.set_progress(20, "Extracting application files...")

        def on_extract_progress(idx: int, total: int, current_file: str) -> None:
            pct = 20 + int((idx / max(1, total)) * 55)
            ctx.set_progress(pct, f"Extracting {current_file}")

        installed_files = extract_archive(payload_archive, install_dir, progress_cb=on_extract_progress)

        for comp in self.manifest.packages:
            if not comp.required and comp.id not in ctx.selected_components:
                continue
            if comp.archive_path:
                comp_arch = self._resolve_bundle_file(comp.archive_path)
                if comp_arch and comp_arch.is_file():
                    ctx.log(f"Installing component: {comp.name}")
                    installed_files.extend(extract_archive(comp_arch, install_dir, subpath=comp.subpath))

        ctx.installed_files = installed_files
        ctx.set_progress(78, "Running post-extract hooks...")
        self.hooks.after_extract(ctx)

        # Install bundled uninstaller if present in bundle
        uninstaller_path = self._install_uninstaller(install_dir, installed_files, ctx)

        # OS Integration (shortcuts, PATH, Registry or .desktop)
        ctx.set_progress(86, "Configuring shortcuts and system integration...")
        shortcuts: list[str] = []
        symlinks: list[str] = []
        path_entries: list[str] = []
        reg_key = ""
        desktop_file = ""
        icon_file = ""

        main_rel = self.manifest.payload.executable_for_platform(ctx.platform)
        main_exe = install_dir / main_rel
        bundled_icon = self._resolve_bundled_asset(self.manifest.branding.icon)

        if ctx.platform == "windows":
            shortcuts, path_entries, reg_key = self._configure_windows(
                install_dir=install_dir,
                main_exe=main_exe,
                uninstaller_path=uninstaller_path,
                bundled_icon=bundled_icon,
                installed_files=installed_files,
                ctx=ctx,
            )
        else:
            symlinks, path_entries, desktop_file, icon_file = install_linux_desktop_integration(
                manifest=self.manifest,
                install_dir=install_dir,
                icon_source=bundled_icon,
                add_to_path=ctx.add_to_path,
                log_cb=ctx.log,
            )

        # Write install receipt so app updater & uninstaller know exact state
        ctx.set_progress(93, "Writing installation receipt...")
        receipt = InstallReceipt(
            schemaVersion=1,
            installer="packwrx",
            packwrxVersion=__version__,
            appId=self.manifest.app.id,
            appName=self.manifest.app.effective_display_name,
            version=self.manifest.app.version,
            platform=ctx.platform,
            installDir=str(install_dir),
            mainExecutable=main_rel,
            uninstallerPath=str(uninstaller_path) if uninstaller_path else "",
            files=sorted(set(installed_files)),
            shortcuts=shortcuts,
            symlinks=symlinks,
            pathEntries=path_entries,
            uninstallRegistryKey=reg_key,
            desktopFile=desktop_file,
            iconFile=icon_file,
        )
        receipt.save(install_dir)

        ctx.set_progress(96, "Running post-install hooks...")
        self.hooks.after_install(ctx)

        ctx.set_progress(100, "Installation complete.")
        ctx.log("Installation completed successfully.")

        should_launch = launch_after or (ctx.is_autoupdate and self.manifest.install.autoupdate_relaunch)
        if should_launch and main_exe.is_file():
            self.launch_installed_app(main_exe, self.manifest.install.launch_after_install.args, ctx)

        return receipt

    def _resolve_payload_archive(self) -> Path:
        bundled_dir = self.bundle_dir / "payload"
        if bundled_dir.is_dir():
            for ext in ("*.7z", "*.zip", "*.tar.gz"):
                matches = list(bundled_dir.glob(ext))
                if matches:
                    return matches[0]
        if self.manifest.payload.archive_path:
            p = self._resolve_bundle_file(self.manifest.payload.archive_path)
            if p and p.is_file():
                return p
        raise FileNotFoundError(f"Could not locate payload archive inside {self.bundle_dir}")

    def _resolve_bundle_file(self, rel_or_abs: str) -> Path | None:
        p = Path(rel_or_abs)
        if p.is_file():
            return p
        for cand in (
            self.bundle_dir / rel_or_abs,
            self.bundle_dir / "payload" / p.name,
            self.bundle_dir / "assets" / p.name,
        ):
            if cand.is_file():
                return cand
        return None

    def _resolve_bundled_asset(self, rel_or_abs: str | None) -> Path | None:
        if not rel_or_abs:
            return None
        return self._resolve_bundle_file(rel_or_abs)

    def _install_uninstaller(
        self,
        install_dir: Path,
        installed_files: list[str],
        ctx: InstallContext,
    ) -> Path | None:
        mode = self.manifest.uninstaller.mode
        if mode == "none":
            return None

        # Copy manifest + hooks + assets into hidden .packwrx metadata dir inside install_dir so GUI uninstaller works standalone
        meta_dir = install_dir / ".packwrx"
        meta_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.bundle_dir / "manifest.json", meta_dir / "manifest.json")
        if (self.bundle_dir / "hooks").is_dir():
            shutil.copytree(self.bundle_dir / "hooks", meta_dir / "hooks", dirs_exist_ok=True)
        if (self.bundle_dir / "assets").is_dir():
            shutil.copytree(self.bundle_dir / "assets", meta_dir / "assets", dirs_exist_ok=True)

        base_name = self.manifest.uninstaller.executable_name or "uninstall"
        if ctx.platform == "windows":
            bundled_uninst = self.bundle_dir / "uninstaller" / f"{base_name}.exe"
            if mode == "gui" and bundled_uninst.is_file():
                dest = install_dir / f"{base_name}.exe"
                shutil.copy2(bundled_uninst, dest)
                installed_files.append(dest.name)
                return dest
            ps_script = install_dir / f"{base_name}.ps1"
            ps_script.write_text(
                "\n".join([
                    "param([switch]$Silent)",
                    "$ErrorActionPreference = 'SilentlyContinue'",
                    "$dir = $PSScriptRoot",
                    "$receiptPath = Join-Path $dir '.hdw-install.json'",
                    "if (Test-Path $receiptPath) {",
                    "  $r = Get-Content $receiptPath -Raw | ConvertFrom-Json",
                    "  foreach ($sc in @($r.shortcuts)) { if ($sc -and (Test-Path $sc)) { Remove-Item $sc -Force } }",
                    "  foreach ($pe in @($r.pathEntries)) {",
                    "    if ($pe) {",
                    "      $cur = [Environment]::GetEnvironmentVariable('Path', 'User')",
                    "      if ($cur) {",
                    "        $kept = ($cur -split ';' | Where-Object { $_ -and $_.TrimEnd('\\/') -ne $pe.TrimEnd('\\/') }) -join ';'",
                    "        [Environment]::SetEnvironmentVariable('Path', $kept, 'User')",
                    "      }",
                    "    }",
                    "  }",
                    "  if ($r.uninstallRegistryKey) {",
                    "    $rk = $r.uninstallRegistryKey -replace '^HKCU\\\\', 'HKCU:\\'",
                    "    if (Test-Path $rk) { Remove-Item $rk -Force }",
                    "  }",
                    "  foreach ($f in @($r.files)) {",
                    "    $fp = Join-Path $dir $f",
                    "    if ((Test-Path $fp) -and ($fp -ne $PSCommandPath)) { Remove-Item $fp -Force }",
                    "  }",
                    "}",
                    "Remove-Item (Join-Path $dir '.packwrx') -Recurse -Force",
                    "Remove-Item $receiptPath -Force",
                    "Get-ChildItem -Path $dir -Recurse -Directory -Force | Sort-Object { $_.FullName.Length } -Descending | ForEach-Object { if (-not (Get-ChildItem -Path $_.FullName -Force)) { Remove-Item $_.FullName -Force } }",
                    "Start-Process cmd.exe -WindowStyle Hidden -ArgumentList \"/c ping 127.0.0.1 -n 3 >nul & del /f /q `\"$PSCommandPath`\" & rmdir `\"$dir`\"\"",
                    "",
                ]),
                encoding="utf-8",
            )
            installed_files.append(ps_script.name)
            return ps_script

        bundled_uninst = self.bundle_dir / "uninstaller" / base_name
        if mode == "gui" and bundled_uninst.is_file():
            dest = install_dir / base_name
            shutil.copy2(bundled_uninst, dest)
            os.chmod(dest, 0o755)
            installed_files.append(dest.name)
            return dest

        sh_script = install_dir / f"{base_name}.sh"
        sh_script.write_text(
            "\n".join([
                "#!/usr/bin/env bash",
                "set -euo pipefail",
                'DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"',
                'RECEIPT="$DIR/.hdw-install.json"',
                'if [[ -f "$RECEIPT" ]] && command -v python3 >/dev/null 2>&1; then',
                '  python3 - "$DIR" "$RECEIPT" <<\'PY\'',
                "import json, pathlib, shutil, sys",
                "d, rp = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])",
                "r = json.loads(rp.read_text(encoding='utf-8'))",
                "for s in r.get('symlinks', []):",
                "    p = pathlib.Path(s)",
                "    if p.is_symlink() or p.is_file(): p.unlink(missing_ok=True)",
                "for k in ('desktopFile', 'iconFile'):",
                "    v = r.get(k)",
                "    if v: pathlib.Path(v).unlink(missing_ok=True)",
                "for f in r.get('files', []):",
                "    t = d / f",
                "    if t.is_file(): t.unlink(missing_ok=True)",
                "PY",
                "fi",
                'rm -rf "$DIR/.packwrx" "$RECEIPT" "$DIR/' + f"{base_name}.sh" + '"',
                'find "$DIR" -depth -type d -empty -delete 2>/dev/null || true',
                'rmdir "$DIR" 2>/dev/null || true',
                "",
            ]),
            encoding="utf-8",
        )
        os.chmod(sh_script, 0o755)
        installed_files.append(sh_script.name)
        return sh_script

    def _configure_windows(
        self,
        install_dir: Path,
        main_exe: Path,
        uninstaller_path: Path | None,
        bundled_icon: Path | None,
        installed_files: list[str],
        ctx: InstallContext,
    ) -> tuple[list[str], list[str], str]:
        shortcuts: list[str] = []
        path_entries: list[str] = []

        icon_for_shortcut = bundled_icon if (bundled_icon and bundled_icon.suffix.lower() == ".ico") else None
        if icon_for_shortcut and icon_for_shortcut.is_file():
            installed_icon = install_dir / ".packwrx" / "assets" / icon_for_shortcut.name
            if installed_icon.is_file():
                icon_for_shortcut = installed_icon
        elif main_exe.is_file():
            icon_for_shortcut = main_exe

        sc = self.manifest.install.shortcuts
        if sc.start_menu and main_exe.is_file() and os.name == "nt":
            start_menu_root = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            folder = start_menu_root / (sc.start_menu_folder or self.manifest.app.name)
            lnk = create_windows_shortcut(
                folder / f"{self.manifest.app.effective_display_name}.lnk",
                main_exe,
                install_dir,
                description=self.manifest.app.tagline or self.manifest.app.description,
                icon_path=icon_for_shortcut,
            )
            shortcuts.append(str(lnk))
            if uninstaller_path and uninstaller_path.suffix.lower() == ".exe":
                ulnk = create_windows_shortcut(
                    folder / f"Uninstall {self.manifest.app.name}.lnk",
                    uninstaller_path,
                    install_dir,
                    description=f"Uninstall {self.manifest.app.effective_display_name}",
                    icon_path=icon_for_shortcut,
                )
                shortcuts.append(str(ulnk))

        if sc.desktop and ctx.create_desktop_shortcut and main_exe.is_file() and os.name == "nt":
            desktop_dir = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
            dlnk = create_windows_shortcut(
                desktop_dir / f"{self.manifest.app.effective_display_name}.lnk",
                main_exe,
                install_dir,
                description=self.manifest.app.tagline or self.manifest.app.description,
                icon_path=icon_for_shortcut,
            )
            shortcuts.append(str(dlnk))

        if self.manifest.install.add_to_path.enabled and ctx.add_to_path:
            subdirs = self.manifest.install.add_to_path.subdirs
            targets = [install_dir / s for s in subdirs] if subdirs else [install_dir]
            path_entries = add_windows_user_path(targets)

        total_bytes = sum((install_dir / rel).stat().st_size for rel in set(installed_files) if (install_dir / rel).is_file())
        est_kb = self.manifest.install.estimated_size_kb or max(1, total_bytes // 1024)

        if uninstaller_path and uninstaller_path.suffix.lower() == ".exe":
            uninst_cmd = f'"{uninstaller_path}"'
            quiet_cmd = f'"{uninstaller_path}" --silent'
        elif uninstaller_path and uninstaller_path.suffix.lower() == ".ps1":
            uninst_cmd = f'powershell.exe -ExecutionPolicy Bypass -File "{uninstaller_path}"'
            quiet_cmd = uninst_cmd
        else:
            uninst_cmd = f'cmd.exe /c rmdir /s /q "{install_dir}"'
            quiet_cmd = uninst_cmd

        reg_key = register_windows_uninstall(
            manifest=self.manifest,
            install_dir=install_dir,
            uninstaller_cmd=uninst_cmd,
            quiet_uninstall_cmd=quiet_cmd,
            display_icon=icon_for_shortcut,
            estimated_kb=est_kb,
        )
        return shortcuts, path_entries, reg_key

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
        receipt = InstallReceipt.load(self.install_dir)
        ctx.log(f"Uninstalling {self.manifest.app.effective_display_name}...")
        ctx.set_progress(10, "Stopping running application processes...")
        close_running_processes(
            self.manifest.payload.close_processes,
            install_dir=self.install_dir,
            log_cb=ctx.log,
        )

        ctx.set_progress(25, "Running pre-uninstall hooks...")
        self.hooks.before_uninstall(ctx)

        if receipt:
            ctx.set_progress(45, "Removing shortcuts, PATH entries, and registration...")
            for sc in receipt.shortcuts:
                p = Path(sc)
                if p.is_file():
                    try:
                        p.unlink()
                    except OSError:
                        pass
                # Prune empty Start Menu app folder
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

            if receipt.pathEntries and ctx.platform == "windows":
                remove_windows_user_path(receipt.pathEntries)

            if receipt.uninstallRegistryKey and ctx.platform == "windows":
                unregister_windows_uninstall(receipt.uninstallRegistryKey)

            for f_str in (receipt.desktopFile, receipt.iconFile):
                if f_str:
                    fp = Path(f_str)
                    if fp.is_file():
                        try:
                            fp.unlink()
                        except OSError:
                            pass

            ctx.set_progress(70, "Removing application files...")
            current_exe = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None
            for rel in receipt.files:
                target = self.install_dir / rel
                if target.is_file():
                    if os.name == "nt" and current_exe and target.resolve() == current_exe:
                        continue
                    try:
                        target.unlink()
                    except OSError:
                        pass

        # Remove .hdw-install.json and .packwrx metadata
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
        for sub in sorted(self.install_dir.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            if sub.is_dir() and not any(sub.iterdir()):
                try:
                    sub.rmdir()
                except OSError:
                    pass

        ctx.set_progress(90, "Running post-uninstall hooks...")
        self.hooks.after_uninstall(ctx)

        # Clean up install_dir (or schedule self-delete if running frozen inside install_dir on Windows)
        if getattr(sys, "frozen", False) and os.name == "nt":
            exe_path = Path(sys.executable).resolve()
            if self.install_dir.resolve() in exe_path.parents or self.install_dir.resolve() == exe_path.parent:
                cmd_line = f'cmd.exe /c "ping 127.0.0.1 -n 4 >nul & del /f /q "{exe_path}" & rmdir "{self.install_dir}""'
                subprocess.Popen(cmd_line, creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS)
        else:
            if self.install_dir.is_dir() and not any(self.install_dir.iterdir()):
                try:
                    self.install_dir.rmdir()
                except OSError:
                    pass

        ctx.set_progress(100, "Uninstall complete.")
        ctx.log("Uninstall complete.")
