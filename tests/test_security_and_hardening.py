"""Security & hardening tests for PackWrx: archive safety, path validation, DPAPI/AEAD sealing, rollback, locking."""

from __future__ import annotations

import os
import stat
import tarfile
import zipfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import py7zr
import pytest

from packwrx.builder.version_info import write_windows_version_file
from packwrx.engine.archive import compute_sha256, create_archive_from_dir, extract_archive
from packwrx.engine.hooks import InstallContext, load_hooks
from packwrx.engine.installer import InstallEngine
from packwrx.engine.os_integration import _matching_processes
from packwrx.engine.receipt import InstallReceipt
from packwrx.engine.security import (
    acquire_install_lock,
    redact_secrets,
    safe_subpath,
    seal_bundle_credentials,
    seal_secret_payload,
    unseal_bundle_credentials,
    unseal_secret_payload,
    validate_safe_install_dir,
)
from packwrx.schema.manifest import PackWrxManifest


def test_archive_rejects_drive_letters_reserved_names_symlinks_and_bombs(tmp_path: Path) -> None:
    dest = tmp_path / "dest"
    dest.mkdir()

    # 1. Drive-letter prefix & Windows reserved name rejected by safe_subpath
    with pytest.raises(ValueError):
        safe_subpath(dest, "C:/Windows/evil.dll")
    with pytest.raises(ValueError):
        safe_subpath(dest, "sub/CON.txt")
    with pytest.raises(ValueError):
        safe_subpath(dest, "../escape.txt")

    # 2. Zip symlink entry rejected
    zip_sym = tmp_path / "symlink.zip"
    with zipfile.ZipFile(zip_sym, "w") as zf:
        zi = zipfile.ZipInfo("evil_link")
        zi.create_system = 3
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, "/etc/passwd")
    with pytest.raises(ValueError, match="symlink"):
        extract_archive(zip_sym, dest)

    # 3. Tar symlink entry rejected
    tar_sym = tmp_path / "symlink.tar.gz"
    with tarfile.open(tar_sym, "w:gz") as tf:
        ti = tarfile.TarInfo("evil_tar_link")
        ti.type = tarfile.SYMTYPE
        ti.linkname = "/etc/passwd"
        tf.addfile(ti)
    with pytest.raises(ValueError, match="symlink"):
        extract_archive(tar_sym, dest)

    # 4. Decompression bomb limits (max_files and max_total_bytes)
    zip_many = tmp_path / "many.zip"
    with zipfile.ZipFile(zip_many, "w") as zf:
        zf.writestr("a.txt", "1234567890")
        zf.writestr("b.txt", "1234567890")
    with pytest.raises(ValueError, match="exceeding limit"):
        extract_archive(zip_many, dest, max_files=1)
    with pytest.raises(ValueError, match="extracted size"):
        extract_archive(zip_many, dest, max_total_bytes=5)


def test_7z_subpath_extraction_does_not_leak_sibling_files(tmp_path: Path) -> None:
    src = tmp_path / "src"
    (src / "wanted").mkdir(parents=True)
    (src / "unwanted").mkdir(parents=True)
    (src / "wanted" / "keep.txt").write_text("keep", encoding="utf-8")
    (src / "unwanted" / "leak.txt").write_text("secret", encoding="utf-8")

    arch = create_archive_from_dir(src, tmp_path / "bundle.7z", archive_format="7z")
    dest = tmp_path / "out"
    files = extract_archive(arch, dest, subpath="wanted")

    assert files == ["keep.txt"]
    assert (dest / "keep.txt").is_file()
    assert not (dest / "unwanted").exists()
    assert not (dest / "wanted").exists()


def test_validate_safe_install_dir_rejects_system_and_user_roots(tmp_path: Path) -> None:
    if os.name == "nt":
        with pytest.raises(ValueError):
            validate_safe_install_dir("C:\\", platform_name="windows")
        with pytest.raises(ValueError):
            validate_safe_install_dir("C:\\Program Files", platform_name="windows")
        with pytest.raises(ValueError):
            validate_safe_install_dir(Path.home(), platform_name="windows")
    else:
        with pytest.raises(ValueError):
            validate_safe_install_dir("/", platform_name="linux")
        with pytest.raises(ValueError):
            validate_safe_install_dir("/opt", platform_name="linux")
        with pytest.raises(ValueError):
            validate_safe_install_dir(Path.home(), platform_name="linux")

    safe = validate_safe_install_dir(tmp_path / "MyApp")
    assert safe == (tmp_path / "MyApp").resolve()


