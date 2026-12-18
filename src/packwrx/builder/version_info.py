"""Windows PE VSVersionInfo file generator for PackWrx executables."""

from __future__ import annotations

import re
from pathlib import Path

from packwrx.schema.manifest import PackWrxManifest


def parse_windows_version_quad(version: str) -> tuple[int, int, int, int]:
    """Convert CalVer (2026.12.16-1) or SemVer (1.2.3) into a 4-part Windows file version tuple."""
    nums = [int(n) for n in re.findall(r"\d+", version)]
    padded = (nums + [0, 0, 0, 0])[:4]
    return tuple(min(65535, max(0, x)) for x in padded)  # type: ignore[return-value]


def _py_str_literal(value: str) -> str:
    """Safely encode arbitrary string content (newlines, quotes, backslashes) as a Python literal."""
    clean = value.replace("\r", " ").replace("\n", " ")
    return repr(clean)


def write_windows_version_file(manifest: PackWrxManifest, output_path: Path, exe_name: str) -> Path:
    """Write a PyInstaller-compatible VSVersionInfo Python structure file."""
    v = parse_windows_version_quad(manifest.app.version)
    desc = _py_str_literal(manifest.app.tagline or f"{manifest.app.effective_display_name} Setup")
    pub = _py_str_literal(manifest.app.publisher)
    prod = _py_str_literal(manifest.app.effective_display_name)
    cpr = _py_str_literal(manifest.app.copyright)
    fname = _py_str_literal(exe_name)
    ver_lit = _py_str_literal(manifest.app.version)

    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={v},
    prodvers={v},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          '040904B0',
          [
            StringStruct('CompanyName', {pub}),
            StringStruct('FileDescription', {desc}),
            StringStruct('FileVersion', {ver_lit}),
            StringStruct('InternalName', {prod}),
            StringStruct('LegalCopyright', {cpr}),
            StringStruct('OriginalFilename', {fname}),
            StringStruct('ProductName', {prod}),
            StringStruct('ProductVersion', {ver_lit})
          ]
        )
      ]
    ),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")
    return output_path
