"""Pass 4 regression tests for PackWrx fixes."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import py7zr
import pytest

from packwrx.engine.archive import extract_archive
from packwrx.engine.installer import InstallEngine, _build_windows_self_delete_ps, _normalize_linux_machine_metadata
from packwrx.engine.receipt import InstallReceipt
from packwrx.engine.scheduler import register_update_scheduler
from packwrx.schema.manifest import PackWrxManifest


class _FakeOs:
    def __init__(self, name: str) -> None:
        self.name = name

    def __getattr__(self, attr: str):
        return getattr(os, attr)


def _make_manifest(app_id: str = "com.test.p4", name: str = "TestP4") -> PackWrxManifest:
    return PackWrxManifest.model_validate(
        {
            "app": {"id": app_id, "name": name, "version": "1.0.0", "publisher": "Test"},
            "payload": {"main_executable": "studio/app.exe", "executable_windows": "studio/app.exe", "executable_linux": "studio/app"},
            "install": {
                "scope": "user",
                "shortcuts": {"start_menu": True, "desktop": False},
                "replace_existing_policy": "abort",
            },
            "online": {
                "enabled": True,
                "provider": "url",
                "url": "https://example.com/latest.json",
                "auto_update": {"enabled": True, "mode": "notify", "interval_hours": 24},
            },
            "uninstaller": {"mode": "gui"},
        }
    )


def test_windows_self_delete_ps_waits_for_pid() -> None:
    script = _build_windows_self_delete_ps(r"C:\Apps\Foo\uninstall.exe", r"C:\Apps\Foo", wait_pid=12345)
    assert "Wait-Process -Id 12345 -Timeout 60" in script
    assert "Remove-Item -LiteralPath $exe" in script


def test_archive_normalizes_dll_to_0644_on_posix_machine_scope(tmp_path: Path) -> None:
    arch = tmp_path / "payload.7z"
    src_dll = tmp_path / "System.Runtime.dll"
    src_dll.write_bytes(b"mz")
    with py7zr.SevenZipFile(arch, "w") as sz:
        sz.write(src_dll, "studio/System.Runtime.dll")

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    observed: list[tuple[Path, int]] = []
    fake_os = SimpleNamespace(
        name="posix",
        chmod=lambda path, mode, *a, **kw: observed.append((Path(path), mode)),
        path=os.path,
        walk=os.walk,
    )
    with patch("packwrx.engine.archive.os", fake_os):
        extract_archive(arch, out_dir, machine_scope=True)

    dll_modes = [m for p, m in observed if p.name == "System.Runtime.dll"]
    assert 0o644 in dll_modes


def test_normalize_linux_machine_metadata_preserves_credentials_0600(tmp_path: Path) -> None:
    meta = tmp_path / ".packwrx"
    hooks = meta / "hooks"
    hooks.mkdir(parents=True)
    (meta / "manifest.json").write_text("{}", encoding="utf-8")
    (meta / "credentials.dat").write_bytes(b"secret")
    (hooks / "hook.py").write_text("# hook", encoding="utf-8")
    (tmp_path / ".hdw-install.json").write_text("{}", encoding="utf-8")

    observed: dict[str, int] = {}
    fake_os = SimpleNamespace(
        name="posix",
        chmod=lambda path, mode, *a, **kw: observed.__setitem__(Path(path).name, mode),
        walk=os.walk,
        stat=os.stat,
    )
    with patch("packwrx.engine.installer.os", fake_os):
        _normalize_linux_machine_metadata(tmp_path)

    assert observed.get("credentials.dat") == 0o600
    assert observed.get("manifest.json") == 0o644
    assert observed.get(".hdw-install.json") == 0o644


def test_scheduler_linux_machine_notify_uses_xdg_autostart(tmp_path: Path) -> None:
    manifest = _make_manifest()
    updater = tmp_path / "opt" / "testp4" / "updater"
    updater.parent.mkdir(parents=True)
    updater.write_text("#!/bin/sh\n", encoding="utf-8")

    fake_os = SimpleNamespace(name="posix", chmod=lambda *_a, **_kw: None)
    with patch("packwrx.engine.scheduler.os", fake_os):
        unit_name, files = register_update_scheduler(
            manifest=manifest,
            install_dir=updater.parent,
            updater_path=updater,
            scope="machine",
            platform_name="linux",
            linux_root_prefix=tmp_path,
        )

    assert unit_name
    assert len(files) == 1
    desktop_path = Path(files[0])
    assert "xdg" in desktop_path.parts and "autostart" in desktop_path.parts
    assert desktop_path.is_file()
    content = desktop_path.read_text(encoding="utf-8")
    assert "Type=Application" in content
    expected_exec = str(updater).replace("\\", "\\\\")
    assert expected_exec in content


def test_windows_cli_only_creates_updater_and_uninstaller_shortcuts(tmp_path: Path) -> None:
    manifest = _make_manifest()
    engine = InstallEngine(manifest, tmp_path)
    install_dir = tmp_path / "inst"
    install_dir.mkdir()
    missing_gui = install_dir / "studio" / "app.exe"  # NOT installed (CLI-only)
    upd = install_dir / "updater.exe"
    uninst = install_dir / "uninstall.exe"
    upd.write_bytes(b"upd")
    uninst.write_bytes(b"uninst")

    created: list[Path] = []

    def fake_shortcut(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        created.append(Path(path))
        return Path(path)

    ctx = SimpleNamespace(
        scope="user",
        add_to_path=False,
        create_desktop_shortcut=False,
        log=lambda _m: None,
    )
    with (
        patch("packwrx.engine.installer.os", _FakeOs("nt")),
        patch.dict(
            os.environ,
            {"APPDATA": str(tmp_path / "appdata"), "USERPROFILE": str(tmp_path)},
            clear=False,
        ),
        patch("packwrx.engine.installer.create_windows_shortcut", side_effect=fake_shortcut),
        patch("packwrx.engine.installer.register_windows_uninstall", return_value="HKCU\\Test"),
    ):
        shortcuts, _paths, _reg = engine._configure_windows(
            manifest=manifest,
            install_dir=install_dir,
            main_exe=missing_gui,
            uninstaller_path=uninst,
            updater_path=upd,
            bundled_icon=None,
            installed_files=[],
            ctx=ctx,  # type: ignore[arg-type]
        )

    names = [p.name for p in created]
    assert "Check for TestP4 Updates.lnk" in names
    assert "TestP4 Maintenance.lnk" in names
    assert "Uninstall TestP4.lnk" in names
    assert "TestP4.lnk" not in names
    assert len(shortcuts) == 3


def test_abort_policy_does_not_block_autoupdate_flag() -> None:
    # Verify installer allows ctx.is_autoupdate even when replace_existing_policy == "abort".
    src = Path(__file__).resolve().parents[1] / "src" / "packwrx" / "engine" / "installer.py"
    text = src.read_text(encoding="utf-8")
    assert 'if policy == "abort" and not ctx.is_autoupdate:' in text


def test_entry_imports_any_and_wizard_handles_posix_cancel_codes() -> None:
    entry_src = (Path(__file__).resolve().parents[1] / "src" / "packwrx" / "runtime" / "entry.py").read_text(encoding="utf-8")
    assert "from typing import Any" in entry_src
    wiz_src = (Path(__file__).resolve().parents[1] / "src" / "packwrx" / "ui" / "wizard.py").read_text(encoding="utf-8")
    assert "(1223, 126, 127)" in wiz_src
    assert "launch_result_file" in wiz_src
    assert 'if chosen_scope == "user" and existing_scope == "machine" and not is_elevated():' in wiz_src


def test_cross_dir_replacement_preserves_shared_registry_key(tmp_path: Path, monkeypatch) -> None:
    import py7zr
    from packwrx.engine.existing import detect_existing_installations
    from packwrx.engine.hooks import InstallContext

    src = tmp_path / "src"
    src.mkdir()
    (src / "app.exe").write_text("v2", encoding="utf-8")
    arch = tmp_path / "payload.7z"
    with py7zr.SevenZipFile(arch, "w") as sz:
        sz.write(src / "app.exe", "studio/app.exe")

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.test.sharedreg", "name": "SharedReg", "version": "2.0.0", "publisher": "Test"},
            "payload": {"archive_path": "payload.7z", "main_executable": "studio/app.exe"},
            "install": {
                "scope": "user",
                "shortcuts": {"start_menu": False, "desktop": False, "linux_desktop_entry": False},
                "add_to_path": {"enabled": False},
                "launch_after_install": {"enabled": False},
            },
            "uninstaller": {"mode": "script"},
        }
    )
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "payload.7z").write_bytes(arch.read_bytes())

    dir_v1 = tmp_path / "dir_v1"
    dir_v2 = tmp_path / "dir_v2"
    dir_v1.mkdir()
    (dir_v1 / "app.exe").write_text("v1", encoding="utf-8")
    shared_key = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\com.test.sharedreg"
    InstallReceipt(
        appId="com.test.sharedreg",
        appName="SharedReg",
        version="1.0.0",
        platform="windows",
        scope="user",
        installDir=str(dir_v1),
        mainExecutable="studio/app.exe",
        files=["app.exe"],
        uninstallRegistryKey=shared_key,
    ).save(dir_v1)

    unregistered: list[str] = []
    monkeypatch.setattr("packwrx.engine.installer.register_windows_uninstall", lambda **_kw: shared_key)
    monkeypatch.setattr("packwrx.engine.installer.unregister_windows_uninstall", lambda key: unregistered.append(key))

    existing = detect_existing_installations(manifest, target_dir=dir_v1, platform_name="windows")
    InstallEngine(manifest, bundle).run_install(
        InstallContext(
            manifest=manifest,
            bundle_dir=bundle,
            install_dir=dir_v2,
            is_silent=True,
            replace_existing_confirmed=True,
            existing_installations=existing,
            platform="windows",
        )
    )
    assert shared_key not in unregistered


def test_pass5_windows_upgrade_and_rollback_preserve_scheduled_task(tmp_path: Path, monkeypatch) -> None:
    import py7zr
    from packwrx.engine.existing import detect_existing_installations
    from packwrx.engine.hooks import InstallContext

    src = tmp_path / "src"
    src.mkdir()
    (src / "app.exe").write_text("v2", encoding="utf-8")
    arch = tmp_path / "payload.7z"
    with py7zr.SevenZipFile(arch, "w") as sz:
        sz.write(src / "app.exe", "studio/app.exe")

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.test.p5task", "name": "P5Task", "version": "2.0.0", "publisher": "Test"},
            "payload": {"archive_path": "payload.7z", "main_executable": "studio/app.exe"},
            "install": {
                "scope": "user",
                "shortcuts": {"start_menu": False, "desktop": False, "linux_desktop_entry": False},
                "add_to_path": {"enabled": False},
                "launch_after_install": {"enabled": False},
            },
            "uninstaller": {"mode": "script"},
        }
    )
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "payload.7z").write_bytes(arch.read_bytes())

    inst = tmp_path / "inst"
    inst.mkdir()
    (inst / "app.exe").write_text("v1", encoding="utf-8")
    InstallReceipt(
        appId="com.test.p5task",
        appName="P5Task",
        version="1.0.0",
        platform="windows",
        scope="user",
        installDir=str(inst),
        mainExecutable="studio/app.exe",
        files=["app.exe"],
        updateTaskName="",
        autoUpdateEnabled=True,
    ).save(inst)

    deleted_tasks: list[list[str]] = []
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr("packwrx.engine.scheduler.os", _FakeOs("nt"))
    monkeypatch.setattr(
        "packwrx.engine.scheduler.subprocess.run",
        lambda cmd, **_kw: deleted_tasks.append(list(cmd)),
    )
    monkeypatch.setattr("packwrx.engine.installer.register_windows_uninstall", lambda **_kw: "")
    monkeypatch.setattr("packwrx.engine.installer.unregister_windows_uninstall", lambda _key: None)
    existing = detect_existing_installations(manifest, target_dir=inst, platform_name="windows")
    InstallEngine(manifest, bundle).run_install(
        InstallContext(
            manifest=manifest,
            bundle_dir=bundle,
            install_dir=inst,
            is_silent=True,
            replace_existing_confirmed=True,
            existing_installations=existing,
            platform="windows",
        )
    )
    assert not any("schtasks.exe" in c[0].lower() and "/Delete" in c for c in deleted_tasks)


def test_pass5_linux_upgrade_preserves_profile_and_user_cron(tmp_path: Path, monkeypatch) -> None:
    import py7zr
    from packwrx.engine.existing import detect_existing_installations
    from packwrx.engine.hooks import InstallContext
    from packwrx.engine.os_integration import _profile_block_markers

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    begin_m, end_m = _profile_block_markers("com.test.p5linux")
    profile = fake_home / ".profile"
    profile.write_text(f"{begin_m}\nexport PATH=/opt/test:$PATH\n{end_m}\n", encoding="utf-8")

    src = tmp_path / "src"
    src.mkdir()
    (src / "app").write_text("v2", encoding="utf-8")
    arch = tmp_path / "payload.7z"
    with py7zr.SevenZipFile(arch, "w") as sz:
        sz.write(src / "app", "app")

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.test.p5linux", "name": "P5Linux", "version": "2.0.0", "publisher": "Test"},
            "payload": {"archive_path": "payload.7z", "main_executable": "app", "linux_executable": "app"},
            "install": {
                "scope": "user",
                "shortcuts": {"start_menu": False, "desktop": False, "linux_desktop_entry": False},
                "add_to_path": {"enabled": True, "default_checked": True},
                "launch_after_install": {"enabled": False},
            },
            "uninstaller": {"mode": "script"},
        }
    )
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "payload.7z").write_bytes(arch.read_bytes())

    inst = tmp_path / "inst"
    inst.mkdir()
    (inst / "app").write_text("v1", encoding="utf-8")
    InstallReceipt(
        appId="com.test.p5linux",
        appName="P5Linux",
        version="1.0.0",
        platform="linux",
        scope="user",
        installDir=str(inst),
        mainExecutable="app",
        files=["app"],
        pathEntries=[str(inst)],
        autoUpdateEnabled=True,
    ).save(inst)

    monkeypatch.setattr("packwrx.engine.os_integration.Path.home", lambda: fake_home)
    monkeypatch.setattr("packwrx.engine.installer.install_linux_desktop_integration", lambda **_kw: ([], [str(inst)], "", ""))
    monkeypatch.setattr("packwrx.engine.installer.write_linux_install_index", lambda *_a, **_kw: None)
    # Direct test of _cleanup_receipt_artifacts respecting remove_user_profile_block=False and remove_user_cron=False
    from packwrx.engine.installer import _cleanup_receipt_artifacts

    cron_calls: list[list[str]] = []
    fake_os = SimpleNamespace(name="posix", chmod=lambda *_a, **_kw: None)
    loaded_rc = InstallReceipt.load(inst)
    monkeypatch.setattr("packwrx.engine.scheduler.os", fake_os)
    monkeypatch.setattr("packwrx.engine.scheduler.shutil.which", lambda name: "/usr/bin/crontab" if name == "crontab" else None)
    monkeypatch.setattr("packwrx.engine.scheduler.subprocess.run", lambda cmd, **_kw: cron_calls.append(list(cmd)))

    _cleanup_receipt_artifacts(
        inst,
        loaded_rc,
        fallback_app_id="com.test.p5linux",
        scope="user",
        platform_name="linux",
        remove_os_integrations=True,
        remove_files=False,
        remove_linux_index=False,
        remove_scheduler_fallback=False,
        remove_user_profile_block=False,
        remove_user_cron=False,
    )
    assert begin_m in profile.read_text(encoding="utf-8")
    assert not cron_calls


def test_pass5_headless_abort_policy_allows_autoupdate(tmp_path: Path) -> None:
    import py7zr
    from packwrx.engine.args import parse_runtime_args
    from packwrx.ui.headless import run_headless_installer

    src = tmp_path / "src"
    src.mkdir()
    (src / "app.exe").write_text("v2", encoding="utf-8")
    arch = tmp_path / "payload.7z"
    with py7zr.SevenZipFile(arch, "w") as sz:
        sz.write(src / "app.exe", "app.exe")
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "payload.7z").write_bytes(arch.read_bytes())

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.test.p5abort", "name": "P5Abort", "version": "2.0.0", "publisher": "Test"},
            "payload": {"archive_path": "payload.7z", "main_executable": "app.exe"},
            "install": {
                "scope": "user",
                "replace_existing_policy": "abort",
                "shortcuts": {"start_menu": False, "desktop": False, "linux_desktop_entry": False},
                "add_to_path": {"enabled": False},
                "launch_after_install": {"enabled": False},
            },
            "uninstaller": {"mode": "script"},
        }
    )
    inst = tmp_path / "inst"
    inst.mkdir()
    (inst / "app.exe").write_text("v1", encoding="utf-8")
    InstallReceipt(
        appId="com.test.p5abort",
        appName="P5Abort",
        version="1.0.0",
        platform="windows" if os.name == "nt" else "linux",
        scope="user",
        installDir=str(inst),
        mainExecutable="app.exe",
        files=["app.exe"],
    ).save(inst)

    rc = run_headless_installer(
        manifest,
        bundle,
        parse_runtime_args(["--silent", "--autoupdate", "--no-launch", "--dir", str(inst)]),
        silent=True,
    )
    assert rc == 0
    assert (inst / "app.exe").read_text(encoding="utf-8") == "v2"


def test_pass5_frozen_windows_uninstall_external_exe_removes_empty_dir(tmp_path: Path, monkeypatch) -> None:
    from packwrx.engine.hooks import InstallContext
    from packwrx.engine.installer import UninstallEngine

    inst = tmp_path / "inst"
    inst.mkdir()
    (inst / "app.exe").write_text("v1", encoding="utf-8")
    InstallReceipt(
        appId="com.test.p5extuninst",
        appName="P5ExtUninst",
        version="1.0.0",
        platform="windows",
        scope="user",
        installDir=str(inst),
        mainExecutable="app.exe",
        files=["app.exe"],
    ).save(inst)

    ext_exe = tmp_path / "other" / "setup.exe"
    ext_exe.parent.mkdir()
    ext_exe.write_bytes(b"mz")
    manifest = _make_manifest(app_id="com.test.p5extuninst", name="P5ExtUninst")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr("packwrx.engine.installer.sys.frozen", True, raising=False)
    monkeypatch.setattr("packwrx.engine.installer.sys.executable", str(ext_exe))
    monkeypatch.setattr("packwrx.engine.installer.os", _FakeOs("nt"))
    monkeypatch.setattr("packwrx.engine.installer.unregister_windows_uninstall", lambda _key: None)
    UninstallEngine(manifest, tmp_path, inst).run_uninstall(
        InstallContext(manifest=manifest, bundle_dir=tmp_path, install_dir=inst, is_silent=True, platform="windows")
    )
    assert not inst.exists()


def test_pass5_scheduler_xdg_autostart_uses_double_quote_escaping(tmp_path: Path) -> None:
    manifest = _make_manifest(app_id="com.test.p5space", name="P5 Space")
    updater = tmp_path / "opt" / "Neural Studio" / "updater"
    updater.parent.mkdir(parents=True)
    updater.write_text("#!/bin/sh\n", encoding="utf-8")

    fake_os = SimpleNamespace(name="posix", chmod=lambda *_a, **_kw: None)
    with patch("packwrx.engine.scheduler.os", fake_os):
        _unit, files = register_update_scheduler(
            manifest=manifest,
            install_dir=updater.parent,
            updater_path=updater,
            scope="machine",
            platform_name="linux",
            linux_root_prefix=tmp_path,
        )
    content = Path(files[0]).read_text(encoding="utf-8")
    escaped_updater = str(updater).replace("\\", "\\\\")
    assert f'Exec="{escaped_updater}"' in content
    assert "'" not in content.split("Exec=", 1)[1].splitlines()[0]


def test_pass5_hooks_loader_supports_utf8_bom_profile_preserve(tmp_path: Path) -> None:
    import json
    from packwrx.engine.hooks import InstallContext, load_hooks

    bundle = tmp_path / "bundle"
    hooks_dir = bundle / "hooks"
    hooks_dir.mkdir(parents=True)
    hook_file = hooks_dir / "sample_bom_hooks.py"
    hook_file.write_text(
        "import json\n"
        "from pathlib import Path\n"
        "from packwrx.engine.hooks import PackWrxHooks\n"
        "class SampleBomHooks(PackWrxHooks):\n"
        "    def after_extract(self, ctx):\n"
        "        profile_path = Path(ctx.install_dir) / 'install-profile.json'\n"
        "        data = json.loads(profile_path.read_text(encoding='utf-8-sig'))\n"
        "        profile_path.write_text(json.dumps(data), encoding='utf-8')\n",
        encoding="utf-8",
    )

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.test.p5bom", "name": "P5Bom", "version": "1.0.0", "publisher": "Test"},
            "payload": {"main_executable": "app.exe"},
            "hooks": {"script": "hooks/sample_bom_hooks.py"},
        }
    )
    hooks, _mod = load_hooks(manifest, bundle)

    inst = tmp_path / "inst"
    inst.mkdir()
    (inst / "install-profile.json").write_bytes(b'\xef\xbb\xbf{"defaultAirgap": false}')
    ctx = InstallContext(
        manifest=manifest,
        bundle_dir=bundle,
        install_dir=inst,
        custom_values={},
        is_silent=True,
        platform="windows",
    )
    hooks.after_extract(ctx)
    updated = json.loads((inst / "install-profile.json").read_text(encoding="utf-8"))
    assert updated["defaultAirgap"] is False


def test_windows_quiet_uninstall_cmd_includes_uninstall_flag(tmp_path: Path) -> None:
    manifest = _make_manifest()
    captured: dict[str, str] = {}
    uninst = tmp_path / "uninstall.exe"
    uninst.write_bytes(b"mz")
    app_exe = tmp_path / "studio" / "app.exe"
    app_exe.parent.mkdir(parents=True)
    app_exe.write_bytes(b"mz")

    def _fake_register_windows_uninstall(**kwargs):
        captured["uninstaller_cmd"] = kwargs["uninstaller_cmd"]
        captured["quiet_uninstall_cmd"] = kwargs["quiet_uninstall_cmd"]
        return "HKCU\\Software\\Test"

    engine = InstallEngine(manifest=manifest, bundle_dir=tmp_path)
    ctx = SimpleNamespace(scope="user", create_desktop_shortcut=False, add_to_path=False)
    # Swap only the installer module's `os` (like the start-menu test above); patching the global
    # os.name would make pathlib try to build WindowsPath objects on Linux CI and crash.
    with (
        patch("packwrx.engine.installer.os", _FakeOs("nt")),
        patch.dict(
            os.environ,
            {"APPDATA": str(tmp_path / "appdata"), "USERPROFILE": str(tmp_path)},
            clear=False,
        ),
        patch("packwrx.engine.installer.create_windows_shortcut", return_value=tmp_path / "noop.lnk"),
        patch("packwrx.engine.installer.register_windows_uninstall", side_effect=_fake_register_windows_uninstall),
    ):
        engine._configure_windows(
            manifest=manifest,
            install_dir=tmp_path,
            main_exe=app_exe,
            uninstaller_path=uninst,
            updater_path=None,
            bundled_icon=None,
            installed_files=["studio/app.exe"],
            ctx=ctx,
        )

    assert captured["quiet_uninstall_cmd"] == f'"{uninst}" --uninstall --silent'
    assert captured["uninstaller_cmd"] == f'"{uninst}"'


def test_uninstall_entry_custom_updater_name_requires_uninstall_flag(tmp_path: Path) -> None:
    from packwrx.runtime import uninstall_entry

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.test.upd", "name": "UpdApp", "version": "1.0.0", "publisher": "Test"},
            "payload": {"main_executable": "app.exe"},
            "online": {
                "enabled": True,
                "provider": "url",
                "url": "https://example.com/latest.json",
                "auto_update": {
                    "enabled": True,
                    "mode": "notify",
                    "interval_hours": 24,
                    "updater_executable_name": "custom-updater.exe",
                },
            },
        }
    )
    meta = tmp_path / ".packwrx"
    meta.mkdir()
    (meta / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")

    with (
        patch.object(sys, "frozen", True, create=True),
        patch.object(sys, "executable", str(tmp_path / "custom-updater.exe")),
        patch("packwrx.runtime.uninstall_entry.has_gui_display", return_value=True),
    ):
        rc = uninstall_entry.main(["--dir", str(tmp_path)])

    assert rc == 2


def test_ensure_windows_console_force_console_attaches_on_parse_error() -> None:
    from packwrx.runtime import entry

    attached: list[int] = []

    class _K32:
        def __init__(self):
            self.GetStdHandle = self._fn(lambda _id: 0)
            self.GetFileType = self._fn(lambda _h: 0)
            self.AttachConsole = self._fn(lambda pid: (attached.append(pid), 1)[1])

        @staticmethod
        def _fn(cb):
            class _Fn:
                argtypes = None
                restype = None

                def __call__(self, *args):
                    return cb(*args)

            return _Fn()

    fake_wintypes = SimpleNamespace(DWORD=int, BOOL=int)
    fake_ctypes = SimpleNamespace(
        WinDLL=lambda *_a, **_kw: _K32(),
        c_void_p=lambda v=None: SimpleNamespace(value=v),
        wintypes=fake_wintypes,
    )
    fake_msvcrt = SimpleNamespace(open_osfhandle=lambda *_a: -1)
    with (
        patch("packwrx.runtime.entry.os.name", "nt"),
        patch.object(sys, "frozen", True, create=True),
        patch.dict(sys.modules, {"ctypes": fake_ctypes, "ctypes.wintypes": fake_wintypes, "msvcrt": fake_msvcrt}),
        patch("builtins.open", side_effect=OSError("no console")),
    ):
        entry._ensure_windows_console_for_terminal(["--unknown-flag"], force_console=True)

    assert attached == [0xFFFFFFFF]

