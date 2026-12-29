"""Themed Qt6 standalone updater dialog for PackWrx-managed online applications."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from packwrx.engine.elevation import is_elevated, relaunch_elevated
from packwrx.engine.online_updater import (
    AppUpdateStatus,
    apply_framework_update,
    apply_installed_app_update,
    check_installed_app_update,
    load_updater_state,
    skip_version,
)
from packwrx.engine.receipt import InstallReceipt
from packwrx.engine.security import is_safe_web_url, resolve_bundle_file
from packwrx.schema.manifest import PackWrxManifest
from packwrx.themes.presets import ResolvedTheme, resolve_theme
from packwrx.themes.stylesheet import build_stylesheet
from packwrx.ui.assets import load_pixmap, load_window_icon
from packwrx.ui.style import apply_packwrx_style
from packwrx.ui.widgets import FramelessTitleBar


class _CheckUpdateWorker(QThread):
    completed = Signal(object)

    def __init__(self, install_dir: Path) -> None:
        super().__init__()
        self._install_dir = install_dir

    def run(self) -> None:
        status = check_installed_app_update(self._install_dir, ignore_skipped=True)
        self.completed.emit(status)


class _ApplyUpdateWorker(QThread):
    progress = Signal(int, str)
    log = Signal(str)
    finished_result = Signal(bool, str)

    def __init__(self, install_dir: Path, status: AppUpdateStatus) -> None:
        super().__init__()
        self._install_dir = install_dir
        self._status = status

    def run(self) -> None:
        try:
            ok, msg = apply_installed_app_update(
                self._install_dir,
                status=self._status,
                scheduled=False,
                progress_cb=lambda pct, text: self.progress.emit(pct, text),
                log_cb=lambda text: self.log.emit(text),
            )
            self.finished_result.emit(ok, msg)
        except Exception as exc:
            self.finished_result.emit(False, str(exc))


class _ApplyFrameworkUpdateWorker(QThread):
    progress = Signal(int, str)
    log = Signal(str)
    finished_result = Signal(bool, str)

    def __init__(self, install_dir: Path, status: AppUpdateStatus) -> None:
        super().__init__()
        self._install_dir = install_dir
        self._status = status

    def run(self) -> None:
        try:
            ok, msg = apply_framework_update(
                self._install_dir,
                status=self._status,
                progress_cb=lambda pct, text: self.progress.emit(pct, text),
                log_cb=lambda text: self.log.emit(text),
            )
            self.finished_result.emit(ok, msg)
        except Exception as exc:
            self.finished_result.emit(False, str(exc))


class _ElevateUpdateWorker(QThread):
    finished_code = Signal(int, str)

    def __init__(self, install_dir: Path, *, framework_only: bool = False) -> None:
        super().__init__()
        self._install_dir = install_dir
        self._framework_only = framework_only

    def run(self) -> None:
        flag = "--apply-framework-update" if self._framework_only else "--apply-update"
        try:
            rc = relaunch_elevated(
                [flag, "--silent", "--dir", str(self._install_dir)],
                gui_mode=True,
                silent=True,
                entry_module="packwrx.runtime.uninstall_entry",
            )
            self.finished_code.emit(rc, "")
        except Exception as exc:
            self.finished_code.emit(-1, str(exc))


class UpdateDialog(QWidget):
    """Frameless modern Qt6 update checker & installer dialog for installed PackWrx apps."""

    def __init__(
        self,
        manifest: PackWrxManifest,
        bundle_dir: Path,
        install_dir: Path,
        initial_status: AppUpdateStatus | None = None,
        auto_check: bool = True,
    ) -> None:
        super().__init__()
        self.manifest = manifest
        self.bundle_dir = bundle_dir
        self.install_dir = install_dir
        self.theme: ResolvedTheme = resolve_theme(manifest.theme)
        self.icon_path = resolve_bundle_file(bundle_dir, manifest.branding.icon)
        self.logo_path = resolve_bundle_file(bundle_dir, manifest.branding.logo) or self.icon_path

        self._status: AppUpdateStatus | None = initial_status
        self._check_worker: _CheckUpdateWorker | None = None
        self._apply_worker: _ApplyUpdateWorker | None = None

        self.setWindowTitle(f"{manifest.app.effective_display_name} Updates")
        self.setWindowIcon(load_window_icon(self.icon_path))
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(620, 440)
        self.setMinimumSize(540, 380)

        self._build_ui()
        apply_packwrx_style(self, self.theme)
        self.setStyleSheet(build_stylesheet(self.theme))

        if initial_status is not None:
            self._apply_status(initial_status)
        elif auto_check:
            self._start_check()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        frame = QFrame()
        frame.setObjectName("WizardFrame")
        f_lay = QVBoxLayout(frame)
        f_lay.setContentsMargins(0, 0, 0, 0)
        f_lay.setSpacing(0)

        f_lay.addWidget(
            FramelessTitleBar(f"{self.manifest.app.effective_display_name} — Updater", self.icon_path, self)
        )

        content = QFrame()
        content.setObjectName("ContentStage")
        c_lay = QVBoxLayout(content)
        c_lay.setContentsMargins(24, 20, 24, 16)
        c_lay.setSpacing(14)

        hero = QFrame()
        hero.setObjectName("HeroCard")
        h_lay = QHBoxLayout(hero)
        h_lay.setContentsMargins(16, 16, 16, 16)
        h_lay.setSpacing(14)

        logo_lbl = QLabel()
        logo_lbl.setPixmap(load_pixmap(self.logo_path, 52, 52))
        logo_lbl.setFixedSize(52, 52)
        h_lay.addWidget(logo_lbl)

        text_col = QVBoxLayout()
        text_col.setSpacing(4)
        self.title_lbl = QLabel("Checking for updates...")
        self.title_lbl.setObjectName("PageTitle")
        self.title_lbl.setWordWrap(True)
        text_col.addWidget(self.title_lbl)

        self.subtitle_lbl = QLabel(
            f"Installed version: v{self.manifest.app.version}  •  {self.install_dir}"
        )
        self.subtitle_lbl.setObjectName("PageSubtitle")
        self.subtitle_lbl.setWordWrap(True)
        text_col.addWidget(self.subtitle_lbl)
        h_lay.addLayout(text_col, 1)
        c_lay.addWidget(hero)

        status_card = QFrame()
        status_card.setObjectName("GlassCard")
        s_lay = QVBoxLayout(status_card)
        s_lay.setContentsMargins(14, 14, 14, 14)
        s_lay.setSpacing(10)

        self.detail_lbl = QLabel("Querying configured PackWrx online package source...")
        self.detail_lbl.setStyleSheet(f"color: {self.theme.text_secondary}; font-size: 13px;")
        self.detail_lbl.setWordWrap(True)
        s_lay.addWidget(self.detail_lbl)

        self.notes_btn = QPushButton("View Release Notes ↗")
        self.notes_btn.setObjectName("GhostLinkBtn")
        self.notes_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.notes_btn.setVisible(False)
        self.notes_btn.clicked.connect(self._open_release_notes)
        s_lay.addWidget(self.notes_btn)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        s_lay.addWidget(self.progress_bar)

        self.fw_update_card = QFrame()
        self.fw_update_card.setObjectName("CalloutAccent")
        fw_lay = QVBoxLayout(self.fw_update_card)
        fw_lay.setContentsMargins(12, 10, 12, 10)
        fw_lay.setSpacing(6)
        fw_hdr = QLabel("INSTALLER FRAMEWORK UPDATE")
        fw_hdr.setStyleSheet(
            f"color: {self.theme.accent_secondary}; font-size: 10px; font-weight: 700; letter-spacing: 0.6px;"
        )
        fw_lay.addWidget(fw_hdr)
        self.fw_update_detail_lbl = QLabel("")
        self.fw_update_detail_lbl.setStyleSheet(f"color: {self.theme.text_secondary}; font-size: 12px;")
        self.fw_update_detail_lbl.setWordWrap(True)
        fw_lay.addWidget(self.fw_update_detail_lbl)
        self.fw_update_btn = QPushButton("Update Maintenance Tool && Restart")
        self.fw_update_btn.setObjectName("PrimaryButton")
        self.fw_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fw_update_btn.clicked.connect(self._on_framework_update_now)
        fw_lay.addWidget(self.fw_update_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self.fw_update_card.setVisible(False)
        s_lay.addWidget(self.fw_update_card)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setVisible(False)
        self.log_box.setMinimumHeight(110)
        s_lay.addWidget(self.log_box, 1)

        c_lay.addWidget(status_card, 1)
        f_lay.addWidget(content, 1)

        footer = QFrame()
        footer.setObjectName("ActionFooter")
        footer.setFixedHeight(60)
        foot_lay = QHBoxLayout(footer)
        foot_lay.setContentsMargins(24, 10, 24, 10)
        foot_lay.setSpacing(10)

        self.skip_btn = QPushButton("Skip Version")
        self.skip_btn.setObjectName("SecondaryButton")
        self.skip_btn.setVisible(False)
        self.skip_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.skip_btn.clicked.connect(self._on_skip)
        foot_lay.addWidget(self.skip_btn)

        foot_lay.addStretch(1)

        self.close_btn = QPushButton("Close")
        self.close_btn.setObjectName("SecondaryButton")
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.close)
        foot_lay.addWidget(self.close_btn)

        self.update_btn = QPushButton("Update Now")
        self.update_btn.setObjectName("PrimaryButton")
        self.update_btn.setVisible(False)
        self.update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_btn.clicked.connect(self._on_update_now)
        foot_lay.addWidget(self.update_btn)

        f_lay.addWidget(footer)
        outer.addWidget(frame)

    def _start_check(self) -> None:
        self.progress_bar.setRange(0, 0)
        self._check_worker = _CheckUpdateWorker(self.install_dir)
        self._check_worker.completed.connect(self._apply_status)
        self._check_worker.start()

    def _apply_status(self, status: AppUpdateStatus) -> None:
        self._status = status
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100 if status.status == "up_to_date" else 0)
        self.notes_btn.setVisible(is_safe_web_url(status.release_notes_url))

        fw_avail = bool(status.framework_update_available and status.framework_asset is not None)
        if fw_avail:
            self.fw_update_detail_lbl.setText(
                f"PackWrx Maintenance Tool v{status.latest_packwrx_version} is available "
                f"(installed: v{status.current_packwrx_version})."
            )
            self.fw_update_card.setVisible(True)
        else:
            self.fw_update_card.setVisible(False)

        if status.status == "update_available":
            self.title_lbl.setText(f"Update Available: v{status.latest_version}")
            self.subtitle_lbl.setText(
                f"Installed: v{status.current_version}  →  Available: v{status.latest_version}"
            )
            pkg_msg = ""
            if status.package_updates:
                names = ", ".join(f"{k} ({v[0]} → {v[1]})" for k, v in status.package_updates.items())
                pkg_msg = f"\nComponent updates: {names}"
            self.detail_lbl.setText(
                f"A SHA-256 verified update is ready to download and replace the existing installation.{pkg_msg}"
            )
            self.update_btn.setVisible(True)
            self.update_btn.setEnabled(True)
            self.skip_btn.setVisible(bool(status.latest_version))
            self.close_btn.setText("Remind Later")
        elif status.status == "up_to_date":
            self.title_lbl.setText(f"{status.app_name} is Up to Date")
            self.subtitle_lbl.setText(f"Version v{status.current_version}")
            self.detail_lbl.setText(status.message)
            self.update_btn.setVisible(False)
            self.skip_btn.setVisible(False)
            self.close_btn.setText("Close")
        else:
            self.title_lbl.setText("Update Check Unavailable")
            self.subtitle_lbl.setText(f"Installed version: v{status.current_version}")
            self.detail_lbl.setText(status.message)
            self.update_btn.setVisible(False)
            self.skip_btn.setVisible(False)
            self.close_btn.setText("Close")

    def _open_release_notes(self) -> None:
        if self._status and is_safe_web_url(self._status.release_notes_url):
            QDesktopServices.openUrl(QUrl(self._status.release_notes_url.strip()))

    def _on_skip(self) -> None:
        if self._status and self._status.latest_version:
            skip_version(self.install_dir, self._status.latest_version)
        self.close()

    def _on_update_now(self) -> None:
        if not self._status or (self._apply_worker and self._apply_worker.isRunning()):
            return
        if getattr(self, "_elevate_worker", None) and self._elevate_worker.isRunning():
            return

        if self._status.scope == "machine" and not is_elevated():
            self.update_btn.setEnabled(False)
            self.skip_btn.setEnabled(False)
            self.close_btn.setEnabled(False)
            self.title_lbl.setText("Updating with administrator privileges...")
            self.detail_lbl.setText("Waiting for the elevated updater to finish.")
            self.progress_bar.setRange(0, 0)
            self._elevate_worker = _ElevateUpdateWorker(self.install_dir)
            self._elevate_worker.finished_code.connect(self._on_elevated_update_finished)
            self._elevate_worker.start()
            return

        self.update_btn.setEnabled(False)
        self.skip_btn.setEnabled(False)
        self.close_btn.setEnabled(False)
        self.log_box.setVisible(True)
        self.title_lbl.setText(f"Updating to v{self._status.latest_version}...")
        self.progress_bar.setValue(5)

        self._apply_worker = _ApplyUpdateWorker(self.install_dir, self._status)
        self._apply_worker.progress.connect(self._on_progress)
        self._apply_worker.log.connect(self.log_box.appendPlainText)
        self._apply_worker.finished_result.connect(self._on_apply_finished)
        self._apply_worker.start()

    def _on_progress(self, pct: int, msg: str) -> None:
        self.progress_bar.setValue(pct)
        if msg:
            self.detail_lbl.setText(msg)

    def _on_framework_update_now(self) -> None:
        if not self._status or not self._status.framework_update_available:
            return
        if (self._apply_worker and self._apply_worker.isRunning()) or (
            getattr(self, "_elevate_worker", None) and self._elevate_worker.isRunning()
        ):
            return
        self._updating_framework = True
        self.fw_update_btn.setEnabled(False)
        self.update_btn.setEnabled(False)
        self.skip_btn.setEnabled(False)
        self.close_btn.setEnabled(False)
        self.title_lbl.setText("Updating Maintenance Tool...")
        self.progress_bar.setRange(0, 0 if self._status.scope == "machine" and not is_elevated() else 100)
        if self._status.scope == "machine" and not is_elevated():
            self.detail_lbl.setText("Waiting for administrator approval...")
            self._elevate_worker = _ElevateUpdateWorker(self.install_dir, framework_only=True)
            self._elevate_worker.finished_code.connect(self._on_elevated_update_finished)
            self._elevate_worker.start()
            return
        self.log_box.setVisible(True)
        self._apply_worker = _ApplyFrameworkUpdateWorker(self.install_dir, self._status)
        self._apply_worker.progress.connect(self._on_progress)
        self._apply_worker.log.connect(self.log_box.appendPlainText)
        self._apply_worker.finished_result.connect(self._on_apply_finished)
        self._apply_worker.start()

    def _relaunch_updated_maintenance(self) -> None:
        receipt = InstallReceipt.load(self.install_dir)
        exe_str = (receipt.uninstallerPath or receipt.updaterPath) if receipt else ""
        exe = Path(exe_str) if exe_str else None
        if exe is None or not exe.is_file():
            return
        cmd = [str(exe), "--maintenance", "--view", "updates", "--dir", str(self.install_dir)]
        try:
            if os.name == "nt":
                subprocess.Popen(
                    cmd,
                    cwd=str(self.install_dir),
                    creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                    close_fds=True,
                )
            else:
                subprocess.Popen(
                    cmd,
                    cwd=str(self.install_dir),
                    start_new_session=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
        except OSError:
            pass

    def _on_apply_finished(self, ok: bool, msg: str) -> None:
        self.close_btn.setEnabled(True)
        self.close_btn.setText("Close")
        if ok:
            if getattr(self, "_updating_framework", False):
                self._updating_framework = False
                self._relaunch_updated_maintenance()
                self.close()
                return
            self.progress_bar.setValue(100)
            self.title_lbl.setText("Update Complete")
            self.detail_lbl.setText(msg)
            self.update_btn.setVisible(False)
            self.skip_btn.setVisible(False)
        else:
            self._updating_framework = False
            self.fw_update_btn.setEnabled(True)
            self.title_lbl.setText("Update Failed")
            self.detail_lbl.setText(msg)
            self.update_btn.setEnabled(True)
            self.skip_btn.setEnabled(True)

    def _on_elevated_update_finished(self, rc: int, err: str) -> None:
        self.progress_bar.setRange(0, 100)
        self.close_btn.setEnabled(True)
        is_fw = bool(getattr(self, "_updating_framework", False))
        self._updating_framework = False
        if err:
            self.fw_update_btn.setEnabled(True)
            self.title_lbl.setText("Elevation Failed")
            self.detail_lbl.setText(err)
            self.update_btn.setEnabled(True)
            self.skip_btn.setEnabled(True)
            QMessageBox.critical(self, "Elevation Failed", err)
            return
        if rc == 0:
            if is_fw:
                self._relaunch_updated_maintenance()
                self.close()
                return
            self.title_lbl.setText("Update Complete")
            self.detail_lbl.setText(
                f"{self.manifest.app.effective_display_name} was updated cleanly."
            )
            self.progress_bar.setValue(100)
            self.update_btn.setVisible(False)
            self.skip_btn.setVisible(False)
            self.close_btn.setText("Close")
        elif rc in ((1223,) if os.name == "nt" else (1223, 126, 127)):
            self.fw_update_btn.setEnabled(True)
            self.title_lbl.setText(f"Update Available: v{self._status.latest_version}" if self._status else "Update Available")
            self.detail_lbl.setText("Administrator prompt was cancelled.")
            self.update_btn.setEnabled(True)
            self.skip_btn.setEnabled(True)
        else:
            self.fw_update_btn.setEnabled(True)
            detail = str(load_updater_state(self.install_dir).get("lastError") or "") or f"Elevated updater exited with code {rc}."
            self.title_lbl.setText("Update Failed")
            self.detail_lbl.setText(detail)
            self.update_btn.setEnabled(True)
            self.skip_btn.setEnabled(True)
            QMessageBox.critical(self, "Update Failed", detail)

    def closeEvent(self, event: QCloseEvent) -> None:
        elev = getattr(self, "_elevate_worker", None)
        if (
            (self._apply_worker is not None and self._apply_worker.isRunning())
            or (self._check_worker is not None and self._check_worker.isRunning())
            or (elev is not None and elev.isRunning())
        ):
            event.ignore()
            return
        super().closeEvent(event)


def run_gui_updater(
    manifest: PackWrxManifest,
    bundle_dir: Path,
    install_dir: Path,
    initial_status: AppUpdateStatus | None = None,
) -> int:
    """Launch the themed PackWrx UpdateDialog for an installed application."""
    app = QApplication.instance() or QApplication(sys.argv[:1])
    dlg = UpdateDialog(manifest, bundle_dir, install_dir, initial_status=initial_status)
    dlg.show()
    return app.exec()
