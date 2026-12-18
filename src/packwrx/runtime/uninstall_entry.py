"""Standalone GUI/silent uninstaller and managed updater runtime entry point."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from packwrx.engine.args import parse_runtime_args
from packwrx.engine.elevation import is_elevated, relaunch_elevated
from packwrx.engine.online_updater import (
    apply_installed_app_update,
    check_installed_app_update,
    load_updater_state,
)
from packwrx.engine.receipt import InstallReceipt
from packwrx.schema.manifest import PackWrxManifest
from packwrx.ui.headless import has_gui_display, run_headless_uninstaller


def main(argv: list[str] | None = None) -> int:
    raw_argv = argv if argv is not None else sys.argv[1:]
    args = parse_runtime_args(raw_argv)

    # Locate install_dir from --dir or frozen executable path
    if args.install_dir:
        install_dir = Path(args.install_dir).resolve()
    elif getattr(sys, "frozen", False):
        install_dir = Path(sys.executable).resolve().parent
    else:
        install_dir = Path.cwd().resolve()

    bundle_dir = install_dir / ".packwrx"
    manifest_path = bundle_dir / "manifest.json"
    if not manifest_path.is_file():
        print(f"ERROR: PackWrx metadata not found at {manifest_path}", file=sys.stderr)
        return 1

    manifest = PackWrxManifest.from_file(manifest_path)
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

    # Default action: Uninstall
    use_headless = args.silent or args.headless or not has_gui_display()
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
        return run_headless_uninstaller(manifest, bundle_dir, install_dir, silent=args.silent)


if __name__ == "__main__":
    raise SystemExit(main())