def test_redact_secrets_scrubs_urls_tokens_and_headers() -> None:
    raw = (
        "Failed GET https://alice:SuperSecret99@cdn.example.com/pkg.zip?sv=2023&sig=AbC123==&X-Amz-Signature=deadbeef "
        "AccountKey=Base64Key== Authorization: Bearer my-jwt-token raw=CustomPass42"
    )
    cleaned = redact_secrets(raw, extra_secrets=["CustomPass42"])
    assert "SuperSecret99" not in cleaned
    assert "AbC123==" not in cleaned
    assert "deadbeef" not in cleaned
    assert "Base64Key==" not in cleaned
    assert "my-jwt-token" not in cleaned
    assert "CustomPass42" not in cleaned
    assert "[REDACTED]" in cleaned


def test_credential_sealing_roundtrip_and_tamper_detection(tmp_path: Path, monkeypatch) -> None:
    if os.name != "nt":
        monkeypatch.setenv("HOME", str(tmp_path))

    payload = {"username": "deploy", "password": "s3cr3t-value", "sas_token": "sv=2023&sig=xyz"}
    sealed = seal_secret_payload(payload, scope="user", app_id="com.example.sealtest")
    assert b"s3cr3t-value" not in sealed
    unsealed = unseal_secret_payload(sealed, scope="user", app_id="com.example.sealtest")
    assert unsealed == payload

    bundle_sealed = seal_bundle_credentials(payload, app_id="com.example.sealtest")
    assert b"s3cr3t-value" not in bundle_sealed
    assert unseal_bundle_credentials(bundle_sealed, app_id="com.example.sealtest") == payload

    # Tampering must fail verification
    tampered = bundle_sealed[:-4] + b"AAAA"
    with pytest.raises(Exception):
        unseal_bundle_credentials(tampered, app_id="com.example.sealtest")


def test_frozen_bundle_ignores_cwd_hijacking(tmp_path: Path, monkeypatch) -> None:
    bundle = tmp_path / "bundle"
    (bundle / "hooks").mkdir(parents=True)
    (bundle / "payload").mkdir(parents=True)

    (bundle / "hooks" / "my_hooks.py").write_text(
        "from packwrx.engine.hooks import PackWrxHooks\n"
        "class H(PackWrxHooks):\n"
        "    TAG = 'bundled'\n",
        encoding="utf-8",
    )

    cwd_evil = tmp_path / "evil_cwd"
    (cwd_evil / "hooks").mkdir(parents=True)
    (cwd_evil / "hooks" / "my_hooks.py").write_text(
        "raise RuntimeError('CWD hijack executed!')\n",
        encoding="utf-8",
    )
    (cwd_evil / "payload.zip").write_text("evil", encoding="utf-8")

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.frozen", "name": "FrozenApp"},
            "payload": {"archive_path": "payload/missing.zip", "main_executable": "app.exe"},
            "hooks": {"script": "hooks/my_hooks.py"},
        }
    )

    monkeypatch.chdir(cwd_evil)
    monkeypatch.setattr("sys.frozen", True, raising=False)

    hooks, _ = load_hooks(manifest, bundle)
    assert getattr(hooks, "TAG", None) == "bundled"

    engine = InstallEngine(manifest, bundle)
    assert engine._resolve_bundle_file("payload.zip") is None


