"""Main single-file installer runtime entry point for PackWrx."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from packwrx.engine.args import parse_runtime_args
from packwrx.engine.elevation import consume_handoff_state, is_elevated, load_elevated_env_file, relaunch_elevated
from packwrx.engine.receipt import InstallReceipt
from packwrx.schema.manifest import PackWrxManifest
from packwrx.ui.headless import (
    has_gui_display,
    print_component_catalog,
    run_headless_installer,
    run_headless_uninstaller,
)


_TERMINAL_FLAGS = {
    "--headless",
    "--tui",
    "--list-components",
    "--status",
    "--check-updates",
    "--apply-update",
    "--json",
    "--uninstall",
    "-h",
    "--help",
    "/?",
    "-v",
    "--version",
}


def _needs_windows_console(raw_argv: list[str]) -> bool:
    for arg in raw_argv:
        if arg.lower() in _TERMINAL_FLAGS:
            return True
    return False


def _ensure_windows_console_for_terminal(raw_argv: list[str], *, force_console: bool = False) -> None:
    """Attach parent console or bind redirected stdio handles for frozen --windowed Windows exes."""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return

    try:
        import ctypes
        from ctypes import wintypes
        import msvcrt

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel32.GetStdHandle.restype = ctypes.c_void_p
        kernel32.GetFileType.argtypes = [ctypes.c_void_p]
        kernel32.GetFileType.restype = wintypes.DWORD
        kernel32.AttachConsole.argtypes = [wintypes.DWORD]
        kernel32.AttachConsole.restype = wintypes.BOOL

        STD_INPUT_HANDLE = 0xFFFFFFF6
        STD_OUTPUT_HANDLE = 0xFFFFFFF5
        STD_ERROR_HANDLE = 0xFFFFFFF4
        ATTACH_PARENT_PROCESS = 0xFFFFFFFF
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
        FILE_TYPE_UNKNOWN = 0x0000

        def _is_valid_handle(std_id: int) -> int:
            h = kernel32.GetStdHandle(std_id)
            if not h or h == INVALID_HANDLE_VALUE:
                return 0
            if kernel32.GetFileType(h) == FILE_TYPE_UNKNOWN:
                return 0
            return int(h)

        has_redirect = any(_is_valid_handle(sid) for sid in (STD_OUTPUT_HANDLE, STD_ERROR_HANDLE, STD_INPUT_HANDLE))
        if not has_redirect:
            low_args = {a.lower() for a in raw_argv}
            if "--scheduled" in low_args or "--silent" in low_args:
                return
            if not force_console and not _needs_windows_console(raw_argv):
                return
            kernel32.AttachConsole(ATTACH_PARENT_PROCESS)

        def _bind_stream(attr: str, std_id: int, mode: str, os_flags: int, con_path: str) -> None:
            cur = getattr(sys, attr, None)
            if cur is not None:
                return
            h = _is_valid_handle(std_id)
            if h:
                try:
                    fd = msvcrt.open_osfhandle(h, os_flags)
                    setattr(sys, attr, os.fdopen(fd, mode, encoding="utf-8", errors="replace", closefd=False))
                    return
                except OSError:
                    pass
            if not has_redirect:
                try:
                    setattr(sys, attr, open(con_path, mode, encoding="utf-8", errors="replace"))
                except OSError:
                    pass

        _bind_stream("stdout", STD_OUTPUT_HANDLE, "w", os.O_WRONLY, "CONOUT$")
        _bind_stream("stderr", STD_ERROR_HANDLE, "w", os.O_WRONLY, "CONOUT$")
        _bind_stream("stdin", STD_INPUT_HANDLE, "r", os.O_RDONLY, "CONIN$")
    except Exception:
        pass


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
    _ensure_windows_console_for_terminal(
        raw_argv,
        force_console=bool(args.parse_errors or args.unknown_args),
    )
    if args.parse_errors or args.unknown_args:
        for err in args.parse_errors:
            print(f"ERROR: {err}", file=sys.stderr)
        if args.unknown_args:
            print(f"ERROR: Unknown option(s): {' '.join(args.unknown_args)}", file=sys.stderr)
        print("Run with --help for supported options.", file=sys.stderr)
        return 2
    load_elevated_env_file(args.env_file, args)
    args.env_file = None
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

    if args.list_components:
        print_component_catalog(manifest)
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
            "  --components <ids>       Select components (all|default|minimal|none|id1,id2; repeatable)\n"
            "  --skip-components <ids>  Exclude optional components (repeatable)\n"
            "  --list-components        Display product component catalog and exit\n"
            "  --replace-existing       Confirm removing and replacing prior installation\n"
            "  --no-replace             Abort if a prior installation exists\n"
            "  --update-framework-only  Refresh only the PackWrx installer/maintenance framework\n"
            "  --auto-update            Enable periodic update checks (or --no-auto-update)\n"
            "  --add-to-path            Add installation directory to PATH\n"
            "  --no-add-to-path         Skip adding to PATH\n"
            "  --desktop-shortcut       Create desktop shortcut\n"
            "  --no-desktop-shortcut    Skip desktop shortcut\n"
            "  --remote-user <user>     Username for online repository authentication\n"
            "  --remote-pass-env <var>  Env var holding password for online repository\n"
            "  --remote-pass-stdin      Read online repository password from stdin\n"
            "  --headless, --tui        Run interactive terminal installer without GUI\n"
            "  --uninstall              Uninstall from --dir\n"
        )
        return 0

    if args.resume_state:
        state = consume_handoff_state(args.resume_state, manifest.app.id)
        if not has_gui_display() or args.headless or args.silent:
            persist_creds: bool | None = None
            resume_components: set[str] | None = None
            resume_custom_values: dict[str, Any] | None = None
            resume_creds: Any = None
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
                if isinstance(state.get("selected_components"), (list, tuple, set)):
                    resume_components = {str(x) for x in state["selected_components"]}
                if isinstance(state.get("custom_values"), dict):
                    resume_custom_values = dict(state["custom_values"])
                if isinstance(state.get("remote_credentials"), dict):
                    from packwrx.engine.remote import RuntimeCredentials

                    rc = state["remote_credentials"]
                    resume_creds = RuntimeCredentials(
                        username=rc.get("username"),
                        password=rc.get("password"),
                        access_key_id=rc.get("access_key_id"),
                        secret_access_key=rc.get("secret_access_key"),
                        session_token=rc.get("session_token"),
                        sas_token=rc.get("sas_token"),
                        bearer_token=rc.get("bearer_token"),
                        private_key_path=rc.get("private_key_path"),
                        private_key_passphrase=rc.get("private_key_passphrase"),
                    )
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
                selected_components_override=resume_components,
                custom_values_override=resume_custom_values,
                remote_credentials_override=resume_creds,
            )
        from packwrx.ui.wizard import run_gui_installer

        return run_gui_installer(manifest, bundle_dir, args, resume_state=state)

    if args.update_framework_only:
        target_dir = Path(args.install_dir).resolve() if args.install_dir else Path.cwd().resolve()
        receipt = InstallReceipt.load(target_dir)
        scope = receipt.scope if receipt and receipt.scope else manifest.install.scope
        from packwrx.engine.elevation import is_dir_writable_by_current_user

        if (scope == "machine" or not is_dir_writable_by_current_user(target_dir)) and not is_elevated():
            try:
                return relaunch_elevated(
                    raw_argv,
                    gui_mode=False,
                    silent=True,
                    entry_module="packwrx.runtime.entry",
                )
            except Exception as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 1
        try:
            from packwrx.engine.installer import InstallEngine

            engine = InstallEngine(manifest, bundle_dir)
            engine.run_framework_update(
                target_dir,
                platform_name="windows" if os.name == "nt" else "linux",
                log_cb=None if args.silent else (lambda m: print(f"[PackWrx] {m}", flush=True)),
            )
            return 0
        except Exception as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1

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
