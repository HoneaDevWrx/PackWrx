"""Themed Qt6 Maintenance Tool wizard for updates, component changes, and uninstall."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from packwrx.engine.elevation import is_dir_writable_by_current_user, is_elevated, relaunch_elevated
from packwrx.engine.hooks import InstallContext
from packwrx.engine.installer import UninstallEngine
from packwrx.engine.maintenance import (
    ComponentChangePlan,
    apply_component_changes,
    get_installed_components,
    load_maintenance_state,
    plan_component_changes,
)
from packwrx.engine.online_updater import (
    AppUpdateStatus,
    apply_framework_update,
    apply_installed_app_update,
    check_installed_app_update,
    load_updater_state,
)
from packwrx.engine.receipt import InstallReceipt
from packwrx.engine.security import is_safe_web_url, resolve_bundle_file
from packwrx.schema.manifest import PackWrxManifest
from packwrx.themes.presets import ResolvedTheme, resolve_theme
from packwrx.themes.stylesheet import build_stylesheet
from packwrx.ui.assets import load_pixmap, load_window_icon
from packwrx.ui.pages import InstallingPage, UninstallConfirmPage
from packwrx.ui.style import apply_packwrx_style
from packwrx.ui.widgets import FramelessTitleBar, StepSidebar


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

    def __init__(self, install_dir: Path, status: AppUpdateStatus | None) -> None:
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

    def __init__(self, install_dir: Path, status: AppUpdateStatus | None) -> None:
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


class _ModifyComponentsWorker(QThread):
    progress = Signal(int, str)
    log = Signal(str)
    finished_result = Signal(bool, str)

    def __init__(self, install_dir: Path, target_ids: set[str]) -> None:
        super().__init__()
        self._install_dir = install_dir
        self._target_ids = set(target_ids)

    def run(self) -> None:
        try:
            ok, msg = apply_component_changes(
                self._install_dir,
                self._target_ids,
                progress_cb=lambda pct, text: self.progress.emit(pct, text),
                log_cb=lambda text: self.log.emit(text),
            )
            self.finished_result.emit(ok, msg)
        except Exception as exc:
            self.finished_result.emit(False, str(exc))


class _ElevateOpWorker(QThread):
    finished_code = Signal(int, str)

    def __init__(self, args: list[str]) -> None:
        super().__init__()
        self._args = list(args)

    def run(self) -> None:
        try:
            rc = relaunch_elevated(
                self._args,
                gui_mode=True,
                silent=True,
                entry_module="packwrx.runtime.uninstall_entry",
            )
            self.finished_code.emit(rc, "")
        except Exception as exc:
            self.finished_code.emit(-1, str(exc))


class _UninstallWorker(QThread):
    progress = Signal(int, str)
    log = Signal(str)
    finished_result = Signal(bool, str)

    def __init__(self, engine: UninstallEngine, ctx: InstallContext) -> None:
        super().__init__()
        self._engine = engine
        self._ctx = ctx

    def run(self) -> None:
        self._ctx.progress_callback = lambda p, m: self.progress.emit(p, m)
        self._ctx.log_callback = lambda m: self.log.emit(m)
        try:
            self._engine.run_uninstall(self._ctx)
            self.finished_result.emit(True, "Uninstall complete.")
        except Exception as exc:
            self.finished_result.emit(False, str(exc))


class MaintenanceWizard(QWidget):
    """Frameless modern Qt6 Maintenance Tool for checking updates, modifying components, and uninstalling."""

    def __init__(
        self,
        manifest: PackWrxManifest,
        bundle_dir: Path,
        install_dir: Path,
        initial_view: str = "home",
        preview_status: AppUpdateStatus | None = None,
    ) -> None:
        super().__init__()
        self.manifest = manifest
        self.bundle_dir = bundle_dir
        self.install_dir = install_dir
        self.theme: ResolvedTheme = resolve_theme(manifest.theme)
        self.icon_path = resolve_bundle_file(bundle_dir, manifest.branding.icon)
        self.logo_path = resolve_bundle_file(bundle_dir, manifest.branding.logo) or self.icon_path

        self._receipt: InstallReceipt | None = InstallReceipt.load(install_dir)
        self._update_status: AppUpdateStatus | None = preview_status
        self._preview_status: AppUpdateStatus | None = preview_status
        self._check_worker: _CheckUpdateWorker | None = None
        self._op_worker: QThread | None = None
        self._active_op_kind: str = ""
        self._active_return_page: int = 0
        self._comp_checks: dict[str, QCheckBox] = {}
        self._comp_badges: dict[str, QLabel] = {}
        self._installed_comp_ids: set[str] = set()
        self._is_uninstalled: bool = False

        self.setWindowTitle(f"{manifest.app.effective_display_name} Maintenance")
        self.setWindowIcon(load_window_icon(self.icon_path))
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(840, 560)
        self.setMinimumSize(740, 480)

        self._build_ui()
        apply_packwrx_style(self, self.theme)
        self.setStyleSheet(build_stylesheet(self.theme))
        self._refresh_home_summary()

        if initial_view == "updates" and self.manifest.online.enabled:
            self._open_updates_page()
        elif initial_view == "components" and self._has_optional_components():
            self._open_components_page()
        elif initial_view == "uninstall":
            self._open_uninstall_page()

    def _has_optional_components(self) -> bool:
        return any(not c.required for c in self.manifest.packages)

    def _current_scope(self) -> str:
        return self._receipt.scope if self._receipt and self._receipt.scope else self.manifest.install.scope

    def _needs_elevation(self) -> bool:
        if is_elevated():
            return False
        if self._current_scope() == "machine":
            return True
        return not is_dir_writable_by_current_user(self.install_dir)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        frame = QFrame()
        frame.setObjectName("WizardFrame")
        f_lay = QVBoxLayout(frame)
        f_lay.setContentsMargins(0, 0, 0, 0)
        f_lay.setSpacing(0)

        f_lay.addWidget(
            FramelessTitleBar(f"{self.manifest.app.effective_display_name} Maintenance", self.icon_path, self)
        )

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self.sidebar = StepSidebar(
            self.manifest,
            self.theme,
            self.logo_path,
            None,
            ["Maintenance", "Configure", "Progress", "Complete"],
            section_title="MAINTENANCE",
        )
        body.addWidget(self.sidebar)

        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)

        stage = QFrame()
        stage.setObjectName("ContentStage")
        s_lay = QVBoxLayout(stage)
        s_lay.setContentsMargins(26, 22, 26, 18)

        self.stack = QStackedWidget()
        self.home_page = self._build_home_page()
        self.update_page = self._build_update_page()
        self.components_page = self._build_components_page()
        self.uninstall_page = UninstallConfirmPage(self.manifest, self.theme, self.install_dir, self.logo_path)
        self.progress_page = InstallingPage(
            f"Maintaining {self.manifest.app.name}",
            "Applying your requested changes...",
        )
        self.complete_page = self._build_complete_page()

        self.stack.addWidget(self.home_page)       # 0
        self.stack.addWidget(self.update_page)     # 1
        self.stack.addWidget(self.components_page) # 2
        self.stack.addWidget(self.uninstall_page)  # 3
        self.stack.addWidget(self.progress_page)   # 4
        self.stack.addWidget(self.complete_page)   # 5

        s_lay.addWidget(self.stack, 1)
        right_col.addWidget(stage, 1)

        footer = QFrame()
        footer.setObjectName("ActionFooter")
        footer.setFixedHeight(62)
        foot_lay = QHBoxLayout(footer)
        foot_lay.setContentsMargins(26, 10, 26, 10)
        foot_lay.setSpacing(10)

        self.back_btn = QPushButton("Back")
        self.back_btn.setObjectName("SecondaryButton")
        self.back_btn.clicked.connect(self._go_home)
        foot_lay.addWidget(self.back_btn)

        self.close_btn = QPushButton("Close")
        self.close_btn.setObjectName("SecondaryButton")
        self.close_btn.clicked.connect(self.close)
        foot_lay.addWidget(self.close_btn)

        foot_lay.addStretch(1)

        self.home_after_done_btn = QPushButton("Back to Maintenance")
        self.home_after_done_btn.setObjectName("SecondaryButton")
        self.home_after_done_btn.clicked.connect(self._go_home)
        foot_lay.addWidget(self.home_after_done_btn)

        self.action_btn = QPushButton("Continue")
        self.action_btn.setObjectName("PrimaryButton")
        self.action_btn.clicked.connect(self._on_action_clicked)
        foot_lay.addWidget(self.action_btn)

        right_col.addWidget(footer)
        body.addLayout(right_col, 1)
        f_lay.addLayout(body, 1)
        outer.addWidget(frame)
        self._sync_footer()

    def _build_home_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        hero = QFrame()
        hero.setObjectName("HeroCard")
        h_lay = QHBoxLayout(hero)
        h_lay.setContentsMargins(16, 14, 16, 14)
        h_lay.setSpacing(14)

        icon_lbl = QLabel()
        icon_lbl.setPixmap(load_pixmap(self.logo_path, 48, 48))
        h_lay.addWidget(icon_lbl)

        info_col = QVBoxLayout()
        info_col.setSpacing(3)
        title = QLabel(f"Manage {self.manifest.app.effective_display_name}")
        title.setObjectName("PageTitle")
        info_col.addWidget(title)
        self.summary_label = QLabel("")
        self.summary_label.setObjectName("PageSubtitle")
        self.summary_label.setWordWrap(True)
        info_col.addWidget(self.summary_label)
        self.components_summary_label = QLabel("")
        self.components_summary_label.setObjectName("MutedLabel")
        self.components_summary_label.setWordWrap(True)
        info_col.addWidget(self.components_summary_label)
        h_lay.addLayout(info_col, 1)
        lay.addWidget(hero)

        self.updates_card_btn = self._make_action_card(
            "Check for Updates",
            "Check the online release channel and install updates without losing your configuration.",
            "Check Now",
            "PrimaryButton",
            self._open_updates_page,
        )
        self.updates_card_btn.setVisible(self.manifest.online.enabled)
        lay.addWidget(self.updates_card_btn)

        self.components_card_btn = self._make_action_card(
            "Add or Remove Components",
            "Change which optional components are installed on this machine.",
            "Modify Components",
            "SecondaryButton",
            self._open_components_page,
        )
        self.components_card_btn.setVisible(self._has_optional_components())
        lay.addWidget(self.components_card_btn)

        self.uninstall_card_btn = self._make_action_card(
            f"Uninstall {self.manifest.app.name}",
            "Remove installed files, shortcuts, PATH entries, and uninstall registration.",
            "Uninstall",
            "DangerButton",
            self._open_uninstall_page,
        )
        lay.addWidget(self.uninstall_card_btn)

        lay.addStretch(1)
        return page

    def _make_action_card(
        self,
        title: str,
        description: str,
        button_text: str,
        button_object_name: str,
        callback,
    ) -> QFrame:
        card = QFrame()
        card.setObjectName("GlassCard")
        c_lay = QHBoxLayout(card)
        c_lay.setContentsMargins(16, 12, 16, 12)
        c_lay.setSpacing(12)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        t_lbl = QLabel(title)
        t_lbl.setStyleSheet(f"color: {self.theme.text_primary}; font-size: 14px; font-weight: 700;")
        text_col.addWidget(t_lbl)
        d_lbl = QLabel(description)
        d_lbl.setObjectName("MutedLabel")
        d_lbl.setWordWrap(True)
        text_col.addWidget(d_lbl)
        c_lay.addLayout(text_col, 1)

        btn = QPushButton(button_text)
        btn.setObjectName(button_object_name)
        btn.clicked.connect(callback)
        c_lay.addWidget(btn)
        return card

    def _build_update_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        title = QLabel("Software Updates")
        title.setObjectName("PageTitle")
        lay.addWidget(title)

        card = QFrame()
        card.setObjectName("GlassCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(16, 14, 16, 14)
        c_lay.setSpacing(8)

        self.update_status_lbl = QLabel("Ready to check for updates.")
        self.update_status_lbl.setStyleSheet(f"color: {self.theme.text_primary}; font-size: 14px; font-weight: 600;")
        self.update_status_lbl.setWordWrap(True)
        c_lay.addWidget(self.update_status_lbl)

        self.update_detail_lbl = QLabel("")
        self.update_detail_lbl.setObjectName("MutedLabel")
        self.update_detail_lbl.setWordWrap(True)
        c_lay.addWidget(self.update_detail_lbl)

        btn_row = QHBoxLayout()
        self.recheck_btn = QPushButton("Check Again")
        self.recheck_btn.setObjectName("SecondaryButton")
        self.recheck_btn.clicked.connect(self._start_update_check)
        btn_row.addWidget(self.recheck_btn)

        self.release_notes_btn = QPushButton("View Release Notes ↗")
        self.release_notes_btn.setObjectName("GhostLinkBtn")
        self.release_notes_btn.setVisible(False)
        self.release_notes_btn.clicked.connect(self._open_release_notes)
        btn_row.addWidget(self.release_notes_btn)
        btn_row.addStretch(1)
        c_lay.addLayout(btn_row)

        lay.addWidget(card)

        self.fw_update_card = QFrame()
        self.fw_update_card.setObjectName("CalloutAccent")
        fw_lay = QVBoxLayout(self.fw_update_card)
        fw_lay.setContentsMargins(16, 12, 16, 12)
        fw_lay.setSpacing(6)
        fw_hdr = QLabel("INSTALLER FRAMEWORK UPDATE")
        fw_hdr.setStyleSheet(
            f"color: {self.theme.accent_secondary}; font-size: 10.5px; font-weight: 700; letter-spacing: 0.6px;"
        )
        fw_lay.addWidget(fw_hdr)
        self.fw_update_detail_lbl = QLabel("")
        self.fw_update_detail_lbl.setStyleSheet(f"color: {self.theme.text_secondary}; font-size: 12.5px;")
        self.fw_update_detail_lbl.setWordWrap(True)
        fw_lay.addWidget(self.fw_update_detail_lbl)
        fw_btn_row = QHBoxLayout()
        self.fw_update_btn = QPushButton("Update Maintenance Tool && Restart")
        self.fw_update_btn.setObjectName("PrimaryButton")
        self.fw_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fw_update_btn.clicked.connect(self._start_framework_update)
        fw_btn_row.addWidget(self.fw_update_btn)
        fw_btn_row.addStretch(1)
        fw_lay.addLayout(fw_btn_row)
        self.fw_update_card.setVisible(False)
        lay.addWidget(self.fw_update_card)

        lay.addStretch(1)
        return page

    def _build_components_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        title = QLabel("Add or Remove Components")
        title.setObjectName("PageTitle")
        lay.addWidget(title)

        sub = QLabel("Select the components you want installed. Required components stay selected.")
        sub.setObjectName("PageSubtitle")
        sub.setWordWrap(True)
        lay.addWidget(sub)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner_lay = QVBoxLayout(inner)
        inner_lay.setContentsMargins(0, 0, 6, 0)
        inner_lay.setSpacing(8)

        self._comp_checks.clear()
        self._comp_badges.clear()
        for comp in self.manifest.packages:
            card = QFrame()
            card.setObjectName("GlassCard")
            row = QVBoxLayout(card)
            row.setContentsMargins(12, 10, 12, 10)
            row.setSpacing(3)

            top = QHBoxLayout()
            cb = QCheckBox(comp.name.replace("&", "&&"))
            cb.setChecked(comp.required)
            cb.setEnabled(not comp.required)
            cb.stateChanged.connect(self._update_components_diff)
            top.addWidget(cb, 1)

            badge = QLabel("")
            badge.setObjectName("VersionPill")
            top.addWidget(badge)
            row.addLayout(top)

            meta_parts: list[str] = []
            if comp.description:
                meta_parts.append(comp.description)
            if comp.size_mb:
                meta_parts.append(f"~{comp.size_mb:.0f} MB")
            if meta_parts:
                desc = QLabel("  •  ".join(meta_parts))
                desc.setObjectName("MutedLabel")
                desc.setWordWrap(True)
                row.addWidget(desc)

            self._comp_checks[comp.id] = cb
            self._comp_badges[comp.id] = badge
            inner_lay.addWidget(card)

        inner_lay.addStretch(1)
        scroll.setWidget(inner)
        lay.addWidget(scroll, 1)

        self.comp_diff_label = QLabel("No changes selected.")
        self.comp_diff_label.setObjectName("MutedLabel")
        self.comp_diff_label.setWordWrap(True)
        lay.addWidget(self.comp_diff_label)
        return page

    def _build_complete_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        self.done_title_lbl = QLabel("Maintenance Complete")
        self.done_title_lbl.setObjectName("PageTitle")
        lay.addWidget(self.done_title_lbl)

        self.done_summary_lbl = QLabel("")
        self.done_summary_lbl.setObjectName("PageSubtitle")
        self.done_summary_lbl.setWordWrap(True)
        lay.addWidget(self.done_summary_lbl)

        self.done_log_box = QPlainTextEdit()
        self.done_log_box.setReadOnly(True)
        lay.addWidget(self.done_log_box, 1)
        return page

    def _refresh_home_summary(self) -> None:
        self._receipt = InstallReceipt.load(self.install_dir)
        ver = self._receipt.version if self._receipt and self._receipt.version else self.manifest.app.version
        scope_label = "All Users (Machine)" if self._current_scope() == "machine" else "Current User"
        self.summary_label.setText(f"Version v{ver}  •  {scope_label}\n{self.install_dir}")
        if self.manifest.packages:
            states = get_installed_components(self.manifest, self._receipt)
            self._installed_comp_ids = {s.id for s in states if s.installed}
            names = [s.name for s in states if s.installed]
            self.components_summary_label.setText(
                f"Installed components ({len(names)}/{len(states)}): {', '.join(names) or 'none'}"
            )
        else:
            self._installed_comp_ids = set()
            self.components_summary_label.setText("")

    def _sync_footer(self) -> None:
        idx = self.stack.currentIndex()
        if idx == 0:
            self.sidebar.set_active_step(0)
            self.back_btn.setVisible(False)
            self.close_btn.setVisible(True)
            self.close_btn.setEnabled(True)
            self.home_after_done_btn.setVisible(False)
            self.action_btn.setVisible(False)
        elif idx == 1:
            self.sidebar.set_active_step(1)
            self.back_btn.setVisible(True)
            self.back_btn.setEnabled(True)
            self.close_btn.setVisible(False)
            self.home_after_done_btn.setVisible(False)
            self.action_btn.setVisible(True)
            self._set_action_button("Install Update", "PrimaryButton")
            can_install = self._update_status is not None and self._update_status.status == "update_available"
            self.action_btn.setEnabled(can_install)
        elif idx == 2:
            self.sidebar.set_active_step(1)
            self.back_btn.setVisible(True)
            self.back_btn.setEnabled(True)
            self.close_btn.setVisible(False)
            self.home_after_done_btn.setVisible(False)
            self.action_btn.setVisible(True)
            self._set_action_button("Apply Changes", "PrimaryButton")
            self._update_components_diff()
        elif idx == 3:
            self.sidebar.set_active_step(1)
            self.back_btn.setVisible(True)
            self.back_btn.setEnabled(True)
            self.close_btn.setVisible(False)
            self.home_after_done_btn.setVisible(False)
            self.action_btn.setVisible(True)
            self._set_action_button(f"Uninstall {self.manifest.app.name}", "DangerButton")
            self.action_btn.setEnabled(True)
        elif idx == 4:
            self.sidebar.set_active_step(2)
            self.back_btn.setVisible(False)
            self.close_btn.setVisible(False)
            self.home_after_done_btn.setVisible(False)
            self.action_btn.setVisible(True)
            self.action_btn.setEnabled(False)
        elif idx == 5:
            self.sidebar.set_active_step(3)
            self.back_btn.setVisible(False)
            self.close_btn.setVisible(False)
            self.home_after_done_btn.setVisible(not self._is_uninstalled)
            self.action_btn.setVisible(True)
            self._set_action_button("Close", "PrimaryButton")
            self.action_btn.setEnabled(True)

    def _set_action_button(self, text: str, obj_name: str) -> None:
        self.action_btn.setText(text)
        if self.action_btn.objectName() != obj_name:
            self.action_btn.setObjectName(obj_name)
            self.action_btn.style().unpolish(self.action_btn)
            self.action_btn.style().polish(self.action_btn)

    def _go_home(self) -> None:
        if self._op_worker is not None and self._op_worker.isRunning():
            return
        self._refresh_home_summary()
        self.stack.setCurrentIndex(0)
        self._sync_footer()

    def _open_updates_page(self) -> None:
        self.stack.setCurrentIndex(1)
        self._sync_footer()
        if self._preview_status is not None:
            self._on_update_check_done(self._preview_status)
        else:
            self._start_update_check()

    def _open_components_page(self) -> None:
        self._receipt = InstallReceipt.load(self.install_dir)
        states = get_installed_components(self.manifest, self._receipt)
        self._installed_comp_ids = {s.id for s in states if s.installed}
        for s in states:
            cb = self._comp_checks.get(s.id)
            if cb is not None:
                cb.blockSignals(True)
                cb.setChecked(s.required or s.installed)
                cb.blockSignals(False)
        self.stack.setCurrentIndex(2)
        self._sync_footer()

    def _open_uninstall_page(self) -> None:
        self.stack.setCurrentIndex(3)
        self._sync_footer()

    def _selected_component_ids(self) -> set[str]:
        return {
            comp.id
            for comp in self.manifest.packages
            if comp.required or (comp.id in self._comp_checks and self._comp_checks[comp.id].isChecked())
        }

    def _current_component_plan(self) -> ComponentChangePlan:
        return plan_component_changes(self.manifest, self._receipt, self._selected_component_ids())

    def _update_components_diff(self) -> None:
        if not self.manifest.packages:
            return
        plan = self._current_component_plan()
        for comp in self.manifest.packages:
            badge = self._comp_badges.get(comp.id)
            if badge is None:
                continue
            if comp.required:
                badge.setText("Required")
            elif comp.id in plan.to_add:
                badge.setText("Will Install")
            elif comp.id in plan.to_remove:
                badge.setText("Will Remove")
            elif comp.id in plan.installed_ids:
                badge.setText("Installed")
            else:
                badge.setText("Not Installed")
        if plan.has_changes:
            parts: list[str] = []
            if plan.to_add:
                parts.append(f"+{len(plan.to_add)} to install")
            if plan.to_remove:
                parts.append(f"-{len(plan.to_remove)} to remove")
            note = f"Changes: {', '.join(parts)}"
            if plan.requires_full_reconcile:
                note += " (full online package sync)"
            self.comp_diff_label.setText(note)
        else:
            self.comp_diff_label.setText("No changes selected.")
        if self.stack.currentIndex() == 2:
            self.action_btn.setEnabled(plan.has_changes)

    def _start_update_check(self) -> None:
        if self._check_worker is not None and self._check_worker.isRunning():
            return
        self._update_status = None
        self.recheck_btn.setEnabled(False)
        self.release_notes_btn.setVisible(False)
        self.fw_update_card.setVisible(False)
        self.update_status_lbl.setText("Checking for updates...")
        self.update_detail_lbl.setText("Contacting configured release source...")
        if self.stack.currentIndex() == 1:
            self.action_btn.setEnabled(False)
        self._check_worker = _CheckUpdateWorker(self.install_dir)
        self._check_worker.completed.connect(self._on_update_check_done)
        self._check_worker.start()

    def _on_update_check_done(self, status: AppUpdateStatus) -> None:
        self._update_status = status
        self.recheck_btn.setEnabled(True)
        fw_avail = bool(status.framework_update_available and status.framework_asset is not None)
        if fw_avail:
            self.fw_update_detail_lbl.setText(
                f"PackWrx Maintenance Tool v{status.latest_packwrx_version} is available "
                f"(installed: v{status.current_packwrx_version}). Update the Maintenance Tool first "
                "to refresh the updater and component manager before applying application updates."
            )
            self.fw_update_card.setVisible(True)
        else:
            self.fw_update_card.setVisible(False)
        if status.status == "update_available":
            if fw_avail and status.latest_version == status.current_version and not status.package_updates:
                self.update_status_lbl.setText(f"Maintenance Tool update available: v{status.latest_packwrx_version}")
            else:
                self.update_status_lbl.setText(f"Update available: v{status.latest_version}")
            self.update_detail_lbl.setText(status.message)
        elif status.status == "up_to_date":
            self.update_status_lbl.setText("Up to date")
            self.update_detail_lbl.setText(status.message)
        else:
            self.update_status_lbl.setText("Update check error")
            self.update_detail_lbl.setText(status.message)
        self.release_notes_btn.setVisible(is_safe_web_url(status.release_notes_url))
        if self.stack.currentIndex() == 1:
            self.action_btn.setEnabled(status.status == "update_available")

    def _start_framework_update(self) -> None:
        if self._update_status is None or not self._update_status.framework_update_available:
            return
        self._active_op_kind = "framework"
        self._active_return_page = 1
        if self._needs_elevation():
            self._enter_progress_page(
                "Updating Maintenance Tool",
                "Waiting for administrator approval and updating PackWrx framework...",
                indeterminate=True,
            )
            worker = _ElevateOpWorker(["--apply-framework-update", "--silent", "--dir", str(self.install_dir)])
            worker.finished_code.connect(self._on_elevated_op_done)
            self._op_worker = worker
            worker.start()
            return
        self._enter_progress_page("Updating Maintenance Tool", "Downloading and applying PackWrx framework update...")
        worker = _ApplyFrameworkUpdateWorker(self.install_dir, self._update_status)
        worker.progress.connect(self.progress_page.set_progress)
        worker.log.connect(self.progress_page.append_log)
        worker.finished_result.connect(self._on_op_finished)
        self._op_worker = worker
        worker.start()

    def _relaunch_maintenance_updates(self) -> None:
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

    def _open_release_notes(self) -> None:
        if self._update_status and is_safe_web_url(self._update_status.release_notes_url):
            QDesktopServices.openUrl(QUrl(self._update_status.release_notes_url.strip()))

    def _on_action_clicked(self) -> None:
        idx = self.stack.currentIndex()
        if idx == 1:
            self._start_update_apply()
        elif idx == 2:
            self._start_component_modify()
        elif idx == 3:
            self._start_uninstall()
        elif idx == 5:
            self.close()

    def _enter_progress_page(self, heading: str, subtitle: str, *, indeterminate: bool = False) -> None:
        self.progress_page.title_lbl.setText(heading) if hasattr(self.progress_page, "title_lbl") else None
        self.progress_page.status_label.setText(subtitle)
        self.progress_page.log_box.clear()
        if indeterminate:
            self.progress_page.progress_bar.setRange(0, 0)
        else:
            self.progress_page.progress_bar.setRange(0, 100)
            self.progress_page.progress_bar.setValue(0)
        self.stack.setCurrentIndex(4)
        self._sync_footer()

    def _start_update_apply(self) -> None:
        if self._update_status is None or self._update_status.status != "update_available":
            return
        self._active_op_kind = "update"
        self._active_return_page = 1
        if self._needs_elevation():
            self._enter_progress_page(
                "Installing Update",
                "Waiting for administrator approval and applying update...",
                indeterminate=True,
            )
            worker = _ElevateOpWorker(["--apply-update", "--silent", "--dir", str(self.install_dir)])
            worker.finished_code.connect(self._on_elevated_op_done)
            self._op_worker = worker
            worker.start()
            return
        self._enter_progress_page("Installing Update", "Downloading and installing update...")
        worker = _ApplyUpdateWorker(self.install_dir, self._update_status)
        worker.progress.connect(self.progress_page.set_progress)
        worker.log.connect(self.progress_page.append_log)
        worker.finished_result.connect(self._on_op_finished)
        self._op_worker = worker
        worker.start()

    def _start_component_modify(self) -> None:
        plan = self._current_component_plan()
        if not plan.has_changes:
            return
        self._active_op_kind = "components"
        self._active_return_page = 2
        if self._needs_elevation():
            comp_arg = ",".join(sorted(plan.target_ids)) or "none"
            self._enter_progress_page(
                "Updating Components",
                "Waiting for administrator approval and applying component changes...",
                indeterminate=True,
            )
            worker = _ElevateOpWorker(
                ["--modify-components", "--silent", "--dir", str(self.install_dir), "--components", comp_arg]
            )
            worker.finished_code.connect(self._on_elevated_op_done)
            self._op_worker = worker
            worker.start()
            return
        self._enter_progress_page("Updating Components", "Applying component changes...")
        worker = _ModifyComponentsWorker(self.install_dir, plan.target_ids)
        worker.progress.connect(self.progress_page.set_progress)
        worker.log.connect(self.progress_page.append_log)
        worker.finished_result.connect(self._on_op_finished)
        self._op_worker = worker
        worker.start()

    def _start_uninstall(self) -> None:
        if self._needs_elevation():
            cancel_codes = (1223,) if os.name == "nt" else (1223, 126, 127)

            def _restore() -> None:
                self.show()
                self.raise_()
                self.activateWindow()
                QApplication.processEvents()

            self.hide()
            QApplication.processEvents()
            try:
                rc = relaunch_elevated(
                    ["--uninstall", "--confirm-uninstall", "--dir", str(self.install_dir)],
                    gui_mode=True,
                    entry_module="packwrx.runtime.uninstall_entry",
                )
            except Exception as exc:
                _restore()
                QMessageBox.critical(self, "Administrator Privileges Required", str(exc))
                return
            if rc == 0:
                self.close()
                return
            _restore()
            if rc not in cancel_codes:
                QMessageBox.critical(self, "Uninstall Failed", f"Elevated uninstaller exited with code {rc}.")
            return

        self._active_op_kind = "uninstall"
        self._active_return_page = 3
        self._enter_progress_page("Uninstalling", f"Removing {self.manifest.app.effective_display_name}...")
        ctx = InstallContext(
            manifest=self.manifest,
            bundle_dir=self.bundle_dir,
            install_dir=self.install_dir,
            platform="windows" if os.name == "nt" else "linux",
        )
        worker = _UninstallWorker(UninstallEngine(self.manifest, self.bundle_dir, self.install_dir), ctx)
        worker.progress.connect(self.progress_page.set_progress)
        worker.log.connect(self.progress_page.append_log)
        worker.finished_result.connect(self._on_op_finished)
        self._op_worker = worker
        worker.start()

    def _on_elevated_op_done(self, rc: int, err: str) -> None:
        self.progress_page.progress_bar.setRange(0, 100)
        cancel_codes = (1223,) if os.name == "nt" else (1223, 126, 127)
        if rc in cancel_codes:
            self.stack.setCurrentIndex(self._active_return_page)
            self._sync_footer()
            return
        if rc == 0:
            self.progress_page.set_progress(100, "Complete")
            if self._active_op_kind == "framework":
                msg = "PackWrx Maintenance Tool updated successfully."
            elif self._active_op_kind == "update":
                msg = "Update installed successfully."
            else:
                msg = "Component changes applied successfully."
            self._on_op_finished(True, msg)
            return
        detail = err
        if not detail:
            if self._active_op_kind in ("update", "framework"):
                detail = str(load_updater_state(self.install_dir).get("lastError") or "")
            else:
                detail = str(load_maintenance_state(self.install_dir).get("lastError") or "")
        msg = detail or f"Elevated operation failed (exit code {rc})."
        self._on_op_finished(False, msg)

    def _on_op_finished(self, ok: bool, message: str) -> None:
        self.progress_page.progress_bar.setRange(0, 100)
        if ok:
            if self._active_op_kind == "framework" and self._preview_status is None:
                self._refresh_home_summary()
                self._relaunch_maintenance_updates()
                self.close()
                return
            self._refresh_home_summary()
            self._is_uninstalled = self._active_op_kind == "uninstall"
            self.done_title_lbl.setText(
                f"{self.manifest.app.name} Removed" if self._is_uninstalled else "Maintenance Complete"
            )
            self.done_summary_lbl.setText(message)
            self.done_log_box.setPlainText(self.progress_page.log_box.toPlainText())
            self.stack.setCurrentIndex(5)
            self._sync_footer()
        else:
            self.progress_page.append_log(f"ERROR: {message}")
            self.progress_page.status_label.setText(message)
            QMessageBox.critical(self, "Maintenance Failed", message)
            self.stack.setCurrentIndex(self._active_return_page)
            self._sync_footer()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._op_worker is not None and self._op_worker.isRunning():
            event.ignore()
            return
        if self._check_worker is not None and self._check_worker.isRunning():
            self._check_worker.wait(500)
            if self._check_worker.isRunning():
                event.ignore()
                return
        super().closeEvent(event)


def run_gui_maintenance(
    manifest: PackWrxManifest,
    bundle_dir: Path,
    install_dir: Path,
    initial_view: str = "home",
) -> int:
    """Launch the modern PySide6 Maintenance Tool wizard."""
    app = QApplication.instance() or QApplication(sys.argv[:1])
    wizard = MaintenanceWizard(manifest, bundle_dir, install_dir, initial_view=initial_view)
    wizard.show()
    return app.exec()
