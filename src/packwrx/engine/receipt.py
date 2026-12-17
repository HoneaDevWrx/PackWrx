"""Install receipt (.hdw-install.json) serialization for PackWrx and app update detection."""

from __future__ import annotations

import datetime
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

RECEIPT_FILENAME = ".hdw-install.json"


@dataclass
class InstallReceipt:
    """Install metadata persisted into the target install directory."""

    schemaVersion: int = 1
    installer: str = "packwrx"
    packwrxVersion: str = "1.0.0"
    appId: str = ""
    appName: str = ""
    version: str = ""
    platform: str = ""
    installDir: str = ""
    mainExecutable: str = ""
    uninstallerPath: str = ""
    installedAtUtc: str = ""
    files: list[str] = field(default_factory=list)
    shortcuts: list[str] = field(default_factory=list)
    symlinks: list[str] = field(default_factory=list)
    pathEntries: list[str] = field(default_factory=list)
    uninstallRegistryKey: str = ""
    desktopFile: str = ""
    iconFile: str = ""

    def save(self, install_dir: str | Path) -> Path:
        if not self.installedAtUtc:
            self.installedAtUtc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        target = Path(install_dir) / RECEIPT_FILENAME
        target.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")
        return target

    @classmethod
    def load(cls, install_dir: str | Path) -> InstallReceipt | None:
        target = Path(install_dir) / RECEIPT_FILENAME
        if not target.is_file():
            return None
        data = json.loads(target.read_text(encoding="utf-8-sig"))
        known_fields = {f for f in cls.__dataclass_fields__}
        filtered = {k: v for k, v in data.items() if k in known_fields}
        return cls(**filtered)
