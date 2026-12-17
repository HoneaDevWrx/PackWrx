"""Modern Qt6 QSS stylesheet generator for PackWrx wizards."""

from __future__ import annotations

from packwrx.themes.presets import ResolvedTheme


def build_stylesheet(theme: ResolvedTheme) -> str:
    """Build a crisp modern Qt stylesheet matching the resolved theme tokens."""
    r = theme.corner_radius
    btn_r = max(6, r - 3)
    input_r = max(6, r - 4)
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
    color: {theme.text_secondary};
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#WindowControlBtn, QPushButton#WindowCloseBtn {{
    background-color: transparent;
    border: none;
    border-radius: 6px;
    color: {theme.text_muted};
    font-size: 14px;
    font-weight: 600;
    min-width: 28px;
    min-height: 26px;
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

#HeroCard, #GlassCard {{
    background-color: {theme.bg_surface};
    border: 1px solid {theme.border};
    border-radius: {r}px;
}}

#HighlightCard {{
    background-color: {theme.bg_card};
    border: 1px solid {theme.border_strong};
    border-radius: {btn_r}px;
}}

#PageTitle {{
    color: {theme.text_primary};
    font-size: 21px;
    font-weight: 700;
}}

#PageSubtitle {{
    color: {theme.text_muted};
    font-size: 13px;
}}

#SectionHeading {{
    color: {theme.accent_primary};
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.6px;
}}

#MutedLabel {{
    color: {theme.text_muted};
    font-size: 12px;
}}

#VersionPill {{
    background-color: {theme.bg_card};
    border: 1px solid {theme.border_strong};
    border-radius: 10px;
    color: {theme.accent_primary};
    font-size: 11px;
    font-weight: 700;
    padding: 3px 9px;
}}

#StepItemActive {{
    background-color: {theme.bg_card};
    border: 1px solid {theme.accent_primary};
    border-radius: 8px;
}}

#StepItemDone {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
}}

#StepItemPending {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
}}

QLineEdit, QComboBox, QPlainTextEdit, QTextEdit {{
    background-color: {theme.bg_input};
    color: {theme.text_primary};
    border: 1px solid {theme.border_strong};
    border-radius: {input_r}px;
    padding: 7px 10px;
    selection-background-color: {theme.accent_primary};
    selection-color: #090D16;
}}

QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: 1px solid {theme.accent_primary};
}}

QComboBox::drop-down {{
    border: none;
    width: 24px;
}}

QCheckBox {{
    color: {theme.text_secondary};
    spacing: 8px;
    font-size: 13px;
}}

QCheckBox::indicator {{
    width: 17px;
    height: 17px;
    border-radius: 5px;
    border: 1px solid {theme.border_strong};
    background-color: {theme.bg_input};
}}

QCheckBox::indicator:checked {{
    background-color: {theme.accent_primary};
    border-color: {theme.accent_primary};
}}

QPushButton#PrimaryButton {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:1, y2:0,
        stop:0 {theme.accent_gradient_start},
        stop:1 {theme.accent_gradient_end}
    );
    color: {theme.button_text};
    border: 1px solid {theme.accent_primary};
    border-radius: {btn_r}px;
    font-size: 13px;
    font-weight: 700;
    padding: 8px 18px;
    min-height: 20px;
}}

QPushButton#PrimaryButton:hover {{
    border-color: #FFFFFF;
}}

QPushButton#PrimaryButton:disabled {{
    background-color: {theme.bg_card};
    color: {theme.text_muted};
    border-color: {theme.border};
}}

QPushButton#SecondaryButton {{
    background-color: {theme.bg_card};
    color: {theme.text_secondary};
    border: 1px solid {theme.border_strong};
    border-radius: {btn_r}px;
    font-size: 13px;
    font-weight: 600;
    padding: 8px 15px;
    min-height: 20px;
}}

QPushButton#SecondaryButton:hover {{
    color: {theme.text_primary};
    border-color: {theme.accent_primary};
}}

QPushButton#DangerButton {{
    background-color: {theme.danger};
    color: #FFFFFF;
    border: none;
    border-radius: {btn_r}px;
    font-size: 13px;
    font-weight: 700;
    padding: 8px 18px;
}}

QPushButton#GhostLinkBtn {{
    background-color: transparent;
    border: none;
    color: {theme.accent_primary};
    font-size: 12px;
    font-weight: 600;
    text-align: left;
    padding: 2px 0;
}}

QPushButton#GhostLinkBtn:hover {{
    text-decoration: underline;
    color: {theme.text_primary};
}}

QProgressBar {{
    background-color: {theme.bg_input};
    border: 1px solid {theme.border};
    border-radius: 7px;
    height: 14px;
    text-align: center;
    color: {theme.text_primary};
    font-size: 11px;
    font-weight: 700;
}}

QProgressBar::chunk {{
    border-radius: 6px;
    background-color: qlineargradient(
        x1:0, y1:0, x2:1, y2:0,
        stop:0 {theme.accent_gradient_start},
        stop:0.5 {theme.accent_primary},
        stop:1 {theme.accent_gradient_end}
    );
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
    background: {theme.accent_primary};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
"""
