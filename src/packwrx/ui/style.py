"""Custom Qt6 QProxyStyle rendering crisp vector checkboxes, radio buttons, and chevrons."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QProxyStyle,
    QStyle,
    QStyleFactory,
    QStyleOption,
    QWidget,
)

from packwrx.themes.presets import ResolvedTheme


def _srgb_channel_to_linear(val: float) -> float:
    return val / 12.92 if val <= 0.04045 else ((val + 0.055) / 1.055) ** 2.4


def _contrast_ink(hex_color: str) -> QColor:
    """Return high-contrast foreground ink (#090D16 or #FFFFFF) for a given fill color."""
    c = QColor(hex_color)
    if not c.isValid():
        return QColor("#FFFFFF")
    lum = (
        0.2126 * _srgb_channel_to_linear(c.redF())
        + 0.7152 * _srgb_channel_to_linear(c.greenF())
        + 0.0722 * _srgb_channel_to_linear(c.blueF())
    )
    return QColor("#090D16") if lum > 0.42 else QColor("#FFFFFF")


class PackWrxStyle(QProxyStyle):
    """Fusion-based QProxyStyle that paints crisp anti-aliased controls in the active theme."""

    def __init__(self, theme: ResolvedTheme) -> None:
        base = QStyleFactory.create("Fusion")
        super().__init__(base)
        self.theme = theme

    def set_theme(self, theme: ResolvedTheme) -> None:
        self.theme = theme

    def pixelMetric(
        self,
        metric: QStyle.PixelMetric,
        option: QStyleOption | None = None,
        widget: QWidget | None = None,
    ) -> int:
        if metric in (
            QStyle.PixelMetric.PM_IndicatorWidth,
            QStyle.PixelMetric.PM_IndicatorHeight,
            QStyle.PixelMetric.PM_ExclusiveIndicatorWidth,
            QStyle.PixelMetric.PM_ExclusiveIndicatorHeight,
        ):
            return 18
        if metric in (
            QStyle.PixelMetric.PM_CheckBoxLabelSpacing,
            QStyle.PixelMetric.PM_RadioButtonLabelSpacing,
        ):
            return 10
        return super().pixelMetric(metric, option, widget)

    def drawPrimitive(
        self,
        element: QStyle.PrimitiveElement,
        option: QStyleOption | None,
        painter: QPainter | None,
        widget: QWidget | None = None,
    ) -> None:
        if option is None or painter is None:
            return
        if element == QStyle.PrimitiveElement.PE_IndicatorCheckBox:
            self._draw_checkbox(option, painter)
            return
        if element == QStyle.PrimitiveElement.PE_IndicatorRadioButton:
            self._draw_radio(option, painter)
            return
        if element == QStyle.PrimitiveElement.PE_IndicatorArrowDown:
            self._draw_chevron_down(option, painter)
            return
        super().drawPrimitive(element, option, painter, widget)

    def _draw_checkbox(self, option: QStyleOption, painter: QPainter) -> None:
        t = self.theme
        state = option.state
        enabled = bool(state & QStyle.StateFlag.State_Enabled)
        checked = bool(state & QStyle.StateFlag.State_On)
        partial = bool(state & QStyle.StateFlag.State_NoChange)
        hovered = bool(state & QStyle.StateFlag.State_MouseOver) and enabled
        focused = bool(state & QStyle.StateFlag.State_HasFocus) and enabled

        rect = QRectF(option.rect)
        side = min(rect.width(), rect.height(), 18.0)
        box = QRectF(
            rect.center().x() - side / 2.0 + 0.75,
            rect.center().y() - side / 2.0 + 0.75,
            side - 1.5,
            side - 1.5,
        )

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        if checked or partial:
            if enabled:
                fill = QColor(t.accent_hover if hovered else t.accent_primary)
                border = fill
                ink = _contrast_ink(fill.name())
            else:
                fill = QColor(t.bg_card)
                border = QColor(t.border_strong)
                ink = QColor(t.text_muted)
            painter.setBrush(fill)
            painter.setPen(QPen(border, 1.5))
            painter.drawRoundedRect(box, 4.5, 4.5)

            pen = QPen(ink, 2.0 if enabled else 1.8)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if partial:
                y = box.center().y()
                painter.drawLine(QPointF(box.left() + box.width() * 0.24, y), QPointF(box.right() - box.width() * 0.24, y))
            else:
                path = QPainterPath()
                path.moveTo(box.left() + box.width() * 0.25, box.top() + box.height() * 0.52)
                path.lineTo(box.left() + box.width() * 0.43, box.top() + box.height() * 0.70)
                path.lineTo(box.left() + box.width() * 0.76, box.top() + box.height() * 0.31)
                painter.drawPath(path)
        else:
            fill = QColor(t.bg_input if enabled else t.bg_surface)
            border = QColor(t.accent_primary if (hovered or focused) else (t.border_strong if enabled else t.border))
            painter.setBrush(fill)
            painter.setPen(QPen(border, 1.5))
            painter.drawRoundedRect(box, 4.5, 4.5)

        painter.restore()

    def _draw_radio(self, option: QStyleOption, painter: QPainter) -> None:
        t = self.theme
        state = option.state
        enabled = bool(state & QStyle.StateFlag.State_Enabled)
        checked = bool(state & QStyle.StateFlag.State_On)
        hovered = bool(state & QStyle.StateFlag.State_MouseOver) and enabled
        focused = bool(state & QStyle.StateFlag.State_HasFocus) and enabled

        rect = QRectF(option.rect)
        side = min(rect.width(), rect.height(), 18.0)
        circle = QRectF(
            rect.center().x() - side / 2.0 + 0.75,
            rect.center().y() - side / 2.0 + 0.75,
            side - 1.5,
            side - 1.5,
        )

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        if checked:
            if enabled:
                fill = QColor(t.accent_hover if hovered else t.accent_primary)
                border = fill
                dot = _contrast_ink(fill.name())
            else:
                fill = QColor(t.bg_card)
                border = QColor(t.border_strong)
                dot = QColor(t.text_muted)
            painter.setBrush(fill)
            painter.setPen(QPen(border, 1.5))
            painter.drawEllipse(circle)

            dot_r = 3.5
            painter.setBrush(dot)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(circle.center(), dot_r, dot_r)
        else:
            fill = QColor(t.bg_input if enabled else t.bg_surface)
            border = QColor(t.accent_primary if (hovered or focused) else (t.border_strong if enabled else t.border))
            painter.setBrush(fill)
            painter.setPen(QPen(border, 1.5))
            painter.drawEllipse(circle)

        painter.restore()

    def _draw_chevron_down(self, option: QStyleOption, painter: QPainter) -> None:
        t = self.theme
        state = option.state
        enabled = bool(state & QStyle.StateFlag.State_Enabled)
        hovered = bool(state & QStyle.StateFlag.State_MouseOver) and enabled

        rect = QRectF(option.rect)
        cx = rect.center().x()
        cy = rect.center().y() + 0.5
        half_w = min(rect.width() * 0.30, 4.2)
        half_h = min(rect.height() * 0.22, 2.5)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = QColor(t.accent_primary if hovered else (t.text_secondary if enabled else t.text_muted))
        pen = QPen(color, 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        path = QPainterPath()
        path.moveTo(cx - half_w, cy - half_h)
        path.lineTo(cx, cy + half_h)
        path.lineTo(cx + half_w, cy - half_h)
        painter.drawPath(path)
        painter.restore()


def apply_packwrx_style(widget: QWidget, theme: ResolvedTheme) -> PackWrxStyle:
    """Install PackWrxStyle on the QApplication and widget tree using the resolved theme."""
    app = QApplication.instance()
    existing = app.style() if app is not None else None
    if isinstance(existing, PackWrxStyle):
        existing.set_theme(theme)
        style = existing
    else:
        style = PackWrxStyle(theme)
        if app is not None:
            app.setStyle(style)
    widget.setStyle(style)
    return style
