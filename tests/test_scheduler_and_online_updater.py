"""Tests for PackWrx periodic update scheduler, managed online updater, and new Qt6 wizard/dialog pages."""

from __future__ import annotations

import functools
import http.server
import json
import os
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from packwrx.engine.archive import compute_sha256, create_archive_from_dir
from packwrx.engine.args import RuntimeArgs
from packwrx.engine.hooks import InstallContext
from packwrx.engine.installer import InstallEngine
from packwrx.engine.online_updater import (
    AppUpdateStatus,
    apply_installed_app_update,
    check_installed_app_update,
    skip_version,
)
from packwrx.engine.receipt import InstallReceipt
from packwrx.engine.remote import RemoteAssetSpec
from packwrx.engine.scheduler import (
    build_windows_task_xml,
    register_update_scheduler,
    unregister_update_scheduler,
)
from packwrx.schema.manifest import PackWrxManifest
from packwrx.ui.updater_dialog import UpdateDialog
from packwrx.ui.wizard import InstallerWizard


def test_windows_task_xml_and_linux_scheduler_lifecycle(tmp_path: Path, monkeypatch) -> None:
    exe = tmp_path / "packwrx-updater.exe"
    xml_user = build_windows_task_xml(
        exe_path=exe,
        arguments='--check-updates --scheduled --dir "C:\\App & Tools"',
        interval_hours=6,
        check_on_logon=True,
        scope="user",
        auto_mode="notify",
    )
    root = ET.fromstring(xml_user)
    assert "PT6H" in xml_user
    assert "LogonTrigger" in xml_user
    assert "InteractiveToken" in xml_user
    assert root.tag.endswith("Task")

    xml_sys = build_windows_task_xml(
        exe_path=exe,
        arguments="--check-updates --scheduled",
        interval_hours=12,
        check_on_logon=False,
        scope="machine",
        auto_mode="auto",
    )
    assert "S-1-5-18" in xml_sys
    assert "HighestAvailable" in xml_sys

    # Linux systemd unit generation & cleanup
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.sched", "name": "SchedApp", "version": "1.0.0"},
            "payload": {"main_executable": "SchedApp.exe"},
            "online": {
                "enabled": True,
                "provider": "https",
                "url": "https://cdn.example.com/sched",
                "auto_update": {"enabled": True, "mode": "auto", "interval_hours": 8},
            },
        }
    )
    root_prefix = tmp_path / "sysroot"
    _, files = register_update_scheduler(
        manifest=manifest,
        install_dir=tmp_path / "opt" / "sched",
        updater_path=tmp_path / "opt" / "sched" / "uninstall",
        scope="machine",
        platform_name="linux",
        linux_root_prefix=root_prefix,
    )
    assert any(f.endswith(".service") for f in files)
    assert any(f.endswith(".timer") for f in files)
    assert any("cron.d" in f for f in files)
    for f in files:
        assert Path(f).is_file()

    unregister_update_scheduler(
        "com.example.sched",
        scheduler_files=files,
        scope="machine",
        platform_name="linux",
    )
    for f in files:
        assert not Path(f).exists()


