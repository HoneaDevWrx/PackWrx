"""OS-native periodic update check scheduler (Windows Task Scheduler XML, Linux systemd timers / cron)."""

from __future__ import annotations

import getpass
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from packwrx.engine.os_integration import slugify
from packwrx.schema.manifest import PackWrxManifest


def windows_task_name(app_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", app_id)
    return f"\\PackWrx\\{safe}-Updater"


def build_windows_task_xml(
    exe_path: Path,
    arguments: str,
    interval_hours: int,
    check_on_logon: bool,
    scope: str,
    auto_mode: str,
) -> str:
    """Build a Windows Task Scheduler 1.2 XML definition (UTF-16 compatible)."""
    exe_esc = xml_escape(str(exe_path))
    args_esc = xml_escape(arguments)
    work_esc = xml_escape(str(exe_path.parent))
    interval_iso = f"PT{max(1, int(interval_hours))}H"

    logon_trigger = ""
    if check_on_logon:
        logon_trigger = """
    <LogonTrigger>
      <Enabled>true</Enabled>
      <Delay>PT2M</Delay>
    </LogonTrigger>"""

    # TimeTrigger starting at a fixed baseline with Repetition ensures periodic schedule works reliably
    time_trigger = f"""
    <TimeTrigger>
      <Repetition>
        <Interval>{interval_iso}</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>2026-01-01T09:00:00</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>"""

    if scope == "machine" and auto_mode == "auto":
        principal_block = """
  <Principals>
    <Principal id="Author">
      <UserId>S-1-5-18</UserId>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>"""
    elif scope == "machine":
        principal_block = """
  <Principals>
    <Principal id="Author">
      <GroupId>S-1-5-32-545</GroupId>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>"""
    else:
        cur_domain = os.environ.get("USERDOMAIN", "").strip()
        cur_user = (os.environ.get("USERNAME") or os.environ.get("USER") or "").strip()
        if not cur_user:
            try:
                cur_user = getpass.getuser().strip()
            except Exception:
                cur_user = ""
        uid_val = f"{cur_domain}\\{cur_user}" if (cur_domain and cur_user) else cur_user
        uid_xml = f"\n      <UserId>{xml_escape(uid_val)}</UserId>" if uid_val else ""
        if check_on_logon and uid_val:
            logon_trigger = f"""
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{xml_escape(uid_val)}</UserId>
      <Delay>PT2M</Delay>
    </LogonTrigger>"""
        principal_block = f"""
  <Principals>
    <Principal id="Author">{uid_xml}
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>"""

    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>PackWrx periodic update check</Description>
  </RegistrationInfo>
  <Triggers>{time_trigger}{logon_trigger}
  </Triggers>{principal_block}
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{exe_esc}</Command>
      <Arguments>{args_esc}</Arguments>
      <WorkingDirectory>{work_esc}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _linux_unit_base_name(manifest: PackWrxManifest) -> str:
    return f"packwrx-{slugify(manifest.app.id)}-updater"


def _cron_marker(app_id: str) -> str:
    return f"# packwrx-updater:{app_id}"


def register_update_scheduler(
    manifest: PackWrxManifest,
    install_dir: Path,
    updater_path: Path,
    scope: str = "user",
    platform_name: str | None = None,
    log_cb=None,
    linux_root_prefix: Path | None = None,
) -> tuple[str, list[str]]:
    """Register periodic OS-native update check schedule and return (task_name, created_files)."""
    plat = platform_name or ("windows" if os.name == "nt" else "linux")
    auto_cfg = manifest.online.auto_update
    if not auto_cfg.enabled:
        return "", []

    args_parts = ["--check-updates", "--scheduled", "--dir", str(install_dir)]
    if auto_cfg.mode == "notify":
        args_parts.append("--notify")

    if plat == "windows":
        task_name = windows_task_name(manifest.app.id)
        arg_str = subprocess.list2cmdline(args_parts)
        xml_content = build_windows_task_xml(
            exe_path=updater_path,
            arguments=arg_str,
            interval_hours=auto_cfg.interval_hours,
            check_on_logon=auto_cfg.check_on_logon,
            scope=scope,
            auto_mode=auto_cfg.mode,
        )
        if os.name != "nt":
            return task_name, []

        fd, tmp_xml = tempfile.mkstemp(prefix="packwrx-task-", suffix=".xml")
        os.close(fd)
        tmp_path = Path(tmp_xml)
        try:
            tmp_path.write_text(xml_content, encoding="utf-16")
            proc = subprocess.run(
                ["schtasks.exe", "/Create", "/TN", task_name, "/XML", str(tmp_path), "/F"],
                capture_output=True,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "").strip()
                if log_cb:
                    log_cb(f"Warning: could not register scheduled update task: {err}")
                return "", []
            if log_cb:
                log_cb(f"Registered scheduled update check task: {task_name}")
            return task_name, []
        finally:
            tmp_path.unlink(missing_ok=True)

    # Linux: systemd user/system timer with cron fallback; machine+notify uses XDG autostart
    # so desktop notifications run inside each signed-in user's graphical session.
    unit_base = _linux_unit_base_name(manifest)
    created_files: list[str] = []
    if scope == "machine" and getattr(auto_cfg, "mode", "notify") == "notify":
        from packwrx.engine.os_integration import _escape_desktop_exec_arg, _sanitize_desktop_value

        base = linux_root_prefix if linux_root_prefix is not None else Path("/")
        autostart_dir = base / "etc" / "xdg" / "autostart"
        autostart_dir.mkdir(parents=True, exist_ok=True)
        desktop_path = autostart_dir / f"{unit_base}.desktop"
        exec_cmd = " ".join(
            _escape_desktop_exec_arg(str(p), posix=(os.name != "nt")) for p in [updater_path, *args_parts]
        )
        safe_name = _sanitize_desktop_value(manifest.app.effective_display_name)
        desktop_text = "\n".join(
            [
                "[Desktop Entry]",
                "Type=Application",
                f"Name={safe_name} Update Notifier",
                f"Exec={_sanitize_desktop_value(exec_cmd)}",
                "Terminal=false",
                "NoDisplay=true",
                "X-GNOME-Autostart-enabled=true",
                "",
            ]
        )
        desktop_path.write_text(desktop_text, encoding="utf-8")
        if os.name != "nt":
            os.chmod(desktop_path, 0o644)
        created_files.append(str(desktop_path))
        if log_cb:
            log_cb(f"Registered Linux XDG autostart update notifier: {desktop_path}")
        return unit_base, created_files

    if scope == "machine":
        base = linux_root_prefix if linux_root_prefix is not None else Path("/")
        unit_dir = base / "etc" / "systemd" / "system"
    else:
        unit_dir = Path.home() / ".config" / "systemd" / "user"

    unit_dir.mkdir(parents=True, exist_ok=True)
    service_path = unit_dir / f"{unit_base}.service"
    timer_path = unit_dir / f"{unit_base}.timer"

    exec_cmd = " ".join(shlex.quote(str(p)) for p in [updater_path, *args_parts])
    service_text = "\n".join(
        [
            "[Unit]",
            f"Description=PackWrx Periodic Update Check for {manifest.app.effective_display_name}",
            "After=network-online.target",
            "",
            "[Service]",
            "Type=oneshot",
            f"ExecStart={exec_cmd}",
            "",
        ]
    )
    timer_lines = [
        "[Unit]",
        f"Description=Periodic Update Timer for {manifest.app.effective_display_name}",
        "",
        "[Timer]",
        f"OnActiveSec={auto_cfg.interval_hours}h",
        f"OnUnitActiveSec={auto_cfg.interval_hours}h",
        "Persistent=true",
    ]
    if auto_cfg.check_on_logon:
        timer_lines.append("OnStartupSec=2m")
    timer_lines.extend(["", "[Install]", "WantedBy=timers.target", ""])

    service_path.write_text(service_text, encoding="utf-8")
    timer_path.write_text("\n".join(timer_lines), encoding="utf-8")
    if os.name != "nt":
        os.chmod(service_path, 0o644)
        os.chmod(timer_path, 0o644)
    created_files.extend([str(service_path), str(timer_path)])

    systemd_enabled = False
    if linux_root_prefix is None and os.name != "nt":
        systemctl = shutil.which("systemctl")
        if systemctl:
            scope_flag = [] if scope == "machine" else ["--user"]
            r1 = subprocess.run([systemctl, *scope_flag, "daemon-reload"], capture_output=True, check=False)
            r2 = subprocess.run(
                [systemctl, *scope_flag, "enable", "--now", timer_path.name],
                capture_output=True,
                check=False,
            )
            systemd_enabled = r1.returncode == 0 and r2.returncode == 0
            if systemd_enabled and log_cb:
                log_cb(f"Enabled systemd update timer: {timer_path.name}")

    if not systemd_enabled:
        # Fallback to cron entry
        if auto_cfg.interval_hours < 24:
            cron_sched = f"0 */{max(1, auto_cfg.interval_hours)} * * *"
        else:
            day_step = min(28, max(1, auto_cfg.interval_hours // 24))
            cron_sched = f"0 0 */{day_step} * *"
        if scope == "machine":
            base = linux_root_prefix if linux_root_prefix is not None else Path("/")
            cron_d = base / "etc" / "cron.d"
            cron_d.mkdir(parents=True, exist_ok=True)
            cron_file = cron_d / f"packwrx-{slugify(manifest.app.id)}-updater"
            cron_file.write_text(
                f"{cron_sched} root {exec_cmd} >/dev/null 2>&1\n",
                encoding="utf-8",
            )
            if os.name != "nt":
                os.chmod(cron_file, 0o644)
            created_files.append(str(cron_file))
        elif linux_root_prefix is None and os.name != "nt":
            crontab_bin = shutil.which("crontab")
            if crontab_bin:
                cur = subprocess.run([crontab_bin, "-l"], capture_output=True, text=True, check=False)
                existing_lines = [
                    ln for ln in (cur.stdout or "").splitlines() if _cron_marker(manifest.app.id) not in ln
                ]
                existing_lines.append(f"{cron_sched} {exec_cmd} >/dev/null 2>&1 {_cron_marker(manifest.app.id)}")
                subprocess.run(
                    [crontab_bin, "-"],
                    input="\n".join(existing_lines) + "\n",
                    text=True,
                    capture_output=True,
                    check=False,
                )

    return "", created_files


def unregister_update_scheduler(
    app_id: str,
    task_name: str = "",
    scheduler_files: list[str] | tuple[str, ...] = (),
    scope: str = "user",
    platform_name: str | None = None,
    log_cb=None,
    *,
    allow_windows_fallback: bool = True,
    remove_user_cron: bool = True,
) -> None:
    """Remove periodic OS-native update task / systemd timer / cron entry."""
    plat = platform_name or ("windows" if os.name == "nt" else "linux")

    if plat == "windows":
        tn = task_name or (windows_task_name(app_id) if allow_windows_fallback else "")
        if os.name == "nt" and tn:
            subprocess.run(
                ["schtasks.exe", "/Delete", "/TN", tn, "/F"],
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
            )
            if log_cb:
                log_cb(f"Removed scheduled update task: {tn}")
        return

    if os.name != "nt":
        systemctl = shutil.which("systemctl")
        if systemctl:
            scope_flag = [] if scope == "machine" else ["--user"]
            for f_str in scheduler_files:
                if f_str.endswith(".timer"):
                    subprocess.run(
                        [systemctl, *scope_flag, "disable", "--now", Path(f_str).name],
                        capture_output=True,
                        check=False,
                    )

    for f_str in scheduler_files:
        if not f_str:
            continue
        p = Path(f_str)
        if p.is_file():
            try:
                p.unlink()
            except OSError:
                pass

    if os.name != "nt":
        systemctl = shutil.which("systemctl")
        if systemctl and any(str(f).endswith((".service", ".timer")) for f in scheduler_files):
            scope_flag = [] if scope == "machine" else ["--user"]
            subprocess.run([systemctl, *scope_flag, "daemon-reload"], capture_output=True, check=False)

        crontab_bin = shutil.which("crontab")
        if scope == "user" and remove_user_cron and crontab_bin:
            cur = subprocess.run([crontab_bin, "-l"], capture_output=True, text=True, check=False)
            if cur.returncode == 0 and _cron_marker(app_id) in (cur.stdout or ""):
                kept = [ln for ln in cur.stdout.splitlines() if _cron_marker(app_id) not in ln]
                subprocess.run(
                    [crontab_bin, "-"],
                    input=("\n".join(kept) + "\n") if kept else "",
                    text=True,
                    capture_output=True,
                    check=False,
                )