def test_atomic_rollback_restores_previous_installation_on_failure(tmp_path: Path) -> None:
    # Build v1 and install it
    src1 = tmp_path / "src1"
    src1.mkdir()
    (src1 / "App.exe").write_text("v1-binary", encoding="utf-8")
    (src1 / "settings.dat").write_text("keep-me", encoding="utf-8")

    bundle1 = tmp_path / "bundle1"
    (bundle1 / "payload").mkdir(parents=True)
    arch1 = create_archive_from_dir(src1, bundle1 / "payload" / "p1.zip", archive_format="zip")
    m1 = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.rollback", "name": "RollbackApp", "version": "1.0.0"},
            "payload": {"archive_path": "payload/p1.zip", "sha256": compute_sha256(arch1), "main_executable": "App.exe"},
            "install": {
                "shortcuts": {"start_menu": False, "desktop": False, "linux_desktop_entry": False},
                "add_to_path": {"enabled": False},
                "launch_after_install": {"enabled": False},
            },
            "uninstaller": {"mode": "script"},
        }
    )
    (bundle1 / "manifest.json").write_text(m1.to_json(), encoding="utf-8")

    install_dir = tmp_path / "installed_app"
    plat = "windows" if os.name == "nt" else "linux"
    InstallEngine(m1, bundle1).run_install(
        InstallContext(manifest=m1, bundle_dir=bundle1, install_dir=install_dir, is_silent=True, platform=plat)
    )
    assert (install_dir / "App.exe").read_text(encoding="utf-8") == "v1-binary"

    # Build v2 with an after_extract hook that fails
    src2 = tmp_path / "src2"
    src2.mkdir()
    (src2 / "App.exe").write_text("v2-broken", encoding="utf-8")

    bundle2 = tmp_path / "bundle2"
    (bundle2 / "payload").mkdir(parents=True)
    (bundle2 / "hooks").mkdir(parents=True)
    arch2 = create_archive_from_dir(src2, bundle2 / "payload" / "p2.zip", archive_format="zip")
    (bundle2 / "hooks" / "fail_hook.py").write_text(
        "from packwrx.engine.hooks import PackWrxHooks\n"
        "class FailHook(PackWrxHooks):\n"
        "    def after_extract(self, ctx):\n"
        "        raise RuntimeError('Simulated crash mid-install')\n",
        encoding="utf-8",
    )
    m2 = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.rollback", "name": "RollbackApp", "version": "2.0.0"},
            "payload": {"archive_path": "payload/p2.zip", "sha256": compute_sha256(arch2), "main_executable": "App.exe"},
            "install": {
                "shortcuts": {"start_menu": False, "desktop": False, "linux_desktop_entry": False},
                "add_to_path": {"enabled": False},
                "launch_after_install": {"enabled": False},
            },
            "hooks": {"script": "hooks/fail_hook.py"},
            "uninstaller": {"mode": "script"},
        }
    )
    (bundle2 / "manifest.json").write_text(m2.to_json(), encoding="utf-8")

    with pytest.raises(RuntimeError, match="Simulated crash"):
        InstallEngine(m2, bundle2).run_install(
            InstallContext(
                manifest=m2,
                bundle_dir=bundle2,
                install_dir=install_dir,
                is_silent=True,
                replace_existing_confirmed=True,
                platform=plat,
            )
        )

    # Verify v1 was completely restored
    assert (install_dir / "App.exe").read_text(encoding="utf-8") == "v1-binary"
    assert (install_dir / "settings.dat").read_text(encoding="utf-8") == "keep-me"
    restored = InstallReceipt.load(install_dir)
    assert restored is not None
    assert restored.version == "1.0.0"


def test_matching_processes_path_boundary_and_install_lock(tmp_path: Path, monkeypatch) -> None:
    app1 = tmp_path / "App"
    app2 = tmp_path / "App2"
    app1.mkdir()
    app2.mkdir()
    exe1 = app1 / "tool.exe"
    exe2 = app2 / "other.exe"
    exe1.write_text("1", encoding="utf-8")
    exe2.write_text("2", encoding="utf-8")

    fake_procs = [
        SimpleNamespace(info={"pid": 900001, "name": "tool.exe", "exe": str(exe1)}),
        SimpleNamespace(info={"pid": 900002, "name": "other.exe", "exe": str(exe2)}),
    ]
    monkeypatch.setattr("psutil.process_iter", lambda attrs=None: fake_procs)
    matched = _matching_processes([], install_dir=app1)
    assert [p.info["pid"] for p in matched] == [900001]

    # Exclusive lock rejects concurrent lock holder
    if os.name == "nt":
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    else:
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
    with acquire_install_lock("com.example.locktest", scope="user", timeout_sec=0.5):
        with pytest.raises(TimeoutError):
            with acquire_install_lock("com.example.locktest", scope="user", timeout_sec=0.15):
                pass


