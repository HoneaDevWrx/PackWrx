"""Command-line interface for PackWrx installer framework."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from packwrx import __version__
from packwrx.builder.bundler import build_installer
from packwrx.engine.args import RuntimeArgs
from packwrx.schema.manifest import PackWrxManifest
from packwrx.ui.wizard import run_gui_installer

STARTER_MANIFEST = """{
  "schema_version": 1,
  "app": {
    "id": "com.example.myapp",
    "name": "MyApp",
    "display_name": "MyApp Studio",
    "version": "1.0.0",
    "publisher": "HoneaDevWrx",
    "publisher_url": "https://www.honeadevwrx.com",
    "tagline": "Modern desktop application",
    "description": "Installed cleanly with PackWrx.",
    "highlights": [
      "Zero-UAC per-user installation",
      "Clean Start Menu, Desktop & PATH integration",
      "Built-in modern uninstaller"
    ]
  },
  "payload": {
    "source_dir": "./dist/app",
    "archive_format": "7z",
    "main_executable": "MyApp.exe",
    "linux_executable": "MyApp"
  },
  "theme": {
    "preset": "honeadevwrx"
  }
}
"""


def _cmd_validate(args: argparse.Namespace) -> int:
    manifest = PackWrxManifest.from_file(args.manifest)
    print(f"Valid PackWrx manifest v{manifest.schema_version}: {manifest.app.effective_display_name} {manifest.app.version}")
    return 0


def _cmd_build(args: argparse.Namespace) -> int:
    out = build_installer(
        manifest_path=args.manifest,
        output_dir=args.output_dir,
        output_name=args.output_name,
        version_override=args.version,
        source_dir_override=args.source_dir,
        archive_override=args.archive,
        platform_override=args.platform,
        uninstaller_mode_override=args.uninstaller,
        keep_workdir=args.keep_workdir,
    )
    print(f"Built PackWrx installer: {out}")
    return 0


def _cmd_preview(args: argparse.Namespace) -> int:
    manifest_file = Path(args.manifest).resolve()
    manifest = PackWrxManifest.from_file(manifest_file)
    rt_args = RuntimeArgs(capture_screenshots=args.capture_screenshots)
    return run_gui_installer(manifest, manifest_file.parent, rt_args)


def _cmd_init(args: argparse.Namespace) -> int:
    target = Path(args.directory).resolve()
    target.mkdir(parents=True, exist_ok=True)
    out = target / "packwrx.json"
    if out.exists() and not args.force:
        print(f"File already exists: {out} (use --force to overwrite)", file=sys.stderr)
        return 1
    out.write_text(STARTER_MANIFEST, encoding="utf-8")
    print(f"Created starter manifest: {out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="packwrx",
        description="PackWrx — Modern Pure-Python cross-platform installer builder.",
    )
    parser.add_argument("-v", "--version", action="version", version=f"PackWrx {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate a PackWrx JSON manifest")
    p_val.add_argument("manifest", help="Path to packwrx.json manifest")
    p_val.set_defaults(func=_cmd_validate)

    p_bld = sub.add_parser("build", help="Bundle payload, theme, assets, and hooks into a single-file installer")
    p_bld.add_argument("manifest", help="Path to packwrx.json manifest")
    p_bld.add_argument("--version", default=None, help="Override app version (e.g. 2026.12.16-1)")
    p_bld.add_argument("--source-dir", default=None, help="Directory to compress as payload archive")
    p_bld.add_argument("--archive", default=None, help="Pre-built .zip or .7z payload archive")
    p_bld.add_argument("--output-dir", default=None, help="Output directory for generated installer")
    p_bld.add_argument("--output-name", default=None, help="Exact output executable filename")
    p_bld.add_argument("--platform", choices=["windows", "linux"], default=None, help="Target OS flavor")
    p_bld.add_argument("--uninstaller", choices=["gui", "script", "none"], default=None, help="Override uninstaller mode")
    p_bld.add_argument("--keep-workdir", action="store_true", help="Keep temporary PyInstaller staging directory")
    p_bld.set_defaults(func=_cmd_build)

    p_prv = sub.add_parser("preview", help="Preview the themed installer wizard UI without extracting")
    p_prv.add_argument("manifest", help="Path to packwrx.json manifest")
    p_prv.add_argument("--capture-screenshots", default=None, help="Save PNG screenshots of wizard pages to directory")
    p_prv.set_defaults(func=_cmd_preview)

    p_init = sub.add_parser("init", help="Create a starter packwrx.json manifest")
    p_init.add_argument("directory", nargs="?", default=".", help="Target directory")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing packwrx.json")
    p_init.set_defaults(func=_cmd_init)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
