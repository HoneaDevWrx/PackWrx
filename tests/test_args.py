"""Tests for PackWrx runtime CLI flag parsing (GNU + legacy Inno compatibility)."""

from __future__ import annotations

from packwrx.engine.args import parse_runtime_args


def test_modern_silent_autoupdate_flags() -> None:
    args = parse_runtime_args(["--silent", "--autoupdate", "--close-apps", "--no-restart", "--dir", "C:\\Apps\\Test"])
    assert args.silent is True
    assert args.autoupdate is True
    assert args.close_apps is True
    assert args.no_restart is True
    assert args.install_dir == "C:\\Apps\\Test"


def test_legacy_inno_autoupdate_flags_supported() -> None:
    args = parse_runtime_args(["/SILENT", "/CLOSEAPPLICATIONS", "/NORESTART", "/HDW_AUTOUPDATE", "/DIR=D:\\Tools\\App"])
    assert args.silent is True
    assert args.close_apps is True
    assert args.no_restart is True
    assert args.autoupdate is True
    assert args.install_dir == "D:\\Tools\\App"
