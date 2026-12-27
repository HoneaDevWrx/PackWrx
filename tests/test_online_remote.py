"""Tests for PackWrx online transports (HTTPS, Azure Blob, AWS S3, FTP/FTPS, SFTP), auth, and repo-manifest."""

from __future__ import annotations

import base64
import functools
import http.server
import json
import os
import sys
import threading
import urllib.error
from io import BytesIO
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from packwrx.builder.bundler import _expand_and_seal_online_auth
from packwrx.cli import main as cli_main
from packwrx.engine.archive import compute_sha256, create_archive_from_dir
from packwrx.engine.remote import (
    AwsS3RemoteClient,
    AzureBlobRemoteClient,
    FtpRemoteClient,
    HttpRemoteClient,
    RuntimeCredentials,
    SftpRemoteClient,
    _NoHttpsDowngradeRedirectHandler,
    parse_azure_connection_string,
    select_asset,
)
from packwrx.engine.security import unseal_bundle_credentials
from packwrx.schema.manifest import OnlineConfig, PackWrxManifest


def test_online_manifest_validation_rejects_insecure_and_invalid_ids() -> None:
    with pytest.raises(ValidationError):
        PackWrxManifest.model_validate(
            {
                "app": {"id": "../bad/id", "name": "Bad"},
                "payload": {"main_executable": "app.exe"},
            }
        )

    with pytest.raises(ValidationError):
        OnlineConfig.model_validate(
            {
                "enabled": True,
                "provider": "http",
                "url": "http://insecure.example.com/app",
            }
        )

    # Allowed when allow_insecure_http=True
    cfg = OnlineConfig.model_validate(
        {
            "enabled": True,
            "provider": "http",
            "url": "http://localhost:8080/app",
            "allow_insecure_http": True,
        }
    )
    assert cfg.provider == "http"

    with pytest.raises(ValidationError):
        OnlineConfig.model_validate({"enabled": True, "provider": "sftp"})

    with pytest.raises(ValidationError):
        OnlineConfig.model_validate({"enabled": True, "provider": "aws_s3"})

    with pytest.raises(ValidationError):
        OnlineConfig.model_validate({"enabled": True, "provider": "azure_blob"})


