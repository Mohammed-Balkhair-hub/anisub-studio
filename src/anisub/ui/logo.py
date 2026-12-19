"""The app mark, drawn in code so the same artwork feeds the UI and the icon generator."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap


def paint_logo(painter: QPainter, size: float) -> None:
    """Paint the logo into a ``size`` × ``size`` square at the painter's origin."""
    painter.setRenderHint(QPainter.Antialiasing)
    s = size / 100.0   # design grid is 100 × 100

    # Rounded tile with the violet → pink brand gradient.
    tile = QPainterPath()
    tile.addRoundedRect(QRectF(4 * s, 4 * s, 92 * s, 92 * s), 23 * s, 23 * s)
    gradient = QLinearGradient(QPointF(4 * s, 4 * s), QPointF(96 * s, 96 * s))
    gradient.setColorAt(0.0, QColor("#7A5CFF"))
    gradient.setColorAt(0.55, QColor("#B46BFF"))
    gradient.setColorAt(1.0, QColor("#FF6FA3"))
    painter.fillPath(tile, QBrush(gradient))

    # A soft highlight on the top-left.
    glow = QLinearGradient(QPointF(0, 4 * s), QPointF(0, 60 * s))
    glow.setColorAt(0.0, QColor(255, 255, 255, 60))
    glow.setColorAt(1.0, QColor(255, 255, 255, 0))
    painter.fillPath(tile, QBrush(glow))

    # The "screen": a frame with two subtitle bars, the lower one highlighted.
    pen = QPen(QColor(255, 255, 255, 235), 5.2 * s, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawRoundedRect(QRectF(21 * s, 26 * s, 58 * s, 44 * s), 9 * s, 9 * s)

    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(255, 255, 255, 150))
    painter.drawRoundedRect(QRectF(32 * s, 47 * s, 36 * s, 5.4 * s), 2.7 * s, 2.7 * s)
    painter.setBrush(QColor("#FFFFFF"))
    painter.drawRoundedRect(QRectF(37 * s, 57 * s, 26 * s, 5.4 * s), 2.7 * s, 2.7 * s)

    # A four-point sparkle for the AI touch.
    cx, cy, r = 72 * s, 27 * s, 11.5 * s
    spark = QPainterPath()
    spark.moveTo(cx, cy - r)
    spark.quadTo(cx + r * 0.18, cy - r * 0.18, cx + r, cy)
    spark.quadTo(cx + r * 0.18, cy + r * 0.18, cx, cy + r)
    spark.quadTo(cx - r * 0.18, cy + r * 0.18, cx - r, cy)
    spark.quadTo(cx - r * 0.18, cy - r * 0.18, cx, cy - r)
    painter.setBrush(QColor("#FFE9A8"))
    painter.setPen(QPen(QColor("#B46BFF"), 2.2 * s))
    painter.drawPath(spark)


def logo_pixmap(size: int, device_ratio: float = 1.0) -> QPixmap:
    px = int(size * device_ratio)
    pixmap = QPixmap(px, px)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    paint_logo(painter, px)
    painter.end()
    pixmap.setDevicePixelRatio(device_ratio)
    return pixmap
