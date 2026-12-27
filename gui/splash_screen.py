"""
gui/splash_screen.py — Premium Liquid Glass MIKEY AI Splash Screen,
cinematic "By Praveen" letter-by-letter signature animation, real
initialization progress tracker, and lightweight dashboard-only watermark.

Design guarantees:
- Uses the original `config/mikey_logo.png` asset (never a placeholder).
- Exact branding: "MIKEY AI" / "Your Personal AI Companion" / "By Praveen".
- No external social-media branding anywhere.
- Animation never blocks application initialization.
- Real stage-driven progress (never fakes 100% before completion).
- Supports reduced_motion mode (simplified fade-in).
- Dashboard-only watermark (`CreatorWatermarkLabel`) uses minimal CPU/GPU.
"""
from __future__ import annotations

import math
import time
from pathlib import Path

from PyQt6.QtCore import (
    QPointF, QRectF, QTimer, Qt, pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush, QColor, QFont, QFontMetricsF, QLinearGradient,
    QPainter, QPainterPath, QPen, QPixmap, QRadialGradient,
)
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from gui.liquid_glass import _alpha, qcol_safe
from gui.theme import C

_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_LOGO = _ROOT / "config" / "mikey_logo.png"

# Real startup stages (order matches MIKEY's actual boot flow)
INIT_STAGES: tuple[tuple[str, str], ...] = (
    ("config", "Loading application configuration…"),
    ("engine", "Initializing the AI engine…"),
    ("providers", "Initializing AI providers…"),
    ("security", "Loading security components…"),
    ("services", "Initializing application services…"),
    ("dashboard", "Preparing the main dashboard…"),
)


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def _ease_in_out_sine(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 0.5 - 0.5 * math.cos(math.pi * t)


def _signature_font(px: float) -> QFont:
    f = QFont()
    f.setFamilies(["Segoe UI", "Bahnschrift", "SF Pro Display", "Helvetica Neue", "sans-serif"])
    f.setPixelSize(max(11, int(px)))
    f.setWeight(QFont.Weight.DemiBold)
    f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, max(0.8, px * 0.06))
    return f


