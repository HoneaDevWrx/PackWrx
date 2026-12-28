"""Regression and feature tests for ACLs, MemCompression, elevation window hiding, and Maintenance Tool."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import psutil
import pytest

from packwrx.engine.archive import compute_sha256
from packwrx.engine.hooks import InstallContext
from packwrx.engine.installer import InstallEngine
from packwrx.engine.maintenance import (
    apply_component_changes,
    get_installed_components,
    plan_component_changes,
)
from packwrx.engine.os_integration import (
    _matching_processes,
    close_running_processes,
    register_windows_uninstall,
)
from packwrx.engine.receipt import InstallReceipt
from packwrx.engine.remote import RemoteAssetSpec, RemotePackageSpec, RemoteReleaseManifest
from packwrx.engine.security import make_staging_dir
from packwrx.runtime import uninstall_entry
from packwrx.schema.manifest import PackWrxManifest


def _make_zip(path: Path, files: dict[str, str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, content in files.items():
            zf.writestr(rel, content)
    return path


def _make_multicomp_manifest(
    *,
    online_enabled: bool = False,
    scope: str = "user",
    include_bundled_archives: bool = True,
) -> PackWrxManifest:
    data: dict = {
        "app": {
            "id": "com.example.multimaint",
            "name": "MultiMaint",
            "display_name": "MultiMaint Studio",
            "version": "1.0.0",
            "publisher": "Example",
        },
        "payload": {
            "main_executable": "studio/app.exe" if os.name == "nt" else "studio/app",
            "archive_format": "zip",
            "archive_path": "payload/base.zip",
        },
        "install": {
            "scope": scope,
            "allow_scope_selection": True,
            "shortcuts": {"start_menu": False, "desktop": False, "linux_desktop_entry": False},
            "add_to_path": {"enabled": False},
            "launch_after_install": {"enabled": False},
            "detect_existing_install": False,
        },
        "uninstaller": {"mode": "gui", "executable_name": "uninstall"},
        "packages": [
            {
                "id": "core",
                "name": "Core Engine",
                "description": "Required engine runtime",
                "required": True,
                "default_selected": True,
                "archive_path": "payload/components/core/core.zip" if include_bundled_archives else None,
            },
            {
                "id": "gui",
                "name": "Desktop GUI",
                "description": "Graphical studio interface",
                "required": False,
                "default_selected": True,
                "size_mb": 42,
                "archive_path": "payload/components/gui/gui.zip" if include_bundled_archives else None,
            },
            {
                "id": "cli",
                "name": "CLI Tools",
                "description": "Command-line automation tools",
                "required": False,
                "default_selected": True,
                "size_mb": 12,
                "archive_path": "payload/components/cli/cli.zip" if include_bundled_archives else None,
            },
        ],
    }
    if online_enabled:
        data["online"] = {
            "enabled": True,
            "provider": "url",
            "url": "https://example.com/latest.json",
            "fallback_to_bundled_payload": False,
            "auto_update": {"enabled": True, "mode": "notify", "interval_hours": 24},
        }
    return PackWrxManifest.model_validate(data)


def _setup_multicomp_bundle(tmp_path: Path, *, online_enabled: bool = False) -> tuple[PackWrxManifest, Path, dict[str, Path]]:
    bundle = tmp_path / "bundle"
    archives: dict[str, Path] = {}
    archives["base"] = _make_zip(
        bundle / "payload" / "base.zip",
        {"engine/shared.txt": "shared-v1"},
    )
    archives["core"] = _make_zip(
        bundle / "payload" / "components" / "core" / "core.zip",
        {"engine/core.bin": "core-v1"},
    )
    archives["gui"] = _make_zip(
        bundle / "payload" / "components" / "gui" / "gui.zip",
        {"studio/app.exe" if os.name == "nt" else "studio/app": "gui-v1", "studio/ui.dat": "ui-v1"},
    )
    archives["cli"] = _make_zip(
        bundle / "payload" / "components" / "cli" / "cli.zip",
        {"cli/tool.exe" if os.name == "nt" else "cli/tool": "cli-v1"},
    )
    manifest = _make_multicomp_manifest(online_enabled=online_enabled, include_bundled_archives=True)
    return manifest, bundle, archives


class _FakeRemoteClient:
    def __init__(self, release: RemoteReleaseManifest, files_by_location: dict[str, Path]) -> None:
        self.release = release
        self.files_by_location = files_by_location
        self.downloaded_locations: list[str] = []

    def fetch_manifest(self, _platform_name: str) -> RemoteReleaseManifest:
        return self.release

    def download_file(
        self,
        location: str,
        dest_dir: Path,
        file_name: str,
        expected_sha256: str = "",
        expected_size: int | None = None,
        progress_cb=None,
    ) -> Path:
        self.downloaded_locations.append(location)
        src = self.files_by_location[location]
        dst = dest_dir / file_name
        dst.write_bytes(src.read_bytes())
        return dst


class _FakeOs:
    def __init__(self, name: str) -> None:
        self.name = name

    def __getattr__(self, item: str):
        return getattr(os, item)


@pytest.mark.skipif(os.name != "nt", reason="Windows NTFS ACL inheritance test")
def test_windows_install_inherits_parent_acls(tmp_path: Path) -> None:
    manifest, bundle, _archives = _setup_multicomp_bundle(tmp_path, online_enabled=False)
    staging = make_staging_dir(tmp_path, prefix=".test-stage-")
    assert staging.is_dir()
    install_dir = tmp_path / "InstalledApp"
    engine = InstallEngine(manifest, bundle)
    ctx = InstallContext(
        manifest=manifest,
        bundle_dir=bundle,
        install_dir=install_dir,
        selected_components={"core", "gui", "cli"},
        platform="windows",
        scope="user",
        is_silent=True,
    )
    engine.run_install(ctx, launch_after=False)

    probe_file = install_dir / "engine" / "core.bin"
    assert probe_file.is_file()
    proc = subprocess.run(
        ["icacls.exe", str(probe_file)],
        capture_output=True,
        text=True,
        check=True,
    )
    out = proc.stdout
    assert "(I)" in out, f"Expected inherited (I) ACEs on {probe_file}, got:\n{out}"
    assert "OWNER RIGHTS" not in out or len([ln for ln in out.splitlines() if "(I)" in ln]) >= 1


def test_matching_processes_ignores_bare_kernel_names_and_handles_access_denied(
    tmp_path: Path, monkeypatch
) -> None:
    install_dir = tmp_path / "MyApp"
    install_dir.mkdir()
    real_exe = install_dir / ("app.exe" if os.name == "nt" else "app")
    real_exe.write_bytes(b"bin")

    class _FakeProc:
        def __init__(self, pid: int, name: str, exe: str) -> None:
            self.pid = pid
            self._name = name
            self.info = {"pid": pid, "name": name, "exe": exe}
            self.terminated = False

        def name(self) -> str:
            return self._name

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            pass

        def wait(self, timeout: float = 0.0) -> int:
            return 0

    mem_comp = _FakeProc(4324, "MemCompression", "MemCompression")
    registry = _FakeProc(140, "Registry", "Registry")
    empty_exe = _FakeProc(500, "IdleHelper", "")
    app_proc = _FakeProc(9001, real_exe.name, str(real_exe))

    monkeypatch.chdir(install_dir)
    with patch("packwrx.engine.os_integration.psutil.process_iter", return_value=[mem_comp, registry, empty_exe, app_proc]):
        matched = _matching_processes([], install_dir=install_dir)

    assert [p.pid for p in matched] == [9001]

    # Even if wait_procs raises AccessDenied (e.g., race with protected process), close_running_processes must not crash.
    class _DeniedProc(_FakeProc):
        def wait(self, timeout: float = 0.0) -> int:
            raise psutil.AccessDenied(pid=self.pid, name=self._name)

    denied = _DeniedProc(4324, "MemCompression", "MemCompression")
    with (
        patch("packwrx.engine.os_integration._matching_processes", return_value=[denied]),
        patch(
            "packwrx.engine.os_integration.psutil.wait_procs",
            side_effect=psutil.AccessDenied(pid=4324, name="MemCompression"),
        ),
    ):
        close_running_processes(["MemCompression"], install_dir=install_dir)


def test_installer_wizard_hides_during_elevation_handoff(tmp_path: Path, monkeypatch) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox

    from packwrx.engine.args import RuntimeArgs
    from packwrx.ui.wizard import InstallerWizard

    app = QApplication.instance() or QApplication([])
    manifest, bundle, _ = _setup_multicomp_bundle(tmp_path)
    manifest.install.scope = "machine"
    wizard = InstallerWizard(manifest, bundle, RuntimeArgs())
    wizard.show()
    app.processEvents()
    assert wizard.isVisible() is True

    # Case 1: UAC cancelled (1223) -> hidden during relaunch, restored after.
    seen_visible: list[bool] = []

    def _fake_relaunch_cancel(_args, **_kwargs):
        seen_visible.append(wizard.isVisible())
        return 1223

    with (
        patch("packwrx.ui.wizard.is_elevated", return_value=False),
        patch("packwrx.ui.wizard.requires_elevation", return_value=True),
        patch("packwrx.ui.wizard.relaunch_elevated", side_effect=_fake_relaunch_cancel),
        patch.object(QMessageBox, "critical"),
    ):
        started = wizard._prepare_and_start_install()
        app.processEvents()

    assert started is False
    assert seen_visible == [False]
    assert wizard.isVisible() is True

    # Case 2: Elevated child succeeds (0) -> hidden during relaunch, stays closed after.
    seen_visible.clear()

    def _fake_relaunch_ok(_args, **_kwargs):
        seen_visible.append(wizard.isVisible())
        return 0

    with (
        patch("packwrx.ui.wizard.is_elevated", return_value=False),
        patch("packwrx.ui.wizard.requires_elevation", return_value=True),
        patch("packwrx.ui.wizard.relaunch_elevated", side_effect=_fake_relaunch_ok),
    ):
        started = wizard._prepare_and_start_install()
        app.processEvents()

    assert started is False
    assert seen_visible == [False]
    assert wizard.isVisible() is False
    wizard.close()
    app.processEvents()


def test_maintenance_engine_incremental_remove_online_add_and_legacy_reconcile(tmp_path: Path) -> None:
    manifest, bundle, archives = _setup_multicomp_bundle(tmp_path, online_enabled=False)
    inst = tmp_path / "inst"
    engine = InstallEngine(manifest, bundle)
    ctx = InstallContext(
        manifest=manifest,
        bundle_dir=bundle,
        install_dir=inst,
        selected_components={"core", "gui", "cli"},
        platform="windows" if os.name == "nt" else "linux",
        scope="user",
        is_silent=True,
    )
    receipt = engine.run_install(ctx, launch_after=False)
    assert set(receipt.componentFiles.keys()) == {"core", "gui", "cli"}
    assert "engine/shared.txt" not in receipt.componentFiles["cli"]
    cli_rel = "cli/tool.exe" if os.name == "nt" else "cli/tool"
    gui_rel = "studio/app.exe" if os.name == "nt" else "studio/app"
    assert (inst / cli_rel).is_file()
    assert (inst / gui_rel).is_file()

    # 1. Offline incremental removal of cli.
    ok, msg = apply_component_changes(inst, ["core", "gui"])
    assert ok is True, msg
    assert "removed: cli" in msg
    assert not (inst / cli_rel).exists()
    assert (inst / gui_rel).is_file()
    assert (inst / "engine" / "core.bin").is_file()
    rec_after_rm = InstallReceipt.load(inst)
    assert rec_after_rm is not None
    assert set(rec_after_rm.selectedComponents) == {"core", "gui"}
    assert "cli" not in rec_after_rm.componentFiles

    # 2. Incremental same-version online add of cli (only cli archive downloaded, NOT base).
    online_manifest = _make_multicomp_manifest(online_enabled=True, include_bundled_archives=False)
    (inst / ".packwrx" / "manifest.json").write_text(online_manifest.to_json(), encoding="utf-8")

    rel_same_ver = RemoteReleaseManifest(
        version="1.0.0",
        platform_archive=RemoteAssetSpec(
            kind="archive",
            file_name="base.zip",
            location="https://example.com/base.zip",
            size_bytes=archives["base"].stat().st_size,
            sha256=compute_sha256(archives["base"]),
        ),
        packages={
            "core": RemotePackageSpec(
                id="core",
                version="1.0.0",
                asset=RemoteAssetSpec(
                    kind="archive",
                    file_name="core.zip",
                    location="https://example.com/core.zip",
                    size_bytes=archives["core"].stat().st_size,
                    sha256=compute_sha256(archives["core"]),
                ),
            ),
            "gui": RemotePackageSpec(
                id="gui",
                version="1.0.0",
                asset=RemoteAssetSpec(
                    kind="archive",
                    file_name="gui.zip",
                    location="https://example.com/gui.zip",
                    size_bytes=archives["gui"].stat().st_size,
                    sha256=compute_sha256(archives["gui"]),
                ),
            ),
            "cli": RemotePackageSpec(
                id="cli",
                version="1.0.0",
                asset=RemoteAssetSpec(
                    kind="archive",
                    file_name="cli.zip",
                    location="https://example.com/cli.zip",
                    size_bytes=archives["cli"].stat().st_size,
                    sha256=compute_sha256(archives["cli"]),
                ),
            ),
        },
    )
    fake_client = _FakeRemoteClient(
        rel_same_ver,
        {
            "https://example.com/base.zip": archives["base"],
            "https://example.com/core.zip": archives["core"],
            "https://example.com/gui.zip": archives["gui"],
            "https://example.com/cli.zip": archives["cli"],
        },
    )
    with patch("packwrx.engine.maintenance.create_remote_client", return_value=fake_client):
        ok, msg = apply_component_changes(inst, ["core", "gui", "cli"])
    assert ok is True, msg
    assert "added: cli" in msg
    assert fake_client.downloaded_locations == ["https://example.com/cli.zip"]
    assert (inst / cli_rel).is_file()

    # 3. Legacy receipt (missing componentFiles) + offline manifest fails gracefully with clear error.
    legacy = InstallReceipt.load(inst)
    assert legacy is not None
    legacy.componentFiles = {}
    legacy.save(inst)
    offline_only = _make_multicomp_manifest(online_enabled=False, include_bundled_archives=False)
    (inst / ".packwrx" / "manifest.json").write_text(offline_only.to_json(), encoding="utf-8")
    plan = plan_component_changes(offline_only, legacy, ["core", "gui"])
    assert plan.requires_full_reconcile is True
    ok, err_msg = apply_component_changes(inst, ["core", "gui"])
    assert ok is False
    assert "online package source" in err_msg.lower()

    # 4. Legacy receipt + online source triggers full reconciliation and succeeds.
    (inst / ".packwrx" / "manifest.json").write_text(online_manifest.to_json(), encoding="utf-8")
    fake_client.downloaded_locations.clear()
    with patch("packwrx.engine.maintenance.create_remote_client", return_value=fake_client):
        ok, msg = apply_component_changes(inst, ["core", "gui"])
    assert ok is True, msg
    assert "https://example.com/base.zip" in fake_client.downloaded_locations
    assert not (inst / cli_rel).exists()
    reconciled = InstallReceipt.load(inst)
    assert reconciled is not None
    assert set(reconciled.selectedComponents) == {"core", "gui"}
    assert "cli" not in reconciled.componentFiles


def test_maintenance_wizard_offscreen_and_uninstall_hides_window(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from packwrx.ui.maintenance import MaintenanceWizard

    app = QApplication.instance() or QApplication([])
    manifest, bundle, _ = _setup_multicomp_bundle(tmp_path, online_enabled=True)
    inst = tmp_path / "inst"
    (inst / ".packwrx").mkdir(parents=True)
    (inst / ".packwrx" / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")
    InstallReceipt(
        appId=manifest.app.id,
        appName=manifest.app.effective_display_name,
        version="1.0.0",
        scope="machine",
        installDir=str(inst),
        selectedComponents=["core", "gui", "cli"],
        componentFiles={"core": ["engine/core.bin"], "gui": ["studio/app.exe"], "cli": ["cli/tool.exe"]},
    ).save(inst)

    wiz = MaintenanceWizard(manifest, bundle, inst)
    wiz.show()
    app.processEvents()
    assert not wiz.updates_card_btn.isHidden()
    assert not wiz.components_card_btn.isHidden()
    assert not wiz.uninstall_card_btn.isHidden()

    wiz._open_components_page()
    app.processEvents()
    assert wiz.action_btn.isEnabled() is False
    wiz._comp_checks["cli"].setChecked(False)
    app.processEvents()
    assert wiz.action_btn.isEnabled() is True
    assert "-1 to remove" in wiz.comp_diff_label.text()

    wiz._open_uninstall_page()
    app.processEvents()
    seen_visible: list[bool] = []
    seen_args: list[list[str]] = []

    def _fake_relaunch(args, **_kwargs):
        seen_visible.append(wiz.isVisible())
        seen_args.append(list(args))
        return 0

    with (
        patch("packwrx.ui.maintenance.is_elevated", return_value=False),
        patch("packwrx.ui.maintenance.relaunch_elevated", side_effect=_fake_relaunch),
    ):
        wiz._start_uninstall()
        app.processEvents()

    assert seen_visible == [False]
    assert seen_args == [["--uninstall", "--confirm-uninstall", "--dir", str(inst)]]
    assert wiz.isVisible() is False
    wiz.close()
    app.processEvents()


def test_uninstall_entry_maintenance_cli_routing(tmp_path: Path, monkeypatch, capsys) -> None:
    manifest, bundle, _ = _setup_multicomp_bundle(tmp_path, online_enabled=False)
    inst = tmp_path / "inst"
    InstallEngine(manifest, bundle).run_install(
        InstallContext(
            manifest=manifest,
            bundle_dir=bundle,
            install_dir=inst,
            selected_components={"core", "gui", "cli"},
            platform="windows" if os.name == "nt" else "linux",
            scope="user",
            is_silent=True,
        ),
        launch_after=False,
    )

    # --list-components prints [installed] markers
    assert uninstall_entry.main(["--list-components", "--dir", str(inst)]) == 0
    out = capsys.readouterr().out
    assert "cli" in out and "installed" in out

    # --maintenance --silent is rejected with code 2
    assert uninstall_entry.main(["--maintenance", "--silent", "--dir", str(inst)]) == 2

    # --modify-components --components core,gui --silent removes cli
    assert uninstall_entry.main(["--modify-components", "--components", "core,gui", "--silent", "--dir", str(inst)]) == 0
    states = {s.id: s.installed for s in get_installed_components(manifest, InstallReceipt.load(inst))}
    assert states == {"core": True, "gui": True, "cli": False}

    # Default interactive GUI launch opens Maintenance Tool (not Uninstaller).
    called: list[str] = []
    monkeypatch.setattr(uninstall_entry, "has_gui_display", lambda: True)
    with patch("packwrx.ui.maintenance.run_gui_maintenance", side_effect=lambda *_a, **_kw: (called.append("maint"), 0)[1]):
        assert uninstall_entry.main(["--dir", str(inst)]) == 0
    assert called == ["maint"]

    # Headless no-flag still refuses with code 2.
    monkeypatch.setattr(uninstall_entry, "has_gui_display", lambda: False)
    assert uninstall_entry.main(["--dir", str(inst)]) == 2

    # Dedicated updater no-flag still refuses with code 2.
    monkeypatch.setattr(uninstall_entry, "has_gui_display", lambda: True)
    with (
        patch.object(sys, "frozen", True, create=True),
        patch.object(sys, "executable", str(inst / "packwrx-updater.exe")),
    ):
        assert uninstall_entry.main(["--dir", str(inst)]) == 2


def test_windows_multicomp_shortcuts_and_modify_path(tmp_path: Path) -> None:
    manifest, bundle, _ = _setup_multicomp_bundle(tmp_path, online_enabled=True)
    manifest.install.shortcuts.start_menu = True
    inst = tmp_path / "inst"
    inst.mkdir()
    uninst = inst / "uninstall.exe"
    uninst.write_bytes(b"mz")
    app_exe = inst / "studio" / "app.exe"
    app_exe.parent.mkdir(parents=True)
    app_exe.write_bytes(b"mz")

    created_shortcuts: list[tuple[str, str]] = []
    captured_reg: dict[str, object] = {}

    def _fake_sc(path, _target, _wd, description="", icon_path=None, arguments=""):
        created_shortcuts.append((Path(path).name, arguments))
        return Path(path)

    def _fake_reg(**kwargs):
        captured_reg.update(kwargs)
        return "HKCU\\Software\\Test"

    engine = InstallEngine(manifest, bundle)
    ctx = SimpleNamespace(scope="user", create_desktop_shortcut=False, add_to_path=False, log=lambda _m: None)
    with (
        patch("packwrx.engine.installer.os", _FakeOs("nt")),
        patch.dict(os.environ, {"APPDATA": str(tmp_path / "appdata"), "USERPROFILE": str(tmp_path)}, clear=False),
        patch("packwrx.engine.installer.create_windows_shortcut", side_effect=_fake_sc),
        patch("packwrx.engine.installer.register_windows_uninstall", side_effect=_fake_reg),
    ):
        engine._configure_windows(
            manifest=manifest,
            install_dir=inst,
            main_exe=app_exe,
            uninstaller_path=uninst,
            updater_path=uninst,
            bundled_icon=None,
            installed_files=["studio/app.exe"],
            ctx=ctx,  # type: ignore[arg-type]
        )

    sc_map = dict(created_shortcuts)
    assert "MultiMaint Maintenance.lnk" in sc_map
    assert "--maintenance" in sc_map["MultiMaint Maintenance.lnk"]
    assert "Uninstall MultiMaint.lnk" in sc_map
    assert "--uninstall" in sc_map["Uninstall MultiMaint.lnk"]
    assert captured_reg["uninstaller_cmd"] == f'"{uninst}"'
    assert captured_reg["quiet_uninstall_cmd"] == f'"{uninst}" --uninstall --silent'
    assert captured_reg["modify_cmd"] == f'"{uninst}" --maintenance --dir "{inst}"'


@pytest.mark.skipif(os.name != "nt", reason="Windows registry test")
def test_register_windows_uninstall_sets_modify_path_and_nomodify(tmp_path: Path) -> None:
    import winreg

    manifest = _make_multicomp_manifest()
    manifest.app.id = "com.example.packwrx.test_modify_reg"
    subkey = f"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{manifest.app.id}"
    try:
        register_windows_uninstall(
            manifest=manifest,
            install_dir=tmp_path,
            uninstaller_cmd=f'"{tmp_path}\\uninstall.exe"',
            quiet_uninstall_cmd=f'"{tmp_path}\\uninstall.exe" --uninstall --silent',
            display_icon=None,
            estimated_kb=100,
            scope="user",
            modify_cmd=f'"{tmp_path}\\uninstall.exe" --maintenance --dir "{tmp_path}"',
        )
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as key:
            mod_path, _ = winreg.QueryValueEx(key, "ModifyPath")
            no_mod, _ = winreg.QueryValueEx(key, "NoModify")
            assert "--maintenance" in mod_path
            assert no_mod == 0

        register_windows_uninstall(
            manifest=manifest,
            install_dir=tmp_path,
            uninstaller_cmd=f'"{tmp_path}\\uninstall.exe"',
            quiet_uninstall_cmd=f'"{tmp_path}\\uninstall.exe" --uninstall --silent',
            display_icon=None,
            estimated_kb=100,
            scope="user",
            modify_cmd=None,
        )
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as key:
            no_mod, _ = winreg.QueryValueEx(key, "NoModify")
            assert no_mod == 1
            with pytest.raises(FileNotFoundError):
                winreg.QueryValueEx(key, "ModifyPath")
    finally:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, subkey)
        except FileNotFoundError:
            pass
