"""Tests for PackWrx manifest schema validation and loading."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from packwrx.schema.manifest import PackWrxManifest


def test_minimal_manifest_defaults() -> None:
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.app", "name": "Demo"},
            "payload": {"main_executable": "Demo.exe"},
        }
    )
    assert manifest.schema_version == 1
    assert manifest.app.effective_display_name == "Demo"
    assert manifest.theme.preset == "honeadevwrx"
    assert manifest.uninstaller.mode == "gui"
    assert manifest.install.scope == "user"


def test_invalid_archive_format_rejected() -> None:
    with pytest.raises(ValidationError):
        PackWrxManifest.model_validate(
            {
                "app": {"id": "com.example.app", "name": "Demo"},
                "payload": {"main_executable": "Demo.exe", "archive_format": "rar"},
            }
        )


def test_sample_manifest_parses_cleanly(tmp_path: Path) -> None:
    sample = Path(__file__).resolve().parents[1] / "examples" / "sample-app" / "packwrx.json"
    manifest = PackWrxManifest.from_file(sample)
    assert manifest.app.id == "com.honeadevwrx.sampleapp"
    assert manifest.theme.preset == "honeadevwrx"
    assert len(manifest.custom_pages) == 1
    roundtrip = PackWrxManifest.model_validate(json.loads(manifest.to_json()))
    assert roundtrip.app.version == manifest.app.version
