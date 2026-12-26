"""Tests for PackWrx self-update checker, Linux desktop Exec quoting, and uninstaller cleanup."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from packwrx.engine.archive import compute_sha256, create_archive_from_dir
from packwrx.engine.hooks import InstallContext
from packwrx.engine.installer import InstallEngine, UninstallEngine, _build_windows_self_delete_ps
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


def test_windows_self_delete_ps_retries_and_escapes_quotes() -> None:
    script = _build_windows_self_delete_ps(
        r"C:\Program Files\O'Brien\App\uninstall.exe",
        r"C:\Program Files\O'Brien\App",
    )
    assert "Start-Sleep -Milliseconds 500" in script
    assert "for ($i = 0; $i -lt 40; $i++)" in script
    assert "O''Brien\\App\\uninstall.exe" in script
    assert "O''Brien\\App'" in script


def test_write_windows_script_uninstaller_emits_retry_and_working_directory(tmp_path: Path) -> None:
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.honeadevwrx.test.ps", "name": "PsTest", "version": "1.0.0"},
            "payload": {"main_executable": "app.exe", "linux_executable": "app"},
        }
    )
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    inst_dir = tmp_path / "inst's"
    inst_dir.mkdir()

    engine = InstallEngine(manifest, bundle)
    ps_file = engine._write_windows_script_uninstaller(inst_dir, "uninstall", manifest, "user")
    text = ps_file.read_text(encoding="utf-8")
    assert "Start-Sleep -Milliseconds 500" in text
    assert "-WorkingDirectory $parentDir" in text
    assert "Split-Path -Parent $dir" in text


def test_headless_updater_imports_without_pyside6() -> None:
    code = (
        "import sys\n"
        "class _BlockQt:\n"
        "  def find_spec(self, fullname, path=None, target=None):\n"
        "    if fullname == 'PySide6' or fullname.startswith('PySide6.'):\n"
        "      raise ModuleNotFoundError('No module named PySide6')\n"
        "sys.meta_path.insert(0, _BlockQt())\n"
        "import packwrx.ui.headless\n"
        "import packwrx.runtime.uninstall_entry\n"
        "import packwrx.runtime.entry\n"
        "print('HEADLESS_OK')\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"STDERR:\n{proc.stderr}"
    assert "HEADLESS_OK" in proc.stdout


def test_self_updater_fallback_size_mismatch_and_uninstaller_corrupt_receipt(tmp_path: Path, monkeypatch) -> None:
    import packwrx.engine.updater as upd_mod
    from packwrx.engine.updater import RemoteAsset, check_for_updates, download_and_verify_asset, install_update

    # 1. check_for_updates falls back to windowsOnlineInstaller when windowsInstaller is omitted
    class _FakeResp:
        def __init__(self, body: bytes, status: int = 200) -> None:
            self.status = status
            self._bio = __import__("io").BytesIO(body)

        def read(self, n: int = -1) -> bytes:
            return self._bio.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    manifest_json = {
        "configured": True,
        "release": {
            "version": "99.0.0",
            "assets": {
                "windowsOnlineInstaller": {
                    "fileName": "PackWrx-Online-Setup-99.0.0-win-x64.exe",
                    "url": "https://cdn.example.com/PackWrx-Online-Setup-99.0.0-win-x64.exe",
                    "sizeBytes": 4,
                    "sha256": "a" * 64,
                }
            },
        },
    }
    monkeypatch.setattr(
        upd_mod,
        "_build_https_opener",
        lambda: type("O", (), {"open": lambda self, req, timeout=15: _FakeResp(__import__("json").dumps(manifest_json).encode())})(),
    )
    res = check_for_updates(current_version="1.0.0", platform_name="windows")
    assert res.status == "update_available"
    assert res.asset is not None
    assert "Online-Setup" in res.asset.file_name

    # 2. Size mismatch triggers failure cleanly
    bad_asset = RemoteAsset(
        file_name="PackWrx-Online-Setup-99.0.0-win-x64.exe",
        url="https://cdn.example.com/PackWrx-Online-Setup-99.0.0-win-x64.exe",
        size_bytes=999,
        sha256=compute_sha256(__file__),  # unused
    )
    monkeypatch.setattr(
        upd_mod,
        "_build_https_opener",
        lambda: type("O", (), {"open": lambda self, req, timeout=15: _FakeResp(b"tiny")})(),
    )
    import pytest

    with pytest.raises(ValueError, match="Size mismatch"):
        download_and_verify_asset(bad_asset, dest_dir=tmp_path / "dl")

    # 3. install_update cleans temporary directory even when subprocess returns non-zero
    temp_dl = tmp_path / "tmp_upd" / "PackWrx-Online-Setup-99.0.0-win-x64.exe"
    temp_dl.parent.mkdir()
    temp_dl.write_bytes(b"ok")
    monkeypatch.setattr(upd_mod, "check_for_updates", lambda **k: res)
    monkeypatch.setattr(upd_mod, "download_and_verify_asset", lambda a: temp_dl)
    monkeypatch.setattr(upd_mod.subprocess, "run", lambda *a, **k: type("P", (), {"returncode": 2})())
    ok, _msg = install_update(current_version="1.0.0")
    assert not ok
    assert not temp_dl.parent.exists()

    # 4. UninstallEngine survives corrupt .hdw-install.json
    inst = tmp_path / "corrupt_inst"
    inst.mkdir()
    (inst / ".hdw-install.json").write_text("{corrupt json", encoding="utf-8")
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.corrupt", "name": "CorruptApp"},
            "payload": {"main_executable": "App.exe"},
        }
    )
    bundle = tmp_path / "b"
    bundle.mkdir()
    UninstallEngine(manifest, bundle, inst).run_uninstall(
        InstallContext(manifest=manifest, bundle_dir=bundle, install_dir=inst, is_silent=True)
    )
    assert not (inst / ".hdw-install.json").exists()


def test_parse_runtime_args_reports_unknown_invalid_scope_and_dangling_values() -> None:
    from packwrx.engine.args import parse_runtime_args

    bad = parse_runtime_args(["--bogus-flag", "--scope", "enterprise", "--dir"])
    assert "--bogus-flag" in bad.unknown_args
    assert any("--scope" in e for e in bad.parse_errors)
    assert any("--dir" in e for e in bad.parse_errors)
    assert bad.scope is None
    assert bad.install_dir is None


def test_uninstall_entry_safety_flags_and_explicit_uninstall(tmp_path: Path, monkeypatch, capsys) -> None:
    from packwrx.runtime import uninstall_entry

    inst = tmp_path / "app"
    bundle = inst / ".packwrx"
    bundle.mkdir(parents=True)
    sentinel = inst / "keep-me.exe"
    sentinel.write_text("binary", encoding="utf-8")
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.safety", "name": "SafetyApp", "version": "2.3.4"},
            "payload": {"main_executable": "keep-me.exe"},
            "install": {
                "shortcuts": {"start_menu": False, "desktop": False, "linux_desktop_entry": False},
                "add_to_path": {"enabled": False},
                "launch_after_install": {"enabled": False},
            },
        }
    )
    (bundle / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")
    import json
    (inst / ".hdw-install.json").write_text(
        json.dumps({"appId": "com.example.safety", "scope": "user", "files": ["keep-me.exe"]}),
        encoding="utf-8",
    )

    # --help prints usage without removing files
    assert uninstall_entry.main(["--help", "--dir", str(inst)]) == 0
    assert "Options:" in capsys.readouterr().out
    assert sentinel.is_file()

    # --version prints version without removing files
    assert uninstall_entry.main(["--version", "--dir", str(inst)]) == 0
    assert "2.3.4" in capsys.readouterr().out
    assert sentinel.is_file()

    # Unknown flag returns 2 without removing files
    assert uninstall_entry.main(["--check-update", "--dir", str(inst)]) == 2
    assert sentinel.is_file()

    # Headless no-args refuses silent uninstall
    monkeypatch.setattr(uninstall_entry, "has_gui_display", lambda: False)
    assert uninstall_entry.main(["--dir", str(inst)]) == 2
    assert sentinel.is_file()

    # Explicit --uninstall --silent succeeds and removes files
    assert uninstall_entry.main(["--uninstall", "--silent", "--dir", str(inst)]) == 0
    assert not sentinel.exists()


def test_script_uninstallers_stop_processes_broadcast_path_and_clean_crontab(tmp_path: Path) -> None:
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.honeadevwrx.test.cli", "name": "CliTest", "version": "1.0.0", "app_type": "cli"},
            "payload": {
                "main_executable": "cli.exe",
                "linux_executable": "cli",
                "close_processes": ["cli.exe", "helper.exe"],
            },
        }
    )
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    inst = tmp_path / "inst"
    inst.mkdir()
    engine = InstallEngine(manifest, bundle)

    ps_text = engine._write_windows_script_uninstaller(inst, "uninstall", manifest, "user").read_text(encoding="utf-8")
    assert "Get-Process -Name $procName" in ps_text
    assert "'cli'" in ps_text and "'helper'" in ps_text
    assert "SendMessageTimeout" in ps_text and "0x001A" in ps_text

    sh_text = engine._write_linux_script_uninstaller(inst, "uninstall", manifest, "user").read_text(encoding="utf-8")
    assert "# packwrx-updater:{app_id}" in sh_text
    assert "crontab" in sh_text
