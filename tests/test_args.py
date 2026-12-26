"""Tests for PackWrx runtime CLI flag parsing (GNU + legacy Inno compatibility)."""

from __future__ import annotations

from packwrx.engine.args import parse_runtime_args


def test_modern_silent_autoupdate_flags() -> None:
    args = parse_runtime_args(["--silent", "--autoupdate", "--close-apps", "--no-restart", "--dir", "C:\\Apps\\Test"])
    assert args.silent is True
    assert args.autoupdate is True
    assert args.close_apps is True
    assert args.no_restart is True
    assert args.install_dir == "C:\\Apps\\Test"


def test_legacy_inno_autoupdate_flags_supported() -> None:
    args = parse_runtime_args(["/SILENT", "/CLOSEAPPLICATIONS", "/NORESTART", "/HDW_AUTOUPDATE", "/DIR=D:\\Tools\\App"])
    assert args.silent is True
    assert args.close_apps is True
    assert args.no_restart is True
    assert args.autoupdate is True
    assert args.install_dir == "D:\\Tools\\App"


def test_preview_override_flags() -> None:
    args = parse_runtime_args(["--app-version", "2026.12.26", "--no-detect-existing", "--dir", "C:\\Apps\\Demo"])
    assert args.app_version == "2026.12.26"
    assert args.detect_existing is False
    assert args.install_dir == "C:\\Apps\\Demo"


def test_resolve_bundle_file_non_frozen_parent_relative(tmp_path) -> None:
    from packwrx.engine.security import resolve_bundle_file

    (tmp_path / "LICENSE").write_text("MIT", encoding="utf-8")
    inst_dir = tmp_path / "installer"
    inst_dir.mkdir()
    resolved = resolve_bundle_file(inst_dir, "../LICENSE")
    assert resolved is not None
    assert resolved.resolve() == (tmp_path / "LICENSE").resolve()


def test_welcome_page_unknown_version_copy() -> None:
    from pathlib import Path
    from PySide6.QtWidgets import QApplication, QLabel
    from packwrx.engine.existing import ExistingInstallation
    from packwrx.schema.manifest import PackWrxManifest
    from packwrx.themes.presets import resolve_theme
    from packwrx.ui.pages import WelcomePage

    _app = QApplication.instance() or QApplication([])
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.demo", "name": "DemoApp", "version": "2026.12.26"},
            "payload": {"main_executable": "app.exe"},
        }
    )
    existing = [
        ExistingInstallation(
            app_id="com.example.demo",
            app_name="DemoApp",
            installed_version="unknown",
            install_dir=Path("C:/Apps/Demo"),
            scope="user",
            receipt=None,
            source="registry",
            relation="unknown",
        )
    ]
    page = WelcomePage(manifest, resolve_theme(manifest.theme), None, None, existing_installations=existing)
    texts = [lbl.text() for lbl in page.findChildren(QLabel)]
    joined = "\n".join(texts)
    assert "an existing version" in joined
    assert "vunknown" not in joined
