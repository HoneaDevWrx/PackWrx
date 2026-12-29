"""Remote payload & update transport layer for PackWrx (HTTPS, FTP/FTPS, SFTP, Azure Blob, AWS S3)."""

from __future__ import annotations

import base64
import datetime
import email.utils
import ftplib
import hashlib
import hmac
import json
import os
import posixpath
import ssl
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packwrx import __version__
from packwrx.engine.security import redact_secrets
from packwrx.schema.manifest import OnlineAuthConfig, OnlineConfig

ProgressCallback = Callable[[int, int, str], None]

DEFAULT_MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB


@dataclass
class RuntimeCredentials:
    """Mutable runtime credentials merged from build-time config and/or user prompts."""

    username: str | None = None
    password: str | None = None
    access_key_id: str | None = None
    secret_access_key: str | None = None
    session_token: str | None = None
    sas_token: str | None = None
    bearer_token: str | None = None
    private_key_path: str | None = None
    private_key_passphrase: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RuntimeCredentials:
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})

    def to_dict(self) -> dict[str, Any]:
        return {
            "username": self.username,
            "password": self.password,
            "access_key_id": self.access_key_id,
            "secret_access_key": self.secret_access_key,
            "session_token": self.session_token,
            "sas_token": self.sas_token,
            "bearer_token": self.bearer_token,
            "private_key_path": self.private_key_path,
            "private_key_passphrase": self.private_key_passphrase,
        }

    def merge(self, other: OnlineAuthConfig | RuntimeCredentials) -> RuntimeCredentials:
        """Return merged credentials where explicit runtime (self) values override defaults (other)."""
        return RuntimeCredentials(
            username=self.username if self.username is not None else other.username,
            password=self.password if self.password is not None else other.password,
            access_key_id=self.access_key_id if self.access_key_id is not None else other.access_key_id,
            secret_access_key=(
                self.secret_access_key if self.secret_access_key is not None else other.secret_access_key
            ),
            session_token=self.session_token if self.session_token is not None else other.session_token,
            sas_token=self.sas_token if self.sas_token is not None else other.sas_token,
            bearer_token=self.bearer_token if self.bearer_token is not None else other.bearer_token,
            private_key_path=(
                self.private_key_path if self.private_key_path is not None else other.private_key_path
            ),
            private_key_passphrase=(
                self.private_key_passphrase
                if self.private_key_passphrase is not None
                else other.private_key_passphrase
            ),
        )

    def has_any_secret(self) -> bool:
        return any(
            [
                self.password,
                self.secret_access_key,
                self.session_token,
                self.sas_token,
                self.bearer_token,
                self.private_key_passphrase,
                self.username,
                self.access_key_id,
                self.private_key_path,
            ]
        )

    def secret_values(self) -> list[str]:
        vals = [
            self.password,
            self.secret_access_key,
            self.session_token,
            self.sas_token,
            self.bearer_token,
            self.private_key_passphrase,
        ]
        return [v for v in vals if v]


@dataclass(frozen=True, slots=True)
class RemoteAssetSpec:
    """Descriptor for a remote downloadable archive or installer asset."""

    file_name: str
    location: str  # Full URL (for HTTP/Azure/S3) or relative/absolute remote path (for FTP/SFTP)
    size_bytes: int
    sha256: str
    kind: str = "archive"  # "archive" | "installer"


@dataclass(frozen=True, slots=True)
class RemotePackageSpec:
    """Optional component package entry in a PackWrx remote manifest."""

    id: str
    version: str
    asset: RemoteAssetSpec


@dataclass(frozen=True, slots=True)
class RemoteReleaseManifest:
    """Normalized remote release manifest parsed from packwrx or hdw_downloads format."""

    version: str
    published_at_utc: str = ""
    release_notes_url: str | None = None
    platform_archive: RemoteAssetSpec | None = None
    platform_installer: RemoteAssetSpec | None = None
    platform_online_installer: RemoteAssetSpec | None = None
    packwrx_version: str | None = None
    packages: dict[str, RemotePackageSpec] = field(default_factory=dict)
    source_format: str = "packwrx"


def _parse_asset_dict(raw: Any, kind: str, *, require_sha256: bool = True) -> RemoteAssetSpec | None:
    if not isinstance(raw, dict):
        return None
    loc = str(raw.get("url") or raw.get("path") or raw.get("location") or "").strip()
    fallback_name = Path(urllib.parse.urlparse(loc).path).name if loc else ""
    name = str(raw.get("fileName") or raw.get("name") or fallback_name).strip()
    sha = str(raw.get("sha256") or "").strip().lower()
    try:
        size = max(0, int(raw.get("sizeBytes") or raw.get("size") or 0))
    except (TypeError, ValueError):
        size = 0
    if not loc or not name:
        return None
    if require_sha256 and not sha:
        raise ValueError(f"Missing required SHA-256 digest in remote manifest for {name}")
    if sha and (len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha)):
        raise ValueError(f"Invalid SHA-256 digest in remote manifest for {name}")
    return RemoteAssetSpec(file_name=Path(name).name, location=loc, size_bytes=size, sha256=sha, kind=kind)


