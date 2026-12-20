"""Pydantic v2 schema definitions for PackWrx installer manifests."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,127}$")
_SAFE_EXE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class AppMetadata(BaseModel):
    """Core application metadata displayed in the installer and OS registration."""

    model_config = ConfigDict(extra="allow")

    id: str = Field(..., min_length=2, description="Unique application identifier, e.g. com.honeadevwrx.vibegalaxy")
    name: str = Field(..., min_length=1, description="Short product name")
    display_name: str | None = Field(default=None, description="Full display name shown in Add/Remove Programs and UI")
    version: str = Field(default="1.0.0", min_length=1)
    publisher: str = Field(default="HoneaDevWrx")
    publisher_url: str = Field(default="https://www.honeadevwrx.com")
    support_url: str | None = None
    updates_url: str | None = None
    docs_url: str | None = None
    tagline: str = Field(default="")
    description: str = Field(default="")
    highlights: list[str] = Field(default_factory=list)
    copyright: str = Field(default="Copyright (c) 2026 HoneaDevWrx. All Rights Reserved.")
    license_file: str | None = Field(default=None, description="Path to license text/markdown file to bundle")
    app_type: Literal["gui", "cli"] = Field(default="gui")

    @field_validator("id")
    @classmethod
    def _validate_app_id(cls, value: str) -> str:
        clean = value.strip()
        if ".." in clean or not _SAFE_ID_RE.match(clean):
            raise ValueError(
                f"Invalid app.id '{value}': must match ^[A-Za-z0-9][A-Za-z0-9._-]{{1,127}}$ without path traversal."
            )
        return clean

    @property
    def effective_display_name(self) -> str:
        return self.display_name or self.name


class PayloadConfig(BaseModel):
    """Archive payload and process lifecycle settings."""

    model_config = ConfigDict(extra="allow")

    archive_path: str | None = Field(default=None, description="Pre-built .zip or .7z archive to bundle")
    source_dir: str | None = Field(default=None, description="Directory to compress into payload archive at build time")
    archive_format: Literal["7z", "zip"] = Field(default="7z")
    compression_level: int = Field(default=5, ge=0, le=9)
    sha256: str | None = None
    main_executable: str = Field(..., min_length=1, description="Relative executable path on Windows (or default)")
    linux_executable: str | None = Field(default=None, description="Relative executable path on Linux")
    close_processes: list[str] = Field(default_factory=list, description="Executable names to gracefully close before install/uninstall")

    def executable_for_platform(self, platform_name: str) -> str:
        if platform_name == "linux":
            return self.linux_executable or self.main_executable
        return self.main_executable


class DesktopEntryConfig(BaseModel):
    """Linux FreeDesktop .desktop entry configuration."""

    model_config = ConfigDict(extra="allow")

    desktop_id: str | None = None
    name: str | None = None
    generic_name: str | None = None
    comment: str | None = None
    categories: list[str] = Field(default_factory=lambda: ["Development"])
    terminal: bool = False
    startup_wm_class: str | None = None


class ShortcutsConfig(BaseModel):
    """Shortcut creation options for Windows and Linux."""

    model_config = ConfigDict(extra="allow")

    start_menu: bool = True
    start_menu_folder: str | None = None
    desktop: bool = True
    desktop_default_checked: bool = False
    desktop_label: str = "Create a Desktop shortcut"
    linux_desktop_entry: bool = True
    desktop_entry: DesktopEntryConfig = Field(default_factory=DesktopEntryConfig)


class AddToPathConfig(BaseModel):
    """PATH integration option shown in Options page and persisted on install."""

    model_config = ConfigDict(extra="allow")

    enabled: bool = True
    default_checked: bool = False
    label: str = "Add application directory to user PATH"
    subdirs: list[str] = Field(default_factory=list, description="Relative subdirectories (empty means install root)")


class LinuxBinSymlink(BaseModel):
    """Symlink installed into ~/.local/bin on Linux."""

    name: str = Field(..., min_length=1)
    target: str = Field(..., min_length=1, description="Relative path inside install_dir")


class LaunchAfterInstallConfig(BaseModel):
    """Launch option at end of interactive install or automatic relaunch on --autoupdate."""

    model_config = ConfigDict(extra="allow")

    enabled: bool = True
    default_checked: bool = True
    label: str | None = None
    args: list[str] = Field(default_factory=list)


class InstallConfig(BaseModel):
    """Installation paths, scope, shortcuts, PATH, symlinks, and launch settings."""

    model_config = ConfigDict(extra="allow")

    windows_default_dir: str = Field(default="{localappdata}\\Programs\\{app_name}")
    linux_default_dir: str = Field(default="~/.local/share/{app_slug}")
    windows_machine_default_dir: str = Field(default="{programfiles}\\{app_name}")
    linux_machine_default_dir: str = Field(default="/opt/{app_slug}")
    scope: Literal["user", "machine"] = Field(default="user")
    allow_scope_selection: bool = False
    require_elevation: bool = False
    detect_existing_install: bool = True
    replace_existing_policy: Literal["prompt", "auto", "abort"] = "prompt"
    allow_custom_dir: bool = True
    shortcuts: ShortcutsConfig = Field(default_factory=ShortcutsConfig)
    add_to_path: AddToPathConfig = Field(default_factory=AddToPathConfig)
    linux_bin_symlinks: list[LinuxBinSymlink] = Field(default_factory=list)
    launch_after_install: LaunchAfterInstallConfig = Field(default_factory=LaunchAfterInstallConfig)
    autoupdate_relaunch: bool = True
    cleanup_legacy_inno: bool = True
    estimated_size_kb: int | None = None


class PackageComponent(BaseModel):
    """Selectable optional component or additional archive."""

    model_config = ConfigDict(extra="allow")

    id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    description: str = ""
    default_selected: bool = True
    required: bool = False
    archive_path: str | None = None
    subpath: str | None = None
    size_mb: float | None = None
    sha256: str | None = None
    version: str | None = None
    remote_path: str | None = None


class DependencyRule(BaseModel):
    """Pre-install environment/dependency verification rule."""

    model_config = ConfigDict(extra="allow")

    id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    platform: Literal["all", "windows", "linux"] = "all"
    kind: Literal["command", "env", "linux_lib", "windows_registry", "python"] = "command"
    target: str = Field(..., min_length=1)
    min_version: str | None = None
    version_args: list[str] = Field(default_factory=lambda: ["--version"])
    version_regex: str | None = None
    required: bool = False
    help_url: str | None = None
    install_hint: str | None = None


class ThemeConfig(BaseModel):
    """Visual theme configuration supporting HoneaDevWrx & app-specific presets + custom overrides."""

    model_config = ConfigDict(extra="allow")

    preset: Literal[
        "honeadevwrx",
        "vibegalaxy",
        "vibegalaxy-cli",
        "cmakevis",
        "pkgman",
        "neuralstudio",
        "obsidian-dark",
        "daylight-light",
    ] = "honeadevwrx"
    bg_primary: str | None = None
    bg_surface: str | None = None
    bg_card: str | None = None
    bg_sidebar: str | None = None
    border: str | None = None
    border_strong: str | None = None
    text_primary: str | None = None
    text_secondary: str | None = None
    text_muted: str | None = None
    accent_primary: str | None = None
    accent_secondary: str | None = None
    accent_gradient_start: str | None = None
    accent_gradient_end: str | None = None
    success: str | None = None
    warning: str | None = None
    danger: str | None = None
    font_family: str | None = None
    corner_radius: int | None = Field(default=None, ge=0, le=28)


class BrandingConfig(BaseModel):
    """Icons, logos, banners, and publisher footer metadata."""

    model_config = ConfigDict(extra="allow")

    icon: str | None = Field(default=None, description="App icon (.ico, .png, or .svg) bundled as executable & window icon")
    logo: str | None = Field(default=None, description="Sidebar/hero logo (.svg or .png)")
    sidebar_banner: str | None = None
    hero_banner: str | None = None
    show_publisher_footer: bool = True
    footer_text: str = "Powered by HoneaDevWrx"
    footer_url: str = "https://www.honeadevwrx.com"


class CustomFieldConfig(BaseModel):
    """Single input field inside a declarative JSON custom wizard page."""

    model_config = ConfigDict(extra="allow")

    id: str = Field(..., min_length=1)
    type: Literal["text", "checkbox", "select", "path", "info"] = "text"
    label: str = ""
    description: str | None = None
    default: Any = None
    placeholder: str | None = None
    options: list[str] = Field(default_factory=list)
    required: bool = False


class CustomPageConfig(BaseModel):
    """Declarative JSON custom wizard page or reference to a Python QWidget page."""

    model_config = ConfigDict(extra="allow")

    id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    subtitle: str = ""
    position: Literal["before_options", "after_options", "before_install"] = "after_options"
    fields: list[CustomFieldConfig] = Field(default_factory=list)
    python_class: str | None = Field(default=None, description="Optional class name inside hooks script")


class HooksConfig(BaseModel):
    """Custom Python install/uninstall/page hook script configuration."""

    model_config = ConfigDict(extra="allow")

    script: str | None = Field(default=None, description="Path to Python script implementing PackWrxHooks")
    class_name: str | None = Field(default=None, description="Optional PackWrxHooks subclass name")


class UninstallerConfig(BaseModel):
    """Uninstaller generation mode and naming."""

    model_config = ConfigDict(extra="allow")

    mode: Literal["gui", "script", "none"] = "gui"
    executable_name: str = "uninstall"

    @field_validator("executable_name")
    @classmethod
    def _validate_executable_name(cls, value: str) -> str:
        clean = value.strip()
        if ".." in clean or not _SAFE_EXE_NAME_RE.match(clean):
            raise ValueError(
                f"Invalid executable_name '{value}': must match ^[A-Za-z0-9._-]{{1,64}}$."
            )
        return clean


class OnlineAuthConfig(BaseModel):
    """Authentication configuration for online payload and update sources."""

    model_config = ConfigDict(extra="allow")

    mode: Literal["none", "credentials", "access_key", "sas_token", "bearer_token", "ssh_key"] = "none"
    require_user_prompt: bool = False
    prompt_message: str | None = None
    username: str | None = None
    password: str | None = None
    access_key_id: str | None = None
    secret_access_key: str | None = None
    session_token: str | None = None
    sas_token: str | None = None
    bearer_token: str | None = None
    api_key_header: str = "X-API-Key"
    private_key_path: str | None = None
    private_key_passphrase: str | None = None
    host_key_sha256: str | None = None
    persist_prompted_credentials: bool = True

    def secret_values(self) -> list[str]:
        """Return all non-empty secret strings for diagnostic redaction."""
        raw = [
            self.password,
            self.secret_access_key,
            self.session_token,
            self.sas_token,
            self.bearer_token,
            self.private_key_passphrase,
        ]
        return [s for s in raw if s]

    def sanitized_copy(self) -> OnlineAuthConfig:
        """Return a copy with all secret values stripped for on-disk manifest persistence."""
        return self.model_copy(
            update={
                "password": None,
                "secret_access_key": None,
                "session_token": None,
                "sas_token": None,
                "bearer_token": None,
                "private_key_passphrase": None,
            }
        )


class AutoUpdateConfig(BaseModel):
    """Periodic update check & application lifecycle managed by PackWrx."""

    model_config = ConfigDict(extra="allow")

    enabled: bool = True
    interval_hours: int = Field(default=6, ge=1, le=720)
    check_on_logon: bool = True
    mode: Literal["notify", "auto", "check_only"] = "notify"
    defer_if_running: bool = True
    allow_user_opt_out: bool = True
    default_checked: bool = True
    relaunch_if_was_running: bool = True
    updater_executable_name: str = "packwrx-updater"

    @field_validator("updater_executable_name")
    @classmethod
    def _validate_updater_name(cls, value: str) -> str:
        clean = value.strip()
        if ".." in clean or not _SAFE_EXE_NAME_RE.match(clean):
            raise ValueError(
                f"Invalid updater_executable_name '{value}': must match ^[A-Za-z0-9._-]{{1,64}}$."
            )
        return clean


class OnlineConfig(BaseModel):
    """Remote payload source and managed online update configuration."""

    model_config = ConfigDict(extra="allow")

    enabled: bool = False
    provider: Literal["https", "http", "url", "ftp", "ftps", "sftp", "azure_blob", "aws_s3"] = "https"
    url: str | None = None
    manifest_path: str = "latest.json"
    manifest_format: Literal["auto", "packwrx", "hdw_downloads"] = "auto"
    asset_preference: Literal["auto", "archive", "installer"] = "auto"
    product_slug: str | None = None
    allow_insecure_http: bool = False
    verify_tls: bool = True
    timeout_sec: float = Field(default=30.0, ge=5.0, le=600.0)
    custom_headers: dict[str, str] = Field(default_factory=dict)

    # FTP / FTPS / SFTP settings
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    remote_path: str = "/"
    passive_mode: bool = True

    # Azure Blob Storage settings
    azure_account: str | None = None
    azure_container: str | None = None
    azure_prefix: str = ""
    azure_endpoint: str | None = None
    azure_connection_string: str | None = None

    # AWS S3 (and S3-compatible) settings
    aws_bucket: str | None = None
    aws_region: str = "us-east-1"
    aws_prefix: str = ""
    aws_endpoint_url: str | None = None
    aws_path_style: bool = False

    auth: OnlineAuthConfig = Field(default_factory=OnlineAuthConfig)
    auto_update: AutoUpdateConfig = Field(default_factory=AutoUpdateConfig)
    fallback_to_bundled_payload: bool = False
    prefer_online_over_bundled: bool = False
    allow_user_connection_override: bool = False

    @model_validator(mode="after")
    def _validate_provider_fields(self) -> OnlineConfig:
        if not self.enabled:
            return self
        prov = self.provider
        if prov in ("https", "http", "url"):
            if not self.url or not self.url.strip():
                raise ValueError(f"online.url is required when online.provider='{prov}'.")
            low_url = self.url.strip().lower()
            if low_url.startswith("http://") and not self.allow_insecure_http:
                raise ValueError(
                    "Refusing insecure http:// online.url without online.allow_insecure_http=true."
                )
            if not (low_url.startswith("https://") or low_url.startswith("http://")):
                raise ValueError(f"online.url must use https:// or http:// (got: {self.url!r}).")
        elif prov in ("ftp", "ftps", "sftp"):
            if not self.host or not self.host.strip():
                raise ValueError(f"online.host is required when online.provider='{prov}'.")
        elif prov == "azure_blob":
            has_conn = bool(self.azure_connection_string and self.azure_connection_string.strip())
            has_acct = bool(self.azure_account and self.azure_account.strip() and self.azure_container and self.azure_container.strip())
            has_endpt = bool(self.azure_endpoint and self.azure_endpoint.strip())
            if not (has_conn or has_acct or has_endpt):
                raise ValueError(
                    "azure_blob provider requires azure_connection_string, azure_account+azure_container, or azure_endpoint."
                )
        elif prov == "aws_s3":
            if not self.aws_bucket or not self.aws_bucket.strip():
                raise ValueError("online.aws_bucket is required when online.provider='aws_s3'.")
        return self


class PackWrxManifest(BaseModel):
    """Root PackWrx installer manifest schema (schema_version = 1)."""

    model_config = ConfigDict(extra="allow")

    schema_version: int = Field(default=1, ge=1, le=1)
    app: AppMetadata
    payload: PayloadConfig
    install: InstallConfig = Field(default_factory=InstallConfig)
    packages: list[PackageComponent] = Field(default_factory=list)
    dependencies: list[DependencyRule] = Field(default_factory=list)
    theme: ThemeConfig = Field(default_factory=ThemeConfig)
    branding: BrandingConfig = Field(default_factory=BrandingConfig)
    custom_pages: list[CustomPageConfig] = Field(default_factory=list)
    hooks: HooksConfig = Field(default_factory=HooksConfig)
    uninstaller: UninstallerConfig = Field(default_factory=UninstallerConfig)
    online: OnlineConfig = Field(default_factory=OnlineConfig)

    @classmethod
    def from_file(cls, path: str | Path) -> PackWrxManifest:
        raw = Path(path).read_text(encoding="utf-8-sig")
        data = json.loads(raw)
        return cls.model_validate(data)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.model_dump(mode="json"), indent=indent) + "\n"
