"""Security primitives for PackWrx: path validation, secret redaction, credential sealing, and locking."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import ntpath
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Iterable
import urllib.parse

_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_ENV_PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

_SENSITIVE_QUERY_PARAMS = (
    "sig",
    "sv",
    "se",
    "st",
    "sp",
    "sr",
    "token",
    "access_token",
    "key",
    "password",
    "secret",
    "x-amz-signature",
    "x-amz-credential",
    "x-amz-security-token",
)

_BUNDLE_OBFUSCATION_PEPPER = b"PackWrx-Bundle-Seal-v1::HoneaDevWrx"


def windows_system32_exe(name: str) -> str:
    """Resolve a Windows System32 executable path safely, falling back to PATH."""
    sys_root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
    candidate = sys_root / "System32" / name
    if candidate.is_file():
        return str(candidate)
    return shutil.which(name) or name


def make_staging_dir(parent: str | Path, prefix: str = ".packwrx-tmp-") -> Path:
    """Create a unique staging directory that inherits parent NTFS ACLs on Windows.

    On Python 3.11.10+/3.12.4+/3.13+/3.14+, tempfile.mkdtemp() passes mode 0o700,
    which creates a protected DACL without BUILTIN\\Users:(RX) on Windows (CVE-2024-4030).
    Same-volume moves into C:\\Program Files preserve that restrictive DACL and prevent
    non-elevated users from launching installed apps. os.mkdir() without a mode uses
    the default NULL security descriptor so child objects inherit the parent ACL cleanly.
    """
    parent_path = Path(parent)
    parent_path.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        for _ in range(64):
            cand = parent_path / f"{prefix}{secrets.token_hex(6)}"
            try:
                os.mkdir(cand)
                return cand
            except FileExistsError:
                continue
        raise RuntimeError(f"Could not create unique staging directory under {parent_path}")
    return Path(tempfile.mkdtemp(dir=str(parent_path), prefix=prefix))


def is_safe_web_url(url: str | None) -> bool:
    """Return True only when url uses an explicit http or https scheme with a host."""
    if not url or not isinstance(url, str):
        return False
    stripped = url.strip()
    if not stripped or any(ch in stripped for ch in ("\r", "\n", "\x00")):
        return False
    parsed = urllib.parse.urlparse(stripped)
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def _norm_windows_path(value: str | Path) -> str:
    text = str(value).strip().replace("/", "\\")
    norm = ntpath.normpath(text)
    drive, tail = ntpath.splitdrive(norm)
    if drive and tail in ("", "\\"):
        return (drive + "\\").lower()
    return norm.rstrip("\\").lower()


def validate_safe_install_dir(path: str | Path, platform_name: str | None = None) -> Path:
    """Validate that an install directory is an explicit, non-destructive dedicated path."""
    raw = str(path).strip()
    if not raw or "\x00" in raw:
        raise ValueError("Install directory path is empty or contains invalid characters.")

    plat = platform_name or ("windows" if os.name == "nt" else "linux")

    if plat == "windows":
        win_raw = raw.replace("/", "\\")
        drive, _ = ntpath.splitdrive(win_raw)
        is_win_abs = bool(drive) or win_raw.startswith("\\\\")
        if os.name == "nt" or not is_win_abs:
            candidate = Path(raw).expanduser()
            resolved = candidate.resolve()
            if resolved == resolved.parent:
                raise ValueError(f"Refusing filesystem root as install directory: {resolved}")
            norm_str = _norm_windows_path(resolved)
        else:
            norm_str = _norm_windows_path(win_raw)
            d, t = ntpath.splitdrive(norm_str)
            if (d and t in ("", "\\")) or norm_str in ("\\", ""):
                raise ValueError(f"Refusing filesystem root as install directory: {raw}")
            resolved = Path(raw)

        forbidden = {
            _norm_windows_path(p)
            for p in (
                "C:\\Windows",
                "C:\\Windows\\System32",
                "C:\\Program Files",
                "C:\\Program Files (x86)",
                "C:\\Users",
                "C:\\ProgramData",
            )
        }
        for env_var in ("SYSTEMROOT", "WINDIR", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "USERPROFILE", "LOCALAPPDATA", "APPDATA"):
            val = os.environ.get(env_var)
            if val:
                forbidden.add(_norm_windows_path(Path(val).resolve() if os.name == "nt" else val))
        forbidden.add(_norm_windows_path(Path.home().resolve()))
        sys_roots = {"c:\\windows"}
        for v, d in (("SYSTEMROOT", "C:\\Windows"), ("WINDIR", "C:\\Windows")):
            val = os.environ.get(v) or d
            sys_roots.add(_norm_windows_path(Path(val).resolve() if os.name == "nt" else val))
        if norm_str in forbidden or any(norm_str.startswith(sr + "\\") for sr in sys_roots):
            raise ValueError(f"Refusing system or user root directory as install destination: {resolved}")
    else:
        candidate = Path(raw).expanduser()
        resolved = candidate.resolve()

        if resolved == resolved.parent:
            raise ValueError(f"Refusing filesystem root as install directory: {resolved}")

        norm_str = str(resolved).rstrip("\\/").lower()
        forbidden = {
            "/",
            "/bin",
            "/boot",
            "/dev",
            "/etc",
            "/home",
            "/lib",
            "/lib64",
            "/opt",
            "/proc",
            "/root",
            "/run",
            "/sbin",
            "/srv",
            "/sys",
            "/tmp",
            "/usr",
            "/usr/bin",
            "/usr/lib",
            "/usr/local",
            "/usr/local/bin",
            "/usr/local/share",
            "/usr/share",
            "/var",
            str(Path.home().resolve()).rstrip("/").lower(),
            str((Path.home() / ".local").resolve()).rstrip("/").lower(),
            str((Path.home() / ".local" / "share").resolve()).rstrip("/").lower(),
            str((Path.home() / ".local" / "bin").resolve()).rstrip("/").lower(),
        }
        protected_trees = ("/proc", "/sys", "/dev", "/boot")
        if norm_str in forbidden or any(norm_str.startswith(p + "/") for p in protected_trees):
            raise ValueError(f"Refusing system or user root directory as install destination: {resolved}")

    return resolved


def safe_subpath(root: Path, rel_path: str) -> Path:
    """Resolve rel_path strictly inside root, rejecting traversal, symlinks, drive prefixes, and reserved names."""
    if not rel_path or "\x00" in rel_path:
        raise ValueError(f"Invalid relative path: {rel_path!r}")

    normalized = rel_path.replace("\\", "/")
    if normalized.startswith("/") or (len(normalized) >= 2 and normalized[1] == ":"):
        raise ValueError(f"Unsafe absolute or drive-prefixed archive path: {rel_path}")

    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not parts:
        raise ValueError(f"Empty relative path: {rel_path!r}")

    for part in parts:
        if part == "..":
            raise ValueError(f"Unsafe path traversal detected: {rel_path}")
        stem = part.split(".", 1)[0].rstrip(" .").upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            raise ValueError(f"Unsafe Windows reserved filename in archive path: {rel_path}")

    resolved_root = root.resolve()
    cur = root
    for part in parts[:-1]:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"Refusing to traverse symlink directory inside install root: {cur}")

    target = root.joinpath(*parts)
    # Check target itself using parent.resolve() + name so symlinks at leaf can be unlinked before writing,
    # while ensuring the parent is strictly inside root.
    resolved_parent = target.parent.resolve()
    if resolved_parent != resolved_root and resolved_root not in resolved_parent.parents:
        raise ValueError(f"Archive entry escapes destination directory: {rel_path}")
    return target


def resolve_bundle_file(bundle_dir: Path, rel_or_abs: str | None) -> Path | None:
    """Resolve an asset or metadata file safely inside bundle_dir (with assets/ fallback)."""
    if not rel_or_abs:
        return None
    p = Path(rel_or_abs)
    if not p.is_absolute():
        for rel in (rel_or_abs, f"assets/{p.name}"):
            try:
                cand = safe_subpath(bundle_dir, rel)
            except ValueError:
                continue
            if cand.is_file():
                return cand
    else:
        resolved_root = bundle_dir.resolve()
        try:
            resolved_cand = p.resolve()
        except OSError:
            resolved_cand = p
        if (resolved_cand == resolved_root or resolved_root in resolved_cand.parents) and resolved_cand.is_file():
            return resolved_cand
    if not getattr(sys, "frozen", False):
        if p.is_file():
            return p
        try:
            rel_to_bundle = (bundle_dir / p).resolve()
            if rel_to_bundle.is_file():
                return rel_to_bundle
        except OSError:
            pass
    return None


def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub URLs, query tokens, headers, connection strings, and explicit secrets from diagnostic text."""
    if not text:
        return text

    out = text
    for secret in sorted({s for s in extra_secrets if s and len(s) >= 3}, key=len, reverse=True):
        out = out.replace(secret, "[REDACTED]")

    # Redact user:password@ inside URLs
    out = re.sub(r"(://[^:/@\s]+:)([^@/\s]+)(@)", r"\1[REDACTED]\3", out)

    # Redact sensitive query parameters
    param_alt = "|".join(re.escape(p) for p in _SENSITIVE_QUERY_PARAMS)
    out = re.sub(
        rf"(?i)([?&](?:{param_alt})=)([^&\s'\"]+)",
        r"\1[REDACTED]",
        out,
    )

    # Redact Azure connection string AccountKey / SharedAccessSignature
    out = re.sub(r"(?i)(AccountKey=)([^;\s'\"]+)", r"\1[REDACTED]", out)
    out = re.sub(r"(?i)(SharedAccessSignature=)([^;\s'\"]+)", r"\1[REDACTED]", out)

    # Redact Authorization / SharedKey / Bearer / X-API-Key header echoes
    out = re.sub(
        r"(?i)(Authorization\s*:\s*(?:Bearer|Basic|SharedKey|AWS4-HMAC-SHA256)\s+)([^\r\n]+)",
        r"\1[REDACTED]",
        out,
    )
    return out


