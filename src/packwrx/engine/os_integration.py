"""Cross-platform OS integration: shortcuts, PATH, Windows Registry, Linux .desktop, and process closing."""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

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
        user_prof = os.environ.get("USERPROFILE") or str(Path.home())
        resolved = (
            template.replace("{localappdata}", local_app)
            .replace("{programfiles}", prog_files)
            .replace("{userprofile}", user_prof)
            .replace("{home}", user_prof)
            .replace("{app_name}", app_name)
            .replace("{app_slug}", app_slug)
        )
        return Path(os.path.expandvars(resolved)).expanduser()

    home = str(Path.home())
    resolved = (
        template.replace("{home}", home)
        .replace("~", home)
        .replace("{app_name}", app_name)
        .replace("{app_slug}", app_slug)
    )
    return Path(os.path.expandvars(resolved)).expanduser()


def default_install_dir(manifest: PackWrxManifest, platform_name: str | None = None) -> Path:
    plat = platform_name or ("windows" if os.name == "nt" else "linux")
    tpl = manifest.install.windows_default_dir if plat == "windows" else manifest.install.linux_default_dir
    return expand_install_dir(tpl, manifest, plat)


def close_running_processes(
    process_names: list[str],
    install_dir: Path | None = None,
    timeout_sec: float = 8.0,
    log_cb=None,
) -> None:
    """Gracefully close matching target processes before modifying files."""
    if not process_names and install_dir is None:
        return

    targets_lower = {Path(n).name.lower() for n in process_names if n.strip()}
    if not targets_lower and install_dir is None:
        return

    my_pid = os.getpid()
    parent_pid = os.getppid()
    resolved_install = str(install_dir.resolve()).lower() if install_dir else None

    matched: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            pid = proc.info["pid"]
            if pid in (my_pid, parent_pid, 0, 4):
                continue
            pname = (proc.info.get("name") or "").lower()
            pexe = (proc.info.get("exe") or "").lower()
            in_dir = bool(resolved_install and pexe and pexe.startswith(resolved_install))
            name_hit = pname in targets_lower or Path(pexe).name.lower() in targets_lower
            if in_dir or name_hit:
                matched.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not matched:
        return

    for proc in matched:
        try:
            if log_cb:
                log_cb(f"Closing running process: {proc.name()} (PID {proc.pid})")
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    _, alive = psutil.wait_procs(matched, timeout=min(timeout_sec, 5.0))
    if alive:
        time.sleep(0.3)
        for proc in alive:
            try:
                if log_cb:
                    log_cb(f"Force stopping process: {proc.name()} (PID {proc.pid})")
                proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        psutil.wait_procs(alive, timeout=3.0)


def _broadcast_windows_env_change() -> None:
    if os.name != "nt":
        return
    try:
        HWND_BROADCAST = 0xFFFF
        WM_SETTINGCHANGE = 0x001A
        SMTO_ABORTIFHUNG = 0x0002
        ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST,
            WM_SETTINGCHANGE,
            0,
            "Environment",
            SMTO_ABORTIFHUNG,
            2000,
            None,
        )
    except Exception:
        pass


def add_windows_user_path(entries: list[Path]) -> list[str]:
    """Append paths cleanly to HKCU\\Environment\\Path and broadcast change."""
    if os.name != "nt" or not entries:
        return []
    import winreg

    added: list[str] = []
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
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
            if norm and norm not in existing_norm:
                parts.append(s)
                existing_norm.add(norm)
                added.append(s)
                changed = True
        if changed:
            winreg.SetValueEx(key, "Path", 0, reg_type if reg_type in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) else winreg.REG_EXPAND_SZ, ";".join(parts))

    if added:
        _broadcast_windows_env_change()
    return added


def remove_windows_user_path(entries: list[str]) -> None:
    if os.name != "nt" or not entries:
        return
    import winreg

    remove_norms = {e.rstrip("\\/").lower() for e in entries if e.strip()}
    if not remove_norms:
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
            current_raw, reg_type = winreg.QueryValueEx(key, "Path")
            parts = [p.strip() for p in str(current_raw).split(";") if p.strip()]
            kept = [p for p in parts if p.rstrip("\\/").lower() not in remove_norms]
            if len(kept) != len(parts):
                winreg.SetValueEx(key, "Path", 0, reg_type, ";".join(kept))
                _broadcast_windows_env_change()
    except FileNotFoundError:
        pass


def create_windows_shortcut(
    lnk_path: Path,
    target_path: Path,
    working_dir: Path,
    description: str = "",
    icon_path: Path | None = None,
) -> Path:
    """Create a Windows .lnk shortcut via PowerShell WScript.Shell COM."""
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    ps = shutil.which("powershell") or "powershell.exe"

    def esc(val: str) -> str:
        return val.replace("'", "''")

    icon_stmt = f"$s.IconLocation = '{esc(str(icon_path))},0';" if icon_path and icon_path.exists() else ""
    script = (
        "$w = New-Object -ComObject WScript.Shell; "
        f"$s = $w.CreateShortcut('{esc(str(lnk_path))}'); "
        f"$s.TargetPath = '{esc(str(target_path))}'; "
        f"$s.WorkingDirectory = '{esc(str(working_dir))}'; "
        f"$s.Description = '{esc(description)}'; "
        f"{icon_stmt} "
        "$s.Save()"
    )
    proc = subprocess.run(
        [ps, "-NoProfile", "-NonInteractive", "-Command", script],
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
) -> str:
    """Write HKCU Add/Remove Programs uninstall metadata and return the full registry subkey."""
    subkey = f"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{manifest.app.id}"
    if os.name != "nt":
        return f"HKCU\\{subkey}"

    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, subkey) as key:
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
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)

    return f"HKCU\\{subkey}"


