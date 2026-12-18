"""Headless/ANSI terminal fallback installer & uninstaller for silent CLI or non-GUI Linux."""

from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path

from packwrx.engine.args import RuntimeArgs
from packwrx.engine.elevation import is_elevated, relaunch_elevated, requires_elevation
from packwrx.engine.existing import detect_existing_installations, format_existing_install_notice
from packwrx.engine.hooks import InstallContext
from packwrx.engine.installer import InstallEngine, UninstallEngine
from packwrx.engine.os_integration import default_install_dir
from packwrx.engine.remote import RuntimeCredentials
from packwrx.engine.security import redact_secrets
from packwrx.schema.manifest import PackWrxManifest


def has_gui_display() -> bool:
    """Return True when a desktop display server (or Qt offscreen test mode) is active."""
    if os.name == "nt":
        return True
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _resolve_headless_credentials(
    manifest: PackWrxManifest,
    runtime_args: RuntimeArgs,
    silent: bool,
) -> RuntimeCredentials | None:
    if not manifest.online.enabled:
        return None

    password: str | None = None
    if runtime_args.remote_pass_env:
        password = os.environ.get(runtime_args.remote_pass_env)
    elif runtime_args.remote_pass_stdin:
        password = sys.stdin.readline().rstrip("\r\n")

    secret_key = os.environ.get(runtime_args.remote_key_env) if runtime_args.remote_key_env else None
    mode = manifest.online.auth.mode
    username = runtime_args.remote_user if not (mode == "access_key" and manifest.online.provider == "aws_s3") else None
    access_key_id = runtime_args.remote_user if (mode == "access_key" and manifest.online.provider == "aws_s3") else None
    key_path: str | None = None

    if manifest.online.auth.require_user_prompt and not silent:
        if mode in ("credentials", "none", "ssh_key") and not username:
            default_user = manifest.online.auth.username or ""
            prompt = f"Repository username [{default_user}]: " if default_user else "Repository username: "
            entered = input(prompt).strip()
            username = entered or default_user or None
        if mode in ("credentials", "none") and password is None:
            password = getpass.getpass("Repository password: ") or None
        elif mode == "access_key":
            if manifest.online.provider == "aws_s3" and not access_key_id:
                ak = input("Access Key ID: ").strip()
                access_key_id = ak or None
            if secret_key is None:
                prompt_label = "Secret Access Key: " if manifest.online.provider == "aws_s3" else "Access Key / API Key: "
                secret_key = getpass.getpass(prompt_label) or None
        elif mode in ("sas_token", "bearer_token") and secret_key is None:
            tok = getpass.getpass("Token: ") or None
            if tok:
                return RuntimeCredentials(
                    sas_token=tok if mode == "sas_token" else None,
                    bearer_token=tok if mode == "bearer_token" else None,
                )
        elif mode == "ssh_key":
            default_key = manifest.online.auth.private_key_path or ""
            prompt = f"SSH private key path [{default_key}]: " if default_key else "SSH private key path: "
            entered_key = input(prompt).strip()
            key_path = entered_key or default_key or None
            if password is None:
                password = getpass.getpass("Key passphrase (optional): ") or None

    if any(x is not None for x in (username, access_key_id, password, secret_key, key_path)):
        return RuntimeCredentials(
            username=username,
            password=password if mode != "ssh_key" else None,
            access_key_id=access_key_id,
            secret_access_key=secret_key if mode == "access_key" else None,
            sas_token=secret_key if mode == "sas_token" else None,
            bearer_token=secret_key if mode == "bearer_token" else None,
            private_key_path=key_path,
            private_key_passphrase=password if mode == "ssh_key" else None,
        )
    return None


