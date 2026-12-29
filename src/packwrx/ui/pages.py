"""Modern wizard pages for PackWrx installer and uninstaller UIs."""

from __future__ import annotations

from collections.abc import Callable
import os
import shutil
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from packwrx.engine.dependencies import DependencyStatus
from packwrx.engine.existing import (
    ExistingInstallation,
    detect_existing_installations,
    format_existing_install_notice,
)
from packwrx.engine.os_integration import default_install_dir
from packwrx.engine.remote import RuntimeCredentials, test_remote_connection
from packwrx.schema.manifest import CustomPageConfig, OnlineConfig, PackWrxManifest
from packwrx.themes.presets import ResolvedTheme
from packwrx.ui.assets import load_pixmap, render_fallback_hero_banner


def _header_block(title: str, subtitle: str) -> QVBoxLayout:
    box = QVBoxLayout()
    box.setSpacing(4)
    t_lbl = QLabel(title)
    t_lbl.setObjectName("PageTitle")
    t_lbl.setWordWrap(True)
    s_lbl = QLabel(subtitle)
    s_lbl.setObjectName("PageSubtitle")
    s_lbl.setWordWrap(True)
    box.addWidget(t_lbl)
    box.addWidget(s_lbl)
    return box


class WelcomePage(QWidget):
    """Crisp branded landing page anchored by a full-width vector hero banner."""

    def __init__(
        self,
        manifest: PackWrxManifest,
        theme: ResolvedTheme,
        logo_path: Path | None,
        hero_banner_path: Path | None,
        existing_installations: list[ExistingInstallation] | None = None,
    ) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        # Full-width hero banner card (SVG banner or crisp architectural fallback)
        banner_frame = QFrame()
        banner_frame.setObjectName("BannerFrame")
        banner_lay = QVBoxLayout(banner_frame)
        banner_lay.setContentsMargins(1, 1, 1, 1)
        banner_lbl = QLabel()
        banner_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if hero_banner_path and hero_banner_path.is_file():
            pm = load_pixmap(hero_banner_path, 580, 203)
        else:
            pm = render_fallback_hero_banner(manifest, theme, logo_path, 580, 203)
        banner_lbl.setPixmap(pm)
        banner_lbl.setStyleSheet("border: none; background: transparent;")
        banner_lay.addWidget(banner_lbl)
        layout.addWidget(banner_frame)

        # Title, tagline & concise description
        copy_col = QVBoxLayout()
        copy_col.setSpacing(6)
        welcome_lbl = QLabel(f"Install {manifest.app.effective_display_name}")
        welcome_lbl.setObjectName("PageTitle")
        welcome_lbl.setWordWrap(True)
        copy_col.addWidget(welcome_lbl)

        tagline = manifest.app.tagline or f"Version {manifest.app.version} by {manifest.app.publisher}"
        tag_lbl = QLabel(tagline)
        tag_lbl.setStyleSheet(f"color: {theme.text_secondary}; font-size: 13.5px; font-weight: 500;")
        tag_lbl.setWordWrap(True)
        copy_col.addWidget(tag_lbl)

        if manifest.app.description:
            desc_lbl = QLabel(manifest.app.description)
            desc_lbl.setStyleSheet(f"color: {theme.text_muted}; font-size: 12.5px; line-height: 1.4;")
            desc_lbl.setWordWrap(True)
            copy_col.addWidget(desc_lbl)

        layout.addLayout(copy_col)

        # Flat horizontal metadata strip
        meta_strip = QFrame()
        meta_strip.setObjectName("MetaStrip")
        m_lay = QHBoxLayout(meta_strip)
        m_lay.setContentsMargins(14, 10, 14, 10)
        m_lay.setSpacing(18)

        def _add_meta_item(label: str, value: str) -> None:
            col = QVBoxLayout()
            col.setSpacing(1)
            k = QLabel(label.upper())
            k.setStyleSheet(f"color: {theme.text_muted}; font-size: 10px; font-weight: 700; letter-spacing: 0.6px;")
            v = QLabel(value)
            v.setStyleSheet(f"color: {theme.text_primary}; font-size: 12.5px; font-weight: 600;")
            col.addWidget(k)
            col.addWidget(v)
            m_lay.addLayout(col)

        _add_meta_item("Version", manifest.app.version)
        _add_meta_item("Publisher", manifest.app.publisher)
        if manifest.packages:
            _add_meta_item("Packages", f"{len(manifest.packages)} components")
        m_lay.addStretch(1)
        layout.addWidget(meta_strip)

        if existing_installations:
            ex = existing_installations[0]
            ex_card = QFrame()
            ex_card.setObjectName("CalloutWarning")
            ex_lay = QVBoxLayout(ex_card)
            ex_lay.setContentsMargins(14, 10, 14, 10)
            ex_lay.setSpacing(3)
            ex_hdr = QLabel("PREVIOUS INSTALLATION DETECTED")
            ex_hdr.setStyleSheet(f"color: {theme.warning}; font-size: 10.5px; font-weight: 700; letter-spacing: 0.6px;")
            ex_lay.addWidget(ex_hdr)
            ex_ver_label = (
                f"v{ex.installed_version}"
                if ex.installed_version and ex.installed_version.strip().lower() != "unknown"
                else "an existing version"
            )
            ex_txt = QLabel(
                f"Found {ex_ver_label} at {ex.install_dir}. "
                "Existing files will be cleanly replaced during installation."
            )
            ex_txt.setStyleSheet(f"color: {theme.text_secondary}; font-size: 12px;")
            ex_txt.setWordWrap(True)
            ex_lay.addWidget(ex_txt)
            layout.addWidget(ex_card)

        layout.addStretch(1)

        if manifest.app.copyright:
            meta_lbl = QLabel(manifest.app.copyright)
            meta_lbl.setObjectName("MutedLabel")
            meta_lbl.setWordWrap(True)
            layout.addWidget(meta_lbl)


