"""Sample custom Python install hooks for PackWrx."""

from pathlib import Path
from packwrx.engine.hooks import InstallContext, PackWrxHooks


class SampleHooks(PackWrxHooks):
    def before_install(self, ctx: InstallContext) -> None:
        ctx.log("Running custom SampleHooks.before_install")

    def after_install(self, ctx: InstallContext) -> None:
        marker = ctx.install_dir / "hook-ran.txt"
        env_choice = ctx.custom_values.get("profile", "Standard")
        marker.write_text(f"profile={env_choice}\nversion={ctx.manifest.app.version}\n", encoding="utf-8")
        ctx.log(f"Wrote hook marker at {marker}")

    def before_uninstall(self, ctx: InstallContext) -> None:
        marker = ctx.install_dir / "hook-ran.txt"
        if marker.is_file():
            marker.unlink()
            ctx.log(f"Removed hook marker at {marker}")