def run_headless_installer(
    manifest: PackWrxManifest,
    bundle_dir: Path,
    runtime_args: RuntimeArgs,
    silent: bool = False,
    raw_argv: list[str] | None = None,
    persist_credentials: bool | None = None,
) -> int:
    """Execute installation in terminal/silent mode (ANSI feedback unless --silent)."""
    platform_name = "windows" if os.name == "nt" else "linux"
    scope = runtime_args.scope or manifest.install.scope
    install_dir = (
        Path(runtime_args.install_dir)
        if runtime_args.install_dir
        else default_install_dir(manifest, platform_name, scope=scope)
    )

    existing_list = (
        detect_existing_installations(manifest, target_dir=install_dir, platform_name=platform_name)
        if manifest.install.detect_existing_install
        else []
    )
    existing_scope = (
        "machine"
        if any(ex.scope == "machine" for ex in existing_list)
        else (existing_list[0].scope if existing_list else None)
    )

    if requires_elevation(manifest, scope, install_dir, existing_scope) and not is_elevated():
        if runtime_args.elevated_relaunch:
            print("ERROR: Administrator/root privileges are required for this installation.", file=sys.stderr)
            return 1
        try:
            return relaunch_elevated(
                raw_argv if raw_argv is not None else sys.argv[1:],
                gui_mode=False,
                silent=silent,
            )
        except Exception as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1

    replace_confirmed = bool(runtime_args.replace_existing or silent or runtime_args.autoupdate)
    if existing_list:
        policy = manifest.install.replace_existing_policy
        if policy == "abort" or runtime_args.replace_existing is False:
            print(
                f"ERROR: Existing installation detected at {existing_list[0].install_dir}; aborting.",
                file=sys.stderr,
            )
            return 1
        if policy == "auto":
            replace_confirmed = True
        elif not replace_confirmed and not silent:
            print(format_existing_install_notice(existing_list[0], manifest.app.version))
            ans = input("Remove old packages and replace with the new version? [Y/n]: ").strip().lower()
            if ans not in ("", "y", "yes"):
                print("Installation cancelled by user.")
                return 1
            replace_confirmed = True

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
    auto_update_enabled = (
        runtime_args.enable_auto_update
        if runtime_args.enable_auto_update is not None
        else bool(manifest.online.enabled and manifest.online.auto_update.enabled and manifest.online.auto_update.default_checked)
    )
    selected_components = {c.id for c in manifest.packages if c.required or c.default_selected}

    creds = _resolve_headless_credentials(manifest, runtime_args, silent=silent)
    engine = InstallEngine(manifest, bundle_dir)

    def _log(msg: str) -> None:
        if not silent:
            print(f"[PackWrx] {msg}", flush=True)

    def _prog(pct: int, msg: str) -> None:
        if not silent and msg:
            print(f"  [{pct:3d}%] {msg}", flush=True)

    if not silent:
        print(f"=== {manifest.app.effective_display_name} v{manifest.app.version} Installer ({scope}) ===")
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
        scope=scope,
        enable_auto_update=auto_update_enabled,
        replace_existing_confirmed=replace_confirmed,
        existing_installations=existing_list,
        remote_credentials=creds,
        persist_remote_credentials=(
            persist_credentials
            if persist_credentials is not None
            else manifest.online.auth.persist_prompted_credentials
        ),
        log_callback=_log,
        progress_callback=_prog,
    )

    statuses = engine.check_dependencies(ctx)
    missing_req = [s for s in statuses if not s.satisfied and s.rule.required and not s.skipped_for_platform]
    if missing_req:
        for m in missing_req:
            print(f"ERROR: Missing required dependency '{m.rule.name}': {m.detected_detail}", file=sys.stderr)
            if m.rule.install_hint:
                print(f"  Hint: {m.rule.install_hint}", file=sys.stderr)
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

    secrets_list = [*manifest.online.auth.secret_values(), *(creds.secret_values() if creds else [])]
    try:
        receipt = engine.run_install(ctx, launch_after=should_launch)
        if not silent:
            print(f"Installed successfully to {receipt.installDir}")
        return 0
    except Exception as exc:
        print(f"ERROR: {redact_secrets(str(exc), secrets_list)}", file=sys.stderr)
        return 1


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
    try:
        engine.run_uninstall(ctx)
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
