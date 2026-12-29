"""Tests for PackWrx framework self-update, console-free updater builds, and PackWrxStyle UI."""

from __future__ import annotations

import functools
import http.server
import json
import os
import subprocess
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel

import packwrx
from packwrx.builder.bundler import PYINSTALLER_HIDDEN_IMPORTS, _build_helper_binary
from packwrx.engine.archive import compute_sha256, create_archive_from_dir
from packwrx.engine.args import parse_runtime_args
from packwrx.engine.installer import InstallEngine
from packwrx.engine.online_updater import (
    AppUpdateStatus,
    apply_installed_app_update,
    check_installed_app_update,
)
from packwrx.engine.receipt import InstallReceipt
from packwrx.engine.remote import (
    RemoteAssetSpec,
    parse_remote_manifest,
    select_framework_installer,
)
from packwrx.schema.manifest import OnlineConfig, PackWrxManifest
from packwrx.ui.maintenance import MaintenanceWizard
from packwrx.ui.style import PackWrxStyle


def test_windows_cli_helper_builds_windowed_and_includes_style(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert "packwrx.ui.style" in PYINSTALLER_HIDDEN_IMPORTS
    captured: list[dict[str, object]] = []

    def fake_run_pyinstaller(**kwargs):
        captured.append(kwargs)
        out = Path(kwargs["dist_dir"]) / f"{kwargs['exe_base_name']}.exe"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"exe")
        return out

    monkeypatch.setattr("packwrx.builder.bundler._run_pyinstaller", fake_run_pyinstaller)
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.cli", "name": "CliApp", "version": "1.0.0", "app_type": "cli"},
            "payload": {"main_executable": "cli.exe"},
            "uninstaller": {"mode": "script"},
            "online": {
                "enabled": True,
                "provider": "https",
                "url": "https://example.com/latest.json",
                "auto_update": {"enabled": True},
            },
        }
    )
    out = _build_helper_binary(
        manifest=manifest,
        manifest_dir=tmp_path,
        out_dir=tmp_path / "out",
        temp_root=tmp_path / "work",
        target_platform="windows",
        ico_for_pe=None,
        ver_file=None,
        extra_hidden=[],
        omit_excludes=set(),
    )
    assert out is not None
    assert len(captured) == 1
    assert captured[0]["console"] is False
    assert "packwrx.ui.style" in captured[0]["extra_excludes"]


def test_parse_args_framework_and_maintenance_view() -> None:
    parsed = parse_runtime_args(["--update-framework-only", "--apply-framework-update", "--view", "updates"])
    assert parsed.update_framework_only is True
    assert parsed.apply_framework_update is True
    assert parsed.maintenance_view == "updates"
    assert not parsed.parse_errors

    bad = parse_runtime_args(["--view=bogus"])
    assert bad.parse_errors


def test_remote_manifest_parses_packwrx_version_and_prefers_online_installer() -> None:
    sha_a = "a" * 64
    sha_b = "b" * 64
    sha_c = "c" * 64

    cfg = OnlineConfig(enabled=True, provider="https", url="https://example.com/latest.json")
    hdw_raw = {
        "schemaVersion": 1,
        "product": "neuralstudio",
        "version": "2026.12.28-1",
        "packwrxVersion": "1.1.0",
        "assets": {
            "windowsPayload": {"fileName": "ns.7z", "url": "https://example.com/ns.7z", "sizeBytes": 100, "sha256": sha_a},
            "windowsInstaller": {"fileName": "ns-setup.exe", "url": "https://example.com/ns-setup.exe", "sizeBytes": 500, "sha256": sha_b},
            "windowsOnlineInstaller": {"fileName": "ns-online.exe", "url": "https://example.com/ns-online.exe", "sizeBytes": 50, "sha256": sha_c},
        },
    }
    parsed_hdw = parse_remote_manifest(hdw_raw, "windows", cfg)
    assert parsed_hdw.packwrx_version == "1.1.0"
    fw_hdw = select_framework_installer(parsed_hdw)
    assert fw_hdw is not None and fw_hdw.file_name == "ns-online.exe"

    native_raw = {
        "schemaVersion": 1,
        "version": "2.0.0",
        "packwrxVersion": "1.2.0",
        "platforms": {
            "windows": {
                "archive": {"fileName": "app.7z", "url": "https://example.com/app.7z", "sizeBytes": 100, "sha256": sha_a},
                "installer": {"fileName": "app-offline.exe", "url": "https://example.com/app-offline.exe", "sizeBytes": 500, "sha256": sha_b},
                "onlineInstaller": {"fileName": "app-online.exe", "url": "https://example.com/app-online.exe", "sizeBytes": 50, "sha256": sha_c},
            }
        },
    }
    parsed_nat = parse_remote_manifest(native_raw, "windows", cfg)
    assert parsed_nat.packwrx_version == "1.2.0"
    fw_nat = select_framework_installer(parsed_nat)
    assert fw_nat is not None and fw_nat.file_name == "app-online.exe"


