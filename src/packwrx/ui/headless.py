"""Headless/ANSI terminal fallback installer & uninstaller for silent CLI or non-GUI Linux."""

from __future__ import annotations

import getpass
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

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


def print_component_catalog(
    manifest: PackWrxManifest,
    out: TextIO | None = None,
    installed_ids: set[str] | None = None,
) -> None:
    """Print the product overview and installable component catalog for terminal users."""
    stream = out or sys.stdout
    print(f"{manifest.app.effective_display_name} v{manifest.app.version} — Components", file=stream)
    if manifest.app.tagline:
        print(f"  {manifest.app.tagline}", file=stream)
    if not manifest.packages:
        print("  (No modular components defined; core payload installs automatically.)", file=stream)
        return
    print("", file=stream)
    for idx, comp in enumerate(manifest.packages, start=1):
        status = "required" if comp.required else ("default" if comp.default_selected else "optional")
        if installed_ids is not None and comp.id in installed_ids:
            status = f"{status}, installed"
        size_part = f" ~{comp.size_mb:.0f} MB" if comp.size_mb else ""
        print(f"  [{idx}] {comp.id:<20} [{status}{size_part}]  {comp.name}", file=stream)
        if comp.description:
            print(f"      {comp.description}", file=stream)
    print("", file=stream)
    print("Selection tokens: all | default | minimal | none | <id1,id2,...>", file=stream)


def _prompt_custom_pages(
    manifest: PackWrxManifest,
    existing_values: dict[str, object],
    input_fn: Callable[[str], str],
    out: TextIO,
) -> dict[str, object]:
    """Collect custom page defaults and prompt interactively for editable fields."""
    values: dict[str, object] = {}
    for page in manifest.custom_pages:
        editable = [f for f in page.fields if f.type != "info"]
        if not editable:
            continue
        if any(f.id not in existing_values for f in editable):
            print(f"\n--- {page.title} ---", file=out)
            if page.subtitle:
                print(page.subtitle, file=out)
        for fld in editable:
            if fld.id in existing_values:
                values[fld.id] = existing_values[fld.id]
                continue
            default_val = fld.default
            if fld.type == "checkbox":
                cur_bool = bool(default_val)
                lbl = "Y/n" if cur_bool else "y/N"
                try:
                    raw = input_fn(f"  {fld.label} [{lbl}]: ").strip().lower()
                except EOFError:
                    raw = ""
                if raw in ("y", "yes", "true", "1"):
                    values[fld.id] = True
                elif raw in ("n", "no", "false", "0"):
                    values[fld.id] = False
                else:
                    values[fld.id] = cur_bool
            elif fld.type == "select" and fld.options:
                opts_str = ", ".join(fld.options)
                default_str = str(default_val) if default_val is not None else fld.options[0]
                try:
                    raw = input_fn(f"  {fld.label} ({opts_str}) [{default_str}]: ").strip()
                except EOFError:
                    raw = ""
                values[fld.id] = raw if raw in fld.options else default_str
            else:
                default_str = "" if default_val is None else str(default_val)
                suffix = f" [{default_str}]" if default_str else ""
                try:
                    raw = input_fn(f"  {fld.label}{suffix}: ").strip()
                except EOFError:
                    raw = ""
                values[fld.id] = raw if raw else default_val
    # Preserve any caller-supplied keys not declared in custom_pages.
    for key, val in existing_values.items():
        values.setdefault(key, val)
    return values


def _default_custom_values(
    manifest: PackWrxManifest,
    existing_values: dict[str, object],
) -> dict[str, object]:
    values: dict[str, object] = {}
    for page in manifest.custom_pages:
        for fld in page.fields:
            if fld.type != "info" and fld.id not in existing_values and fld.default is not None:
                values[fld.id] = fld.default
    values.update(existing_values)
    return values


