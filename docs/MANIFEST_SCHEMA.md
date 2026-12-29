# PackWrx JSON Manifest Schema (`schema_version: 1`)

## Top-Level Sections

| Key | Required | Purpose |
| :--- | :--- | :--- |
| `schema_version` | Yes (`1`) | Schema version |
| `app` | Yes | Application identity (`id` validated safe, `name`, `display_name`, `version`, `publisher`, `publisher_url`, `support_url`, `updates_url`, `docs_url`, `tagline`, `description`, `highlights`, `copyright`, `license_file`, `app_type`) |
| `payload` | Yes | Source/archive (`source_dir` or `archive_path`, `archive_format`: `"7z"` \| `"zip"`, `compression_level`, `sha256`, `main_executable`, `linux_executable`, `close_processes`). Optional `source_dir`/`archive_path` when `online.enabled=true` without bundled fallback |
| `install` | No | Per-user/machine paths (`windows_default_dir`, `linux_default_dir`, `windows_machine_default_dir`, `linux_machine_default_dir`), `scope` (`"user"` \| `"machine"`), `allow_scope_selection`, `require_elevation`, `detect_existing_install`, `replace_existing_policy` (`"prompt"` \| `"auto"` \| `"abort"`), `allow_custom_dir`, `shortcuts`, `add_to_path`, `linux_bin_symlinks`, `launch_after_install`, `autoupdate_relaunch` |
| `online` | No | Online installer & managed periodic updates (`enabled`, `provider`, `url`, `manifest_path`, `manifest_format`, `asset_preference`, `product_slug`, `allow_insecure_http`, `verify_tls`, `timeout_sec`, `custom_headers`, FTP/SFTP `host`/`port`/`remote_path`/`passive_mode`, Azure `azure_account`/`azure_container`/`azure_prefix`/`azure_endpoint`/`azure_connection_string`, S3 `aws_bucket`/`aws_region`/`aws_prefix`/`aws_endpoint_url`/`aws_path_style`, `auth`, `auto_update`, `fallback_to_bundled_payload`, `prefer_online_over_bundled`, `allow_user_connection_override`) |
| `packages` | No | Optional selectable components (`id`, `name`, `description`, `default_selected`, `required`, `archive_path`, `subpath`, `sha256`, `version`, `remote_path`) |
| `dependencies` | No | Pre-install checks (`id`, `name`, `platform`, `kind`, `target`, `min_version`, `required`, `install_hint`) |
| `theme` | No | Theme `preset` + granular hex color & `corner_radius` overrides |
| `branding` | No | `icon` (`.ico`/`.png`/`.svg`), `logo`, `sidebar_banner`, `hero_banner` (aspect-preserving 2× HiDPI Welcome banner SVG/PNG; falls back to a generated theme banner if omitted), `show_publisher_footer`, `footer_text`, `footer_url` |
| `custom_pages` | No | Declarative JSON wizard pages (`id`, `title`, `subtitle`, `position`, `fields`) |
| `hooks` | No | Python hook module (`script`, optional `class_name`) |
| `uninstaller` | No | `mode` (`gui` \| `script` \| `none`), `executable_name` (default `"uninstall"`, validated safe) |

## Online Providers & Authentication (`online`)

Supported `online.provider` values:
- `"https"` / `"http"` / `"url"`: Direct HTTPS/HTTP URL hosting `latest.json` or an API endpoint (`manifest_format: "packwrx" | "hdw_downloads" | "auto"`).
- `"ftp"` / `"ftps"`: FTP or explicit TLS FTPS (`host`, `port`, `remote_path`, `passive_mode`).
- `"sftp"`: SSH File Transfer Protocol (`host`, `port`, `remote_path`, optional `auth.host_key_sha256` pin). Requires `pip install "packwrx[sftp] @ git+https://github.com/HoneaDevWrx/PackWrx.git"` (or `pip install -e ".[sftp]"`).
- `"azure_blob"`: Azure Blob Storage via `azure_connection_string` or `azure_account` + `azure_container` (+ optional `azure_prefix`, `azure_endpoint`). Supports public containers, SAS tokens, Bearer tokens, and SharedKey HMAC-SHA256.
- `"aws_s3"`: AWS S3 & S3-compatible object storage (`aws_bucket`, `aws_region`, `aws_prefix`, optional `aws_endpoint_url`, `aws_path_style`) with pure-Python AWS Signature Version 4.

Authentication (`online.auth`):
- `mode`: `"none"` | `"credentials"` | `"access_key"` | `"sas_token"` | `"bearer_token"` | `"ssh_key"`
- Built-in keys/credentials support `${ENV_VAR}` placeholders expanded at `packwrx build` time, written into `credentials.seal` (**obfuscation only**, not cryptographic confidentiality against end users), and stripped from `manifest.json`. Never embed privileged write/admin S3 or Azure SharedKeys in public installers — use read-only SAS/public URLs or `require_user_prompt`.
- Set `"require_user_prompt": true` to prompt the installing user for username/password/keys interactively in the GUI (`OnlineAuthPage`) or CLI (`--remote-user`, `--remote-pass-env`, `--remote-pass-stdin`, `--remote-key-env`).

Periodic Auto-Updates (`online.auto_update`):
- `enabled` (bool, default `true`), `interval_hours` (int `1..720`, default `6`), `check_on_logon` (bool), `mode` (`"notify"` \| `"auto"` \| `"check_only"`), `defer_if_running` (bool), `allow_user_opt_out` (bool), `default_checked` (bool), `relaunch_if_was_running` (bool), `updater_executable_name` (default `"packwrx-updater"`).

## Generated Repository Manifest (`packwrx repo-manifest`) & Receipt Fields

- **`latest.json` `packwrxVersion`:** `packwrx repo-manifest` emits the packaging framework version as `packwrxVersion`. Installed Maintenance Tools compare this value against their own `packwrxVersion` in `.hdw-install.json` and offer **Update Maintenance Tool & Restart** (`--update-framework-only` / `--apply-framework-update`) when a newer installer framework release is available.
- **`.hdw-install.json` `componentFiles`:** Maps each installed component ID to the relative files it owns so the Maintenance Tool (`--maintenance` / `--modify-components`) can cleanly add, remove, or repair individual components without disturbing shared files.

## Path Template Variables

- `{localappdata}` — Windows `%LOCALAPPDATA%`
- `{programfiles}` — Windows `%ProgramFiles%`
- `{programdata}` — Windows `%ProgramData%`
- `{userprofile}` / `{home}` / `~` — Current user home directory
- `{app_name}` — `app.name`
- `{app_slug}` — Lowercase hyphenated `app.name`