def expand_env_placeholders(value: str | None) -> str | None:
    """Expand ${ENV_VAR} placeholders at build time, failing clearly if any referenced variable is unset."""
    if value is None:
        return None

    def _replace(match: re.Match[str]) -> str:
        var_name = match.group(1)
        env_val = os.environ.get(var_name)
        if not env_val:
            raise ValueError(
                f"Build-time secret placeholder '${{{var_name}}}' is not set or is empty in environment."
            )
        return env_val

    return _ENV_PLACEHOLDER_RE.sub(_replace, value)


def _derive_xor_stream(key: bytes, nonce: bytes, length: int) -> bytes:
    blocks = bytearray()
    counter = 0
    while len(blocks) < length:
        blocks.extend(hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest())
        counter += 1
    return bytes(blocks[:length])


def _seal_with_symmetric_key(plaintext: bytes, key: bytes, aad: bytes) -> bytes:
    nonce = secrets.token_bytes(16)
    enc_key = hmac.new(key, b"enc|" + aad, hashlib.sha256).digest()
    mac_key = hmac.new(key, b"mac|" + aad, hashlib.sha256).digest()
    stream = _derive_xor_stream(enc_key, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, aad + nonce + ciphertext, hashlib.sha256).digest()
    return base64.b64encode(b"PWX1" + nonce + tag + ciphertext)