class LicensePage(QWidget):
    """Scrollable license agreement acceptance page."""

    def __init__(self, manifest: PackWrxManifest, license_text: str) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        layout.addLayout(
            _header_block(
                "License Agreement",
                f"Review the terms for {manifest.app.effective_display_name} before installing.",
            )
        )

        viewer = QPlainTextEdit()
        viewer.setReadOnly(True)
        viewer.setPlainText(license_text)
        layout.addWidget(viewer, 1)

        self.accept_checkbox = QCheckBox("I accept the terms in the License Agreement")
        layout.addWidget(self.accept_checkbox)


class DependenciesPage(QWidget):
    """Displays pre-install runtime/dependency checks with live re-check."""

    def __init__(self, manifest: PackWrxManifest, theme: ResolvedTheme, check_fn) -> None:
        super().__init__()
        self._theme = theme
        self._check_fn = check_fn
        self._statuses: list[DependencyStatus] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        layout.addLayout(
            _header_block(
                "System & Dependency Checks",
                f"Verify recommended runtimes and environment prerequisites for {manifest.app.name}.",
            )
        )

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._container = QWidget()
        self._list_layout = QVBoxLayout(self._container)
        self._list_layout.setContentsMargins(0, 0, 4, 0)
        self._list_layout.setSpacing(8)
        scroll.setWidget(self._container)
        layout.addWidget(scroll, 1)

        bottom_row = QHBoxLayout()
        self.summary_label = QLabel("")
        self.summary_label.setObjectName("MutedLabel")
        bottom_row.addWidget(self.summary_label, 1)

        recheck_btn = QPushButton("Re-check Environment")
        recheck_btn.setObjectName("SecondaryButton")
        recheck_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        recheck_btn.clicked.connect(self.refresh)
        bottom_row.addWidget(recheck_btn)
        layout.addLayout(bottom_row)

        self.refresh()

    def refresh(self) -> None:
        while self._list_layout.count():
            child = self._list_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        self._statuses = self._check_fn()
        t = self._theme
        missing_required = 0
        missing_optional = 0

        for st in self._statuses:
            if st.skipped_for_platform:
                continue
            card = QFrame()
            card.setObjectName("GlassCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(12, 10, 12, 10)
            row.setSpacing(10)

            if st.satisfied:
                badge_txt, badge_obj = "PASS", "StatusPillPass"
            elif st.rule.required:
                badge_txt, badge_obj = "REQUIRED", "StatusPillRequired"
                missing_required += 1
            else:
                badge_txt, badge_obj = "OPTIONAL", "StatusPillOptional"
                missing_optional += 1

            badge = QLabel(badge_txt)
            badge.setObjectName(badge_obj)
            badge.setFixedWidth(78)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row.addWidget(badge)

            col = QVBoxLayout()
            col.setSpacing(2)
            name_lbl = QLabel(st.rule.name)
            name_lbl.setStyleSheet(f"color: {t.text_primary}; font-weight: 600;")
            name_lbl.setWordWrap(True)
            col.addWidget(name_lbl)

            detail_lbl = QLabel(st.detected_detail)
            detail_lbl.setStyleSheet(f"color: {t.text_muted}; font-size: 11.5px;")
            detail_lbl.setWordWrap(True)
            col.addWidget(detail_lbl)

            if not st.satisfied and st.rule.install_hint:
                hint_lbl = QLabel(f"Tip: {st.rule.install_hint}")
                hint_lbl.setStyleSheet(f"color: {t.accent_primary}; font-size: 11.5px;")
                hint_lbl.setWordWrap(True)
                col.addWidget(hint_lbl)

            row.addLayout(col, 1)
            self._list_layout.addWidget(card)

        self._list_layout.addStretch(1)
        if missing_required:
            self.summary_label.setText(f"{missing_required} required dependency check(s) failed.")
        elif missing_optional:
            self.summary_label.setText(f"All required checks passed ({missing_optional} optional notice).")
        else:
            self.summary_label.setText("All environment checks passed.")

    def can_proceed(self) -> bool:
        return not any((not st.satisfied and st.rule.required and not st.skipped_for_platform) for st in self._statuses)


class _TestConnectionWorker(QThread):
    finished_result = Signal(bool, str)

    def __init__(self, online_cfg: OnlineConfig, creds: RuntimeCredentials) -> None:
        super().__init__()
        self._cfg = online_cfg
        self._creds = creds

    def run(self) -> None:
        ok, msg, _ = test_remote_connection(self._cfg, self._creds)
        self.finished_result.emit(ok, msg)


class OnlineAuthPage(QWidget):
    """Online package source authentication & connection check page."""

    auth_ready_changed = Signal()

    def __init__(self, manifest: PackWrxManifest, theme: ResolvedTheme) -> None:
        super().__init__()
        self._manifest = manifest
        self._theme = theme
        self._test_worker: _TestConnectionWorker | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        subtitle = manifest.online.auth.prompt_message or (
            f"Enter your credentials to connect to the {manifest.online.provider.upper()} package repository."
        )
        layout.addLayout(_header_block("Online Repository Authentication", subtitle))

        src_card = QFrame()
        src_card.setObjectName("GlassCard")
        s_lay = QVBoxLayout(src_card)
        s_lay.setContentsMargins(14, 12, 14, 12)
        s_lay.setSpacing(6)

        src_hdr = QLabel(f"PROVIDER: {manifest.online.provider.upper()}")
        src_hdr.setObjectName("SectionHeading")
        s_lay.addWidget(src_hdr)

        endpoint_default = (
            manifest.online.url
            or manifest.online.host
            or manifest.online.azure_endpoint
            or (f"https://{manifest.online.azure_account}.blob.core.windows.net/{manifest.online.azure_container}" if manifest.online.azure_account else "")
            or manifest.online.aws_bucket
            or ""
        )
        self.endpoint_input = QLineEdit(endpoint_default)
        self.endpoint_input.setReadOnly(not manifest.online.allow_user_connection_override)
        self.endpoint_input.textChanged.connect(self.auth_ready_changed.emit)
        s_lay.addWidget(self.endpoint_input)
        layout.addWidget(src_card)

        auth_card = QFrame()
        auth_card.setObjectName("GlassCard")
        a_lay = QVBoxLayout(auth_card)
        a_lay.setContentsMargins(14, 12, 14, 12)
        a_lay.setSpacing(8)

        mode = manifest.online.auth.mode
        a_hdr = QLabel(f"CREDENTIALS ({mode.upper().replace('_', ' ')})")
        a_hdr.setObjectName("SectionHeading")
        a_lay.addWidget(a_hdr)

        self.username_input: QLineEdit | None = None
        self.password_input: QLineEdit | None = None
        self.access_key_input: QLineEdit | None = None
        self.secret_key_input: QLineEdit | None = None
        self.token_input: QLineEdit | None = None
        self.key_path_input: QLineEdit | None = None

        if mode in ("credentials", "ssh_key", "none"):
            u_lbl = QLabel("Username")
            u_lbl.setStyleSheet(f"color: {theme.text_secondary}; font-weight: 600;")
            a_lay.addWidget(u_lbl)
            self.username_input = QLineEdit(manifest.online.auth.username or "")
            self.username_input.setPlaceholderText("Enter username")
            self.username_input.textChanged.connect(self.auth_ready_changed.emit)
            a_lay.addWidget(self.username_input)

        if mode in ("credentials", "none"):
            p_lbl = QLabel("Password")
            p_lbl.setStyleSheet(f"color: {theme.text_secondary}; font-weight: 600;")
            a_lay.addWidget(p_lbl)
            self.password_input = QLineEdit()
            self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
            self.password_input.setPlaceholderText("Enter password")
            self.password_input.textChanged.connect(self.auth_ready_changed.emit)
            a_lay.addWidget(self.password_input)
        elif mode == "access_key":
            if manifest.online.provider == "aws_s3" or manifest.online.auth.access_key_id:
                ak_lbl = QLabel("Access Key ID")
                ak_lbl.setStyleSheet(f"color: {theme.text_secondary}; font-weight: 600;")
                a_lay.addWidget(ak_lbl)
                self.access_key_input = QLineEdit(manifest.online.auth.access_key_id or "")
                self.access_key_input.textChanged.connect(self.auth_ready_changed.emit)
                a_lay.addWidget(self.access_key_input)
            sk_lbl = QLabel("Secret Access Key / API Key")
            sk_lbl.setStyleSheet(f"color: {theme.text_secondary}; font-weight: 600;")
            a_lay.addWidget(sk_lbl)
            self.secret_key_input = QLineEdit()
            self.secret_key_input.setEchoMode(QLineEdit.EchoMode.Password)
            self.secret_key_input.textChanged.connect(self.auth_ready_changed.emit)
            a_lay.addWidget(self.secret_key_input)
        elif mode in ("sas_token", "bearer_token"):
            t_lbl = QLabel("SAS Token" if mode == "sas_token" else "Bearer Token")
            t_lbl.setStyleSheet(f"color: {theme.text_secondary}; font-weight: 600;")
            a_lay.addWidget(t_lbl)
            self.token_input = QLineEdit()
            self.token_input.setEchoMode(QLineEdit.EchoMode.Password)
            self.token_input.textChanged.connect(self.auth_ready_changed.emit)
            a_lay.addWidget(self.token_input)
        elif mode == "ssh_key":
            k_lbl = QLabel("SSH Private Key Path")
            k_lbl.setStyleSheet(f"color: {theme.text_secondary}; font-weight: 600;")
            a_lay.addWidget(k_lbl)
            self.key_path_input = QLineEdit(manifest.online.auth.private_key_path or "")
            self.key_path_input.textChanged.connect(self.auth_ready_changed.emit)
            a_lay.addWidget(self.key_path_input)
            pp_lbl = QLabel("Key Passphrase (optional)")
            pp_lbl.setStyleSheet(f"color: {theme.text_secondary}; font-weight: 600;")
            a_lay.addWidget(pp_lbl)
            self.password_input = QLineEdit()
            self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
            a_lay.addWidget(self.password_input)

        self.remember_cb: QCheckBox | None = None
        if manifest.online.auto_update.enabled:
            self.remember_cb = QCheckBox("Store encrypted credentials locally for periodic update checks")
            self.remember_cb.setChecked(manifest.online.auth.persist_prompted_credentials)
            a_lay.addWidget(self.remember_cb)

        test_row = QHBoxLayout()
        self.test_btn = QPushButton("Test Connection")
        self.test_btn.setObjectName("SecondaryButton")
        self.test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.test_btn.clicked.connect(self._run_test)
        test_row.addWidget(self.test_btn)

        self.test_status = QLabel("")
        self.test_status.setObjectName("MutedLabel")
        self.test_status.setWordWrap(True)
        test_row.addWidget(self.test_status, 1)
        a_lay.addLayout(test_row)

        layout.addWidget(auth_card)
        layout.addStretch(1)

    def effective_online_config(self) -> OnlineConfig:
        cfg = self._manifest.online.model_copy(deep=True)
        if cfg.allow_user_connection_override:
            val = self.endpoint_input.text().strip()
            if val:
                if cfg.provider in ("https", "http", "url"):
                    cfg.url = val
                elif cfg.provider in ("ftp", "ftps", "sftp"):
                    cfg.host = val
                elif cfg.provider == "azure_blob":
                    cfg.azure_endpoint = val
                elif cfg.provider == "aws_s3":
                    if "://" in val:
                        cfg.aws_endpoint_url = val
                    else:
                        cfg.aws_bucket = val
        return cfg

    def collect_credentials(self) -> RuntimeCredentials:
        mode = self._manifest.online.auth.mode
        return RuntimeCredentials(
            username=(self.username_input.text().strip() or None) if self.username_input else None,
            password=(
                (self.password_input.text() or None)
                if self.password_input and mode != "ssh_key"
                else None
            ),
            access_key_id=(self.access_key_input.text().strip() or None) if self.access_key_input else None,
            secret_access_key=(self.secret_key_input.text().strip() or None) if self.secret_key_input else None,
            sas_token=(self.token_input.text().strip() or None) if self.token_input and mode == "sas_token" else None,
            bearer_token=(self.token_input.text().strip() or None) if self.token_input and mode == "bearer_token" else None,
            private_key_path=(self.key_path_input.text().strip() or None) if self.key_path_input else None,
            private_key_passphrase=(
                (self.password_input.text() or None)
                if self.password_input and mode == "ssh_key"
                else None
            ),
        )

    def persist_credentials(self) -> bool:
        return bool(self.remember_cb.isChecked()) if self.remember_cb is not None else self._manifest.online.auth.persist_prompted_credentials

    def can_proceed(self) -> bool:
        if self._manifest.online.allow_user_connection_override and not self.endpoint_input.text().strip():
            return False
        if not self._manifest.online.auth.require_user_prompt:
            return True
        mode = self._manifest.online.auth.mode
        if mode == "none":
            return True
        if mode == "credentials":
            return bool(self.username_input and self.username_input.text().strip())
        if mode == "access_key":
            if self._manifest.online.provider == "aws_s3":
                ak_ok = bool(self.access_key_input and self.access_key_input.text().strip())
                return ak_ok and bool(self.secret_key_input and self.secret_key_input.text().strip())
            return bool(self.secret_key_input and self.secret_key_input.text().strip())
        if mode in ("sas_token", "bearer_token"):
            return bool(self.token_input and self.token_input.text().strip())
        if mode == "ssh_key":
            return bool(
                self.username_input
                and self.username_input.text().strip()
                and self.key_path_input
                and self.key_path_input.text().strip()
            )
        return True

    def _run_test(self) -> None:
        if self._test_worker and self._test_worker.isRunning():
            return
        self.test_btn.setEnabled(False)
        self.test_status.setStyleSheet(f"color: {self._theme.text_muted}; font-size: 12px;")
        self.test_status.setText("Connecting...")
        self._test_worker = _TestConnectionWorker(self.effective_online_config(), self.collect_credentials())
        self._test_worker.finished_result.connect(self._on_test_done)
        self._test_worker.start()

    def _on_test_done(self, ok: bool, msg: str) -> None:
        self.test_btn.setEnabled(True)
        clr = self._theme.success if ok else self._theme.danger
        self.test_status.setStyleSheet(f"color: {clr}; font-size: 12px;")
        self.test_status.setText(msg)


class OptionsPage(QWidget):
    """Install scope, destination, optional components, shortcuts, PATH, auto-update, and replacement options."""

    scope_changed = Signal(str)
    requirements_changed = Signal()

    def __init__(
        self,
        manifest: PackWrxManifest,
        theme: ResolvedTheme,
        initial_dir: Path,
        initial_scope: str | None = None,
        existing_fn: Callable[[Path], list[ExistingInstallation]] | None = None,
        default_desktop: bool | None = None,
        default_path: bool | None = None,
        default_auto_update: bool | None = None,
        default_replace: bool | None = None,
        detect_existing: bool | None = None,
    ) -> None:
        super().__init__()
        self._manifest = manifest
        self._theme = theme
        self._scope = initial_scope or manifest.install.scope
        self._existing_fn = existing_fn
        self._default_replace = default_replace
        self._detect_existing = manifest.install.detect_existing_install if detect_existing is None else detect_existing
        self._existing_installations: list[ExistingInstallation] = []
        self._component_boxes: dict[str, QCheckBox] = {}
        self._updating_dir_programmatically = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        layout.addLayout(
            _header_block(
                "Installation Options",
                f"Choose scope, location, and system integration for {manifest.app.effective_display_name}.",
            )
        )

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content_widget = QWidget()
        body_layout = QVBoxLayout(content_widget)
        body_layout.setContentsMargins(0, 0, 6, 0)
        body_layout.setSpacing(10)

        # Scope selection card (when allow_scope_selection=True)
        self.user_scope_rb: QRadioButton | None = None
        self.machine_scope_rb: QRadioButton | None = None
        if manifest.install.allow_scope_selection:
            scope_card = QFrame()
            scope_card.setObjectName("GlassCard")
            sc_lay = QVBoxLayout(scope_card)
            sc_lay.setContentsMargins(14, 10, 14, 10)
            sc_lay.setSpacing(6)
            sc_hdr = QLabel("INSTALLATION SCOPE")
            sc_hdr.setObjectName("SectionHeading")
            sc_lay.addWidget(sc_hdr)

            self._scope_group = QButtonGroup(self)
            self.user_scope_rb = QRadioButton("Install just for me (Current User — No Administrator Required)")
            elev_hint = "Requires UAC Administrator" if os.name == "nt" else "Requires Root / pkexec"
            self.machine_scope_rb = QRadioButton(f"Install for all users (Global System — {elev_hint})")
            self._scope_group.addButton(self.user_scope_rb)
            self._scope_group.addButton(self.machine_scope_rb)
            if self._scope == "machine":
                self.machine_scope_rb.setChecked(True)
            else:
                self.user_scope_rb.setChecked(True)
            self.user_scope_rb.toggled.connect(self._on_scope_toggled)
            self.machine_scope_rb.toggled.connect(self._on_scope_toggled)
            sc_lay.addWidget(self.user_scope_rb)
            sc_lay.addWidget(self.machine_scope_rb)
            body_layout.addWidget(scope_card)

        # Install location card
        loc_card = QFrame()
        loc_card.setObjectName("GlassCard")
        loc_lay = QVBoxLayout(loc_card)
        loc_lay.setContentsMargins(14, 10, 14, 10)
        loc_lay.setSpacing(6)

        loc_hdr = QLabel("DESTINATION FOLDER")
        loc_hdr.setObjectName("SectionHeading")
        loc_lay.addWidget(loc_hdr)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        self.dir_input = QLineEdit(str(initial_dir))
        self.dir_input.setReadOnly(not manifest.install.allow_custom_dir)
        self.dir_input.textChanged.connect(self._on_dir_changed)
        dir_row.addWidget(self.dir_input, 1)

        browse_btn = QPushButton("Browse...")
        browse_btn.setObjectName("SecondaryButton")
        browse_btn.setEnabled(manifest.install.allow_custom_dir)
        browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        browse_btn.clicked.connect(self._browse_dir)
        dir_row.addWidget(browse_btn)
        loc_lay.addLayout(dir_row)

        self.space_label = QLabel("")
        self.space_label.setObjectName("MutedLabel")
        loc_lay.addWidget(self.space_label)
        self._update_space_label()
        body_layout.addWidget(loc_card)

        # Existing installation replacement confirmation card
        self.existing_card = QFrame()
        self.existing_card.setObjectName("CalloutWarning")
        ex_lay = QVBoxLayout(self.existing_card)
        ex_lay.setContentsMargins(14, 10, 14, 10)
        ex_lay.setSpacing(6)

        ex_hdr = QLabel("EXISTING INSTALLATION DETECTED")
        ex_hdr.setStyleSheet(f"color: {theme.warning}; font-size: 10.5px; font-weight: 700; letter-spacing: 0.6px;")
        ex_lay.addWidget(ex_hdr)

        self.existing_detail_lbl = QLabel("")
        self.existing_detail_lbl.setStyleSheet(f"color: {theme.text_secondary}; font-size: 12px;")
        self.existing_detail_lbl.setWordWrap(True)
        ex_lay.addWidget(self.existing_detail_lbl)

        self.replace_confirm_cb = QCheckBox(
            "I understand: remove old packages and replace with the new version"
        )
        self.replace_confirm_cb.toggled.connect(lambda _: self.requirements_changed.emit())
        ex_lay.addWidget(self.replace_confirm_cb)
        self.existing_card.setVisible(False)
        body_layout.addWidget(self.existing_card)

        # Optional components
        if manifest.packages:
            comp_card = QFrame()
            comp_card.setObjectName("GlassCard")
            comp_lay = QVBoxLayout(comp_card)
            comp_lay.setContentsMargins(14, 10, 14, 10)
            comp_lay.setSpacing(6)
            comp_hdr = QLabel("COMPONENTS")
            comp_hdr.setObjectName("SectionHeading")
            comp_lay.addWidget(comp_hdr)

            for pkg in manifest.packages:
                safe_name = pkg.name.replace("&", "&&")
                cb = QCheckBox(f"{safe_name}" + (" (Required)" if pkg.required else ""))
                cb.setChecked(pkg.required or pkg.default_selected)
                cb.setEnabled(not pkg.required)
                comp_lay.addWidget(cb)
                if pkg.description:
                    d_lbl = QLabel(f"    {pkg.description}")
                    d_lbl.setStyleSheet(f"color: {theme.text_muted}; font-size: 11.5px;")
                    d_lbl.setWordWrap(True)
                    comp_lay.addWidget(d_lbl)
                self._component_boxes[pkg.id] = cb
            body_layout.addWidget(comp_card)

        # Shortcuts, PATH & Auto-Update tasks
        task_card = QFrame()
        task_card.setObjectName("GlassCard")
        task_lay = QVBoxLayout(task_card)
        task_lay.setContentsMargins(14, 10, 14, 10)
        task_lay.setSpacing(6)
        task_hdr = QLabel("INTEGRATION")
        task_hdr.setObjectName("SectionHeading")
        task_lay.addWidget(task_hdr)

        self.desktop_cb: QCheckBox | None = None
        if manifest.install.shortcuts.desktop:
            self.desktop_cb = QCheckBox(manifest.install.shortcuts.desktop_label)
            self.desktop_cb.setChecked(
                default_desktop if default_desktop is not None else manifest.install.shortcuts.desktop_default_checked
            )
            task_lay.addWidget(self.desktop_cb)

        self.path_cb: QCheckBox | None = None
        if manifest.install.add_to_path.enabled:
            self.path_cb = QCheckBox(manifest.install.add_to_path.label)
            self.path_cb.setChecked(
                default_path if default_path is not None else manifest.install.add_to_path.default_checked
            )
            task_lay.addWidget(self.path_cb)

        self.auto_update_cb: QCheckBox | None = None
        if manifest.online.enabled and manifest.online.auto_update.enabled and manifest.online.auto_update.allow_user_opt_out:
            hrs = manifest.online.auto_update.interval_hours
            self.auto_update_cb = QCheckBox(f"Automatically check for updates every {hrs} hours (via PackWrx)")
            self.auto_update_cb.setChecked(
                default_auto_update
                if default_auto_update is not None
                else manifest.online.auto_update.default_checked
            )
            task_lay.addWidget(self.auto_update_cb)

        if self.desktop_cb is None and self.path_cb is None and self.auto_update_cb is None:
            info = QLabel("Standard system integration will be configured automatically.")
            info.setObjectName("MutedLabel")
            task_lay.addWidget(info)

        body_layout.addWidget(task_card)
        body_layout.addStretch(1)
        scroll.setWidget(content_widget)
        layout.addWidget(scroll, 1)
        self.refresh_existing()

    def _on_scope_toggled(self) -> None:
        new_scope = "machine" if (self.machine_scope_rb and self.machine_scope_rb.isChecked()) else "user"
        if new_scope == self._scope:
            return
        self._scope = new_scope
        plat = "windows" if os.name == "nt" else "linux"
        new_default = str(default_install_dir(self._manifest, plat, scope=new_scope))
        self._updating_dir_programmatically = True
        try:
            self.dir_input.setText(new_default)
        finally:
            self._updating_dir_programmatically = False
        self._update_space_label()
        self.refresh_existing()
        self.scope_changed.emit(new_scope)

    def _on_dir_changed(self) -> None:
        self._update_space_label()
        if not self._updating_dir_programmatically:
            self.refresh_existing()

    def _browse_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Install Directory", self.dir_input.text())
        if chosen:
            self.dir_input.setText(chosen)

    def _update_space_label(self) -> None:
        try:
            probe = Path(self.dir_input.text().strip() or ".")
            while not probe.exists() and probe.parent != probe:
                probe = probe.parent
            free_gb = shutil.disk_usage(probe).free / (1024**3)
            self.space_label.setText(f"Available disk space: {free_gb:.1f} GB")
        except Exception:
            self.space_label.setText("")

    def refresh_existing(self) -> None:
        if not self._detect_existing:
            self._existing_installations = []
            self.existing_card.setVisible(False)
            self.requirements_changed.emit()
            return

        target_text = self.dir_input.text().strip()
        target_path = Path(target_text) if target_text else default_install_dir(self._manifest, scope=self._scope)
        if self._existing_fn is not None:
            found = self._existing_fn(target_path)
        else:
            found = detect_existing_installations(self._manifest, target_dir=target_path)

        self._existing_installations = found
        if not found:
            self.existing_card.setVisible(False)
            self.replace_confirm_cb.setChecked(False)
            self.requirements_changed.emit()
            return

        notice = format_existing_install_notice(found[0], self._manifest.app.version)
        policy = self._manifest.install.replace_existing_policy
        if policy == "abort":
            self.existing_detail_lbl.setText(
                notice + "\n\nThis installer is configured to abort when an existing version is present."
            )
            self.replace_confirm_cb.setVisible(False)
        elif policy == "auto":
            self.existing_detail_lbl.setText(notice)
            self.replace_confirm_cb.setVisible(False)
            self.replace_confirm_cb.setChecked(True)
        else:
            self.existing_detail_lbl.setText(notice)
            self.replace_confirm_cb.setVisible(True)
            if self._default_replace is True:
                self.replace_confirm_cb.setChecked(True)

        self.existing_card.setVisible(True)
        self.requirements_changed.emit()

    def selected_scope(self) -> str:
        if self.machine_scope_rb is not None and self.machine_scope_rb.isChecked():
            return "machine"
        return self._scope

    def auto_update_enabled(self) -> bool:
        if self.auto_update_cb is not None:
            return self.auto_update_cb.isChecked()
        return bool(self._manifest.online.enabled and self._manifest.online.auto_update.enabled)

    def has_existing_install(self) -> bool:
        return bool(self._existing_installations)

    def existing_installations(self) -> list[ExistingInstallation]:
        return list(self._existing_installations)

    def replace_confirmed(self) -> bool:
        if not self._existing_installations:
            return True
        policy = self._manifest.install.replace_existing_policy
        if policy == "auto":
            return True
        if policy == "abort":
            return False
        return self.replace_confirm_cb.isChecked()

    def can_proceed(self) -> bool:
        return self.replace_confirmed()

    def selected_components(self) -> set[str]:
        return {cid for cid, cb in self._component_boxes.items() if cb.isChecked()}


class CustomJsonPage(QWidget):
    """Dynamic declarative custom page generated from manifest custom_pages JSON."""

    def __init__(self, cfg: CustomPageConfig, theme: ResolvedTheme) -> None:
        super().__init__()
        self._cfg = cfg
        self._inputs: dict[str, Any] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addLayout(_header_block(cfg.title, cfg.subtitle))

        card = QFrame()
        card.setObjectName("GlassCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(14, 14, 14, 14)
        c_lay.setSpacing(10)

        for field in cfg.fields:
            if field.type == "info":
                lbl = QLabel(field.description or field.label)
                lbl.setStyleSheet(f"color: {theme.text_secondary}; font-size: 12.5px;")
                lbl.setWordWrap(True)
                c_lay.addWidget(lbl)
            elif field.type == "checkbox":
                cb = QCheckBox(field.label)
                cb.setChecked(bool(field.default))
                c_lay.addWidget(cb)
                self._inputs[field.id] = cb
            elif field.type == "select":
                lbl = QLabel(field.label)
                lbl.setStyleSheet(f"color: {theme.text_secondary}; font-weight: 600;")
                c_lay.addWidget(lbl)
                combo = QComboBox()
                combo.addItems(field.options)
                if field.default is not None and str(field.default) in field.options:
                    combo.setCurrentText(str(field.default))
                c_lay.addWidget(combo)
                self._inputs[field.id] = combo
            else:
                lbl = QLabel(field.label)
                lbl.setStyleSheet(f"color: {theme.text_secondary}; font-weight: 600;")
                c_lay.addWidget(lbl)
                edit = QLineEdit(str(field.default or ""))
                if field.placeholder:
                    edit.setPlaceholderText(field.placeholder)
                c_lay.addWidget(edit)
                self._inputs[field.id] = edit

        layout.addWidget(card)
        layout.addStretch(1)

    def collect_values(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for fid, widget in self._inputs.items():
            if isinstance(widget, QCheckBox):
                values[fid] = widget.isChecked()
            elif isinstance(widget, QComboBox):
                values[fid] = widget.currentText()
            elif isinstance(widget, QLineEdit):
                values[fid] = widget.text().strip()
        return values


class InstallingPage(QWidget):
    """Live installation progress bar and expandable step log."""

    def __init__(self, title: str, subtitle: str) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        layout.addLayout(_header_block(title, subtitle))

        card = QFrame()
        card.setObjectName("GlassCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(16, 16, 16, 16)
        c_lay.setSpacing(10)

        status_row = QHBoxLayout()
        self.status_label = QLabel("Preparing...")
        self.status_label.setStyleSheet("font-weight: 600;")
        status_row.addWidget(self.status_label, 1)

        self.percent_lbl = QLabel("0%")
        self.percent_lbl.setStyleSheet("font-family: Consolas, monospace; font-size: 12px; font-weight: 600;")
        status_row.addWidget(self.percent_lbl)
        c_lay.addLayout(status_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        c_lay.addWidget(self.progress_bar)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMinimumHeight(210)
        c_lay.addWidget(self.log_box, 1)

        layout.addWidget(card, 1)

    def set_progress(self, pct: int, message: str) -> None:
        self.progress_bar.setValue(pct)
        self.percent_lbl.setText(f"{max(0, min(100, int(pct)))}%")
        if message:
            self.status_label.setText(message)

    def append_log(self, message: str) -> None:
        self.log_box.appendPlainText(message)


class FinishPage(QWidget):
    """Completion screen with success badge, docs link, and launch option."""

    def __init__(self, manifest: PackWrxManifest, theme: ResolvedTheme, logo_path: Path | None) -> None:
        super().__init__()
        self._manifest = manifest
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        hero = QFrame()
        hero.setObjectName("CalloutSuccess")
        h_lay = QHBoxLayout(hero)
        h_lay.setContentsMargins(18, 18, 18, 18)
        h_lay.setSpacing(14)

        check_badge = QLabel("✓")
        check_badge.setFixedSize(40, 40)
        check_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        check_badge.setStyleSheet(
            f"background-color: {theme.success}; color: #090D16; border-radius: 20px; "
            "font-size: 20px; font-weight: 700;"
        )
        h_lay.addWidget(check_badge)

        col = QVBoxLayout()
        col.setSpacing(4)
        badge = QLabel("INSTALLATION COMPLETE")
        badge.setStyleSheet(f"color: {theme.success}; font-size: 10.5px; font-weight: 700; letter-spacing: 0.7px;")
        col.addWidget(badge)

        self.title_lbl = QLabel(f"{manifest.app.effective_display_name} v{manifest.app.version} is ready")
        self.title_lbl.setObjectName("PageTitle")
        self.title_lbl.setWordWrap(True)
        col.addWidget(self.title_lbl)

        sub = QLabel(f"Installed cleanly for {manifest.app.publisher}.")
        sub.setObjectName("PageSubtitle")
        col.addWidget(sub)
        h_lay.addLayout(col, 1)
        layout.addWidget(hero)

        self.launch_cb: QCheckBox | None = None
        if manifest.install.launch_after_install.enabled:
            card = QFrame()
            card.setObjectName("GlassCard")
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(14, 12, 14, 12)
            lbl_text = manifest.install.launch_after_install.label or f"Launch {manifest.app.effective_display_name}"
            self.launch_cb = QCheckBox(lbl_text)
            self.launch_cb.setChecked(manifest.install.launch_after_install.default_checked)
            c_lay.addWidget(self.launch_cb)
            layout.addWidget(card)

        self.result_note = QLabel("")
        self.result_note.setObjectName("MutedLabel")
        self.result_note.setWordWrap(True)
        layout.addWidget(self.result_note)

        if manifest.app.docs_url or manifest.app.support_url:
            links_row = QHBoxLayout()
            if manifest.app.docs_url:
                doc_btn = QPushButton("Open Documentation ↗")
                doc_btn.setObjectName("GhostLinkBtn")
                doc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                doc_btn.clicked.connect(lambda: self._open_safe_url(manifest.app.docs_url))
                links_row.addWidget(doc_btn)
            if manifest.app.support_url:
                sup_btn = QPushButton("Support Center ↗")
                sup_btn.setObjectName("GhostLinkBtn")
                sup_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                sup_btn.clicked.connect(lambda: self._open_safe_url(manifest.app.support_url))
                links_row.addWidget(sup_btn)
            links_row.addStretch(1)
            layout.addLayout(links_row)

        layout.addStretch(1)

    def _open_safe_url(self, url: str | None) -> None:
        from packwrx.engine.security import is_safe_web_url
        if is_safe_web_url(url):
            QDesktopServices.openUrl(QUrl(url.strip()))

    def set_installed_version(self, version: str | None) -> None:
        ver = (version or "").strip() or self._manifest.app.version
        self.title_lbl.setText(f"{self._manifest.app.effective_display_name} v{ver} is ready")


class UninstallConfirmPage(QWidget):
    """Confirmation step for modern GUI uninstaller."""

    def __init__(self, manifest: PackWrxManifest, theme: ResolvedTheme, install_dir: Path, logo_path: Path | None) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        hero = QFrame()
        hero.setObjectName("HeroCard")
        h_lay = QHBoxLayout(hero)
        h_lay.setContentsMargins(18, 18, 18, 18)
        h_lay.setSpacing(14)

        icon_lbl = QLabel()
        icon_lbl.setPixmap(load_pixmap(logo_path, 56, 56))
        h_lay.addWidget(icon_lbl)

        col = QVBoxLayout()
        col.setSpacing(4)
        title = QLabel(f"Uninstall {manifest.app.effective_display_name}")
        title.setObjectName("PageTitle")
        col.addWidget(title)
        sub = QLabel(f"Remove version {manifest.app.version} and its shortcuts from your account.")
        sub.setObjectName("PageSubtitle")
        sub.setWordWrap(True)
        col.addWidget(sub)
        h_lay.addLayout(col, 1)
        layout.addWidget(hero)

        card = QFrame()
        card.setObjectName("GlassCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(14, 12, 14, 12)
        c_lay.setSpacing(6)
        lbl = QLabel("The following installation folder will be removed:")
        lbl.setStyleSheet(f"color: {theme.text_secondary}; font-weight: 600;")
        c_lay.addWidget(lbl)
        path_lbl = QLabel(str(install_dir))
        path_lbl.setStyleSheet(f"color: {theme.accent_primary}; font-family: Consolas, monospace;")
        path_lbl.setWordWrap(True)
        c_lay.addWidget(path_lbl)
        layout.addWidget(card)
        layout.addStretch(1)
