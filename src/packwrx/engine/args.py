"""Runtime command-line parser supporting both modern PackWrx flags and legacy Inno flags."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class RuntimeArgs:
    """Parsed installer/uninstaller/updater runtime CLI options."""

    silent: bool = False
    autoupdate: bool = False
    close_apps: bool = False
    no_restart: bool = False
    no_launch: bool = False
    install_dir: str | None = None
    add_to_path: bool | None = None
    desktop_shortcut: bool | None = None
    scope: str | None = None
    replace_existing: bool | None = None
    enable_auto_update: bool | None = None
    components: list[str] | None = None
    skip_components: list[str] | None = None
    list_components: bool = False
    uninstall: bool = False
    maintenance: bool = False
    modify_components: bool = False
    confirm_uninstall: bool = False
    headless: bool = False
    capture_screenshots: str | None = None
    show_version: bool = False
    show_help: bool = False
    manifest_override: str | None = None
    app_version: str | None = None
    detect_existing: bool | None = None

    # Updater / maintenance flags
    check_updates: bool = False
    apply_update: bool = False
    apply_framework_update: bool = False
    update_framework_only: bool = False
    update_ui: bool = False
    maintenance_view: str | None = None
    scheduled: bool = False
    notify: bool = False
    output_json: bool = False
    status: bool = False

    # Online authentication flags
    remote_user: str | None = None
    remote_pass_env: str | None = None
    remote_pass_stdin: bool = False
    remote_key_env: str | None = None

    # Elevation handoff flags
    resume_state: str | None = None
    env_file: str | None = None
    elevated_relaunch: bool = False

    # Validation / diagnostics
    unknown_args: list[str] = field(default_factory=list)
    parse_errors: list[str] = field(default_factory=list)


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
        elif low in ("--maintenance", "--modify", "/modify"):
            parsed.maintenance = True
        elif low in ("--modify-components",):
            parsed.modify_components = True
        elif low in ("--confirm-uninstall",):
            parsed.confirm_uninstall = True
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
        elif low in ("--all-users", "--global"):
            parsed.scope = "machine"
        elif low in ("--per-user",):
            parsed.scope = "user"
        elif low.startswith("--scope="):
            val = arg.split("=", 1)[1].strip('"').lower()
            if val in ("user", "machine"):
                parsed.scope = val
            else:
                parsed.parse_errors.append(f"Invalid --scope value '{val}'. Expected 'user' or 'machine'.")
        elif low == "--scope":
            if i + 1 >= len(argv):
                parsed.parse_errors.append("Missing value for --scope. Expected 'user' or 'machine'.")
            else:
                i += 1
                val = argv[i].strip('"').lower()
                if val in ("user", "machine"):
                    parsed.scope = val
                else:
                    parsed.parse_errors.append(f"Invalid --scope value '{val}'. Expected 'user' or 'machine'.")
        elif low in ("--replace-existing", "--yes", "-y"):
            parsed.replace_existing = True
        elif low in ("--no-replace",):
            parsed.replace_existing = False
        elif low in ("--auto-update",):
            parsed.enable_auto_update = True
        elif low in ("--no-auto-update",):
            parsed.enable_auto_update = False
        elif low in ("--list-components",):
            parsed.list_components = True
        elif low.startswith("--components="):
            raw_c = arg.split("=", 1)[1].strip('"')
            items = [x.strip() for x in raw_c.split(",") if x.strip()]
            if parsed.components is None:
                parsed.components = items
            else:
                parsed.components.extend(items)
        elif low == "--components":
            if i + 1 >= len(argv):
                parsed.parse_errors.append("Missing value for --components.")
            else:
                i += 1
                items = [x.strip() for x in argv[i].strip('"').split(",") if x.strip()]
                if parsed.components is None:
                    parsed.components = items
                else:
                    parsed.components.extend(items)
        elif low.startswith("--skip-components="):
            raw_c = arg.split("=", 1)[1].strip('"')
            items = [x.strip() for x in raw_c.split(",") if x.strip()]
            if parsed.skip_components is None:
                parsed.skip_components = items
            else:
                parsed.skip_components.extend(items)
        elif low == "--skip-components":
            if i + 1 >= len(argv):
                parsed.parse_errors.append("Missing value for --skip-components.")
            else:
                i += 1
                items = [x.strip() for x in argv[i].strip('"').split(",") if x.strip()]
                if parsed.skip_components is None:
                    parsed.skip_components = items
                else:
                    parsed.skip_components.extend(items)
        elif low in ("--check-updates",):
            parsed.check_updates = True
        elif low in ("--apply-update",):
            parsed.apply_update = True
        elif low in ("--apply-framework-update",):
            parsed.apply_framework_update = True
        elif low in ("--update-framework-only",):
            parsed.update_framework_only = True
        elif low in ("--update-ui",):
            parsed.update_ui = True
        elif low.startswith("--view="):
            val = arg.split("=", 1)[1].strip('"').lower()
            if val in ("home", "updates", "components", "uninstall"):
                parsed.maintenance_view = val
            else:
                parsed.parse_errors.append(
                    f"Invalid --view value '{val}'. Expected 'home', 'updates', 'components', or 'uninstall'."
                )
        elif low == "--view":
            if i + 1 >= len(argv):
                parsed.parse_errors.append(
                    "Missing value for --view. Expected 'home', 'updates', 'components', or 'uninstall'."
                )
            else:
                i += 1
                val = argv[i].strip('"').lower()
                if val in ("home", "updates", "components", "uninstall"):
                    parsed.maintenance_view = val
                else:
                    parsed.parse_errors.append(
                        f"Invalid --view value '{val}'. Expected 'home', 'updates', 'components', or 'uninstall'."
                    )
        elif low in ("--scheduled",):
            parsed.scheduled = True
        elif low in ("--notify",):
            parsed.notify = True
        elif low in ("--json",):
            parsed.output_json = True
        elif low in ("--status",):
            parsed.status = True
        elif low == "--remote-pass-stdin":
            parsed.remote_pass_stdin = True
        elif low.startswith("--remote-user="):
            parsed.remote_user = arg.split("=", 1)[1].strip('"')
        elif low == "--remote-user":
            if i + 1 >= len(argv):
                parsed.parse_errors.append("Missing value for --remote-user.")
            else:
                i += 1
                parsed.remote_user = argv[i].strip('"')
        elif low.startswith("--remote-pass-env="):
            parsed.remote_pass_env = arg.split("=", 1)[1].strip('"')
        elif low == "--remote-pass-env":
            if i + 1 >= len(argv):
                parsed.parse_errors.append("Missing value for --remote-pass-env.")
            else:
                i += 1
                parsed.remote_pass_env = argv[i].strip('"')
        elif low.startswith("--remote-key-env="):
            parsed.remote_key_env = arg.split("=", 1)[1].strip('"')
        elif low == "--remote-key-env":
            if i + 1 >= len(argv):
                parsed.parse_errors.append("Missing value for --remote-key-env.")
            else:
                i += 1
                parsed.remote_key_env = argv[i].strip('"')
        elif low.startswith("--resume-state="):
            parsed.resume_state = arg.split("=", 1)[1].strip('"')
        elif low == "--resume-state":
            if i + 1 >= len(argv):
                parsed.parse_errors.append("Missing value for --resume-state.")
            else:
                i += 1
                parsed.resume_state = argv[i].strip('"')
        elif low.startswith("--env-file="):
            parsed.env_file = arg.split("=", 1)[1].strip('"')
        elif low == "--env-file":
            if i + 1 >= len(argv):
                parsed.parse_errors.append("Missing value for --env-file.")
            else:
                i += 1
                parsed.env_file = argv[i].strip('"')
        elif low == "--elevated-relaunch":
            parsed.elevated_relaunch = True
        elif low in ("-v", "--version"):
            parsed.show_version = True
        elif low in ("-h", "--help", "/?"):
            parsed.show_help = True
        elif low.startswith("--dir=") or low.startswith("/dir="):
            parsed.install_dir = arg.split("=", 1)[1].strip('"')
        elif low == "--dir":
            if i + 1 >= len(argv):
                parsed.parse_errors.append("Missing value for --dir.")
            else:
                i += 1
                parsed.install_dir = argv[i].strip('"')
        elif low.startswith("--capture-screenshots="):
            parsed.capture_screenshots = arg.split("=", 1)[1].strip('"')
        elif low == "--capture-screenshots":
            if i + 1 >= len(argv):
                parsed.parse_errors.append("Missing value for --capture-screenshots.")
            else:
                i += 1
                parsed.capture_screenshots = argv[i].strip('"')
        elif low.startswith("--manifest="):
            parsed.manifest_override = arg.split("=", 1)[1].strip('"')
        elif low == "--manifest":
            if i + 1 >= len(argv):
                parsed.parse_errors.append("Missing value for --manifest.")
            else:
                i += 1
                parsed.manifest_override = argv[i].strip('"')
        elif low.startswith("--app-version="):
            parsed.app_version = arg.split("=", 1)[1].strip('"')
        elif low == "--app-version":
            if i + 1 >= len(argv):
                parsed.parse_errors.append("Missing value for --app-version.")
            else:
                i += 1
                parsed.app_version = argv[i].strip('"')
        elif low == "--no-detect-existing":
            parsed.detect_existing = False
        elif low == "--detect-existing":
            parsed.detect_existing = True
        else:
            parsed.unknown_args.append(arg)

        i += 1

    if parsed.autoupdate:
        parsed.close_apps = True
    if parsed.silent and not parsed.autoupdate:
        parsed.close_apps = True

    return parsed
