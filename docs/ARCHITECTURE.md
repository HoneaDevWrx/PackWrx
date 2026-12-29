# PackWrx Architecture

## Overview

PackWrx separates **build-time bundling** (`packwrx.builder`) from **runtime installation, updates, and uninstallation** (`packwrx.runtime`, `packwrx.engine`, `packwrx.ui`):

```mermaid
flowchart LR
  Manifest["packwrx.json\n+ assets + hooks\n+ optional payload + sealed secrets"] --> CLI["packwrx build"]
  CLI --> Uninst["PyInstaller --onefile\nuninstall / packwrx-updater"]
  CLI --> Bundle["packwrx_bundle/\nmanifest.json + credentials.seal + assets + hooks"]
  Bundle --> Inst["PyInstaller --onefile\nApp-Setup-ver.exe / .run"]
  Inst -- "Machine / Non-writable target" --> Elev["Elevation Engine\nWin32 UAC runas / Linux pkexec / sudo"]
  Elev --> Wizard
  Inst -- "GUI Display" --> Wizard["PySide6 Frameless Wizard\nWelcome + License + OnlineAuth + Options (with existing-install replace prompt)"]
  Inst -- "--silent / --headless / no DISPLAY" --> Headless["Headless ANSI Runner"]
  Wizard & Headless --> Engine["InstallEngine (Locked + Atomic Staged + Rollback)\n1. Detect & backup existing install\n2. Fetch online or resolve bundled payload + SHA-256\n3. Stage extract + remove old packages\n4. Deploy + OS integration + DPAPI/keyfile secrets\n5. Register OS periodic update scheduler & Maintenance shortcut\n6. Write .hdw-install.json (with componentFiles) & Linux index"]
  Scheduler["Task Scheduler / systemd timer / cron"] --> Uninst
  Maint["Maintenance Tool (--maintenance)\nUpdates · Framework Self-Update · Components · Uninstall"] --> Uninst
```

## Key Components

| Module | Responsibility |
| :--- | :--- |
| `packwrx.schema.manifest` | Pydantic v2 validation for `packwrx.json`, online providers, auth, auto-update, scope & safety regexes |
| `packwrx.engine.security` | Install root validation, traversal/symlink-safe paths, secret redaction, Win32 DPAPI & POSIX local credential sealing (note: build-time `credentials.seal` is obfuscation only against end users — never embed privileged write/admin keys), exclusive app lock |
| `packwrx.engine.elevation` | Admin/root checks, Win32 `ShellExecuteExW("runas")`, Linux `pkexec`/`sudo`, encrypted handoff state, loop guard |
| `packwrx.engine.existing` | Existing installation discovery across receipts, default dirs, `HKCU`/`HKLM` Registry, Linux index, and legacy Inno files |
| `packwrx.engine.remote` | Online transports (`https`/`http`, `ftp`/`ftps`, `sftp`, `azure_blob` SharedKey/SAS/Bearer, `aws_s3` SigV4) + `packwrx` & `hdw_downloads` manifests |
| `packwrx.engine.scheduler` | Windows Task Scheduler XML registration and Linux `systemd` user/system timers with `cron` fallback |
| `packwrx.engine.online_updater` | Unified app update check, installer framework self-update detection (`framework_update_available` / `apply_framework_update`), skip-version persistence, running-process deferral, and atomic in-place update application |
| `packwrx.engine.maintenance` | Maintenance Tool backend for adding, removing, and repairing individual installed components using `componentFiles` receipt tracking |
| `packwrx.engine.archive` | `.7z` (LZMA2), `.zip`, and `.tar.gz` extraction with symlink blocking, bomb caps, isolated subpath extraction, and SHA-256 verification |
| `packwrx.engine.os_integration` | Safe ancestor-aware process closing, Windows shortcuts (`-EncodedCommand`, including `<App> Maintenance.lnk`), `HKCU`/`HKLM` Registry (`ModifyPath` + Uninstall) & PATH, Linux `.desktop`/icons/symlinks/`/etc/profile.d` |
| `packwrx.engine.installer` | Locked, atomic staged `InstallEngine` (with rollback), `run_framework_update` (`--update-framework-only`), and receipt-driven `UninstallEngine` |
| `packwrx.ui` | Modern frameless PySide6 wizard (`OnlineAuthPage`, hero-banner Welcome page, scope/existing-install UI), `packwrx.ui.style` (`PackWrxStyle` crisp vector controls), `packwrx.ui.maintenance` (Maintenance Tool dialog), `UpdateDialog`, and headless ANSI fallback |
| `packwrx.builder.bundler` | Assembles `packwrx_bundle`, expands `${ENV_VAR}` secrets into `credentials.seal`, sets `--uac-admin`, builds `--windowed` Windows `packwrx-updater.exe`, and compiles installer/uninstaller/updater executables |
