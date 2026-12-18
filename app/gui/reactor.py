"""gui/reactor.py — Slighty V0.2 Fluid Dynamic 3D Reactor Core renderer.

Written cleanly from scratch with smooth spring-damper physics, multi-axis 3D
perspective-projected gyroscope plasma rings, depth-sorted front/back passes,
organic standing-wave harmonic modulation, and a volumetric suspended core.
Zero numpy array allocations per frame.
"""
from __future__ import annotations

import math

from PyQt6.QtCore import QLineF, QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QPainter,
    QPainterPath,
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

# Precomputed unit circle samples for zero-allocation 3D ring projection
_SEGMENTS = 56
_UNIT_RING = tuple(
    (math.cos(2.0 * math.pi * i / _SEGMENTS), math.sin(2.0 * math.pi * i / _SEGMENTS))
    for i in range(_SEGMENTS)
)
_CAM_DIST = 4.0


def _alpha(col: QColor, frac: float) -> QColor:
    c = QColor(col)
    c.setAlphaF(max(0.0, min(1.0, float(frac))))
    return c


def _proj_ring(
    cx: float,
    cy: float,
    r: float,
    radius_scale: float,
    tilt_x: float,
    tilt_y: float,
    spin_z: float,
    wave_amp: float = 0.0,
    wave_phase: float = 0.0,
    wave_freq: int = 4,
) -> list[tuple[float, float, float]]:
    """Project a tilted, optionally wave-modulated 3D circle into (sx, sy, z_depth)."""
    cx_t, sx_t = math.cos(tilt_x), math.sin(tilt_x)
    cy_t, sy_t = math.cos(tilt_y), math.sin(tilt_y)
    cz_t, sz_t = math.cos(spin_z), math.sin(spin_z)

    pts: list[tuple[float, float, float]] = []
    for i, (ux, uy) in enumerate(_UNIT_RING):
        rr = radius_scale
        if wave_amp > 0.0:
            ang = 2.0 * math.pi * i / _SEGMENTS
            rr += wave_amp * math.sin(wave_freq * ang - wave_phase)
        x0 = ux * rr
        y0 = 0.0
        z0 = uy * rr

        # Rotate around Z (precession), then X (pitch), then Y (yaw)
        x1 = x0 * cz_t - y0 * sz_t
        y1 = x0 * sz_t + y0 * cz_t
        z1 = z0

        y2 = y1 * cx_t - z1 * sx_t
        z2 = y1 * sx_t + z1 * cx_t
        x2 = x1

        x3 = x2 * cy_t + z2 * sy_t
        z3 = -x2 * sy_t + z2 * cy_t
        y3 = y2

        persp = _CAM_DIST / max(1.4, _CAM_DIST - z3)
        sx = cx + x3 * r * persp
        sy = cy - y3 * r * persp
        pts.append((sx, sy, z3))
    return pts


def _draw_depth_ring(
    p: QPainter,
    pts: list[tuple[float, float, float]],
    col: QColor,
    base_width: float,
    want_front: bool,
    alpha_front: float,
    alpha_back: float,
    gap_mod: int = 0,
) -> None:
    """Draw either the rear (behind core) or front (in front of core) arcs of a projected 3D ring."""
    n = len(pts)
    buckets: tuple[list[QLineF], list[QLineF], list[QLineF]] = ([], [], [])
    for i in range(n):
        if gap_mod and (i % gap_mod) == 0:
            continue
        x0, y0, z0 = pts[i]
        x1, y1, z1 = pts[(i + 1) % n]
        zm = 0.5 * (z0 + z1)
        is_front = zm >= 0.0
        if is_front != want_front:
            continue
        if want_front:
            depth = min(1.0, max(0.0, zm / 1.1))
            lvl = 2 if depth > 0.6 else (1 if depth > 0.25 else 0)
        else:
            depth = min(1.0, max(0.0, 1.0 + zm))
            lvl = 1 if depth > 0.55 else 0
        buckets[lvl].append(QLineF(x0, y0, x1, y1))

    scales = (0.48, 0.74, 1.0) if want_front else (0.45, 0.75, 1.0)
    top_a = alpha_front if want_front else alpha_back
    for k, lines in enumerate(buckets):
        if not lines:
            continue
        pen = QPen(_alpha(col, top_a * scales[k]), base_width * (0.85 + 0.15 * k if want_front else 0.85))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLines(lines)


