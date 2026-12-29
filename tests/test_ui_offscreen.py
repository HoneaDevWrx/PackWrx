"""Offscreen PySide6 UI tests verifying wizard themes, custom pages, SVG assets, and screenshot capture."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel

from packwrx.engine.args import RuntimeArgs
from packwrx.schema.manifest import PackWrxManifest
from packwrx.themes.presets import THEME_PRESETS
from packwrx.ui.wizard import InstallerWizard


@pytest.mark.parametrize("preset", list(THEME_PRESETS.keys()))
def test_wizard_renders_all_presets_offscreen(tmp_path: Path, preset: str) -> None:
    app = QApplication.instance() or QApplication([])
    bundle = tmp_path / f"bundle_{preset}"
    (bundle / "assets").mkdir(parents=True)
    svg_src = Path(__file__).resolve().parents[1] / "examples" / "sample-app" / "logo.svg"
    (bundle / "assets" / "logo.svg").write_bytes(svg_src.read_bytes())

    manifest = PackWrxManifest.model_validate(
        {
            "app": {
                "id": f"com.example.{preset}",
                "name": f"App-{preset}",
                "version": "2026.12.16-1",
                "tagline": "Modern Installer UI",
                "highlights": ["Fast", "Modern"],
            },
            "payload": {"main_executable": "app.exe"},
            "theme": {"preset": preset},
            "branding": {"icon": "assets/logo.svg", "logo": "assets/logo.svg"},
            "custom_pages": [
                {
                    "id": "custom1",
                    "title": "Workspace",
                    "subtitle": "Configure",
                    "fields": [{"id": "opt1", "type": "checkbox", "label": "Enable integration", "default": True}],
                }
            ],
        }
    )
    wizard = InstallerWizard(manifest, bundle, RuntimeArgs())
    wizard.show()
    app.processEvents()

    assert wizard.stack.count() >= 4
    welcome_texts = [lbl.text() for lbl in wizard.welcome_page.findChildren(QLabel)]
    combined_welcome = "\n".join(welcome_texts)
    assert "WHAT'S INCLUDED" not in combined_welcome
    assert "✦" not in combined_welcome
    assert "Scope:" not in combined_welcome
    assert "Offline Bundle" not in combined_welcome
    assert "Online (" not in combined_welcome
    assert f"Install App-{preset}" in combined_welcome
    assert "PackWrxStyle" in type(app.style()).__name__
    # Navigate forward to custom page and collect values
    for i in range(wizard.stack.count() - 2):
        wizard.stack.setCurrentIndex(i)
        wizard._update_nav_buttons()
        app.processEvents()
    assert wizard._custom_pages[0].collect_values() == {"opt1": True}
    wizard.close()
    app.processEvents()
