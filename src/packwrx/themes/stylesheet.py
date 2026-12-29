"""Crisp modern Qt6 QSS stylesheet generator for PackWrx wizards.

NOTE: QCheckBox::indicator and QRadioButton::indicator are intentionally omitted
so PackWrxStyle (QProxyStyle) renders anti-aliased vector checkmarks and radio dots.
"""

from __future__ import annotations

from PySide6.QtGui import QColor

from packwrx.themes.presets import ResolvedTheme


def _rgba(hex_color: str, alpha: float) -> str:
    c = QColor(hex_color)
    if not c.isValid():
        return hex_color
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha:.2f})"


def build_stylesheet(theme: ResolvedTheme) -> str:
    """Build a refined, flat modern Qt stylesheet matching the resolved theme tokens."""
    r = theme.corner_radius
    btn_r = max(6, r - 2)
    input_r = max(6, r - 2)
    danger_hover = "#F87171" if theme.is_light else "#DC2626"
    pass_bg = _rgba(theme.success, 0.14)
    warn_bg = _rgba(theme.warning, 0.14)
    danger_bg = _rgba(theme.danger, 0.14)
    accent_bg = _rgba(theme.accent_primary, 0.14)
    muted_bg = _rgba(theme.text_muted, 0.12)

    return f"""
QWidget {{
    color: {theme.text_primary};
    font-family: {theme.font_family};
    font-size: 13px;
    background-color: transparent;
}}

#WizardFrame {{
    background-color: {theme.bg_primary};
    border: 1px solid {theme.border_strong};
    border-radius: {r + 2}px;
}}

#TitleBar {{
    background-color: {theme.bg_sidebar};
    border-top-left-radius: {r + 2}px;
    border-top-right-radius: {r + 2}px;
    border-bottom: 1px solid {theme.border};
}}

#TitleBarLabel {{
    color: {theme.text_muted};
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#WindowControlBtn, QPushButton#WindowCloseBtn {{
    background-color: transparent;
    border: none;
    border-radius: 5px;
    color: {theme.text_muted};
    font-size: 13px;
    font-weight: 500;
    min-width: 28px;
    min-height: 24px;
    padding: 0 6px;
}}

QPushButton#WindowControlBtn:hover {{
    background-color: {theme.bg_card};
    color: {theme.text_primary};
}}

QPushButton#WindowCloseBtn:hover {{
    background-color: {theme.danger};
    color: #FFFFFF;
}}

#SidebarPanel {{
    background-color: {theme.bg_sidebar};
    border-bottom-left-radius: {r + 2}px;
    border-right: 1px solid {theme.border};
}}

#ContentStage {{
    background-color: {theme.bg_primary};
    border-bottom-right-radius: {r + 2}px;
}}

#ActionFooter {{
    background-color: {theme.bg_surface};
    border-top: 1px solid {theme.border};
    border-bottom-right-radius: {r + 2}px;
}}

#BannerFrame {{
    background-color: {theme.bg_surface};
    border: 1px solid {theme.border};
    border-radius: {r}px;
}}

#HeroCard, #GlassCard {{
    background-color: {theme.bg_surface};
    border: 1px solid {theme.border};
    border-radius: {r}px;
}}

#HighlightCard {{
    background-color: {theme.bg_card};
    border: 1px solid {theme.border};
    border-radius: {btn_r}px;
}}

#CalloutWarning {{
    background-color: {warn_bg};
    border: 1px solid {theme.border};
    border-left: 3px solid {theme.warning};
    border-radius: {btn_r}px;
}}

#CalloutAccent {{
    background-color: {theme.accent_subtle};
    border: 1px solid {theme.border_strong};
    border-left: 3px solid {theme.accent_primary};
    border-radius: {btn_r}px;
}}

#CalloutSuccess {{
    background-color: {pass_bg};
    border: 1px solid {theme.border};
    border-left: 3px solid {theme.success};
    border-radius: {btn_r}px;
}}

#MetaStrip {{
    background-color: {theme.bg_surface};
    border: 1px solid {theme.border};
    border-radius: {btn_r}px;
}}

#PageTitle {{
    color: {theme.text_primary};
    font-size: 20px;
    font-weight: 700;
    letter-spacing: -0.2px;
}}

#PageSubtitle {{
    color: {theme.text_muted};
    font-size: 13px;
}}

#SectionHeading {{
    color: {theme.text_muted};
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.7px;
}}

#MutedLabel {{
    color: {theme.text_muted};
    font-size: 12px;
}}

#VersionPill {{
    background-color: {theme.bg_card};
    border: 1px solid {theme.border};
    border-radius: 5px;
    color: {theme.text_secondary};
    font-family: Consolas, "Cascadia Mono", monospace;
    font-size: 10.5px;
    font-weight: 600;
    padding: 2px 6px;
}}

#StatusPillPass {{
    background-color: {pass_bg};
    color: {theme.success};
    border: 1px solid {_rgba(theme.success, 0.30)};
    border-radius: 5px;
    font-size: 10.5px;
    font-weight: 700;
    padding: 2px 8px;
}}

#StatusPillOptional {{
    background-color: {warn_bg};
    color: {theme.warning};
    border: 1px solid {_rgba(theme.warning, 0.30)};
    border-radius: 5px;
    font-size: 10.5px;
    font-weight: 700;
    padding: 2px 8px;
}}

#StatusPillRequired {{
    background-color: {danger_bg};
    color: {theme.danger};
    border: 1px solid {_rgba(theme.danger, 0.30)};
    border-radius: 5px;
    font-size: 10.5px;
    font-weight: 700;
    padding: 2px 8px;
}}

#StatusPillAccent {{
    background-color: {accent_bg};
    color: {theme.accent_secondary};
    border: 1px solid {_rgba(theme.accent_primary, 0.35)};
    border-radius: 5px;
    font-size: 10.5px;
    font-weight: 700;
    padding: 2px 8px;
}}

#StatusPillMuted {{
    background-color: {muted_bg};
    color: {theme.text_muted};
    border: 1px solid {theme.border};
    border-radius: 5px;
    font-size: 10.5px;
    font-weight: 600;
    padding: 2px 8px;
}}

#StepItemActive {{
    background-color: {theme.accent_subtle};
    border: none;
    border-left: 3px solid {theme.accent_primary};
    border-radius: 6px;
}}

#StepItemDone {{
    background-color: transparent;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 6px;
}}

#StepItemPending {{
    background-color: transparent;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 6px;
}}

QLineEdit, QComboBox, QPlainTextEdit, QTextEdit {{
    background-color: {theme.bg_input};
    color: {theme.text_primary};
    border: 1px solid {theme.border_strong};
    border-radius: {input_r}px;
    padding: 6px 10px;
    selection-background-color: {theme.accent_primary};
    selection-color: {theme.button_text};
}}

QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: 1px solid {theme.accent_primary};
}}

QLineEdit:read-only {{
    color: {theme.text_secondary};
    background-color: {theme.bg_sidebar};
}}

QComboBox::drop-down {{
    border: none;
    width: 24px;
}}

QCheckBox, QRadioButton {{
    color: {theme.text_secondary};
    spacing: 10px;
    font-size: 13px;
    padding: 2px 0;
}}

QCheckBox:hover, QRadioButton:hover {{
    color: {theme.text_primary};
}}

QCheckBox:disabled, QRadioButton:disabled {{
    color: {theme.text_muted};
}}

QPushButton#PrimaryButton {{
    background-color: {theme.accent_primary};
    color: {theme.button_text};
    border: 1px solid {theme.accent_primary};
    border-radius: {btn_r}px;
    font-size: 13px;
    font-weight: 600;
    padding: 7px 16px;
    min-height: 20px;
}}

QPushButton#PrimaryButton:hover {{
    background-color: {theme.accent_hover};
    border-color: {theme.accent_hover};
}}

QPushButton#PrimaryButton:disabled {{
    background-color: {theme.bg_card};
    color: {theme.text_muted};
    border-color: {theme.border};
}}

QPushButton#SecondaryButton {{
    background-color: {theme.bg_card};
    color: {theme.text_primary};
    border: 1px solid {theme.border_strong};
    border-radius: {btn_r}px;
    font-size: 13px;
    font-weight: 500;
    padding: 7px 14px;
    min-height: 20px;
}}

QPushButton#SecondaryButton:hover {{
    background-color: {theme.bg_surface};
    border-color: {theme.accent_primary};
}}

QPushButton#SecondaryButton:disabled {{
    color: {theme.text_muted};
    border-color: {theme.border};
}}

QPushButton#DangerButton {{
    background-color: {theme.danger};
    color: #FFFFFF;
    border: 1px solid {theme.danger};
    border-radius: {btn_r}px;
    font-size: 13px;
    font-weight: 600;
    padding: 7px 16px;
    min-height: 20px;
}}

QPushButton#DangerButton:hover {{
    background-color: {danger_hover};
    border-color: {danger_hover};
}}

QPushButton#GhostLinkBtn {{
    background-color: transparent;
    border: none;
    color: {theme.accent_secondary};
    font-size: 12px;
    font-weight: 500;
    text-align: left;
    padding: 2px 0;
}}

QPushButton#GhostLinkBtn:hover {{
    text-decoration: underline;
    color: {theme.text_primary};
}}

QProgressBar {{
    background-color: {theme.bg_card};
    border: none;
    border-radius: 4px;
    height: 8px;
    text-align: center;
}}

QProgressBar::chunk {{
    border-radius: 4px;
    background-color: {theme.accent_primary};
}}

QScrollArea {{
    border: none;
    background: transparent;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px;
}}

QScrollBar::handle:vertical {{
    background: {theme.border_strong};
    border-radius: 4px;
    min-height: 24px;
}}

QScrollBar::handle:vertical:hover {{
    background: {theme.text_muted};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
"""