def test_http_remote_client_both_manifest_formats_auth_and_sha256(tmp_path: Path) -> None:
    serve_dir = tmp_path / "repo"
    serve_dir.mkdir()
    src = tmp_path / "src"
    src.mkdir()
    (src / "Demo.exe").write_text("binary-v2", encoding="utf-8")
    arch = create_archive_from_dir(src, serve_dir / "Demo-2.0.0-win.zip", archive_format="zip")
    sha = compute_sha256(arch)
    size = arch.stat().st_size

    seen_auth_headers: list[str] = []

    class AuthCaptureHandler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self) -> None:
            auth_hdr = self.headers.get("Authorization") or self.headers.get("X-API-Key") or ""
            seen_auth_headers.append(auth_hdr)
            super().do_GET()

        def log_message(self, format: str, *args) -> None:
            pass

    (serve_dir / "packwrx.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "version": "2.0.0",
                "platforms": {
                    "windows": {
                        "archive": {
                            "fileName": arch.name,
                            "url": arch.name,
                            "sizeBytes": size,
                            "sha256": sha,
                        }
                    },
                    "linux": {
                        "archive": {
                            "fileName": arch.name,
                            "url": arch.name,
                            "sizeBytes": size,
                            "sha256": sha,
                        }
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    (serve_dir / "hdw.json").write_text(
        json.dumps(
            {
                "configured": True,
                "product": "demo",
                "release": {
                    "schemaVersion": 1,
                    "product": "demo",
                    "version": "2.1.0",
                    "assets": {
                        "windowsPortable": {
                            "fileName": arch.name,
                            "url": arch.name,
                            "sizeBytes": size,
                            "sha256": sha,
                        },
                        "linuxTarGz": {
                            "fileName": arch.name,
                            "url": arch.name,
                            "sizeBytes": size,
                            "sha256": sha,
                        },
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    handler = functools.partial(AuthCaptureHandler, directory=str(serve_dir))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        # 1. PackWrx format + Basic auth
        cfg1 = OnlineConfig.model_validate(
            {
                "enabled": True,
                "provider": "http",
                "url": f"http://127.0.0.1:{port}",
                "manifest_path": "packwrx.json",
                "allow_insecure_http": True,
                "auth": {"mode": "credentials"},
            }
        )
        c1 = HttpRemoteClient(cfg1, RuntimeCredentials(username="u1", password="p1"))
        rel1 = c1.fetch_manifest("windows")
        assert rel1.version == "2.0.0"
        asset1 = select_asset(rel1, "auto")
        assert asset1 is not None
        dl = c1.download_file(asset1.location, tmp_path / "dl", asset1.file_name, asset1.sha256, asset1.size_bytes)
        assert dl.is_file()
        expected_basic = "Basic " + base64.b64encode(b"u1:p1").decode("ascii")
        assert expected_basic in seen_auth_headers

        # 2. Tampered SHA-256 rejected
        with pytest.raises(ValueError, match="SHA-256"):
            c1.download_file(asset1.location, tmp_path / "dl2", asset1.file_name, "0" * 64, asset1.size_bytes)

        # 3. hdw_downloads format + Bearer token
        cfg2 = OnlineConfig.model_validate(
            {
                "enabled": True,
                "provider": "http",
                "url": f"http://127.0.0.1:{port}/hdw.json",
                "manifest_format": "hdw_downloads",
                "allow_insecure_http": True,
                "auth": {"mode": "bearer_token"},
            }
        )
        c2 = HttpRemoteClient(cfg2, RuntimeCredentials(bearer_token="tok-xyz"))
        rel2 = c2.fetch_manifest("linux")
        assert rel2.version == "2.1.0"
        assert "Bearer tok-xyz" in seen_auth_headers
    finally:
        server.shutdown()
        server.server_close()

    # 4. Redirect downgrade HTTPS -> HTTP blocked
    redir = _NoHttpsDowngradeRedirectHandler()
    fake_req = type("R", (), {"full_url": "https://secure.example.com/latest.json"})()
    with pytest.raises(urllib.error.HTTPError, match="downgrade"):
        redir.redirect_request(fake_req, BytesIO(), 302, "Found", {}, "http://evil.example.com/latest.json")


def test_azure_blob_shared_key_and_sas_signing() -> None:
    fake_key = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")
    conn = f"DefaultEndpointsProtocol=https;AccountName=hdwacct;AccountKey={fake_key};EndpointSuffix=core.windows.net"
    parsed = parse_azure_connection_string(conn)
    assert parsed["AccountName"] == "hdwacct"

    cfg = OnlineConfig.model_validate(
        {
            "enabled": True,
            "provider": "azure_blob",
            "azure_container": "releases",
            "azure_prefix": "myapp",
            "azure_connection_string": conn,
            "auth": {"mode": "access_key"},
        }
    )
    client = AzureBlobRemoteClient(cfg, RuntimeCredentials(secret_access_key=fake_key))
    loc = client._resolve_location(client.resolve_manifest_location())
    assert loc == "https://hdwacct.blob.core.windows.net/releases/myapp/latest.json"

    headers = {"x-ms-date": "Thu, 17 Dec 2026 12:00:00 GMT", "x-ms-version": "2023-11-03"}
    auth_hdr = client.sign_shared_key("GET", loc, headers)
    assert auth_hdr.startswith("SharedKey hdwacct:")

    # SAS token mode
    sas_cfg = OnlineConfig.model_validate(
        {
            "enabled": True,
            "provider": "azure_blob",
            "azure_account": "hdwacct",
            "azure_container": "releases",
            "auth": {"mode": "sas_token"},
        }
    )
    sas_client = AzureBlobRemoteClient(sas_cfg, RuntimeCredentials(sas_token="sv=2023-11-03&sig=abc"))
    out_url = sas_client._apply_auth(loc, {})
    assert "sv=2023-11-03&sig=abc" in out_url


def test_aws_s3_sigv4_and_endpoints() -> None:
    cfg_vh = OnlineConfig.model_validate(
        {
            "enabled": True,
            "provider": "aws_s3",
            "aws_bucket": "my-bucket",
            "aws_region": "us-west-2",
            "aws_prefix": "builds",
            "auth": {"mode": "access_key"},
        }
    )
    c_vh = AwsS3RemoteClient(cfg_vh, RuntimeCredentials(access_key_id="AKIAEXAMPLE", secret_access_key="secret123"))
    url_vh = c_vh._resolve_location(c_vh.resolve_manifest_location())
    assert url_vh == "https://my-bucket.s3.us-west-2.amazonaws.com/builds/latest.json"
    signed = c_vh.sign_sigv4("GET", url_vh, {})
    assert signed["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/")
    assert "x-amz-date" in signed
    assert "x-amz-content-sha256" in signed

    # Custom endpoint path-style (MinIO / R2)
    cfg_ep = OnlineConfig.model_validate(
        {
            "enabled": True,
            "provider": "aws_s3",
            "aws_bucket": "my-bucket",
            "aws_endpoint_url": "https://r2.example.com",
            "aws_path_style": True,
        }
    )
    c_ep = AwsS3RemoteClient(cfg_ep, RuntimeCredentials())
    assert c_ep._resolve_location("latest.json") == "https://r2.example.com/my-bucket/latest.json"


def test_ftp_and_ftps_remote_client(tmp_path: Path, monkeypatch) -> None:
    payload = b"ftp-payload-bytes"
    sha = compute_sha256_bytes(payload)

    class FakeFTP:
        def __init__(self, *args, **kwargs) -> None:
            self.logged_in = None
            self.pasv = None
            self.prot = False

        def connect(self, host, port):
            self.host = host
            self.port = port

        def login(self, user="anonymous", passwd=""):
            self.logged_in = (user, passwd)

        def prot_p(self):
            self.prot = True

        def set_pasv(self, val):
            self.pasv = val

        def size(self, path):
            return len(payload)

        def retrbinary(self, cmd, callback, blocksize=65536):
            if cmd.endswith("latest.json"):
                manifest = {
                    "version": "1.5.0",
                    "platforms": {
                        "windows": {"archive": {"fileName": "app.zip", "path": "app.zip", "sha256": sha, "sizeBytes": len(payload)}}
                    },
                }
                callback(json.dumps(manifest).encode("utf-8"))
            else:
                callback(payload)

        def quit(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr("ftplib.FTP", FakeFTP)
    monkeypatch.setattr("ftplib.FTP_TLS", FakeFTP)

    cfg = OnlineConfig.model_validate(
        {
            "enabled": True,
            "provider": "ftps",
            "host": "ftp.example.com",
            "remote_path": "/releases",
            "auth": {"mode": "credentials"},
        }
    )
    client = FtpRemoteClient(cfg, RuntimeCredentials(username="ftpu", password="ftpp"), use_tls=True)
    rel = client.fetch_manifest("windows")
    assert rel.version == "1.5.0"
    assert rel.platform_archive is not None
    dl = client.download_file(rel.platform_archive.location, tmp_path / "dl", "app.zip", sha, len(payload))
    assert dl.read_bytes() == payload


def compute_sha256_bytes(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest().lower()


def test_sftp_remote_client_host_key_pinning(tmp_path: Path, monkeypatch) -> None:
    import hashlib

    payload = b"sftp-archive-data"
    sha = compute_sha256_bytes(payload)
    key_bytes = b"mock-ssh-host-key-bytes"
    key_fp = hashlib.sha256(key_bytes).hexdigest().lower()

    fake_paramiko = ModuleType("paramiko")

    class FakeServerKey:
        def asbytes(self):
            return key_bytes

    class FakeSFTPFile:
        def __init__(self, content: bytes) -> None:
            self._bio = BytesIO(content)

        def read(self, n=-1):
            return self._bio.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeSFTPClient:
        @classmethod
        def from_transport(cls, transport):
            return cls()

        def stat(self, path):
            return type("Stat", (), {"st_size": len(payload)})()

        def open(self, path, mode="rb"):
            if path.endswith("latest.json"):
                m = {
                    "version": "3.0.0",
                    "platforms": {
                        "linux": {"archive": {"fileName": "app.tar.gz", "path": "app.tar.gz", "sha256": sha, "sizeBytes": len(payload)}}
                    },
                }
                return FakeSFTPFile(json.dumps(m).encode("utf-8"))
            return FakeSFTPFile(payload)

        def close(self):
            pass

    class FakeTransport:
        def __init__(self, addr):
            self.addr = addr
            self.banner_timeout = 30

        def start_client(self):
            pass

        def auth_password(self, username=None, password=None):
            pass

        def auth_publickey(self, username=None, key=None):
            pass

        def connect(self, username=None, password=None, pkey=None):
            pass

        def get_remote_server_key(self):
            return FakeServerKey()

        def close(self):
            pass

    fake_paramiko.Transport = FakeTransport  # type: ignore[attr-defined]
    fake_paramiko.SFTPClient = FakeSFTPClient  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "paramiko", fake_paramiko)

    cfg = OnlineConfig.model_validate(
        {
            "enabled": True,
            "provider": "sftp",
            "host": "sftp.example.com",
            "remote_path": "/pub",
            "auth": {"mode": "credentials", "host_key_sha256": f"sha256:{key_fp}"},
        }
    )
    client = SftpRemoteClient(cfg, RuntimeCredentials(username="sftpu", password="sftpp"))
    rel = client.fetch_manifest("linux")
    assert rel.version == "3.0.0"

    # Wrong host key pin must reject immediately
    bad_cfg = OnlineConfig.model_validate(
        {
            "enabled": True,
            "provider": "sftp",
            "host": "sftp.example.com",
            "auth": {"mode": "credentials", "host_key_sha256": "sha256:" + ("0" * 64)},
        }
    )
    bad_client = SftpRemoteClient(bad_cfg, RuntimeCredentials(username="sftpu", password="sftpp"))
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        bad_client.fetch_manifest("linux")


def test_build_expands_env_secrets_seals_bundle_and_strips_manifest(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TEST_S3_KEY_ID", "AKIATEST123")
    monkeypatch.setenv("TEST_S3_SECRET", "SuperBuildSecret99")

    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.buildseal", "name": "SealApp"},
            "payload": {"main_executable": "SealApp.exe"},
            "online": {
                "enabled": True,
                "provider": "aws_s3",
                "aws_bucket": "bkt",
                "auth": {
                    "mode": "access_key",
                    "access_key_id": "${TEST_S3_KEY_ID}",
                    "secret_access_key": "${TEST_S3_SECRET}",
                },
            },
        }
    )
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    _expand_and_seal_online_auth(manifest, bundle_dir)

    assert manifest.online.auth.secret_access_key is None
    assert "SuperBuildSecret99" not in manifest.to_json()
    seal_file = bundle_dir / "credentials.seal"
    assert seal_file.is_file()
    raw = unseal_bundle_credentials(seal_file.read_bytes(), "com.example.buildseal")
    assert raw["access_key_id"] == "AKIATEST123"
    assert raw["secret_access_key"] == "SuperBuildSecret99"

    # Missing env var must raise
    m_missing = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.buildseal2", "name": "SealApp2"},
            "payload": {"main_executable": "SealApp.exe"},
            "online": {
                "enabled": True,
                "provider": "https",
                "url": "https://cdn.example.com",
                "auth": {"mode": "bearer_token", "bearer_token": "${DOES_NOT_EXIST_TOKEN}"},
            },
        }
    )
    with pytest.raises(ValueError, match="DOES_NOT_EXIST_TOKEN"):
        _expand_and_seal_online_auth(m_missing, bundle_dir)


def test_cli_archive_and_repo_manifest_generates_packwrx_and_hdw_downloads_json(tmp_path: Path) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    src = tmp_path / "src_stage"
    src.mkdir()
    (src / "Demo.exe").write_bytes(b"win-binary")
    (src / "Demo.Linux").write_bytes(b"lin-binary")

    win_7z = assets / "Demo-1.2.3-win-x64.7z"
    lin_7z = assets / "demo-1.2.3-linux-x64.7z"
    assert cli_main(["archive", str(src), str(win_7z), "--format", "7z"]) == 0
    assert cli_main(["archive", str(src), str(lin_7z), "--format", "7z"]) == 0
    assert win_7z.is_file() and lin_7z.is_file()

    (assets / "Demo-Online-Setup-1.2.3-win-x64.exe").write_bytes(b"winonlineexe")
    (assets / "Demo-Setup-1.2.3-win-x64.exe").write_bytes(b"winexe")
    (assets / "demo-online-installer-1.2.3-linux-x64.run").write_bytes(b"linonlinerun")
    (assets / "demo-installer-1.2.3-linux-x64.run").write_bytes(b"linrun")

    out_pwx = tmp_path / "pwx.json"
    rc1 = cli_main(
        [
            "repo-manifest",
            str(assets),
            "--version",
            "1.2.3",
            "--base-url",
            "https://cdn.example.com/demo",
            "--output",
            str(out_pwx),
            "--format",
            "packwrx",
        ]
    )
    assert rc1 == 0
    data1 = json.loads(out_pwx.read_text(encoding="utf-8"))
    assert data1["version"] == "1.2.3"
    assert data1["platforms"]["windows"]["archive"]["sha256"] == compute_sha256(win_7z)
    assert data1["platforms"]["windows"]["installer"]["fileName"] == "Demo-Setup-1.2.3-win-x64.exe"
    assert data1["platforms"]["windows"]["onlineInstaller"]["fileName"] == "Demo-Online-Setup-1.2.3-win-x64.exe"
    assert data1["platforms"]["linux"]["installer"]["url"] == "https://cdn.example.com/demo/demo-installer-1.2.3-linux-x64.run"

    out_hdw = tmp_path / "hdw.json"
    rc2 = cli_main(
        [
            "repo-manifest",
            str(assets),
            "--version",
            "1.2.3",
            "--base-url",
            "https://cdn.example.com/demo",
            "--output",
            str(out_hdw),
            "--format",
            "hdw_downloads",
            "--product",
            "demo",
        ]
    )
    assert rc2 == 0
    data2 = json.loads(out_hdw.read_text(encoding="utf-8"))
    assert data2["product"] == "demo"
    assert data2["assets"]["windowsOnlineInstaller"]["fileName"] == "Demo-Online-Setup-1.2.3-win-x64.exe"
    assert data2["assets"]["windowsInstaller"]["fileName"] == "Demo-Setup-1.2.3-win-x64.exe"
    assert data2["assets"]["windowsPayload"]["fileName"] == "Demo-1.2.3-win-x64.7z"
    assert data2["assets"]["windowsPortable"] is None
    assert data2["assets"]["linuxOnlineInstaller"]["fileName"] == "demo-online-installer-1.2.3-linux-x64.run"
    assert data2["assets"]["linuxInstaller"]["fileName"] == "demo-installer-1.2.3-linux-x64.run"
    assert data2["assets"]["linuxPayload"]["fileName"] == "demo-1.2.3-linux-x64.7z"
    assert data2["assets"]["linuxTarGz"] is None

    # Verify HttpRemoteClient prefers windowsPayload / linuxPayload over legacy zip/tarball
    rel_win = parse_hdw_for_test(data2, "windows")
    assert rel_win.platform_archive is not None
    assert rel_win.platform_archive.file_name == "Demo-1.2.3-win-x64.7z"
    rel_lin = parse_hdw_for_test(data2, "linux")
    assert rel_lin.platform_archive is not None
    assert rel_lin.platform_archive.file_name == "demo-1.2.3-linux-x64.7z"


def test_sftp_host_key_verified_before_auth_and_redirect_strips_headers(tmp_path: Path, monkeypatch) -> None:
    import hashlib
    import urllib.request

    # 1. SFTP verifies host key BEFORE calling auth_publickey / auth_password and closes transport on mismatch
    call_order: list[str] = []

    class _FakeKey:
        def __init__(self, blob: bytes) -> None:
            self._blob = blob

        def asbytes(self) -> bytes:
            return self._blob

    class _FakeTransport:
        def __init__(self, sock) -> None:
            self.sock = sock
            self.closed = False

        def start_client(self) -> None:
            call_order.append("start_client")

        def get_remote_server_key(self):
            call_order.append("get_remote_server_key")
            return _FakeKey(b"server-host-key")

        def auth_password(self, user: str, pw: str) -> None:
            call_order.append("auth_password")

        def auth_publickey(self, user: str, key) -> None:
            call_order.append("auth_publickey")

        def close(self) -> None:
            call_order.append("close")
            self.closed = True

    fake_paramiko = ModuleType("paramiko")
    fake_paramiko.Transport = _FakeTransport  # type: ignore[attr-defined]
    fake_paramiko.SFTPClient = SimpleNamespace(from_transport=lambda t: SimpleNamespace(close=lambda: None))  # type: ignore[attr-defined]
    fake_paramiko.RSAKey = SimpleNamespace(from_private_key_file=lambda *a, **k: None)  # type: ignore[attr-defined]
    fake_paramiko.Ed25519Key = SimpleNamespace(from_private_key_file=lambda *a, **k: None)  # type: ignore[attr-defined]
    fake_paramiko.ECDSAKey = SimpleNamespace(from_private_key_file=lambda *a, **k: None)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "paramiko", fake_paramiko)

    wrong_pin = hashlib.sha256(b"other-key").hexdigest()
    cfg = OnlineConfig.model_validate(
        {
            "enabled": True,
            "provider": "sftp",
            "host": "files.example.com",
            "port": 22,
            "auth": {
                "mode": "credentials",
                "username": "alice",
                "password": "pw",
                "host_key_sha256": f"sha256:{wrong_pin}",
            },
        }
    )
    client = SftpRemoteClient(cfg, RuntimeCredentials())
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        client._connect()
    assert "auth_password" not in call_order
    assert call_order[:3] == ["start_client", "get_remote_server_key", "close"]

    # 2. _NoHttpsDowngradeRedirectHandler rejects file:// and strips auth on cross-host redirects
    handler = _NoHttpsDowngradeRedirectHandler()
    req = urllib.request.Request(
        "https://a.example.com/pkg.7z",
        headers={"Authorization": "Bearer secret", "X-API-Key": "k", "User-Agent": "PackWrx"},
    )
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(req, None, 302, "Found", {}, "file:///etc/passwd")
    redir = handler.redirect_request(req, None, 302, "Found", {}, "https://b.other.com/pkg.7z")
    assert redir is not None
    assert redir.get_header("Authorization") is None
    assert redir.get_header("X-api-key") is None


def test_http_json_url_azure_s3_prefix_and_ftp_cap(tmp_path: Path, monkeypatch) -> None:
    import urllib.parse

    # HttpRemoteClient resolves relative paths cleanly when url already points to latest.json
    http_cfg = OnlineConfig.model_validate(
        {
            "enabled": True,
            "provider": "https",
            "url": "https://cdn.example.com/rel/latest.json?v=1",
            "auth": {"mode": "bearer_token"},
        }
    )
    http_cli = HttpRemoteClient(http_cfg, RuntimeCredentials(bearer_token="tok"))
    assert http_cli.resolve_manifest_location() == "https://cdn.example.com/rel/latest.json?v=1"
    assert http_cli._resolve_location("payload/app.7z") == "https://cdn.example.com/rel/payload/app.7z"
    cross_req = http_cli._prepare_request("https://other.blob.core.windows.net/app.7z?sig=abc")
    assert cross_req.get_header("Authorization") is None
    same_req = http_cli._prepare_request("https://cdn.example.com/rel/app.7z")
    assert same_req.get_header("Authorization") == "Bearer tok"

    # AzureBlobRemoteClient & AwsS3RemoteClient prepend configured prefix once
    az_cfg = OnlineConfig.model_validate(
        {
            "enabled": True,
            "provider": "azure_blob",
            "azure_account": "myacct",
            "azure_container": "downloads",
            "azure_prefix": "cmakevis",
            "auth": {"mode": "none"},
        }
    )
    az_cli = AzureBlobRemoteClient(az_cfg, RuntimeCredentials())
    assert az_cli._resolve_location("CMakeVis-1.0-win-x64.7z") == "https://myacct.blob.core.windows.net/downloads/cmakevis/CMakeVis-1.0-win-x64.7z"
    assert az_cli._resolve_location("cmakevis/CMakeVis-1.0-win-x64.7z") == "https://myacct.blob.core.windows.net/downloads/cmakevis/CMakeVis-1.0-win-x64.7z"

    s3_cfg = OnlineConfig.model_validate(
        {
            "enabled": True,
            "provider": "aws_s3",
            "aws_bucket": "my-bucket",
            "aws_region": "us-east-1",
            "aws_path_style": True,
            "aws_prefix": "releases",
            "auth": {"mode": "none"},
        }
    )
    s3_cli = AwsS3RemoteClient(s3_cfg, RuntimeCredentials())
    resolved_s3 = s3_cli._resolve_location("my pkg/app.7z")
    assert resolved_s3 == "https://s3.us-east-1.amazonaws.com/my-bucket/releases/my%20pkg/app.7z"
    assert "%2520" not in urllib.parse.urlparse(resolved_s3).path

    # FtpRemoteClient enforces 16 MiB fetch_bytes cap
    class _FakeFtpConn:
        def sendcmd(self, cmd):
            return "200 ok"

        def size(self, path):
            return 32 * 1024 * 1024

        def retrbinary(self, cmd, cb, blocksize=65536):
            cb(b"x" * (16 * 1024 * 1024 + 10))

        def quit(self):
            pass

    ftp_cfg = OnlineConfig.model_validate({"enabled": True, "provider": "ftp", "host": "ftp.example.com"})
    ftp_cli = FtpRemoteClient(ftp_cfg, RuntimeCredentials())
    monkeypatch.setattr(ftp_cli, "_connect", lambda: _FakeFtpConn())
    with pytest.raises(ValueError, match="exceeds"):
        ftp_cli.fetch_bytes("huge.json")


def parse_hdw_for_test(raw: dict, plat: str):
    from packwrx.engine.remote import parse_remote_manifest

    cfg = OnlineConfig.model_validate({"enabled": True, "provider": "https", "url": "https://cdn.example.com/demo", "manifest_format": "hdw_downloads"})
    return parse_remote_manifest(raw, plat, cfg)


def test_parse_remote_manifest_prefers_platform_scoped_packages() -> None:
    from packwrx.engine.remote import parse_remote_manifest

    cfg = OnlineConfig.model_validate({"enabled": True, "provider": "https", "url": "https://cdn.example.com/demo", "manifest_format": "packwrx"})
    raw = {
        "schemaVersion": 1,
        "version": "1.2.0",
        "packages": {
            "shared": {"fileName": "shared-fallback.7z", "url": "https://cdn.example.com/shared-fallback.7z", "sha256": "a" * 64, "sizeBytes": 10},
            "studio-gui": {"fileName": "wrong-os.7z", "url": "https://cdn.example.com/wrong-os.7z", "sha256": "b" * 64, "sizeBytes": 10},
        },
        "platforms": {
            "windows": {
                "archive": {"fileName": "core-win.7z", "url": "https://cdn.example.com/core-win.7z", "sha256": "c" * 64, "sizeBytes": 10},
                "packages": {
                    "studio-gui": {"fileName": "studio-win.7z", "url": "https://cdn.example.com/studio-win.7z", "sha256": "d" * 64, "sizeBytes": 20},
                },
            },
            "linux": {
                "archive": {"fileName": "core-linux.7z", "url": "https://cdn.example.com/core-linux.7z", "sha256": "e" * 64, "sizeBytes": 10},
                "packages": {
                    "studio-gui": {"fileName": "studio-linux.7z", "url": "https://cdn.example.com/studio-linux.7z", "sha256": "f" * 64, "sizeBytes": 30},
                },
            },
        },
    }
    win = parse_remote_manifest(raw, "windows", cfg)
    lin = parse_remote_manifest(raw, "linux", cfg)
    assert win.packages["studio-gui"].asset.file_name == "studio-win.7z"
    assert lin.packages["studio-gui"].asset.file_name == "studio-linux.7z"
    assert win.packages["shared"].asset.file_name == "shared-fallback.7z"
    assert lin.packages["shared"].asset.file_name == "shared-fallback.7z"


def test_missing_sha256_rejected_and_sftp_unpinned_unknown_rejected(tmp_path: Path, monkeypatch) -> None:
    from packwrx.engine.remote import _parse_asset_dict, HttpRemoteClient
    from packwrx.engine.security import is_safe_web_url

    with pytest.raises(ValueError, match="Missing required SHA-256"):
        _parse_asset_dict({"fileName": "app.7z", "url": "https://cdn.example.com/app.7z"}, "archive")

    cfg = OnlineConfig.model_validate({"enabled": True, "provider": "https", "url": "https://cdn.example.com/demo"})
    cli = HttpRemoteClient(cfg, RuntimeCredentials())
    with pytest.raises(ValueError, match="Missing expected SHA-256"):
        cli._stream_to_file(tmp_path, "app.7z", lambda on_chunk, _set_total: on_chunk(b"abc"), expected_sha256="")

    assert is_safe_web_url("https://www.honeadevwrx.com/downloads")
    assert is_safe_web_url("http://localhost:8080/notes")
    assert not is_safe_web_url("file:///etc/passwd")
    assert not is_safe_web_url("javascript:alert(1)")
    assert not is_safe_web_url("ftp://example.com/file")

    # Unpinned SFTP host not in known_hosts must reject
    fake_paramiko = ModuleType("paramiko")

    class FakeServerKey:
        def get_name(self):
            return "ssh-ed25519"

        def asbytes(self):
            return b"unknown-host-key"

    class FakeTransport:
        def __init__(self, addr):
            self.banner_timeout = 30

        def start_client(self):
            pass

        def get_remote_server_key(self):
            return FakeServerKey()

        def close(self):
            pass

    fake_paramiko.Transport = FakeTransport  # type: ignore[attr-defined]
    fake_paramiko.SFTPClient = object()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "paramiko", fake_paramiko)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    sftp_cfg = OnlineConfig.model_validate(
        {"enabled": True, "provider": "sftp", "host": "unpinned.example.com", "auth": {"mode": "credentials"}}
    )
    sftp_cli = SftpRemoteClient(sftp_cfg, RuntimeCredentials(username="u", password="p"))
    with pytest.raises(ValueError, match="known_hosts"):
        sftp_cli.fetch_manifest("linux")


def test_prebuilt_helper_and_sign_command(tmp_path: Path, monkeypatch) -> None:
    import packwrx.builder.bundler as bundler

    manifest_path = tmp_path / "packwrx.json"
    manifest_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "app": {"id": "com.example.hlp", "name": "Hlp", "version": "1.0.0"},
                "payload": {"source_dir": "./src", "main_executable": "hlp.exe", "linux_executable": "hlp"},
                "uninstaller": {"mode": "gui", "executable_name": "uninstall"},
            }
        ),
        encoding="utf-8",
    )
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "hlp.exe").write_bytes(b"mz")
    prebuilt = tmp_path / "signed-uninstall.exe"
    prebuilt.write_bytes(b"SIGNED-HELPER")

    seen_helper: list[bytes] = []
    signed_calls: list[str] = []

    def fake_run_pyinstaller(entry_script, exe_base_name, dist_dir, **kwargs):
        out = dist_dir / f"{exe_base_name}.exe"
        dist_dir.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"FAKE-PYI")
        for src_p, _dst in kwargs.get("add_datas", []):
            h = Path(src_p) / "uninstaller" / "uninstall.exe"
            if h.is_file():
                seen_helper.append(h.read_bytes())
        return out

    monkeypatch.setattr(bundler, "_run_pyinstaller", fake_run_pyinstaller)
    monkeypatch.setattr(bundler, "_run_sign_command", lambda cmd, target: signed_calls.append(f"{cmd}::{target}"))

    out = bundler.build_installer(
        manifest_path,
        output_dir=tmp_path / "out",
        platform_override="windows",
        prebuilt_helper=prebuilt,
    )
    assert out.is_file()
    assert seen_helper == [b"SIGNED-HELPER"]

    built_h = bundler.build_helper(
        manifest_path,
        output_dir=tmp_path / "helper_out",
        platform_override="windows",
        sign_command="echo sign {file}",
    )
    assert built_h.is_file()
    assert len(signed_calls) == 1 and "echo sign {file}" in signed_calls[0]


