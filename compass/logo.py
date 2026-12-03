"""Native PySide6 Aces Intelligence logo widget, loading spinner, splash screen, and SVG generator.

Faithfully renders the exact vector geometry and animation choreography from aces-logo.js
using pure QPainter paths with zero external dependencies.
"""
from __future__ import annotations

import math
import re
import time

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
    QTransform,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

# Exact geometry from aces-logo.js
VIEWBOX = (320.0, 305.0, 640.0, 500.0)
BODY_PATH_DATA = "M342 783L797 327V706H863V452H940V783H720V517L528 706H672V783Z"
DOT_RECT = (863.0, 327.0, 77.0, 78.0)
DOT_CENTER = (901.5, 366.0)
WORDMARK_TEXT = "ACES INTELLIGENCE"

GLYPHS = {
    "A": (26.0, "M0 28V7L7 0H19L26 7V28M0 15H26"),
    "C": (26.0, "M26 0H7L0 7V21L7 28H26"),
    "E": (26.0, "M26 0H0V28H26M0 14H22"),
    "S": (26.0, "M26 0H6L0 6V9L6 14H20L26 19V22L20 28H0"),
    "I": (0.0, "M0 0V28"),
    "N": (26.0, "M0 28V0L26 28V0"),
    "T": (26.0, "M0 0H26M13 0V28"),
    "L": (26.0, "M0 0V28H26"),
    "G": (26.0, "M26 0H7L0 7V21L7 28H26V14H14"),
}
GH = 28.0
GAP = 8.0
SPACE = 16.0
ORIGIN = (372.9, 726.7)
SPAN = 513.0
YSCALE = 1.1

LOGO_PALETTES = {
    "Light": dict(color="#0A3594", accent="#2F7BFF", shadow="#000000", shadow_alpha=68, sheen="#FFFFFF"),
    "Dark": dict(color="#FFFFFF", accent="#6FA8FF", shadow="#4C8DFF", shadow_alpha=90, sheen="#6FA8FF"),
    "Brand": dict(color="#2F7BFF", accent="#8AB8FF", shadow="#2F7BFF", shadow_alpha=95, sheen="#FFFFFF"),
    "Overlay": dict(color="#FFFFFF", accent="#6FA8FF", shadow="#4C8DFF", shadow_alpha=85, sheen="#6FA8FF"),
    "High contrast": dict(color="#FFFFFF", accent="#FFFF00", shadow="#000000", shadow_alpha=0, sheen="#FFFF00"),
}

_CMD_RE = re.compile(r"[MLHVZmlhvz]|[-+]?\d*\.?\d+")


def parse_svg_path(data: str) -> QPainterPath:
    """Parse absolute M/L/H/V/Z commands used by the Aces Intelligence logo."""
    tokens = _CMD_RE.findall(data)
    path = QPainterPath()
    i = 0
    cmd = ""
    cx = cy = sx = sy = 0.0
    while i < len(tokens):
        tok = tokens[i]
        if tok.isalpha():
            cmd = tok
            i += 1
            if cmd in ("Z", "z"):
                path.closeSubpath()
                cx, cy = sx, sy
            continue
        if cmd == "M":
            cx, cy = float(tokens[i]), float(tokens[i + 1])
            sx, sy = cx, cy
            path.moveTo(cx, cy)
            i += 2
            cmd = "L"
        elif cmd == "L":
            cx, cy = float(tokens[i]), float(tokens[i + 1])
            path.lineTo(cx, cy)
            i += 2
        elif cmd == "H":
            cx = float(tokens[i])
            path.lineTo(cx, cy)
            i += 1
        elif cmd == "V":
            cy = float(tokens[i])
            path.lineTo(cx, cy)
            i += 1
        else:
            i += 1
    return path


def _letter_items() -> tuple[list[tuple[float, str, QPainterPath]], float]:
    x = 0.0
    items: list[tuple[float, str, QPainterPath]] = []
    for ch in WORDMARK_TEXT:
        if ch == " ":
            x += SPACE
            continue
        w, d = GLYPHS[ch]
        items.append((x, d, parse_svg_path(d)))
        x += w + GAP
    scale = SPAN / (x - GAP)
    return items, scale


_BODY_PATH = parse_svg_path(BODY_PATH_DATA)
_LETTERS, _LETTER_SCALE = _letter_items()