def _unseal_with_symmetric_key(sealed_b64: bytes, key: bytes, aad: bytes) -> bytes:
    raw = base64.b64decode(sealed_b64)
    if len(raw) < 4 + 16 + 32 or not raw.startswith(b"PWX1"):
        raise ValueError("Invalid sealed credential payload.")
    nonce = raw[4:20]
    tag = raw[20:52]
    ciphertext = raw[52:]
    enc_key = hmac.new(key, b"enc|" + aad, hashlib.sha256).digest()
    mac_key = hmac.new(key, b"mac|" + aad, hashlib.sha256).digest()
    expected_tag = hmac.new(mac_key, aad + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Credential payload authentication tag verification failed.")
    stream = _derive_xor_stream(enc_key, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream))


def _posix_key_path(app_id: str, scope: str) -> Path:
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", app_id)
    if scope == "machine" and os.geteuid() == 0:  # type: ignore[attr-defined]
        return Path("/etc/packwrx/keys") / f"{safe_id}.key"
    return Path.home() / ".config" / "packwrx" / ".keys" / f"{safe_id}.key"


def _get_or_create_posix_key(app_id: str, scope: str, create: bool) -> bytes:
    key_path = _posix_key_path(app_id, scope)
    if key_path.is_file():
        return bytes.fromhex(key_path.read_text(encoding="utf-8").strip())
    if not create:
        raise FileNotFoundError(f"Credential key not found at {key_path}")
    key_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(key_path.parent, 0o700)
        except OSError:
            pass
    raw_key = secrets.token_bytes(32)
    tmp_path = key_path.with_suffix(".key.tmp")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, raw_key.hex().encode("ascii"))
    finally:
        os.close(fd)
    os.replace(tmp_path, key_path)
    return raw_key


