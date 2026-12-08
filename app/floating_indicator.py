"""
Sleek, non-focus-stealing floating dictation HUD capsule.
Pops up at the bottom-center of the active screen when the user presses their mouse side button,
without stealing keyboard focus from the target input box.
"""

import ctypes
import math
import sys
import time
from typing import List

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QWidget

IS_WINDOWS = sys.platform == "win32"


def _apply_win32_no_activate(hwnd: int) -> None:
    """Apply WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW so the pill never steals focus."""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        GWL_EXSTYLE = -20
        WS_EX_TOPMOST = 0x00000008
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOACTIVATE = 0x08000000

        if ctypes.sizeof(ctypes.c_void_p) == 8:
            get_long = user32.GetWindowLongPtrW
            set_long = user32.SetWindowLongPtrW
            get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
            get_long.restype = ctypes.c_ssize_t
            set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
            set_long.restype = ctypes.c_ssize_t
        else:
            get_long = user32.GetWindowLongW
            set_long = user32.SetWindowLongW

        style = get_long(hwnd, GWL_EXSTYLE)
        new_style = style | WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
        if new_style != style:
            set_long(hwnd, GWL_EXSTYLE, new_style)
    except Exception:
        pass


class FloatingDictationIndicator(QWidget):
    """
    Minimal dark frosted capsule HUD with 4 visual states:
      - listening: pulsing red dot + live audio waveform + timer + cancel button
      - recognizing: animated cyan-indigo bars + "正在识别..." + engine badge
      - done: emerald check + brief text preview (auto-hides)
      - error: amber/red dot + concise message (auto-hides)
    """

    cancel_requested = Signal()

    STATE_HIDDEN = "hidden"
    STATE_LISTENING = "listening"
    STATE_RECOGNIZING = "recognizing"
    STATE_DONE = "done"
    STATE_ERROR = "error"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)

        self._state = self.STATE_HIDDEN
        self._engine_badge = "Qwen 1.7B"
        self._trigger_hint = "再按侧键结束"
        self._status_text = ""
        self._start_ts = 0.0
        self._phase = 0.0
        self._volume = 0.0
        self._bars: List[float] = [0.15] * 11
        self._cancel_rect = QRect()
        self._hover_cancel = False
        self._drag_pos: QPoint | None = None
        self._user_moved = False

        self.setFixedSize(316, 56)
        self.setMouseTracking(True)

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(33)  # ~30 FPS only while visible
        self._anim_timer.timeout.connect(self._tick_animation)

        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.timeout.connect(self.hide_indicator)

    def showEvent(self, event):
        super().showEvent(event)
        _apply_win32_no_activate(int(self.winId()))

    def _reposition_near_active_screen(self):
        if self._user_moved:
            return
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if not screen:
            return
        geo = screen.availableGeometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + geo.height() - self.height() - 48
        self.move(x, y)

    def show_listening(self, engine_badge: str = "Qwen 1.7B", trigger_hint: str = "再按侧键结束"):
        self._auto_hide_timer.stop()
        self._state = self.STATE_LISTENING
        self._engine_badge = engine_badge
        self._trigger_hint = trigger_hint
        self._start_ts = time.monotonic()
        self._volume = 0.0
        self._bars = [0.15] * len(self._bars)
        self.setFixedSize(324, 56)
        self._reposition_near_active_screen()
        self._anim_timer.start()
        self.show()
        self.raise_()
        _apply_win32_no_activate(int(self.winId()))
        self.update()

    def show_recognizing(self, engine_badge: str = "Qwen 1.7B"):
        self._auto_hide_timer.stop()
        self._state = self.STATE_RECOGNIZING
        self._engine_badge = engine_badge
        self._status_text = "正在识别..."
        self.setFixedSize(276, 56)
        self._reposition_near_active_screen()
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        if not self.isVisible():
            self.show()
            _apply_win32_no_activate(int(self.winId()))
        self.update()

    def show_done(self, text: str, pasted: bool = True):
        self._anim_timer.stop()
        self._state = self.STATE_DONE
        clean = " ".join(text.strip().split())
        if len(clean) > 16:
            clean = clean[:16] + "…"
        prefix = "已输入" if pasted else "已复制"
        self._status_text = f"{prefix}：{clean}" if clean else prefix
        self.setFixedSize(316, 54)
        self._reposition_near_active_screen()
        if not self.isVisible():
            self.show()
            _apply_win32_no_activate(int(self.winId()))
        self.update()
        self._auto_hide_timer.start(1150)

    def show_error(self, message: str, duration_ms: int = 2400):
        self._anim_timer.stop()
        self._state = self.STATE_ERROR
        clean = " ".join((message or "识别失败").strip().split())
        if len(clean) > 26:
            clean = clean[:26] + "…"
        self._status_text = clean
        self.setFixedSize(330, 54)
        self._reposition_near_active_screen()
        if not self.isVisible():
            self.show()
            _apply_win32_no_activate(int(self.winId()))
        self.update()
        self._auto_hide_timer.start(duration_ms)

    def hide_indicator(self):
        self._auto_hide_timer.stop()
        self._anim_timer.stop()
        self._state = self.STATE_HIDDEN
        self._hover_cancel = False
        self.hide()

    def update_volume(self, level: float):
        """Feed live microphone RMS level (0.0 - 1.0)."""
        clamped = max(0.0, min(1.0, float(level)))
        # Smooth attack / decay
        self._volume = clamped * 0.65 + self._volume * 0.35

    def _tick_animation(self):
        self._phase += 0.22
        if self._state == self.STATE_LISTENING:
            n = len(self._bars)
            center = (n - 1) / 2.0
            for i in range(n):
                dist = abs(i - center) / max(center, 1.0)
                envelope = 1.0 - 0.52 * dist
                wave = 0.5 + 0.5 * math.sin(self._phase * 1.4 + i * 0.72)
                target = 0.14 + (0.14 + self._volume * 0.86) * envelope * (0.35 + 0.65 * wave)
                self._bars[i] = self._bars[i] * 0.45 + min(1.0, target) * 0.55
        self.update()

    # ---- Dragging & Cancel Click (without stealing keyboard focus) ----

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            if self._state == self.STATE_LISTENING and self._cancel_rect.contains(pos):
                self.cancel_requested.emit()
                event.accept()
                return
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        hover = self._state == self.STATE_LISTENING and self._cancel_rect.contains(pos)
        if hover != self._hover_cancel:
            self._hover_cancel = hover
            self.setCursor(Qt.PointingHandCursor if hover else Qt.OpenHandCursor)
            self.update()
        if self._drag_pos is not None and (event.buttons() & Qt.LeftButton):
            self._user_moved = True
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        event.accept()

    def leaveEvent(self, event):
        if self._hover_cancel:
            self._hover_cancel = False
            self.update()
        super().leaveEvent(event)

    # ---- Custom High-DPI Capsule Painting ----

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        rect = QRectF(3.5, 3.5, self.width() - 7.0, self.height() - 7.0)
        radius = rect.height() / 2.0

        # Outer soft glow shadow
        shadow_path = QPainterPath()
        shadow_path.addRoundedRect(rect.adjusted(-1.5, 1.0, 1.5, 2.5), radius + 1.5, radius + 1.5)
        painter.fillPath(shadow_path, QColor(0, 0, 0, 58))

        # Main dark frosted glass capsule
        bg_path = QPainterPath()
        bg_path.addRoundedRect(rect, radius, radius)
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, QColor(22, 26, 36, 242))
        grad.setColorAt(1.0, QColor(15, 18, 26, 246))
        painter.fillPath(bg_path, QBrush(grad))

        # Accent rim border
        if self._state == self.STATE_LISTENING:
            border_color = QColor(244, 92, 108, 175)
        elif self._state == self.STATE_RECOGNIZING:
            border_color = QColor(96, 165, 250, 185)
        elif self._state == self.STATE_DONE:
            border_color = QColor(52, 211, 153, 185)
        else:
            border_color = QColor(251, 146, 60, 185)
        painter.setPen(QPen(border_color, 1.3))
        painter.drawPath(bg_path)

        cy = rect.center().y()

        if self._state == self.STATE_LISTENING:
            self._paint_listening(painter, rect, cy)
        elif self._state == self.STATE_RECOGNIZING:
            self._paint_recognizing(painter, rect, cy)
        elif self._state == self.STATE_DONE:
            self._paint_done(painter, rect, cy)
        elif self._state == self.STATE_ERROR:
            self._paint_error(painter, rect, cy)

        painter.end()

    def _paint_listening(self, painter: QPainter, rect: QRectF, cy: float):
        # Pulsing recording dot
        pulse = 0.5 + 0.5 * math.sin(self._phase * 1.5)
        dot_x = rect.left() + 24.0
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(244, 63, 94, int(45 + 65 * pulse)))
        halo_r = 9.0 + 3.0 * pulse
        painter.drawEllipse(QPoint(int(dot_x), int(cy)), int(halo_r), int(halo_r))
        painter.setBrush(QColor(244, 63, 94, 255))
        painter.drawEllipse(QRectF(dot_x - 5.0, cy - 5.0, 10.0, 10.0))

        # Live audio waveform bars
        bar_start_x = rect.left() + 44.0
        bar_w = 3.0
        bar_gap = 3.5
        max_h = 22.0
        for i, val in enumerate(self._bars):
            bh = max(4.0, val * max_h)
            bx = bar_start_x + i * (bar_w + bar_gap)
            by = cy - bh / 2.0
            bar_color = QColor(248, 113, 113) if val > 0.65 else QColor(226, 232, 240)
            painter.setBrush(bar_color)
            painter.drawRoundedRect(QRectF(bx, by, bar_w, bh), 1.5, 1.5)

        # Elapsed timer
        elapsed = max(0, int(time.monotonic() - self._start_ts))
        mins, secs = divmod(elapsed, 60)
        timer_str = f"{mins:02d}:{secs:02d}"
        painter.setPen(QColor(248, 250, 252))
        font_timer = QFont("Consolas", 10, QFont.Bold)
        painter.setFont(font_timer)
        timer_x = bar_start_x + len(self._bars) * (bar_w + bar_gap) + 8.0
        painter.drawText(QRectF(timer_x, rect.top(), 46, rect.height()), Qt.AlignVCenter | Qt.AlignLeft, timer_str)

        # Compact hint
        painter.setPen(QColor(148, 163, 184))
        font_hint = QFont("Microsoft YaHei UI", 8)
        painter.setFont(font_hint)
        hint_x = timer_x + 48.0
        hint_w = rect.right() - 38.0 - hint_x
        if hint_w > 30:
            painter.drawText(
                QRectF(hint_x, rect.top(), hint_w, rect.height()),
                Qt.AlignVCenter | Qt.AlignLeft,
                self._trigger_hint,
            )

        # Minimal cancel button (×)
        cx = int(rect.right() - 22.0)
        self._cancel_rect = QRect(cx - 11, int(cy) - 11, 22, 22)
        if self._hover_cancel:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(255, 255, 255, 36))
            painter.drawEllipse(self._cancel_rect)
        painter.setPen(QPen(QColor(203, 213, 225) if not self._hover_cancel else QColor(255, 255, 255), 1.6))
        painter.drawLine(cx - 4, int(cy) - 4, cx + 4, int(cy) + 4)
        painter.drawLine(cx + 4, int(cy) - 4, cx - 4, int(cy) + 4)

    def _paint_recognizing(self, painter: QPainter, rect: QRectF, cy: float):
        # Animated 3-dot wave spinner
        start_x = rect.left() + 24.0
        painter.setPen(Qt.NoPen)
        for i in range(3):
            wave = 0.5 + 0.5 * math.sin(self._phase * 1.8 - i * 0.9)
            r = 3.2 + 1.8 * wave
            alpha = int(120 + 135 * wave)
            painter.setBrush(QColor(96, 165, 250, alpha))
            painter.drawEllipse(QRectF(start_x + i * 11.0 - r, cy - r, r * 2, r * 2))

        # Status text
        painter.setPen(QColor(241, 245, 249))
        painter.setFont(QFont("Microsoft YaHei UI", 10, QFont.DemiBold))
        painter.drawText(
            QRectF(rect.left() + 62.0, rect.top(), 110.0, rect.height()),
            Qt.AlignVCenter | Qt.AlignLeft,
            self._status_text or "正在识别...",
        )

        # Engine badge pill
        badge_rect = QRectF(rect.right() - 84.0, cy - 11.0, 68.0, 22.0)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(59, 130, 246, 52))
        painter.drawRoundedRect(badge_rect, 11.0, 11.0)
        painter.setPen(QColor(147, 197, 253))
        painter.setFont(QFont("Segoe UI", 8, QFont.Bold))
        painter.drawText(badge_rect, Qt.AlignCenter, self._engine_badge)

    def _paint_done(self, painter: QPainter, rect: QRectF, cy: float):
        # Emerald circle + checkmark
        cx = rect.left() + 24.0
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(16, 185, 129, 235))
        painter.drawEllipse(QRectF(cx - 9.0, cy - 9.0, 18.0, 18.0))
        painter.setPen(QPen(QColor(255, 255, 255), 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawLine(int(cx - 4), int(cy), int(cx - 1), int(cy + 3))
        painter.drawLine(int(cx - 1), int(cy + 3), int(cx + 5), int(cy - 3))

        painter.setPen(QColor(236, 253, 245))
        painter.setFont(QFont("Microsoft YaHei UI", 9, QFont.DemiBold))
        painter.drawText(
            QRectF(rect.left() + 44.0, rect.top(), rect.width() - 58.0, rect.height()),
            Qt.AlignVCenter | Qt.AlignLeft,
            self._status_text,
        )

    def _paint_error(self, painter: QPainter, rect: QRectF, cy: float):
        cx = rect.left() + 24.0
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(245, 158, 11, 235))
        painter.drawEllipse(QRectF(cx - 9.0, cy - 9.0, 18.0, 18.0))
        painter.setPen(QColor(20, 24, 34))
        painter.setFont(QFont("Segoe UI", 10, QFont.Bold))
        painter.drawText(QRectF(cx - 9.0, cy - 9.0, 18.0, 18.0), Qt.AlignCenter, "!")

        painter.setPen(QColor(254, 243, 199))
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        painter.drawText(
            QRectF(rect.left() + 44.0, rect.top(), rect.width() - 58.0, rect.height()),
            Qt.AlignVCenter | Qt.AlignLeft,
            self._status_text,
        )
