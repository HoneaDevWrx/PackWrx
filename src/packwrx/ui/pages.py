"""Modern wizard pages for PackWrx installer and uninstaller UIs."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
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
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from packwrx.engine.dependencies import DependencyStatus
from packwrx.schema.manifest import CustomPageConfig, PackWrxManifest
from packwrx.themes.presets import ResolvedTheme
from packwrx.ui.assets import load_pixmap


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
    """Branded landing page showcasing app hero banner, tagline, and highlights."""

    def __init__(
        self,
        manifest: PackWrxManifest,
        theme: ResolvedTheme,
        logo_path: Path | None,
        hero_banner_path: Path | None,
    ) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        hero = QFrame()
        hero.setObjectName("HeroCard")
        hero_layout = QHBoxLayout(hero)
        hero_layout.setContentsMargins(18, 18, 18, 18)
        hero_layout.setSpacing(16)

        if hero_banner_path and hero_banner_path.is_file():
            banner_lbl = QLabel()
            banner_lbl.setPixmap(load_pixmap(hero_banner_path, 160, 100))
            banner_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hero_layout.addWidget(banner_lbl)
        else:
            icon_lbl = QLabel()
            icon_lbl.setPixmap(load_pixmap(logo_path, 68, 68))
            icon_lbl.setFixedSize(68, 68)
            hero_layout.addWidget(icon_lbl)

        text_col = QVBoxLayout()
        text_col.setSpacing(6)
        welcome_lbl = QLabel(f"Install {manifest.app.effective_display_name}")
        welcome_lbl.setObjectName("PageTitle")
        welcome_lbl.setWordWrap(True)
        text_col.addWidget(welcome_lbl)

        tagline = manifest.app.tagline or f"Version {manifest.app.version} by {manifest.app.publisher}"
        tag_lbl = QLabel(tagline)
        tag_lbl.setStyleSheet(f"color: {theme.accent_primary}; font-size: 13.5px; font-weight: 600;")
        tag_lbl.setWordWrap(True)
        text_col.addWidget(tag_lbl)

        if manifest.app.description:
            desc_lbl = QLabel(manifest.app.description)
            desc_lbl.setStyleSheet(f"color: {theme.text_secondary}; font-size: 12.5px;")
            desc_lbl.setWordWrap(True)
            text_col.addWidget(desc_lbl)

        hero_layout.addLayout(text_col, 1)
        layout.addWidget(hero)

        if manifest.app.highlights:
            hl_hdr = QLabel("WHAT'S INCLUDED")
            hl_hdr.setObjectName("SectionHeading")
            layout.addWidget(hl_hdr)

            for item in manifest.app.highlights[:5]:
                card = QFrame()
                card.setObjectName("HighlightCard")
                c_lay = QHBoxLayout(card)
                c_lay.setContentsMargins(12, 9, 12, 9)
                c_lay.setSpacing(10)
                dot = QLabel("✦")
                dot.setStyleSheet(f"color: {theme.accent_primary}; font-weight: 700;")
                c_lay.addWidget(dot)
                lbl = QLabel(item)
                lbl.setStyleSheet(f"color: {theme.text_secondary}; font-size: 12.5px;")
                lbl.setWordWrap(True)
                c_lay.addWidget(lbl, 1)
                layout.addWidget(card)

        layout.addStretch(1)

        meta_lbl = QLabel(
            f"{manifest.app.copyright}  •  Scope: {'Per-User (No Admin Required)' if manifest.install.scope == 'user' else 'System'}"
        )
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
                badge_txt, badge_clr = "PASS", t.success
            elif st.rule.required:
                badge_txt, badge_clr = "REQUIRED", t.danger
                missing_required += 1
            else:
                badge_txt, badge_clr = "OPTIONAL", t.warning
                missing_optional += 1

            badge = QLabel(badge_txt)
            badge.setFixedWidth(74)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setStyleSheet(
                f"color: #090D16; background-color: {badge_clr}; border-radius: 6px; padding: 3px 6px; "
                "font-size: 10.5px; font-weight: 700;"
            )
            row.addWidget(badge)

            col = QVBoxLayout()
            col.setSpacing(2)
            name_lbl = QLabel(st.rule.name)
            name_lbl.setStyleSheet(f"color: {t.text_primary}; font-weight: 600;")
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


class OptionsPage(QWidget):
    """Install destination, optional components, shortcuts, and PATH configuration."""

    def __init__(self, manifest: PackWrxManifest, theme: ResolvedTheme, initial_dir: Path) -> None:
        super().__init__()
        self._manifest = manifest
        self._theme = theme
        self._component_boxes: dict[str, QCheckBox] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        layout.addLayout(
            _header_block(
                "Installation Options",
                f"Choose where {manifest.app.effective_display_name} will be installed and configure integrations.",
            )
        )

        # Install location card
        loc_card = QFrame()
        loc_card.setObjectName("GlassCard")
        loc_lay = QVBoxLayout(loc_card)
        loc_lay.setContentsMargins(14, 12, 14, 12)
        loc_lay.setSpacing(8)

        loc_hdr = QLabel("DESTINATION FOLDER")
        loc_hdr.setObjectName("SectionHeading")
        loc_lay.addWidget(loc_hdr)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        self.dir_input = QLineEdit(str(initial_dir))
        self.dir_input.setReadOnly(not manifest.install.allow_custom_dir)
        self.dir_input.textChanged.connect(self._update_space_label)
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
        layout.addWidget(loc_card)

        # Optional components
        if manifest.packages:
            comp_card = QFrame()
            comp_card.setObjectName("GlassCard")
            comp_lay = QVBoxLayout(comp_card)
            comp_lay.setContentsMargins(14, 12, 14, 12)
            comp_lay.setSpacing(8)
            comp_hdr = QLabel("COMPONENTS")
            comp_hdr.setObjectName("SectionHeading")
            comp_lay.addWidget(comp_hdr)

            for pkg in manifest.packages:
                cb = QCheckBox(f"{pkg.name}" + (" (Required)" if pkg.required else ""))
                cb.setChecked(pkg.required or pkg.default_selected)
                cb.setEnabled(not pkg.required)
                comp_lay.addWidget(cb)
                if pkg.description:
                    d_lbl = QLabel(f"    {pkg.description}")
                    d_lbl.setStyleSheet(f"color: {theme.text_muted}; font-size: 11.5px;")
                    d_lbl.setWordWrap(True)
                    comp_lay.addWidget(d_lbl)
                self._component_boxes[pkg.id] = cb
            layout.addWidget(comp_card)

        # Shortcuts & PATH tasks
        task_card = QFrame()
        task_card.setObjectName("GlassCard")
        task_lay = QVBoxLayout(task_card)
        task_lay.setContentsMargins(14, 12, 14, 12)
        task_lay.setSpacing(8)
        task_hdr = QLabel("INTEGRATION")
        task_hdr.setObjectName("SectionHeading")
        task_lay.addWidget(task_hdr)

        self.desktop_cb: QCheckBox | None = None
        if manifest.install.shortcuts.desktop:
            self.desktop_cb = QCheckBox(manifest.install.shortcuts.desktop_label)
            self.desktop_cb.setChecked(manifest.install.shortcuts.desktop_default_checked)
            task_lay.addWidget(self.desktop_cb)

        self.path_cb: QCheckBox | None = None
        if manifest.install.add_to_path.enabled:
            self.path_cb = QCheckBox(manifest.install.add_to_path.label)
            self.path_cb.setChecked(manifest.install.add_to_path.default_checked)
            task_lay.addWidget(self.path_cb)

        if self.desktop_cb is None and self.path_cb is None:
            info = QLabel("Standard user integration will be configured automatically.")
            info.setObjectName("MutedLabel")
            task_lay.addWidget(info)

        layout.addWidget(task_card)
        layout.addStretch(1)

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

        self.status_label = QLabel("Preparing...")
        self.status_label.setStyleSheet("font-weight: 600;")
        c_lay.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        c_lay.addWidget(self.progress_bar)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMinimumHeight(210)
        c_lay.addWidget(self.log_box, 1)

        layout.addWidget(card, 1)

    def set_progress(self, pct: int, message: str) -> None:
        self.progress_bar.setValue(pct)
        if message:
            self.status_label.setText(message)

    def append_log(self, message: str) -> None:
        self.log_box.appendPlainText(message)


class FinishPage(QWidget):
    """Completion screen with success badge, docs link, and launch option."""

    def __init__(self, manifest: PackWrxManifest, theme: ResolvedTheme, logo_path: Path | None) -> None:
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
        badge = QLabel("INSTALLATION COMPLETE")
        badge.setStyleSheet(f"color: {theme.success}; font-size: 11px; font-weight: 700; letter-spacing: 0.7px;")
        col.addWidget(badge)

        title = QLabel(f"{manifest.app.effective_display_name} v{manifest.app.version} is ready")
        title.setObjectName("PageTitle")
        title.setWordWrap(True)
        col.addWidget(title)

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
                doc_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(manifest.app.docs_url or "")))
                links_row.addWidget(doc_btn)
            if manifest.app.support_url:
                sup_btn = QPushButton("Support Center ↗")
                sup_btn.setObjectName("GhostLinkBtn")
                sup_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                sup_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(manifest.app.support_url or "")))
                links_row.addWidget(sup_btn)
            links_row.addStretch(1)
            layout.addLayout(links_row)

        layout.addStretch(1)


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