def test_run_sign_command_handles_spaces_and_quoted_args(tmp_path: Path, monkeypatch) -> None:
    import packwrx.builder.bundler as bundler

    target = tmp_path / "dir with spaces" / "uninstall.exe"
    captured: list[list[str]] = []
    monkeypatch.setattr(
        bundler.subprocess,
        "run",
        lambda cmd, check=False: (captured.append(list(cmd)) or SimpleNamespace(returncode=0)),
    )
    bundler._run_sign_command('signtool sign /d "My App Name" "{file}"', target)
    assert len(captured) == 1
    assert captured[0] == ["signtool", "sign", "/d", "My App Name", str(target)]


def test_sftp_host_key_base64_case_sensitivity_and_padding(tmp_path: Path, monkeypatch) -> None:
    import base64
    import hashlib
    import types
    import sys

    key_bytes = b"ssh-ed25519-test-key-bytes-for-case-pin"
    digest = hashlib.sha256(key_bytes).digest()
    b64_padded = base64.b64encode(digest).decode("ascii")
    # Flip case of first alpha char to ensure wrong-case base64 is rejected
    wrong_case = "".join(
        (ch.lower() if ch.isupper() else ch.upper()) if idx == next(i for i, c in enumerate(b64_padded) if c.isalpha()) else ch
        for idx, ch in enumerate(b64_padded)
    )

    class FakeServerKey:
        def asbytes(self):
            return key_bytes

    class FakeTransport:
        def __init__(self, addr):
            self.banner_timeout = 10

        def start_client(self):
            pass

        def get_remote_server_key(self):
            return FakeServerKey()

        def auth_password(self, user, pw):
            pass

        def close(self):
            pass

    class FakeSftp:
        def close(self):
            pass

        def open(self, *a, **kw):
            raise FileNotFoundError("no manifest")

    fake_paramiko = types.ModuleType("paramiko")
    fake_paramiko.Transport = FakeTransport  # type: ignore[attr-defined]
    fake_paramiko.SFTPClient = types.SimpleNamespace(from_transport=lambda t: FakeSftp())  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "paramiko", fake_paramiko)

    # Wrong-case Base64 pin MUST fail
    cfg_bad = OnlineConfig.model_validate(
        {"enabled": True, "provider": "sftp", "host": "h.example.com", "auth": {"mode": "credentials", "host_key_sha256": f"SHA256:{wrong_case}"}}
    )
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        SftpRemoteClient(cfg_bad, RuntimeCredentials(username="u", password="p")).fetch_manifest("linux")

    # Exact-case padded SHA256:<b64>= pin MUST pass host-key verification
    cfg_ok = OnlineConfig.model_validate(
        {"enabled": True, "provider": "sftp", "host": "h.example.com", "auth": {"mode": "credentials", "host_key_sha256": f"SHA256:{b64_padded}"}}
    )
    with pytest.raises(FileNotFoundError):
        SftpRemoteClient(cfg_ok, RuntimeCredentials(username="u", password="p")).fetch_manifest("linux")


