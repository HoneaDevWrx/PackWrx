"""Single-file executable installer builder using PyInstaller and PackWrx manifests."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from packwrx.builder.version_info import write_windows_version_file
from packwrx.engine.archive import compute_sha256, create_archive_from_dir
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
    "packwrx.engine.hooks",
    "packwrx.engine.installer",
    "packwrx.engine.os_integration",
    "packwrx.engine.receipt",
    "packwrx.schema",
    "packwrx.schema.manifest",
    "packwrx.themes",
    "packwrx.themes.presets",
    "packwrx.themes.stylesheet",
    "packwrx.ui",
    "packwrx.ui.assets",
    "packwrx.ui.headless",
    "packwrx.ui.pages",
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
        check=False,
    )
    if proc.returncode != 0 or not out_ico.is_file():
        raise RuntimeError(f"Failed generating .ico from {source_icon}: {proc.stderr.strip()}")
    return out_ico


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
) -> Path:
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

    if icon_ico and icon_ico.is_file() and os.name == "nt":
        cmd.append(f"--icon={icon_ico}")
    if version_file and version_file.is_file() and os.name == "nt":
        cmd.append(f"--version-file={version_file}")

    for src, dst in add_datas:
        cmd.append(f"--add-data={src}{os.pathsep}{dst}")

    for mod in PYINSTALLER_HIDDEN_IMPORTS:
        cmd.extend(["--hidden-import", mod])

    for exc in PYINSTALLER_EXCLUDES:
        cmd.extend(["--exclude-module", exc])

    # Include PackWrx source root on pathex when running from a source checkout
    src_root = Path(__file__).resolve().parents[2]
    if src_root.name.lower() not in {"site-packages", "dist-packages"}:
        cmd.extend(["--paths", str(src_root)])
    cmd.append(str(entry_script))

    proc = subprocess.run(cmd, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"PyInstaller failed with exit code {proc.returncode} while building {exe_base_name}")

    expected = dist_dir / (f"{exe_base_name}.exe" if os.name == "nt" else exe_base_name)
    if not expected.is_file():
        raise FileNotFoundError(f"Expected PyInstaller output not found: {expected}")
    return expected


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
) -> Path:
    """Package a manifest, payload archive, assets, and Python hooks into a single-file installer."""
    manifest_file = Path(manifest_path).resolve()
    manifest_dir = manifest_file.parent
    manifest = PackWrxManifest.from_file(manifest_file)

    if version_override:
        manifest.app.version = version_override.strip().lstrip("vV")
    if uninstaller_mode_override:
        manifest.uninstaller.mode = uninstaller_mode_override  # type: ignore[assignment]

    target_platform = platform_override or ("windows" if os.name == "nt" else "linux")
    is_cli_target = manifest.app.app_type == "cli"
    is_console = is_cli_target and target_platform == "linux"  # Windows uses GUI wizard by default; --headless works on terminal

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

        # 1. Resolve or create payload archive
        arch_src: Path | None = None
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

        if arch_src is None or not arch_src.is_file():
            raise FileNotFoundError(
                "No payload archive or source_dir resolved. Provide payload.source_dir / payload.archive_path "
                "in manifest or pass --source-dir / --archive."
            )

        bundled_payload = payload_dir / arch_src.name
        if not source_dir_override and not archive_override and manifest.payload.sha256:
            from packwrx.engine.archive import verify_sha256
            verify_sha256(arch_src, manifest.payload.sha256)
        if arch_src.resolve() != bundled_payload.resolve():
            shutil.copy2(arch_src, bundled_payload)
        manifest.payload.archive_path = f"payload/{bundled_payload.name}"
        manifest.payload.sha256 = compute_sha256(bundled_payload)

        # Copy optional component archives
        for comp in manifest.packages:
            if comp.archive_path:
                comp_src = _resolve_manifest_relative(manifest_dir, comp.archive_path)
                if comp_src and comp_src.is_file():
                    comp_dst = payload_dir / comp_src.name
                    shutil.copy2(comp_src, comp_dst)
                    comp.archive_path = f"payload/{comp_dst.name}"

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
                    if attr == "icon":
                        if target_platform == "windows":
                            ico_for_pe = _convert_icon_to_ico_subprocess(dst_a, temp_root / "app.ico")
                            # Also bundle .ico copy for Windows shortcuts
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

        # Write resolved bundled manifest
        (bundle_dir / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")

        runtime_dir = Path(__file__).resolve().parents[1] / "runtime"
        ver_file: Path | None = None
        if target_platform == "windows":
            ver_file = write_windows_version_file(manifest, temp_root / "version_info.txt", final_filename)

        # 4. Build standalone GUI uninstaller binary first (if mode == gui)
        if manifest.uninstaller.mode == "gui":
            uninst_base = manifest.uninstaller.executable_name or "uninstall"
            uninst_entry = runtime_dir / "uninstall_entry.py"
            built_uninst = _run_pyinstaller(
                entry_script=uninst_entry,
                exe_base_name=uninst_base,
                dist_dir=uninst_dir,
                work_dir=temp_root / "work_uninst",
                spec_dir=temp_root / "spec_uninst",
                add_datas=[],
                icon_ico=ico_for_pe,
                version_file=ver_file,
                console=False,
            )
            if os.name != "nt":
                os.chmod(built_uninst, 0o755)

        # 5. Build single-file installer executable wrapping bundle_dir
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
