"""Main single-file installer runtime entry point for PackWrx."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from packwrx.engine.args import parse_runtime_args
from packwrx.engine.elevation import consume_handoff_state, is_elevated, relaunch_elevated
from packwrx.engine.receipt import InstallReceipt
from packwrx.schema.manifest import PackWrxManifest
from packwrx.ui.headless import has_gui_display, run_headless_installer, run_headless_uninstaller


def _resolve_bundle_dir(manifest_override: str | None = None) -> Path:
    if manifest_override and not getattr(sys, "frozen", False):
        return Path(manifest_override).resolve().parent
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = Path(meipass) / "packwrx_bundle"
        if cand.is_dir():
            return cand
    return Path.cwd() / "packwrx_bundle"


def main(argv: list[str] | None = None) -> int:
    raw_argv = argv if argv is not None else sys.argv[1:]
    args = parse_runtime_args(raw_argv)
    bundle_dir = _resolve_bundle_dir(args.manifest_override)
    manifest_path = (
        Path(args.manifest_override)
        if (args.manifest_override and not getattr(sys, "frozen", False))
        else (bundle_dir / "manifest.json")
    )

    if not manifest_path.is_file():
        print(f"ERROR: PackWrx bundle manifest not found: {manifest_path}", file=sys.stderr)
        return 1

    manifest = PackWrxManifest.from_file(manifest_path)

    if args.show_version:
        print(f"{manifest.app.effective_display_name} Installer v{manifest.app.version} (PackWrx)")
        return 0

    if args.show_help:
        print(
            f"{manifest.app.effective_display_name} Installer v{manifest.app.version}\n"
            "Options:\n"
            "  --silent                 Run unattended silent install\n"
            "  --autoupdate             Close app, update in place, and relaunch\n"
            "  --close-apps             Gracefully stop running app processes\n"
            "  --no-launch              Do not launch app after installation\n"
            "  --dir <path>             Override installation directory\n"
            "  --scope <user|machine>   Install per-user or globally (--all-users / --per-user)\n"
            "  --replace-existing       Confirm removing and replacing prior installation\n"
            "  --no-replace             Abort if a prior installation exists\n"
            "  --auto-update            Enable periodic update checks (or --no-auto-update)\n"
            "  --add-to-path            Add installation directory to PATH\n"
            "  --no-add-to-path         Skip adding to PATH\n"
            "  --desktop-shortcut       Create desktop shortcut\n"
            "  --no-desktop-shortcut    Skip desktop shortcut\n"
            "  --remote-user <user>     Username for online repository authentication\n"
            "  --remote-pass-env <var>  Env var holding password for online repository\n"
            "  --remote-pass-stdin      Read online repository password from stdin\n"
            "  --headless               Run terminal installer without GUI\n"
            "  --uninstall              Uninstall from --dir\n"
        )
        return 0

    if args.resume_state:
        state = consume_handoff_state(args.resume_state, manifest.app.id)
        if not has_gui_display() or args.headless or args.silent:
            persist_creds: bool | None = None
            if isinstance(state, dict):
                args.scope = state.get("scope") or args.scope
                args.install_dir = state.get("install_dir") or args.install_dir
                if "add_to_path" in state:
                    args.add_to_path = bool(state["add_to_path"])
                if "create_desktop_shortcut" in state:
                    args.desktop_shortcut = bool(state["create_desktop_shortcut"])
                if "enable_auto_update" in state:
                    args.enable_auto_update = bool(state["enable_auto_update"])
                if "replace_existing_confirmed" in state:
                    args.replace_existing = bool(state["replace_existing_confirmed"])
                if "persist_remote_credentials" in state:
                    persist_creds = bool(state["persist_remote_credentials"])
                override = state.get("online_override")
                if isinstance(override, dict):
                    for fld in ("url", "host", "azure_endpoint", "aws_endpoint_url", "aws_bucket"):
                        if fld in override:
                            setattr(manifest.online, fld, override[fld])
            return run_headless_installer(
                manifest,
                bundle_dir,
                args,
                silent=args.silent,
                raw_argv=raw_argv,
                persist_credentials=persist_creds,
            )
        from packwrx.ui.wizard import run_gui_installer

        return run_gui_installer(manifest, bundle_dir, args, resume_state=state)

    if args.uninstall:
        target_dir = Path(args.install_dir) if args.install_dir else Path.cwd()
        receipt = InstallReceipt.load(target_dir)
        scope = receipt.scope if receipt else manifest.install.scope
        if scope == "machine" and not is_elevated():
            try:
                return relaunch_elevated(
                    raw_argv,
                    gui_mode=not (args.silent or args.headless or not has_gui_display()),
                    silent=args.silent,
                    entry_module="packwrx.runtime.entry",
                )
            except Exception as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 1
        if args.silent or args.headless or not has_gui_display():
            return run_headless_uninstaller(manifest, bundle_dir, target_dir, silent=args.silent)
        from packwrx.ui.wizard import run_gui_uninstaller

        return run_gui_uninstaller(manifest, bundle_dir, target_dir)

    # Check if installed receipt exists inside current directory when invoked as uninstall
    if Path(sys.executable).stem.lower().startswith("uninstall") and (cwd_receipt := InstallReceipt.load(Path.cwd())):
        if cwd_receipt.scope == "machine" and not is_elevated():
            try:
                return relaunch_elevated(
                    raw_argv,
                    gui_mode=not (args.silent or args.headless or not has_gui_display()),
                    silent=args.silent,
                    entry_module="packwrx.runtime.entry",
                )
            except Exception as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 1
        if args.silent or args.headless or not has_gui_display():
            return run_headless_uninstaller(manifest, bundle_dir, Path.cwd(), silent=args.silent)
        from packwrx.ui.wizard import run_gui_uninstaller

        return run_gui_uninstaller(manifest, bundle_dir, Path.cwd())

    # Upfront elevation when scope is fixed to machine or require_elevation=True
    fixed_machine = manifest.install.require_elevation or (
        manifest.install.scope == "machine" and not manifest.install.allow_scope_selection
    )
    requested_machine = args.scope == "machine"
    use_headless = args.silent or args.headless or not has_gui_display()
    if (fixed_machine or requested_machine) and not is_elevated():
        try:
            return relaunch_elevated(
                raw_argv,
                gui_mode=not use_headless,
                silent=args.silent,
                entry_module="packwrx.runtime.entry",
            )
        except Exception as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1

    if use_headless:
        return run_headless_installer(manifest, bundle_dir, args, silent=args.silent, raw_argv=raw_argv)

    from packwrx.ui.wizard import run_gui_installer

    return run_gui_installer(manifest, bundle_dir, args)


if __name__ == "__main__":
    raise SystemExit(main())