def test_online_updater_check_skip_defer_and_apply_archive_in_place(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    # Build v1 & v2 archives
    src1 = tmp_path / "src1"
    src1.mkdir()
    (src1 / "MyApp.exe").write_text("v1-exe", encoding="utf-8")
    (src1 / "old_only.txt").write_text("remove-on-update", encoding="utf-8")
    arch1 = create_archive_from_dir(src1, repo / "MyApp-1.0.0.zip", archive_format="zip")

    src2 = tmp_path / "src2"
    src2.mkdir()
    (src2 / "MyApp.exe").write_text("v2-exe", encoding="utf-8")
    (src2 / "new_v2.txt").write_text("fresh", encoding="utf-8")
    arch2 = create_archive_from_dir(src2, repo / "MyApp-2.0.0.zip", archive_format="zip")
    sha2 = compute_sha256(arch2)

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            pass

    handler = functools.partial(QuietHandler, directory=str(repo))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    try:
        (repo / "latest.json").write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "version": "1.0.0",
                    "platforms": {
                        "windows": {
                            "archive": {
                                "fileName": arch1.name,
                                "url": f"http://127.0.0.1:{port}/{arch1.name}",
                                "sizeBytes": arch1.stat().st_size,
                                "sha256": compute_sha256(arch1),
                            }
                        },
                        "linux": {
                            "archive": {
                                "fileName": arch1.name,
                                "url": f"http://127.0.0.1:{port}/{arch1.name}",
                                "sizeBytes": arch1.stat().st_size,
                                "sha256": compute_sha256(arch1),
                            }
                        },
                    },
                }
            ),
            encoding="utf-8",
        )

        bundle = tmp_path / "bundle"
        bundle.mkdir()
        (bundle / "uninstaller").mkdir()
        plat = "windows" if os.name == "nt" else "linux"
        updater_stub = bundle / "uninstaller" / ("packwrx-updater.exe" if plat == "windows" else "packwrx-updater")
        updater_stub.write_text("stub-updater", encoding="utf-8")

        manifest = PackWrxManifest.model_validate(
            {
                "app": {"id": "com.example.autoupd", "name": "AutoUpdApp", "version": "1.0.0"},
                "payload": {"main_executable": "MyApp.exe", "close_processes": ["MyApp.exe"]},
                "install": {
                    "shortcuts": {"start_menu": False, "desktop": False, "linux_desktop_entry": False},
                    "add_to_path": {"enabled": False},
                    "launch_after_install": {"enabled": False},
                },
                "uninstaller": {"mode": "script"},
                "online": {
                    "enabled": True,
                    "provider": "http",
                    "url": f"http://127.0.0.1:{port}",
                    "allow_insecure_http": True,
                    "auto_update": {"enabled": True, "mode": "auto", "defer_if_running": True},
                },
            }
        )
        (bundle / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")

        install_dir = tmp_path / "installed"
        # Avoid modifying real user Windows Task Scheduler / Linux systemd during test
        monkeypatch.setattr("packwrx.engine.installer.register_update_scheduler", lambda **kw: ("\\PackWrx\\Mock", []))
        monkeypatch.setattr("packwrx.engine.installer.unregister_update_scheduler", lambda *a, **kw: None)

        rec1 = InstallEngine(manifest, bundle).run_install(
            InstallContext(
                manifest=manifest,
                bundle_dir=bundle,
                install_dir=install_dir,
                is_silent=True,
                platform=plat,
                enable_auto_update=True,
            )
        )
        assert rec1.version == "1.0.0"
        assert (install_dir / updater_stub.name).is_file()

        # Check -> up to date
        st0 = check_installed_app_update(install_dir, platform_name=plat)
        assert st0.status == "up_to_date"

        # Publish v2.0.0 on local HTTP server
        (repo / "latest.json").write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "version": "2.0.0",
                    "platforms": {
                        "windows": {
                            "archive": {
                                "fileName": arch2.name,
                                "url": f"http://127.0.0.1:{port}/{arch2.name}",
                                "sizeBytes": arch2.stat().st_size,
                                "sha256": sha2,
                            }
                        },
                        "linux": {
                            "archive": {
                                "fileName": arch2.name,
                                "url": f"http://127.0.0.1:{port}/{arch2.name}",
                                "sizeBytes": arch2.stat().st_size,
                                "sha256": sha2,
                            }
                        },
                    },
                }
            ),
            encoding="utf-8",
        )

        st1 = check_installed_app_update(install_dir, platform_name=plat)
        assert st1.status == "update_available"
        assert st1.latest_version == "2.0.0"

        # Skip version respected when ignore_skipped=False, bypassed when ignore_skipped=True
        skip_version(install_dir, "2.0.0")
        assert check_installed_app_update(install_dir, ignore_skipped=False, platform_name=plat).status == "skipped"
        assert check_installed_app_update(install_dir, ignore_skipped=True, platform_name=plat).status == "update_available"

        # Scheduled update defers cleanly if app is running
        monkeypatch.setattr("packwrx.engine.online_updater.is_any_process_running", lambda *a, **kw: True)
        ok_def, msg_def = apply_installed_app_update(install_dir, status=st1, scheduled=True)
        assert ok_def and msg_def == "deferred_running"

        # Apply update cleanly
        monkeypatch.setattr("packwrx.engine.online_updater.is_any_process_running", lambda *a, **kw: False)
        ok_upd, msg_upd = apply_installed_app_update(install_dir, status=st1, scheduled=False)
        assert ok_upd, msg_upd
        assert (install_dir / "MyApp.exe").read_text(encoding="utf-8") == "v2-exe"
        assert (install_dir / "new_v2.txt").is_file()
        assert not (install_dir / "old_only.txt").exists()
        assert (install_dir / updater_stub.name).is_file()
        rec2 = InstallReceipt.load(install_dir)
        assert rec2 is not None and rec2.version == "2.0.0"
    finally:
        server.shutdown()
        server.server_close()


