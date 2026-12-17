"""End-to-end install and uninstall integration tests (without touching system PATH or Start Menu)."""

from __future__ import annotations

import os
from pathlib import Path

from packwrx.engine.archive import compute_sha256, create_archive_from_dir
from packwrx.engine.hooks import InstallContext
from packwrx.engine.installer import InstallEngine, UninstallEngine
from packwrx.engine.receipt import InstallReceipt
from packwrx.schema.manifest import PackWrxManifest


def test_end_to_end_install_and_uninstall_lifecycle(tmp_path: Path) -> None:
    src = tmp_path / "app_src"
    src.mkdir()
    (src / "App.exe").write_text("binary", encoding="utf-8")
    (src / "config.json").write_text('{"ok": true}', encoding="utf-8")

    bundle = tmp_path / "bundle"
    (bundle / "payload").mkdir(parents=True)
    (bundle / "hooks").mkdir(parents=True)
    arch = create_archive_from_dir(src, bundle / "payload" / "payload.7z", archive_format="7z")
    sha = compute_sha256(arch)

    (bundle / "hooks" / "test_hooks.py").write_text(
        "from packwrx.engine.hooks import PackWrxHooks\n"
        "class H(PackWrxHooks):\n"
        "    def after_extract(self, ctx):\n"
        "        (ctx.install_dir / 'post-extract.flag').write_text('1', encoding='utf-8')\n"
        "    def after_uninstall(self, ctx):\n"
        "        marker = ctx.install_dir.parent / 'uninstall-hook-ran.flag'\n"
        "        marker.write_text('done', encoding='utf-8')\n",
        encoding="utf-8",
    )

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.e2e.test", "name": "E2EApp", "version": "2026.12.16-1"},
            "payload": {
                "archive_path": "payload/payload.7z",
                "sha256": sha,
                "main_executable": "App.exe",
            },
            "install": {
                "shortcuts": {"start_menu": False, "desktop": False, "linux_desktop_entry": False},
                "add_to_path": {"enabled": False, "default_checked": False},
                "launch_after_install": {"enabled": False, "default_checked": False},
            },
            "hooks": {"script": "hooks/test_hooks.py"},
            "uninstaller": {"mode": "script"},
        }
    )
    (bundle / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")

    install_dir = tmp_path / "target_install"
    # Pre-seed legacy Inno uninstaller files to verify upgrade cleanup
    install_dir.mkdir()
    (install_dir / "unins000.exe").write_text("legacy", encoding="utf-8")

    engine = InstallEngine(manifest, bundle)
    ctx = InstallContext(
        manifest=manifest,
        bundle_dir=bundle,
        install_dir=install_dir,
        is_silent=True,
        platform="windows" if os.name == "nt" else "linux",
    )
    receipt = engine.run_install(ctx, launch_after=False)

    assert not (install_dir / "unins000.exe").exists()
    assert (install_dir / "App.exe").is_file()
    assert (install_dir / "post-extract.flag").is_file()
    loaded = InstallReceipt.load(install_dir)
    assert loaded is not None
    assert loaded.version == "2026.12.16-1"
    assert loaded.installer == "packwrx"

    # Now clean uninstall
    if (install_dir / "post-extract.flag").exists():
        (install_dir / "post-extract.flag").unlink()
    uninst = UninstallEngine(manifest, bundle, install_dir)
    uninst.run_uninstall(ctx)
    assert (tmp_path / "uninstall-hook-ran.flag").is_file()
    assert not (install_dir / "App.exe").exists()