def build_logo_svg(theme: str = "Light", wordmark: bool = True, favicon: bool = False) -> str:
    """Generate a crisp standalone SVG matching aces-logo.js."""
    pal = LOGO_PALETTES.get(theme, LOGO_PALETTES["Light"])
    c = pal["color"]
    if favicon:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="290 270 700 570">'
            '<rect x="290" y="270" width="700" height="570" rx="110" fill="#0A1B47"/>'
            f'<path d="{BODY_PATH_DATA}" fill="#FFFFFF"/>'
            f'<rect x="{DOT_RECT[0]:g}" y="{DOT_RECT[1]:g}" width="{DOT_RECT[2]:g}" height="{DOT_RECT[3]:g}" fill="#2F7BFF"/>'
            "</svg>\n"
        )
    letters_svg = ""
    if wordmark:
        s = _LETTER_SCALE
        parts = [
            f'<g transform="translate({ORIGIN[0]} {ORIGIN[1]}) rotate(-45) scale({s:.4f} {s * YSCALE:.4f})">'
        ]
        for x, d, _ in _LETTERS:
            parts.append(
                f'<g transform="translate({x:g} {-GH:g})">'
                f'<path d="{d}" fill="none" stroke="{c}" stroke-width="2.9" stroke-linejoin="miter" stroke-linecap="butt"/>'
                "</g>"
            )
        parts.append("</g>")
        letters_svg = "".join(parts)
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="320 305 640 500" role="img" aria-label="Aces Intelligence">\n'
        f'  <path d="{BODY_PATH_DATA}" fill="{c}" stroke="{c}" stroke-width="2" stroke-linejoin="miter"/>\n'
        f'  <rect x="{DOT_RECT[0]:g}" y="{DOT_RECT[1]:g}" width="{DOT_RECT[2]:g}" height="{DOT_RECT[3]:g}" fill="{c}"/>\n'
        + (f"  {letters_svg}\n" if letters_svg else "")
        + "</svg>\n"
    )


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def _lerp_color(a: QColor, b: QColor, t: float) -> QColor:
    t = _clamp(t)
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
        int(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


def _drop_y_offset(t: float) -> tuple[float, float]:
    """Keyframe bounce matching aces-logo.js @keyframes drop."""
    t = _clamp(t)
    if t < 0.55:
        k = t / 0.55
        # ease-in
        e = k * k
        return -240.0 * (1.0 - e), k
    if t < 0.72:
        k = (t - 0.55) / 0.17
        return -14.0 * math.sin(k * math.pi * 0.5), 1.0
    if t < 0.86:
        k = (t - 0.72) / 0.14
        return -14.0 * math.cos(k * math.pi * 0.5), 1.0
    if t < 0.93:
        k = (t - 0.86) / 0.07
        return -4.0 * math.sin(k * math.pi * 0.5), 1.0
    k = (t - 0.93) / 0.07
    return -4.0 * (1.0 - k), 1.0


class AcesLogoWidget(QWidget):
    """Animated, theme-aware vector Aces Intelligence logo widget.

    Supports:
    - Intro animation (stroke draw -> fill -> dot drop bounce -> diagonal wordmark slide)
    - Loading spinner animation (diagonal lettering wave + pulsing accent glow)
    - Interactive hover (cursor-tracked dot + sheen sweep) and click ripple burst
    """

    activated = Signal(float, float)
    introFinished = Signal()

    def __init__(
        self,
        size: int = 160,
        theme: str = "Dark",
        wordmark: str = "auto",
        animate: str = "none",
        loading: bool = False,
        track: bool = True,
        reduced_motion: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._theme = theme if theme in LOGO_PALETTES else "Dark"
        self._wordmark = wordmark
        self._loading = bool(loading)
        self._track = bool(track)
        self._reduced_motion = bool(reduced_motion)
        self._mode = "ready"
        self._intro_start = 0.0
        self._load_start = time.monotonic()
        self._hover = False
        self._hover_start = 0.0
        self._dot_offset = QPointF(0.0, 0.0)
        self._dot_target = QPointF(0.0, 0.0)
        self._ripples: list[tuple[float, float, float]] = []  # (x, y, start_t)
        self._dot_burst_start = -10.0

        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Aces Intelligence logo")
        self.set_logo_width(size)

        self._timer = QTimer(self)
        self._timer.setInterval(16)  # ~60 FPS only when active
        self._timer.timeout.connect(self._tick)

        if animate == "intro" and not self._reduced_motion:
            self.replay()
        elif self._loading and not self._reduced_motion:
            self._ensure_timer()

    def set_logo_width(self, width: int):
        w = max(24, int(width))
        h = max(20, int(round(w * (VIEWBOX[3] / VIEWBOX[2]))))
        self.setFixedSize(QSize(w, h))

    def set_theme(self, theme: str):
        self._theme = theme if theme in LOGO_PALETTES else "Dark"
        self.update()

    def set_reduced_motion(self, enabled: bool):
        self._reduced_motion = bool(enabled)
        if self._reduced_motion:
            if self._mode == "intro":
                self._mode = "ready"
                self.introFinished.emit()
            self._dot_offset = QPointF(0.0, 0.0)
            self._ripples.clear()
            self._timer.stop()
        else:
            self._ensure_timer()
        self.update()

    @property
    def loading(self) -> bool:
        return self._loading

    def set_loading(self, enabled: bool):
        enabled = bool(enabled)
        if enabled == self._loading:
            return
        self._loading = enabled
        if enabled:
            self._load_start = time.monotonic()
            if not self._reduced_motion:
                self._ensure_timer()
        self.update()

    def replay(self):
        """Play the full vector draw + drop + wordmark intro animation."""
        if self._reduced_motion:
            self._mode = "ready"
            self.update()
            self.introFinished.emit()
            return
        self._mode = "intro"
        self._intro_start = time.monotonic()
        self._ensure_timer()
        self.update()

    def pulse(self):
        """Trigger a concentric ripple + dot pop centered on the 'i' dot."""
        self._burst(*DOT_CENTER)

    def _burst(self, x: float, y: float):
        if self._reduced_motion:
            return
        now = time.monotonic()
        self._dot_burst_start = now
        self._ripples.append((x, y, now))
        self._ensure_timer()
        self.update()

    def _needs_timer(self) -> bool:
        if self._reduced_motion:
            return False
        now = time.monotonic()
        if self._mode == "intro" or self._loading or self._hover:
            return True
        if now - self._dot_burst_start < 0.55:
            return True
        if any(now - r[2] < 1.0 for r in self._ripples):
            return True
        if abs(self._dot_offset.x() - self._dot_target.x()) > 0.08 or abs(self._dot_offset.y() - self._dot_target.y()) > 0.08:
            return True
        return False

    def _ensure_timer(self):
        if self._needs_timer() and not self._timer.isActive():
            self._timer.start()

    def _tick(self):
        now = time.monotonic()
        # Smooth dot tracking interpolation
        self._dot_offset = QPointF(
            self._dot_offset.x() + (self._dot_target.x() - self._dot_offset.x()) * 0.22,
            self._dot_offset.y() + (self._dot_target.y() - self._dot_offset.y()) * 0.22,
        )
        self._ripples = [r for r in self._ripples if now - r[2] < 1.0]
        if self._mode == "intro" and (now - self._intro_start) >= 2.25:
            self._mode = "ready"
            self.introFinished.emit()
        self.update()
        if not self._needs_timer():
            self._timer.stop()

    def _show_wordmark(self) -> bool:
        if self._wordmark == "hide":
            return False
        if self._wordmark == "show":
            return True
        return self.width() >= 100

    def _to_svg_coords(self, pos: QPointF) -> tuple[float, float]:
        w = max(1.0, float(self.width()))
        h = max(1.0, float(self.height()))
        return (
            VIEWBOX[0] + (pos.x() / w) * VIEWBOX[2],
            VIEWBOX[1] + (pos.y() / h) * VIEWBOX[3],
        )

    def enterEvent(self, event):
        self._hover = True
        self._hover_start = time.monotonic()
        if not self._reduced_motion:
            self._ensure_timer()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self._dot_target = QPointF(0.0, 0.0)
        if not self._reduced_motion:
            self._ensure_timer()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        if self._track and not self._reduced_motion:
            pos = event.position()
            cx, cy = self.width() / 2.0, self.height() / 2.0
            dx, dy = pos.x() - cx, pos.y() - cy
            dist = math.hypot(dx, dy) or 1.0
            k = min(1.0, dist / max(40.0, self.width() * 0.6))
            amp = 9.0 if self._hover else 6.0
            self._dot_target = QPointF((dx / dist) * amp * k, (dy / dist) * amp * k)
            self._ensure_timer()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            sx, sy = self._to_svg_coords(event.position())
            self._burst(sx, sy)
            self.activated.emit(sx, sy)
        super().mousePressEvent(event)

    def paintEvent(self, event):
        pal = LOGO_PALETTES.get(self._theme, LOGO_PALETTES["Dark"])
        main_color = QColor(pal["color"])
        accent_color = QColor(pal["accent"])
        sheen_color = QColor(pal["sheen"])
        now = time.monotonic()

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # Map viewBox (320, 305, 640, 500) cleanly with slight padding for glow/ripples
        pad = 0.04
        avail_w = self.width() * (1.0 - 2 * pad)
        avail_h = self.height() * (1.0 - 2 * pad)
        scale = min(avail_w / VIEWBOX[2], avail_h / VIEWBOX[3])
        ox = (self.width() - VIEWBOX[2] * scale) / 2.0
        oy = (self.height() - VIEWBOX[3] * scale) / 2.0
        p.translate(ox, oy)
        p.scale(scale, scale)
        p.translate(-VIEWBOX[0], -VIEWBOX[1])

        intro_t = (now - self._intro_start) if self._mode == "intro" else 10.0

        # 1. Body path (stroke draw + fill fade-in during intro)
        if self._mode == "intro":
            draw_k = _clamp(intro_t / 0.90)
            # cubic ease-in-out
            draw_e = 2 * draw_k * draw_k if draw_k < 0.5 else 1 - pow(-2 * draw_k + 2, 2) / 2
            fill_k = _clamp((intro_t - 0.75) / 0.50)
        else:
            draw_e = 1.0
            fill_k = 1.0

        # Subtle soft glow shadow behind body in Dark/Brand modes
        if pal["shadow_alpha"] > 0 and fill_k > 0.15:
            sh = QColor(pal["shadow"])
            sh.setAlpha(int(pal["shadow_alpha"] * 0.35 * fill_k))
            p.save()
            p.setPen(QPen(sh, 10.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap, Qt.PenJoinStyle.MiterJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(_BODY_PATH)
            p.restore()

        if fill_k > 0.0:
            fill_c = QColor(main_color)
            fill_c.setAlpha(int(255 * fill_k))
            p.setBrush(QBrush(fill_c))
            p.setPen(QPen(fill_c, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap, Qt.PenJoinStyle.MiterJoin))
            p.drawPath(_BODY_PATH)

        if self._mode == "intro" and draw_e < 1.0:
            # Progressive vector outline trace
            total_len = _BODY_PATH.length()
            stroke_pen = QPen(main_color, 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap, Qt.PenJoinStyle.MiterJoin)
            if total_len > 0:
                dash = max(0.01, (total_len * draw_e) / 5.0)
                gap = (total_len / 5.0) + 10.0
                stroke_pen.setDashPattern([dash, gap])
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(stroke_pen)
            p.drawPath(_BODY_PATH)

        # Hover sheen sweep clipped inside body
        if self._mode == "ready" and self._hover and not self._reduced_motion:
            sweep_t = (now - self._hover_start) / 0.90
            if 0.0 <= sweep_t <= 1.0:
                p.save()
                p.setClipPath(_BODY_PATH)
                sx = 220.0 + sweep_t * 820.0
                grad = QLinearGradient(sx, 300.0, sx + 140.0, 340.0)
                c0 = QColor(sheen_color)
                c0.setAlpha(0)
                c1 = QColor(sheen_color)
                c1.setAlpha(140)
                grad.setColorAt(0.0, c0)
                grad.setColorAt(0.5, c1)
                grad.setColorAt(1.0, c0)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(grad))
                p.drawRect(QRectF(sx - 40.0, 280.0, 220.0, 560.0))
                p.restore()

        # 2. The iconic "i" dot + pulsing glow
        dot_x, dot_y, dot_w, dot_h = DOT_RECT
        dot_alpha = 1.0
        drop_y = 0.0
        if self._mode == "intro":
            if intro_t < 0.80:
                dot_alpha = 0.0
            else:
                drop_y, dot_alpha = _drop_y_offset((intro_t - 0.80) / 0.85)

        dot_scale = 1.0
        burst_age = now - self._dot_burst_start
        if 0.0 <= burst_age < 0.45 and not self._reduced_motion:
            if burst_age < 0.16:
                dot_scale = 1.0 + 0.45 * (burst_age / 0.16)
            else:
                dot_scale = 1.45 - 0.45 * ((burst_age - 0.16) / 0.29)

        if dot_alpha > 0.0:
            p.save()
            p.translate(self._dot_offset.x(), self._dot_offset.y() + drop_y)

            # Pulsing blue glow during loading or hover
            glow_strength = 0.0
            if not self._reduced_motion and (self._loading or (self._mode == "ready" and self._hover)):
                period = 1.0 if self._loading else 1.2
                phase = ((now - self._load_start) % period) / period
                glow_strength = 0.5 - 0.5 * math.cos(phase * 2.0 * math.pi)

            if glow_strength > 0.01:
                cx_d, cy_d = DOT_CENTER
                radius = 58.0 + 26.0 * glow_strength
                rg = QRadialGradient(cx_d, cy_d, radius)
                gc = QColor(accent_color)
                gc.setAlpha(int(215 * glow_strength * dot_alpha))
                gc_out = QColor(accent_color)
                gc_out.setAlpha(0)
                rg.setColorAt(0.0, gc)
                rg.setColorAt(0.55, QColor(gc.red(), gc.green(), gc.blue(), int(110 * glow_strength * dot_alpha)))
                rg.setColorAt(1.0, gc_out)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(rg))
                p.drawEllipse(QPointF(cx_d, cy_d), radius, radius)

            if dot_scale != 1.0:
                p.translate(DOT_CENTER[0], DOT_CENTER[1])
                p.scale(dot_scale, dot_scale)
                p.translate(-DOT_CENTER[0], -DOT_CENTER[1])

            dc = _lerp_color(main_color, accent_color, 0.35 * glow_strength)
            dc.setAlpha(int(255 * dot_alpha))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(dc))
            p.drawRect(QRectF(dot_x, dot_y, dot_w, dot_h))
            p.restore()

        # 3. Diagonal "ACES INTELLIGENCE" monoline vector wordmark
        if self._show_wordmark():
            p.save()
            p.translate(ORIGIN[0], ORIGIN[1])
            p.rotate(-45.0)
            p.scale(_LETTER_SCALE, _LETTER_SCALE * YSCALE)

            for idx, (lx, _d, lpath) in enumerate(_LETTERS):
                alpha = 1.0
                dx_in = 0.0
                dy_wave = 0.0
                lcolor = QColor(main_color)

                if self._mode == "intro":
                    start = 1.15 + idx * 0.045
                    k = _clamp((intro_t - start) / 0.45)
                    ease = 1.0 - (1.0 - k) ** 3
                    alpha = ease
                    dx_in = -14.0 * (1.0 - ease)
                elif not self._reduced_motion:
                    if self._loading:
                        # Continuous traveling wave along the diagonal wordmark
                        phase = ((now - self._load_start - idx * 0.07) % 1.4) / 1.4
                        if phase < 0.0:
                            phase += 1.4
                        # Peak around 0.35 of cycle
                        wave = math.exp(-((phase - 0.32) / 0.16) ** 2)
                        dy_wave = -3.8 * wave
                        lcolor = _lerp_color(main_color, accent_color, wave)
                    elif self._hover:
                        age = now - self._hover_start - idx * 0.035
                        if 0.0 <= age <= 0.70:
                            wave = math.sin((age / 0.70) * math.pi)
                            dy_wave = -3.2 * wave
                            lcolor = _lerp_color(main_color, accent_color, wave)

                if alpha <= 0.01:
                    continue
                lcolor.setAlpha(int(255 * alpha))
                p.save()
                p.translate(lx + dx_in, -GH + dy_wave)
                pen = QPen(lcolor, 2.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap, Qt.PenJoinStyle.MiterJoin)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(lpath)
                p.restore()
            p.restore()

        # 4. Click ripple rings
        if self._ripples and not self._reduced_motion:
            for rx, ry, started in self._ripples:
                for ring_idx in (0, 1):
                    age = now - started - ring_idx * 0.13
                    if 0.0 <= age <= 0.80:
                        k = age / 0.80
                        ease = 1.0 - (1.0 - k) ** 3
                        radius = 12.0 + 185.0 * ease
                        rc = QColor(accent_color)
                        rc.setAlpha(int(220 * (1.0 - k)))
                        p.setPen(QPen(rc, 4.0))
                        p.setBrush(Qt.BrushStyle.NoBrush)
                        p.drawEllipse(QPointF(rx, ry), radius, radius)

        p.end()


class AcesLoadingBadge(QWidget):
    """Compact inline loading indicator using the animated Aces Intelligence logo."""

    def __init__(self, text: str = "Loading…", theme: str = "Dark", parent=None):
        super().__init__(parent)
        self.setObjectName("acesLoadingBadge")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 3, 10, 3)
        layout.setSpacing(8)
        self.logo = AcesLogoWidget(size=28, theme=theme, wordmark="hide", loading=True, track=False)
        self.label = QLabel(text)
        self.label.setObjectName("muted")
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.logo)
        layout.addWidget(self.label)
        self.hide()

    def start(self, text: str = "Loading…"):
        self.label.setText(text)
        self.logo.set_loading(True)
        self.show()

    def stop(self):
        self.logo.set_loading(False)
        self.hide()

    def set_theme(self, theme: str):
        self.logo.set_theme(theme)

    def set_reduced_motion(self, enabled: bool):
        self.logo.set_reduced_motion(enabled)


