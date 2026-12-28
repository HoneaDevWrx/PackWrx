"""Cross-platform OS integration: shortcuts, PATH, Windows Registry, Linux .desktop, and process closing."""

from __future__ import annotations

import base64
import ctypes
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import psutil

from packwrx.schema.manifest import PackWrxManifest


def slugify(value: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return s or "app"


def expand_install_dir(template: str, manifest: PackWrxManifest, platform_name: str | None = None) -> Path:
    """Resolve install path template tokens into an absolute Path."""
    plat = platform_name or ("windows" if os.name == "nt" else "linux")
    app_name = manifest.app.name
    app_slug = slugify(app_name)

    if plat == "windows":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        prog_files = os.environ.get("ProgramFiles") or "C:\\Program Files"
        prog_data = os.environ.get("ProgramData") or "C:\\ProgramData"
        user_prof = os.environ.get("USERPROFILE") or str(Path.home())
        resolved = (
            template.replace("{localappdata}", local_app)
            .replace("{programfiles}", prog_files)
            .replace("{programdata}", prog_data)
            .replace("{userprofile}", user_prof)
            .replace("{home}", user_prof)
            .replace("{app_name}", app_name)
            .replace("{app_slug}", app_slug)
        )
        return Path(os.path.expandvars(resolved)).expanduser()

    home = str(Path.home())
    resolved = (
        template.replace("{home}", home)
        .replace("{app_name}", app_name)
        .replace("{app_slug}", app_slug)
    )
    return Path(os.path.expandvars(resolved)).expanduser()


def default_install_dir(
    manifest: PackWrxManifest,
    platform_name: str | None = None,
    scope: str | None = None,
) -> Path:
    plat = platform_name or ("windows" if os.name == "nt" else "linux")
    eff_scope = scope or manifest.install.scope
    if eff_scope == "machine":
        if plat == "windows":
            user_default_tpl = "{localappdata}\\Programs\\{app_name}"
            if manifest.install.scope == "machine" and manifest.install.windows_default_dir != user_default_tpl:
                tpl = manifest.install.windows_default_dir
            else:
                tpl = manifest.install.windows_machine_default_dir
        else:
            linux_user_tpl = "~/.local/share/{app_slug}"
            if manifest.install.scope == "machine" and manifest.install.linux_default_dir != linux_user_tpl:
                tpl = manifest.install.linux_default_dir
            else:
                tpl = manifest.install.linux_machine_default_dir
    else:
        tpl = manifest.install.windows_default_dir if plat == "windows" else manifest.install.linux_default_dir
    return expand_install_dir(tpl, manifest, plat)


def _matching_processes(
    process_names: list[str],
    install_dir: Path | None = None,
) -> list[psutil.Process]:
    targets_lower = {Path(n).name.lower() for n in process_names if n.strip()}
    if not targets_lower and install_dir is None:
        return []

    my_pid = os.getpid()
    excluded_pids: set[int] = {my_pid, os.getppid(), 0, 4}
    try:
        for parent in psutil.Process(my_pid).parents():
            excluded_pids.add(parent.pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass

    resolved_install = install_dir.resolve() if install_dir else None
    matched: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            pid = proc.info["pid"]
            if pid in excluded_pids:
                continue
            pname = (proc.info.get("name") or "").lower()
            pexe_raw = proc.info.get("exe") or ""
            in_dir = False
            if resolved_install and pexe_raw:
                try:
                    pexe_path = Path(pexe_raw)
                    is_abs = pexe_path.is_absolute() and (
                        os.name != "nt" or bool(pexe_path.drive) or pexe_raw.startswith("\\\\")
                    )
                    if is_abs:
                        in_dir = pexe_path.resolve().is_relative_to(resolved_install)
                except (OSError, ValueError):
                    in_dir = False
            exe_name = Path(pexe_raw).name.lower() if pexe_raw else ""
            name_hit = pname in targets_lower or (exe_name in targets_lower if exe_name else False)
            if in_dir or name_hit:
                matched.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return matched


def _safe_wait_procs(procs: list[psutil.Process], timeout: float) -> list[psutil.Process]:
    """Wait for processes to exit without failing on AccessDenied/NoSuchProcess/ZombieProcess."""
    if not procs:
        return []
    try:
        _, alive = psutil.wait_procs(procs, timeout=timeout)
        return list(alive)
    except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
        alive: list[psutil.Process] = []
        deadline = time.monotonic() + max(0.0, timeout)
        for proc in procs:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except psutil.TimeoutExpired:
                alive.append(proc)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        return alive


def is_any_process_running(
    process_names: list[str],
    install_dir: Path | None = None,
) -> bool:
    """Return True if any target application process or binary under install_dir is currently running."""
    return bool(_matching_processes(process_names, install_dir=install_dir))


def close_running_processes(
    process_names: list[str],
    install_dir: Path | None = None,
    timeout_sec: float = 8.0,
    log_cb=None,
) -> None:
    """Gracefully close matching target processes before modifying files."""
    if not process_names and install_dir is None:
        return

    matched = _matching_processes(process_names, install_dir=install_dir)
    if not matched:
        return

    waitable: list[psutil.Process] = []
    for proc in matched:
        try:
            if log_cb:
                log_cb(f"Closing running process: {proc.name()} (PID {proc.pid})")
            proc.terminate()
            waitable.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass

    if not waitable:
        return

    alive = _safe_wait_procs(waitable, timeout=min(timeout_sec, 5.0))
    if alive:
        time.sleep(0.3)
        killable: list[psutil.Process] = []
        for proc in alive:
            try:
                if log_cb:
                    log_cb(f"Force stopping process: {proc.name()} (PID {proc.pid})")
                proc.kill()
                killable.append(proc)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass
        if killable:
            _safe_wait_procs(killable, timeout=3.0)


def _broadcast_windows_env_change() -> None:
    if os.name != "nt":
        return
    try:
        from ctypes import wintypes

        HWND_BROADCAST = 0xFFFF
        WM_SETTINGCHANGE = 0x001A
        SMTO_ABORTIFHUNG = 0x0002
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SendMessageTimeoutW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPCWSTR,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        user32.SendMessageTimeoutW.restype = ctypes.c_void_p
        res = ctypes.c_ulong(0)
        user32.SendMessageTimeoutW(
            HWND_BROADCAST,
            WM_SETTINGCHANGE,
            0,
            "Environment",
            SMTO_ABORTIFHUNG,
            2000,
            ctypes.byref(res),
        )
    except Exception:
        pass


def _windows_env_reg_location(scope: str) -> tuple[Any, str]:
    import winreg

    if scope == "machine":
        return (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        )
    return winreg.HKEY_CURRENT_USER, "Environment"


def add_windows_path(entries: list[Path], scope: str = "user") -> list[str]:
    """Append paths cleanly to Windows user (HKCU) or machine (HKLM) PATH and broadcast change."""
    if os.name != "nt" or not entries:
        return []
    import winreg

    hive, subkey = _windows_env_reg_location(scope)
    added: list[str] = []
    with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
        try:
            current_raw, reg_type = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            current_raw, reg_type = "", winreg.REG_EXPAND_SZ

        parts = [p.strip() for p in str(current_raw).split(";") if p.strip()]
        existing_norm = {p.rstrip("\\/").lower() for p in parts}
        changed = False
        for entry in entries:
            s = str(entry)
            norm = s.rstrip("\\/").lower()
            if not norm:
                continue
            added.append(s)
            if norm not in existing_norm:
                parts.append(s)
                existing_norm.add(norm)
                changed = True
        if changed:
            winreg.SetValueEx(
                key,
                "Path",
                0,
                reg_type if reg_type in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) else winreg.REG_EXPAND_SZ,
                ";".join(parts),
            )

    if changed:
        _broadcast_windows_env_change()
    return added


def remove_windows_path(entries: list[str], scope: str = "user") -> None:
    if os.name != "nt" or not entries:
        return
    import winreg

    remove_norms = {e.rstrip("\\/").lower() for e in entries if e.strip()}
    if not remove_norms:
        return
    hive, subkey = _windows_env_reg_location(scope)
    try:
        with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
            current_raw, reg_type = winreg.QueryValueEx(key, "Path")
            parts = [p.strip() for p in str(current_raw).split(";") if p.strip()]
            kept = [p for p in parts if p.rstrip("\\/").lower() not in remove_norms]
            if len(kept) != len(parts):
                winreg.SetValueEx(key, "Path", 0, reg_type, ";".join(kept))
                _broadcast_windows_env_change()
    except FileNotFoundError:
        pass


def add_windows_user_path(entries: list[Path]) -> list[str]:
    """Append paths cleanly to HKCU\\Environment\\Path and broadcast change."""
    return add_windows_path(entries, scope="user")


def remove_windows_user_path(entries: list[str]) -> None:
    remove_windows_path(entries, scope="user")


def create_windows_shortcut(
    lnk_path: Path,
    target_path: Path,
    working_dir: Path,
    description: str = "",
    icon_path: Path | None = None,
    arguments: str = "",
) -> Path:
    """Create a Windows .lnk shortcut via PowerShell WScript.Shell COM using Base64 EncodedCommand."""
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    ps = shutil.which("powershell") or "powershell.exe"

    def esc(val: str) -> str:
        return val.replace("\r", " ").replace("\n", " ").replace("'", "''")

    icon_stmt = f"$s.IconLocation = '{esc(str(icon_path))},0';" if icon_path and icon_path.exists() else ""
    args_stmt = f"$s.Arguments = '{esc(arguments)}';" if arguments else ""
    script = (
        "$w = New-Object -ComObject WScript.Shell; "
        f"$s = $w.CreateShortcut('{esc(str(lnk_path))}'); "
        f"$s.TargetPath = '{esc(str(target_path))}'; "
        f"$s.WorkingDirectory = '{esc(str(working_dir))}'; "
        f"$s.Description = '{esc(description)}'; "
        f"{args_stmt} "
        f"{icon_stmt} "
        "$s.Save()"
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    proc = subprocess.run(
        [ps, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Failed creating shortcut {lnk_path}: {proc.stderr.strip()}")
    return lnk_path


def register_windows_uninstall(
    manifest: PackWrxManifest,
    install_dir: Path,
    uninstaller_cmd: str,
    quiet_uninstall_cmd: str,
    display_icon: Path | None,
    estimated_kb: int,
    scope: str = "user",
    modify_cmd: str | None = None,
) -> str:
    """Write HKCU or HKLM Add/Remove Programs uninstall metadata and return the full registry subkey."""
    subkey = f"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{manifest.app.id}"
    prefix = "HKLM" if scope == "machine" else "HKCU"
    if os.name != "nt":
        return f"{prefix}\\{subkey}"

    import winreg

    hive = winreg.HKEY_LOCAL_MACHINE if scope == "machine" else winreg.HKEY_CURRENT_USER
    with winreg.CreateKey(hive, subkey) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, manifest.app.effective_display_name)
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, manifest.app.version)
        winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, manifest.app.publisher)
        winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(install_dir))
        winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, uninstaller_cmd)
        winreg.SetValueEx(key, "QuietUninstallString", 0, winreg.REG_SZ, quiet_uninstall_cmd)
        winreg.SetValueEx(key, "URLInfoAbout", 0, winreg.REG_SZ, manifest.app.publisher_url)
        if manifest.app.support_url:
            winreg.SetValueEx(key, "HelpLink", 0, winreg.REG_SZ, manifest.app.support_url)
        if manifest.app.updates_url:
            winreg.SetValueEx(key, "URLUpdateInfo", 0, winreg.REG_SZ, manifest.app.updates_url)
        if display_icon and display_icon.exists():
            winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, str(display_icon))
        winreg.SetValueEx(key, "EstimatedSize", 0, winreg.REG_DWORD, max(1, int(estimated_kb)))
        if modify_cmd:
            winreg.SetValueEx(key, "ModifyPath", 0, winreg.REG_SZ, modify_cmd)
            winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 0)
        else:
            winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
            try:
                winreg.DeleteValue(key, "ModifyPath")
            except FileNotFoundError:
                pass
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)

    return f"{prefix}\\{subkey}"


