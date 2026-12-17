"""Tests for PackWrx self-update checker, Linux desktop Exec quoting, and uninstaller cleanup."""

from __future__ import annotations

import os
from pathlib import Path

from packwrx.engine.archive import compute_sha256, create_archive_from_dir
from packwrx.engine.hooks import InstallContext
from packwrx.engine.installer import InstallEngine, UninstallEngine
from packwrx.engine.os_integration import install_linux_desktop_integration
from packwrx.engine.updater import is_newer_version, parse_version_key
from packwrx.schema.manifest import PackWrxManifest


def test_version_comparison_calver_and_semver() -> None:
    assert is_newer_version("1.0.0", "2026.12.16-1")
    assert is_newer_version("2026.12.16-1", "2026.12.16-2")
    assert is_newer_version("2026.12.16-1-rc.1", "2026.12.16-1")
    assert not is_newer_version("2026.12.16-1", "2026.12.16-1-rc.1")
    assert not is_newer_version("2026.12.16-2", "2026.12.16-1")
    assert parse_version_key("v2026.12.16-1")[1] == ""


def test_linux_desktop_entry_uses_absolute_exec_path(tmp_path: Path, monkeypatch) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    install_dir = fake_home / ".local" / "share" / "cmakevis"
    install_dir.mkdir(parents=True)
    (install_dir / "CMakeVis.Linux").write_text("bin", encoding="utf-8")

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.honeadevwrx.CMakeVis", "name": "CMakeVis", "version": "1.0.0"},
            "payload": {"main_executable": "CMakeVis.exe", "linux_executable": "CMakeVis.Linux"},
            "install": {"linux_bin_symlinks": [{"name": "cmakevis", "target": "CMakeVis.Linux"}]},
        }
    )
    symlinks, _, desktop_file, _ = install_linux_desktop_integration(
        manifest=manifest,
        install_dir=install_dir,
        icon_source=None,
        add_to_path=False,
    )
    assert len(symlinks) == 1
    expected_abs = str(fake_home / ".local" / "bin" / "cmakevis")
    content = Path(desktop_file).read_text(encoding="utf-8")
    assert f"Exec={expected_abs} %F" in content or f'Exec="{expected_abs}" %F' in content


def test_uninstall_removes_nested_subdirectories_cleanly(tmp_path: Path) -> None:
    src = tmp_path / "src"
    (src / "mcp-host").mkdir(parents=True)
    (src / "vibeglxy.exe").write_text("cli", encoding="utf-8")
    (src / "mcp-host" / "VibeGalaxy.McpHost.exe").write_text("mcp", encoding="utf-8")

    bundle = tmp_path / "bundle"
    (bundle / "payload").mkdir(parents=True)
    arch = create_archive_from_dir(src, bundle / "payload" / "payload.zip", archive_format="zip")
    sha = compute_sha256(arch)

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.honeadevwrx.test.sub", "name": "SubTest", "version": "1.0.0", "app_type": "cli"},
            "payload": {"archive_path": "payload/payload.zip", "sha256": sha, "main_executable": "vibeglxy.exe"},
            "install": {
                "shortcuts": {"start_menu": False, "desktop": False, "linux_desktop_entry": False},
                "add_to_path": {"enabled": False},
                "launch_after_install": {"enabled": False},
            },
            "uninstaller": {"mode": "script"},
        }
    )
    (bundle / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")

    install_dir = tmp_path / "inst"
    ctx = InstallContext(
        manifest=manifest,
        bundle_dir=bundle,
        install_dir=install_dir,
        is_silent=True,
        platform="windows" if os.name == "nt" else "linux",
    )
    InstallEngine(manifest, bundle).run_install(ctx, launch_after=False)
    assert (install_dir / "mcp-host" / "VibeGalaxy.McpHost.exe").is_file()

    UninstallEngine(manifest, bundle, install_dir).run_uninstall(ctx)
    assert not (install_dir / "mcp-host").exists()
    assert not (install_dir / "vibeglxy.exe").exists()
