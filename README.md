# PackWrx — Modern Cross-Platform Python Installer Framework

**PackWrx** is a **100% free, open-source (MIT)**, pure-Python, Qt6 (`PySide6`) single-file installer framework for **Windows (`.exe`)** and **Linux (`.run`)**. Designed as a modern, developer-first replacement for legacy wizard tools like Inno Setup, PackWrx packages offline `.7z`/`.zip` payloads OR thin online repository installers, custom themes, vector SVG/PNG/ICO branding, pre-install dependency checks, declarative custom wizard pages, Python install hooks, periodic OS-native update scheduling, and a matching standalone uninstaller/updater into a single self-contained executable.

- **Website & Direct Downloads:** [www.honeadevwrx.com/products/packwrx](https://www.honeadevwrx.com/products/packwrx) · [Direct Downloads](https://www.honeadevwrx.com/downloads#packwrx)
- **Documentation Portal:** [docs.honeadevwrx.com/packwrx/](https://docs.honeadevwrx.com/packwrx/index.html)
- **Public GitHub Repository:** `https://github.com/HoneaDevWrx/PackWrx`

---

## Key Capabilities

- **Modern Frameless Dark/Light UI:** Crisp Qt6 rounded-corner wizard with custom titlebar, branded stepper sidebar, aspect-preserving 2× HiDPI hero-banner Welcome page (`branding.hero_banner`), crisp anti-aliased custom vector checkboxes/radio buttons/chevrons (`PackWrxStyle`), and 8 HoneaDevWrx & per-app presets (`honeadevwrx`, `vibegalaxy`, `vibegalaxy-cli`, `neuralstudio`, `cmakevis`, `pkgman`, `obsidian-dark`, `daylight-light`).
- **True Cross-Platform Parity (Windows & Linux):** One JSON manifest builds native Windows `.exe` setup installers and Linux `.run` setup installers, plus automatic ANSI terminal fallback (`--headless`) for headless Linux / SSH servers.
- **Per-User & Global System Installation (`UAC` / `pkexec` / `sudo`):** Supports `scope: "user"`, `scope: "machine"`, or `allow_scope_selection: true` so users can choose per-user or all-users global installation (`C:\Program Files`, `HKLM` Registry/PATH/Start Menu/Public Desktop on Windows; `/opt`, `/usr/local/bin`, `/usr/share`, `/etc/profile.d` on Linux) with build-time `--uac-admin` or dynamic elevation handoff.
- **Online Installer & Multi-Cloud / File Storage Transports:** Supports `https`/`http`/`url`, `ftp`/`ftps`, `sftp` (with optional `paramiko` + host-key SHA-256 pinning or `known_hosts` verification), `azure_blob` (SharedKey HMAC-SHA256, SAS, Bearer, or connection string), and `aws_s3` (pure-Python AWS SigV4 + S3-compatible endpoints). Supports both built-in build-time `${ENV_VAR}` obfuscated bundle values (`credentials.seal` — **obfuscation only**, not cryptographic confidentiality against end users; never embed privileged write/admin keys in public installers, use read-only SAS/public URLs or `require_user_prompt`) and interactive user username/password prompts (`require_user_prompt`, protected locally via Win32 DPAPI / POSIX keyfile).
- **Managed Periodic Updates (Console-Free on Windows):** Registers OS-native periodic update schedules (Windows Task Scheduler XML tasks; Linux `systemd` user/system timers with `cron` fallback) invoking PackWrx's windowed/console-free updater (`--check-updates`, `--apply-update`, `--update-ui`, `--status`; built `--windowed` on Windows with `CREATE_NO_WINDOW` subprocess execution).
- **Built-In Maintenance Tool & Installer Framework Self-Update:** Online-enabled GUI apps expose a unified Maintenance Tool (`--maintenance`, `--modify-components`, `--view updates|components|uninstall`) via Windows *Settings → Apps → Modify* and a Start Menu `<App> Maintenance` shortcut (Linux: `uninstall --maintenance`) to check updates, add/remove components (using per-component `componentFiles` receipt tracking), or uninstall cleanly. When `latest.json` publishes a newer `packwrxVersion`, the Maintenance Tool offers **Update Maintenance Tool & Restart** (`--update-framework-only` / `--apply-framework-update`) to atomically upgrade the installed helper binaries in place before updating app components.
- **Existing Installation Detection & Clean Replacement:** Detects prior PackWrx or legacy Inno installations via `.hdw-install.json`, default paths, Windows `HKCU`/`HKLM` Uninstall keys, and Linux install indexes, prompts the user to remove old packages and replace them cleanly, and performs atomic staged installs with automatic rollback on failure.
- **Hardened Security:** Enforces archive traversal/symlink/zip-bomb protection, safe install-root validation, frozen bundle-path isolation, atomic staged deployments, per-app exclusive locks, TLS 1.2+ with anti-downgrade redirect blocking, and automatic secret redaction.
- **Silent & Auto-Update Compatible:** Supports `--silent`, `--autoupdate`, `--close-apps`, `--no-launch`, `--dir <path>`, `--scope user|machine`, `--replace-existing`, `--no-replace`, as well as legacy `/SILENT /CLOSEAPPLICATIONS /NORESTART /HDW_AUTOUPDATE` switches.

---

## Installing & Using PackWrx

### Option A: Official Standalone Online & Offline Installers
Download `PackWrx-Online-Setup-<ver>-win-x64.exe`, `PackWrx-Setup-<ver>-win-x64.exe`, `packwrx-online-installer-<ver>-linux-x64.run`, or `packwrx-installer-<ver>-linux-x64.run` from [www.honeadevwrx.com/downloads#packwrx](https://www.honeadevwrx.com/downloads#packwrx).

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

## Local Development Setup, Running & Testing

### Prerequisites
- **Python `>=3.11`** (CI tests Python 3.12+; Windows packaging works cleanly in a dedicated `.venv`)
- **Linux headless/GUI test libraries (Ubuntu/Debian):** `libxcb-cursor0 libxkbcommon0 libegl1 libgl1 xvfb`

### How to Build & Test
```powershell
# Windows PowerShell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev,sftp]"

# Run the full pytest suite (use offscreen Qt on headless hosts)
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m pytest -v
```
```bash
# Linux / macOS
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e ".[dev,sftp]"
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -v
```

### How to Run PackWrx CLI
```powershell
# Check CLI version and environment health
.\.venv\Scripts\python.exe -m packwrx --version
.\.venv\Scripts\python.exe -m packwrx doctor

# Initialize, validate, and live-preview a manifest wizard (without installing)
.\.venv\Scripts\python.exe -m packwrx init ./my-app
.\.venv\Scripts\python.exe -m packwrx validate ./my-app/packwrx.json
.\.venv\Scripts\python.exe -m packwrx preview ./my-app/packwrx.json
```

### Exporting Packages for Installer Testing
```powershell
# Export PackWrx Windows Online & Offline self-installers + internal .7z payload
pwsh -ExecutionPolicy Bypass -File .\scripts\publish-windows.ps1 -Version 2026.12.17-1

# Build an offline or thin online installer for any consumer manifest
.\.venv\Scripts\python.exe -m packwrx archive ./publish ./artifacts/MyApp-2026.12.17-1-win-x64.7z --format 7z
.\.venv\Scripts\python.exe -m packwrx build ./my-app/packwrx.json --version 2026.12.17-1 --archive ./artifacts/MyApp-2026.12.17-1-win-x64.7z --output-dir ./artifacts
.\.venv\Scripts\python.exe -m packwrx build ./my-app/packwrx.json --version 2026.12.17-1 --online --allow-scope-selection --output-dir ./artifacts

# Generate latest.json with SHA-256 digests for online hosting
.\.venv\Scripts\python.exe -m packwrx repo-manifest ./artifacts --version 2026.12.17-1 --base-url https://cdn.example.com/myapp

# Silent install & uninstall smoke test (Windows)
Start-Process -FilePath .\artifacts\PackWrx-Setup-2026.12.17-1-win-x64.exe -ArgumentList @('--silent','--no-launch','--no-add-to-path','--dir',"$env:TEMP\packwrx-smoke") -Wait
Start-Process -FilePath "$env:TEMP\packwrx-smoke\uninstall.exe" -ArgumentList @('--uninstall','--silent') -Wait
```
```bash
# Export PackWrx Linux Online & Offline self-installers (.run + .7z)
bash ./scripts/publish-linux.sh 2026.12.17-1 linux-x64
```
> **Consumer App Tip:** When building installers from `CMakeVis`, `PkgMan`, or `VibeGalaxy` on Windows, set `$env:PACKWRX_PYTHON = '<path-to-PackWrx>\.venv\Scripts\python.exe'` so packaging scripts always use this PySide6-equipped environment.

---

## CI & Azure Blob Publishing Configuration

`.github/workflows/release.yml` publishes all Windows `.exe` and Linux `.run` installers (Online + Offline + internal `.7z` payloads) **exclusively to Azure Blob Storage** (`downloads/packwrx/`), completely purging superseded blobs. **Zero** GitHub Actions artifacts or Release binaries are retained (`cleanup-artifacts` always deletes run-scoped temporary artifacts, and GitHub Releases contain notes/links to `https://www.honeadevwrx.com/downloads#packwrx` only).

| Type | Name | Required | Purpose |
| :--- | :--- | :---: | :--- |
| **Variable** | `AZURE_STORAGE_ACCOUNT` | Blob Release | Azure Storage account hosting direct-download blobs (`downloads/packwrx/`) |
| **Variable** | `AZURE_STORAGE_CONTAINER` | Optional | Target Blob container name (default: `downloads`) |
| **Variable** | `AZURE_DOWNLOADS_PUBLIC_BASE_URL` | Optional | Optional public CDN/custom domain base URL written into `latest.json` |
| **Variable** | `ENABLE_AZURE_SIGNING` | Optional | `true`/`false` to sign Windows `.exe` installers with Azure Artifact Signing (enable once Identity profile is approved) |
| **Variable** | `AZURE_SIGNING_ENDPOINT` | If signing | Azure Artifact Signing regional endpoint |
| **Variable** | `AZURE_SIGNING_ACCOUNT` | If signing | Azure Artifact Signing account name |
| **Variable** | `AZURE_SIGNING_PROFILE` | If signing | Azure Artifact Signing public-trust certificate profile name |
| **Secret** | `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` | OIDC | Entra OIDC credentials shared by Artifact Signing & Blob upload |
| **Secret** | `AZURE_STORAGE_CONNECTION_STRING` | Fallback | Blob upload/purge fallback when OIDC secrets are unset |

---

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [JSON Manifest Schema](docs/MANIFEST_SCHEMA.md)
- [Python Hooks & Custom Pages](docs/HOOKS_AND_CUSTOM_PAGES.md)
- **Developer Reference (`DevDocs`):** [HoneaDevWrx/DevDocs — PackWrx](https://github.com/HoneaDevWrx/DevDocs/tree/main/PackWrx) · [DevDocs Repository](https://github.com/HoneaDevWrx/DevDocs)

---

## License

Copyright (c) 2026 HoneaDevWrx. Released under the [MIT License](LICENSE).