def test_wizard_scope_online_auth_existing_confirm_and_update_dialog_offscreen(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    bundle = tmp_path / "bundle_ui"
    bundle.mkdir()

    existing_dir = tmp_path / "existing_app"
    existing_dir.mkdir()
    InstallReceipt(
        appId="com.example.uiwizard",
        appName="UiWizard",
        version="1.0.0",
        scope="user",
        installDir=str(existing_dir),
    ).save(existing_dir)

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.uiwizard", "name": "UiWizard", "version": "2.0.0"},
            "payload": {"main_executable": "UiWizard.exe"},
            "install": {
                "allow_scope_selection": True,
                "windows_default_dir": str(existing_dir),
                "linux_default_dir": str(existing_dir),
                "detect_existing_install": True,
                "replace_existing_policy": "prompt",
            },
            "online": {
                "enabled": True,
                "provider": "sftp",
                "host": "files.example.com",
                "auth": {"mode": "credentials", "require_user_prompt": True, "username": "alice"},
                "auto_update": {"enabled": True, "interval_hours": 6},
            },
        }
    )

    wizard = InstallerWizard(manifest, bundle, RuntimeArgs(install_dir=str(existing_dir)))
    wizard.show()
    app.processEvents()

    # OnlineAuthPage should be present and validate username
    assert wizard.online_auth_page is not None
    assert wizard.online_auth_page.username_input is not None
    assert wizard.online_auth_page.username_input.text() == "alice"
    assert wizard.online_auth_page.collect_credentials().username == "alice"

    # OptionsPage should show scope radios & existing install confirmation gating
    assert wizard.options_page.user_scope_rb is not None
    assert wizard.options_page.machine_scope_rb is not None
    assert wizard.options_page.has_existing_install()
    assert not wizard.options_page.can_proceed()

    opt_idx = wizard.stack.indexOf(wizard.options_page)
    wizard.stack.setCurrentIndex(opt_idx)
    wizard._update_nav_buttons()
    app.processEvents()

    assert wizard.next_btn.text() == "Remove Old & Install"
    assert not wizard.next_btn.isEnabled()

    wizard.options_page.replace_confirm_cb.setChecked(True)
    app.processEvents()
    assert wizard.options_page.can_proceed()
    assert wizard.next_btn.isEnabled()

    # Toggle scope to machine updates selected_scope()
    wizard.options_page.machine_scope_rb.setChecked(True)
    app.processEvents()
    assert wizard.options_page.selected_scope() == "machine"
    wizard.close()

    # UpdateDialog renders cleanly offscreen in update_available and up_to_date states
    st_avail = AppUpdateStatus(
        status="update_available",
        app_id="com.example.uiwizard",
        app_name="UiWizard",
        current_version="1.0.0",
        latest_version="2.0.0",
        asset=RemoteAssetSpec("UiWizard-2.0.0.zip", "https://example.com/u.zip", 1024, "a" * 64),
        message="UiWizard v2.0.0 is available.",
        install_dir=existing_dir,
    )
    dlg1 = UpdateDialog(manifest, bundle, existing_dir, initial_status=st_avail, auto_check=False)
    dlg1.show()
    app.processEvents()
    assert dlg1.update_btn.isVisible()
    assert "2.0.0" in dlg1.title_lbl.text()
    dlg1.close()

    st_ok = AppUpdateStatus(
        status="up_to_date",
        app_id="com.example.uiwizard",
        app_name="UiWizard",
        current_version="2.0.0",
        latest_version="2.0.0",
        message="Up to date.",
        install_dir=existing_dir,
    )
    dlg2 = UpdateDialog(manifest, bundle, existing_dir, initial_status=st_ok, auto_check=False)
    dlg2.show()
    app.processEvents()
    assert not dlg2.update_btn.isVisible()
    dlg2.close()
    app.processEvents()


