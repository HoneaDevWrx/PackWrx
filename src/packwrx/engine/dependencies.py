"""Pre-install dependency checks for PackWrx manifests."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from packwrx.schema.manifest import DependencyRule


@dataclass(slots=True)
class DependencyStatus:
    """Result of evaluating a single DependencyRule."""

    rule: DependencyRule
    satisfied: bool
    detected_detail: str
    skipped_for_platform: bool = False


def _parse_version_tuple(raw: str) -> tuple[int, ...]:
    nums = [int(m) for m in re.findall(r"\d+", raw)]
    return tuple(nums[:4])


def _version_gte(actual: str, minimum: str) -> bool:
    a = _parse_version_tuple(actual)
    b = _parse_version_tuple(minimum)
    if not a or not b:
        return True
    max_len = max(len(a), len(b))
    a_pad = a + (0,) * (max_len - len(a))
    b_pad = b + (0,) * (max_len - len(b))
    return a_pad >= b_pad


def _check_command(rule: DependencyRule) -> tuple[bool, str]:
    found = shutil.which(rule.target)
    if not found:
        return False, f"Command '{rule.target}' not found on PATH"

    if not rule.min_version and not rule.version_regex:
        return True, f"Found at {found}"

    try:
        proc = subprocess.run(
            [found, *rule.version_args],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            check=False,
        )
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        pattern = rule.version_regex or r"(\d+\.\d+(?:\.\d+)?)"
        m = re.search(pattern, out)
        if not m:
            return (rule.min_version is None), f"Found at {found} (version not parsed)"
        ver = m.group(1) if m.lastindex else m.group(0)
        if rule.min_version and not _version_gte(ver, rule.min_version):
            return False, f"Found {ver} at {found}; requires >= {rule.min_version}"
        return True, f"Found {ver} at {found}"
    except Exception as exc:
        return False, f"Failed running '{rule.target}': {exc}"


def _check_linux_lib(rule: DependencyRule) -> tuple[bool, str]:
    if sys.platform != "linux":
        return True, "Non-Linux platform"

    ldconfig = shutil.which("ldconfig") or "/sbin/ldconfig"
    if Path(ldconfig).is_file():
        try:
            proc = subprocess.run(
                [ldconfig, "-p"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if rule.target in (proc.stdout or ""):
                return True, f"Library '{rule.target}' present in ldconfig cache"
        except Exception:
            pass

    search_dirs = [
        "/usr/lib/x86_64-linux-gnu",
        "/usr/lib/aarch64-linux-gnu",
        "/usr/lib64",
        "/usr/lib",
        "/lib/x86_64-linux-gnu",
        "/lib64",
        "/lib",
    ]
    for d in search_dirs:
        p = Path(d)
        if p.is_dir() and any(p.glob(f"{rule.target}*")):
            return True, f"Library '{rule.target}' found in {d}"

    return False, f"Shared library '{rule.target}' not detected"


def _check_windows_registry(rule: DependencyRule) -> tuple[bool, str]:
    if os.name != "nt":
        return True, "Non-Windows platform"
    import winreg

    hive_map = {
        "HKCU": winreg.HKEY_CURRENT_USER,
        "HKEY_CURRENT_USER": winreg.HKEY_CURRENT_USER,
        "HKLM": winreg.HKEY_LOCAL_MACHINE,
        "HKEY_LOCAL_MACHINE": winreg.HKEY_LOCAL_MACHINE,
    }
    parts = rule.target.split("\\", 1)
    if len(parts) != 2 or parts[0].upper() not in hive_map:
        return False, f"Invalid registry path '{rule.target}'"
    hive = hive_map[parts[0].upper()]
    subkey = parts[1]
    try:
        with winreg.OpenKey(hive, subkey):
            return True, f"Registry key present: {rule.target}"
    except OSError:
        return False, f"Registry key missing: {rule.target}"


def evaluate_dependencies(
    rules: list[DependencyRule],
    platform_name: str | None = None,
) -> list[DependencyStatus]:
    """Evaluate all manifest dependency checks relevant to the current platform."""
    current = platform_name or ("windows" if os.name == "nt" else "linux")
    results: list[DependencyStatus] = []

    for rule in rules:
        if rule.platform != "all" and rule.platform != current:
            results.append(
                DependencyStatus(
                    rule=rule,
                    satisfied=True,
                    detected_detail="Not applicable on this OS",
                    skipped_for_platform=True,
                )
            )
            continue

        if rule.kind == "command":
            ok, detail = _check_command(rule)
        elif rule.kind == "env":
            val = os.environ.get(rule.target, "").strip()
            ok = bool(val)
            detail = f"Set ({rule.target})" if ok else f"Environment variable '{rule.target}' is not set"
        elif rule.kind == "linux_lib":
            ok, detail = _check_linux_lib(rule)
        elif rule.kind == "windows_registry":
            ok, detail = _check_windows_registry(rule)
        elif rule.kind == "python":
            try:
                __import__(rule.target)
                ok, detail = True, f"Python module '{rule.target}' available"
            except Exception:
                ok, detail = False, f"Python module '{rule.target}' missing"
        else:
            ok, detail = True, "Unknown check kind skipped"

        results.append(DependencyStatus(rule=rule, satisfied=ok, detected_detail=detail))

    return results
