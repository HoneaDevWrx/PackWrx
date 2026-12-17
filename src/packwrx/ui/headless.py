"""Headless/ANSI terminal fallback installer & uninstaller for silent CLI or non-GUI Linux."""

from __future__ import annotations

import os
from pathlib import Path

from packwrx.engine.args import RuntimeArgs
from packwrx.engine.hooks import InstallContext
from packwrx.engine.installer import InstallEngine, UninstallEngine
from packwrx.engine.os_integration import default_install_dir
from packwrx.schema.manifest import PackWrxManifest


def run_headless_installer(
    manifest: PackWrxManifest,
    bundle_dir: Path,
    runtime_args: RuntimeArgs,
    silent: bool = False,
) -> int:
    """Execute installation in terminal/silent mode (ANSI feedback unless --silent)."""
    platform_name = "windows" if os.name == "nt" else "linux"
    install_dir = (
        Path(runtime_args.install_dir)
        if runtime_args.install_dir
        else default_install_dir(manifest, platform_name)
    )

    add_to_path = (
        runtime_args.add_to_path
        if runtime_args.add_to_path is not None
        else (manifest.install.add_to_path.enabled and manifest.install.add_to_path.default_checked)
    )
    desktop_sc = (
        runtime_args.desktop_shortcut
        if runtime_args.desktop_shortcut is not None
        else (manifest.install.shortcuts.desktop and manifest.install.shortcuts.desktop_default_checked)
    )
    selected_components = {c.id for c in manifest.packages if c.required or c.default_selected}

    engine = InstallEngine(manifest, bundle_dir)

    def _log(msg: str) -> None:
        if not silent:
            print(f"[PackWrx] {msg}", flush=True)

    def _prog(pct: int, msg: str) -> None:
        if not silent and msg:
            print(f"  [{pct:3d}%] {msg}", flush=True)

    if not silent:
        print(f"=== {manifest.app.effective_display_name} v{manifest.app.version} Installer ===")
        print(f"Target directory: {install_dir}")

    ctx = InstallContext(
        manifest=manifest,
        bundle_dir=bundle_dir,
        install_dir=install_dir,
        selected_components=selected_components,
        is_silent=silent,
        is_autoupdate=runtime_args.autoupdate,
        add_to_path=add_to_path,
        create_desktop_shortcut=desktop_sc,
        platform=platform_name,
        log_callback=_log,
        progress_callback=_prog,
    )

    statuses = engine.check_dependencies(ctx)
    missing_req = [s for s in statuses if not s.satisfied and s.rule.required and not s.skipped_for_platform]
    if missing_req:
        for m in missing_req:
            print(f"ERROR: Missing required dependency '{m.rule.name}': {m.detected_detail}")
            if m.rule.install_hint:
                print(f"  Hint: {m.rule.install_hint}")
        return 1

    should_launch = (
        False
        if runtime_args.no_launch
        else (
            runtime_args.autoupdate and manifest.install.autoupdate_relaunch
            if silent
            else manifest.install.launch_after_install.enabled and manifest.install.launch_after_install.default_checked
        )
    )

    receipt = engine.run_install(ctx, launch_after=should_launch)
    if not silent:
        print(f"Installed successfully to {receipt.installDir}")
    return 0


def run_headless_uninstaller(
    manifest: PackWrxManifest,
    bundle_dir: Path,
    install_dir: Path,
    silent: bool = False,
) -> int:
    """Execute uninstallation cleanly in headless or silent mode."""
    platform_name = "windows" if os.name == "nt" else "linux"
    engine = UninstallEngine(manifest, bundle_dir, install_dir)

    def _log(msg: str) -> None:
        if not silent:
            print(f"[PackWrx] {msg}", flush=True)

    ctx = InstallContext(
        manifest=manifest,
        bundle_dir=bundle_dir,
        install_dir=install_dir,
        is_silent=silent,
        platform=platform_name,
        log_callback=_log,
    )
    engine.run_uninstall(ctx)
    return 0