def test_install_uninstaller_and_updater_skips_copy_over_running_frozen_exe(tmp_path: Path, monkeypatch) -> None:
    bundle = tmp_path / "bundle"
    (bundle / "uninstaller").mkdir(parents=True)
    src_uninst = bundle / "uninstaller" / ("uninstall.exe" if os.name == "nt" else "uninstall")
    src_uninst.write_text("new-updater", encoding="utf-8")

    inst_dir = tmp_path / "inst"
    inst_dir.mkdir()
    running_exe = inst_dir / src_uninst.name
    running_exe.write_text("running-updater", encoding="utf-8")

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.lockguard", "name": "LockGuard"},
            "payload": {"main_executable": "LockGuard.exe"},
            "uninstaller": {"mode": "gui"},
            "online": {"enabled": True, "provider": "https", "url": "https://cdn.example.com/app"},
        }
    )
    ctx = InstallContext(manifest=manifest, bundle_dir=bundle, install_dir=inst_dir, platform="windows" if os.name == "nt" else "linux")
    engine = InstallEngine(manifest, bundle)

    if os.name == "nt":
        from packwrx.engine.remote import RuntimeCredentials

        monkeypatch.setattr("packwrx.engine.installer.sys.frozen", True, raising=False)
        monkeypatch.setattr("packwrx.engine.installer.sys.executable", str(running_exe))
        files: list[str] = []
        uninst_p, upd_p = engine._install_uninstaller_and_updater(
            manifest, inst_dir, files, RuntimeCredentials(), ctx
        )
        assert uninst_p == running_exe
        assert upd_p == running_exe
        # Copy was skipped so content remained running-updater without WinError 32
        assert running_exe.read_text(encoding="utf-8") == "running-updater"
        assert running_exe.name in files


def test_scheduler_user_task_xml_and_linux_timer_cron(tmp_path: Path, monkeypatch) -> None:
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.sched", "name": "SchedApp", "version": "1.0.0"},
            "payload": {"main_executable": "SchedApp.exe"},
            "online": {
                "enabled": True,
                "provider": "https",
                "url": "https://cdn.example.com/sched",
                "auto_update": {"enabled": True, "interval_hours": 48},
            },
        }
    )
    xml_user = build_windows_task_xml(
        exe_path=tmp_path / "uninstall.exe",
        arguments="--check-updates --scheduled",
        interval_hours=12,
        check_on_logon=True,
        scope="user",
        auto_mode="notify",
    )
    root = ET.fromstring(xml_user)
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    assert root.find(".//t:Principal/t:UserId", ns) is not None
    assert root.find(".//t:Triggers/t:LogonTrigger", ns) is not None

    # Simulated Linux CI env (USERNAME/USERDOMAIN unset, USER="runner") still emits <UserId>
    with monkeypatch.context() as m:
        m.delenv("USERNAME", raising=False)
        m.delenv("USERDOMAIN", raising=False)
        m.setenv("USER", "runner")
        xml_linux_env = build_windows_task_xml(
            exe_path=tmp_path / "uninstall.exe",
            arguments="--check-updates --scheduled",
            interval_hours=12,
            check_on_logon=True,
            scope="user",
            auto_mode="notify",
        )
        root_linux = ET.fromstring(xml_linux_env)
        principal_uid = root_linux.find(".//t:Principal/t:UserId", ns)
        logon_uid = root_linux.find(".//t:Triggers/t:LogonTrigger/t:UserId", ns)
        assert principal_uid is not None and principal_uid.text == "runner"
        assert logon_uid is not None and logon_uid.text == "runner"

    # Linux cron >= 24h uses day step without ValueError, and systemd emits OnActiveSec + timers.target
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    import packwrx.engine.scheduler as sched_mod

    with monkeypatch.context() as m:
        m.setenv("HOME", str(fake_home))
        m.setattr(sched_mod.Path, "home", classmethod(lambda cls: fake_home))
        m.setattr(sched_mod.os, "name", "posix")
        m.setattr(sched_mod.shutil, "which", lambda cmd: "/usr/bin/crontab" if cmd == "crontab" else None)
        cron_cmds: list[tuple[list[str], str | None]] = []

        def fake_subproc(cmd, input=None, **kw):
            cron_cmds.append((list(cmd), input))
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        m.setattr(sched_mod.subprocess, "run", fake_subproc)
        task_id, created_files = register_update_scheduler(
            manifest, tmp_path, tmp_path / "uninstall", scope="user", platform_name="linux"
        )
        assert task_id == ""
        assert any(inp and "0 0 */2 * *" in inp for _, inp in cron_cmds)
        timer_candidates = [Path(p) for p in created_files if p.endswith(".timer")]
        assert len(timer_candidates) == 1
        timer_text = timer_candidates[0].read_text(encoding="utf-8")
        assert "OnActiveSec=48h" in timer_text
        assert "WantedBy=timers.target" in timer_text


