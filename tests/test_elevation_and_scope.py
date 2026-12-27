"""Tests for global/machine installation scope, elevation handoff, and OS integration."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from packwrx.builder.bundler import build_pyinstaller_command
from packwrx.engine.elevation import (
    consume_handoff_state,
    relaunch_elevated,
    requires_elevation,
    write_handoff_state,
)
from packwrx.engine.os_integration import (
    default_install_dir,
    install_linux_desktop_integration,
    remove_linux_path_integration,
    unregister_windows_uninstall,
)
from packwrx.schema.manifest import PackWrxManifest


def test_requires_elevation_matrix(tmp_path: Path, monkeypatch) -> None:
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.elev", "name": "ElevApp"},
            "payload": {"main_executable": "ElevApp.exe"},
        }
    )
    writable_dir = tmp_path / "user_target"
    writable_dir.mkdir()

    assert not requires_elevation(manifest, "user", install_dir=writable_dir)
    assert requires_elevation(manifest, "machine", install_dir=writable_dir)
    assert requires_elevation(manifest, "user", install_dir=writable_dir, existing_scope="machine")

    manifest.install.require_elevation = True
    assert requires_elevation(manifest, "user", install_dir=writable_dir)

    manifest.install.require_elevation = False
    monkeypatch.setattr("packwrx.engine.elevation.is_dir_writable_by_current_user", lambda p: False)
    assert requires_elevation(manifest, "user", install_dir=writable_dir)


def test_default_install_dir_user_vs_machine(monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", "C:\\Users\\Alice\\AppData\\Local")
    monkeypatch.setenv("ProgramFiles", "C:\\Program Files")
    monkeypatch.setenv("ProgramData", "C:\\ProgramData")

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.dirs", "name": "MyTool"},
            "payload": {"main_executable": "MyTool.exe"},
        }
    )
    win_user = str(default_install_dir(manifest, platform_name="windows", scope="user"))
    win_mach = str(default_install_dir(manifest, platform_name="windows", scope="machine"))
    lin_user = str(default_install_dir(manifest, platform_name="linux", scope="user"))
    lin_mach = str(default_install_dir(manifest, platform_name="linux", scope="machine"))

    assert "Programs" in win_user and "MyTool" in win_user
    assert "Program Files" in win_mach and "MyTool" in win_mach
    assert "mytool" in lin_user
    assert lin_mach.replace("\\", "/").endswith("/opt/mytool")


def test_unregister_windows_uninstall_handles_hkcu_and_hklm(monkeypatch) -> None:
    if os.name != "nt":
        pytest.skip("winreg is Windows-only")
    import winreg

    deleted: list[tuple[int, str]] = []
    monkeypatch.setattr(winreg, "DeleteKey", lambda hive, subkey: deleted.append((hive, subkey)))

    unregister_windows_uninstall("HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\com.ex.u")
    unregister_windows_uninstall("HKLM\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\com.ex.m")

    assert (winreg.HKEY_CURRENT_USER, "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\com.ex.u") in deleted
    assert (winreg.HKEY_LOCAL_MACHINE, "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\com.ex.m") in deleted


def test_linux_machine_scope_integration_and_cleanup(tmp_path: Path, monkeypatch) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    root_prefix = tmp_path / "sysroot"
    install_dir = tmp_path / "opt" / "globetool"
    install_dir.mkdir(parents=True)
    (install_dir / "GlobeTool").write_text("bin", encoding="utf-8")

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.globe", "name": "GlobeTool", "version": "1.0.0"},
            "payload": {"main_executable": "GlobeTool.exe", "linux_executable": "GlobeTool"},
            "install": {"linux_bin_symlinks": [{"name": "globetool", "target": "GlobeTool"}]},
        }
    )

    symlinks, path_entries, desktop_file, _ = install_linux_desktop_integration(
        manifest=manifest,
        install_dir=install_dir,
        icon_source=None,
        add_to_path=True,
        scope="machine",
        root_prefix=root_prefix,
    )
    assert len(symlinks) == 1
    assert "usr" in Path(desktop_file).parts
    assert Path(desktop_file).is_file()
    assert len(path_entries) == 1
    profile_script = Path(path_entries[0])
    assert profile_script.is_file()
    assert "profile.d" in str(profile_script)

    # Also test user ~/.profile marker block cleanup
    profile = fake_home / ".profile"
    profile.write_text("# user existing\nexport FOO=1\n", encoding="utf-8")
    install_linux_desktop_integration(
        manifest=manifest,
        install_dir=install_dir,
        icon_source=None,
        add_to_path=True,
        scope="user",
    )
    assert "# >>> packwrx:com.example.globe >>>" in profile.read_text(encoding="utf-8")
    remove_linux_path_integration("com.example.globe", profile_files=[], scope="user")
    cleaned = profile.read_text(encoding="utf-8")
    assert "# >>> packwrx:com.example.globe >>>" not in cleaned
    assert "export FOO=1" in cleaned

    remove_linux_path_integration("com.example.globe", profile_files=[str(profile_script)], scope="machine")
    assert not profile_script.exists()


def test_elevation_loop_guard_and_handoff_state(tmp_path: Path) -> None:
    with pytest.raises(PermissionError, match="already attempted"):
        relaunch_elevated(["--elevated-relaunch"], gui_mode=False)


def test_linux_desktop_entry_matches_gui_target_and_skips_when_absent(tmp_path: Path) -> None:
    root_prefix = tmp_path / "sysroot"
    install_dir = tmp_path / "opt" / "dualapp"
    (install_dir / "cli").mkdir(parents=True)
    (install_dir / "studio").mkdir(parents=True)
    (install_dir / "cli" / "dual").write_text("cli", encoding="utf-8")
    (install_dir / "studio" / "DualApp.Linux").write_text("gui", encoding="utf-8")

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.dual", "name": "DualApp", "version": "1.0.0", "app_type": "gui"},
            "payload": {"main_executable": "studio/DualApp.exe", "linux_executable": "studio/DualApp.Linux"},
            "install": {
                "linux_bin_symlinks": [
                    {"name": "dual", "target": "cli/dual"},
                    {"name": "dual-studio", "target": "studio/DualApp.Linux"},
                ]
            },
        }
    )

    _, _, desktop_file, _ = install_linux_desktop_integration(
        manifest=manifest,
        install_dir=install_dir,
        icon_source=None,
        add_to_path=False,
        scope="machine",
        root_prefix=root_prefix,
    )
    assert desktop_file
    content = Path(desktop_file).read_text(encoding="utf-8")
    assert "dual-studio %F" in content
    assert "/dual %F" not in content and "\\dual %F" not in content

    # Headless CLI-only install (no studio/DualApp.Linux) must not emit a .desktop entry
    headless_dir = tmp_path / "opt" / "headless"
    (headless_dir / "cli").mkdir(parents=True)
    (headless_dir / "cli" / "dual").write_text("cli", encoding="utf-8")
    _, _, no_desktop, _ = install_linux_desktop_integration(
        manifest=manifest,
        install_dir=headless_dir,
        icon_source=None,
        add_to_path=False,
        scope="machine",
        root_prefix=tmp_path / "sysroot2",
    )
    assert no_desktop == ""

    handoff = write_handoff_state({"scope": "machine", "install_dir": str(tmp_path)}, app_id="com.example.h")
    assert handoff.is_file()
    loaded = consume_handoff_state(handoff, app_id="com.example.h")
    assert loaded["scope"] == "machine"
    assert not handoff.exists()


def test_bundler_sets_uac_admin_only_when_fixed_machine_or_required(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("--uac-admin flag is Windows PE specific")
    entry = tmp_path / "entry.py"
    entry.write_text("pass\n", encoding="utf-8")

    cmd_admin = build_pyinstaller_command(
        entry_script=entry,
        exe_base_name="Setup",
        dist_dir=tmp_path / "dist",
        work_dir=tmp_path / "work",
        spec_dir=tmp_path / "spec",
        add_datas=[],
        icon_ico=None,
        version_file=None,
        console=False,
        uac_admin=True,
    )
    assert "--uac-admin" in cmd_admin

    cmd_user = build_pyinstaller_command(
        entry_script=entry,
        exe_base_name="Setup",
        dist_dir=tmp_path / "dist",
        work_dir=tmp_path / "work",
        spec_dir=tmp_path / "spec",
        add_datas=[],
        icon_ico=None,
        version_file=None,
        console=False,
        uac_admin=False,
    )
    assert "--uac-admin" not in cmd_user


def test_relaunch_elevated_preserves_env_on_linux_and_handles_uac_cancel(tmp_path: Path, monkeypatch) -> None:
    import packwrx.engine.elevation as elev

    # Linux sudo preserves --remote-pass-env and --remote-key-env
    with monkeypatch.context() as m:
        m.setattr(elev.os, "name", "posix")
        m.setenv("PACKWRX_TEST_PW", "s3cr3t")
        m.setattr(elev.shutil, "which", lambda cmd: f"/usr/bin/{cmd}" if cmd == "sudo" else None)
        captured: list[list[str]] = []
        m.setattr(
            elev.subprocess,
            "run",
            lambda cmd, check=False: (captured.append(list(cmd)) or SimpleNamespace(returncode=0)),
        )
        rc = elev.relaunch_elevated(
            ["--silent", "--remote-pass-env", "PACKWRX_TEST_PW", "--remote-key-env=PACKWRX_TEST_KEY"],
            gui_mode=False,
            silent=True,
        )
        assert rc == 0
        assert captured
        assert "--preserve-env=PACKWRX_TEST_PW" in captured[0]
        assert not any("s3cr3t" in tok for tok in captured[0])

    # Real Windows ShellExecuteExW 64-bit WinDLL path returns 1223 on ERROR_CANCELLED
    if os.name == "nt":
        import ctypes

        def _fake_fn(ret):
            def _call(*args, **kwargs):
                return ret

            return _call

        fake_shell32 = SimpleNamespace(ShellExecuteExW=_fake_fn(0))
        fake_kernel32 = SimpleNamespace(
            WaitForSingleObject=_fake_fn(0),
            GetExitCodeProcess=_fake_fn(1),
            CloseHandle=_fake_fn(1),
        )

        def fake_windll(name, use_last_error=False):
            assert use_last_error is True
            return fake_shell32 if name == "shell32" else fake_kernel32

        with monkeypatch.context() as m:
            m.setattr(ctypes, "WinDLL", fake_windll)
            m.setattr(ctypes, "get_last_error", lambda: 1223)
            rc_uac = elev.relaunch_elevated(["--silent"], gui_mode=True)
            assert rc_uac == 1223


def test_load_elevated_env_file_guards_and_allowlist(tmp_path: Path, monkeypatch) -> None:
    import json
    import tempfile
    import packwrx.engine.elevation as elev

    outside = tmp_path / "packwrx-env-outside.json"
    outside.write_text(json.dumps({"ALLOWED_PW": "secret"}), encoding="utf-8")
    args_elev = SimpleNamespace(elevated_relaunch=True, remote_pass_env="ALLOWED_PW", remote_key_env=None)
    monkeypatch.delenv("ALLOWED_PW", raising=False)
    monkeypatch.delenv("EVIL_VAR", raising=False)

    # Outside tempdir: ignored and NOT unlinked
    elev.load_elevated_env_file(str(outside), args_elev)
    assert outside.is_file()
    assert "ALLOWED_PW" not in os.environ

    # Inside tempdir, valid prefix, NOT elevated_relaunch: ignored and NOT unlinked
    fd, tmp_name = tempfile.mkstemp(prefix="packwrx-env-", suffix=".json")
    os.close(fd)
    inside = Path(tmp_name)
    inside.write_text(json.dumps({"ALLOWED_PW": "s3cr3t", "EVIL_VAR": "boom"}), encoding="utf-8")
    args_no_elev = SimpleNamespace(elevated_relaunch=False, remote_pass_env="ALLOWED_PW", remote_key_env=None)
    elev.load_elevated_env_file(str(inside), args_no_elev)
    assert inside.is_file()
    assert "ALLOWED_PW" not in os.environ

    # Inside tempdir + elevated_relaunch: loads ONLY allowlisted key and unlinks file
    elev.load_elevated_env_file(str(inside), args_elev)
    assert not inside.exists()
    assert os.environ.get("ALLOWED_PW") == "s3cr3t"
    assert "EVIL_VAR" not in os.environ


def test_windows_script_uninstaller_uses_registry_key_instance_getvalue(tmp_path: Path) -> None:
    from packwrx.engine.installer import InstallEngine
    from packwrx.schema.manifest import PackWrxManifest

    manifest = PackWrxManifest.model_validate(
        {
            "schema_version": 1,
            "app": {"id": "com.example.ps", "name": "PsApp", "version": "1.0.0"},
            "payload": {"source_dir": "./src", "main_executable": "app.exe", "linux_executable": "app"},
            "uninstaller": {"mode": "script", "executable_name": "uninstall"},
        }
    )
    inst_dir = tmp_path / "inst"
    inst_dir.mkdir()
    engine = InstallEngine(manifest, tmp_path / "bundle")
    ps_path = engine._write_windows_script_uninstaller(inst_dir, "uninstall", manifest, scope="user")
    content = ps_path.read_text(encoding="utf-8")
    assert "OpenSubKey('Environment', $true)" in content
    assert "$rkEnv.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)" in content
    assert "[Microsoft.Win32.Registry]::GetValue(" not in content


def test_step_sidebar_footer_button_handles_qt_clicked_bool(monkeypatch) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QApplication, QPushButton
    from packwrx.schema.manifest import PackWrxManifest
    from packwrx.themes.presets import THEME_PRESETS
    from packwrx.ui.widgets import StepSidebar

    app = QApplication.instance() or QApplication([])
    assert app is not None
    opened: list[str] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: (opened.append(url.toString()) or True))

    manifest = PackWrxManifest.model_validate(
        {
            "schema_version": 1,
            "app": {"id": "com.example.ui", "name": "UiApp", "version": "1.0.0", "publisher": "HoneaDevWrx", "publisher_url": "https://www.honeadevwrx.com"},
            "payload": {"source_dir": "./src", "main_executable": "app.exe", "linux_executable": "app"},
        }
    )
    sidebar = StepSidebar(manifest, THEME_PRESETS["honeadevwrx"], None, None, ["Welcome", "Finish"])
    pub_btn = sidebar.findChild(QPushButton, "GhostLinkBtn")
    assert pub_btn is not None
    pub_btn.click()
    assert opened == ["https://www.honeadevwrx.com"]


def test_elevation_rejects_dangerous_env_keys_and_non_json_suffix(tmp_path: Path, monkeypatch) -> None:
    import json
    import tempfile
    from types import SimpleNamespace
    from packwrx.engine.elevation import _collect_secret_env_keys, load_elevated_env_file

    monkeypatch.setenv("PATH", "C:\\Windows")
    monkeypatch.setenv("LD_PRELOAD", "/tmp/evil.so")
    monkeypatch.setenv("PACKWRX_SAFE_TOKEN", "secret123")
    keys = _collect_secret_env_keys([
        "--remote-pass-env=PATH",
        "--remote-key-env=LD_PRELOAD",
        "--remote-pass-env=PACKWRX_SAFE_TOKEN",
    ])
    assert keys == ["PACKWRX_SAFE_TOKEN"]

    fd, bad_name = tempfile.mkstemp(prefix="packwrx-env-", suffix=".txt")
    os.close(fd)
    Path(bad_name).write_text(json.dumps({"PACKWRX_SAFE_TOKEN": "should_not_load"}), encoding="utf-8")
    try:
        monkeypatch.delenv("PACKWRX_SAFE_TOKEN", raising=False)
        args = SimpleNamespace(elevated_relaunch=True, remote_pass_env="PACKWRX_SAFE_TOKEN", remote_key_env=None)
        load_elevated_env_file(bad_name, args)
        assert os.environ.get("PACKWRX_SAFE_TOKEN") is None
    finally:
        Path(bad_name).unlink(missing_ok=True)


def test_run_sign_command_rejects_empty_and_strips_compound_windows_quotes(monkeypatch, tmp_path: Path) -> None:
    import subprocess
    from packwrx.builder import bundler

    target = tmp_path / "app.exe"
    target.write_bytes(b"MZ")
    with pytest.raises(ValueError, match="empty"):
        bundler._run_sign_command("   ", target)

    captured: list[str] = []
    monkeypatch.setattr(bundler.os, "name", "nt")
    monkeypatch.setattr(subprocess, "run", lambda parts, check=False: (captured.extend(parts), SimpleNamespace(returncode=0))[1])
    bundler._run_sign_command('signtool.exe /d="My App" /f="{file}"', target)
    assert "/d=My App" in captured
    assert f"/f={target}" in captured

    with pytest.raises(ValueError, match="empty"):
        bundler._run_sign_command('""', target)
    with monkeypatch.context() as m:
        m.setattr(bundler.os, "name", "posix")
        with pytest.raises(ValueError, match="empty"):
            bundler._run_sign_command("''", target)
    captured.clear()
    bundler._run_sign_command('signtool.exe /d "O\'Brien" /f "{file}"', target)
    assert "O'Brien" in captured


def test_round6_elevation_denylist_and_case_insensitive_last_wins(monkeypatch) -> None:
    from packwrx.engine.elevation import _collect_secret_env_keys, _is_safe_secret_env_name

    for blocked in ("QT_PLUGIN_PATH", "SSL_CERT_FILE", "HTTP_PROXY", "HOME", "DOTNET_ROOT"):
        assert not _is_safe_secret_env_name(blocked), blocked
        monkeypatch.setenv(blocked, "bad")

    monkeypatch.setenv("FIRST_PW", "1")
    monkeypatch.setenv("LAST_PW", "2")
    monkeypatch.setenv("KEY_ENV", "k")
    keys = _collect_secret_env_keys([
        "--remote-pass-env=FIRST_PW",
        "--REMOTE-PASS-ENV=LAST_PW",
        "--remote-key-env", '"KEY_ENV"',
        "--remote-pass-env=QT_PLUGIN_PATH",
    ])
    # Wait: QT_PLUGIN_PATH overrides last_by_flag['--remote-pass-env'], so it is dropped (not falling back to FIRST_PW)
    assert keys == ["KEY_ENV"]

    keys2 = _collect_secret_env_keys([
        "--remote-pass-env=FIRST_PW",
        "--REMOTE-PASS-ENV=LAST_PW",
        "--remote-key-env", '"KEY_ENV"',
    ])
    assert keys2 == ["LAST_PW", "KEY_ENV"]
