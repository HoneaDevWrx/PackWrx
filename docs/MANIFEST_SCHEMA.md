# PackWrx JSON Manifest Schema (`schema_version: 1`)

## Top-Level Sections

| Key | Required | Purpose |
| :--- | :--- | :--- |
| `schema_version` | Yes (`1`) | Schema version |
| `app` | Yes | Application identity (`id`, `name`, `display_name`, `version`, `publisher`, `publisher_url`, `support_url`, `updates_url`, `docs_url`, `tagline`, `description`, `highlights`, `copyright`, `license_file`, `app_type`) |
| `payload` | Yes | Source/archive (`source_dir` or `archive_path`, `archive_format`: `"7z"` \| `"zip"`, `compression_level`, `sha256`, `main_executable`, `linux_executable`, `close_processes`) |
| `install` | No | Default paths (`windows_default_dir`, `linux_default_dir`), `scope` (`user` \| `machine`), `allow_custom_dir`, `shortcuts`, `add_to_path`, `linux_bin_symlinks`, `launch_after_install`, `autoupdate_relaunch` |
| `packages` | No | Optional selectable components (`id`, `name`, `description`, `default_selected`, `required`, `archive_path`, `subpath`) |
| `dependencies` | No | Pre-install checks (`id`, `name`, `platform`, `kind`, `target`, `min_version`, `required`, `install_hint`) |
| `theme` | No | Theme `preset` + granular hex color & `corner_radius` overrides |
| `branding` | No | `icon` (`.ico`/`.png`/`.svg`), `logo`, `sidebar_banner`, `hero_banner`, `show_publisher_footer`, `footer_text`, `footer_url` |
| `custom_pages` | No | Declarative JSON wizard pages (`id`, `title`, `subtitle`, `position`, `fields`) |
| `hooks` | No | Python hook module (`script`, optional `class_name`) |
| `uninstaller` | No | `mode` (`gui` \| `script` \| `none`), `executable_name` (default `"uninstall"`) |

## Path Template Variables

- `{localappdata}` — Windows `%LOCALAPPDATA%`
- `{programfiles}` — Windows `%ProgramFiles%`
- `{userprofile}` / `{home}` / `~` — Current user home directory
- `{app_name}` — `app.name`
- `{app_slug}` — Lowercase hyphenated `app.name`