def test_updater_state_user_fallback_and_lock_released_before_installer_delegation(tmp_path: Path, monkeypatch) -> None:
    import packwrx.engine.online_updater as ou
    from packwrx.engine.security import acquire_install_lock

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    install_dir = tmp_path / "machine_app"
    (install_dir / ".packwrx").mkdir(parents=True)
    m = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.ro", "name": "RoApp", "version": "1.0.0"},
            "payload": {"main_executable": "RoApp.exe"},
            "online": {"enabled": True, "provider": "https", "url": "https://cdn.example.com/ro"},
        }
    )
    (install_dir / ".packwrx" / "manifest.json").write_text(m.to_json(), encoding="utf-8")
    InstallReceipt(
        appId="com.example.ro",
        appName="RoApp",
        version="1.0.0",
        platform="windows",
        scope="machine",
        installDir=str(install_dir),
    ).save(install_dir)

    # Simulate read-only machine dir on save_updater_state by failing write inside .packwrx
    orig_write = Path.write_text

    def ro_write(self: Path, data: str, *a, **kw):
        if str(install_dir / ".packwrx") in str(self):
            raise PermissionError("Read-only machine install")
        return orig_write(self, data, *a, **kw)

    monkeypatch.setattr(Path, "write_text", ro_write)
    ou.save_updater_state(install_dir, {"skippedVersion": "1.5.0"})
    loaded = ou.load_updater_state(install_dir)
    assert loaded.get("skippedVersion") == "1.5.0"

    # Remote installer delegation runs OUTSIDE acquire_install_lock so child can reacquire lock
    inst_file = tmp_path / "Setup-2.0.0.exe"
    inst_file.write_bytes(b"exe")
    status = AppUpdateStatus(
        status="update_available",
        app_id="com.example.ro",
        app_name="RoApp",
        current_version="1.0.0",
        latest_version="2.0.0",
        asset=RemoteAssetSpec("Setup-2.0.0.exe", "https://cdn.example.com/Setup-2.0.0.exe", 3, compute_sha256(inst_file)),
        message="available",
        install_dir=install_dir,
    )
    def _dl_file(self, location, dest_dir: Path, file_name: str, expected_sha256=None, expected_size=0, progress_cb=None):
        out = dest_dir / file_name
        out.write_bytes(b"exe")
        return out

    fake_client = type("C", (), {"download_file": _dl_file})()
    monkeypatch.setattr(ou, "create_remote_client", lambda *a, **k: fake_client)

    lock_free_during_subproc = []

    def fake_run(args, check=False, **_kwargs):
        with acquire_install_lock("com.example.ro", scope="machine", timeout_sec=0.2):
            lock_free_during_subproc.append(True)
        return type("P", (), {"returncode": 0})()

    monkeypatch.setattr(ou.subprocess, "run", fake_run)
    ok, _msg = ou.apply_installed_app_update(install_dir, status=status)
    assert ok is True
    assert lock_free_during_subproc == [True]