def test_run_framework_update_preserves_app_version_components_and_creds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inst_dir = tmp_path / "installed"
    (inst_dir / ".packwrx").mkdir(parents=True)
    (inst_dir / "App.exe").write_text("existing-app-binary", encoding="utf-8")
    (inst_dir / ".packwrx" / "credentials.dat").write_bytes(b"sealed-creds-keep-me")
    plat = "windows" if os.name == "nt" else "linux"
    uninst_name = "uninstall.exe" if plat == "windows" else "uninstall"
    (inst_dir / uninst_name).write_bytes(b"old-uninstaller")

    old_receipt = InstallReceipt(
        appId="com.honeadevwrx.fwtest",
        appName="FwTest",
        version="2026.12.27-1",
        packwrxVersion="1.0.0",
        platform=plat,
        scope="user",
        installDir=str(inst_dir),
        mainExecutable="App.exe",
        uninstallerPath=str(inst_dir / uninst_name),
        updaterPath=str(inst_dir / uninst_name),
        selectedComponents=["core", "cli"],
        componentFiles={"cli": ["cli/tool.exe"]},
        packageVersions={"core": "2026.12.27-1", "cli": "2026.12.27-1"},
        files=["App.exe", uninst_name],
        pathEntries=["C:\\dummy\\cli"] if plat == "windows" else [],
        autoUpdateEnabled=True,
    )
    old_receipt.save(inst_dir)

    bundle = tmp_path / "new_bundle"
    (bundle / "uninstaller").mkdir(parents=True)
    (bundle / "hooks").mkdir(parents=True)
    (bundle / "assets").mkdir(parents=True)
    (bundle / "uninstaller" / uninst_name).write_bytes(b"new-uninstaller-v1.1")
    (bundle / "hooks" / "sample_hook.py").write_text("# updated hook", encoding="utf-8")

    new_manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.honeadevwrx.fwtest", "name": "FwTest", "version": "2026.12.29-1"},
            "payload": {"main_executable": "App.exe"},
            "packages": [
                {"id": "core", "name": "Core", "required": True},
                {"id": "cli", "name": "CLI"},
            ],
            "online": {
                "enabled": True,
                "provider": "https",
                "url": "https://example.com/latest.json",
                "auto_update": {"enabled": True},
            },
            "uninstaller": {"mode": "gui", "executable_name": "uninstall"},
        }
    )

    monkeypatch.setattr(
        InstallEngine,
        "refresh_os_integration",
        lambda self, **kw: ([], [], ["C:\\dummy\\cli"] if plat == "windows" else [], "HKCU\\Mock", "", "", []),
    )
    monkeypatch.setattr("packwrx.engine.installer.write_linux_install_index", lambda *a, **kw: None)

    updated = InstallEngine(new_manifest, bundle).run_framework_update(inst_dir, platform_name=plat)
    assert updated.packwrxVersion == packwrx.__version__
    assert updated.version == "2026.12.27-1"
    assert updated.selectedComponents == ["core", "cli"]
    assert updated.componentFiles == {"cli": ["cli/tool.exe"]}
    assert (inst_dir / "App.exe").read_text(encoding="utf-8") == "existing-app-binary"
    assert (inst_dir / uninst_name).read_bytes() == b"new-uninstaller-v1.1"
    assert (inst_dir / ".packwrx" / "credentials.dat").read_bytes() == b"sealed-creds-keep-me"
    assert (inst_dir / ".packwrx" / "hooks" / "sample_hook.py").is_file()
    saved_manifest = PackWrxManifest.from_file(inst_dir / ".packwrx" / "manifest.json")
    assert saved_manifest.app.version == "2026.12.27-1"