def unregister_windows_uninstall(registry_key: str) -> None:
    if os.name != "nt" or not registry_key:
        return
    import winreg

    subkey = registry_key
    if subkey.upper().startswith("HKCU\\"):
        subkey = subkey[5:]
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, subkey)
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


def install_linux_desktop_integration(
    manifest: PackWrxManifest,
    install_dir: Path,
    icon_source: Path | None,
    add_to_path: bool,
    log_cb=None,
) -> tuple[list[str], list[str], str, str]:
    """Create Linux .desktop entry, hicolor icon, ~/.local/bin symlinks, and optional ~/.profile PATH."""
    symlinks: list[str] = []
    path_entries: list[str] = []
    desktop_file_str = ""
    icon_file_str = ""

    local_bin = Path.home() / ".local" / "bin"
    local_bin.mkdir(parents=True, exist_ok=True)
    for link in manifest.install.linux_bin_symlinks:
        target = install_dir / link.target
        if target.exists():
            os.chmod(target, (target.stat().st_mode) | 0o755)
            link_path = local_bin / link.name
            if link_path.exists() or link_path.is_symlink():
                link_path.unlink()
            link_path.symlink_to(target)
            symlinks.append(str(link_path))
            if log_cb:
                log_cb(f"Created symlink {link_path} -> {target}")

    main_linux_rel = manifest.payload.executable_for_platform("linux")
    main_linux_path = install_dir / main_linux_rel
    if main_linux_path.is_file():
        os.chmod(main_linux_path, (main_linux_path.stat().st_mode) | 0o755)

    icon_name = manifest.app.id
    if icon_source and icon_source.is_file():
        ext = icon_source.suffix.lower()
        if ext == ".svg":
            icon_dest_dir = Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps"
            icon_dest = icon_dest_dir / f"{icon_name}.svg"
        else:
            icon_dest_dir = Path.home() / ".local" / "share" / "icons" / "hicolor" / "256x256" / "apps"
            icon_dest = icon_dest_dir / f"{icon_name}.png"
        icon_dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(icon_source, icon_dest)
        icon_file_str = str(icon_dest)
        icon_name = icon_dest.stem

    if manifest.install.shortcuts.linux_desktop_entry and manifest.app.app_type == "gui":
        de = manifest.install.shortcuts.desktop_entry
        desktop_id = de.desktop_id or manifest.app.id
        apps_dir = Path.home() / ".local" / "share" / "applications"
        apps_dir.mkdir(parents=True, exist_ok=True)
        desktop_path = apps_dir / f"{desktop_id}.desktop"
        exec_target = (
            local_bin / manifest.install.linux_bin_symlinks[0].name
            if manifest.install.linux_bin_symlinks
            else main_linux_path
        )
        exec_str = f'"{exec_target}"' if " " in str(exec_target) else str(exec_target)
        exec_cmd = f"{exec_str} %F"
        categories = ";".join(de.categories) + (";" if de.categories else "")
        lines = [
            "[Desktop Entry]",
            "Type=Application",
            "Version=1.0",
            f"Name={de.name or manifest.app.name}",
            f"GenericName={de.generic_name or manifest.app.effective_display_name}",
            f"Comment={de.comment or manifest.app.tagline or manifest.app.description}",
            f"Exec={exec_cmd}",
            f"Icon={icon_name}",
            f"Terminal={'true' if de.terminal else 'false'}",
            f"Categories={categories}",
        ]
        if de.startup_wm_class:
            lines.append(f"StartupWMClass={de.startup_wm_class}")
        desktop_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.chmod(desktop_path, 0o644)
        desktop_file_str = str(desktop_path)
        if log_cb:
            log_cb(f"Installed desktop entry: {desktop_path}")

    if add_to_path:
        profile = Path.home() / ".profile"
        marker = "# Added by PackWrx"
        export_line = 'export PATH="$HOME/.local/bin:$PATH"'
        existing = profile.read_text(encoding="utf-8") if profile.is_file() else ""
        if "$HOME/.local/bin" not in existing:
            with profile.open("a", encoding="utf-8") as f:
                if existing and not existing.endswith("\n"):
                    f.write("\n")
                f.write(f"\n{marker}\n{export_line}\n")
        path_entries.append(str(local_bin))

    if sys.platform == "linux":
        for tool, arg in [
            ("update-desktop-database", str(Path.home() / ".local" / "share" / "applications")),
            ("gtk-update-icon-cache", str(Path.home() / ".local" / "share" / "icons" / "hicolor")),
        ]:
            exe = shutil.which(tool)
            if exe:
                subprocess.run([exe, arg], capture_output=True, check=False)

    return symlinks, path_entries, desktop_file_str, icon_file_str
