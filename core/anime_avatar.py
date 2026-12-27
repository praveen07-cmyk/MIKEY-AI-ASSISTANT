"""
Animated anime female avatar for MIKEY's HUD centrepiece.

Combines the high-resolution transparent character portrait
(`config/mikey_avatar.png`) with 60 Hz QPainter motion, holographic rings,
state-reactive aura, natural blinking eyelids, and formant-driven lip-sync.
Implements the same `step()` / `glance()` / `paint()` interface as `HoloAvatar`.
"""
from __future__ import annotations

import math
import random
from pathlib import Path

from PyQt6.QtCore import QLineF, QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
    QRadialGradient,
)

from gui.style import with_alpha

_ASSET_PATH = Path(__file__).resolve().parent.parent / "config" / "mikey_avatar.png"

# Calibrated facial landmarks in normalized [0, 1] portrait coordinates
_EYE_L = (0.409, 0.398, 0.118, 0.068)   # cx, cy, w, h
_EYE_R = (0.591, 0.398, 0.118, 0.068)
_MOUTH = (0.500, 0.510, 0.074, 0.042)
_SKIN  = QColor(251, 232, 217)
_LASH  = QColor(48, 28, 26)


class AnimeAvatar:
    """2.5D animated anime avatar with blinking, breathing, and lip-sync."""

    SPAN = 2.15

    def __init__(self, asset_path: Path | str | None = None):
        self._path = Path(asset_path) if asset_path else _ASSET_PATH
        self._src: QPixmap | None = None
        if self._path.is_file():
            pm = QPixmap(str(self._path))
            if not pm.isNull():
                self._src = pm
        self._scaled_cache: QPixmap | None = None
        self._scaled_px = 0

        self._t = 0.0
        self._ring_phase = 0.0
        self._amp = 0.0
        self._speaking = False
        self._muted = False
        self._state = "INITIALISING"

        # Blinking state (0 = open, 1 = closed)
        self._blink = 0.0
        self._blink_timer = 2.4
        self._blink_prog = -1.0

        # Subtle gaze / head sway
        self._glance_dx = 0.0
        self._glance_dy = 0.0
        self._glance_hold = 0.0

        # Mouth articulation
        self._mouth_open = 0.0
        self._mouth_wide = 0.5

        # Floating cyber particles
        rng = random.Random(57)
        self._sparks = [
            (rng.uniform(-0.95, 0.95), rng.uniform(-0.95, 0.85),
             rng.uniform(3.0, 9.0), rng.uniform(0.3, 1.0), rng.uniform(0.0, 6.28))
            for _ in range(18)
        ]

    @property
    def available(self) -> bool:
        return self._src is not None

    def glance(self, dx: float, dy: float, hold: float = 1.1) -> None:
        self._glance_dx = max(-1.0, min(1.0, float(dx)))
        self._glance_dy = max(-1.0, min(1.0, float(dy)))
        self._glance_hold = max(0.2, float(hold))

    def step(
        self,
        dt: float,
        amp: float,
        speaking: bool = False,
        muted: bool = False,
        state: str = "LISTENING",
        v_open: float | None = None,
        v_wide: float = 0.0,
        v_level: float | None = None,
        v_seq=None,
        v_hop: float = 0.02,
    ) -> None:
        dt = max(0.0, min(0.10, float(dt)))
        self._t += dt
        self._speaking = bool(speaking)
        self._muted = bool(muted)
        self._state = str(state or "LISTENING").upper()

        # Ring speed varies by state smoothly via phase integration
        rate = 0.35
        if self._state in ("IDLE",):
            rate = 0.25
        elif self._state in ("LISTENING",):
            rate = 0.45
        elif self._state in ("THINKING", "PROCESSING"):
            rate = 1.45
        elif self._state in ("SUCCESS",):
            rate = 0.80
        elif self._state in ("ERROR",):
            rate = 1.80
        elif self._state in ("LOCKED",):
            rate = 0.08
        elif self._speaking:
            rate = 0.95
        elif self._muted or self._state == "SLEEPING":
            rate = 0.12
        self._ring_phase += dt * rate

        # Smooth audio level
        lv = max(0.0, min(1.0, float(amp)))
        if v_seq:
            lv = max(lv, max(float(f[0]) for f in v_seq))
        elif v_level is not None:
            lv = max(lv, float(v_level))
        self._amp += (lv - self._amp) * (1.0 - math.exp(-dt / 0.045))

        # Natural blink state machine
        if self._muted or self._state == "SLEEPING":
            self._blink += (0.95 - self._blink) * (1.0 - math.exp(-dt / 0.09))
        else:
            if self._blink_prog >= 0.0:
                self._blink_prog += dt / 0.15
                if self._blink_prog >= 1.0:
                    self._blink_prog = -1.0
                    self._blink = 0.0
                    self._blink_timer = random.uniform(2.5, 5.2)
                else:
                    # Triangle ease: close quickly, open softly
                    self._blink = math.sin(self._blink_prog * math.pi)
            else:
                self._blink_timer -= dt
                if self._blink_timer <= 0.0:
                    self._blink_prog = 0.0
                self._blink += (0.0 - self._blink) * (1.0 - math.exp(-dt / 0.05))

        if self._glance_hold > 0.0:
            self._glance_hold = max(0.0, self._glance_hold - dt)
        else:
            self._glance_dx *= math.exp(-dt / 0.4)
            self._glance_dy *= math.exp(-dt / 0.4)

        # Mouth target from visemes or fallback RMS level
        if self._speaking and not self._muted:
            if v_seq:
                tgt_open = max(float(f[1]) for f in v_seq)
                tgt_wide = sum(float(f[2]) for f in v_seq) / len(v_seq)
            elif v_open is not None:
                tgt_open = float(v_open)
                tgt_wide = float(v_wide)
            else:
                tgt_open = min(1.0, self._amp * 1.15)
                tgt_wide = 0.45 + 0.25 * math.sin(self._t * 9.0)
        else:
            tgt_open = 0.0
            tgt_wide = 0.5

        tau = 0.018 if tgt_open > self._mouth_open else 0.024
        k = 1.0 - math.exp(-dt / tau)
        self._mouth_open += (max(0.0, min(1.0, tgt_open)) - self._mouth_open) * k
        self._mouth_wide += (max(0.0, min(1.0, tgt_wide)) - self._mouth_wide) * k

    def _get_scaled(self, px: int) -> QPixmap | None:
        if self._src is None:
            return None
        q = max(64, (px // 16) * 16)
        if self._scaled_cache is None or self._scaled_px != q:
            self._scaled_cache = self._src.scaled(
                q, q, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._scaled_px = q
        return self._scaled_cache

    def paint(
        self,
        p: QPainter,
        cx: float,
        cy: float,
        r: float,
        main_col: QColor,
        acc_col: QColor,
        bg_col: QColor,
    ) -> None:
        if not p.isActive():
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        size = max(140.0, r * 2.15)
        amp = self._amp

        # ── 1. Holographic backdrop aura + rotating rings ────────────────────
        aura_r = size * (0.56 + 0.06 * amp)
        aura = QRadialGradient(cx, cy - size * 0.06, aura_r)
        aura.setColorAt(0.00, with_alpha(main_col, 0.28 + 0.22 * amp))
        aura.setColorAt(0.45, with_alpha(acc_col, 0.14 + 0.12 * amp))
        aura.setColorAt(1.00, with_alpha(main_col, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(aura))
        p.drawEllipse(QPointF(cx, cy - size * 0.06), aura_r, aura_r)

        ring_cy = cy - size * 0.07
        ring_specs = (
            (size * 0.45, 95,  3, +1.0, main_col, 0.55 + 0.30 * amp, 2.2),
            (size * 0.39, 120, 2, -1.4, acc_col,  0.40 + 0.30 * amp, 1.5),
            (size * 0.33, 60,  4, +2.0, main_col, 0.28 + 0.20 * amp, 1.1),
        )
        p.setBrush(Qt.BrushStyle.NoBrush)
        for rr, span, count, spd, col, alpha, wid in ring_specs:
            p.setPen(QPen(with_alpha(col, min(0.95, alpha)), wid))
            box = QRectF(cx - rr, ring_cy - rr, rr * 2, rr * 2)
            base = (self._ring_phase * 42.0 * spd) % 360.0
            for i in range(count):
                p.drawArc(box, int((base + i * (360.0 / count)) * 16), int(span * 16))

        # Thin dashed outer ring
        outer_r = size * 0.48
        p.setPen(QPen(with_alpha(main_col, 0.22), 1.0, Qt.PenStyle.DashLine))
        p.drawEllipse(QPointF(cx, ring_cy), outer_r, outer_r)

        # Floating cyber square particles
        p.setPen(Qt.PenStyle.NoPen)
        for sx, sy, ssz, sa, ph in self._sparks:
            px = cx + sx * size * 0.52
            py = ring_cy + sy * size * 0.48 + math.sin(self._t * 0.9 + ph) * 6.0
            pulse = 0.55 + 0.45 * math.sin(self._t * 1.6 + ph)
            col = acc_col if ph > 3.14 else main_col
            p.setBrush(QBrush(with_alpha(col, sa * 0.35 * pulse)))
            p.drawRect(QRectF(px - ssz / 2, py - ssz / 2, ssz, ssz))

        # ── 2. Character portrait transform (breathing + sway + pulse) ───────
        pm = self._get_scaled(int(size * 1.25))
        if pm is None:
            p.restore()
            return

        bob = math.sin(self._t * 1.9) * (size * 0.008)
        sway = math.sin(self._t * 1.05) * 1.2 + self._glance_dx * 2.2
        if self._state in ("THINKING", "PROCESSING"):
            sway += 3.2
        elif self._state == "LISTENING":
            sway -= 1.0
        scale = 1.0 + (0.014 * amp if self._speaking else 0.006 * math.sin(self._t * 1.9))

        p.save()
        p.translate(cx + self._glance_dx * 4.0, cy + size * 0.03 + bob)
        p.rotate(sway)
        p.scale(scale, scale)

        draw_w = size
        draw_h = size * (pm.height() / max(1, pm.width()))
        x0 = -draw_w / 2.0
        y0 = -draw_h / 2.0
        p.drawPixmap(QRectF(x0, y0, draw_w, draw_h), pm, QRectF(0, 0, pm.width(), pm.height()))

        # ── 3. Expressive eyes: shimmer + blinking eyelids ───────────────────
        for ex, ey, ew, eh in (_EYE_L, _EYE_R):
            ecx = x0 + ex * draw_w
            ecy = y0 + ey * draw_h
            ew_px = ew * draw_w
            eh_px = eh * draw_h

            # Subtle teal highlight shimmer when awake and active
            if self._blink < 0.25 and not self._muted:
                glow_a = (0.14 + 0.18 * amp) if self._speaking else 0.10
                ig = QRadialGradient(ecx, ecy + eh_px * 0.08, ew_px * 0.34)
                ig.setColorAt(0.0, with_alpha(QColor(80, 245, 240), glow_a))
                ig.setColorAt(1.0, with_alpha(QColor(80, 245, 240), 0.0))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(ig))
                p.drawEllipse(QPointF(ecx, ecy + eh_px * 0.08), ew_px * 0.34, eh_px * 0.45)

            # Animated closing eyelid
            if self._blink > 0.03:
                lid_top = ecy - eh_px * 0.52
                lid_bot = lid_top + eh_px * 1.06 * self._blink
                lid_path = QPainterPath()
                lid_path.moveTo(ecx - ew_px * 0.56, lid_top)
                lid_path.lineTo(ecx + ew_px * 0.56, lid_top)
                lid_path.quadTo(
                    ecx + ew_px * 0.52, lid_bot,
                    ecx, lid_bot + eh_px * 0.08 * self._blink,
                )
                lid_path.quadTo(
                    ecx - ew_px * 0.52, lid_bot,
                    ecx - ew_px * 0.56, lid_top,
                )
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(with_alpha(_SKIN, min(0.98, 0.72 + 0.28 * self._blink))))
                p.drawPath(lid_path)

                # Curved anime eyelash stroke along the bottom of the closing lid
                lash = QPainterPath()
                lash.moveTo(ecx - ew_px * 0.48, lid_bot - eh_px * 0.05)
                lash.quadTo(
                    ecx, lid_bot + eh_px * 0.14 * self._blink,
                    ecx + ew_px * 0.48, lid_bot - eh_px * 0.05,
                )
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(_LASH, max(1.6, draw_w * 0.0075), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawPath(lash)

        # ── 4. Real-time formant lip-sync mouth ──────────────────────────────
        if self._mouth_open > 0.045:
            mx = x0 + _MOUTH[0] * draw_w
            my = y0 + _MOUTH[1] * draw_h
            mw = _MOUTH[2] * draw_w * (0.72 + 0.36 * self._mouth_wide)
            mh = _MOUTH[3] * draw_h * (0.30 + 0.95 * self._mouth_open)

            # Softly cover the static smile line underneath while speaking
            patch = QRadialGradient(mx, my + mh * 0.1, max(mw, mh) * 0.95)
            patch.setColorAt(0.0, with_alpha(_SKIN, 0.96))
            patch.setColorAt(0.7, with_alpha(_SKIN, 0.85))
            patch.setColorAt(1.0, with_alpha(_SKIN, 0.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(patch))
            p.drawEllipse(QPointF(mx, my + mh * 0.1), mw * 0.95, max(mh * 0.95, draw_h * 0.022))

            # Open anime mouth shape
            m_rect = QRectF(mx - mw * 0.5, my - mh * 0.25, mw, mh)
            mouth_path = QPainterPath()
            mouth_path.moveTo(m_rect.left(), my)
            mouth_path.quadTo(mx, my - mh * 0.22, m_rect.right(), my)
            mouth_path.quadTo(mx, my + mh * 0.95, m_rect.left(), my)
            mouth_path.closeSubpath()

            p.save()
            p.setClipPath(mouth_path)
            p.fillPath(mouth_path, QColor(96, 28, 46))
            # Soft tongue
            if mh > draw_h * 0.008:
                p.setBrush(QBrush(QColor(224, 118, 138)))
                p.drawEllipse(QPointF(mx, my + mh * 0.62), mw * 0.42, mh * 0.42)
            # Subtle upper teeth glint
            if mh > draw_h * 0.010:
                p.setBrush(QBrush(QColor(255, 246, 248)))
                p.drawRect(QRectF(mx - mw * 0.36, my - mh * 0.22, mw * 0.72, mh * 0.26))
            p.restore()

            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(82, 42, 40), max(1.2, draw_w * 0.004)))
            p.drawPath(mouth_path)

        p.restore()
        p.restore()