def resolve_selected_components(
    manifest: PackWrxManifest,
    requested: list[str] | None,
    skipped: list[str] | None,
    interactive: bool,
    selected_override: set[str] | None = None,
    input_fn: Callable[[str], str] | None = None,
    out: TextIO | None = None,
    initial_selected: set[str] | None = None,
) -> set[str]:
    """Resolve final selected component IDs with validation, tokens, and interactive toggling."""
    stream = out or sys.stdout
    read_input = input_fn if input_fn is not None else input
    req_ids = {c.id for c in manifest.packages if c.required}
    id_map = {c.id.lower(): c.id for c in manifest.packages}
    default_ids = {c.id for c in manifest.packages if c.required or c.default_selected}
    all_ids = {c.id for c in manifest.packages}

    if selected_override is not None:
        unknown = sorted(cid for cid in selected_override if cid.lower() not in id_map)
        if unknown:
            raise ValueError(f"Unknown component id(s): {', '.join(unknown)}. Valid IDs: {', '.join(c.id for c in manifest.packages)}")
        selected = req_ids | {id_map[cid.lower()] for cid in selected_override}
    elif requested is not None:
        selected = set(req_ids)
        unknown_tokens: list[str] = []
        for raw in requested:
            tok = raw.strip().lower()
            if not tok:
                continue
            if tok == "all":
                selected |= all_ids
            elif tok == "default":
                selected |= default_ids
            elif tok in ("none", "minimal"):
                selected = set(req_ids)
            elif tok in id_map:
                selected.add(id_map[tok])
            else:
                unknown_tokens.append(raw.strip())
        if unknown_tokens:
            raise ValueError(
                f"Unknown component id(s): {', '.join(unknown_tokens)}. "
                f"Valid IDs: {', '.join(c.id for c in manifest.packages)}"
            )
    else:
        selected = (req_ids | set(initial_selected)) if initial_selected is not None else set(default_ids)
        if interactive and any(not c.required for c in manifest.packages) and skipped is None:
            print("\nComponent Selection:", file=stream)
            while True:
                for idx, comp in enumerate(manifest.packages, start=1):
                    mark = "R" if comp.required else ("x" if comp.id in selected else " ")
                    size_part = f" (~{comp.size_mb:.0f} MB)" if comp.size_mb else ""
                    req_note = " [Required]" if comp.required else ""
                    print(f"  {idx:>2}. [{mark}] {comp.name} ({comp.id}){size_part}{req_note}", file=stream)
                    if comp.description:
                        print(f"          {comp.description}", file=stream)
                print(
                    "  Toggle number(s) (e.g. '2' or '2,4'), [a]ll, [d]efault, [m]inimal, [Enter/c] continue, [q] quit:",
                    file=stream,
                )
                try:
                    raw = read_input("  Select> ").strip().lower()
                except EOFError:
                    break
                if raw in ("", "c", "continue"):
                    break
                if raw in ("q", "quit"):
                    raise KeyboardInterrupt("Component selection cancelled by user.")
                if raw in ("a", "all"):
                    selected = set(all_ids)
                    continue
                if raw in ("d", "default"):
                    selected = set(default_ids)
                    continue
                if raw in ("m", "minimal", "n", "none"):
                    selected = set(req_ids)
                    continue
                parts = [p.strip() for p in raw.split(",") if p.strip()]
                handled = False
                for part in parts:
                    if part.isdigit():
                        num = int(part)
                        if 1 <= num <= len(manifest.packages):
                            comp = manifest.packages[num - 1]
                            if comp.required:
                                print(f"  '{comp.id}' is required and cannot be deselected.", file=stream)
                            elif comp.id in selected:
                                selected.discard(comp.id)
                            else:
                                selected.add(comp.id)
                            handled = True
                        else:
                            print(f"  Invalid component number: {part}", file=stream)
                            handled = True
                    elif part in id_map:
                        cid = id_map[part]
                        if cid in req_ids:
                            print(f"  '{cid}' is required and cannot be deselected.", file=stream)
                        elif cid in selected:
                            selected.discard(cid)
                        else:
                            selected.add(cid)
                        handled = True
                if not handled:
                    print(f"  Unrecognized selection: '{raw}'", file=stream)

    if skipped:
        unknown_skip: list[str] = []
        skip_ids: set[str] = set()
        for raw in skipped:
            tok = raw.strip().lower()
            if not tok:
                continue
            if tok in id_map:
                skip_ids.add(id_map[tok])
            else:
                unknown_skip.append(raw.strip())
        if unknown_skip:
            raise ValueError(
                f"Unknown skip-component id(s): {', '.join(unknown_skip)}. "
                f"Valid IDs: {', '.join(c.id for c in manifest.packages)}"
            )
        selected = {cid for cid in selected if cid in req_ids or cid not in skip_ids}

    return selected | req_ids