def parse_remote_manifest(
    raw_data: dict[str, Any],
    platform_name: str,
    online_cfg: OnlineConfig,
) -> RemoteReleaseManifest:
    """Parse either PackWrx native online manifests or HoneaDevWrx latest.json / /api/downloads payloads."""
    if not isinstance(raw_data, dict):
        raise ValueError("Remote manifest payload is not a JSON object.")

    fmt = online_cfg.manifest_format
    if fmt == "auto":
        if "configured" in raw_data and "release" in raw_data:
            fmt = "hdw_downloads"
        elif isinstance(raw_data.get("assets"), dict) and "platforms" not in raw_data:
            fmt = "hdw_downloads"
        else:
            fmt = "packwrx"

    if fmt == "hdw_downloads":
        if "release" in raw_data:
            if not raw_data.get("configured", True) or not isinstance(raw_data.get("release"), dict):
                raise ValueError("No release is currently published on the update endpoint.")
            rel = raw_data["release"]
        else:
            rel = raw_data

        version = str(rel.get("version") or "").strip()
        if not version:
            raise ValueError("Remote release manifest did not contain a version.")
        assets = rel.get("assets") or {}
        if not isinstance(assets, dict):
            assets = {}

        if platform_name == "windows":
            archive_spec = _parse_asset_dict(
                assets.get("windowsPayload") or assets.get("windowsPortable"),
                kind="archive",
            )
            installer_spec = _parse_asset_dict(assets.get("windowsInstaller"), kind="installer")
            online_installer_spec = _parse_asset_dict(assets.get("windowsOnlineInstaller"), kind="installer")
        else:
            archive_spec = _parse_asset_dict(
                assets.get("linuxPayload") or assets.get("linuxTarGz"),
                kind="archive",
            )
            installer_spec = _parse_asset_dict(assets.get("linuxInstaller"), kind="installer")
            online_installer_spec = _parse_asset_dict(assets.get("linuxOnlineInstaller"), kind="installer")

        raw_fw_ver = rel.get("packwrxVersion") or rel.get("frameworkVersion")
        fw_ver = str(raw_fw_ver).strip() if raw_fw_ver is not None and str(raw_fw_ver).strip() else None

        return RemoteReleaseManifest(
            version=version,
            published_at_utc=str(rel.get("publishedAtUtc") or ""),
            release_notes_url=rel.get("releaseNotesUrl"),
            platform_archive=archive_spec,
            platform_installer=installer_spec,
            platform_online_installer=online_installer_spec,
            packwrx_version=fw_ver,
            packages={},
            source_format="hdw_downloads",
        )

    # PackWrx native format
    version = str(raw_data.get("version") or "").strip()
    if not version:
        raise ValueError("PackWrx remote manifest did not specify 'version'.")

    platforms = raw_data.get("platforms") or {}
    plat_obj = platforms.get(platform_name) if isinstance(platforms, dict) else None
    archive_spec = None
    installer_spec = None
    online_installer_spec = None
    if isinstance(plat_obj, dict):
        archive_spec = _parse_asset_dict(plat_obj.get("archive"), kind="archive")
        installer_spec = _parse_asset_dict(plat_obj.get("installer"), kind="installer")
        online_installer_spec = _parse_asset_dict(plat_obj.get("onlineInstaller"), kind="installer")
        if archive_spec is None and ("url" in plat_obj or "path" in plat_obj):
            archive_spec = _parse_asset_dict(plat_obj, kind="archive")

    packages: dict[str, RemotePackageSpec] = {}
    def _merge_packages(raw_pkgs: object) -> None:
        if not isinstance(raw_pkgs, dict):
            return
        for pkg_id, pkg_info in raw_pkgs.items():
            if pkg_info is None:
                packages.pop(str(pkg_id), None)
                continue
            if not isinstance(pkg_info, dict):
                continue
            pkg_ver = str(pkg_info.get("version") or version)
            pkg_asset = _parse_asset_dict(pkg_info, kind="archive")
            if pkg_asset is not None:
                packages[str(pkg_id)] = RemotePackageSpec(id=str(pkg_id), version=pkg_ver, asset=pkg_asset)

    has_published_platform = isinstance(plat_obj, dict) and (
        archive_spec is not None
        or installer_spec is not None
        or online_installer_spec is not None
        or isinstance(plat_obj.get("packages"), dict)
    )
    if has_published_platform:
        _merge_packages(raw_data.get("packages"))
        _merge_packages(plat_obj.get("packages"))

    raw_fw_ver = raw_data.get("packwrxVersion") or raw_data.get("frameworkVersion")
    fw_ver = str(raw_fw_ver).strip() if raw_fw_ver is not None and str(raw_fw_ver).strip() else None

    return RemoteReleaseManifest(
        version=version,
        published_at_utc=str(raw_data.get("publishedAtUtc") or ""),
        release_notes_url=raw_data.get("releaseNotesUrl"),
        platform_archive=archive_spec,
        platform_installer=installer_spec,
        platform_online_installer=online_installer_spec,
        packwrx_version=fw_ver,
        packages=packages,
        source_format="packwrx",
    )


def select_asset(
    manifest: RemoteReleaseManifest,
    preference: str = "auto",
) -> RemoteAssetSpec | None:
    """Select archive vs installer asset according to configured asset_preference."""
    pref = (preference or "auto").lower()
    if pref == "archive":
        return manifest.platform_archive
    if pref == "installer":
        return manifest.platform_installer
    return manifest.platform_archive or manifest.platform_installer