def _dpapi_protect(data: bytes, entropy: bytes, machine_scope: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_buf = ctypes.create_string_buffer(data, len(data))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = DATA_BLOB(len(data), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_byte)))
    ent_blob = DATA_BLOB(len(entropy), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_byte)))
    out_blob = DATA_BLOB()

    flags = 0x01 | (0x04 if machine_scope else 0x00)  # CRYPTPROTECT_UI_FORBIDDEN | CRYPTPROTECT_LOCAL_MACHINE
    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "PackWrxCredentials",
        ctypes.byref(ent_blob),
        None,
        None,
        flags,
        ctypes.byref(out_blob),
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(cipher: bytes, entropy: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p,
        ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_buf = ctypes.create_string_buffer(cipher, len(cipher))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = DATA_BLOB(len(cipher), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_byte)))
    ent_blob = DATA_BLOB(len(entropy), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_byte)))
    out_blob = DATA_BLOB()

    flags = 0x01  # CRYPTPROTECT_UI_FORBIDDEN
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        flags,
        ctypes.byref(out_blob),
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def seal_secret_payload(data: dict[str, Any], scope: str, app_id: str) -> bytes:
    """Seal credential dictionary for persisted local storage (Win32 DPAPI on Windows, keyfile AEAD on POSIX)."""
    plaintext = json.dumps(data, sort_keys=True).encode("utf-8")
    entropy = hashlib.sha256(f"packwrx:{app_id}".encode("utf-8")).digest()
    if os.name == "nt":
        raw = _dpapi_protect(plaintext, entropy, machine_scope=(scope == "machine"))
        return base64.b64encode(b"DPAPI1" + raw)
    key = _get_or_create_posix_key(app_id, scope, create=True)
    return _seal_with_symmetric_key(plaintext, key, entropy)


def unseal_secret_payload(blob: bytes, scope: str, app_id: str) -> dict[str, Any]:
    """Unseal persisted credential dictionary sealed by seal_secret_payload."""
    entropy = hashlib.sha256(f"packwrx:{app_id}".encode("utf-8")).digest()
    if os.name == "nt":
        raw = base64.b64decode(blob)
        if not raw.startswith(b"DPAPI1"):
            raise ValueError("Invalid DPAPI credential envelope.")
        plaintext = _dpapi_unprotect(raw[6:], entropy)
        return json.loads(plaintext.decode("utf-8"))
    key = _get_or_create_posix_key(app_id, scope, create=False)
    plaintext = _unseal_with_symmetric_key(blob, key, entropy)
    return json.loads(plaintext.decode("utf-8"))


def seal_bundle_credentials(data: dict[str, Any], app_id: str) -> bytes:
    """Portable authenticated sealing for built-in credentials bundled in an installer executable."""
    plaintext = json.dumps(data, sort_keys=True).encode("utf-8")
    key = hashlib.pbkdf2_hmac("sha256", _BUNDLE_OBFUSCATION_PEPPER, app_id.encode("utf-8"), 100_000)
    return _seal_with_symmetric_key(plaintext, key, app_id.encode("utf-8"))


def unseal_bundle_credentials(blob: bytes, app_id: str) -> dict[str, Any]:
    """Unseal portable credentials from bundle/credentials.seal."""
    key = hashlib.pbkdf2_hmac("sha256", _BUNDLE_OBFUSCATION_PEPPER, app_id.encode("utf-8"), 100_000)
    plaintext = _unseal_with_symmetric_key(blob, key, app_id.encode("utf-8"))
    return json.loads(plaintext.decode("utf-8"))


def _lock_dir(scope: str) -> Path:
    if os.name == "nt":
        if scope == "machine":
            base = Path(os.environ.get("ProgramData") or "C:\\ProgramData")
        else:
            base = Path(os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local"))
        return base / "PackWrx" / "locks"
    if scope == "machine" and hasattr(os, "geteuid") and os.geteuid() == 0:
        return Path("/var/lock/packwrx")
    return Path.home() / ".cache" / "packwrx" / "locks"


@contextlib.contextmanager
def acquire_install_lock(app_id: str, scope: str = "user", timeout_sec: float = 10.0) -> Iterator[Path]:
    """Acquire an exclusive per-app lock to serialize concurrent installs, updates, and uninstalls."""
    lock_root = _lock_dir(scope)
    lock_root.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(lock_root, 0o700)
        except OSError:
            pass
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", app_id)
    lock_path = lock_root / f"{safe_id}.lock"
    deadline = time.monotonic() + max(0.1, timeout_sec)

    if os.name == "nt":
        import msvcrt

        fh = lock_path.open("a+b")
        locked = False
        try:
            fh.seek(0)
            while True:
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"Another PackWrx operation is already running for '{app_id}'."
                        )
                    time.sleep(0.05)
            yield lock_path
        finally:
            if locked:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            fh.close()
    else:
        import fcntl

        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        locked = False
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"Another PackWrx operation is already running for '{app_id}'."
                        )
                    time.sleep(0.05)
            yield lock_path
        finally:
            if locked:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            os.close(fd)
