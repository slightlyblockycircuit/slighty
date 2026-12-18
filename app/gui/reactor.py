"""gui/reactor.py — Slighty V0.2 Neural Prism Orb renderer.

An original, lightweight, anti-aliased QPainter neural orb designed for Slighty:
- Ambient outer glow & subtle frosted glass shell
- Dual counter-orbiting tilted plasma aurora ellipses
- Breathing luminous core modulated smoothly by live audio RMS
- Zero heavy per-frame matrix projections or background projector discs
"""
from __future__ import annotations

import math

from PyQt6.QtCore import QLineF, QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPen,
    QRadialGradient,
)

_DISPLAY = [
    "Segoe UI Variable Text",
    "Segoe UI",
    "Inter",
    "SF Pro Text",
    "Helvetica Neue",
    "Noto Sans",
    "DejaVu Sans",
]


def _with_alpha(col: QColor, a: float) -> QColor:
    c = QColor(col)
    c.setAlphaF(max(0.0, min(1.0, float(a))))
    return c


class Reactor3D:
    """Slighty Neural Prism Orb state + QPainter renderer."""

    TOP = 1.05
    BOTTOM = 1.35

    def __init__(self) -> None:
        self.spin = 0.0
        self._pulse = 0.0

    def step(self, dt: float, speaking: bool = False, thinking: bool = False, muted: bool = False) -> None:
        dt = max(0.0, min(0.1, float(dt)))
        rate = 0.08 if muted else (2.1 if speaking else (1.55 if thinking else 0.72))
        self.spin = (self.spin + dt * rate) % (2.0 * math.pi * 100.0)
        self._pulse = (self._pulse + dt * (3.2 if speaking else (2.0 if thinking else 1.1))) % (2.0 * math.pi)

    def paint(
        self,
        p: QPainter,
        cx: float,
        cy: float,
        r: float,
        main: QColor,
        acc: QColor,
        white: QColor,
        amp: float,
        live: bool,
        name: str = "",
        platform: bool = True,
    ) -> None:
        spin = self.spin
        amp = max(0.0, min(1.0, float(amp)))
        breath = 0.5 + 0.5 * math.sin(self._pulse)

        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 1. Soft atmospheric prism aura
        aura_r = r * (1.28 + 0.16 * amp + 0.04 * breath)
        aura = QRadialGradient(QPointF(cx, cy), aura_r)
        aura.setColorAt(0.0, _with_alpha(main, 0.34 + 0.30 * amp))
        aura.setColorAt(0.50, _with_alpha(acc, 0.16 + 0.18 * amp))
        aura.setColorAt(1.0, _with_alpha(main, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(aura))
        p.drawEllipse(QPointF(cx, cy), aura_r, aura_r)

        # 2. Orbiting tilted plasma ribbons (original Slighty prism geometry)
        orbits = (
            (r * 0.94, r * 0.42, math.degrees(spin * 0.55) % 360.0, main, 0.72, 1.7),
            (r * 0.90, r * 0.46, (-math.degrees(spin * 0.42) + 60.0) % 360.0, acc, 0.65, 1.4),
        )
        for rx_len, ry_len, angle, col, alpha, width in orbits:
            p.save()
            p.translate(cx, cy)
            p.rotate(angle)
            grad = QLinearGradient(-rx_len, 0, rx_len, 0)
            grad.setColorAt(0.0, _with_alpha(col, alpha * 0.25))
            grad.setColorAt(0.5, _with_alpha(white, alpha))
            grad.setColorAt(1.0, _with_alpha(col, alpha * 0.95))
            pen = QPen(QBrush(grad), max(1.1, width + amp * 1.1))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(0.0, 0.0), rx_len, ry_len)
            # Orbiting photon tracer dot
            tx = rx_len * math.cos(spin * (1.2 if col == main else -0.95))
            ty = ry_len * math.sin(spin * (1.2 if col == main else -0.95))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(_with_alpha(white, 0.92)))
            p.drawEllipse(QPointF(tx, ty), max(1.6, r * 0.055), max(1.6, r * 0.055))
            p.restore()

        # 3. Outer subtle glass ring & voice constellation ticks (active when speaking/listening)
        shell_r = r * 0.72
        p.setPen(QPen(_with_alpha(main, 0.38 + 0.30 * amp), 1.1))
        p.setBrush(QBrush(QColor(13, 17, 28, 195)))
        p.drawEllipse(QPointF(cx, cy), shell_r, shell_r)

        if live or amp > 0.03:
            n_bars = 20
            bar_pen = QPen(_with_alpha(acc, 0.55 + 0.40 * amp), max(1.3, r * 0.04))
            bar_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(bar_pen)
            lines = []
            for i in range(n_bars):
                a = spin * 0.35 + i * (2.0 * math.pi / n_bars)
                wob = 0.45 + 0.55 * math.sin(spin * 3.0 + i * 1.15)
                b0 = shell_r * 1.08
                b1 = b0 + r * (0.04 + 0.20 * amp * wob)
                ca, sa = math.cos(a), math.sin(a)
                lines.append(QLineF(cx + ca * b0, cy + sa * b0, cx + ca * b1, cy + sa * b1))
            p.drawLines(lines)

        # 4. Frosted Volumetric Prism Core
        core_r = r * (0.48 + 0.07 * amp + 0.02 * breath)
        core = QRadialGradient(QPointF(cx - core_r * 0.28, cy - core_r * 0.28), core_r * 1.55)
        core.setColorAt(0.0, _with_alpha(white, 0.96))
        core.setColorAt(0.40, _with_alpha(main, 0.90))
        core.setColorAt(0.82, _with_alpha(acc, 0.78))
        core.setColorAt(1.0, _with_alpha(main, 0.15))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(core))
        p.drawEllipse(QPointF(cx, cy), core_r, core_r)

        # Top glass specular crescent
        spec_r = core_r * 0.52
        spec = QRadialGradient(QPointF(cx - core_r * 0.22, cy - core_r * 0.24), spec_r)
        spec.setColorAt(0.0, QColor(255, 255, 255, 160))
        spec.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setBrush(QBrush(spec))
        p.drawEllipse(QPointF(cx - core_r * 0.16, cy - core_r * 0.18), spec_r, spec_r * 0.72)

        if name and platform:
            f = QFont()
            f.setFamilies(_DISPLAY)
            f.setPixelSize(max(10, int(r * 0.24)))
            f.setWeight(QFont.Weight.DemiBold)
            f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2.0)
            p.setFont(f)
            p.setPen(QPen(_with_alpha(white, 0.9)))
            p.drawText(
                QRectF(cx - r * 1.8, cy + r * 0.96, r * 3.6, r * 0.42),
                Qt.AlignmentFlag.AlignCenter,
                name.upper(),
            )

        p.restore()
