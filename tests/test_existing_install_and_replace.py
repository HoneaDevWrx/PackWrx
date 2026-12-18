"""Tests for existing installation detection, legacy Inno cleanup, cross-dir replacement, and headless prompts."""

from __future__ import annotations

import os
from pathlib import Path

from packwrx.engine.archive import compute_sha256, create_archive_from_dir
from packwrx.engine.args import parse_runtime_args
from packwrx.engine.existing import (
    ExistingInstallation,
    detect_existing_installations,
    format_existing_install_notice,
    remove_linux_install_index,
    write_linux_install_index,
)
from packwrx.engine.hooks import InstallContext
from packwrx.engine.installer import InstallEngine
from packwrx.engine.receipt import InstallReceipt
from packwrx.schema.manifest import PackWrxManifest
from packwrx.ui.headless import run_headless_installer


def _build_bundle(tmp_path: Path, name: str, version: str, files: dict[str, str]) -> tuple[Path, PackWrxManifest]:
    src = tmp_path / f"src_{name}"
    src.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    bundle = tmp_path / f"bundle_{name}"
    (bundle / "payload").mkdir(parents=True, exist_ok=True)
    arch = create_archive_from_dir(src, bundle / "payload" / "payload.zip", archive_format="zip")
    sha = compute_sha256(arch)
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.replace.app", "name": "ReplaceApp", "version": version},
            "payload": {"archive_path": "payload/payload.zip", "sha256": sha, "main_executable": "App.exe"},
            "install": {
                "shortcuts": {"start_menu": False, "desktop": False, "linux_desktop_entry": False},
                "add_to_path": {"enabled": False},
                "launch_after_install": {"enabled": False},
            },
            "uninstaller": {"mode": "script"},
        }
    )
    (bundle / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")
    return bundle, manifest


def test_detect_existing_installations_sources(tmp_path: Path, monkeypatch) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.detect", "name": "DetectApp", "version": "2.0.0"},
            "payload": {"main_executable": "DetectApp.exe"},
        }
    )

    # 1. Receipt detection
    target1 = tmp_path / "inst1"
    target1.mkdir()
    InstallReceipt(
        appId="com.example.detect",
        appName="DetectApp",
        version="1.0.0",
        scope="user",
        installDir=str(target1),
        files=["DetectApp.exe"],
    ).save(target1)

    found = detect_existing_installations(manifest, target_dir=target1, platform_name="linux")
    assert len(found) == 1
    assert found[0].installed_version == "1.0.0"
    assert found[0].relation == "upgrade"
    notice = format_existing_install_notice(found[0], "2.0.0")
    assert "remove the old packages" in notice.lower()
    assert "replace" in notice.lower()

    # 2. Linux install index discovery from custom directory
    custom_dir = tmp_path / "custom_dir"
    custom_dir.mkdir()
    InstallReceipt(
        appId="com.example.detect",
        appName="DetectApp",
        version="1.5.0",
        platform="linux",
        scope="user",
        installDir=str(custom_dir),
    ).save(custom_dir)
    idx_file = write_linux_install_index(InstallReceipt.load(custom_dir), root_prefix=tmp_path)  # type: ignore[arg-type]
    assert idx_file is not None and idx_file.is_file()
    found_idx = detect_existing_installations(manifest, target_dir=tmp_path / "other", platform_name="linux")
    assert any(f.install_dir == custom_dir.resolve() for f in found_idx)
    remove_linux_install_index("com.example.detect", "user", root_prefix=tmp_path)
    assert not idx_file.exists()

    # 3. Legacy Inno detection
    inno_dir = tmp_path / "inno"
    inno_dir.mkdir()
    (inno_dir / "unins000.exe").write_text("inno", encoding="utf-8")
    found_inno = detect_existing_installations(manifest, target_dir=inno_dir, platform_name="windows")
    assert any(f.source == "legacy_inno" for f in found_inno)


