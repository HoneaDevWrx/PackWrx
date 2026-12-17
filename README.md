# PackWrx — Modern Cross-Platform Python Installer Framework

**PackWrx** is a **100% free, open-source (MIT)**, pure-Python, Qt6 (`PySide6`) single-file installer framework for **Windows (`.exe`)** and **Linux (`.run`)**. Designed as a modern, developer-first replacement for legacy wizard tools like Inno Setup, PackWrx packages `.7z` (LZMA2) or `.zip` application payloads, custom themes, vector SVG/PNG/ICO branding, pre-install dependency checks, declarative custom wizard pages, Python install/uninstall hooks, and a matching standalone uninstaller into a single self-contained executable.

- **Website & Direct Downloads:** [www.honeadevwrx.com/products/packwrx](https://www.honeadevwrx.com/products/packwrx) · [Direct Downloads](https://www.honeadevwrx.com/downloads#packwrx)
- **Documentation Portal:** [docs.honeadevwrx.com/packwrx/](https://docs.honeadevwrx.com/packwrx/index.html)
- **Public GitHub Repository:** `https://github.com/HoneaDevWrx/PackWrx`

---

## Why PackWrx?

- **Modern Frameless Dark/Light UI:** Crisp Qt6 rounded-corner wizard with custom titlebar, branded stepper sidebar, gradients, high-DPI SVG rendering, and HoneaDevWrx & per-app presets (`honeadevwrx`, `vibegalaxy`, `vibegalaxy-cli`, `cmakevis`, `pkgman`, `obsidian-dark`, `daylight-light`).
- **True Cross-Platform Parity (Windows & Linux):** One JSON manifest builds native Windows `.exe` setup installers and Linux `.run` setup installers, plus automatic ANSI terminal fallback (`--headless`) for headless Linux / SSH servers.
- **Archives (`.7z` / `.zip`) + Verification:** Supports compressing a `--source-dir` into LZMA2 `.7z` or `.zip` at build time, or bundling a pre-built archive with SHA-256 checksum verification.
- **Custom Pages & Python Hooks:** Add declarative JSON form pages (`text`, `checkbox`, `select`, `path`, `info`) or subclass `PackWrxHooks` (`before_install`, `check_dependencies`, `after_extract`, `after_install`, `before_uninstall`, `after_uninstall`, `build_custom_pages`).
- **Complete OS Integration & Receipt Tracking:**
  - **Windows:** Zero-UAC per-user install (`%LOCALAPPDATA%\Programs\<App>`), Start Menu & Desktop `.lnk` shortcuts, `HKCU\Environment\Path` updates + `WM_SETTINGCHANGE` broadcast, `HKCU\...\Uninstall\{AppId}` Add/Remove Programs registration, and standalone `uninstall.exe`.
  - **Linux:** Per-user install (`~/.local/share/<app>`), FreeDesktop `.desktop` entries, `hicolor` SVG/PNG icons, `~/.local/bin` symlinks, optional `~/.profile` PATH integration, and standalone `uninstall` binary.
  - **`.hdw-install.json` Receipt:** Tracks installed files, shortcuts, symlinks, and version so apps can detect PackWrx installs cleanly for self-updating.
- **Silent & Auto-Update Compatible:** Supports `--silent`, `--autoupdate`, `--close-apps`, `--no-restart`, `--dir <path>`, as well as legacy `/SILENT /CLOSEAPPLICATIONS /NORESTART /HDW_AUTOUPDATE` switches for zero-friction upgrades from Inno Setup.

---

## Installing PackWrx

### Option A: Official Standalone Installers & Portable Archives
Download `PackWrx-Setup-<ver>-win-x64.exe`, `PackWrx-<ver>-win-x64-portable.zip`, `packwrx-installer-<ver>-linux-x64.run`, or `PackWrx-<ver>-linux-x64.tar.gz` from [www.honeadevwrx.com/downloads#packwrx](https://www.honeadevwrx.com/downloads#packwrx) or GitHub Releases.

PackWrx self-installer builds support built-in SHA-256 self-updates and environment diagnostics:
```bash
packwrx doctor
packwrx update check
packwrx update install
```

### Option B: Install from Source (`pip`)

```bash
pip install git+https://github.com/HoneaDevWrx/PackWrx.git
# or for local development:
pip install -e ".[dev]"

# Initialize a starter manifest
packwrx init ./my-app

# Validate manifest
packwrx validate ./my-app/packwrx.json

# Preview themed wizard UI without installing
packwrx preview ./my-app/packwrx.json

# Build a single-file Windows .exe or Linux .run installer
packwrx build ./my-app/packwrx.json --version 2026.12.16-1 --source-dir ./publish --output-dir ./dist

# Build PackWrx's own Windows / Linux distributables locally
powershell -ExecutionPolicy Bypass -File scripts/publish-windows.ps1 -Version 2026.12.16-1
bash scripts/publish-linux.sh 2026.12.16-1 linux-x64
```

---

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [JSON Manifest Schema](docs/MANIFEST_SCHEMA.md)
- [Python Hooks & Custom Pages](docs/HOOKS_AND_CUSTOM_PAGES.md)

---

## License

Copyright (c) 2026 HoneaDevWrx. Released under the [MIT License](LICENSE).
