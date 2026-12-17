"""Standalone GUI/silent uninstaller runtime entry point installed into target directory."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from packwrx.engine.args import parse_runtime_args
from packwrx.schema.manifest import PackWrxManifest
from packwrx.ui.headless import run_headless_uninstaller
from packwrx.ui.wizard import run_gui_uninstaller


def _has_gui_display() -> bool:
    if os.name == "nt":
        return True
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def main(argv: list[str] | None = None) -> int:
    args = parse_runtime_args(argv if argv is not None else sys.argv[1:])

    # Locate install_dir from frozen executable path (or --dir)
    if args.install_dir:
        install_dir = Path(args.install_dir).resolve()
    elif getattr(sys, "frozen", False):
        install_dir = Path(sys.executable).resolve().parent
    else:
        install_dir = Path.cwd().resolve()

    bundle_dir = install_dir / ".packwrx"
    manifest_path = bundle_dir / "manifest.json"
    if not manifest_path.is_file():
        print(f"ERROR: Uninstall metadata not found at {manifest_path}", file=sys.stderr)
        return 1

    manifest = PackWrxManifest.from_file(manifest_path)

    if args.silent or args.headless or not _has_gui_display():
        return run_headless_uninstaller(manifest, bundle_dir, install_dir, silent=args.silent)

    return run_gui_uninstaller(manifest, bundle_dir, install_dir)


if __name__ == "__main__":
    raise SystemExit(main())
