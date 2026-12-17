"""Pydantic v2 schema definitions for PackWrx installer manifests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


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

    @model_validator(mode="after")
    def _ensure_source_or_archive(self) -> PayloadConfig:
        # Both may be omitted in manifest template if supplied via CLI --source-dir / --archive at build time.
        return self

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
    scope: Literal["user", "machine"] = Field(default="user")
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

    @classmethod
    def from_file(cls, path: str | Path) -> PackWrxManifest:
        raw = Path(path).read_text(encoding="utf-8-sig")
        data = json.loads(raw)
        return cls.model_validate(data)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.model_dump(mode="json"), indent=indent) + "\n"
