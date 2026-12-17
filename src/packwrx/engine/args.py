"""Runtime command-line parser supporting both modern PackWrx flags and legacy Inno flags."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class RuntimeArgs:
    """Parsed installer/uninstaller runtime CLI options."""

    silent: bool = False
    autoupdate: bool = False
    close_apps: bool = False
    no_restart: bool = False
    no_launch: bool = False
    install_dir: str | None = None
    add_to_path: bool | None = None
    desktop_shortcut: bool | None = None
    uninstall: bool = False
    headless: bool = False
    capture_screenshots: str | None = None
    show_version: bool = False
    show_help: bool = False
    manifest_override: str | None = None


def parse_runtime_args(argv: list[str]) -> RuntimeArgs:
    """Parse runtime arguments (tolerates both GNU --flags and legacy Inno /FLAGS)."""
    parsed = RuntimeArgs()
    i = 0
    while i < len(argv):
        arg = argv[i]
        low = arg.lower()

        if low in ("--silent", "-s", "/silent", "/verysilent", "/sp-"):
            parsed.silent = True
        elif low in ("--autoupdate", "/hdw_autoupdate"):
            parsed.autoupdate = True
        elif low in ("--close-apps", "/closeapplications"):
            parsed.close_apps = True
        elif low in ("--no-restart", "/norestart"):
            parsed.no_restart = True
        elif low in ("--no-launch", "--skip-launch"):
            parsed.no_launch = True
        elif low in ("--uninstall", "/uninstall"):
            parsed.uninstall = True
        elif low in ("--headless", "--tui"):
            parsed.headless = True
        elif low in ("--add-to-path",):
            parsed.add_to_path = True
        elif low in ("--no-add-to-path", "--no-path"):
            parsed.add_to_path = False
        elif low in ("--desktop-shortcut",):
            parsed.desktop_shortcut = True
        elif low in ("--no-desktop-shortcut",):
            parsed.desktop_shortcut = False
        elif low in ("-v", "--version"):
            parsed.show_version = True
        elif low in ("-h", "--help", "/?"):
            parsed.show_help = True
        elif low.startswith("--dir="):
            parsed.install_dir = arg.split("=", 1)[1].strip('"')
        elif low.startswith("/dir="):
            parsed.install_dir = arg.split("=", 1)[1].strip('"')
        elif low == "--dir" and i + 1 < len(argv):
            i += 1
            parsed.install_dir = argv[i].strip('"')
        elif low.startswith("--capture-screenshots="):
            parsed.capture_screenshots = arg.split("=", 1)[1].strip('"')
        elif low == "--capture-screenshots" and i + 1 < len(argv):
            i += 1
            parsed.capture_screenshots = argv[i].strip('"')
        elif low.startswith("--manifest="):
            parsed.manifest_override = arg.split("=", 1)[1].strip('"')
        elif low == "--manifest" and i + 1 < len(argv):
            i += 1
            parsed.manifest_override = argv[i].strip('"')

        i += 1

    if parsed.autoupdate:
        parsed.close_apps = True
    if parsed.silent and not parsed.autoupdate:
        parsed.close_apps = True

    return parsed
