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


def _collect_secret_env_keys(args: list[str]) -> list[str]:
    secret_keys: list[str] = []
    for idx, tok in enumerate(args):
        for flag in ("--remote-pass-env", "--remote-key-env"):
            if tok == flag and idx + 1 < len(args):
                secret_keys.append(args[idx + 1])
            elif tok.startswith(f"{flag}="):
                secret_keys.append(tok.split("=", 1)[1])
    return list(dict.fromkeys(k for k in secret_keys if k and os.environ.get(k)))


def _write_temp_env_file(secret_keys: list[str]) -> Path:
    import json

    fd, tmp_name = tempfile.mkstemp(prefix="packwrx-env-", suffix=".json")
    os.close(fd)
    env_file = Path(tmp_name)
    if os.name != "nt":
        os.chmod(env_file, 0o600)
    else:
        # Restrict ACL to the current user where icacls is available (best effort).
        user = os.environ.get("USERNAME") or ""
        if user:
            domain = os.environ.get("USERDOMAIN") or ""
            principal = f"{domain}\\{user}" if domain else user
            try:
                subprocess.run(
                    ["icacls", str(env_file), "/inheritance:r", "/grant:r", f"{principal}:(R,W)"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError:
                pass
    payload = {k: os.environ[k] for k in secret_keys if k in os.environ}
    env_file.write_text(json.dumps(payload), encoding="utf-8")
    return env_file


def load_elevated_env_file(env_file: str | None, args: Any) -> None:
    """Safely load allowlisted secret env keys from an elevated-relaunch temp handoff file."""
    if not env_file:
        return
    if not getattr(args, "elevated_relaunch", False):
        return
    import json

    env_p = Path(env_file).resolve()
    temp_root = Path(tempfile.gettempdir()).resolve()
    if env_p.parent != temp_root or not env_p.name.startswith("packwrx-env-"):
        return

    allowed_keys = {
        k
        for k in (
            getattr(args, "remote_pass_env", None),
            getattr(args, "remote_key_env", None),
        )
        if isinstance(k, str) and k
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

        if sei.hProcess:
            try:
                kernel32.WaitForSingleObject(sei.hProcess, INFINITE)
                exit_code = wintypes.DWORD(1)
                if kernel32.GetExitCodeProcess(sei.hProcess, ctypes.byref(exit_code)):
                    return int(exit_code.value)
                return 0
            finally:
                kernel32.CloseHandle(sei.hProcess)
                if env_file_win is not None:
                    try:
                        env_file_win.unlink(missing_ok=True)
                    except OSError:
                        pass
        return 0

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