def unregister_windows_uninstall(registry_key: str) -> None:
    if os.name != "nt" or not registry_key:
        return
    import winreg

    upper = registry_key.upper()
    if upper.startswith("HKLM\\"):
        hive = winreg.HKEY_LOCAL_MACHINE
        subkey = registry_key[5:]
    elif upper.startswith("HKEY_LOCAL_MACHINE\\"):
        hive = winreg.HKEY_LOCAL_MACHINE
        subkey = registry_key[len("HKEY_LOCAL_MACHINE\\") :]
    elif upper.startswith("HKCU\\"):
        hive = winreg.HKEY_CURRENT_USER
        subkey = registry_key[5:]
    elif upper.startswith("HKEY_CURRENT_USER\\"):
        hive = winreg.HKEY_CURRENT_USER
        subkey = registry_key[len("HKEY_CURRENT_USER\\") :]
    else:
        hive = winreg.HKEY_CURRENT_USER
        subkey = registry_key
    try:
        winreg.DeleteKey(hive, subkey)
    except FileNotFoundError:
        pass


def cleanup_legacy_inno_files(install_dir: Path, log_cb=None) -> None:
    """Remove legacy Inno Setup unins* artifacts when upgrading in place to PackWrx."""
    for p in install_dir.glob("unins*"):
        if p.is_file():
            try:
                p.unlink()
                if log_cb:
                    log_cb(f"Removed legacy uninstaller file: {p.name}")
            except OSError:
                pass


