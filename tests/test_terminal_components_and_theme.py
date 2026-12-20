"""Tests for neuralstudio theme preset, --list-components, and terminal component selection."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from packwrx.engine.args import parse_runtime_args
from packwrx.runtime.entry import main as entry_main
from packwrx.schema.manifest import PackWrxManifest
from packwrx.themes.presets import THEME_PRESETS, resolve_theme
from packwrx.ui.headless import (
    print_component_catalog,
    resolve_selected_components,
    run_headless_installer,
)


def _make_manifest(bundle_dir: Path) -> PackWrxManifest:
    payload_zip = bundle_dir / "payload.zip"
    with zipfile.ZipFile(payload_zip, "w") as zf:
        zf.writestr("engine/app-engine.exe", b"engine")

    cli_zip = bundle_dir / "cli.zip"
    with zipfile.ZipFile(cli_zip, "w") as zf:
        zf.writestr("cli/app-cli.exe", b"cli")

    gui_zip = bundle_dir / "gui.zip"
    with zipfile.ZipFile(gui_zip, "w") as zf:
        zf.writestr("studio/app-gui.exe", b"gui")

    return PackWrxManifest.model_validate(
        {
            "app": {
                "id": "com.honeadevwrx.test.neural",
                "name": "Neural Test",
                "version": "2026.12.19-1",
                "tagline": "Local-first C++20 AI engine",
                "description": "Modular AI workbench and CLI agent.",
                "highlights": [
                    "Fast C++20 engine",
                    "Interactive model canvas",
                    "CLI agent with tools",
                    "Modular install",
                    "Zero telemetry",
                ],
            },
            "payload": {
                "archive_path": "payload.zip",
                "main_executable": "studio/app-gui.exe",
            },
            "theme": {"preset": "neuralstudio"},
            "packages": [
                {
                    "id": "core-engine",
                    "name": "Core Engine",
                    "description": "Always installed runtime.",
                    "required": True,
                    "default_selected": True,
                },
                {
                    "id": "cli-agent",
                    "name": "CLI Agent",
                    "description": "Terminal agent.",
                    "default_selected": True,
                    "archive_path": "cli.zip",
                    "size_mb": 20,
                },
                {
                    "id": "studio-gui",
                    "name": "Studio GUI",
                    "description": "Desktop workbench.",
                    "default_selected": False,
                    "archive_path": "gui.zip",
                    "size_mb": 120,
                },
            ],
            "custom_pages": [
                {
                    "id": "privacy",
                    "title": "Privacy",
                    "subtitle": "Configure air-gap defaults.",
                    "fields": [
                        {
                            "id": "defaultAirgap",
                            "type": "checkbox",
                            "label": "Start in Air-Gap mode",
                            "default": True,
                        }
                    ],
                }
            ],
            "install": {
                "detect_existing_install": False,
                "shortcuts": {"start_menu": False, "desktop": False},
                "add_to_path": {"enabled": False},
                "launch_after_install": {"enabled": False},
            },
        }
    )


def test_neuralstudio_theme_preset() -> None:
    assert "neuralstudio" in THEME_PRESETS
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.ns", "name": "NS", "version": "2026.12.19-1"},
            "payload": {"main_executable": "ns.exe"},
            "theme": {"preset": "neuralstudio"},
        }
    )
    resolved = resolve_theme(manifest.theme)
    assert resolved.name == "neuralstudio"
    assert resolved.bg_primary == "#070C14"
    assert resolved.accent_primary == "#22D3EE"
    assert resolved.accent_secondary == "#10B981"


def test_parse_runtime_args_repeatable_components_and_list() -> None:
    parsed = parse_runtime_args(
        ["--list-components", "--components", "core-engine,cli-agent", "--components=studio-gui", "--skip-components", "a", "--skip-components=b"]
    )
    assert parsed.list_components is True
    assert parsed.components == ["core-engine", "cli-agent", "studio-gui"]
    assert parsed.skip_components == ["a", "b"]


def test_resolve_selected_components_tokens_and_validation(tmp_path: Path) -> None:
    manifest = _make_manifest(tmp_path)

    assert resolve_selected_components(manifest, ["all"], None, interactive=False) == {
        "core-engine",
        "cli-agent",
        "studio-gui",
    }
    assert resolve_selected_components(manifest, ["default"], None, interactive=False) == {
        "core-engine",
        "cli-agent",
    }
    assert resolve_selected_components(manifest, ["minimal"], None, interactive=False) == {"core-engine"}
    assert resolve_selected_components(manifest, ["none"], None, interactive=False) == {"core-engine"}
    assert resolve_selected_components(manifest, ["STUDIO-GUI"], None, interactive=False) == {
        "core-engine",
        "studio-gui",
    }
    assert resolve_selected_components(manifest, ["all"], ["core-engine", "studio-gui"], interactive=False) == {
        "core-engine",
        "cli-agent",
    }

    with pytest.raises(ValueError, match="Unknown component"):
        resolve_selected_components(manifest, ["does-not-exist"], None, interactive=False)
    with pytest.raises(ValueError, match="Unknown skip-component"):
        resolve_selected_components(manifest, None, ["nope"], interactive=False)


def test_resolve_selected_components_interactive_toggle(tmp_path: Path) -> None:
    manifest = _make_manifest(tmp_path)
    answers = iter(["1", "3", "2", ""])
    buf = io.StringIO()
    selected = resolve_selected_components(
        manifest,
        None,
        None,
        interactive=True,
        input_fn=lambda _prompt: next(answers),
        out=buf,
    )
    assert selected == {"core-engine", "studio-gui"}
    out = buf.getvalue()
    assert "required and cannot be deselected" in out

    answers_cancel = iter(["q"])
    with pytest.raises(KeyboardInterrupt):
        resolve_selected_components(
            manifest,
            None,
            None,
            interactive=True,
            input_fn=lambda _prompt: next(answers_cancel),
            out=io.StringIO(),
        )


def test_print_component_catalog_and_entry_list_components(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    manifest = _make_manifest(tmp_path)
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

    buf = io.StringIO()
    print_component_catalog(manifest, out=buf)
    txt = buf.getvalue()
    assert "Neural Test v2026.12.19-1" in txt
    assert "core-engine" in txt
    assert "cli-agent" in txt
    assert "studio-gui" in txt

    rc = entry_main(["--manifest", str(manifest_path), "--list-components"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "core-engine" in captured.out
    assert "studio-gui" in captured.out


def test_headless_installer_subset_unknown_and_custom_pages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    manifest = _make_manifest(bundle)
    dest = tmp_path / "install_cli_only"

    # Unknown component exits with code 2
    bad_args = parse_runtime_args(["--silent", "--dir", str(dest), "--components", "bogus"])
    assert run_headless_installer(manifest, bundle, bad_args, silent=True) == 2

    # Interactive headless prints overview, accepts toggle input and custom page default
    answers = iter(["", "n"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers))
    args = parse_runtime_args(["--headless", "--no-launch", "--dir", str(dest)])
    rc = run_headless_installer(manifest, bundle, args, silent=False)
    assert rc == 0
    out = capsys.readouterr().out
    assert "Local-first C++20 AI engine" in out
    assert "Zero telemetry" in out
    assert (dest / "engine" / "app-engine.exe").is_file()
    assert (dest / "cli" / "app-cli.exe").is_file()
    assert not (dest / "studio" / "app-gui.exe").exists()