def test_save_updater_state_does_not_deadlock_inside_install_lock(tmp_path: Path) -> None:
    import time
    from packwrx.engine.online_updater import load_updater_state, save_updater_state
    from packwrx.engine.receipt import InstallReceipt
    from packwrx.engine.security import acquire_install_lock

    inst_dir = tmp_path / "app"
    inst_dir.mkdir()
    InstallReceipt(
        appId="com.example.lockfree",
        appName="LockFree",
        version="1.0.0",
        scope="user",
        platform="windows" if os.name == "nt" else "linux",
        installDir=str(inst_dir),
        files=[],
    ).save(inst_dir)
    t0 = time.monotonic()
    with acquire_install_lock("com.example.lockfree", scope="user"):
        save_updater_state(inst_dir, {"skippedVersion": "1.2.3"}, scope="user", app_id="com.example.lockfree")
    elapsed = time.monotonic() - t0
    assert elapsed < 2.0
    assert load_updater_state(inst_dir, scope="user", app_id="com.example.lockfree").get("skippedVersion") == "1.2.3"


def test_sftp_non_ascii_pin_raises_value_error_and_non_dict_updater_returns_unavailable(monkeypatch, tmp_path: Path) -> None:
    import sys
    import types
    from packwrx.engine import updater
    from packwrx.engine.remote import RuntimeCredentials, SftpRemoteClient
    from packwrx.schema.manifest import OnlineConfig

    class _FakeKey:
        def asbytes(self) -> bytes:
            return b"fake-key"

    class _FakeTransport:
        def __init__(self, _addr):
            self.banner_timeout = 10
        def start_client(self): pass
        def get_remote_server_key(self): return _FakeKey()
        def close(self): pass

    fake_paramiko = types.ModuleType("paramiko")
    fake_paramiko.Transport = _FakeTransport  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "paramiko", fake_paramiko)
    cfg = OnlineConfig.model_validate(
        {"enabled": True, "provider": "sftp", "host": "h.example.com", "auth": {"mode": "credentials", "host_key_sha256": "SHA256:ééé"}}
    )
    with pytest.raises(ValueError, match="non-ASCII"):
        SftpRemoteClient(cfg, RuntimeCredentials(username="u", password="p")).fetch_manifest("linux")

    class _FakeResp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, _n=-1): return b"[]"

    class _FakeOpener:
        def open(self, _req, timeout=10): return _FakeResp()

    monkeypatch.setattr(updater, "_build_https_opener", lambda: _FakeOpener())
    monkeypatch.setattr(updater, "detect_packwrx_install", lambda _roots=None: ("portable", None, None))
    res = updater.check_for_updates(current_version="1.0.0")
    assert res.status == "unavailable"