class AcesSplashScreen(QWidget):
    """Branded startup splash screen featuring the animated Aces Intelligence logo."""

    finished = Signal()

    def __init__(self, reduced_motion: bool = False, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.SplashScreen
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(540, 380)
        self._done = False
        self._reduced_motion = reduced_motion

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)

        card = QWidget(self)
        card.setObjectName("splashCard")
        card.setStyleSheet(
            "QWidget#splashCard {"
            "  background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #081228, stop:0.55 #0D1B3A, stop:1 #09142B);"
            "  border: 1px solid #2F7BFF;"
            "  border-radius: 20px;"
            "}"
            "QLabel { background: transparent; color: #EDF3FF; }"
        )
        layout = QVBoxLayout(card)
        layout.setContentsMargins(32, 28, 32, 24)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.logo = AcesLogoWidget(
            size=220,
            theme="Dark",
            wordmark="show",
            animate="intro",
            loading=False,
            track=True,
            reduced_motion=reduced_motion,
        )
        self.logo.introFinished.connect(lambda: self.logo.set_loading(True))
        layout.addWidget(self.logo, alignment=Qt.AlignmentFlag.AlignHCenter)

        title = QLabel("ACES Ally")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setFont(QFont("Segoe UI", 22, QFont.Weight.Bold))
        title.setStyleSheet("color: #FFFFFF; letter-spacing: 1px;")
        layout.addWidget(title)

        subtitle = QLabel("ACES INTELLIGENCE · INTERVIEW & PARTNERSHIP COPILOT")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("color: #7DB0FF; font-size: 10.5px; font-weight: 700; letter-spacing: 0.9px;")
        layout.addWidget(subtitle)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(18)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(5)
        self.progress.setStyleSheet(
            "QProgressBar { background: #142344; border: 0; border-radius: 2px; }"
            "QProgressBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0A3594, stop:1 #2F7BFF); border-radius: 2px; }"
        )
        layout.addWidget(self.progress)

        self.status_label = QLabel("Initializing ACES Ally…")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setStyleSheet("color: #9FB4D6; font-size: 12px;")
        layout.addWidget(self.status_label)

        root.addWidget(card)
        self._center_on_screen()

    def _center_on_screen(self):
        screen = QApplication.primaryScreen()
        if screen:
            geo = screen.availableGeometry()
            self.move(
                geo.left() + (geo.width() - self.width()) // 2,
                geo.top() + (geo.height() - self.height()) // 2,
            )

    def set_progress(self, value: int, message: str):
        self.progress.setValue(max(0, min(100, int(value))))
        self.status_label.setText(message)

    def complete(self):
        if self._done:
            return
        self._done = True
        self.logo.set_loading(False)
        self.close()
        self.finished.emit()

    def mousePressEvent(self, event):
        # Allow clicking the splash screen to jump straight into the workspace.
        self.complete()
        super().mousePressEvent(event)