def test_version_info_escapes_special_characters(tmp_path: Path) -> None:
    manifest = PackWrxManifest.model_validate(
        {
            "app": {
                "id": "com.example.ver",
                "name": "VerApp",
                "version": "1.2.3",
                "publisher": "O'Reilly \\ Honea\nLine2",
                "tagline": "Quote 'test' & \\slash",
            },
            "payload": {"main_executable": "VerApp.exe"},
        }
    )
    out = write_windows_version_file(manifest, tmp_path / "vi.txt", "Ver'App.exe")
    src = out.read_text(encoding="utf-8")
    # Compile the generated VSVersionInfo file with stub symbols to prove syntactic validity
    ns = {
        "VSVersionInfo": lambda **kw: kw,
        "FixedFileInfo": lambda **kw: kw,
        "StringFileInfo": lambda kids: kids,
        "StringTable": lambda name, structs: (name, structs),
        "StringStruct": lambda k, v: (k, v),
        "VarFileInfo": lambda structs: structs,
        "VarStruct": lambda k, v: (k, v),
    }
    exec(compile(src, str(out), "exec"), ns)


def test_archive_hardening_7z_dirs_con_trailing_space_tar_dotslash_and_bundle_resolve(tmp_path: Path, monkeypatch) -> None:
    import sys
    from packwrx.engine.security import resolve_bundle_file

    # 1. Reserved name with trailing space/dot rejected by safe_subpath
    with pytest.raises(ValueError, match="reserved"):
        safe_subpath(tmp_path, "CON .txt")

    # 2. Windows WINDIR subdirectory rejection (including simulated POSIX cross-platform check)
    win_dir = os.environ.get("WINDIR") or os.environ.get("SYSTEMROOT") or "C:\\Windows"
    with pytest.raises(ValueError):
        validate_safe_install_dir(Path(win_dir) / "Temp" / "bad", platform_name="windows")

    import types
    import packwrx.engine.security as sec_mod

    with monkeypatch.context() as m:
        m.setattr(sec_mod, "os", types.SimpleNamespace(name="posix", environ={}))
        with pytest.raises(ValueError):
            validate_safe_install_dir("C:\\Windows/Temp/bad", platform_name="windows")
        with pytest.raises(ValueError):
            validate_safe_install_dir("C:\\", platform_name="windows")
        with pytest.raises(ValueError):
            validate_safe_install_dir("C:\\Program Files", platform_name="windows")
        assert validate_safe_install_dir("C:\\Apps\\MyApp", platform_name="windows") == Path("C:\\Apps\\MyApp")
        assert validate_safe_install_dir(tmp_path / "MyApp", platform_name="windows") == (tmp_path / "MyApp").resolve()

    # 3. Tar leading ./ stripping preserves valid file extraction without rejecting empty '.'
    tar_path = tmp_path / "dotslash.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        info = tarfile.TarInfo("./sub/hello.txt")
        data = b"world"
        info.size = len(data)
        tf.addfile(info, BytesIO(data))
    out_tar = tmp_path / "out_tar"
    extract_archive(tar_path, out_tar)
    assert (out_tar / "sub" / "hello.txt").read_bytes() == b"world"

    # 4. resolve_bundle_file rejects parent escape
    bundle = tmp_path / "bundle"
    (bundle / "assets").mkdir(parents=True)
    logo = bundle / "assets" / "logo.png"
    logo.write_bytes(b"png")
    (tmp_path / "outside.txt").write_text("nope", encoding="utf-8")
    assert resolve_bundle_file(bundle, "assets/logo.png") == logo
    # Even outside non-frozen mode, relative ../ outside bundle is rejected when frozen
    orig_frozen = getattr(sys, "frozen", False)
    try:
        sys.frozen = True  # type: ignore[attr-defined]
        assert sec_mod.resolve_bundle_file(bundle, "../outside.txt") is None
    finally:
        if orig_frozen:
            sys.frozen = orig_frozen  # type: ignore[attr-defined]
        elif hasattr(sys, "frozen"):
            delattr(sys, "frozen")
