"""PackWrx modern Qt6 and headless terminal UI modules."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from packwrx.ui.headless import run_headless_installer, run_headless_uninstaller

if TYPE_CHECKING:
    from packwrx.ui.wizard import (
        InstallerWizard,
        UninstallerWizard,
        run_gui_installer,
        run_gui_uninstaller,
    )

_GUI_EXPORTS = frozenset(
    {
        "InstallerWizard",
        "UninstallerWizard",
        "run_gui_installer",
        "run_gui_uninstaller",
    }
)


def __getattr__(name: str) -> Any:
    if name in _GUI_EXPORTS:
        from packwrx.ui import wizard

        return getattr(wizard, name)
    raise AttributeError(f"module 'packwrx.ui' has no attribute {name!r}")


__all__ = [
    "InstallerWizard",
    "UninstallerWizard",
    "run_gui_installer",
    "run_gui_uninstaller",
    "run_headless_installer",
    "run_headless_uninstaller",
]
