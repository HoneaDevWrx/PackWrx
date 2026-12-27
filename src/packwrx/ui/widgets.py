"""Custom modern Qt6 widgets (frameless titlebar, branded stepper sidebar, cards) for PackWrx."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QMouseEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpacerItem,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from packwrx.schema.manifest import PackWrxManifest
from packwrx.themes.presets import ResolvedTheme
from packwrx.ui.assets import load_pixmap


class FramelessTitleBar(QFrame):
    """Draggable custom titlebar with app mini-icon, title, minimize, and close buttons."""

    def __init__(self, title: str, icon_path: Path | None, window: QWidget) -> None:
        super().__init__(window)
        self.setObjectName("TitleBar")
        self.setFixedHeight(40)
        self._window = window
        self._drag_offset = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 10, 0)
        layout.setSpacing(9)

        icon_lbl = QLabel()
        icon_lbl.setPixmap(load_pixmap(icon_path, 18, 18))
        icon_lbl.setFixedSize(18, 18)
        layout.addWidget(icon_lbl)

        title_lbl = QLabel(title)
        title_lbl.setObjectName("TitleBarLabel")
        layout.addWidget(title_lbl)

        layout.addStretch(1)

        min_btn = QPushButton("—")
        min_btn.setObjectName("WindowControlBtn")
        min_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        min_btn.clicked.connect(self._window.showMinimized)
        layout.addWidget(min_btn)

        close_btn = QPushButton("✕")
        close_btn.setObjectName("WindowCloseBtn")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self._window.close)
        layout.addWidget(close_btn)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self._window.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._window.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        event.accept()


class StepSidebar(QFrame):
    """Branded left navigation stepper showing logo, version pill, progress steps, and publisher link."""

    def __init__(
        self,
        manifest: PackWrxManifest,
        theme: ResolvedTheme,
        logo_path: Path | None,
        sidebar_banner_path: Path | None,
        step_titles: list[str],
    ) -> None:
        super().__init__()
        self.setObjectName("SidebarPanel")
        self.setFixedWidth(252)
        self._theme = theme
        self._step_rows: list[tuple[QFrame, QLabel, QLabel]] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 22, 18, 16)
        layout.setSpacing(12)

        # App identity block
        brand_row = QHBoxLayout()
        brand_row.setSpacing(11)
        logo_lbl = QLabel()
        logo_lbl.setPixmap(load_pixmap(logo_path, 44, 44))
        logo_lbl.setFixedSize(44, 44)
        brand_row.addWidget(logo_lbl)

        name_col = QVBoxLayout()
        name_col.setSpacing(2)
        name_lbl = QLabel(manifest.app.name)
        name_lbl.setStyleSheet(f"color: {theme.text_primary}; font-size: 16px; font-weight: 700;")
        name_lbl.setWordWrap(True)
        name_col.addWidget(name_lbl)

        ver_pill = QLabel(f"v{manifest.app.version}")
        ver_pill.setObjectName("VersionPill")
        ver_pill.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        name_col.addWidget(ver_pill)

        brand_row.addLayout(name_col, 1)
        layout.addLayout(brand_row)

        if sidebar_banner_path and sidebar_banner_path.is_file():
            banner_lbl = QLabel()
            banner_lbl.setPixmap(load_pixmap(sidebar_banner_path, 214, 92))
            banner_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            banner_lbl.setStyleSheet(f"border: 1px solid {theme.border}; border-radius: 8px; padding: 4px;")
            layout.addWidget(banner_lbl)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background-color: {theme.border};")
        layout.addWidget(sep)

        steps_hdr = QLabel("SETUP STEPS")
        steps_hdr.setObjectName("SectionHeading")
        layout.addWidget(steps_hdr)

        for idx, title in enumerate(step_titles, start=1):
            row_frame = QFrame()
            row_frame.setObjectName("StepItemPending")
            row_layout = QHBoxLayout(row_frame)
            row_layout.setContentsMargins(10, 8, 10, 8)
            row_layout.setSpacing(10)

            badge = QLabel(str(idx))
            badge.setFixedSize(22, 22)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            title_lbl = QLabel(title)
            title_lbl.setWordWrap(True)
            row_layout.addWidget(badge)
            row_layout.addWidget(title_lbl, 1)

            layout.addWidget(row_frame)
            self._step_rows.append((row_frame, badge, title_lbl))

        layout.addSpacerItem(QSpacerItem(0, 16, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding))

        if manifest.branding.show_publisher_footer:
            pub_sep = QFrame()
            pub_sep.setFixedHeight(1)
            pub_sep.setStyleSheet(f"background-color: {theme.border};")
            layout.addWidget(pub_sep)

            pub_btn = QPushButton(manifest.branding.footer_text or f"{manifest.app.publisher}")
            pub_btn.setObjectName("GhostLinkBtn")
            pub_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            footer_url = manifest.branding.footer_url or manifest.app.publisher_url
            def _open_footer(_checked: bool = False, url: str = footer_url) -> None:
                from packwrx.engine.security import is_safe_web_url
                if is_safe_web_url(url):
                    QDesktopServices.openUrl(QUrl(url.strip()))
            pub_btn.clicked.connect(_open_footer)
            layout.addWidget(pub_btn)

            pack_lbl = QLabel("Installer by PackWrx")
            pack_lbl.setStyleSheet(f"color: {theme.text_muted}; font-size: 10.5px;")
            layout.addWidget(pack_lbl)

        self.set_active_step(0)

    def set_active_step(self, active_idx: int) -> None:
        t = self._theme
        for idx, (row_frame, badge, title_lbl) in enumerate(self._step_rows):
            if idx < active_idx:
                row_frame.setObjectName("StepItemDone")
                badge.setText("✓")
                badge.setStyleSheet(
                    f"background-color: {t.success}; color: #090D16; border-radius: 11px; font-weight: 700; font-size: 11px;"
                )
                title_lbl.setStyleSheet(f"color: {t.text_secondary}; font-weight: 600; font-size: 12.5px;")
            elif idx == active_idx:
                row_frame.setObjectName("StepItemActive")
                badge.setText(str(idx + 1))
                badge.setStyleSheet(
                    f"background-color: {t.accent_primary}; color: #090D16; border-radius: 11px; font-weight: 700; font-size: 11px;"
                )
                title_lbl.setStyleSheet(f"color: {t.text_primary}; font-weight: 700; font-size: 12.5px;")
            else:
                row_frame.setObjectName("StepItemPending")
                badge.setText(str(idx + 1))
                badge.setStyleSheet(
                    f"background-color: {t.bg_card}; color: {t.text_muted}; border: 1px solid {t.border_strong}; "
                    "border-radius: 11px; font-weight: 600; font-size: 11px;"
                )
                title_lbl.setStyleSheet(f"color: {t.text_muted}; font-weight: 500; font-size: 12.5px;")

            row_frame.style().unpolish(row_frame)
            row_frame.style().polish(row_frame)
