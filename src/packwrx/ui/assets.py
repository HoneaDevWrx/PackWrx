"""Asset conversion & Qt icon/pixmap loading helpers (SVG, PNG, ICO) for PackWrx."""

from __future__ import annotations

import struct
from pathlib import Path

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

DEFAULT_FALLBACK_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0B1324"/>
      <stop offset="100%" stop-color="#1A163A"/>
    </linearGradient>
    <linearGradient id="ring" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#38BDF8"/>
      <stop offset="100%" stop-color="#8B5CF6"/>
    </linearGradient>
  </defs>
  <rect x="6" y="6" width="116" height="116" rx="26" fill="url(#bg)" stroke="url(#ring)" stroke-width="5"/>
  <path d="M36 90V38h13v20h26V38h13v52H75V69H49v21H36z" fill="#F8FAFC"/>
  <path d="M90 64l14-12v24L90 64z" fill="#A78BFA"/>
</svg>"""


def render_svg_to_image(svg_bytes: bytes, size: int = 256) -> QImage:
    """Render SVG bytes cleanly into an ARGB32 QImage of size x size."""
    renderer = QSvgRenderer(QByteArray(svg_bytes))
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(painter)
    painter.end()
    return image


def load_pixmap(asset_path: Path | None, width: int, height: int) -> QPixmap:
    """Load an SVG, PNG, or ICO asset as a crisp scaled QPixmap (with HoneaDevWrx fallback)."""
    if asset_path and asset_path.is_file():
        ext = asset_path.suffix.lower()
        if ext == ".svg":
            img = render_svg_to_image(asset_path.read_bytes(), max(width, height))
            return QPixmap.fromImage(img).scaled(
                width,
                height,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        pm = QPixmap(str(asset_path))
        if not pm.isNull():
            return pm.scaled(
                width,
                height,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )

    fallback = render_svg_to_image(DEFAULT_FALLBACK_SVG.encode("utf-8"), max(width, height))
    return QPixmap.fromImage(fallback).scaled(
        width,
        height,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


def load_window_icon(asset_path: Path | None) -> QIcon:
    """Load a multi-resolution QIcon from .ico, .png, or .svg."""
    if asset_path and asset_path.is_file() and asset_path.suffix.lower() != ".svg":
        icon = QIcon(str(asset_path))
        if not icon.isNull():
            return icon
    icon = QIcon()
    for sz in (16, 32, 48, 64, 128, 256):
        icon.addPixmap(load_pixmap(asset_path, sz, sz))
    return icon


def ensure_ico_file(source_asset: Path | None, output_ico: Path) -> Path | None:
    """Convert .svg or .png into a valid multi-size Windows .ico file (pure Python PNG-in-ICO)."""
    if source_asset is None or not source_asset.is_file():
        return None
    output_ico.parent.mkdir(parents=True, exist_ok=True)
    if source_asset.suffix.lower() == ".ico":
        output_ico.write_bytes(source_asset.read_bytes())
        return output_ico

    # Render PNG frames at standard Windows icon sizes (requires QGuiApplication or offscreen Qt)
    sizes = [16, 24, 32, 48, 64, 128, 256]
    png_frames: list[tuple[int, bytes]] = []
    from PySide6.QtCore import QBuffer, QIODevice

    for sz in sizes:
        pm = load_pixmap(source_asset, sz, sz)
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        pm.save(buf, "PNG")
        png_frames.append((sz, bytes(buf.data())))

    # Write standard ICONDIR + ICONDIRENTRY + PNG payloads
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