class PraveenSignatureWidget(QWidget):
    """Cinematic letter-by-letter floating assembly animation for 'By Praveen'."""

    completed = pyqtSignal()

    _PREFIX = "By "
    _NAME = "Praveen"
    FULL_TEXT = "By Praveen"

    def __init__(self, parent: QWidget | None = None, *, reduced_motion: bool = False):
        super().__init__(parent)
        self._reduced = bool(reduced_motion)
        self._elapsed = 0.0
        self._start_ts = 0.0
        self._done_emitted = False
        self._total_duration = 0.7 if self._reduced else 2.65
        self._shimmer_pos = -0.3
        self.setMinimumHeight(54)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        # Deterministic per-letter cinematic entry vectors (dx, dy, angle_deg, delay_s)
        self._letter_specs: list[tuple[float, float, float, float]] = [
            (-52.0, -30.0, -22.0, 0.32),   # P
            (-28.0,  34.0,  18.0, 0.44),   # r
            (-12.0, -38.0, -14.0, 0.56),   # a
            (  6.0,  36.0,  16.0, 0.68),   # v
            ( 24.0, -34.0, -18.0, 0.80),   # e
            ( 42.0,  30.0,  14.0, 0.92),   # e
            ( 62.0, -24.0, -20.0, 1.04),   # n
        ]

        self._timer = QTimer(self)
        self._timer.setInterval(16 if not self._reduced else 33)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        self._start_ts = time.monotonic()
        self._elapsed = 0.0
        self._done_emitted = False
        self._shimmer_pos = -0.35
        self._timer.start()
        self.update()

    def stop(self) -> None:
        self._timer.stop()

    def progress(self) -> float:
        return min(1.0, self._elapsed / max(0.01, self._total_duration))

    def is_complete(self) -> bool:
        return self._elapsed >= self._total_duration

    def _tick(self) -> None:
        self._elapsed = time.monotonic() - self._start_ts
        if self._elapsed >= 1.55 and not self._reduced:
            sh = (self._elapsed - 1.55) / 0.95
            self._shimmer_pos = -0.35 + min(1.0, max(0.0, sh)) * 1.70
        if self._elapsed >= self._total_duration and not self._done_emitted:
            self._done_emitted = True
            self._timer.stop()
            self.completed.emit()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        W, H = float(self.width()), float(self.height())
        font_px = max(18.0, min(30.0, W * 0.062))
        font = _signature_font(font_px)
        p.setFont(font)
        fm = QFontMetricsF(font)

        full_w = fm.horizontalAdvance(self.FULL_TEXT)
        start_x = (W - full_w) * 0.5
        baseline_y = H * 0.5 + fm.ascent() * 0.34

        if self._reduced:
            alpha = int(255 * _ease_out_cubic(self._elapsed / max(0.01, self._total_duration)))
            p.setPen(_alpha(C.WHITE, alpha))
            p.drawText(QPointF(start_x, baseline_y), self.FULL_TEXT)
            p.end()
            return

        # 1. Soft sapphire glow behind assembled signature
        glow_k = _ease_out_cubic((self._elapsed - 0.8) / 1.0)
        if glow_k > 0.01:
            rg = QRadialGradient(QPointF(W * 0.5, H * 0.5), max(80.0, full_w * 0.65))
            rg.setColorAt(0.0, _alpha(C.ACC, int(62 * glow_k)))
            rg.setColorAt(0.55, _alpha(C.PRI, int(24 * glow_k)))
            rg.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.fillRect(self.rect(), QBrush(rg))

        # 2. Elegant "By " prefix reveal first
        prefix_t = _ease_out_cubic(self._elapsed / 0.55)
        if prefix_t > 0.01:
            p.save()
            p.translate(start_x, baseline_y + (1.0 - prefix_t) * 10.0)
            p.setPen(_alpha(C.ACC2, int(215 * prefix_t)))
            p.drawText(QPointF(0.0, 0.0), self._PREFIX)
            p.restore()

        # 3. Independent floating letter-by-letter assembly for "Praveen"
        cursor_x = start_x + fm.horizontalAdvance(self._PREFIX)
        for ch, (dx, dy, ang, delay) in zip(self._NAME, self._letter_specs):
            cw = fm.horizontalAdvance(ch)
            lt = _ease_out_cubic((self._elapsed - delay) / 0.72)
            if lt <= 0.005:
                cursor_x += cw
                continue

            cur_x = cursor_x + dx * (1.0 - lt)
            cur_y = baseline_y + dy * (1.0 - lt)
            cur_ang = ang * (1.0 - lt)
            scale = 0.74 + 0.26 * lt + 0.06 * math.sin(lt * math.pi)
            alpha = int(255 * min(1.0, lt * 1.25))

            p.save()
            p.translate(cur_x + cw * 0.5, cur_y - fm.ascent() * 0.32)
            p.rotate(cur_ang)
            p.scale(scale, scale)

            # Soft crystal glow halo around each floating character
            p.setPen(_alpha(C.ACC, int(alpha * 0.42)))
            p.drawText(QPointF(-cw * 0.5, fm.ascent() * 0.32 + 0.9), ch)

            # Crisp white/cyan core glyph
            col = _alpha(C.WHITE, alpha) if lt > 0.65 else _alpha(C.ACC2, alpha)
            p.setPen(col)
            p.drawText(QPointF(-cw * 0.5, fm.ascent() * 0.32), ch)
            p.restore()

            cursor_x += cw

        # 4. Liquid Glass shimmer sweep after assembly
        if 0.0 <= self._shimmer_pos <= 1.0:
            sx = start_x + full_w * self._shimmer_pos
            sg = QLinearGradient(sx - 38.0, 0.0, sx + 38.0, 0.0)
            sg.setColorAt(0.0, QColor(255, 255, 255, 0))
            sg.setColorAt(0.5, _alpha(C.WHITE, 145))
            sg.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
            p.fillRect(QRectF(start_x - 8, 0, full_w + 16, H), QBrush(sg))

        p.end()


