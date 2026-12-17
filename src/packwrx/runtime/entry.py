"""Main single-file installer runtime entry point for PackWrx."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from packwrx.engine.args import parse_runtime_args
from packwrx.engine.receipt import InstallReceipt
from packwrx.schema.manifest import PackWrxManifest
from packwrx.ui.headless import run_headless_installer, run_headless_uninstaller
from packwrx.ui.wizard import run_gui_installer, run_gui_uninstaller


def _resolve_bundle_dir(manifest_override: str | None = None) -> Path:
    if manifest_override:
        return Path(manifest_override).resolve().parent
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = Path(meipass) / "packwrx_bundle"
        if cand.is_dir():
            return cand
    return Path.cwd() / "packwrx_bundle"


def _has_gui_display() -> bool:
    if os.name == "nt":
        return True
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def main(argv: list[str] | None = None) -> int:
    args = parse_runtime_args(argv if argv is not None else sys.argv[1:])
    bundle_dir = _resolve_bundle_dir(args.manifest_override)
    manifest_path = Path(args.manifest_override) if args.manifest_override else (bundle_dir / "manifest.json")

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
            "  --add-to-path            Add installation directory to user PATH\n"
            "  --no-add-to-path         Skip adding to PATH\n"
            "  --desktop-shortcut       Create desktop shortcut\n"
            "  --no-desktop-shortcut    Skip desktop shortcut\n"
            "  --headless               Run terminal installer without GUI\n"
            "  --uninstall              Uninstall from --dir\n"
        )
        return 0

    if args.uninstall:
        target_dir = Path(args.install_dir) if args.install_dir else Path.cwd()
        if args.silent or args.headless or not _has_gui_display():
            return run_headless_uninstaller(manifest, bundle_dir, target_dir, silent=args.silent)
        return run_gui_uninstaller(manifest, bundle_dir, target_dir)

    # Check if installed receipt exists inside current directory when invoked as uninstall
    if Path(sys.executable).stem.lower().startswith("uninstall") and InstallReceipt.load(Path.cwd()):
        if args.silent or args.headless or not _has_gui_display():
            return run_headless_uninstaller(manifest, bundle_dir, Path.cwd(), silent=args.silent)
        return run_gui_uninstaller(manifest, bundle_dir, Path.cwd())

    if args.silent or args.headless or not _has_gui_display():
        return run_headless_installer(manifest, bundle_dir, args, silent=args.silent)

    return run_gui_installer(manifest, bundle_dir, args)


if __name__ == "__main__":
    raise SystemExit(main())
