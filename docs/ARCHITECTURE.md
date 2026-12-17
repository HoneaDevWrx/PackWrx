# PackWrx Architecture

## Overview

PackWrx separates **build-time bundling** (`packwrx.builder`) from **runtime installation/uninstallation** (`packwrx.runtime`, `packwrx.engine`, `packwrx.ui`):

```mermaid
flowchart LR
  Manifest["packwrx.json\n+ assets (SVG/PNG/ICO)\n+ hooks.py\n+ payload dir / .7z / .zip"] --> CLI["packwrx build"]
  CLI --> Uninst["PyInstaller --onefile\nuninstall[.exe]"]
  CLI --> Bundle["packwrx_bundle/\nmanifest.json + payload + assets + hooks + uninstaller"]
  Bundle --> Inst["PyInstaller --onefile\nApp-Setup-ver.exe / .run"]
  Inst -- "GUI Display" --> Wizard["PySide6 Frameless Wizard\n(InstallerWizard)"]
  Inst -- "--silent / --headless / no DISPLAY" --> Headless["Headless ANSI Runner"]
  Wizard & Headless --> Engine["InstallEngine\n1. close_processes\n2. before_install hook\n3. SHA-256 + extract\n4. after_extract hook\n5. OS integration + .hdw-install.json\n6. after_install hook"]
```

## Key Components

| Module | Responsibility |
| :--- | :--- |
| `packwrx.schema.manifest` | Pydantic v2 validation for `packwrx.json` |
| `packwrx.themes.presets` & `stylesheet` | Theme presets (`honeadevwrx`, `vibegalaxy`, `vibegalaxy-cli`, `cmakevis`, `pkgman`, `obsidian-dark`, `daylight-light`) + Qt6 QSS |
| `packwrx.engine.archive` | `.7z` (LZMA2), `.zip`, and `.tar.gz` extraction with path-traversal protection + SHA-256 verification |
| `packwrx.engine.dependencies` | Pre-install checks (`command`, `env`, `linux_lib`, `windows_registry`, `python`) |
| `packwrx.engine.hooks` | Dynamic Python hook loader + `InstallContext` |
| `packwrx.engine.os_integration` | Process shutdown (`psutil`), Windows shortcuts/Registry/PATH, Linux `.desktop`/icons/symlinks |
| `packwrx.engine.receipt` | `.hdw-install.json` persistence for uninstall and app self-update detection |
| `packwrx.engine.installer` | `InstallEngine` & `UninstallEngine` orchestration |
| `packwrx.ui` | Modern frameless PySide6 wizard + headless ANSI fallback |
| `packwrx.builder.bundler` | Assembles `packwrx_bundle`, compiles uninstaller & single-file setup executable via PyInstaller |
