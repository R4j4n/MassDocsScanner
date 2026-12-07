"""Live camera preview: the newest frame, the detected page outline and a capture flash."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPaintEvent, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..autocapture import CaptureState

FLASH_MS = 180
FLASH_WIDTH = 14
OUTLINE_WIDTH = 4
WAITING_TEXT = "Waiting for camera…"

BACKGROUND = QColor(18, 18, 18)
FLASH_COLOR = QColor(52, 199, 89)
OVERLAY_TEXT_COLOR = QColor(235, 235, 235)
DEFAULT_OUTLINE = QColor(255, 179, 0)
OUTLINE_COLORS = {
    CaptureState.STEADY: QColor(52, 199, 89),     # green: about to capture
    CaptureState.DETECTED: QColor(255, 179, 0),   # amber: page seen, not steady yet
    CaptureState.WAITING: QColor(120, 160, 210),  # grey-blue: captured, waiting for the next page
}


class PreviewWidget(QWidget):
    """Paints the latest frame letterboxed, with the page outline on top."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._image: QImage | None = None
        self._corners: list[tuple[float, float]] | None = None
        self._outline_color = DEFAULT_OUTLINE
        self._connected = True
        self._camera_text = ""
        self._flashing = False
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.setInterval(FLASH_MS)
        self._flash_timer.timeout.connect(self._end_flash)
        self._overlay_font = QFont(self.font())
        self._overlay_font.setPointSize(22)
        # paintEvent covers the whole widget, so Qt need not clear it first.
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(320, 240)

    def sizeHint(self) -> QSize:
        return QSize(960, 720)

    def set_frame(self, image: QImage, corners_norm, metrics) -> None:
        """Show a new frame; only the latest one is kept."""
        self._image = image
        if corners_norm is None:
            self._corners = None
        else:
            self._corners = [(float(x), float(y)) for x, y in corners_norm]
        self._outline_color = OUTLINE_COLORS.get(getattr(metrics, "state", None), DEFAULT_OUTLINE)
        self.update()

    def set_camera_state(self, connected: bool, text: str) -> None:
        self._connected = connected
        self._camera_text = text
        if not connected:
            # Drop the stale picture so an old page is not mistaken for live video.
            self._image = None
            self._corners = None
        self.update()

    def flash(self) -> None:
        self._flashing = True
        self._flash_timer.start()
        self.update()

    def is_flashing(self) -> bool:
        return self._flashing

    def _end_flash(self) -> None:
        self._flashing = False
        self.update()

    def _image_rect(self) -> QRectF:
        """Largest rectangle with the image's aspect ratio, centred in the widget."""
        size = QSize(self._image.size()).scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        return QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2,
                      size.width(), size.height())

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), BACKGROUND)
        has_image = self._image is not None and not self._image.isNull()
        if has_image:
            target = self._image_rect()
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(target, self._image)
            if self._corners:
                self._paint_outline(painter, target)
        if not self._connected or not has_image:
            self._paint_overlay_text(painter)
        if self._flashing:
            self._paint_flash(painter)
        painter.end()

    def _paint_outline(self, painter: QPainter, target: QRectF) -> None:
        polygon = QPolygonF([
            QPointF(target.x() + x * target.width(), target.y() + y * target.height())
            for x, y in self._corners
        ])
        pen = QPen(self._outline_color, OUTLINE_WIDTH)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(polygon)

    def _paint_overlay_text(self, painter: QPainter) -> None:
        text = WAITING_TEXT if self._connected else (self._camera_text or "Camera disconnected")
        painter.setFont(self._overlay_font)
        painter.setPen(OVERLAY_TEXT_COLOR)
        flags = Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap
        painter.drawText(self.rect().adjusted(24, 24, -24, -24), flags, text)

    def _paint_flash(self, painter: QPainter) -> None:
        pen = QPen(FLASH_COLOR, FLASH_WIDTH)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        half = FLASH_WIDTH // 2
        painter.drawRect(self.rect().adjusted(half, half, -half, -half))
