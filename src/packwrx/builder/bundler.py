"""Single-file executable installer builder using PyInstaller and PackWrx manifests."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

from packwrx.builder.version_info import write_windows_version_file
from packwrx.engine.archive import compute_sha256, create_archive_from_dir
from packwrx.engine.security import expand_env_placeholders, seal_bundle_credentials
from packwrx.schema.manifest import PackWrxManifest

# Bloated modules excluded unconditionally to keep generated installers slim and fast to link.
PYINSTALLER_EXCLUDES: tuple[str, ...] = (
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtQuick",
    "PySide6.QtQuickControls2",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQml",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DExtras",
    "PySide6.QtNetwork",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtBluetooth",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtPrintSupport",
    "PySide6.QtStateMachine",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtWebSockets",
    "PySide6.QtRemoteObjects",
    "PySide6.QtNfc",
    "PySide6.QtScxml",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtUiTools",
    "PyQt6",
    "PyQt5",
    "tkinter",
    "unittest",
    "pytest",
    "numpy",
    "pandas",
    "scipy",
    "matplotlib",
    "lxml",
    "openpyxl",
    "cryptography",
    "playwright",
    "uvicorn",
    "fastapi",
    "starlette",
    "conan",
    "setuptools",
    "pkg_resources",
    "pip",
    "wheel",
    "rich",
    "pygments",
    "dns",
    "anyio",
    "httpx",
    "httpcore",
    "urllib3",
    "requests",
    "certifi",
    "win32com",
    "pythoncom",
    "pywintypes",
    "email_validator",
    "docutils",
    "Jinja2",
    "yaml",
    "PyYAML",
    "zmq",
    "pyzmq",
    "opcua",
    "asyncua",
    "pycomm3",
    "pyqtgraph",
    "cx_Freeze",
    "IPython",
    "PIL",
)

PYINSTALLER_HIDDEN_IMPORTS: tuple[str, ...] = (
    "packwrx",
    "packwrx.engine",
    "packwrx.engine.args",
    "packwrx.engine.archive",
    "packwrx.engine.dependencies",
    "packwrx.engine.elevation",
    "packwrx.engine.existing",
    "packwrx.engine.hooks",
    "packwrx.engine.installer",
    "packwrx.engine.maintenance",
    "packwrx.engine.online_updater",
    "packwrx.engine.os_integration",
    "packwrx.engine.receipt",
    "packwrx.engine.remote",
    "packwrx.engine.scheduler",
    "packwrx.engine.security",
    "packwrx.engine.updater",
    "packwrx.schema",
    "packwrx.schema.manifest",
    "packwrx.themes",
    "packwrx.themes.presets",
    "packwrx.themes.stylesheet",
    "packwrx.ui",
    "packwrx.ui.assets",
    "packwrx.ui.headless",
    "packwrx.ui.maintenance",
    "packwrx.ui.pages",
    "packwrx.ui.style",
    "packwrx.ui.updater_dialog",
    "packwrx.ui.widgets",
    "packwrx.ui.wizard",
    "py7zr",
    "psutil",
    "pydantic",
    "PySide6.QtSvg",
)


def _resolve_manifest_relative(manifest_dir: Path, path_str: str | None) -> Path | None:
    if not path_str:
        return None
    p = Path(path_str)
    if p.is_absolute():
        return p
    return (manifest_dir / p).resolve()


def _convert_icon_to_ico_subprocess(source_icon: Path, out_ico: Path) -> Path:
    """Run offscreen Qt SVG/PNG -> ICO conversion in a clean helper subprocess."""
    code = (
        "import os, sys; os.environ['QT_QPA_PLATFORM']='offscreen'; "
        "from pathlib import Path; "
        "from PySide6.QtWidgets import QApplication; "
        "from packwrx.ui.assets import ensure_ico_file; "
        "app = QApplication([]); "
        "ensure_ico_file(Path(sys.argv[1]), Path(sys.argv[2]))"
    )
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    proc = subprocess.run(
        [sys.executable, "-c", code, str(source_icon), str(out_ico)],
        env=env,
        capture_output=True,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        check=False,
    )
    if proc.returncode != 0 or not out_ico.is_file():
        raise RuntimeError(f"Failed generating .ico from {source_icon}: {proc.stderr.strip()}")
    return out_ico


def build_pyinstaller_command(
    entry_script: Path,
    exe_base_name: str,
    dist_dir: Path,
    work_dir: Path,
    spec_dir: Path,
    add_datas: list[tuple[Path, str]],
    icon_ico: Path | None,
    version_file: Path | None,
    console: bool,
    uac_admin: bool = False,
    extra_hidden_imports: Iterable[str] = (),
    omit_excludes: set[str] | None = None,
    extra_excludes: Iterable[str] = (),
) -> list[str]:
    """Assemble PyInstaller CLI arguments for installer/uninstaller/updater builds."""
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        f"--name={exe_base_name}",
        f"--distpath={dist_dir}",
        f"--workpath={work_dir}",
        f"--specpath={spec_dir}",
    ]
    if console:
        cmd.append("--console")
    else:
        cmd.append("--windowed")

    if uac_admin and os.name == "nt":
        cmd.append("--uac-admin")

    if icon_ico and icon_ico.is_file() and os.name == "nt":
        cmd.append(f"--icon={icon_ico}")
    if version_file and version_file.is_file() and os.name == "nt":
        cmd.append(f"--version-file={version_file}")

    for src, dst in add_datas:
        cmd.append(f"--add-data={src}{os.pathsep}{dst}")

    omit = omit_excludes or set()
    hidden = [m for m in PYINSTALLER_HIDDEN_IMPORTS if m not in extra_excludes]
    hidden.extend(extra_hidden_imports)
    for mod in dict.fromkeys(hidden):
        cmd.extend(["--hidden-import", mod])

    excludes = [e for e in PYINSTALLER_EXCLUDES if e not in omit]
    excludes.extend(extra_excludes)
    for exc in dict.fromkeys(excludes):
        cmd.extend(["--exclude-module", exc])

    # Include PackWrx source root on pathex when running from a source checkout
    src_root = Path(__file__).resolve().parents[2]
    if src_root.name.lower() not in {"site-packages", "dist-packages"}:
        cmd.extend(["--paths", str(src_root)])
    cmd.append(str(entry_script))
    return cmd


def _run_pyinstaller(
    entry_script: Path,
    exe_base_name: str,
    dist_dir: Path,
    work_dir: Path,
    spec_dir: Path,
    add_datas: list[tuple[Path, str]],
    icon_ico: Path | None,
    version_file: Path | None,
    console: bool,
    uac_admin: bool = False,
    extra_hidden_imports: Iterable[str] = (),
    omit_excludes: set[str] | None = None,
    extra_excludes: Iterable[str] = (),
) -> Path:
    cmd = build_pyinstaller_command(
        entry_script=entry_script,
        exe_base_name=exe_base_name,
        dist_dir=dist_dir,
        work_dir=work_dir,
        spec_dir=spec_dir,
        add_datas=add_datas,
        icon_ico=icon_ico,
        version_file=version_file,
        console=console,
        uac_admin=uac_admin,
        extra_hidden_imports=extra_hidden_imports,
        omit_excludes=omit_excludes,
        extra_excludes=extra_excludes,
    )
    proc = subprocess.run(cmd, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"PyInstaller failed with exit code {proc.returncode} while building {exe_base_name}")

    expected = dist_dir / (f"{exe_base_name}.exe" if os.name == "nt" else exe_base_name)
    if not expected.is_file():
        raise FileNotFoundError(f"Expected PyInstaller output not found: {expected}")
    return expected


def _expand_and_seal_online_auth(manifest: PackWrxManifest, bundle_dir: Path) -> None:
    """Expand ${ENV_VAR} placeholders at build time, seal secrets to bundle, and strip manifest JSON."""
    if not manifest.online.enabled:
        return

    auth = manifest.online.auth
    expanded_conn = expand_env_placeholders(manifest.online.azure_connection_string)
    manifest.online.azure_connection_string = None if expanded_conn is None else ""
    if expanded_conn:
        # Extract AccountKey / SharedAccessSignature from connection string into sealed secret payload
        from packwrx.engine.remote import parse_azure_connection_string

        conn_parts = parse_azure_connection_string(expanded_conn)
        if conn_parts.get("AccountName") and not manifest.online.azure_account:
            manifest.online.azure_account = conn_parts["AccountName"]
        if conn_parts.get("BlobEndpoint") and not manifest.online.azure_endpoint:
            manifest.online.azure_endpoint = conn_parts["BlobEndpoint"]
        elif conn_parts.get("EndpointSuffix") and not manifest.online.azure_endpoint and manifest.online.azure_account:
            suffix = conn_parts["EndpointSuffix"].lstrip(".")
            host_part = suffix if suffix.startswith("blob.") else f"blob.{suffix}"
            manifest.online.azure_endpoint = f"https://{manifest.online.azure_account}.{host_part}"
        if conn_parts.get("AccountKey") and not auth.secret_access_key:
            auth.secret_access_key = conn_parts["AccountKey"]
        if conn_parts.get("SharedAccessSignature") and not auth.sas_token:
            auth.sas_token = conn_parts["SharedAccessSignature"]

    secret_fields = {
        "username": expand_env_placeholders(auth.username),
        "password": expand_env_placeholders(auth.password),
        "access_key_id": expand_env_placeholders(auth.access_key_id),
        "secret_access_key": expand_env_placeholders(auth.secret_access_key),
        "session_token": expand_env_placeholders(auth.session_token),
        "sas_token": expand_env_placeholders(auth.sas_token),
        "bearer_token": expand_env_placeholders(auth.bearer_token),
        "private_key_path": expand_env_placeholders(auth.private_key_path),
        "private_key_passphrase": expand_env_placeholders(auth.private_key_passphrase),
    }

    # Keep non-secret username / access_key_id if desired, or persist all inside sealed envelope and strip secrets
    auth.username = secret_fields["username"]
    auth.access_key_id = secret_fields["access_key_id"]
    auth.private_key_path = secret_fields["private_key_path"]

    if any(v is not None for v in secret_fields.values()):
        sealed = seal_bundle_credentials(secret_fields, manifest.app.id)
        (bundle_dir / "credentials.seal").write_bytes(sealed)

    manifest.online.auth = auth.sanitized_copy()
    if manifest.online.azure_connection_string == "":
        manifest.online.azure_connection_string = None


def _run_sign_command(sign_command: str, target_path: Path) -> None:
    """Invoke an optional external signing command template on target_path."""
    import shlex

    target_str = str(target_path)
    if not sign_command or not sign_command.strip():
        raise ValueError("Signing command template must not be empty.")
    if os.name == "nt":
        raw_parts: list[str] = []
        buf: list[str] = []
        in_quote = False
        in_tok = False
        for ch in sign_command:
            if in_quote:
                if ch == '"':
                    in_quote = False
                else:
                    buf.append(ch)
            elif ch == '"':
                in_quote = True
                in_tok = True
            elif ch.isspace():
                if in_tok:
                    raw_parts.append("".join(buf))
                    buf.clear()
                    in_tok = False
            else:
                buf.append(ch)
                in_tok = True
        if in_quote:
            raise ValueError("Unclosed quote in signing command template.")
        if in_tok:
            raw_parts.append("".join(buf))
    else:
        raw_parts = shlex.split(sign_command, posix=True)
    if not raw_parts or not raw_parts[0].strip():
        raise ValueError("Signing command template must not be empty.")
    parts: list[str] = []
    replaced = False
    for tok in raw_parts:
        if "{file}" in tok:
            tok = tok.replace("{file}", target_str)
            replaced = True
        parts.append(tok)
    if not replaced:
        parts.append(target_str)
    proc = subprocess.run(parts, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Signing command failed with exit code {proc.returncode} for {target_path}")


def _build_helper_binary(
    manifest: PackWrxManifest,
    manifest_dir: Path,
    out_dir: Path,
    temp_root: Path,
    target_platform: str,
    ico_for_pe: Path | None,
    ver_file: Path | None,
    extra_hidden: list[str],
    omit_excludes: set[str],
    sign_command: str | None = None,
) -> Path | None:
    runtime_dir = Path(__file__).resolve().parents[1] / "runtime"
    is_cli_target = manifest.app.app_type == "cli"
    built: Path | None = None
    if manifest.uninstaller.mode == "gui":
        uninst_base = manifest.uninstaller.executable_name or "uninstall"
        built = _run_pyinstaller(
            entry_script=runtime_dir / "uninstall_entry.py",
            exe_base_name=uninst_base,
            dist_dir=out_dir,
            work_dir=temp_root / "work_uninst",
            spec_dir=temp_root / "spec_uninst",
            add_datas=[],
            icon_ico=ico_for_pe,
            version_file=ver_file,
            console=False,
            uac_admin=False,
            extra_hidden_imports=extra_hidden,
            omit_excludes=omit_excludes,
        )
    elif manifest.online.enabled and manifest.online.auto_update.enabled:
        upd_base = manifest.online.auto_update.updater_executable_name or "packwrx-updater"
        upd_excludes = (
            [
                "PySide6",
                "PySide6.QtSvg",
                "packwrx.ui.assets",
                "packwrx.ui.maintenance",
                "packwrx.ui.pages",
                "packwrx.ui.style",
                "packwrx.ui.updater_dialog",
                "packwrx.ui.widgets",
                "packwrx.ui.wizard",
            ]
            if is_cli_target
            else []
        )
        built = _run_pyinstaller(
            entry_script=runtime_dir / "uninstall_entry.py",
            exe_base_name=upd_base,
            dist_dir=out_dir,
            work_dir=temp_root / "work_upd",
            spec_dir=temp_root / "spec_upd",
            add_datas=[],
            icon_ico=ico_for_pe,
            version_file=ver_file,
            console=(is_cli_target and target_platform != "windows"),
            uac_admin=False,
            extra_hidden_imports=extra_hidden,
            omit_excludes=omit_excludes,
            extra_excludes=upd_excludes,
        )
    if built is not None:
        if os.name != "nt":
            os.chmod(built, 0o755)
        if sign_command:
            _run_sign_command(sign_command, built)
    return built


def build_helper(
    manifest_path: str | Path,
    output_dir: str | Path | None = None,
    version_override: str | None = None,
    platform_override: str | None = None,
    uninstaller_mode_override: str | None = None,
    online_override: bool | None = None,
    sign_command: str | None = None,
    keep_workdir: bool = False,
) -> Path:
    """Build the standalone uninstaller/updater helper binary so CI can code-sign it before bundling."""
    manifest_file = Path(manifest_path).resolve()
    manifest_dir = manifest_file.parent
    manifest = PackWrxManifest.from_file(manifest_file)
    if version_override:
        manifest.app.version = version_override.strip().lstrip("vV")
    if uninstaller_mode_override:
        manifest.uninstaller.mode = uninstaller_mode_override  # type: ignore[assignment]
    if online_override is not None:
        manifest.online.enabled = online_override
    target_platform = platform_override or ("windows" if os.name == "nt" else "linux")

    extra_hidden: list[str] = []
    omit_excludes: set[str] = set()
    if manifest.online.enabled and manifest.online.provider == "sftp":
        if importlib.util.find_spec("paramiko") is None:
            raise ImportError(
                "Building an SFTP online helper requires paramiko (install via: pip install packwrx[sftp])."
            )
        extra_hidden.append("paramiko")
        omit_excludes.add("cryptography")

    out_dir = Path(output_dir).resolve() if output_dir else (manifest_dir / "dist").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    temp_root = Path(tempfile.mkdtemp(prefix="packwrx-helper-"))
    try:
        ico_for_pe: Path | None = None
        if manifest.branding.icon and target_platform == "windows":
            src_icon = _resolve_manifest_relative(manifest_dir, manifest.branding.icon)
            if src_icon and src_icon.is_file():
                ico_for_pe = _convert_icon_to_ico_subprocess(src_icon, temp_root / "app.ico")
        ver_file: Path | None = None
        if target_platform == "windows":
            helper_stem = (
                (manifest.uninstaller.executable_name or "uninstall")
                if manifest.uninstaller.mode == "gui"
                else (manifest.online.auto_update.updater_executable_name or "packwrx-updater")
            )
            ver_file = write_windows_version_file(manifest, temp_root / "version_info.txt", f"{helper_stem}.exe")
        built = _build_helper_binary(
            manifest=manifest,
            manifest_dir=manifest_dir,
            out_dir=out_dir,
            temp_root=temp_root,
            target_platform=target_platform,
            ico_for_pe=ico_for_pe,
            ver_file=ver_file,
            extra_hidden=extra_hidden,
            omit_excludes=omit_excludes,
            sign_command=sign_command,
        )
        if built is None:
            raise RuntimeError("Manifest does not require a standalone uninstaller or updater helper binary.")
        return built
    finally:
        if not keep_workdir:
            shutil.rmtree(temp_root, ignore_errors=True)
        else:
            print(f"[PackWrx] Kept helper workdir: {temp_root}")


def build_installer(
    manifest_path: str | Path,
    output_dir: str | Path | None = None,
    output_name: str | None = None,
    version_override: str | None = None,
    source_dir_override: str | Path | None = None,
    archive_override: str | Path | None = None,
    platform_override: str | None = None,
    uninstaller_mode_override: str | None = None,
    keep_workdir: bool = False,
    online_override: bool | None = None,
    scope_override: str | None = None,
    allow_scope_selection_override: bool | None = None,
    prebuilt_helper: str | Path | None = None,
    sign_command: str | None = None,
) -> Path:
    """Package a manifest, payload archive (or online config), assets, and hooks into a single-file installer."""
    manifest_file = Path(manifest_path).resolve()
    manifest_dir = manifest_file.parent
    manifest = PackWrxManifest.from_file(manifest_file)

    if version_override:
        manifest.app.version = version_override.strip().lstrip("vV")
    if uninstaller_mode_override:
        manifest.uninstaller.mode = uninstaller_mode_override  # type: ignore[assignment]
    if online_override is not None:
        manifest.online.enabled = online_override
        if online_override and not source_dir_override and not archive_override:
            manifest.online.fallback_to_bundled_payload = False
        manifest.model_validate(manifest.model_dump())
    if scope_override is not None:
        manifest.install.scope = scope_override  # type: ignore[assignment]
    if allow_scope_selection_override is not None:
        manifest.install.allow_scope_selection = allow_scope_selection_override

    target_platform = platform_override or ("windows" if os.name == "nt" else "linux")
    is_cli_target = manifest.app.app_type == "cli"
    is_console = is_cli_target and target_platform == "linux"
    uac_admin = bool(
        target_platform == "windows"
        and (
            manifest.install.require_elevation
            or (manifest.install.scope == "machine" and not manifest.install.allow_scope_selection)
        )
    )

    extra_hidden: list[str] = []
    omit_excludes: set[str] = set()
    if manifest.online.enabled and manifest.online.provider == "sftp":
        if importlib.util.find_spec("paramiko") is None:
            raise ImportError(
                "Building an SFTP online installer requires paramiko (install via: pip install packwrx[sftp])."
            )
        extra_hidden.append("paramiko")
        omit_excludes.add("cryptography")

    out_dir = Path(output_dir).resolve() if output_dir else (manifest_dir / "dist").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if output_name:
        final_filename = output_name
    elif target_platform == "windows":
        safe_name = manifest.app.name.replace(" ", "-")
        final_filename = f"{safe_name}-Setup-{manifest.app.version}-win-x64.exe"
    else:
        safe_name = manifest.app.name.replace(" ", "-").lower()
        final_filename = f"{safe_name}-installer-{manifest.app.version}-linux-x64.run"

    exe_stem = final_filename[:-4] if final_filename.lower().endswith((".exe", ".run")) else final_filename

    temp_root = Path(tempfile.mkdtemp(prefix="packwrx-build-"))
    try:
        bundle_dir = temp_root / "packwrx_bundle"
        bundle_dir.mkdir(parents=True, exist_ok=True)
        payload_dir = bundle_dir / "payload"
        assets_dir = bundle_dir / "assets"
        hooks_dir = bundle_dir / "hooks"
        uninst_dir = bundle_dir / "uninstaller"
        for d in (payload_dir, assets_dir, hooks_dir, uninst_dir):
            d.mkdir(parents=True, exist_ok=True)

        # 1. Resolve or create payload archive (optional for pure online installers unless bundled/fallback requested)
        arch_src: Path | None = None
        pure_online_build = bool(online_override is True and not source_dir_override and not archive_override)
        if not pure_online_build:
            if archive_override:
                arch_src = Path(archive_override).resolve()
            elif source_dir_override:
                src_dir = Path(source_dir_override).resolve()
                ext = manifest.payload.archive_format
                arch_src = create_archive_from_dir(
                    src_dir,
                    payload_dir / f"payload.{ext}",
                    archive_format=ext,
                    compression_level=manifest.payload.compression_level,
                )
            elif manifest.payload.archive_path:
                cand = _resolve_manifest_relative(manifest_dir, manifest.payload.archive_path)
                if cand and cand.is_file():
                    arch_src = cand
            elif manifest.payload.source_dir:
                src_dir = _resolve_manifest_relative(manifest_dir, manifest.payload.source_dir)
                if src_dir and src_dir.is_dir():
                    ext = manifest.payload.archive_format
                    arch_src = create_archive_from_dir(
                        src_dir,
                        payload_dir / f"payload.{ext}",
                        archive_format=ext,
                        compression_level=manifest.payload.compression_level,
                    )
        else:
            manifest.payload.archive_path = None
            manifest.payload.sha256 = None

        pure_online = manifest.online.enabled and not manifest.online.fallback_to_bundled_payload
        if arch_src is not None and arch_src.is_file():
            bundled_payload = payload_dir / arch_src.name
            if not source_dir_override and not archive_override and manifest.payload.sha256:
                from packwrx.engine.archive import verify_sha256

                verify_sha256(arch_src, manifest.payload.sha256)
            if arch_src.resolve() != bundled_payload.resolve():
                shutil.copy2(arch_src, bundled_payload)
            manifest.payload.archive_path = f"payload/{bundled_payload.name}"
            manifest.payload.sha256 = compute_sha256(bundled_payload)
        elif not manifest.online.enabled or manifest.online.fallback_to_bundled_payload:
            raise FileNotFoundError(
                "No payload archive or source_dir resolved. Provide payload.source_dir / payload.archive_path "
                "in manifest or pass --source-dir / --archive (or enable online.enabled=true)."
            )

        # Copy optional component archives under payload/components/<id>/ so main payload discovery never collides
        comp_root = payload_dir / "components"
        for comp in manifest.packages:
            if comp.archive_path:
                comp_src = _resolve_manifest_relative(manifest_dir, comp.archive_path)
                if comp_src and comp_src.is_file():
                    comp_sub_dir = comp_root / comp.id
                    comp_sub_dir.mkdir(parents=True, exist_ok=True)
                    comp_dst = comp_sub_dir / comp_src.name
                    shutil.copy2(comp_src, comp_dst)
                    comp.archive_path = f"payload/components/{comp.id}/{comp_dst.name}"
                    comp.sha256 = compute_sha256(comp_dst)

        # 2. Bundle license & branding assets
        if manifest.app.license_file:
            lic_src = _resolve_manifest_relative(manifest_dir, manifest.app.license_file)
            if lic_src and lic_src.is_file():
                lic_dst = assets_dir / lic_src.name
                shutil.copy2(lic_src, lic_dst)
                manifest.app.license_file = f"assets/{lic_dst.name}"

        ico_for_pe: Path | None = None
        for attr in ("icon", "logo", "sidebar_banner", "hero_banner"):
            val = getattr(manifest.branding, attr)
            if val:
                src_a = _resolve_manifest_relative(manifest_dir, val)
                if src_a and src_a.is_file():
                    dst_a = assets_dir / src_a.name
                    shutil.copy2(src_a, dst_a)
                    setattr(manifest.branding, attr, f"assets/{dst_a.name}")
                    if attr == "icon" and target_platform == "windows":
                        ico_for_pe = _convert_icon_to_ico_subprocess(dst_a, temp_root / "app.ico")
                        ico_bundle = assets_dir / f"{dst_a.stem}.ico"
                        shutil.copy2(ico_for_pe, ico_bundle)
                        manifest.branding.icon = f"assets/{ico_bundle.name}"
                        if not manifest.branding.logo:
                            manifest.branding.logo = f"assets/{dst_a.name}"

        # 3. Bundle hooks script if provided
        if manifest.hooks.script:
            hook_src = _resolve_manifest_relative(manifest_dir, manifest.hooks.script)
            if hook_src and hook_src.is_file():
                hook_dst = hooks_dir / hook_src.name
                shutil.copy2(hook_src, hook_dst)
                manifest.hooks.script = f"hooks/{hook_dst.name}"

        # 4. Expand build-time secret placeholders, seal credentials, strip secrets from manifest.json
        _expand_and_seal_online_auth(manifest, bundle_dir)

        (bundle_dir / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")

        runtime_dir = Path(__file__).resolve().parents[1] / "runtime"
        ver_file: Path | None = None
        if target_platform == "windows":
            ver_file = write_windows_version_file(manifest, temp_root / "version_info.txt", final_filename)

        # 5. Build or copy prebuilt (e.g., code-signed) standalone GUI uninstaller / updater binary
        # Never embed --uac-admin on uninstall_entry.py so LeastPrivilege scheduled checks & Start Menu checks launch cleanly;
        # uninstall_entry elevates dynamically on demand via relaunch_elevated() for uninstall or apply_update.
        if prebuilt_helper:
            helper_src = Path(prebuilt_helper).resolve()
            if not helper_src.is_file():
                raise FileNotFoundError(f"Prebuilt helper binary not found: {helper_src}")
            if manifest.uninstaller.mode == "gui":
                base_name = manifest.uninstaller.executable_name or "uninstall"
            else:
                base_name = manifest.online.auto_update.updater_executable_name or "packwrx-updater"
            target_name = f"{base_name}.exe" if target_platform == "windows" and not base_name.lower().endswith(".exe") else base_name
            helper_dst = uninst_dir / target_name
            shutil.copy2(helper_src, helper_dst)
            if os.name != "nt":
                os.chmod(helper_dst, 0o755)
        else:
            _build_helper_binary(
                manifest=manifest,
                manifest_dir=manifest_dir,
                out_dir=uninst_dir,
                temp_root=temp_root,
                target_platform=target_platform,
                ico_for_pe=ico_for_pe,
                ver_file=ver_file,
                extra_hidden=extra_hidden,
                omit_excludes=omit_excludes,
                sign_command=sign_command,
            )

        # 6. Build single-file installer executable wrapping bundle_dir
        installer_dist = temp_root / "dist_installer"
        built_installer = _run_pyinstaller(
            entry_script=runtime_dir / "entry.py",
            exe_base_name=exe_stem,
            dist_dir=installer_dist,
            work_dir=temp_root / "work_inst",
            spec_dir=temp_root / "spec_inst",
            add_datas=[(bundle_dir, "packwrx_bundle")],
            icon_ico=ico_for_pe,
            version_file=ver_file,
            console=is_console,
            uac_admin=uac_admin,
            extra_hidden_imports=extra_hidden,
            omit_excludes=omit_excludes,
        )

        final_path = out_dir / final_filename
        shutil.copy2(built_installer, final_path)
        if os.name != "nt":
            os.chmod(final_path, 0o755)
        return final_path
    finally:
        if not keep_workdir:
            shutil.rmtree(temp_root, ignore_errors=True)
        else:
            print(f"[PackWrx] Kept build workdir: {temp_root}")
