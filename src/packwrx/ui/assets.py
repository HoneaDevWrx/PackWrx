"""Asset conversion, HiDPI SVG rendering, and fallback hero banners for PackWrx."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer

if TYPE_CHECKING:
    from packwrx.schema.manifest import PackWrxManifest
    from packwrx.themes.presets import ResolvedTheme

DEFAULT_FALLBACK_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0D1117"/>
      <stop offset="100%" stop-color="#16233B"/>
    </linearGradient>
    <linearGradient id="ring" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#2563EB"/>
      <stop offset="100%" stop-color="#38BDF8"/>
    </linearGradient>
  </defs>
  <rect x="6" y="6" width="116" height="116" rx="24" fill="url(#bg)" stroke="url(#ring)" stroke-width="5"/>
  <path d="M36 90V38h13v20h26V38h13v52H75V69H49v21H36z" fill="#F1F5F9"/>
</svg>"""


def render_svg_to_image(svg_bytes: bytes, width: int, height: int | None = None) -> QImage:
    """Render SVG bytes into an ARGB32 QImage preserving aspect ratio inside width x height."""
    renderer = QSvgRenderer(QByteArray(svg_bytes))
    target_w = max(1, int(width))
    target_h = max(1, int(height)) if height is not None else target_w

    vb = renderer.viewBoxF()
    if vb.width() <= 0 or vb.height() <= 0:
        ds = renderer.defaultSize()
        if ds.width() > 0 and ds.height() > 0:
            vb = QRectF(0, 0, ds.width(), ds.height())

    if vb.width() > 0 and vb.height() > 0:
        aspect = vb.width() / vb.height()
        if height is None:
            if aspect >= 1.0:
                out_w = target_w
                out_h = max(1, round(target_w / aspect))
            else:
                out_h = target_w
                out_w = max(1, round(target_w * aspect))
        else:
            box_aspect = target_w / target_h
            if aspect > box_aspect:
                out_w = target_w
                out_h = max(1, round(target_w / aspect))
            else:
                out_h = target_h
                out_w = max(1, round(target_h * aspect))
    else:
        out_w, out_h = target_w, target_h

    image = QImage(out_w, out_h, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    renderer.render(painter, QRectF(0, 0, out_w, out_h))
    painter.end()
    return image


def load_pixmap(asset_path: Path | None, width: int, height: int, *, dpr: float = 2.0) -> QPixmap:
    """Load an SVG, PNG, or ICO asset as a crisp HiDPI scaled QPixmap (preserving aspect ratio)."""
    eff_dpr = max(1.0, float(dpr))
    px_w = max(1, round(width * eff_dpr))
    px_h = max(1, round(height * eff_dpr))

    if asset_path and asset_path.is_file():
        ext = asset_path.suffix.lower()
        if ext == ".svg":
            img = render_svg_to_image(asset_path.read_bytes(), px_w, px_h)
            pm = QPixmap.fromImage(img)
            pm.setDevicePixelRatio(eff_dpr)
            return pm
        pm = QPixmap(str(asset_path))
        if not pm.isNull():
            scaled = pm.scaled(
                px_w,
                px_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            scaled.setDevicePixelRatio(eff_dpr)
            return scaled

    fallback = render_svg_to_image(DEFAULT_FALLBACK_SVG.encode("utf-8"), px_w, px_h)
    pm = QPixmap.fromImage(fallback)
    pm.setDevicePixelRatio(eff_dpr)
    return pm


def render_fallback_hero_banner(
    manifest: PackWrxManifest,
    theme: ResolvedTheme,
    logo_path: Path | None,
    width: int = 560,
    height: int = 196,
    *,
    dpr: float = 2.0,
) -> QPixmap:
    """Programmatically paint a clean architectural hero banner when no hero_banner SVG is provided."""
    eff_dpr = max(1.0, float(dpr))
    img = QImage(round(width * eff_dpr), round(height * eff_dpr), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor(theme.bg_surface))
    img.setDevicePixelRatio(eff_dpr)

    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    # Top accent hairline bar
    p.fillRect(QRectF(0, 0, width, 3), QColor(theme.accent_primary))

    # Subtle architectural grid lines on right half
    grid_color = QColor(theme.border)
    grid_color.setAlpha(90 if not theme.is_light else 120)
    p.setPen(QPen(grid_color, 1.0))
    for x in range(300, width, 32):
        p.drawLine(QPointF(x, 0), QPointF(x, height))
    for y in range(28, height, 32):
        p.drawLine(QPointF(280, y), QPointF(width, y))

    # Minimal geometric accent motif on far right
    accent = QColor(theme.accent_primary)
    accent.setAlpha(38)
    p.setBrush(accent)
    p.setPen(QPen(QColor(theme.accent_primary), 1.0))
    p.drawRoundedRect(QRectF(width - 136, 48, 84, 84), 14, 14)

    sec = QColor(theme.accent_secondary)
    sec.setAlpha(36)
    p.setBrush(sec)
    p.setPen(QPen(QColor(theme.accent_secondary), 1.0))
    p.drawRoundedRect(QRectF(width - 104, 80, 62, 62), 10, 10)

    # App logo mark
    logo_pm = load_pixmap(logo_path, 60, 60, dpr=eff_dpr)
    p.drawPixmap(QPointF(30, (height - 60) / 2.0), logo_pm)

    # Product wordmark & tagline
    title_font = QFont("Segoe UI Variable Text", 20, QFont.Weight.Bold)
    title_font.setStyleHint(QFont.StyleHint.SansSerif)
    p.setFont(title_font)
    p.setPen(QColor(theme.text_primary))
    p.drawText(
        QRectF(108, 60, width - 270, 36),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        manifest.app.effective_display_name,
    )

    sub_font = QFont("Segoe UI Variable Text", 10, QFont.Weight.Normal)
    sub_font.setStyleHint(QFont.StyleHint.SansSerif)
    p.setFont(sub_font)
    p.setPen(QColor(theme.text_muted))
    tagline = manifest.app.tagline or f"{manifest.app.publisher} · v{manifest.app.version}"
    p.drawText(
        QRectF(108, 98, width - 270, 44),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
        tagline,
    )

    # Publisher micro-label bottom-left aligned with wordmark
    pub_font = QFont("Consolas", 8.5, QFont.Weight.Medium)
    p.setFont(pub_font)
    p.setPen(QColor(theme.accent_secondary))
    p.drawText(QRectF(108, height - 34, 240, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{manifest.app.publisher}  ·  v{manifest.app.version}")

    p.end()
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(eff_dpr)
    return pm


def load_window_icon(asset_path: Path | None) -> QIcon:
    """Load a multi-resolution QIcon from .ico, .png, or .svg."""
    if asset_path and asset_path.is_file() and asset_path.suffix.lower() != ".svg":
        icon = QIcon(str(asset_path))
        if not icon.isNull():
            return icon
    icon = QIcon()
    for sz in (16, 32, 48, 64, 128, 256):
        icon.addPixmap(load_pixmap(asset_path, sz, sz, dpr=1.0))
    return icon


def ensure_ico_file(source_asset: Path | None, output_ico: Path) -> Path | None:
    """Convert .svg or .png into a valid multi-size Windows .ico file (pure Python PNG-in-ICO)."""
    if source_asset is None or not source_asset.is_file():
        return None
    output_ico.parent.mkdir(parents=True, exist_ok=True)
    if source_asset.suffix.lower() == ".ico":
        output_ico.write_bytes(source_asset.read_bytes())
        return output_ico

    sizes = [16, 24, 32, 48, 64, 128, 256]
    png_frames: list[tuple[int, bytes]] = []
    from PySide6.QtCore import QBuffer, QIODevice

    for sz in sizes:
        pm = load_pixmap(source_asset, sz, sz, dpr=1.0)
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        pm.save(buf, "PNG")
        png_frames.append((sz, bytes(buf.data())))

    header = struct.pack("<HHH", 0, 1, len(png_frames))
    offset = 6 + 16 * len(png_frames)
    entries = bytearray()
    payload = bytearray()
    for sz, png_bytes in png_frames:
        w = 0 if sz >= 256 else sz
        h = 0 if sz >= 256 else sz
        entries.extend(struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(png_bytes), offset))
        payload.extend(png_bytes)
        offset += len(png_bytes)

    output_ico.write_bytes(header + bytes(entries) + bytes(payload))
    return output_ico
