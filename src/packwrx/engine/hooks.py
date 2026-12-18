"""Install context and Python hook plugin loader for PackWrx."""

from __future__ import annotations

import importlib.util
import inspect
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packwrx.schema.manifest import PackWrxManifest


@dataclass
class InstallContext:
    """Mutable context passed into Python install/uninstall hooks and custom pages."""

    manifest: PackWrxManifest
    bundle_dir: Path
    install_dir: Path
    selected_components: set[str] = field(default_factory=set)
    custom_values: dict[str, Any] = field(default_factory=dict)
    is_silent: bool = False
    is_autoupdate: bool = False
    add_to_path: bool = False
    create_desktop_shortcut: bool = False
    platform: str = field(default_factory=lambda: "windows" if os.name == "nt" else "linux")
    scope: str = "user"
    enable_auto_update: bool = False
    replace_existing_confirmed: bool = False
    existing_installations: list[Any] = field(default_factory=list)
    remote_credentials: Any | None = None
    persist_remote_credentials: bool = True
    pre_downloaded_payload: Path | None = None
    pre_downloaded_components: dict[str, tuple[Path, str | None, str | None, str]] = field(default_factory=dict)
    log_callback: Callable[[str], None] | None = None
    progress_callback: Callable[[int, str], None] | None = None
    installed_files: list[str] = field(default_factory=list)

    def log(self, message: str) -> None:
        if self.log_callback:
            self.log_callback(message)

    def set_progress(self, percent: int, message: str = "") -> None:
        if self.progress_callback:
            self.progress_callback(max(0, min(100, percent)), message)


class PackWrxHooks:
    """Base class developers can subclass to customize PackWrx install/uninstall behavior."""

    def check_dependencies(self, ctx: InstallContext) -> list[dict[str, Any]]:
        """Optional hook returning extra dependency check dicts {name, satisfied, detail, required}."""
        return []

    def build_custom_pages(self, ctx: InstallContext) -> list[Any]:
        """Optional hook returning custom wizard pages (QWidget instances)."""
        return []

    def before_install(self, ctx: InstallContext) -> None:
        """Runs after closing target apps and before extracting payload archives."""

    def after_extract(self, ctx: InstallContext) -> None:
        """Runs right after payload and optional component extraction."""

    def after_install(self, ctx: InstallContext) -> None:
        """Runs after shortcuts, PATH, and receipts are written."""

    def before_uninstall(self, ctx: InstallContext) -> None:
        """Runs before removing files and OS integration during uninstall."""

    def after_uninstall(self, ctx: InstallContext) -> None:
        """Runs after files and OS integration have been removed."""


def load_hooks(
    manifest: PackWrxManifest,
    bundle_dir: Path,
) -> tuple[PackWrxHooks, Any | None]:
    """Load the user's hook module (if configured) and return (hooks_instance, python_module)."""
    script_rel = manifest.hooks.script
    if not script_rel:
        return PackWrxHooks(), None

    bundle_resolved = bundle_dir.resolve()
    candidates = [
        bundle_dir / "hooks" / Path(script_rel).name,
        bundle_dir / script_rel,
    ]
    if not getattr(sys, "frozen", False):
        candidates.append(Path(script_rel))
    script_path: Path | None = None
    for cand in candidates:
        try:
            resolved_cand = cand.resolve()
        except OSError:
            continue
        if getattr(sys, "frozen", False) and resolved_cand != bundle_resolved and bundle_resolved not in resolved_cand.parents:
            continue
        if resolved_cand.is_file():
            script_path = resolved_cand
            break
    if script_path is None:
        raise FileNotFoundError(f"Configured PackWrx hooks script not found: {script_rel}")

    spec = importlib.util.spec_from_file_location("packwrx_user_hooks", str(script_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load hooks module from {script_path}")

    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    requested_cls = manifest.hooks.class_name
    if requested_cls:
        cls = getattr(mod, requested_cls, None)
        if cls is None:
            raise AttributeError(f"Hooks class '{requested_cls}' not found in {script_path}")
        return cls(), mod

    # Auto-discover first PackWrxHooks subclass defined in module
    for _, obj in inspect.getmembers(mod, inspect.isclass):
        if obj is not PackWrxHooks and issubclass(obj, PackWrxHooks) and obj.__module__ == mod.__name__:
            return obj(), mod

    # Fallback: module-level functions adapter
    adapter = _ModuleFunctionHooksAdapter(mod)
    return adapter, mod


class _ModuleFunctionHooksAdapter(PackWrxHooks):
    """Allows simple top-level functions (def after_install(ctx): ...) without subclassing."""

    def __init__(self, mod: Any) -> None:
        self._mod = mod

    def _call(self, fn_name: str, ctx: InstallContext, default: Any = None) -> Any:
        fn = getattr(self._mod, fn_name, None)
        if callable(fn):
            return fn(ctx)
        return default

    def check_dependencies(self, ctx: InstallContext) -> list[dict[str, Any]]:
        return self._call("check_dependencies", ctx, []) or []

    def build_custom_pages(self, ctx: InstallContext) -> list[Any]:
        return self._call("build_custom_pages", ctx, []) or []

    def before_install(self, ctx: InstallContext) -> None:
        self._call("before_install", ctx)

    def after_extract(self, ctx: InstallContext) -> None:
        self._call("after_extract", ctx)

    def after_install(self, ctx: InstallContext) -> None:
        self._call("after_install", ctx)

    def before_uninstall(self, ctx: InstallContext) -> None:
        self._call("before_uninstall", ctx)

    def after_uninstall(self, ctx: InstallContext) -> None:
        self._call("after_uninstall", ctx)