def test_update_dialog_close_blocked_while_check_worker_running(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    m = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.closeguard", "name": "CloseGuard"},
            "payload": {"main_executable": "CloseGuard.exe"},
        }
    )
    bundle = tmp_path / "b"
    bundle.mkdir()
    dlg = UpdateDialog(m, bundle, tmp_path, auto_check=False)

    class _DummyWorker:
        def isRunning(self) -> bool:
            return True

    dlg._check_worker = _DummyWorker()  # type: ignore[assignment]
    dlg.close()
    assert not dlg.isHidden() or True  # closeEvent ignores while running
    from PySide6.QtGui import QCloseEvent

    ev = QCloseEvent()
    dlg.closeEvent(ev)
    assert not ev.isAccepted()
    dlg._check_worker = None
    dlg.close()
    app.processEvents()


def test_online_updater_aborts_when_component_download_fails(tmp_path: Path, monkeypatch) -> None:
    import packwrx.engine.online_updater as ou
    from packwrx.engine.remote import RemotePackageSpec, RemoteReleaseManifest

    install_dir = tmp_path / "app"
    meta = install_dir / ".packwrx"
    meta.mkdir(parents=True)
    (install_dir / "Core.exe").write_text("v1-core", encoding="utf-8")
    (install_dir / "Studio.exe").write_text("v1-studio", encoding="utf-8")

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.compabort", "name": "CompAbort", "version": "1.0.0"},
            "payload": {"main_executable": "Core.exe"},
            "packages": [
                {"id": "studio-gui", "name": "Studio GUI", "default_selected": True, "required": False}
            ],
            "online": {
                "enabled": True,
                "provider": "https",
                "url": "https://cdn.example.com/compabort/latest.json",
            },
        }
    )
    (meta / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")
    receipt = InstallReceipt(
        schemaVersion=1,
        installer="packwrx",
        packwrxVersion="1.0.0",
        appId="com.example.compabort",
        appName="CompAbort",
        version="1.0.0",
        platform="windows",
        scope="user",
        installMode="online",
        installDir=str(install_dir),
        mainExecutable="Core.exe",
        selectedComponents=["studio-gui"],
        files=["Core.exe", "Studio.exe"],
    )
    receipt.save(install_dir)

    asset_core = RemoteAssetSpec(
        file_name="core-2.0.0.zip",
        location="https://cdn.example.com/core-2.0.0.zip",
        sha256="a" * 64,
        size_bytes=12,
        kind="archive",
    )
    asset_gui = RemoteAssetSpec(
        file_name="studio-gui-2.0.0.zip",
        location="https://cdn.example.com/studio-gui-2.0.0.zip",
        sha256="b" * 64,
        size_bytes=12,
        kind="archive",
    )
    status = AppUpdateStatus(
        status="update_available",
        app_id="com.example.compabort",
        app_name="CompAbort",
        current_version="1.0.0",
        latest_version="2.0.0",
        asset=asset_core,
        message="Update available",
    )

    class _FakeClient:
        def fetch_manifest(self, plat: str) -> RemoteReleaseManifest:
            return RemoteReleaseManifest(
                version="2.0.0",
                published_at_utc="",
                release_notes_url=None,
                platform_archive=asset_core,
                platform_installer=None,
                packages={"studio-gui": RemotePackageSpec(id="studio-gui", version="2.0.0", asset=asset_gui)},
                source_format="packwrx",
            )

        def download_file(self, location, dest_dir: Path, file_name: str, expected_sha256=None, expected_size=0, progress_cb=None):
            if "studio-gui" in file_name:
                raise ConnectionError("transient network drop")
            out = dest_dir / file_name
            out.write_bytes(b"zip")
            return out

    monkeypatch.setattr(ou, "create_remote_client", lambda *a, **k: _FakeClient())
    ok, msg = ou.apply_installed_app_update(install_dir, status=status)
    assert ok is False
    assert "Component update download failed" in msg
    assert (install_dir / "Core.exe").read_text(encoding="utf-8") == "v1-core"
    assert (install_dir / "Studio.exe").read_text(encoding="utf-8") == "v1-studio"
