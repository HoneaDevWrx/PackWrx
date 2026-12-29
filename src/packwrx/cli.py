"""Command-line interface for PackWrx installer framework."""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

from packwrx import __version__
from packwrx.builder.bundler import build_helper, build_installer
from packwrx.engine.archive import compute_sha256, create_archive_from_dir
from packwrx.engine.args import RuntimeArgs
from packwrx.engine.updater import (
    DEFAULT_DOWNLOADS_API,
    check_for_updates,
    detect_packwrx_install,
    install_update,
)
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
    "tagline": "Short summary of what your application does",
    "description": "Describe your application's core purpose and value for end users.",
    "highlights": [
      "Highlight a flagship user-facing feature of your application",
      "Describe a key workflow or supported platform capability",
      "Optional: stays current with automatic updates"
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
        online_override=True if args.online else None,
        scope_override=args.scope,
        allow_scope_selection_override=True if args.allow_scope_selection else None,
        prebuilt_helper=args.prebuilt_helper,
        sign_command=args.sign_command,
    )
    print(f"Built PackWrx installer: {out}")
    return 0


def _cmd_build_helper(args: argparse.Namespace) -> int:
    out = build_helper(
        manifest_path=args.manifest,
        output_dir=args.output_dir,
        version_override=args.version,
        platform_override=args.platform,
        uninstaller_mode_override=args.uninstaller,
        online_override=True if args.online else None,
        sign_command=args.sign_command,
        keep_workdir=args.keep_workdir,
    )
    print(f"Built PackWrx helper: {out}")
    return 0


def _cmd_preview(args: argparse.Namespace) -> int:
    manifest_file = Path(args.manifest).resolve()
    manifest = PackWrxManifest.from_file(manifest_file)
    if args.app_version:
        manifest = manifest.model_copy(
            update={"app": manifest.app.model_copy(update={"version": args.app_version})}
        )
    detect_existing: bool | None = (
        False if (args.no_detect_existing or args.capture_screenshots) else None
    )
    rt_args = RuntimeArgs(
        capture_screenshots=args.capture_screenshots,
        install_dir=args.dir,
        app_version=args.app_version,
        detect_existing=detect_existing,
    )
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


def _cmd_update(args: argparse.Namespace) -> int:
    action = getattr(args, "action", "check") or "check"
    api_url = getattr(args, "api_url", DEFAULT_DOWNLOADS_API) or DEFAULT_DOWNLOADS_API
    if action == "install":
        ok, msg = install_update(api_url=api_url)
        stream = sys.stdout if ok else sys.stderr
        print(msg, file=stream)
        return 0 if ok else 1

    res = check_for_updates(api_url=api_url)
    print(f"Installed : v{res.current_version} ({res.install_kind})")
    if res.latest_version:
        print(f"Latest    : v{res.latest_version}")
    print(res.message)
    if res.status == "update_available" and res.asset:
        print(f"Package   : {res.asset.file_name} ({res.asset.url})")
        print("Run 'packwrx update install' to download, SHA-256 verify, and apply the update.")
    return 0 if res.status != "error" else 1


def _cmd_archive(args: argparse.Namespace) -> int:
    src_dir = Path(args.source_dir).resolve()
    if not src_dir.is_dir():
        print(f"Source directory not found: {src_dir}", file=sys.stderr)
        return 1
    out_file = Path(args.output_file).resolve()
    created = create_archive_from_dir(
        src_dir,
        out_file,
        archive_format=args.format,
        compression_level=args.level,
    )
    sha = compute_sha256(created)
    print(f"Created payload archive: {created} ({created.stat().st_size} bytes, sha256={sha})")
    return 0