class MikeySplashScreen(QWidget):
    """Frameless responsive Liquid Glass splash screen connected to real startup stages."""

    finished = pyqtSignal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        logo_path: str | Path | None = None,
        reduced_motion: bool = False,
    ):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.SplashScreen)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setObjectName("MikeySplashScreen")

        self._reduced = bool(reduced_motion)
        self._logo_path = Path(logo_path) if logo_path else _DEFAULT_LOGO
        self._logo_pm = QPixmap(str(self._logo_path)) if self._logo_path.is_file() else QPixmap()
        self._logo_reveal = 0.0
        self._logo_start = 0.0
        self._stage_done: set[str] = set()
        self._stage_failed: dict[str, str] = {}
        self._status_text = INIT_STAGES[0][1]
        self._progress = 0.0
        self._anim_done = False
        self._init_done = False
        self._closing = False

        self._build_ui()

        self._logo_timer = QTimer(self)
        self._logo_timer.setInterval(16 if not self._reduced else 33)
        self._logo_timer.timeout.connect(self._tick_logo)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(32, 34, 32, 28)
        root.setSpacing(10)
        root.addStretch(1)

        # Logo placeholder container painted directly in paintEvent with reveal + halo
        self._logo_spacer = QWidget()
        self._logo_spacer.setMinimumSize(136, 136)
        self._logo_spacer.setMaximumSize(180, 180)
        self._logo_spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._logo_spacer.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        logo_row = QHBoxLayout()
        logo_row.addStretch(1)
        logo_row.addWidget(self._logo_spacer)
        logo_row.addStretch(1)
        root.addLayout(logo_row)

        root.addSpacing(6)

        self._brand_lbl = QLabel("MIKEY AI")
        self._brand_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bf = QFont()
        bf.setFamilies(["Bahnschrift", "Segoe UI", "SF Pro Display", "sans-serif"])
        bf.setPixelSize(34)
        bf.setWeight(QFont.Weight.Bold)
        bf.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 5.0)
        self._brand_lbl.setFont(bf)
        self._brand_lbl.setStyleSheet(f"color: {C.WHITE}; background: transparent;")
        root.addWidget(self._brand_lbl)

        self._tagline_lbl = QLabel("Your Personal AI Companion")
        self._tagline_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tf = QFont()
        tf.setFamilies(["Segoe UI", "SF Pro Display", "sans-serif"])
        tf.setPixelSize(13)
        tf.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.4)
        self._tagline_lbl.setFont(tf)
        self._tagline_lbl.setStyleSheet(f"color: {C.ACC2}; background: transparent;")
        root.addWidget(self._tagline_lbl)

        root.addSpacing(12)

        self._sig = PraveenSignatureWidget(self, reduced_motion=self._reduced)
        self._sig.completed.connect(self._on_sig_done)
        root.addWidget(self._sig)

        root.addSpacing(18)

        # Real initialization progress bar + message
        self._status_lbl = QLabel(self._status_text)
        self._status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._status_lbl.setWordWrap(True)
        sf = QFont()
        sf.setFamilies(["Segoe UI", "Consolas", "sans-serif"])
        sf.setPixelSize(11)
        self._status_lbl.setFont(sf)
        self._status_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        root.addWidget(self._status_lbl)

        self._bar_widget = _GlassProgressLine(self)
        bar_row = QHBoxLayout()
        bar_row.addStretch(1)
        bar_row.addWidget(self._bar_widget)
        bar_row.addStretch(1)
        root.addLayout(bar_row)

        self._pct_lbl = QLabel("0%")
        self._pct_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pf = QFont()
        pf.setFamilies(["Cascadia Mono", "Consolas", "monospace"])
        pf.setPixelSize(10)
        self._pct_lbl.setFont(pf)
        self._pct_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        root.addWidget(self._pct_lbl)

        # Optional continue button shown only if a non-fatal stage fails/times out
        self._continue_btn = QPushButton("CONTINUE TO DASHBOARD")
        self._continue_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._continue_btn.setStyleSheet(
            f"QPushButton {{ background: {C.PRI_GHO}; color: {C.WHITE}; "
            f"border: 1px solid {C.ACC}; border-radius: 10px; padding: 6px 16px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {C.PANEL2}; }}"
        )
        self._continue_btn.clicked.connect(self._finish_now)
        self._continue_btn.hide()
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_row.addWidget(self._continue_btn)
        btn_row.addStretch(1)
        root.addLayout(btn_row)

        root.addStretch(1)

    def start(self) -> None:
        self._logo_start = time.monotonic()
        self._logo_reveal = 0.0
        self._logo_timer.start()
        self._sig.start()
        self.show()

    def _tick_logo(self) -> None:
        dt = time.monotonic() - self._logo_start
        self._logo_reveal = _ease_out_cubic(dt / (0.45 if self._reduced else 1.15))
        if self._logo_reveal >= 1.0:
            self._logo_timer.stop()
        self.update()

    def mark_stage(self, stage_key: str, message: str = "", *, ok: bool = True, error: str = "") -> None:
        """Record completion of a REAL initialization stage (never fakes 100%)."""
        valid = {k for k, _ in INIT_STAGES}
        if stage_key in valid:
            self._stage_done.add(stage_key)
            if not ok and error:
                self._stage_failed[stage_key] = error

        total = len(INIT_STAGES)
        self._progress = min(1.0, len(self._stage_done) / max(1, total))
        pct = int(round(self._progress * 100))
        default_msg = dict(INIT_STAGES).get(stage_key, "Initializing…")
        if not ok and error:
            self._status_text = f"{default_msg} (optional warning: {error[:60]})"
            self._continue_btn.show()
        else:
            self._status_text = message or default_msg

        self._status_lbl.setText(self._status_text)
        self._pct_lbl.setText(f"{pct}%")
        self._bar_widget.set_value(self._progress)

        if len(self._stage_done) >= total:
            self._init_done = True
            self._maybe_finish()

    def progress_value(self) -> float:
        return self._progress

    def stage_completed_count(self) -> int:
        return len(self._stage_done)

    def _on_sig_done(self) -> None:
        self._anim_done = True
        self._maybe_finish()

    def _maybe_finish(self) -> None:
        if self._init_done and self._anim_done and not self._closing:
            QTimer.singleShot(280, self._finish_now)

    def _finish_now(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._logo_timer.stop()
        self._sig.stop()
        self.hide()
        self.finished.emit()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        rect = QRectF(self.rect()).adjusted(6, 6, -6, -6)
        path = QPainterPath()
        path.addRoundedRect(rect, 22.0, 22.0)

        # Deep sapphire-obsidian Liquid Glass card
        bg = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.bottom())
        bg.setColorAt(0.0, _alpha(C.PANEL2, 244))
        bg.setColorAt(0.42, _alpha(C.PANEL, 246))
        bg.setColorAt(1.0, _alpha(C.DARK, 250))
        p.fillPath(path, QBrush(bg))

        # Luminous radial sapphire pool behind the logo area
        logo_center = self._logo_spacer.geometry().center()
        cx, cy = float(logo_center.x()), float(logo_center.y())
        halo = QRadialGradient(QPointF(cx, cy), 140.0 + 30.0 * self._logo_reveal)
        halo.setColorAt(0.0, _alpha(C.ACC, int(85 * self._logo_reveal)))
        halo.setColorAt(0.48, _alpha(C.PRI, int(36 * self._logo_reveal)))
        halo.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.save()
        p.setClipPath(path)
        p.fillRect(rect, QBrush(halo))
        p.restore()

        # Subtle refraction rim border
        rim = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.bottom())
        rim.setColorAt(0.0, _alpha(C.WHITE, 195))
        rim.setColorAt(0.35, _alpha(C.ACC, 175))
        rim.setColorAt(1.0, _alpha(C.PRI_DIM, 130))
        p.setPen(QPen(QBrush(rim), 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

        # Draw original MIKEY logo with smooth crystal reveal
        if not self._logo_pm.isNull():
            box = self._logo_spacer.geometry()
            size = min(box.width(), box.height()) * (0.86 + 0.14 * self._logo_reveal)
            p.save()
            p.translate(cx, cy)
            if not self._reduced:
                p.rotate((1.0 - self._logo_reveal) * -8.0)
            p.setOpacity(max(0.05, self._logo_reveal))
            target = QRectF(-size * 0.5, -size * 0.5, size, size)
            p.drawPixmap(target.toRect(), self._logo_pm)
            p.restore()

        p.end()


class _GlassProgressLine(QWidget):
    """Minimal Liquid Glass horizontal progress indicator."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._val = 0.0
        self.setFixedHeight(6)
        self.setMinimumWidth(220)
        self.setMaximumWidth(360)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_value(self, value: float) -> None:
        self._val = max(0.0, min(1.0, float(value)))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0, 0, self.width(), self.height())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_alpha(C.WHITE, 28))
        p.drawRoundedRect(r, 3.0, 3.0)
        if self._val > 0.005:
            fw = max(6.0, r.width() * self._val)
            fr = QRectF(0, 0, fw, r.height())
            g = QLinearGradient(0, 0, fw, 0)
            g.setColorAt(0.0, qcol_safe(C.PRI))
            g.setColorAt(0.6, qcol_safe(C.ACC))
            g.setColorAt(1.0, qcol_safe(C.WHITE))
            p.setBrush(QBrush(g))
            p.drawRoundedRect(fr, 3.0, 3.0)
        p.end()


class CreatorWatermarkLabel(QLabel):
    """Discreet dashboard-only 'By Praveen' watermark with minimal resource usage."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__("By Praveen", parent)
        self.setObjectName("CreatorWatermark")
        f = QFont()
        f.setFamilies(["Segoe UI", "Bahnschrift", "sans-serif"])
        f.setPixelSize(11)
        f.setWeight(QFont.Weight.DemiBold)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.9)
        self.setFont(f)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setToolTip("MIKEY AI — Created by Praveen")
        self.apply_theme()

    def apply_theme(self) -> None:
        self.setStyleSheet(
            f"color: {C.ACC2}; background: transparent; "
            f"padding: 0 6px 0 8px; border: none;"
        )
