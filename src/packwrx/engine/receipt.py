"""Install receipt (.hdw-install.json) serialization for PackWrx and app update detection."""

from __future__ import annotations

import datetime
import json
import os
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
    scope: str = "user"
    installMode: str = "offline"
    installDir: str = ""
    mainExecutable: str = ""
    uninstallerPath: str = ""
    updaterPath: str = ""
    updateTaskName: str = ""
    updateSchedulerFiles: list[str] = field(default_factory=list)
    linuxProfileFiles: list[str] = field(default_factory=list)
    autoUpdateEnabled: bool = False
    onlineProvider: str = ""
    selectedComponents: list[str] = field(default_factory=list)
    componentFiles: dict[str, list[str]] = field(default_factory=dict)
    packageVersions: dict[str, str] = field(default_factory=dict)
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
        dest_dir = Path(install_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = dest_dir / RECEIPT_FILENAME
        tmp_target = dest_dir / f"{RECEIPT_FILENAME}.tmp"
        tmp_target.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_target, target)
        return target

    @classmethod
    def load(cls, install_dir: str | Path) -> InstallReceipt | None:
        target = Path(install_dir) / RECEIPT_FILENAME
        if not target.is_file():
            return None
        data = json.loads(target.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            return None
        known_fields = {f for f in cls.__dataclass_fields__}
        filtered = {k: v for k, v in data.items() if k in known_fields}
        return cls(**filtered)
