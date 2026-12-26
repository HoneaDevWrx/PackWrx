"""Custom PackWrx install/uninstall hooks for PackWrx itself."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from packwrx.engine.hooks import InstallContext, PackWrxHooks


class PackWrxSelfHooks(PackWrxHooks):
    def before_install(self, ctx: InstallContext) -> None:
        venv_dir = ctx.install_dir / ".venv"
        if venv_dir.is_dir():
            ctx.log("Refreshing existing PackWrx .venv environment...")
            shutil.rmtree(venv_dir, ignore_errors=True)

    def after_extract(self, ctx: InstallContext) -> None:
        if ctx.platform == "linux":
            launcher = ctx.install_dir / "bin" / "packwrx"
            if launcher.is_file():
                launcher.chmod(launcher.stat().st_mode | 0o755)

    def after_install(self, ctx: InstallContext) -> None:
        ctx.log(f"PackWrx {ctx.manifest.app.version} framework installed at {ctx.install_dir}.")
        ctx.log("Run 'packwrx doctor' or 'packwrx --version' in a new terminal to verify environment setup.")
        ctx.log("Note: On first run without an existing .venv, PackWrx provisions an isolated virtualenv automatically.")

    def before_uninstall(self, ctx: InstallContext) -> None:
        venv_dir = ctx.install_dir / ".venv"
        if venv_dir.is_dir():
            ctx.log("Removing PackWrx managed .venv environment...")
            shutil.rmtree(venv_dir, ignore_errors=True)
        # Also remove per-user fallback venv created when machine-scope install_dir is read-only.
        fallback_venv: Path | None = None
        if ctx.platform == "windows":
            local_app_data = os.environ.get("LOCALAPPDATA")
            if local_app_data:
                fallback_venv = Path(local_app_data) / "PackWrx" / "venv"
        else:
            xdg_data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
            fallback_venv = Path(xdg_data) / "packwrx" / "venv"
        if fallback_venv and fallback_venv.is_dir():
            ctx.log(f"Removing PackWrx per-user fallback environment at {fallback_venv}...")
            shutil.rmtree(fallback_venv, ignore_errors=True)
