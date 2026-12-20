"""Regression tests covering Pass 3 PackWrx audit fixes."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from packwrx.engine.args import parse_runtime_args
from packwrx.engine.hooks import InstallContext
from packwrx.engine.installer import InstallEngine
from packwrx.engine.online_updater import check_installed_app_update
from packwrx.engine.os_integration import (
    _escape_desktop_exec_arg,
    install_linux_desktop_integration,
)
from packwrx.engine.receipt import InstallReceipt
from packwrx.engine.remote import RemoteReleaseManifest, parse_remote_manifest
from packwrx.schema.manifest import OnlineConfig, PackWrxManifest
from packwrx.ui.wizard import UninstallerWizard


def test_uninstaller_wizard_close_event_does_not_crash(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.uninst", "name": "UninstApp", "version": "1.0.0"},
            "payload": {"main_executable": "app.exe"},
        }
    )
    wiz = UninstallerWizard(manifest, tmp_path / "bundle", tmp_path / "install")
    wiz.show()
    app.processEvents()
    assert wiz.close() is True
    app.processEvents()


def test_remote_manifest_unpublished_os_does_not_inherit_top_level_packages_and_supports_tombstone() -> None:
    cfg = OnlineConfig.model_validate({"enabled": True, "provider": "https", "url": "https://example.com/latest.json"})
    raw = {
        "schemaVersion": 1,
        "version": "1.0.0",
        "platforms": {
            "windows": {
                "archive": {"fileName": "app-win.7z", "url": "https://example.com/app-win.7z", "sha256": "a" * 64},
                "packages": {
                    "cuda-backend": {"fileName": "cuda-win.7z", "url": "https://example.com/cuda-win.7z", "sha256": "b" * 64},
                },
            },
            "linux": {"archive": None, "installer": None},
        },
        "packages": {
            "shared-doc": {"fileName": "docs.7z", "url": "https://example.com/docs.7z", "sha256": "c" * 64},
            "win-only": {"fileName": "win.7z", "url": "https://example.com/win.7z", "sha256": "d" * 64},
        },
    }
    rel_lin = parse_remote_manifest(raw, "linux", cfg)
    assert rel_lin.packages == {}

    rel_win = parse_remote_manifest(raw, "windows", cfg)
    assert set(rel_win.packages.keys()) == {"shared-doc", "win-only", "cuda-backend"}

    raw_tombstone = dict(raw)
    raw_tombstone["platforms"] = {
        "windows": {
            "archive": raw["platforms"]["windows"]["archive"],
            "packages": {"win-only": None},
        }
    }
    rel_win_tomb = parse_remote_manifest(raw_tombstone, "windows", cfg)
    assert set(rel_win_tomb.packages.keys()) == {"shared-doc"}


def test_parse_runtime_args_components_and_skip_components() -> None:
    parsed = parse_runtime_args(["--silent", "--components=cli-agent,cuda-backend", "--skip-components", "studio-gui"])
    assert parsed.components == ["cli-agent", "cuda-backend"]
    assert parsed.skip_components == ["studio-gui"]

    parsed_empty = parse_runtime_args(["--components="])
    assert parsed_empty.components == []


def test_online_install_fails_cleanly_when_selected_component_missing_from_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    main_arch = tmp_path / "main.7z"
    main_arch.write_bytes(b"fake")

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.online", "name": "OnlineApp", "version": "1.0.0"},
            "payload": {"main_executable": "app.exe"},
            "online": {
                "enabled": True,
                "provider": "https",
                "url": "https://example.com/latest.json",
                "fallback_to_bundled_payload": False,
            },
            "packages": [
                {"id": "core", "name": "Core", "required": True},
                {"id": "missing-opt", "name": "Missing Optional", "required": False, "default_selected": True},
            ],
        }
    )

    fake_rel = RemoteReleaseManifest(
        version="1.0.0",
        published_at_utc="2026-12-19T00:00:00Z",
        release_notes_url=None,
        platform_archive=SimpleNamespace(
            location="https://example.com/main.7z",
            file_name="main.7z",
            sha256="",
            size_bytes=4,
            kind="archive",
        ),
        platform_installer=None,
        packages={},
        source_format="packwrx",
    )

    class FakeClient:
        def fetch_manifest(self, _plat: str) -> RemoteReleaseManifest:
            return fake_rel

        def download_file(self, **kwargs) -> Path:
            p = Path(kwargs["dest_dir"]) / kwargs["file_name"]
            p.write_bytes(b"fake")
            return p

    monkeypatch.setattr("packwrx.engine.installer.create_remote_client", lambda *_a, **_kw: FakeClient())
    engine = InstallEngine(manifest, bundle)
    ctx = InstallContext(
        manifest=manifest,
        bundle_dir=bundle,
        install_dir=tmp_path / "inst",
        selected_components={"core", "missing-opt"},
        is_silent=True,
        platform="windows",
        scope="user",
    )
    with pytest.raises(RuntimeError, match="missing-opt"):
        engine.run_install(ctx)


def test_check_update_returns_up_to_date_when_platform_asset_is_null(tmp_path: Path, monkeypatch) -> None:
    inst = tmp_path / "inst"
    (inst / ".packwrx").mkdir(parents=True)
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.upd", "name": "UpdApp", "version": "1.0.0"},
            "payload": {"main_executable": "app.exe"},
            "online": {"enabled": True, "provider": "https", "url": "https://example.com/latest.json"},
        }
    )
    (inst / ".packwrx" / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")
    InstallReceipt(
        appId="com.example.upd",
        appName="UpdApp",
        version="1.0.0",
        scope="user",
        platform="linux",
        installDir=str(inst),
        selectedComponents=[],
    ).save(inst)

    fake_rel = RemoteReleaseManifest(
        version="2.0.0",
        published_at_utc="2026-12-19T00:00:00Z",
        release_notes_url=None,
        platform_archive=None,
        platform_installer=None,
        packages={},
        source_format="packwrx",
    )
    monkeypatch.setattr(
        "packwrx.engine.online_updater.create_remote_client",
        lambda *_a, **_kw: SimpleNamespace(fetch_manifest=lambda _p: fake_rel),
    )
    st = check_installed_app_update(inst, platform_name="linux")
    assert st.status == "up_to_date"
    assert "No release package published yet" in st.message


def test_linux_cli_only_skips_icon_and_escapes_desktop_exec(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    inst = tmp_path / "inst"
    inst.mkdir()
    icon = tmp_path / "icon.svg"
    icon.write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8")

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.clionly", "name": "CliOnly", "version": "1.0.0", "app_type": "gui"},
            "payload": {"main_executable": "studio/app"},
            "install": {"add_to_path": {"enabled": True, "subdirs": ["cli"]}},
        }
    )
    _syms, path_entries, desktop_file, icon_file = install_linux_desktop_integration(
        manifest=manifest,
        install_dir=inst,
        icon_source=icon,
        add_to_path=True,
        scope="user",
    )
    assert icon_file == ""
    assert desktop_file == ""
    assert path_entries == []

    escaped = _escape_desktop_exec_arg('/opt/my app/$dir/100%"test`x')
    assert escaped == '"/opt/my app/\\$dir/100%%\\"test\\`x"'