class Reactor3D:
    """Fluid Dynamic 3D Reactor Core with spring-damper motion & harmonic plasma rings."""

    TOP = 1.05
    BOTTOM = 1.60

    def __init__(self) -> None:
        self.spin = 0.0
        self._omega = 0.75
        self._amp_smooth = 0.0
        self._tilt_phase = 0.0
        self._wave_phase = 0.0
        self._breath_phase = 0.0

    def step(
        self,
        dt: float,
        speaking: bool = False,
        thinking: bool = False,
        muted: bool = False,
    ) -> None:
        dt = max(0.0, min(0.08, float(dt)))
        if dt <= 0.0:
            return
        target_omega = 0.12 if muted else (2.45 if speaking else (1.75 if thinking else 0.78))
        # Smooth spring-like angular momentum
        blend_k = 1.0 - math.exp(-5.5 * dt)
        self._omega += (target_omega - self._omega) * blend_k
        self.spin = (self.spin + dt * self._omega) % (2.0 * math.pi * 100.0)
        self._tilt_phase = (self._tilt_phase + dt * (0.65 + 0.45 * self._omega)) % (2.0 * math.pi * 100.0)
        self._wave_phase = (self._wave_phase + dt * (4.2 if speaking else (2.8 if thinking else 1.5))) % (2.0 * math.pi * 100.0)
        self._breath_phase = (self._breath_phase + dt * (2.6 if speaking else 1.35)) % (2.0 * math.pi)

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
        amp = max(0.0, min(1.0, float(amp)))
        self._amp_smooth += (amp - self._amp_smooth) * 0.35
        a_sm = self._amp_smooth
        breath = 0.5 + 0.5 * math.sin(self._breath_phase)
        spin = self.spin
        tp = self._tilt_phase
        wp = self._wave_phase

        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Shift slightly upward if rendered with expanded nameplate
        core_cy = cy - r * 0.10 if (name and platform) else cy

        # 1. Outer ambient energy field
        aura_r = r * (1.28 + 0.20 * a_sm + 0.04 * breath)
        aura = QRadialGradient(QPointF(cx, core_cy), aura_r)
        aura.setColorAt(0.0, _alpha(main, 0.36 + 0.32 * a_sm))
        aura.setColorAt(0.48, _alpha(acc, 0.18 + 0.20 * a_sm))
        aura.setColorAt(1.0, _alpha(main, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(aura))
        p.drawEllipse(QPointF(cx, core_cy), aura_r, aura_r)

        # Subtle floating kinetic base ring when in expanded panel header
        if platform:
            p.save()
            p.translate(cx, core_cy + r * 0.92)
            p.scale(1.0, 0.28)
            base_g = QRadialGradient(0.0, 0.0, r * 1.15)
            base_g.setColorAt(0.0, _alpha(main, 0.26 + 0.20 * a_sm))
            base_g.setColorAt(0.7, _alpha(acc, 0.10))
            base_g.setColorAt(1.0, _alpha(main, 0.0))
            p.setBrush(QBrush(base_g))
            p.drawEllipse(QPointF(0.0, 0.0), r * 1.15, r * 1.15)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(_alpha(main, 0.42), 1.2))
            p.drawEllipse(QPointF(0.0, 0.0), r * 0.92, r * 0.92)
            p.restore()

        # 2. Project 3 dynamic 3D gyroscope rings with fluid harmonic wave & precession
        ring_specs = (
            # Outer plasma harmonic ring
            (
                0.98 + 0.06 * a_sm,
                0.56 + 0.22 * math.sin(tp * 0.65),
                spin * 0.55,
                0.34 * math.cos(tp * 0.48),
                0.045 * a_sm if live else 0.012,
                5,
                main,
                max(1.4, r * 0.052),
                0.92,
                0.28,
                0,
            ),
            # Mid kinetic gyroscope ring (counter-precessing, crisp dash segments)
            (
                0.83 + 0.04 * a_sm,
                -0.68 + 0.20 * math.cos(tp * 0.72),
                -spin * 0.85,
                -0.42 * math.sin(tp * 0.52),
                0.028 * a_sm if live else 0.0,
                3,
                acc,
                max(1.2, r * 0.042),
                0.88,
                0.24,
                7,
            ),
            # Inner fast flux ring close around core
            (
                0.68,
                0.32 + 0.28 * math.sin(tp * 1.05 + 1.1),
                spin * 1.25,
                0.65 * math.sin(tp * 0.6),
                0.018 * a_sm if live else 0.0,
                4,
                white,
                max(1.0, r * 0.032),
                0.78,
                0.18,
                0,
            ),
        )

        projected = [
            (
                _proj_ring(
                    cx,
                    core_cy,
                    r,
                    rad,
                    tx,
                    ty,
                    sz,
                    wave_amp=wa,
                    wave_phase=wp,
                    wave_freq=wf,
                ),
                col,
                bw,
                af,
                ab,
                gm,
            )
            for rad, tx, ty, sz, wa, wf, col, bw, af, ab, gm in ring_specs
        ]

        # Back pass: draw segments behind the sphere
        for pts, col, bw, af, ab, gm in projected:
            _draw_depth_ring(p, pts, col, bw, False, af, ab, gm)

        # 3. Radial fluid spectrum wave behind/around sphere when voice is active
        if live or a_sm > 0.03:
            n_rays = 28
            ray_pen = QPen(_alpha(acc, 0.45 + 0.45 * a_sm), max(1.2, r * 0.035))
            ray_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(ray_pen)
            rays = []
            for i in range(n_rays):
                ang = spin * 0.4 + i * (2.0 * math.pi / n_rays)
                harm = 0.5 + 0.5 * math.sin(wp * 1.4 + i * 0.9) * math.cos(wp * 0.7 - i * 0.4)
                r0 = r * 0.52
                r1 = r0 + r * (0.04 + 0.24 * a_sm * harm)
                ca, sa = math.cos(ang), math.sin(ang)
                rays.append(QLineF(cx + ca * r0, core_cy + sa * r0, cx + ca * r1, core_cy + sa * r1))
            p.drawLines(rays)

        # 4. Suspended 3D Reactor Core Sphere
        core_r = r * (0.43 + 0.06 * a_sm + 0.018 * breath)
        # Soft inner rim shell
        shell = QRadialGradient(QPointF(cx, core_cy), core_r * 1.15)
        shell.setColorAt(0.0, _alpha(main, 0.15))
        shell.setColorAt(0.75, _alpha(main, 0.45 + 0.25 * a_sm))
        shell.setColorAt(1.0, _alpha(main, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(shell))
        p.drawEllipse(QPointF(cx, core_cy), core_r * 1.15, core_r * 1.15)

        # Main volumetric sphere gradient
        sphere = QRadialGradient(
            QPointF(cx - core_r * 0.28, core_cy - core_r * 0.30), core_r * 1.60
        )
        sphere.setColorAt(0.0, _alpha(white, 0.98))
        sphere.setColorAt(0.32, _alpha(main, 0.94))
        sphere.setColorAt(0.76, _alpha(acc, 0.80))
        sphere.setColorAt(1.0, _alpha(main.darker(160), 0.85))
        p.setBrush(QBrush(sphere))
        p.drawEllipse(QPointF(cx, core_cy), core_r, core_r)

        # Hot plasma heartbeat core
        hot_r = core_r * (0.58 + 0.18 * a_sm)
        hot = QRadialGradient(QPointF(cx, core_cy), hot_r)
        hot.setColorAt(0.0, _alpha(white, 0.95))
        hot.setColorAt(0.55, _alpha(acc if live else main, 0.55 + 0.30 * a_sm))
        hot.setColorAt(1.0, _alpha(white, 0.0))
        p.setBrush(QBrush(hot))
        p.drawEllipse(QPointF(cx, core_cy), hot_r, hot_r)

        # Glass highlight arc inside sphere
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(_alpha(white, 0.38), max(1.0, r * 0.03)))
        p.drawArc(
            QRectF(cx - core_r * 0.72, core_cy - core_r * 0.72, core_r * 1.44, core_r * 1.44),
            115 * 16,
            62 * 16,
        )

        # 5. Front pass: luminous rings crossing in front of sphere + fast orbiting photons
        for idx_ring, (pts, col, bw, af, ab, gm) in enumerate(projected):
            _draw_depth_ring(p, pts, col, bw, True, af, ab, gm)
            if idx_ring < 2:
                # 2 fast glowing plasma tracer beads along each primary ring
                for offset in (0, _SEGMENTS // 2):
                    node_i = (int((spin * 11.0 * (1 if idx_ring == 0 else -1.4)) % _SEGMENTS) + offset) % _SEGMENTS
                    px, py, pz = pts[node_i]
                    if pz >= -0.25:
                        p.setPen(Qt.PenStyle.NoPen)
                        p.setBrush(QBrush(_alpha(white, 0.95 if pz > 0 else 0.45)))
                        dot_r = max(1.5, r * (0.055 + 0.02 * a_sm))
                        p.drawEllipse(QPointF(px, py), dot_r, dot_r)

        if name and platform:
            f = QFont()
            f.setFamilies(_DISPLAY)
            f.setPixelSize(max(10, int(r * 0.24)))
            f.setWeight(QFont.Weight.DemiBold)
            f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2.0)
            p.setFont(f)
            p.setPen(QPen(_alpha(white, 0.92)))
            p.drawText(
                QRectF(cx - r * 1.8, cy + r * 0.98, r * 3.6, r * 0.40),
                Qt.AlignmentFlag.AlignCenter,
                name.upper(),
            )

        p.restore()