def select_framework_installer(manifest: RemoteReleaseManifest) -> RemoteAssetSpec | None:
    """Select the smallest standalone installer binary (preferring online setup) for framework self-update."""
    return manifest.platform_online_installer or manifest.platform_installer


class _NoHttpsDowngradeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject non-HTTP(S) / HTTPS->HTTP redirects and strip auth headers on cross-host redirects."""

    def __init__(self, strip_header_names: tuple[str, ...] = ("authorization", "x-api-key")) -> None:
        self._strip_names = {h.lower() for h in strip_header_names}

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old_parsed = urllib.parse.urlparse(req.full_url)
        new_parsed = urllib.parse.urlparse(newurl)
        old_scheme = old_parsed.scheme.lower()
        new_scheme = new_parsed.scheme.lower()
        if new_scheme not in ("http", "https"):
            raise urllib.error.HTTPError(
                newurl, code, f"Refusing unsupported redirect scheme '{new_scheme}'", headers, fp
            )
        if old_scheme == "https" and new_scheme != "https":
            raise urllib.error.HTTPError(
                newurl, code, f"Refusing HTTPS to {new_scheme} downgrade redirect", headers, fp
            )
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and old_parsed.netloc.lower() != new_parsed.netloc.lower():
            for hdr_map in (new_req.headers, new_req.unredirected_hdrs):
                for key in list(hdr_map.keys()):
                    if key.lower() in self._strip_names:
                        del hdr_map[key]
        return new_req


def _create_ssl_context(verify_tls: bool) -> ssl.SSLContext:
    if verify_tls:
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return ctx
    ctx = ssl._create_unverified_context()
    return ctx


class RemoteClient(ABC):
    """Abstract base class for PackWrx online storage transports."""

    def __init__(self, config: OnlineConfig, creds: RuntimeCredentials) -> None:
        self.config = config
        self.creds = creds

    def _secrets(self) -> list[str]:
        return [*self.config.auth.secret_values(), *self.creds.secret_values()]

    @abstractmethod
    def fetch_bytes(self, location: str) -> bytes:
        """Download a small metadata payload (such as latest.json) into memory."""

    @abstractmethod
    def download_file(
        self,
        location: str,
        dest_dir: Path,
        file_name: str,
        expected_sha256: str = "",
        expected_size: int = 0,
        progress_cb: ProgressCallback | None = None,
    ) -> Path:
        """Stream a remote file to dest_dir/file_name atomically with SHA-256 verification."""

    def _stream_to_file(
        self,
        dest_dir: Path,
        file_name: str,
        stream_fn: Callable[[Callable[[bytes], None], Callable[[int], None]], None],
        expected_sha256: str = "",
        expected_size: int = 0,
        progress_cb: ProgressCallback | None = None,
        *,
        allow_unverified: bool = False,
    ) -> Path:
        """Stream chunks to a .part file, verify size & SHA-256, and atomically replace destination."""
        dest_dir.mkdir(parents=True, exist_ok=True)
        safe_name = Path(file_name).name
        if not allow_unverified:
            norm_sha = (expected_sha256 or "").strip().lower()
            if not norm_sha or len(norm_sha) != 64 or any(c not in "0123456789abcdef" for c in norm_sha):
                raise ValueError(f"Missing expected SHA-256 digest for {safe_name}")
        dest_path = dest_dir / safe_name
        part_path = dest_dir / f"{safe_name}.part"
        digest = hashlib.sha256()
        received = 0
        total = expected_size

        def _set_total(size: int) -> None:
            nonlocal total
            if size > 0:
                total = size

        try:
            with part_path.open("wb") as out:
                def _on_chunk(chunk: bytes) -> None:
                    nonlocal received
                    received += len(chunk)
                    if received > DEFAULT_MAX_DOWNLOAD_BYTES:
                        raise ValueError(f"Download exceeded safety size limit for {safe_name}")
                    out.write(chunk)
                    digest.update(chunk)
                    if progress_cb:
                        progress_cb(received, max(received, total), safe_name)

                stream_fn(_on_chunk, _set_total)

            if expected_size > 0 and received != expected_size:
                raise ValueError(
                    f"Size mismatch for {safe_name}: expected {expected_size} bytes, got {received}"
                )
            if not allow_unverified or expected_sha256:
                actual = digest.hexdigest().lower()
                if actual != expected_sha256.strip().lower():
                    raise ValueError(
                        f"SHA-256 verification failed for {safe_name}: expected {expected_sha256}, got {actual}"
                    )
            os.replace(part_path, dest_path)
            return dest_path
        except Exception:
            part_path.unlink(missing_ok=True)
            raise

    def resolve_manifest_location(self) -> str:
        return self.config.manifest_path or "latest.json"

    def fetch_manifest(self, platform_name: str) -> RemoteReleaseManifest:
        loc = self.resolve_manifest_location()
        raw = self.fetch_bytes(loc)
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except Exception as exc:
            raise ValueError(f"Invalid JSON in remote manifest ({redact_secrets(loc, self._secrets())}): {exc}") from exc
        return parse_remote_manifest(data, platform_name, self.config)


class HttpRemoteClient(RemoteClient):
    """HTTPS/HTTP remote transport supporting Basic, Bearer, API key, and query SAS tokens."""

    def _build_opener(self) -> urllib.request.OpenerDirector:
        api_hdr = (self.config.auth.api_key_header or "X-API-Key").lower()
        return urllib.request.build_opener(
            _NoHttpsDowngradeRedirectHandler(("authorization", "x-api-key", api_hdr)),
            urllib.request.HTTPSHandler(context=_create_ssl_context(self.config.verify_tls)),
        )

    def _validate_url(self, url: str) -> str:
        parsed = urllib.parse.urlparse(url)
        scheme = parsed.scheme.lower()
        if scheme == "http" and not self.config.allow_insecure_http:
            raise ValueError(f"Refusing insecure http:// URL: {redact_secrets(url, self._secrets())}")
        if scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Unsupported URL scheme: {redact_secrets(url, self._secrets())}")
        return url

    def _expected_auth_netloc(self) -> str:
        base = (self.config.url or "").strip()
        return urllib.parse.urlparse(base).netloc.lower() if base else ""

    def resolve_manifest_location(self) -> str:
        base = (self.config.url or "").strip()
        if not base:
            raise ValueError("online.url is required for HTTP/HTTPS provider.")
        parsed = urllib.parse.urlparse(base)
        # Support /api/downloads?product=... directly when URL already looks like a manifest endpoint
        if parsed.query or base.lower().endswith(".json"):
            return base
        rel = (self.config.manifest_path or "latest.json").lstrip("/")
        if not base.endswith("/"):
            base = base + "/"
        return urllib.parse.urljoin(base, rel)

    def _resolve_location(self, location: str) -> str:
        if location.lower().startswith(("http://", "https://")):
            return self._validate_url(location)
        base = (self.config.url or "").strip()
        if not base:
            raise ValueError("Cannot resolve relative remote path without online.url.")
        parsed = urllib.parse.urlparse(base)
        if not parsed.query and not parsed.path.lower().endswith(".json") and not base.endswith("/"):
            base = base + "/"
        return self._validate_url(urllib.parse.urljoin(base, location.lstrip("/")))

    def _apply_auth(self, url: str, headers: dict[str, str]) -> str:
        target_parsed = urllib.parse.urlparse(url)
        expected_netloc = self._expected_auth_netloc()
        if expected_netloc and target_parsed.netloc.lower() != expected_netloc:
            return url
        low_query = target_parsed.query.lower()
        if "sig=" in low_query or "x-amz-signature=" in low_query:
            return url

        mode = self.config.auth.mode
        if mode == "credentials" and self.creds.username is not None:
            pw = self.creds.password or ""
            tok = base64.b64encode(f"{self.creds.username}:{pw}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {tok}"
        elif mode == "bearer_token" and self.creds.bearer_token:
            headers["Authorization"] = f"Bearer {self.creds.bearer_token}"
        elif mode == "access_key" and self.creds.secret_access_key:
            hdr_name = self.config.auth.api_key_header or "X-API-Key"
            headers[hdr_name] = self.creds.secret_access_key
        elif mode == "sas_token" and self.creds.sas_token:
            sas = self.creds.sas_token.lstrip("?")
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{sas}"
        return url

    def _prepare_request(self, location: str, accept: str = "*/*") -> urllib.request.Request:
        target = self._resolve_location(location)
        headers: dict[str, str] = {
            "User-Agent": f"PackWrx/{__version__}",
            "Accept": accept,
        }
        for k, v in self.config.custom_headers.items():
            headers[str(k)] = str(v)
        target = self._apply_auth(target, headers)
        return urllib.request.Request(target, headers=headers)

    def fetch_bytes(self, location: str) -> bytes:
        req = self._prepare_request(location, accept="application/json")
        opener = self._build_opener()
        with opener.open(req, timeout=self.config.timeout_sec) as resp:
            if getattr(resp, "status", 200) >= 400:
                raise RuntimeError(f"HTTP {resp.status} fetching remote manifest")
            return resp.read(16 * 1024 * 1024)

    def download_file(
        self,
        location: str,
        dest_dir: Path,
        file_name: str,
        expected_sha256: str = "",
        expected_size: int = 0,
        progress_cb: ProgressCallback | None = None,
    ) -> Path:
        req = self._prepare_request(location)
        opener = self._build_opener()
        safe_name = Path(file_name).name

        def _stream(on_chunk: Callable[[bytes], None], set_total: Callable[[int], None]) -> None:
            with opener.open(req, timeout=max(self.config.timeout_sec, 120.0)) as resp:
                if getattr(resp, "status", 200) >= 400:
                    raise RuntimeError(f"HTTP {resp.status} downloading {safe_name}")
                cl_header = resp.headers.get("Content-Length") if resp.headers else None
                if cl_header and cl_header.isdigit():
                    set_total(int(cl_header))
                while chunk := resp.read(64 * 1024):
                    on_chunk(chunk)

        return self._stream_to_file(
            dest_dir=dest_dir,
            file_name=file_name,
            stream_fn=_stream,
            expected_sha256=expected_sha256,
            expected_size=expected_size,
            progress_cb=progress_cb,
        )


def parse_azure_connection_string(conn_str: str) -> dict[str, str]:
    """Parse an Azure Storage connection string into key-value pairs."""
    parts: dict[str, str] = {}
    for seg in conn_str.split(";"):
        if "=" not in seg:
            continue
        k, v = seg.split("=", 1)
        k_clean = k.strip()
        if k_clean:
            parts[k_clean] = v.strip()
    return parts


class AzureBlobRemoteClient(HttpRemoteClient):
    """Azure Blob Storage client supporting public access, SAS tokens, Bearer tokens, and SharedKey HMAC."""

    AZURE_API_VERSION = "2023-11-03"

    def __init__(self, config: OnlineConfig, creds: RuntimeCredentials) -> None:
        super().__init__(config, creds)
        conn = parse_azure_connection_string(config.azure_connection_string or "")
        self.account = (config.azure_account or conn.get("AccountName") or "").strip()
        self.container = (config.azure_container or "").strip().strip("/")
        self.account_key = (creds.secret_access_key or conn.get("AccountKey") or "").strip()
        self.sas_token = (creds.sas_token or conn.get("SharedAccessSignature") or "").strip()
        self.prefix = (config.azure_prefix or "").strip("/")

        endpoint = (config.azure_endpoint or conn.get("BlobEndpoint") or "").strip().rstrip("/")
        if not endpoint:
            suffix = conn.get("EndpointSuffix", "core.windows.net")
            if not self.account:
                raise ValueError("Azure Blob client requires azure_account, azure_endpoint, or connection string.")
            endpoint = f"https://{self.account}.{ 'blob.' + suffix if not suffix.startswith('blob.') else suffix }"
        self.base_endpoint = endpoint

    def _expected_auth_netloc(self) -> str:
        return urllib.parse.urlparse(self.base_endpoint).netloc.lower()

    def resolve_manifest_location(self) -> str:
        rel = (self.config.manifest_path or "latest.json").lstrip("/")
        return f"{self.prefix}/{rel}" if self.prefix else rel

    def _resolve_location(self, location: str) -> str:
        if location.lower().startswith(("http://", "https://")):
            return self._validate_url(location)
        clean_rel = location.lstrip("/")
        if self.prefix and not clean_rel.startswith(f"{self.prefix}/"):
            clean_rel = f"{self.prefix}/{clean_rel}"
        encoded_rel = urllib.parse.quote(clean_rel, safe="/~")
        if self.container:
            full_path = f"{self.container}/{encoded_rel}"
        else:
            full_path = encoded_rel
        return self._validate_url(f"{self.base_endpoint}/{full_path}")

    def sign_shared_key(self, method: str, url: str, headers: dict[str, str]) -> str:
        """Compute Azure Storage SharedKey Authorization header for a blob GET request."""
        if not self.account or not self.account_key:
            raise ValueError("Azure SharedKey authentication requires azure_account and secret_access_key.")
        parsed = urllib.parse.urlparse(url)
        canon_headers = "\n".join(
            f"{k.lower()}:{headers[k].strip()}"
            for k in sorted(headers, key=lambda x: x.lower())
            if k.lower().startswith("x-ms-")
        )
        canon_resource = f"/{self.account}{parsed.path}"
        if parsed.query:
            q_items = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            for qk, qv in sorted(q_items, key=lambda item: item[0].lower()):
                canon_resource += f"\n{qk.lower()}:{qv}"

        # 12 canonicalized standard header lines before x-ms-* headers
        string_to_sign = (
            f"{method.upper()}\n"
            "\n"  # Content-Encoding
            "\n"  # Content-Language
            "\n"  # Content-Length (empty for GET)
            "\n"  # Content-MD5
            "\n"  # Content-Type
            "\n"  # Date (using x-ms-date)
            "\n"  # If-Modified-Since
            "\n"  # If-Match
            "\n"  # If-None-Match
            "\n"  # If-Unmodified-Since
            "\n"  # Range
            f"{canon_headers}\n"
            f"{canon_resource}"
        )
        decoded_key = base64.b64decode(self.account_key)
        sig = base64.b64encode(
            hmac.new(decoded_key, string_to_sign.encode("utf-8"), hashlib.sha256).digest()
        ).decode("ascii")
        return f"SharedKey {self.account}:{sig}"

    def _apply_auth(self, url: str, headers: dict[str, str]) -> str:
        target_parsed = urllib.parse.urlparse(url)
        expected_netloc = self._expected_auth_netloc()
        if expected_netloc and target_parsed.netloc.lower() != expected_netloc:
            return url
        low_query = target_parsed.query.lower()
        if "sig=" in low_query:
            return url

        mode = self.config.auth.mode
        if self.sas_token or mode == "sas_token":
            sas = (self.sas_token or "").lstrip("?")
            if sas:
                sep = "&" if "?" in url else "?"
                url = f"{url}{sep}{sas}"
        elif mode == "bearer_token" and self.creds.bearer_token:
            headers["Authorization"] = f"Bearer {self.creds.bearer_token}"
            headers["x-ms-version"] = self.AZURE_API_VERSION
        elif mode == "access_key" or self.account_key:
            headers["x-ms-date"] = email.utils.formatdate(usegmt=True)
            headers["x-ms-version"] = self.AZURE_API_VERSION
            headers["Authorization"] = self.sign_shared_key("GET", url, headers)
        return url


class AwsS3RemoteClient(HttpRemoteClient):
    """AWS S3 (and S3-compatible) client using pure-Python AWS Signature Version 4 (SigV4)."""

    def __init__(self, config: OnlineConfig, creds: RuntimeCredentials) -> None:
        super().__init__(config, creds)
        self.bucket = (config.aws_bucket or "").strip()
        if not self.bucket:
            raise ValueError("AWS S3 provider requires online.aws_bucket.")
        self.region = (config.aws_region or "us-east-1").strip()
        self.prefix = (config.aws_prefix or "").strip("/")
        self.endpoint_url = (config.aws_endpoint_url or "").strip().rstrip("/")
        self.path_style = bool(config.aws_path_style)

    def _expected_auth_netloc(self) -> str:
        if self.endpoint_url:
            parsed = urllib.parse.urlparse(self.endpoint_url)
            return parsed.netloc.lower() if self.path_style else f"{self.bucket}.{parsed.netloc}".lower()
        if self.path_style:
            return f"s3.{self.region}.amazonaws.com".lower()
        return f"{self.bucket}.s3.{self.region}.amazonaws.com".lower()

    def resolve_manifest_location(self) -> str:
        rel = (self.config.manifest_path or "latest.json").lstrip("/")
        return f"{self.prefix}/{rel}" if self.prefix else rel

    def _resolve_location(self, location: str) -> str:
        if location.lower().startswith(("http://", "https://")):
            return self._validate_url(location)
        key = location.lstrip("/")
        if self.prefix and not key.startswith(f"{self.prefix}/"):
            key = f"{self.prefix}/{key}"
        encoded_key = urllib.parse.quote(key, safe="/~")
        if self.endpoint_url:
            if self.path_style:
                return self._validate_url(f"{self.endpoint_url}/{self.bucket}/{encoded_key}")
            parsed = urllib.parse.urlparse(self.endpoint_url)
            return self._validate_url(f"{parsed.scheme}://{self.bucket}.{parsed.netloc}/{encoded_key}")
        if self.path_style:
            return self._validate_url(f"https://s3.{self.region}.amazonaws.com/{self.bucket}/{encoded_key}")
        return self._validate_url(f"https://{self.bucket}.s3.{self.region}.amazonaws.com/{encoded_key}")

    @staticmethod
    def _hmac_sha256(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    def sign_sigv4(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        now_utc: datetime.datetime | None = None,
    ) -> dict[str, str]:
        """Compute AWS SigV4 authorization headers for an S3 GET request."""
        access_key = (self.creds.access_key_id or "").strip()
        secret_key = (self.creds.secret_access_key or "").strip()
        if not access_key or not secret_key:
            raise ValueError("AWS S3 access_key mode requires access_key_id and secret_access_key.")

        dt = now_utc or datetime.datetime.now(datetime.timezone.utc)
        amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = dt.strftime("%Y%m%d")
        parsed = urllib.parse.urlparse(url)
        payload_hash = hashlib.sha256(b"").hexdigest()

        sign_headers: dict[str, str] = {
            "host": parsed.netloc,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if self.creds.session_token:
            sign_headers["x-amz-security-token"] = self.creds.session_token

        canonical_uri = urllib.parse.quote(urllib.parse.unquote(parsed.path or "/"), safe="/~")
        q_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        q_pairs.sort()
        canonical_query = "&".join(
            f"{urllib.parse.quote(k, safe='~')}={urllib.parse.quote(v, safe='~')}" for k, v in q_pairs
        )

        sorted_keys = sorted(sign_headers.keys())
        canonical_headers = "".join(f"{k}:{sign_headers[k].strip()}\n" for k in sorted_keys)
        signed_headers = ";".join(sorted_keys)

        canonical_request = "\n".join(
            [
                method.upper(),
                canonical_uri,
                canonical_query,
                canonical_headers,
                signed_headers,
                payload_hash,
            ]
        )
        credential_scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                credential_scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )

        k_date = self._hmac_sha256(f"AWS4{secret_key}".encode("utf-8"), date_stamp)
        k_region = self._hmac_sha256(k_date, self.region)
        k_service = self._hmac_sha256(k_region, "s3")
        k_signing = self._hmac_sha256(k_service, "aws4_request")
        signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        out_headers = dict(headers)
        out_headers.update(sign_headers)
        out_headers["Authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        return out_headers

    def _apply_auth(self, url: str, headers: dict[str, str]) -> str:
        target_parsed = urllib.parse.urlparse(url)
        expected_netloc = self._expected_auth_netloc()
        if expected_netloc and target_parsed.netloc.lower() != expected_netloc:
            return url
        if "x-amz-signature=" in target_parsed.query.lower():
            return url
        if self.config.auth.mode == "access_key" or (self.creds.access_key_id and self.creds.secret_access_key):
            signed = self.sign_sigv4("GET", url, headers)
            headers.clear()
            headers.update(signed)
        return url


class FtpRemoteClient(RemoteClient):
    """FTP and FTPS remote transport using Python standard library ftplib."""

    def __init__(self, config: OnlineConfig, creds: RuntimeCredentials, use_tls: bool = False) -> None:
        super().__init__(config, creds)
        self.use_tls = use_tls
        if not config.host:
            raise ValueError("FTP/FTPS provider requires online.host.")
        self.host = config.host.strip()
        self.port = config.port or 21
        self.base_path = (config.remote_path or "/").rstrip("/") or "/"

    def resolve_manifest_location(self) -> str:
        rel = (self.config.manifest_path or "latest.json").lstrip("/")
        if self.base_path == "/":
            return f"/{rel}"
        return posixpath.join(self.base_path, rel)

    def _resolve_remote_path(self, location: str) -> str:
        if location.lower().startswith(("ftp://", "ftps://")):
            parsed = urllib.parse.urlparse(location)
            return parsed.path or "/"
        if location.startswith("/"):
            return location
        if self.base_path == "/":
            return f"/{location}"
        return posixpath.join(self.base_path, location)

    def _connect(self) -> ftplib.FTP:
        if self.use_tls:
            ctx = _create_ssl_context(self.config.verify_tls)
            ftp: ftplib.FTP = ftplib.FTP_TLS(context=ctx, timeout=self.config.timeout_sec)
        else:
            ftp = ftplib.FTP(timeout=self.config.timeout_sec)
        ftp.connect(self.host, self.port)
        user = self.creds.username or "anonymous"
        pw = self.creds.password or ("anonymous@" if user == "anonymous" else "")
        ftp.login(user=user, passwd=pw)
        if self.use_tls and isinstance(ftp, ftplib.FTP_TLS):
            ftp.prot_p()
        ftp.set_pasv(self.config.passive_mode)
        return ftp

    def fetch_bytes(self, location: str) -> bytes:
        remote_file = self._resolve_remote_path(location)
        buf = bytearray()
        max_bytes = 16 * 1024 * 1024
        ftp = self._connect()
        try:
            def _collect(data: bytes) -> None:
                if len(buf) + len(data) > max_bytes:
                    raise ValueError("FTP manifest exceeds 16 MiB safety limit")
                buf.extend(data)

            ftp.retrbinary(f"RETR {remote_file}", _collect, blocksize=64 * 1024)
        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()
        return bytes(buf)

    def download_file(
        self,
        location: str,
        dest_dir: Path,
        file_name: str,
        expected_sha256: str = "",
        expected_size: int = 0,
        progress_cb: ProgressCallback | None = None,
    ) -> Path:
        remote_file = self._resolve_remote_path(location)

        def _stream(on_chunk: Callable[[bytes], None], set_total: Callable[[int], None]) -> None:
            ftp = self._connect()
            try:
                try:
                    ftp.voidcmd("TYPE I")
                    sz = ftp.size(remote_file)
                    if isinstance(sz, int) and sz > 0:
                        set_total(sz)
                except Exception:
                    pass
                ftp.retrbinary(f"RETR {remote_file}", on_chunk, blocksize=64 * 1024)
            finally:
                try:
                    ftp.quit()
                except Exception:
                    ftp.close()

        return self._stream_to_file(
            dest_dir=dest_dir,
            file_name=file_name,
            stream_fn=_stream,
            expected_sha256=expected_sha256,
            expected_size=expected_size,
            progress_cb=progress_cb,
        )


class SftpRemoteClient(RemoteClient):
    """SFTP remote transport backed by optional paramiko with host key fingerprint pinning."""

    def __init__(self, config: OnlineConfig, creds: RuntimeCredentials) -> None:
        super().__init__(config, creds)
        if not config.host:
            raise ValueError("SFTP provider requires online.host.")
        self.host = config.host.strip()
        self.port = config.port or 22
        self.base_path = (config.remote_path or "/").rstrip("/") or "/"

    def resolve_manifest_location(self) -> str:
        rel = (self.config.manifest_path or "latest.json").lstrip("/")
        if self.base_path == "/":
            return f"/{rel}"
        return posixpath.join(self.base_path, rel)

    def _resolve_remote_path(self, location: str) -> str:
        if location.lower().startswith("sftp://"):
            parsed = urllib.parse.urlparse(location)
            return parsed.path or "/"
        if location.startswith("/"):
            return location
        if self.base_path == "/":
            return f"/{location}"
        return posixpath.join(self.base_path, location)

    def _connect(self):
        try:
            import paramiko  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError(
                "SFTP online installer support requires paramiko (install via: pip install packwrx[sftp])."
            ) from exc

        pkey = None
        if self.creds.private_key_path:
            key_path = str(Path(self.creds.private_key_path).expanduser())
            for cls_name in ("Ed25519Key", "ECDSAKey", "RSAKey"):
                key_cls = getattr(paramiko, cls_name, None)
                if key_cls is None:
                    continue
                try:
                    pkey = key_cls.from_private_key_file(key_path, password=self.creds.private_key_passphrase)
                    break
                except Exception:
                    continue
            if pkey is None:
                raise ValueError(f"Unable to load SSH private key from {key_path}")

        transport = paramiko.Transport((self.host, self.port))
        transport.banner_timeout = self.config.timeout_sec
        try:
            transport.start_client()
            server_key = transport.get_remote_server_key()
            pinned = (self.config.auth.host_key_sha256 or "").strip()
            if pinned:
                digest = hashlib.sha256(server_key.asbytes()).digest()
                actual_fp = digest.hex().lower()
                actual_b64 = base64.b64encode(digest).decode("ascii").rstrip("=")
                if pinned[:7].lower() == "sha256:":
                    normalized_pin = pinned[7:].strip()
                else:
                    normalized_pin = pinned
                if not normalized_pin.isascii():
                    raise ValueError(
                        f"SFTP host key verification failed for {self.host}: invalid non-ASCII fingerprint."
                    )
                hex_ok = hmac.compare_digest(actual_fp.encode("ascii"), normalized_pin.lower().encode("ascii"))
                b64_cand = normalized_pin[:-1] if normalized_pin.endswith("=") else normalized_pin
                b64_ok = (not b64_cand.endswith("=")) and hmac.compare_digest(actual_b64.encode("ascii"), b64_cand.encode("ascii"))
                if not hex_ok and not b64_ok:
                    raise ValueError(
                        f"SFTP host key verification failed for {self.host}: fingerprint mismatch."
                    )
            else:
                known_hosts_path = Path.home() / ".ssh" / "known_hosts"
                matched = False
                if known_hosts_path.is_file() and hasattr(paramiko, "HostKeys"):
                    host_keys = paramiko.HostKeys(str(known_hosts_path))
                    lookup_host = self.host if self.port == 22 else f"[{self.host}]:{self.port}"
                    entry = host_keys.lookup(lookup_host) or host_keys.lookup(self.host)
                    if entry is not None:
                        known_key = entry.get(server_key.get_name()) if hasattr(server_key, "get_name") else None
                        if known_key is not None and known_key.asbytes() == server_key.asbytes():
                            matched = True
                if not matched:
                    raise ValueError(
                        f"SFTP host key verification failed for {self.host}: "
                        "configure host_key_sha256 or add host to known_hosts."
                    )

            user = self.creds.username or os.environ.get("USER") or "anonymous"
            if pkey is not None:
                transport.auth_publickey(user, pkey)
            else:
                transport.auth_password(user, self.creds.password or "")

            sftp = paramiko.SFTPClient.from_transport(transport)
            if sftp is None:
                raise RuntimeError(f"Failed to open SFTP subsystem on {self.host}:{self.port}")
            return transport, sftp
        except Exception:
            transport.close()
            raise

    def fetch_bytes(self, location: str) -> bytes:
        remote_file = self._resolve_remote_path(location)
        transport, sftp = self._connect()
        try:
            with sftp.open(remote_file, "rb") as rf:
                return rf.read(16 * 1024 * 1024)
        finally:
            try:
                sftp.close()
            finally:
                transport.close()

    def download_file(
        self,
        location: str,
        dest_dir: Path,
        file_name: str,
        expected_sha256: str = "",
        expected_size: int = 0,
        progress_cb: ProgressCallback | None = None,
    ) -> Path:
        remote_file = self._resolve_remote_path(location)

        def _stream(on_chunk: Callable[[bytes], None], set_total: Callable[[int], None]) -> None:
            transport, sftp = self._connect()
            try:
                st = sftp.stat(remote_file)
                sz = int(getattr(st, "st_size", 0) or 0)
                if sz > 0:
                    set_total(sz)
                with sftp.open(remote_file, "rb") as rf:
                    while chunk := rf.read(64 * 1024):
                        on_chunk(chunk)
            finally:
                try:
                    sftp.close()
                finally:
                    transport.close()

        return self._stream_to_file(
            dest_dir=dest_dir,
            file_name=file_name,
            stream_fn=_stream,
            expected_sha256=expected_sha256,
            expected_size=expected_size,
            progress_cb=progress_cb,
        )


def create_remote_client(
    online_cfg: OnlineConfig,
    runtime_creds: RuntimeCredentials | None = None,
) -> RemoteClient:
    """Instantiate the appropriate RemoteClient transport for online_cfg.provider."""
    merged_creds = (runtime_creds or RuntimeCredentials()).merge(online_cfg.auth)
    prov = online_cfg.provider
    if prov in ("https", "http", "url"):
        return HttpRemoteClient(online_cfg, merged_creds)
    if prov == "azure_blob":
        return AzureBlobRemoteClient(online_cfg, merged_creds)
    if prov == "aws_s3":
        return AwsS3RemoteClient(online_cfg, merged_creds)
    if prov == "ftp":
        return FtpRemoteClient(online_cfg, merged_creds, use_tls=False)
    if prov == "ftps":
        return FtpRemoteClient(online_cfg, merged_creds, use_tls=True)
    if prov == "sftp":
        return SftpRemoteClient(online_cfg, merged_creds)
    raise ValueError(f"Unsupported online provider: {prov}")


def test_remote_connection(
    online_cfg: OnlineConfig,
    runtime_creds: RuntimeCredentials | None = None,
    platform_name: str | None = None,
) -> tuple[bool, str, RemoteReleaseManifest | None]:
    """Validate remote connection and fetch release manifest, redacting any secrets from messages."""
    plat = platform_name or ("windows" if os.name == "nt" else "linux")
    merged = (runtime_creds or RuntimeCredentials()).merge(online_cfg.auth)
    secrets_list = [*online_cfg.auth.secret_values(), *merged.secret_values()]
    try:
        client = create_remote_client(online_cfg, merged)
        rel = client.fetch_manifest(plat)
        return True, f"Connected successfully. Found release v{rel.version}.", rel
    except Exception as exc:
        return False, f"Connection failed: {redact_secrets(str(exc), secrets_list)}", None