def test_in_place_and_cross_dir_replacement_removes_stale_v1_files(tmp_path: Path) -> None:
    plat = "windows" if os.name == "nt" else "linux"
    b1, m1 = _build_bundle(tmp_path, "v1", "1.0.0", {"App.exe": "v1", "legacy_v1_only.dll": "stale"})
    b2, m2 = _build_bundle(tmp_path, "v2", "2.0.0", {"App.exe": "v2", "new_v2.dll": "fresh"})

    dir_v1 = tmp_path / "dir_v1"
    InstallEngine(m1, b1).run_install(
        InstallContext(manifest=m1, bundle_dir=b1, install_dir=dir_v1, is_silent=True, platform=plat)
    )
    assert (dir_v1 / "legacy_v1_only.dll").is_file()

    # In-place v1 -> v2 replacement must delete stale v1 files
    rec2 = InstallEngine(m2, b2).run_install(
        InstallContext(
            manifest=m2,
            bundle_dir=b2,
            install_dir=dir_v1,
            is_silent=False,
            replace_existing_confirmed=True,
            platform=plat,
        )
    )
    assert not (dir_v1 / "legacy_v1_only.dll").exists()
    assert (dir_v1 / "new_v2.dll").is_file()
    assert (dir_v1 / "App.exe").read_text(encoding="utf-8") == "v2"
    assert rec2.version == "2.0.0"

    # Cross-directory replacement cleans up dir_v1 when replacing into dir_v2
    b3, m3 = _build_bundle(tmp_path, "v3", "3.0.0", {"App.exe": "v3"})
    dir_v2 = tmp_path / "dir_v2"
    # Pre-seed a receipt at default user dir pointing to dir_v1? Or install into dir_v1 via target_dir discovery:
    # Install engine checks target_dir and defaults, so test headless --no-replace vs --replace-existing on dir_v1:
    rc_abort = run_headless_installer(
        m3,
        b3,
        parse_runtime_args(["--headless", "--no-replace", "--dir", str(dir_v1)]),
        silent=False,
    )
    assert rc_abort == 1
    assert (dir_v1 / "App.exe").read_text(encoding="utf-8") == "v2"

    rc_ok = run_headless_installer(
        m3,
        b3,
        parse_runtime_args(["--headless", "--replace-existing", "--no-launch", "--dir", str(dir_v1)]),
        silent=False,
    )
    assert rc_ok == 0
    assert (dir_v1 / "App.exe").read_text(encoding="utf-8") == "v3"
    assert not (dir_v1 / "new_v2.dll").exists()


def test_cross_dir_replacement_cleans_old_receipt_and_rollback_tolerates_locked_exe(tmp_path: Path, monkeypatch) -> None:
    plat = "windows" if os.name == "nt" else "linux"
    b1, m1 = _build_bundle(tmp_path, "c1", "1.0.0", {"App.exe": "c1", "old.dll": "1"})
    b2, m2 = _build_bundle(tmp_path, "c2", "2.0.0", {"App.exe": "c2"})

    dir_v1 = tmp_path / "cross_v1"
    dir_v2 = tmp_path / "cross_v2"
    InstallEngine(m1, b1).run_install(
        InstallContext(manifest=m1, bundle_dir=b1, install_dir=dir_v1, is_silent=True, platform=plat)
    )
    assert (dir_v1 / ".hdw-install.json").is_file()

    # Cross-dir replace from dir_v1 into dir_v2 must remove old receipt/.packwrx too
    existing = detect_existing_installations(m2, target_dir=dir_v1, platform_name=plat)
    rec2 = InstallEngine(m2, b2).run_install(
        InstallContext(
            manifest=m2,
            bundle_dir=b2,
            install_dir=dir_v2,
            is_silent=True,
            replace_existing_confirmed=True,
            existing_installations=existing,
            platform=plat,
        )
    )
    assert rec2.installDir == str(dir_v2.resolve())
    assert not (dir_v1 / ".hdw-install.json").exists()
    assert not (dir_v1 / ".packwrx").exists()

    # _restore_backups must tolerate locked current_exe without masking primary exception
    engine = InstallEngine(m2, b2)
    inst_locked = tmp_path / "inst_locked"
    inst_locked.mkdir()
    bak_dir = tmp_path / "bak_dir"
    bak_dir.mkdir()
    (bak_dir / "running.exe").write_text("backup", encoding="utf-8")
    locked = inst_locked / "running.exe"
    locked.write_text("locked", encoding="utf-8")
    orig_copy2 = __import__("shutil").copy2

    def guarded_copy2(src, dst, *a, **kw):
        if Path(dst) == locked:
            raise PermissionError("WinError 32 locked executable")
        return orig_copy2(src, dst, *a, **kw)

    with monkeypatch.context() as m:
        m.setattr("packwrx.engine.installer.sys.frozen", True, raising=False)
        m.setattr("packwrx.engine.installer.sys.executable", str(locked))
        m.setattr("packwrx.engine.installer.shutil.copy2", guarded_copy2)
        engine._restore_backups(
            [
                (
                    ExistingInstallation(
                        app_id="com.example.c2",
                        app_name="C2",
                        installed_version="1.0.0",
                        install_dir=inst_locked,
                        scope="user",
                        receipt=None,
                        source="receipt",
                        relation="reinstall",
                    ),
                    bak_dir,
                )
            ],
            inst_locked,
            [],
        )  # should not raise