def _escape_desktop_exec_arg(value: str, *, posix: bool = True) -> str:
    """Escape a single argument per FreeDesktop Desktop Entry Spec Exec= rules."""
    if posix:
        escaped = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("`", "\\`")
            .replace("$", "\\$")
            .replace("%", "%%")
        )
        specials = (" ", "\t", "\n", '"', "'", "\\", ">", "<", "~", "|", "&", ";", "$", "*", "?", "#", "(", ")", "`")
    else:
        escaped = (
            value.replace('"', '\\"')
            .replace("`", "\\`")
            .replace("$", "\\$")
            .replace("%", "%%")
        )
        specials = (" ", "\t", "\n", '"', "'", ">", "<", "~", "|", "&", ";", "$", "*", "?", "#", "(", ")", "`")
    if any(ch in value for ch in specials):
        return f'"{escaped}"'
    return escaped


def _sanitize_desktop_value(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ").strip()


def _profile_block_markers(app_id: str) -> tuple[str, str]:
    return f"# >>> packwrx:{app_id} >>>", f"# <<< packwrx:{app_id} <<<"


def install_linux_desktop_integration(
    manifest: PackWrxManifest,
    install_dir: Path,
    icon_source: Path | None,
    add_to_path: bool,
    log_cb=None,
    scope: str = "user",
    root_prefix: Path | None = None,
) -> tuple[list[str], list[str], str, str]:
    """Create Linux .desktop entry, hicolor icon, bin symlinks, and user/system PATH integration."""
    symlinks: list[str] = []
    path_entries: list[str] = []
    desktop_file_str = ""
    icon_file_str = ""

    if scope == "machine":
        base = root_prefix if root_prefix is not None else Path("/")
        bin_dir = base / "usr" / "local" / "bin"
        icons_base = base / "usr" / "share" / "icons" / "hicolor"
        apps_dir = base / "usr" / "share" / "applications"
    else:
        bin_dir = Path.home() / ".local" / "bin"
        icons_base = Path.home() / ".local" / "share" / "icons" / "hicolor"
        apps_dir = Path.home() / ".local" / "share" / "applications"

    bin_dir.mkdir(parents=True, exist_ok=True)
    link_by_target: dict[str, Path] = {}
    for link in manifest.install.linux_bin_symlinks:
        target = install_dir / link.target
        if target.exists():
            os.chmod(target, (target.stat().st_mode) | 0o755)
            link_path = bin_dir / Path(link.name).name
            if link_path.exists() or link_path.is_symlink():
                link_path.unlink()
            link_path.symlink_to(target)
            symlinks.append(str(link_path))
            link_by_target[str(target.resolve(strict=False))] = link_path
            if log_cb:
                log_cb(f"Created symlink {link_path} -> {target}")

    main_linux_rel = manifest.payload.executable_for_platform("linux")
    main_linux_path = install_dir / main_linux_rel
    if main_linux_path.is_file():
        os.chmod(main_linux_path, (main_linux_path.stat().st_mode) | 0o755)

    icon_name = manifest.app.id
    if main_linux_path.is_file() and icon_source and icon_source.is_file():
        ext = icon_source.suffix.lower()
        if ext == ".svg":
            icon_dest_dir = icons_base / "scalable" / "apps"
            icon_dest = icon_dest_dir / f"{icon_name}.svg"
        elif ext in (".png", ".jpg", ".jpeg"):
            icon_dest_dir = icons_base / "256x256" / "apps"
            target_ext = ".jpg" if ext in (".jpg", ".jpeg") else ".png"
            icon_dest = icon_dest_dir / f"{icon_name}{target_ext}"
        else:
            icon_dest_dir = None
            icon_dest = None
        if icon_dest_dir is not None and icon_dest is not None:
            icon_dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(icon_source, icon_dest)
            os.chmod(icon_dest, 0o644)
            icon_file_str = str(icon_dest)
            icon_name = icon_dest.stem

    if manifest.install.shortcuts.linux_desktop_entry and manifest.app.app_type == "gui" and main_linux_path.is_file():
        de = manifest.install.shortcuts.desktop_entry
        desktop_id = Path(de.desktop_id or manifest.app.id).name
        apps_dir.mkdir(parents=True, exist_ok=True)
        desktop_path = apps_dir / f"{desktop_id}.desktop"
        exec_target = link_by_target.get(str(main_linux_path.resolve(strict=False)), main_linux_path)
        exec_cmd = f"{_escape_desktop_exec_arg(str(exec_target), posix=(os.name != 'nt'))} %F"
        categories = ";".join(_sanitize_desktop_value(c) for c in de.categories if c.strip())
        if categories:
            categories += ";"
        lines = [
            "[Desktop Entry]",
            "Type=Application",
            "Version=1.0",
            f"Name={_sanitize_desktop_value(de.name or manifest.app.name)}",
            f"GenericName={_sanitize_desktop_value(de.generic_name or manifest.app.effective_display_name)}",
            f"Comment={_sanitize_desktop_value(de.comment or manifest.app.tagline or manifest.app.description)}",
            f"Exec={_sanitize_desktop_value(exec_cmd)}",
            f"Icon={_sanitize_desktop_value(icon_name)}",
            f"Terminal={'true' if de.terminal else 'false'}",
            f"Categories={categories}",
        ]
        if de.startup_wm_class:
            lines.append(f"StartupWMClass={_sanitize_desktop_value(de.startup_wm_class)}")
        desktop_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.chmod(desktop_path, 0o644)
        desktop_file_str = str(desktop_path)
        if log_cb:
            log_cb(f"Installed desktop entry: {desktop_path}")

    if add_to_path:
        subdirs = manifest.install.add_to_path.subdirs
        if subdirs:
            targets = [install_dir / s for s in subdirs if (install_dir / s).is_dir()]
        else:
            targets = [install_dir] if install_dir.is_dir() else []
        if scope == "machine" and targets:
            base = root_prefix if root_prefix is not None else Path("/")
            profile_d = base / "etc" / "profile.d"
            profile_d.mkdir(parents=True, exist_ok=True)
            profile_script = profile_d / f"packwrx-{slugify(manifest.app.id)}.sh"
            exports = "\n".join(
                f"export PATH={shlex.quote(str(t))}:\"$PATH\"" for t in targets
            )
            profile_script.write_text(
                f"# Added by PackWrx for {manifest.app.id}\n{exports}\n",
                encoding="utf-8",
            )
            os.chmod(profile_script, 0o644)
            path_entries.append(str(profile_script))
        elif scope != "machine" and (targets or symlinks):
            profile = Path.home() / ".profile"
            begin_m, end_m = _profile_block_markers(manifest.app.id)
            path_items: list[str] = []
            if symlinks:
                path_items.append(str(bin_dir))
            path_items.extend(str(t) for t in targets if t.resolve() != bin_dir.resolve())
            export_lines = "\n".join(f"export PATH={shlex.quote(p)}:\"$PATH\"" for p in path_items)
            new_block = f"{begin_m}\n{export_lines}\n{end_m}\n"
            existing = profile.read_text(encoding="utf-8") if profile.is_file() else ""
            b_idx = existing.find(begin_m)
            e_idx = existing.find(end_m, b_idx) if b_idx != -1 else -1
            if b_idx != -1 and e_idx != -1:
                e_end = e_idx + len(end_m)
                if e_end < len(existing) and existing[e_end : e_end + 1] == "\n":
                    e_end += 1
                updated = existing[:b_idx] + new_block + existing[e_end:]
                profile.write_text(updated, encoding="utf-8")
            else:
                with profile.open("a", encoding="utf-8") as f:
                    if existing and not existing.endswith("\n"):
                        f.write("\n")
                    f.write(f"\n{new_block}")
            path_entries.extend(path_items)

    if sys.platform == "linux":
        for cmd_parts in [
            ["update-desktop-database", str(apps_dir)],
            ["gtk-update-icon-cache", "-f", "-t", str(icons_base)],
        ]:
            exe = shutil.which(cmd_parts[0])
            if exe:
                subprocess.run([exe, *cmd_parts[1:]], capture_output=True, check=False)

    return symlinks, path_entries, desktop_file_str, icon_file_str


def remove_linux_path_integration(
    app_id: str,
    profile_files: list[str] | tuple[str, ...] = (),
    scope: str = "user",
    *,
    remove_user_profile_block: bool = True,
) -> None:
    """Remove PackWrx-managed ~/.profile marker block or /etc/profile.d scripts for an app."""
    for pf in profile_files:
        if not pf:
            continue
        p = Path(pf)
        if p.is_file() and p.name.startswith("packwrx-") and p.suffix == ".sh":
            try:
                p.unlink()
            except OSError:
                pass

    if scope == "user" and remove_user_profile_block:
        profile = Path.home() / ".profile"
        if profile.is_file():
            try:
                text = profile.read_text(encoding="utf-8")
                begin_m, end_m = _profile_block_markers(app_id)
                if begin_m in text and end_m in text:
                    cleaned = re.sub(
                        rf"\n?{re.escape(begin_m)}[\s\S]*?{re.escape(end_m)}\n?",
                        "\n",
                        text,
                    )
                    profile.write_text(cleaned.lstrip("\n"), encoding="utf-8")
            except OSError:
                pass