def run_headless_installer(
    manifest: PackWrxManifest,
    bundle_dir: Path,
    runtime_args: RuntimeArgs,
    silent: bool = False,
    raw_argv: list[str] | None = None,
    persist_credentials: bool | None = None,
    selected_components_override: set[str] | None = None,
    custom_values_override: dict[str, object] | None = None,
    remote_credentials_override: RuntimeCredentials | None = None,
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
        if (policy == "abort" and not runtime_args.autoupdate) or runtime_args.replace_existing is False:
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
    if not silent:
        print(f"=== {manifest.app.effective_display_name} v{manifest.app.version} Installer ===")
        if manifest.app.tagline:
            print(manifest.app.tagline)
        if manifest.app.description:
            print(manifest.app.description)
        if manifest.app.highlights:
            print("Highlights:")
            for item in manifest.app.highlights[:5]:
                print(f"  - {item}")
        print(f"Scope: {scope}")
        print(f"Target directory: {install_dir}")

    try:
        selected_components = resolve_selected_components(
            manifest,
            requested=runtime_args.components,
            skipped=runtime_args.skip_components,
            interactive=not silent,
            selected_override=selected_components_override,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Installation cancelled by user.")
        return 1

    base_custom_values = dict(custom_values_override) if custom_values_override else {}
    if silent:
        resolved_custom_values = _default_custom_values(manifest, base_custom_values)
    else:
        resolved_custom_values = _prompt_custom_pages(manifest, base_custom_values, input, sys.stdout)

    creds = remote_credentials_override or _resolve_headless_credentials(manifest, runtime_args, silent=silent)
    engine = InstallEngine(manifest, bundle_dir)

    def _log(msg: str) -> None:
        if not silent:
            print(f"[PackWrx] {msg}", flush=True)

    def _prog(pct: int, msg: str) -> None:
        if not silent and msg:
            print(f"  [{pct:3d}%] {msg}", flush=True)

    ctx = InstallContext(
        manifest=manifest,
        bundle_dir=bundle_dir,
        install_dir=install_dir,
        selected_components=selected_components,
        custom_values=resolved_custom_values,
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

    can_launch_app = not (manifest.app.app_type == "gui" and not has_gui_display())
    should_launch = (
        False
        if (runtime_args.no_launch or not can_launch_app)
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


def run_headless_maintenance(
    manifest: PackWrxManifest,
    bundle_dir: Path,
    install_dir: Path,
    input_fn: Callable[[str], str] | None = None,
    out: TextIO | None = None,
) -> int:
    """Interactive terminal maintenance menu for updates, component changes, and uninstall."""
    from packwrx.engine.elevation import is_dir_writable_by_current_user
    from packwrx.engine.maintenance import (
        apply_component_changes,
        get_installed_components,
        plan_component_changes,
    )
    from packwrx.engine.online_updater import apply_installed_app_update, check_installed_app_update
    from packwrx.engine.receipt import InstallReceipt

    stream = out or sys.stdout
    read_input = input_fn if input_fn is not None else input

    while True:
        receipt = InstallReceipt.load(install_dir)
        scope = receipt.scope if receipt else manifest.install.scope
        version = receipt.version if receipt and receipt.version else manifest.app.version
        needs_elev = (scope == "machine" or not is_dir_writable_by_current_user(install_dir)) and not is_elevated()
        has_optional = any(not c.required for c in manifest.packages)

        print(f"\n{manifest.app.effective_display_name} Maintenance Tool", file=stream)
        print(f"  Installed version : v{version}", file=stream)
        print(f"  Install scope     : {'All Users (machine)' if scope == 'machine' else 'Current User'}", file=stream)
        print(f"  Install directory : {install_dir}", file=stream)
        if manifest.packages:
            states = get_installed_components(manifest, receipt)
            installed_names = [s.id for s in states if s.installed]
            print(f"  Components        : {', '.join(installed_names) or '(none)'}", file=stream)

        options: list[tuple[str, str]] = []
        if manifest.online.enabled:
            options.append(("update", "Check for and install updates"))
        if has_optional:
            options.append(("components", "Add or remove components"))
        options.append(("uninstall", f"Uninstall {manifest.app.effective_display_name}"))
        options.append(("exit", "Exit"))

        print("", file=stream)
        for idx, (_key, label) in enumerate(options, start=1):
            print(f"  [{idx}] {label}", file=stream)

        try:
            raw = read_input("Select action> ").strip().lower()
        except EOFError:
            return 0
        if raw in ("", "q", "quit", "exit"):
            return 0

        chosen_key: str | None = None
        if raw.isdigit():
            num = int(raw)
            if 1 <= num <= len(options):
                chosen_key = options[num - 1][0]
        if chosen_key is None or chosen_key == "exit":
            if chosen_key == "exit":
                return 0
            print(f"  Unrecognized choice: {raw}", file=stream)
            continue

        if chosen_key == "update":
            status = check_installed_app_update(install_dir, ignore_skipped=True)
            print(f"  {status.message}", file=stream)
            if status.status == "update_available":
                try:
                    confirm = read_input(f"  Install update v{status.latest_version}? [y/N]: ").strip().lower()
                except EOFError:
                    return 0
                if confirm in ("y", "yes"):
                    if needs_elev:
                        try:
                            rc = relaunch_elevated(
                                ["--apply-update", "--silent", "--dir", str(install_dir)],
                                gui_mode=False,
                                silent=True,
                                entry_module="packwrx.runtime.uninstall_entry",
                            )
                        except Exception as exc:
                            print(f"ERROR: {exc}", file=sys.stderr)
                            return 1
                        if rc != 0:
                            print(f"ERROR: Update failed (exit code {rc}).", file=sys.stderr)
                            return rc
                        print("  Update completed successfully.", file=stream)
                    else:
                        ok, msg = apply_installed_app_update(
                            install_dir,
                            status=status,
                            log_cb=lambda m: print(f"[PackWrx] {m}", file=stream, flush=True),
                        )
                        print(f"  {msg}", file=stream)
                        if not ok:
                            return 1
            continue

        if chosen_key == "components":
            installed_ids = {s.id for s in get_installed_components(manifest, receipt) if s.installed}
            try:
                target_ids = resolve_selected_components(
                    manifest,
                    requested=None,
                    skipped=None,
                    interactive=True,
                    initial_selected=installed_ids,
                    input_fn=read_input,
                    out=stream,
                )
            except KeyboardInterrupt:
                print("  Component modification cancelled.", file=stream)
                continue
            plan = plan_component_changes(manifest, receipt, target_ids)
            if not plan.has_changes:
                print("  No component changes selected.", file=stream)
                continue
            if plan.to_add:
                print(f"  Will install: {', '.join(plan.to_add)}", file=stream)
            if plan.to_remove:
                print(f"  Will remove : {', '.join(plan.to_remove)}", file=stream)
            try:
                confirm = read_input("  Apply these changes? [y/N]: ").strip().lower()
            except EOFError:
                return 0
            if confirm not in ("y", "yes"):
                print("  Cancelled.", file=stream)
                continue
            if needs_elev:
                comp_arg = ",".join(sorted(plan.target_ids)) or "none"
                try:
                    rc = relaunch_elevated(
                        ["--modify-components", "--silent", "--dir", str(install_dir), "--components", comp_arg],
                        gui_mode=False,
                        silent=True,
                        entry_module="packwrx.runtime.uninstall_entry",
                    )
                except Exception as exc:
                    print(f"ERROR: {exc}", file=sys.stderr)
                    return 1
                if rc != 0:
                    print(f"ERROR: Component modification failed (exit code {rc}).", file=sys.stderr)
                    return rc
                print("  Components updated successfully.", file=stream)
            else:
                ok, msg = apply_component_changes(
                    install_dir,
                    plan.target_ids,
                    log_cb=lambda m: print(f"[PackWrx] {m}", file=stream, flush=True),
                )
                print(f"  {msg}", file=stream)
                if not ok:
                    return 1
            continue

        if chosen_key == "uninstall":
            try:
                confirm = read_input(f"  Uninstall {manifest.app.effective_display_name}? [y/N]: ").strip().lower()
            except EOFError:
                return 0
            if confirm not in ("y", "yes"):
                continue
            if needs_elev:
                try:
                    return relaunch_elevated(
                        ["--uninstall", "--silent", "--dir", str(install_dir)],
                        gui_mode=False,
                        silent=True,
                        entry_module="packwrx.runtime.uninstall_entry",
                    )
                except Exception as exc:
                    print(f"ERROR: {exc}", file=sys.stderr)
                    return 1
            return run_headless_uninstaller(manifest, bundle_dir, install_dir, silent=False)
