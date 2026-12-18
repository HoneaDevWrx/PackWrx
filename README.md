# PackWrx — Modern Cross-Platform Python Installer Framework

**PackWrx** is a **100% free, open-source (MIT)**, pure-Python, Qt6 (`PySide6`) single-file installer framework for **Windows (`.exe`)** and **Linux (`.run`)**. Designed as a modern, developer-first replacement for legacy wizard tools like Inno Setup, PackWrx packages offline `.7z`/`.zip` payloads OR thin online repository installers, custom themes, vector SVG/PNG/ICO branding, pre-install dependency checks, declarative custom wizard pages, Python install hooks, periodic OS-native update scheduling, and a matching standalone uninstaller/updater into a single self-contained executable.

- **Website & Direct Downloads:** [www.honeadevwrx.com/products/packwrx](https://www.honeadevwrx.com/products/packwrx) · [Direct Downloads](https://www.honeadevwrx.com/downloads#packwrx)
- **Documentation Portal:** [docs.honeadevwrx.com/packwrx/](https://docs.honeadevwrx.com/packwrx/index.html)
- **Public GitHub Repository:** `https://github.com/HoneaDevWrx/PackWrx`

---

## Key Capabilities

- **Modern Frameless Dark/Light UI:** Crisp Qt6 rounded-corner wizard with custom titlebar, branded stepper sidebar, gradients, high-DPI SVG rendering, and HoneaDevWrx & per-app presets (`honeadevwrx`, `vibegalaxy`, `vibegalaxy-cli`, `cmakevis`, `pkgman`, `obsidian-dark`, `daylight-light`).
- **True Cross-Platform Parity (Windows & Linux):** One JSON manifest builds native Windows `.exe` setup installers and Linux `.run` setup installers, plus automatic ANSI terminal fallback (`--headless`) for headless Linux / SSH servers.
- **Per-User & Global System Installation (`UAC` / `pkexec` / `sudo`):** Supports `scope: "user"`, `scope: "machine"`, or `allow_scope_selection: true` so users can choose per-user or all-users global installation (`C:\Program Files`, `HKLM` Registry/PATH/Start Menu/Public Desktop on Windows; `/opt`, `/usr/local/bin`, `/usr/share`, `/etc/profile.d` on Linux) with build-time `--uac-admin` or dynamic elevation handoff.
- **Online Installer & Multi-Cloud / File Storage Transports:** Supports `https`/`http`/`url`, `ftp`/`ftps`, `sftp` (with optional `paramiko` + host-key SHA-256 pinning), `azure_blob` (SharedKey HMAC-SHA256, SAS, Bearer, or connection string), and `aws_s3` (pure-Python AWS SigV4 + S3-compatible endpoints). Supports both built-in build-time `${ENV_VAR}` secrets (sealed inside the bundle and protected locally via Win32 DPAPI / POSIX keyfile) and interactive user username/password prompts (`require_user_prompt`).
- **Managed Periodic Updates:** Registers OS-native periodic update schedules (Windows Task Scheduler XML tasks; Linux `systemd` user/system timers with `cron` fallback) invoking PackWrx's unified updater (`--check-updates`, `--apply-update`, `--update-ui`, `--status`) so apps no longer need individual background update pollers.
- **Existing Installation Detection & Clean Replacement:** Detects prior PackWrx or legacy Inno installations via `.hdw-install.json`, default paths, Windows `HKCU`/`HKLM` Uninstall keys, and Linux install indexes, prompts the user to remove old packages and replace them cleanly, and performs atomic staged installs with automatic rollback on failure.
- **Hardened Security:** Enforces archive traversal/symlink/zip-bomb protection, safe install-root validation, frozen bundle-path isolation, atomic staged deployments, per-app exclusive locks, TLS 1.2+ with anti-downgrade redirect blocking, and automatic secret redaction.
- **Silent & Auto-Update Compatible:** Supports `--silent`, `--autoupdate`, `--close-apps`, `--no-launch`, `--dir <path>`, `--scope user|machine`, `--replace-existing`, `--no-replace`, as well as legacy `/SILENT /CLOSEAPPLICATIONS /NORESTART /HDW_AUTOUPDATE` switches.

---

## Installing & Using PackWrx

### Option A: Official Standalone Online & Offline Installers
Download `PackWrx-Online-Setup-<ver>-win-x64.exe`, `PackWrx-Setup-<ver>-win-x64.exe`, `packwrx-online-installer-<ver>-linux-x64.run`, or `packwrx-installer-<ver>-linux-x64.run` from [www.honeadevwrx.com/downloads#packwrx](https://www.honeadevwrx.com/downloads#packwrx) or GitHub Releases.

PackWrx self-installer builds support built-in SHA-256 self-updates and environment diagnostics:
```bash
packwrx doctor
packwrx update check
packwrx update install
```

### Option B: Install from Source (`pip`)

```bash
pip install git+https://github.com/HoneaDevWrx/PackWrx.git
# With optional SFTP online installer support:
pip install "packwrx[sftp] @ git+https://github.com/HoneaDevWrx/PackWrx.git"
# Or for local development:
pip install -e ".[dev,sftp]"

# Initialize & validate a manifest
packwrx init ./my-app
packwrx validate ./my-app/packwrx.json

# Generate latest.json with SHA-256 checksums for online hosting
packwrx repo-manifest ./release-assets --version 2026.12.16-1 --base-url https://cdn.example.com/myapp

# Build offline, hybrid, or thin online installers
packwrx build ./my-app/packwrx.json --version 2026.12.16-1 --source-dir ./publish --output-dir ./dist
packwrx build ./my-app/packwrx.json --version 2026.12.16-1 --online --allow-scope-selection
```

---

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [JSON Manifest Schema](docs/MANIFEST_SCHEMA.md)
- [Python Hooks & Custom Pages](docs/HOOKS_AND_CUSTOM_PAGES.md)

---

## License

Copyright (c) 2026 HoneaDevWrx. Released under the [MIT License](LICENSE).