def test_check_and_apply_detects_framework_update_and_delegates_to_online_installer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    online_exe = repo / "App-Online-Setup-2.0.0.exe"
    online_exe.write_bytes(b"fake-online-installer")
    payload_zip = create_archive_from_dir(repo, repo / "App-2.0.0.zip", archive_format="zip")

    plat = "windows" if os.name == "nt" else "linux"
    (repo / "latest.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "version": "1.0.0",
                "packwrxVersion": "9.9.0",
                "platforms": {
                    plat: {
                        "archive": {
                            "fileName": payload_zip.name,
                            "url": f"http://127.0.0.1:{{PORT}}/{payload_zip.name}",
                            "sizeBytes": payload_zip.stat().st_size,
                            "sha256": compute_sha256(payload_zip),
                        },
                        "onlineInstaller": {
                            "fileName": online_exe.name,
                            "url": f"http://127.0.0.1:{{PORT}}/{online_exe.name}",
                            "sizeBytes": online_exe.stat().st_size,
                            "sha256": compute_sha256(online_exe),
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(repo)))
    port = server.server_address[1]
    (repo / "latest.json").write_text(
        (repo / "latest.json").read_text(encoding="utf-8").replace("{PORT}", str(port)),
        encoding="utf-8",
    )
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    try:
        inst_dir = tmp_path / "inst"
        (inst_dir / ".packwrx").mkdir(parents=True)
        manifest = PackWrxManifest.model_validate(
            {
                "app": {"id": "com.example.fwchk", "name": "FwChk", "version": "1.0.0"},
                "payload": {"main_executable": "App.exe"},
                "online": {
                    "enabled": True,
                    "provider": "http",
                    "url": f"http://127.0.0.1:{port}",
                    "allow_insecure_http": True,
                    "auto_update": {"enabled": True},
                },
            }
        )
        (inst_dir / ".packwrx" / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")
        InstallReceipt(
            appId="com.example.fwchk",
            appName="FwChk",
            version="1.0.0",
            packwrxVersion="1.0.0",
            platform=plat,
            scope="user",
            installDir=str(inst_dir),
            mainExecutable="App.exe",
        ).save(inst_dir)

        status = check_installed_app_update(inst_dir, platform_name=plat)
        assert status.status == "update_available"
        assert status.framework_update_available is True
        assert status.latest_packwrx_version == "9.9.0"
        assert status.framework_asset is not None
        assert status.framework_asset.file_name == online_exe.name

        called_cmds: list[list[str]] = []

        def fake_subproc(cmd, **kw):
            called_cmds.append(list(cmd))
            return SimpleNamespace(returncode=0)

        monkeypatch.setattr(subprocess, "run", fake_subproc)
        ok, msg = apply_installed_app_update(inst_dir, status=status)
        assert ok, msg
        assert len(called_cmds) == 1
        assert "--update-framework-only" in called_cmds[0]
        assert "--dir" in called_cmds[0]
    finally:
        server.shutdown()
        server.server_close()


def test_maintenance_wizard_shows_framework_update_callout(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    inst = tmp_path / "inst"
    inst.mkdir()

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.mui", "name": "MuiApp", "version": "1.0.0"},
            "payload": {"main_executable": "MuiApp.exe"},
            "packages": [{"id": "core", "name": "Core", "required": True}, {"id": "cli", "name": "CLI"}],
            "online": {"enabled": True, "provider": "https", "url": "https://example.com/latest.json"},
        }
    )
    InstallReceipt(
        appId="com.example.mui",
        appName="MuiApp",
        version="1.0.0",
        packwrxVersion="1.0.0",
        installDir=str(inst),
        selectedComponents=["core"],
    ).save(inst)

    preview = AppUpdateStatus(
        status="update_available",
        app_id="com.example.mui",
        app_name="MuiApp",
        current_version="1.0.0",
        latest_version="2.0.0",
        current_packwrx_version="1.0.0",
        latest_packwrx_version="1.1.0",
        framework_update_available=True,
        framework_asset=RemoteAssetSpec("Setup.exe", "https://example.com/Setup.exe", 1024, "a" * 64, kind="installer"),
        message="PackWrx Maintenance Tool v1.1.0 and MuiApp v2.0.0 are available.",
    )
    wizard = MaintenanceWizard(manifest, bundle, inst, initial_view="updates", preview_status=preview)
    wizard.show()
    app.processEvents()
    assert isinstance(app.style(), PackWrxStyle)
    assert wizard.fw_update_card.isVisible() is True
    assert "v1.1.0" in wizard.fw_update_detail_lbl.text()
    labels = [l.text() for l in wizard.fw_update_card.findChildren(QLabel)]
    assert any("INSTALLER FRAMEWORK UPDATE" in t for t in labels)
    wizard.close()
    app.processEvents()