def _cmd_repo_manifest(args: argparse.Namespace) -> int:
    assets_dir = Path(args.assets_dir).resolve()
    if not assets_dir.is_dir():
        print(f"Assets directory not found: {assets_dir}", file=sys.stderr)
        return 1

    base = (args.base_url or "").strip().rstrip("/")
    version = args.version.strip().lstrip("vV")
    fmt = args.format
    out_path = Path(args.output).resolve() if args.output else (assets_dir / "latest.json")

    files = sorted(
        p for p in assets_dir.iterdir()
        if p.is_file() and p.name not in (out_path.name, "latest.json")
    )

    def _describe(p: Path) -> dict[str, object]:
        loc = f"{base}/{p.name}" if base else p.name
        return {
            "fileName": p.name,
            "url": loc,
            "path": p.name,
            "sizeBytes": p.stat().st_size,
            "sha256": compute_sha256(p),
        }

    def _find(pred) -> dict[str, object] | None:
        for p in files:
            if pred(p.name.lower()):
                return _describe(p)
        return None

    win_payload = _find(lambda n: "linux" not in n and ("win" in n or "windows" in n) and n.endswith(".7z"))
    win_zip = _find(lambda n: "linux" not in n and ("win" in n or n.endswith("-portable.zip")) and n.endswith(".zip"))
    win_online_inst = _find(lambda n: "online" in n and n.endswith(".exe"))
    win_inst = _find(lambda n: "online" not in n and n.endswith(".exe"))

    lin_payload = _find(lambda n: "linux" in n and n.endswith(".7z"))
    lin_tar = _find(lambda n: "linux" in n and n.endswith((".tar.gz", ".tgz")))
    lin_online_inst = _find(lambda n: "online" in n and n.endswith(".run"))
    lin_inst = _find(lambda n: "online" not in n and n.endswith(".run"))

    win_archive = win_payload or win_zip
    lin_archive = lin_payload or lin_tar
    now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if fmt == "hdw_downloads":
        payload: dict[str, object] = {
            "schemaVersion": 1,
            "product": args.product or "app",
            "version": version,
            "packwrxVersion": __version__,
            "publishedAtUtc": now_utc,
            "releaseNotesUrl": args.release_notes_url,
            "assets": {
                "windowsOnlineInstaller": win_online_inst,
                "windowsInstaller": win_inst,
                "windowsPayload": win_payload,
                "windowsPortable": win_zip,
                "linuxOnlineInstaller": lin_online_inst,
                "linuxInstaller": lin_inst,
                "linuxPayload": lin_payload,
                "linuxTarGz": lin_tar,
                "checksums": _find(lambda n: n == "sha256sums.txt"),
            },
        }
    else:
        payload = {
            "schemaVersion": 1,
            "version": version,
            "packwrxVersion": __version__,
            "publishedAtUtc": now_utc,
            "releaseNotesUrl": args.release_notes_url,
            "platforms": {
                "windows": {
                    "archive": win_archive,
                    "installer": win_inst or win_online_inst,
                    "onlineInstaller": win_online_inst,
                },
                "linux": {
                    "archive": lin_archive,
                    "installer": lin_inst or lin_online_inst,
                    "onlineInstaller": lin_online_inst,
                },
            },
        }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"Generated PackWrx remote release manifest ({fmt}): {out_path}")
    return 0


