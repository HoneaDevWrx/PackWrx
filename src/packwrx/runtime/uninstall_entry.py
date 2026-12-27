"""Standalone GUI/silent uninstaller and managed updater runtime entry point."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from packwrx import __version__ as PACKWRX_VERSION
from packwrx.engine.args import parse_runtime_args
from packwrx.engine.elevation import is_elevated, relaunch_elevated
from packwrx.engine.online_updater import (
    apply_installed_app_update,
    check_installed_app_update,
    load_updater_state,
)
from packwrx.engine.receipt import InstallReceipt
from packwrx.runtime.entry import _ensure_windows_console_for_terminal
from packwrx.schema.manifest import PackWrxManifest
from packwrx.ui.headless import has_gui_display, run_headless_uninstaller


def _usage_text(app_name: str | None = None, app_version: str | None = None) -> str:
    header = (
        f"{app_name} Maintenance & Updater v{app_version} (PackWrx {PACKWRX_VERSION})"
        if app_name and app_version
        else f"PackWrx Maintenance & Updater v{PACKWRX_VERSION}"
    )
    return (
        f"{header}\n"
        "Options:\n"
        "  --check-updates   Check for available application updates\n"
        "  --apply-update    Download and apply the latest available update\n"
        "  --update-ui       Open the interactive update dialog (when GUI is available)\n"
        "  --status          Print install receipt and updater state as JSON\n"
        "  --json            Emit JSON output for --check-updates\n"
        "  --scheduled       Run in scheduled-task mode\n"
        "  --notify          Show update notification dialog if an update is available\n"
        "  --uninstall       Uninstall the application from --dir (or current folder)\n"
        "  --silent          Run unattended without interactive prompts\n"
        "  --headless        Run in headless terminal mode\n"
        "  --dir <path>      Override target installation directory\n"
        "  -v, --version     Print version information and exit\n"
        "  -h, --help        Show this help message and exit\n"
    )


def main(argv: list[str] | None = None) -> int:
    raw_argv = argv if argv is not None else sys.argv[1:]
    args = parse_runtime_args(raw_argv)
    if args.env_file:
        env_p = Path(args.env_file)
        try:
            loaded = json.loads(env_p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for k, v in loaded.items():
                    if isinstance(k, str) and isinstance(v, str):
                        os.environ[k] = v
        except Exception:
            pass
        finally:
            try:
                env_p.unlink(missing_ok=True)
            except OSError:
                pass
        args.env_file = None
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

    # Locate install_dir from --dir or frozen executable path
    if args.install_dir:
        install_dir = Path(args.install_dir).resolve()
    elif getattr(sys, "frozen", False):
        install_dir = Path(sys.executable).resolve().parent
    else:
        install_dir = Path.cwd().resolve()

    bundle_dir = install_dir / ".packwrx"
    manifest_path = bundle_dir / "manifest.json"
    manifest: PackWrxManifest | None = None
    if manifest_path.is_file():
        manifest = PackWrxManifest.from_file(manifest_path)

    if args.show_help:
        print(
            _usage_text(
                manifest.app.effective_display_name if manifest else None,
                manifest.app.version if manifest else None,
            )
        )
        return 0

    if args.show_version:
        if manifest:
            print(f"{manifest.app.effective_display_name} v{manifest.app.version} (PackWrx {PACKWRX_VERSION})")
        else:
            print(f"PackWrx {PACKWRX_VERSION}")
        return 0

    if manifest is None:
        print(f"ERROR: PackWrx metadata not found at {manifest_path}", file=sys.stderr)
        return 1

    receipt = InstallReceipt.load(install_dir)
    scope = receipt.scope if receipt else manifest.install.scope

    if args.status:
        payload = {
            "receipt": receipt.__dict__ if receipt else None,
            "updaterState": load_updater_state(install_dir),
        }
        print(json.dumps(payload, indent=2))
        return 0

    if args.update_ui:
        if has_gui_display() and not args.headless and not args.silent:
            try:
                from packwrx.ui.updater_dialog import run_gui_updater

                return run_gui_updater(manifest, bundle_dir, install_dir)
            except ImportError:
                pass
        status = check_installed_app_update(install_dir, ignore_skipped=True)
        print(status.message)
        return 0 if status.status != "error" else 1

    if args.check_updates:
        status = check_installed_app_update(install_dir, ignore_skipped=not args.scheduled)
        if args.output_json:
            print(json.dumps(status.to_dict(), indent=2))
            return 0 if status.status != "error" else 1

        if status.status == "update_available":
            auto_mode = manifest.online.auto_update.mode
            if auto_mode == "auto" and (args.scheduled or args.apply_update):
                if scope == "machine" and not is_elevated():
                    elevated_args = ["--apply-update", "--silent", "--dir", str(install_dir)]
                    if args.scheduled:
                        elevated_args.append("--scheduled")
                    try:
                        return relaunch_elevated(
                            elevated_args,
                            gui_mode=False,
                            silent=True,
                            entry_module="packwrx.runtime.uninstall_entry",
                        )
                    except Exception as exc:
                        print(f"ERROR: {exc}", file=sys.stderr)
                        return 1
                ok, msg = apply_installed_app_update(
                    install_dir,
                    status=status,
                    scheduled=args.scheduled,
                    log_cb=None if args.silent else (lambda m: print(f"[PackWrx] {m}", flush=True)),
                )
                if not args.silent:
                    print(msg)
                return 0 if ok else 1

            if (args.notify or auto_mode == "notify") and has_gui_display() and not args.headless and not args.silent:
                try:
                    from packwrx.ui.updater_dialog import run_gui_updater

                    return run_gui_updater(manifest, bundle_dir, install_dir, initial_status=status)
                except ImportError:
                    pass

        if not args.silent and not args.scheduled:
            print(status.message)
        return 0 if status.status != "error" else 1

    if args.apply_update:
        if scope == "machine" and not is_elevated():
            try:
                return relaunch_elevated(
                    raw_argv,
                    gui_mode=not (args.silent or args.headless or not has_gui_display()),
                    silent=args.silent,
                    entry_module="packwrx.runtime.uninstall_entry",
                )
            except Exception as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 1
        ok, msg = apply_installed_app_update(
            install_dir,
            scheduled=args.scheduled,
            log_cb=None if args.silent else (lambda m: print(f"[PackWrx] {m}", flush=True)),
        )
        stream = sys.stdout if ok else sys.stderr
        if not args.silent or not ok:
            print(msg, file=stream)
        return 0 if ok else 1

    # Default action: Uninstall — NEVER wipe silently without explicit --uninstall in CLI/headless/no-GUI mode.
    exe_stem = Path(sys.executable).stem.lower() if getattr(sys, "frozen", False) else ""
    dedicated_stems = {"packwrx-updater"}
    updater_exe_name = manifest.online.auto_update.updater_executable_name
    if updater_exe_name:
        dedicated_stems.add(Path(updater_exe_name).stem.lower())
    is_dedicated_updater = exe_stem in dedicated_stems
    use_headless = args.silent or args.headless or not has_gui_display()

    if not args.uninstall:
        if is_dedicated_updater or use_headless:
            print(
                "Refusing to uninstall without explicit --uninstall flag in updater or headless mode.",
                file=sys.stderr,
            )
            print(_usage_text(manifest.app.effective_display_name, manifest.app.version), file=sys.stderr)
            return 2

    if scope == "machine" and not is_elevated():
        try:
            return relaunch_elevated(
                raw_argv,
                gui_mode=not use_headless,
                silent=args.silent,
                entry_module="packwrx.runtime.uninstall_entry",
            )
        except Exception as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1

    if use_headless:
        return run_headless_uninstaller(manifest, bundle_dir, install_dir, silent=args.silent)

    try:
        from packwrx.ui.wizard import run_gui_uninstaller

        return run_gui_uninstaller(manifest, bundle_dir, install_dir)
    except ImportError:
        if not args.uninstall:
            print(
                "Refusing to uninstall without explicit --uninstall flag when GUI components are unavailable.",
                file=sys.stderr,
            )
            print(_usage_text(manifest.app.effective_display_name, manifest.app.version), file=sys.stderr)
            return 2
        return run_headless_uninstaller(manifest, bundle_dir, install_dir, silent=args.silent)


if __name__ == "__main__":
    raise SystemExit(main())
