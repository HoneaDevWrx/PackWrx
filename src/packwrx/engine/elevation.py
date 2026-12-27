"""Cross-platform privilege elevation helpers (Windows UAC + Linux pkexec/sudo) and handoff state."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from packwrx.engine.security import seal_bundle_credentials, unseal_bundle_credentials
from packwrx.schema.manifest import PackWrxManifest


def is_elevated() -> bool:
    """Return True if the current process runs with Administrator (Windows) or root (POSIX) privileges."""
    if os.name == "nt":
        try:
            import ctypes

            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    geteuid = getattr(os, "geteuid", None)
    if callable(geteuid):
        return int(geteuid()) == 0
    return False


def is_dir_writable_by_current_user(path: Path) -> bool:
    """Check whether path (or its nearest existing ancestor) is writable by the current user."""
    resolved = path.expanduser().resolve()
    probe = resolved
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    if not probe.exists():
        return False
    if os.name == "nt":
        if not os.access(probe, os.W_OK):
            return False
        # Verify ACL writeability directly without touching protected dirs unless access check passes
        try:
            fd, tmp = tempfile.mkstemp(prefix=".packwrx-wcheck-", dir=str(probe))
            os.close(fd)
            Path(tmp).unlink(missing_ok=True)
            return True
        except OSError:
            return False
    return os.access(probe, os.W_OK | os.X_OK)


def requires_elevation(
    manifest: PackWrxManifest,
    scope: str,
    install_dir: Path | None = None,
    existing_scope: str | None = None,
) -> bool:
    """Determine whether the installation or uninstall operation requires elevated privileges."""
    if scope == "machine":
        return True
    if existing_scope == "machine":
        return True
    if manifest.install.require_elevation:
        return True
    if install_dir is not None and not is_dir_writable_by_current_user(install_dir):
        return True
    return False


def write_handoff_state(state: dict[str, Any], app_id: str) -> Path:
    """Persist wizard state + sealed runtime credentials to a private temp file for elevated handoff."""
    fd, tmp_name = tempfile.mkstemp(prefix="packwrx-handoff-", suffix=".seal")
    os.close(fd)
    path = Path(tmp_name)
    if os.name != "nt":
        os.chmod(path, 0o600)
    sealed = seal_bundle_credentials(state, app_id)
    path.write_bytes(sealed)
    return path


def consume_handoff_state(path: str | Path, app_id: str) -> dict[str, Any]:
    """Read and immediately delete an elevated handoff state file."""
    p = Path(path)
    try:
        raw = p.read_bytes()
        data = unseal_bundle_credentials(raw, app_id)
        if not isinstance(data, dict):
            raise ValueError("Handoff state payload is not a JSON object.")
        return data
    finally:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _is_safe_secret_env_name(name: str) -> bool:
    import re

    if not name or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        return False
    upper = name.upper()
    if upper in {
        "PATH",
        "PATHEXT",
        "COMSPEC",
        "IFS",
        "ENV",
        "BASH_ENV",
        "NODE_OPTIONS",
        "NODE_PATH",
        "PROMPT_COMMAND",
        "SHELLOPTS",
        "PS4",
        "PSMODULEPATH",
        "OPENSSL_CONF",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "GIT_SSH_COMMAND",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "TMPDIR",
        "JAVA_TOOL_OPTIONS",
        "_JAVA_OPTIONS",
        "CLASSPATH",
    }:
        return False
    if upper.startswith(("LD_", "DYLD_", "PYTHON", "PERL", "RUBY", "QT_", "QML2_", "DOTNET_", "COR_", "CORECLR_")):
        return False
    return True


def _windows_system32_exe(exe_name: str) -> str:
    sys_root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
    candidate = sys_root / "System32" / exe_name
    return str(candidate) if candidate.is_file() else exe_name


def _resolve_windows_user_sid() -> str | None:
    import csv
    import re

    try:
        proc = subprocess.run(
            [_windows_system32_exe("whoami.exe"), "/user", "/fo", "csv", "/nh"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0 and proc.stdout:
            lines = proc.stdout.strip().splitlines()
            if lines:
                parts = next(csv.reader([lines[0]]), [])
                if len(parts) >= 2:
                    sid = parts[-1].strip()
                    if re.fullmatch(r"S-1-\d+(?:-\d+)+", sid):
                        return sid
    except OSError:
        pass
    return None


def _collect_secret_env_keys(args: list[str]) -> list[str]:
    last_by_flag: dict[str, str] = {}
    i = 0
    while i < len(args):
        tok = args[i]
        low = tok.lower()
        matched_flag = False
        for flag in ("--remote-pass-env", "--remote-key-env"):
            if low == flag and i + 1 < len(args):
                last_by_flag[flag] = args[i + 1].strip().strip('"')
                i += 2
                matched_flag = True
                break
            if low.startswith(f"{flag}="):
                last_by_flag[flag] = tok.split("=", 1)[1].strip().strip('"')
                i += 1
                matched_flag = True
                break
        if matched_flag:
            continue
        # Skip value token of common two-arg flags so flag values cannot masquerade as secret-env flags.
        if low in {"--remote-user", "--env-file", "--dir", "--scope", "--resume-state", "--components"} and i + 1 < len(args):
            i += 2
            continue
        i += 1
    return list(
        dict.fromkeys(
            k for k in last_by_flag.values() if _is_safe_secret_env_name(k) and os.environ.get(k)
        )
    )


def _write_temp_env_file(secret_keys: list[str]) -> Path:
    import json

    fd, tmp_name = tempfile.mkstemp(prefix="packwrx-env-", suffix=".json")
    os.close(fd)
    env_file = Path(tmp_name)
    try:
        if os.name != "nt":
            os.chmod(env_file, 0o600)
        else:
            user_sid = _resolve_windows_user_sid()
            grants: list[str] = []
            if user_sid:
                grants.extend(["/grant:r", f"*{user_sid}:(R,W)"])
            else:
                user = os.environ.get("USERNAME") or ""
                domain = os.environ.get("USERDOMAIN") or ""
                principal = f"{domain}\\{user}" if domain else user
                if not principal:
                    raise PermissionError("Cannot determine current Windows user to protect secret handoff file.")
                grants.extend(["/grant:r", f"{principal}:(R,W)"])
            # Also grant built-in Administrators read so over-the-shoulder UAC elevation can consume the handoff.
            grants.extend(["/grant:r", "*S-1-5-32-544:(R)"])
            proc = subprocess.run(
                [_windows_system32_exe("icacls.exe"), str(env_file), "/inheritance:r", *grants],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0:
                raise PermissionError(f"icacls failed (exit {proc.returncode}) while protecting secret handoff file.")
        payload = {k: os.environ[k] for k in secret_keys if _is_safe_secret_env_name(k) and k in os.environ}
        env_file.write_text(json.dumps(payload), encoding="utf-8")
        return env_file
    except Exception:
        try:
            env_file.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def load_elevated_env_file(env_file: str | None, args: Any) -> None:
    """Safely load allowlisted secret env keys from an elevated-relaunch temp handoff file."""
    if not env_file:
        return
    if not getattr(args, "elevated_relaunch", False):
        return
    import json
    import stat

    raw_p = Path(env_file)
    if raw_p.is_symlink():
        return
    env_p = raw_p.resolve()
    temp_root = Path(tempfile.gettempdir()).resolve()
    if not env_p.name.startswith("packwrx-env-") or env_p.suffix != ".json":
        return

    if os.name == "nt":
        in_allowed_temp = env_p.parent == temp_root
        if not in_allowed_temp and len(env_p.parents) == 6:
            # Support over-the-shoulder UAC elevation where elevated Admin has a different %TEMP%.
            in_allowed_temp = (
                env_p.drive.lower() == temp_root.drive.lower()
                and env_p.parent.name.lower() == "temp"
                and env_p.parents[1].name.lower() == "local"
                and env_p.parents[2].name.lower() == "appdata"
                and env_p.parents[4].name.lower() == "users"
            )
        if not in_allowed_temp or not env_p.is_file():
            return
    else:
        allowed_parents = {temp_root, Path("/tmp").resolve()}
        if env_p.parent not in allowed_parents:
            return
        allowed_uids = {0, os.getuid()}
        if os.getuid() == 0:
            for uid_env in ("PKEXEC_UID", "SUDO_UID"):
                raw_uid = (os.environ.get(uid_env) or "").strip()
                if raw_uid.isascii() and raw_uid.isdigit():
                    allowed_uids.add(int(raw_uid))
        try:
            st = env_p.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_uid not in allowed_uids or (st.st_mode & 0o077) != 0:
                return
        except OSError:
            return

    allowed_keys = {
        k
        for k in (
            getattr(args, "remote_pass_env", None),
            getattr(args, "remote_key_env", None),
        )
        if isinstance(k, str) and _is_safe_secret_env_name(k)
    }
    try:
        loaded = json.loads(env_p.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            for k, v in loaded.items():
                if isinstance(k, str) and isinstance(v, str) and k in allowed_keys:
                    os.environ[k] = v
    except Exception:
        pass
    finally:
        try:
            env_p.unlink(missing_ok=True)
        except OSError:
            pass


def relaunch_elevated(
    argv: list[str],
    gui_mode: bool = True,
    silent: bool = False,
    entry_module: str | None = None,
) -> int:
    """Re-launch the current PackWrx process with elevation (Windows UAC runas, Linux pkexec/sudo)."""
    if "--elevated-relaunch" in argv or os.environ.get("PACKWRX_ELEVATED_ATTEMPT") == "1":
        raise PermissionError(
            "Privilege elevation was already attempted but process is still not elevated."
        )

    relaunch_args = [a for a in argv if a != "--elevated-relaunch"]
    relaunch_args.append("--elevated-relaunch")

    secret_keys = _collect_secret_env_keys(relaunch_args)

    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        env_file_win: Path | None = None
        win_relaunch_args = list(relaunch_args)
        if secret_keys:
            env_file_win = _write_temp_env_file(secret_keys)
            win_relaunch_args.extend(["--env-file", str(env_file_win)])

        if getattr(sys, "frozen", False):
            exe = sys.executable
            params_list = win_relaunch_args
        else:
            exe = sys.executable
            mod = entry_module or "packwrx.runtime.entry"
            params_list = ["-m", mod, *win_relaunch_args]

        params_str = subprocess.list2cmdline(params_list)

        class SHELLEXECUTEINFOW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("fMask", ctypes.c_ulong),
                ("hwnd", wintypes.HWND),
                ("lpVerb", wintypes.LPCWSTR),
                ("lpFile", wintypes.LPCWSTR),
                ("lpParameters", wintypes.LPCWSTR),
                ("lpDirectory", wintypes.LPCWSTR),
                ("nShow", ctypes.c_int),
                ("hInstApp", wintypes.HINSTANCE),
                ("lpIDList", ctypes.c_void_p),
                ("lpClass", wintypes.LPCWSTR),
                ("hkeyClass", wintypes.HKEY),
                ("dwHotKey", wintypes.DWORD),
                ("hIconOrMonitor", wintypes.HANDLE),
                ("hProcess", wintypes.HANDLE),
            ]

        SEE_MASK_NOCLOSEPROCESS = 0x00000040
        SW_HIDE = 0
        SW_SHOWNORMAL = 1
        ERROR_CANCELLED = 1223
        INFINITE = 0xFFFFFFFF

        sei = SHELLEXECUTEINFOW()
        sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
        sei.fMask = SEE_MASK_NOCLOSEPROCESS
        sei.lpVerb = "runas"
        sei.lpFile = exe
        sei.lpParameters = params_str
        sei.lpDirectory = str(Path.cwd())
        sei.nShow = SW_HIDE if silent else SW_SHOWNORMAL

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
        shell32.ShellExecuteExW.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        ctypes.set_last_error(0)
        ok = shell32.ShellExecuteExW(ctypes.byref(sei))
        if not ok:
            if env_file_win is not None:
                try:
                    env_file_win.unlink(missing_ok=True)
                except OSError:
                    pass
            err = ctypes.get_last_error()
            if err == ERROR_CANCELLED:
                return ERROR_CANCELLED
            raise PermissionError(f"Windows UAC elevation failed (Win32 error {err}).")

        try:
            if sei.hProcess:
                try:
                    kernel32.WaitForSingleObject(sei.hProcess, INFINITE)
                    exit_code = wintypes.DWORD(1)
                    if kernel32.GetExitCodeProcess(sei.hProcess, ctypes.byref(exit_code)):
                        return int(exit_code.value)
                    return 0
                finally:
                    kernel32.CloseHandle(sei.hProcess)
            return 0
        finally:
            if env_file_win is not None:
                try:
                    env_file_win.unlink(missing_ok=True)
                except OSError:
                    pass

    # Linux / POSIX elevation via pkexec (GUI) or sudo (terminal/silent)
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, *relaunch_args]
    else:
        mod = entry_module or "packwrx.runtime.entry"
        cmd = [sys.executable, "-m", mod, *relaunch_args]

    passthrough_keys = [
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "XAUTHORITY",
        "XDG_RUNTIME_DIR",
        "QT_QPA_PLATFORM",
        "DBUS_SESSION_BUS_ADDRESS",
    ]
    # Collect secret env var names referenced by --remote-pass-env / --remote-key-env.
    # Never interpolate secret VALUES into pkexec/sudo argv (/proc/<pid>/cmdline, syslog).
    env_pairs = ["PACKWRX_ELEVATED_ATTEMPT=1"]
    for key in dict.fromkeys(passthrough_keys):
        val = os.environ.get(key)
        if val:
            env_pairs.append(f"{key}={val}")

    pkexec = shutil.which("pkexec")
    sudo = shutil.which("sudo")

    if gui_mode and pkexec:
        env_file: Path | None = None
        pk_cmd_args = list(relaunch_args)
        try:
            if secret_keys:
                env_file = _write_temp_env_file(secret_keys)
                pk_cmd_args.extend(["--env-file", str(env_file)])
            if getattr(sys, "frozen", False):
                pk_cmd = [sys.executable, *pk_cmd_args]
            else:
                mod = entry_module or "packwrx.runtime.entry"
                pk_cmd = [sys.executable, "-m", mod, *pk_cmd_args]
            proc = subprocess.run([pkexec, "env", *env_pairs, *pk_cmd], check=False)
            return int(proc.returncode)
        finally:
            if env_file is not None:
                try:
                    env_file.unlink(missing_ok=True)
                except OSError:
                    pass

    if sudo:
        sudo_cmd = ["sudo"]
        if silent or not sys.stdin.isatty():
            sudo_cmd.append("-n")
        if secret_keys:
            sudo_cmd.append(f"--preserve-env={','.join(secret_keys)}")
        sudo_cmd.extend(["env", *env_pairs, *cmd])
        proc = subprocess.run(sudo_cmd, check=False)
        return int(proc.returncode)

    raise PermissionError(
        "Administrator/root privileges are required for global installation, but neither pkexec nor sudo was found."
    )