def _cmd_doctor(_args: argparse.Namespace) -> int:
    import importlib.metadata

    install_kind, install_dir, receipt = detect_packwrx_install()
    ver_label = receipt.version if receipt and receipt.version else __version__
    print(f"PackWrx     : v{ver_label} (package {__version__}, install={install_kind})")
    if install_dir:
        print(f"Install dir : {install_dir}")
    print(f"Python      : {sys.version.split()[0]} ({sys.executable})")

    all_ok = True
    for mod in ("PySide6", "py7zr", "psutil", "pydantic", "PyInstaller"):
        try:
            ver = importlib.metadata.version(mod)
            print(f"  [OK] {mod:<12} {ver}")
        except Exception:
            print(f"  [MISSING] {mod}")
            all_ok = False
    return 0 if all_ok else 1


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
    p_bld.add_argument("--online", action="store_true", help="Enable online installer mode in built bundle")
    p_bld.add_argument("--scope", choices=["user", "machine"], default=None, help="Override install scope")
    p_bld.add_argument("--allow-scope-selection", action="store_true", help="Allow user to pick user vs global install scope")
    p_bld.add_argument("--prebuilt-helper", default=None, help="Path to prebuilt/signed uninstall or packwrx-updater binary to embed")
    p_bld.add_argument("--sign-command", default=None, help="Optional command template to sign built helper binary (supports {file})")
    p_bld.add_argument("--keep-workdir", action="store_true", help="Keep temporary PyInstaller staging directory")
    p_bld.set_defaults(func=_cmd_build)

    p_hlp = sub.add_parser("build-helper", help="Build standalone uninstall/updater helper binary for pre-signing before packwrx build")
    p_hlp.add_argument("manifest", help="Path to packwrx.json manifest")
    p_hlp.add_argument("--version", default=None, help="Override app version")
    p_hlp.add_argument("--output-dir", default=None, help="Output directory for generated helper binary")
    p_hlp.add_argument("--platform", choices=["windows", "linux"], default=None, help="Target OS flavor")
    p_hlp.add_argument("--uninstaller", choices=["gui", "script", "none"], default=None, help="Override uninstaller mode")
    p_hlp.add_argument("--online", action="store_true", help="Enable online updater mode")
    p_hlp.add_argument("--sign-command", default=None, help="Optional command template to sign built helper binary (supports {file})")
    p_hlp.add_argument("--keep-workdir", action="store_true", help="Keep temporary PyInstaller staging directory")
    p_hlp.set_defaults(func=_cmd_build_helper)

    p_prv = sub.add_parser("preview", help="Preview the themed installer wizard UI without extracting")
    p_prv.add_argument("manifest", help="Path to packwrx.json manifest")
    p_prv.add_argument("--capture-screenshots", default=None, help="Save PNG screenshots of wizard pages to directory")
    p_prv.add_argument("--version", dest="app_version", default=None, help="Override displayed app version in preview")
    p_prv.add_argument("--dir", dest="dir", default=None, help="Override displayed default install directory in preview")
    p_prv.add_argument("--no-detect-existing", action="store_true", help="Skip scanning machine for existing installations")
    p_prv.set_defaults(func=_cmd_preview)

    p_init = sub.add_parser("init", help="Create a starter packwrx.json manifest")
    p_init.add_argument("directory", nargs="?", default=".", help="Target directory")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing packwrx.json")
    p_init.set_defaults(func=_cmd_init)

    p_upd = sub.add_parser("update", help="Check for or install PackWrx updates from HoneaDevWrx")
    p_upd.add_argument("action", nargs="?", choices=["check", "install"], default="check", help="Action: check or install")
    p_upd.add_argument("--api-url", default=DEFAULT_DOWNLOADS_API, help="Override downloads API endpoint")
    p_upd.set_defaults(func=_cmd_update)

    p_arch = sub.add_parser("archive", help="Create a compressed .7z or .zip payload archive from a directory")
    p_arch.add_argument("source_dir", help="Directory containing staged application files")
    p_arch.add_argument("output_file", help="Destination archive file path (.7z or .zip)")
    p_arch.add_argument("--format", choices=["7z", "zip"], default="7z", help="Archive format (default: 7z)")
    p_arch.add_argument("--level", type=int, default=5, help="Compression level 1-9 (default: 5)")
    p_arch.set_defaults(func=_cmd_archive)

    p_rm = sub.add_parser("repo-manifest", help="Generate latest.json with SHA-256 checksums for online installers")
    p_rm.add_argument("assets_dir", help="Directory containing release archives/installers")
    p_rm.add_argument("--version", required=True, help="Release version string")
    p_rm.add_argument("--base-url", default="", help="Base URL prefix for asset links (optional)")
    p_rm.add_argument("--output", default=None, help="Output JSON path (defaults to <assets_dir>/latest.json)")
    p_rm.add_argument("--format", choices=["packwrx", "hdw_downloads"], default="packwrx", help="Manifest JSON schema")
    p_rm.add_argument("--product", default=None, help="Product slug when format=hdw_downloads")
    p_rm.add_argument("--release-notes-url", default=None, help="Optional release notes URL")
    p_rm.set_defaults(func=_cmd_repo_manifest)

    p_doc = sub.add_parser("doctor", help="Inspect PackWrx runtime dependencies and installation state")
    p_doc.set_defaults(func=_cmd_doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
