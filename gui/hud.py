"""gui/hud.py — The centre of the HUD: the avatar or the reactor core, the state line and the waveform.

Split out of ui.py in Mark LVII; behaviour unchanged."""
from __future__ import annotations

import json
import math
import os
import platform
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

from PyQt6.QtCore import (
    QEasingCurve, QLineF, QMimeData, QObject, QParallelAnimationGroup, QPointF,
    QPoint, QPropertyAnimation, QRect, QRectF, QSize, QSizeF, Qt, QTimer,
    QUrl, pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush, QColor, QConicalGradient, QDragEnterEvent, QDropEvent, QFont,
    QFontDatabase, QKeySequence, QLinearGradient, QPainter, QPainterPath,
    QPen, QPixmap, QPolygonF, QRadialGradient, QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QPushButton, QScrollArea, QSizePolicy, QSplitter,
    QGraphicsScene, QGraphicsView, QGraphicsPixmapItem,
    QStackedWidget, QTextEdit, QVBoxLayout, QWidget, QProgressBar, QSlider,
)

from gui.theme import (
    BASE_DIR,
    C,
    get_holo_avatar,
    qcol,
)

from gui.style import blend, chamfer, px_font, with_alpha

try:
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
    from core.avatar_server import AvatarAssetServer
    HAVE_WEB3D = True
except Exception:
    QWebEngineView = None
    QWebEnginePage = None
    QWebEngineProfile = None
    QWebEngineSettings = None
    AvatarAssetServer = None
    HAVE_WEB3D = False


class HudCanvas(QWidget):
    def __init__(self, face_path: str, assistant_name: str = "MIKEY", parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setMinimumSize(300, 300)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self.muted    = False
        self.speaking = False
        self.state    = "INITIALISING"
        self._assistant_name = assistant_name
        self._emotion = "idle"
        self._gesture = "none"
        self._gesture_until = 0.0
        self._gestures_enabled = False
        self._last_transcript = ""

        # Fallback 2D/mesh avatar — lazy-built only if WebGL 3D is unavailable or disabled
        self._avatar = None
        self._avatar_tried = False

        # 3D React + Three.js + @pixiv/three-vrm viewport (initialized after first paint)
        self._web3d = None
        self._web3d_pending = False
        self._web3d_profile = None
        self._web3d_ready = False
        self._avatar_server = None

        # 3D reactor core — lazy-built only when hud_style switches away from "face"
        self._reactor = None
        self._reactor_tried = False

        # Which centrepiece to draw. Read once here and changed live by the
        # settings toggle; the avatar object is kept either way so switching
        # back is instant and costs no reload.
        try:
            from memory.config_manager import get_hud_style
            self.hud_style = get_hud_style()
        except Exception:
            self.hud_style = "face"
        self._core_phase = 0.0
        if HAVE_WEB3D and os.environ.get("QT_QPA_PLATFORM") != "offscreen" and self.hud_style == "face":
            # Defer WebEngine creation by one event-loop turn so the window paints immediately.
            self._web3d_pending = True
            QTimer.singleShot(0, self._init_web3d)
        elif self.hud_style != "face":
            self._ensure_reactor()
            if HAVE_WEB3D and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
                self._web3d_pending = True
                QTimer.singleShot(400, self._init_web3d)
        else:
            self._ensure_avatar()

        self._tick       = 0
        self._scale      = 1.0
        self._tgt_scale  = 1.0
        self._halo       = 55.0
        self._tgt_halo   = 55.0
        self._last_t     = time.time()
        self._step_t     = time.time()
        self._blink      = True
        self._blink_tick = 0

        # Rescaled-face cache: the smooth rescale is expensive, so we keep the
        # last result and only rebuild it when the (quantised) size changes.

        # Static grid-dot layer, pre-rendered once per size/theme into a pixmap
        # so paintEvent blits it in one call instead of thousands of drawPoint()s.
        self._grid_cache: QPixmap | None = None
        self._grid_key = None
        # Repaint throttle counter (idle frames drop to ~20 Hz — see _step()).
        self._paint_tick = 0

        # Live audio reactivity: _live_amp is written from the audio threads
        # (0.0–1.0), _amp_disp is the smoothed value the paint code reads.
        self._live_amp  = 0.0
        self._amp_disp  = 0.0
        # (frames, start_time, hop) posted by the playback thread — see
        # push_visemes(). None means "no schedule; use the plain level".
        self._visemes = None
        self._vis_i = None        # first schedule frame not yet handed to the mouth
        self._base_scale = 1.0    # slow "breathing" target; amp is added per-frame
        self._base_halo  = 55.0

        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._step)
        self._tmr.start(16)

    def _ensure_avatar(self):
        if self._avatar is not None or self._avatar_tried:
            return self._avatar
        self._avatar_tried = True
        try:
            from core.anime_avatar import AnimeAvatar
            _anime = AnimeAvatar()
            if _anime.available:
                self._avatar = _anime
        except Exception:
            self._avatar = None
        if self._avatar is None:
            _ha = get_holo_avatar()
            if _ha is not None:
                try:
                    self._avatar = _ha()
                except Exception:
                    self._avatar = None
        return self._avatar

    def _ensure_reactor(self):
        if self._reactor is not None or self._reactor_tried:
            return self._reactor
        self._reactor_tried = True
        try:
            from gui.reactor import Reactor3D
            self._reactor = Reactor3D()
        except Exception:
            self._reactor = None
        return self._reactor

    def _init_web3d(self) -> None:
        self._web3d_pending = False
        if self._web3d is not None or not HAVE_WEB3D or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        try:
            from memory.config_manager import get_vrm_model_path, get_gestures_enabled
            self._gestures_enabled = get_gestures_enabled()
            self._avatar_server = AvatarAssetServer(
                vrm_getter=lambda: get_vrm_model_path() or None
            )
            url = self._avatar_server.url("?host_gestures=1")
            view = QWebEngineView(self)
            view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            view.setStyleSheet("background: transparent;")
            if QWebEngineProfile is not None and QWebEnginePage is not None:
                cache_dir = BASE_DIR / "config" / ".web3d_cache"
                cache_dir.mkdir(parents=True, exist_ok=True)
                profile = QWebEngineProfile("mikey_web3d", self)
                profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.DiskHttpCache)
                profile.setCachePath(str(cache_dir))
                profile.setPersistentStoragePath(str(cache_dir / "storage"))
                profile.setHttpCacheMaximumSize(64 * 1024 * 1024)
                self._web3d_profile = profile
                page = QWebEnginePage(profile, view)
                view.setPage(page)
            else:
                page = view.page()
            page.setBackgroundColor(QColor(0, 0, 0, 0))
            settings = view.settings()
            if QWebEngineSettings is not None:
                settings.setAttribute(QWebEngineSettings.WebAttribute.WebGLEnabled, True)
                settings.setAttribute(
                    QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True
                )
            view.loadFinished.connect(self._on_web3d_loaded)
            view.load(QUrl(url))
            self._web3d = view
            self._sync_web3d_visibility()
        except Exception as e:
            print(f"[HUD] 3D VRM WebEngine unavailable ({e}) — using fallback HUD.")
            self._web3d = None
            self._ensure_avatar()

    def _on_web3d_loaded(self, ok: bool) -> None:
        self._web3d_ready = bool(ok)
        if ok:
            self._push_web3d_state(None, 0.5)

    def _sync_web3d_visibility(self) -> None:
        if self._web3d is None:
            return
        show = (self.hud_style == "face")
        self._web3d.setVisible(show)
        if show:
            self._layout_web3d()

    def _layout_web3d(self) -> None:
        if self._web3d is None or not self._web3d.isVisible():
            return
        W, H = self.width(), self.height()
        fw = min(W, H)
        sy = min(H / 2.0 + fw * 0.38, H - 74.0)
        x = 14
        y = 32
        w = max(100, W - 28)
        h = max(100, int(sy - 10 - y))
        self._web3d.setGeometry(x, y, w, h)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._layout_web3d()

    def set_emotion(self, emotion: str) -> None:
        self._emotion = str(emotion or "idle").lower()

    def set_gesture(self, gesture: str) -> None:
        self._gesture = str(gesture or "none").lower()
        self._gesture_until = time.time() + 1.8

    def set_transcript(self, text: str) -> None:
        self._last_transcript = str(text or "")[:240]

    def set_gestures_enabled(self, enabled: bool) -> None:
        self._gestures_enabled = bool(enabled)

    def reload_vrm(self) -> None:
        if self._web3d is None or not self._web3d_ready:
            return
        try:
            url = f"./vrm/mikey.vrm?t={int(time.time() * 1000)}"
            self._web3d.page().runJavaScript(
                f"window.__MIKEY_BRIDGE__?.updateState({{vrmUrl:{json.dumps(url)}}});"
            )
        except Exception:
            pass

    def _push_web3d_state(self, v_open: float | None, v_wide: float) -> None:
        if self._web3d is None or not self._web3d_ready or not self._web3d.isVisible():
            return
        if self._gesture != "none" and time.time() > self._gesture_until:
            self._gesture = "none"
        payload = {
            "state": str(self.state or "IDLE").upper(),
            "speaking": bool(self.speaking),
            "muted": bool(self.muted),
            "amp": round(float(self._amp_disp), 4),
            "vOpen": (None if v_open is None else round(float(v_open), 4)),
            "vWide": round(float(v_wide), 4),
            "emotion": self._emotion,
            "gesture": self._gesture,
            "gesturesEnabled": bool(self._gestures_enabled),
            "lastTranscript": self._last_transcript,
        }
        try:
            self._web3d.page().runJavaScript(
                f"window.__MIKEY_BRIDGE__?.updateState({json.dumps(payload)});"
            )
        except Exception:
            pass

    def shutdown_web3d(self) -> None:
        """Destroy QWebEngineView on the Qt UI thread before QApplication exits."""
        try:
            self._tmr.stop()
        except Exception:
            pass
        view = self._web3d
        self._web3d = None
        self._web3d_pending = False
        self._web3d_ready = False
        if view is not None:
            try:
                from PyQt6.QtCore import QCoreApplication, QEvent
                page = view.page()
                view.stop()
                view.setParent(None)
                if page is not None:
                    page.deleteLater()
                view.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            except Exception:
                pass
        if self._web3d_profile is not None:
            try:
                self._web3d_profile.deleteLater()
            except Exception:
                pass
            self._web3d_profile = None
        if self._avatar_server is not None:
            self._avatar_server.stop()
            self._avatar_server = None

    def closeEvent(self, e):
        self.shutdown_web3d()
        super().closeEvent(e)

    def glance(self, dx: float, dy: float, hold: float = 1.1) -> None:
        """Ask the avatar to look somewhere for a moment (see HoloAvatar.glance)."""
        try:
            if self._avatar is not None:
                self._avatar.glance(dx, dy, hold)
        except Exception:
            pass

    def push_visemes(self, frames, hop: float, at: float) -> None:
        """Thread-safe: hand over a schedule of (level, openness, width) frames.

        The playback thread writes up to 200 ms of audio in one go, so a single
        averaged level would only move the mouth five times a second — enough to
        flap, nowhere near enough to articulate. It instead posts the whole
        slice's worth of 20 ms frames here and `_step()` plays them out against
        the wall clock, in step with the audio going to the speakers.

        `at` is the wall-clock time this batch will *begin to sound*, which the
        caller tracks as a playback cursor. It is not the time of the call, and
        the difference is the whole point: `stream.write` returns once the buffer
        accepts the samples, so consecutive batches are handed over far faster
        than they play. Anchoring each one to "now" made every batch start while
        its predecessor was still sounding, so each schedule replaced the last
        after a couple of frames and the mouth only ever played the opening
        instant of every 200 ms — the reason it did not match the words.

        Successive batches are therefore *appended* into one continuous
        timeline, not swapped in. A paragraph is one schedule; the mouth stops
        falling into a gap at every chunk boundary and having to climb back out.
        """
        try:
            if not frames:
                return
            hop = max(1e-3, float(hop))
            at = float(at)
            new = list(frames)
            cur = self._visemes
            if cur is not None:
                old, t0, ohop = cur
                if abs(ohop - hop) < 1e-6:
                    # Where in the existing timeline does this batch land?
                    i = int(round((at - t0) / hop))
                    if 0 <= i <= len(old) + 1:
                        # Continues (or slightly overlaps) what is already
                        # queued: extend rather than restart. Drop whatever has
                        # already been played so the list cannot grow without
                        # bound over a long reply.
                        merged = old[:i] + new
                        played = int((time.time() - t0) / hop) - 2
                        if played > 60:
                            merged = merged[played:]
                            t0 += played * hop
                            if self._vis_i is not None:
                                self._vis_i = max(0, self._vis_i - played)
                        self._visemes = (merged, t0, hop)
                        return
            self._visemes = (new, at, hop)
            self._vis_i = None
        except Exception:
            pass

    def set_audio_level(self, level: float) -> None:
        """Thread-safe entry point for the audio threads. Stores the louder of
        the incoming level and the current value so brief gaps between chunks
        don't make the waveform stutter; _step() decays it back down."""
        try:
            lv = float(level)
        except (TypeError, ValueError):
            return
        if lv < 0.0:
            lv = 0.0
        elif lv > 1.0:
            lv = 1.0
        if lv > self._live_amp:
            self._live_amp = lv

    def _make_grid(self, W: int, H: int) -> QPixmap:
        """Pre-render the static backdrop — atmosphere, workshop floor, bokeh
        and the screen frame — once per size and theme, so paintEvent blits one
        pixmap instead of redrawing a scene every frame.

        The floor is a perspective grid receding to a horizon with two rows of
        lights along it, after the workshop the HUD is modelled on; the bokeh
        are out-of-focus lights, mostly cool with a few warm. The layout is
        seeded, so it is the same scene on every launch."""
        W, H = max(1, W), max(1, H)
        pm = QPixmap(W, H)
        pm.fill(qcol(C.BG))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = W / 2, H * 0.44

        # Deep Midnight Navy crystal glow aura behind the central 3D stage
        g = QRadialGradient(cx, cy, max(W, H) * 0.62)
        g.setColorAt(0.0, blend(C.ACC, 0.16))
        g.setColorAt(0.32, blend(C.PRI, 0.10))
        g.setColorAt(0.68, blend(C.PRI, 0.035))
        g.setColorAt(1.0, qcol(C.BG))
        p.fillRect(QRectF(0, 0, W, H), QBrush(g))

        # Subtle diamond crystal rings & compass halo framing the 3D character
        ring_r = min(W, H) * 0.34
        p.setBrush(Qt.BrushStyle.NoBrush)
        for rr, col, a, lw in (
            (ring_r * 1.08, C.PRI, 0.22, 1.2),
            (ring_r * 0.96, C.ACC, 0.32, 1.5),
            (ring_r * 0.84, C.WHITE, 0.18, 1.0),
        ):
            p.setPen(QPen(with_alpha(col, a), lw))
            p.drawEllipse(QPointF(cx, cy), rr, rr)

        # Faceted diamond crystal geometry (8-point star reflections & cardinal gems)
        p.save()
        p.translate(cx, cy)
        p.setPen(QPen(with_alpha(C.ACC2, 0.14), 1.0))
        p.setBrush(QBrush(with_alpha(C.ACC, 0.03)))
        dia_r = ring_r * 0.90
        p.drawPolygon(QPolygonF([
            QPointF(0, -dia_r), QPointF(dia_r, 0),
            QPointF(0, dia_r), QPointF(-dia_r, 0),
        ]))
        dia_r2 = ring_r * 0.68
        p.setPen(QPen(with_alpha(C.WHITE, 0.12), 1.0))
        p.drawPolygon(QPolygonF([
            QPointF(-dia_r2, -dia_r2), QPointF(dia_r2, -dia_r2),
            QPointF(dia_r2, dia_r2), QPointF(-dia_r2, dia_r2),
        ]))
        p.restore()

        # Subtle faceted ice crystals in the background periphery
        def _facet_crystal(px: float, py: float, rx: float, ry: float, tilt: float, alpha: float) -> None:
            p.save()
            p.translate(px, py)
            p.rotate(tilt)
            outer = QPolygonF([QPointF(0, -ry), QPointF(rx, -ry * 0.15), QPointF(0, ry), QPointF(-rx, -ry * 0.15)])
            inner = QPolygonF([QPointF(0, -ry * 0.62), QPointF(rx * 0.5, -ry * 0.12), QPointF(0, ry * 0.58), QPointF(-rx * 0.5, -ry * 0.12)])
            p.setPen(QPen(with_alpha(C.ACC2, alpha * 1.4), 1.0))
            p.setBrush(QBrush(with_alpha(C.ACC, alpha * 0.55)))
            p.drawPolygon(outer)
            p.setPen(QPen(with_alpha(C.WHITE, alpha * 1.1), 0.9))
            p.setBrush(QBrush(with_alpha(C.WHITE, alpha * 0.45)))
            p.drawPolygon(inner)
            p.restore()

        _facet_crystal(W * 0.16, H * 0.30, 14, 28, -8, 0.24)
        _facet_crystal(W * 0.84, H * 0.30, 14, 28, 8, 0.24)
        _facet_crystal(W * 0.12, H * 0.60, 11, 22, -14, 0.18)
        _facet_crystal(W * 0.88, H * 0.60, 11, 22, 14, 0.18)

        hy, vy = H * 0.72, H * 0.52
        p.save()
        p.setClipRect(QRectF(0, hy, W, H - hy))
        for i in range(-14, 15):
            x = cx + i * W * 0.11
            p.setPen(QPen(blend(C.PRI, 0.12 * (1 - abs(i) / 16)), 1))
            p.drawLine(QLineF(cx + (x - cx) * 0.05, vy, x, H))
        y, step = hy, 5.0
        while y < H:
            k = (y - hy) / max(1.0, H - hy)
            p.setPen(QPen(blend(C.ACC, 0.04 + 0.10 * k), 1))
            p.drawLine(QLineF(0, y, W, y))
            y += step
            step *= 1.28
        p.setPen(Qt.PenStyle.NoPen)
        for side in (-1, 1):
            for j in range(3, 12):
                t = j / 11
                x = cx + side * (W * 0.16 + t * t * W * 0.26)
                yy = hy + (H - hy) * t * t
                rr = (0.6 + 1.4 * t) * 3
                gg = QRadialGradient(x, yy, rr)
                gg.setColorAt(0.0, with_alpha(C.WHITE, 0.35 * (0.3 + t)))
                gg.setColorAt(0.35, with_alpha(C.ACC, 0.16 * (0.3 + t)))
                gg.setColorAt(1.0, with_alpha(C.ACC, 0.0))
                p.setBrush(QBrush(gg))
                p.drawEllipse(QPointF(x, yy), rr, rr)
        p.restore()

        # Glowing cyan/crystal pedestal ring ellipse near the base
        p.setBrush(Qt.BrushStyle.NoBrush)
        for rx_k, ry_k, a in ((0.30, 0.045, 0.32), (0.24, 0.032, 0.22)):
            p.setPen(QPen(with_alpha(C.ACC, a), 1.4))
            p.drawEllipse(QPointF(cx, H * 0.74), W * rx_k, H * ry_k)

        lg = QLinearGradient(0, 0, W, 0)
        lg.setColorAt(0.0, with_alpha(C.PRI, 0.0))
        lg.setColorAt(0.5, with_alpha(C.ACC, 0.42))
        lg.setColorAt(1.0, with_alpha(C.PRI, 0.0))
        p.setPen(QPen(QBrush(lg), 1))
        p.drawLine(QLineF(0, hy, W, hy))

        rnd = random.Random(57)
        p.setPen(Qt.PenStyle.NoPen)
        for _ in range(int(W * H / 8500)):
            x, yy = rnd.uniform(0, W), rnd.uniform(0, H * 0.72)
            rr = rnd.uniform(0.8, 3.0) * 3
            warm = rnd.random() < 0.22
            c = C.ACC if warm else (C.WHITE if rnd.random() < 0.35 else C.PRI)
            a = rnd.uniform(0.08, 0.38)
            gg = QRadialGradient(x, yy, rr)
            gg.setColorAt(0.0, with_alpha(c, a))
            gg.setColorAt(1.0, with_alpha(c, 0.0))
            p.setBrush(QBrush(gg))
            p.drawEllipse(QPointF(x, yy), rr, rr)

        # Glassmorphism chamfered viewport border with glowing sky-blue crystal corners
        m, cut, arm = 6, 16, 46
        frame_poly = chamfer(QRectF(m, m, W - 2 * m, H - 2 * m), cut, ("tl", "tr", "br", "bl"))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(with_alpha(C.PRI, 0.16), 3.0))
        p.drawPolygon(frame_poly)
        p.setPen(QPen(with_alpha(C.PRI, 0.42), 1.0))
        p.drawPolygon(frame_poly)
        p.setPen(QPen(with_alpha(C.ACC, 0.92), 1.8))
        for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
            x0 = m if sx > 0 else W - m
            y0 = m if sy > 0 else H - m
            p.drawLine(QLineF(x0, y0 + sy * (cut + arm), x0, y0 + sy * cut))
            p.drawLine(QLineF(x0, y0 + sy * cut, x0 + sx * cut, y0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(qcol(C.ACC)))
        p.drawEllipse(QPointF(m + 20, m + 16), 3.0, 3.0)
        p.setFont(px_font(10, QFont.Weight.DemiBold, spacing=2.2))
        p.setPen(QPen(qcol(C.TEXT_MED)))
        p.drawText(QRectF(m + 30, m + 8, 260, 16), Qt.AlignmentFlag.AlignVCenter, "VOICE INTERFACE")
        p.end()
        return pm

    def _step(self):
        self._tick += 1
        now = time.time()

        # ── Live audio reactivity ────────────────────────────────────────────
        # A viseme schedule, if one is playing, gives both the level and the
        # mouth shape for this exact instant; otherwise fall back to the peak
        # level the audio threads pushed in.
        v_open = v_wide = v_level = None
        v_seq = None
        sched = self._visemes
        if sched is not None:
            frames, t0, hop = sched
            i = int((now - t0) / hop)
            if 0 <= i < len(frames):
                # Hand over *every* frame since the last tick, not just the one
                # under the cursor. This timer runs at 60 Hz but the paint is
                # throttled and the machine may be busy, so a tick can span two
                # or three 20 ms frames — and a consonant closure is only two
                # frames long. Sampling one and discarding the rest is how the
                # closures between words went missing.
                j = self._vis_i if self._vis_i is not None else i
                v_seq = frames[max(0, j):i + 1]
                self._vis_i = max(j, i + 1)
                v_level, v_open, v_wide = frames[i]
                if v_seq:
                    peak = max(f[0] for f in v_seq)
                    if peak > self._live_amp:
                        self._live_amp = peak
            elif i >= len(frames):
                self._visemes = None        # schedule spent
                self._vis_i = None

        # Audio threads push peaks into _live_amp; decay it toward silence so
        # gaps between chunks fade out instead of freezing, then smooth it.
        self._live_amp *= 0.86
        self._amp_disp += (self._live_amp - self._amp_disp) * 0.45
        amp = self._amp_disp

        # The avatar animates off the very same smoothed level the waveform
        # uses — one audio source, so the mouth can never drift out of sync.
        dt = now - self._step_t
        self._step_t = now
        # Integrated, not derived from absolute time: multiplying wall-clock by
        # a rate that changes with state jumps the rings the instant JARVIS
        # starts talking. Same lesson the head's sway taught.
        self._core_phase += min(0.10, max(0.0, dt))

        if self._web3d is not None and self._web3d.isVisible() and self._web3d_ready:
            _is_active = (self.speaking or amp > 0.02
                          or self.state in ("THINKING", "PROCESSING"))
            if _is_active or self._tick % 4 == 0:
                self._push_web3d_state(v_open, v_wide if v_wide is not None else 0.5)
        elif self.hud_style == "face" and (self._web3d is not None or self._web3d_pending):
            pass
        elif self.hud_style == "face" and self._ensure_avatar() is not None:
            self._avatar.step(dt, amp, speaking=self.speaking,
                              muted=self.muted, state=self.state,
                              v_open=v_open, v_wide=v_wide or 0.0,
                              v_level=v_level, v_seq=v_seq,
                              v_hop=(sched[2] if sched is not None else 0.02))
        else:
            reactor = self._ensure_reactor()
            if reactor is not None:
                reactor.step(dt, self.speaking,
                             self.state in ("THINKING", "PROCESSING"), self.muted)
            # Fallback core: slow "breathing" base target, lifted by the level.
            if now - self._last_t > (0.12 if self.speaking else 0.5):
                if self.speaking:
                    self._base_scale = 1.03
                    self._base_halo  = 122.0
                elif self.muted:
                    self._base_scale = random.uniform(0.998, 1.002)
                    self._base_halo  = random.uniform(15, 28)
                else:
                    self._base_scale = random.uniform(1.001, 1.008)
                    self._base_halo  = random.uniform(48, 68)
                self._last_t = now

            if self.muted:
                self._tgt_scale, self._tgt_halo = self._base_scale, self._base_halo
            elif self.speaking:
                self._tgt_scale = self._base_scale + amp * 0.13
                self._tgt_halo  = self._base_halo  + amp * 95.0
            else:
                self._tgt_scale = self._base_scale + amp * 0.06
                self._tgt_halo  = self._base_halo  + amp * 75.0

            sp = 0.38 if self.speaking else (0.30 if amp > 0.02 else 0.15)
            self._scale += (self._tgt_scale - self._scale) * sp
            self._halo  += (self._tgt_halo  - self._halo)  * sp

        self._blink_tick += 1
        if self._blink_tick >= 38:
            self._blink = not self._blink
            self._blink_tick = 0
            _blinked = True
        else:
            _blinked = False

        # Repaint throttling — advancing the animation state above is cheap at
        # 60 Hz, but the paint is heavy. Active (speaking, audio, thinking) runs
        # at ~30 Hz, which is the frame rate animation has used for talking
        # characters forever and is indistinguishable here; idle drops to ~20 Hz
        # so a sleeping HUD stops pinning a CPU core. The visuals stay smooth
        # either way because the animation state keeps stepping at 60 Hz.
        self._paint_tick = (self._paint_tick + 1) % 6
        active = (self.speaking or amp > 0.02
                  or self.state in ("THINKING", "PROCESSING"))
        if _blinked or (self._paint_tick % 2 == 0 if active
                        else self._paint_tick % 3 == 0):
            # Nothing is on screen when the window is hidden or minimised, so
            # rendering the avatar into it is pure waste — and this app is meant
            # to sit running all day. The animation state above keeps stepping,
            # so it picks up mid-motion instead of snapping when you come back.
            if self._on_screen():
                self.update()

    def _on_screen(self) -> bool:
        """True only when this canvas can actually be seen by the user."""
        try:
            if not self.isVisible():
                return False
            win = self.window()
            return not (win.isMinimized() or win.isHidden())
        except Exception:
            return True      # never let a visibility check stop the HUD drawing

    # ── reactor core ─────────────────────────────────────────────────────────
    # The centrepiece for anyone who did not want a face looking back at them.
    # Built from the same budget as the head — software QPainter, no GPU — and
    # from the same principle: everything on it means something. The rings turn
    # at a rate the state sets, the spectrum ring is the real audio level, and
    # the core brightens with the voice. Nothing here is decoration that moves
    # for its own sake, which is what made the old glowing orb feel dead.

    def _core_colours(self):
        if self.muted:
            return qcol(C.MUTED_C), qcol(C.MUTED_C)
        if self.speaking:
            return qcol(C.PRI), qcol(C.ACC)
        if self.state in ("THINKING", "PROCESSING"):
            return qcol(C.PRI), qcol(C.ACC2)
        if self.state == "LISTENING":
            return qcol(C.ACC), qcol(C.WHITE)
        return qcol(C.PRI), qcol(C.PRI_DIM)

    def _paint_core(self, p: QPainter, cx: float, cy: float, r: float,
                    W: float = 0.0, H: float = 0.0):
        """Draw the reactor core centred on (cx, cy) with core radius r.

        The 3-D model when it was built, the flat ring stack otherwise. Going
        back to the flat one for good is this method calling
        _paint_core_classic, which is kept whole for exactly that."""
        if self._reactor is None:
            return self._paint_core_classic(p, cx, cy, r, W, H)
        main, acc = self._core_colours()
        amp = self._amp_disp
        live = (self.speaking or amp > 0.04) and not self.muted
        self._reactor.paint(p, cx, cy, r, main, acc, qcol(C.WHITE), amp, live,
                            self._assistant_name or "")

    def _paint_core_classic(self, p: QPainter, cx: float, cy: float, r: float,
                            W: float = 0.0, H: float = 0.0):
        """Draw the reactor at (cx, cy) with outer radius r, using the whole
        canvas (W x H) for the marks that frame it."""
        main, acc = self._core_colours()
        bg = qcol(C.BG)
        amp = self._amp_disp
        t = self._core_phase
        live = (self.speaking or amp > 0.04) and not self.muted

        def blend(col: QColor, a: float) -> QColor:
            """Pre-mix onto the background instead of asking Qt to composite.
            The raster engine's opaque path is several times faster than its
            translucent one, and everything here is a line or an arc."""
            k = max(0.0, min(1.0, a))
            return QColor(int(bg.red()   + (col.red()   - bg.red())   * k),
                          int(bg.green() + (col.green() - bg.green()) * k),
                          int(bg.blue()  + (col.blue()  - bg.blue())  * k))

        p.setBrush(Qt.BrushStyle.NoBrush)

        # 1. The atmosphere. One radial gradient doing what a stack of discs did
        #    badly: a wide, soft body of light that gives the thing presence
        #    before any detail is read. This single element decides whether the
        #    HUD looks vast or looks small, so it is drawn first and drawn big.
        # Concentrated rather than spread: a gradient reaching the outer rim
        # washes the whole disc a flat dim blue and reads as fog. Ending it at
        # two thirds leaves it a body of light with somewhere to fall off to,
        # which is what makes it look lit rather than tinted.
        lift = 1.0 + 0.55 * amp + (0.18 if self.speaking else 0.0)
        p.setPen(Qt.PenStyle.NoPen)
        for gr, a0, a1 in ((r * 0.70, 0.30, 0.0), (r * 0.34, 0.34, 0.0)):
            g = QRadialGradient(cx, cy, gr)
            g.setColorAt(0.00, blend(main, min(0.95, a0 * lift)))
            g.setColorAt(0.45, blend(main, min(0.95, a0 * lift * 0.52)))
            g.setColorAt(0.78, blend(main, min(0.95, a0 * lift * 0.18)))
            g.setColorAt(1.00, blend(main, a1))
            p.setBrush(QBrush(g))
            p.drawEllipse(QRectF(cx - gr, cy - gr, gr * 2, gr * 2))
        p.setBrush(Qt.BrushStyle.NoBrush)

        # 2. Frame marks at the corners of the whole canvas, not of the circle.
        #    They are what set the scale: the eye reads the reactor as filling
        #    the room rather than sitting in the middle of it.
        if W > 40 and H > 40:
            m, arm = min(W, H) * 0.035, min(W, H) * 0.055
            p.setPen(QPen(blend(main, 0.45), 1.4))
            for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
                x = cx + sx * (W / 2 - m)
                y = cy + sy * (H / 2 - m)
                p.drawLine(QLineF(x, y, x - sx * arm, y))
                p.drawLine(QLineF(x, y, x, y - sy * arm))

        # 3. Crosshair across the full canvas, broken around the core so it
        #    frames the reactor rather than crossing it.
        p.setPen(QPen(blend(main, 0.16), 1))
        gap = r * 0.62
        if W > 40:
            p.drawLine(QLineF(cx - W / 2, cy, cx - gap, cy))
            p.drawLine(QLineF(cx + gap, cy, cx + W / 2, cy))
        if H > 40:
            p.drawLine(QLineF(cx, cy - H / 2, cx, cy - gap))
            p.drawLine(QLineF(cx, cy + gap, cx, cy + H / 2))

        # 4. Two thin outer circles. Sparse on purpose — a dense ring reads as a
        #    grey band at this size, and restraint is what made the original
        #    look expensive.
        for rr, a in ((1.00, 0.34), (0.93, 0.16)):
            rad = r * rr
            p.setPen(QPen(blend(main, a), 1))
            p.drawEllipse(QRectF(cx - rad, cy - rad, rad * 2, rad * 2))

        # 5. Long, sparse graduations: 24 majors reaching well in from the rim,
        #    with shorter minors between them.
        major, minor = [], []
        for i in range(72):
            a = math.radians(i * 5.0)
            ca, sa = math.cos(a), math.sin(a)
            if i % 3 == 0:
                major.append(QLineF(cx + ca * r * 0.885, cy + sa * r * 0.885,
                                    cx + ca * r * 0.985, cy + sa * r * 0.985))
            else:
                minor.append(QLineF(cx + ca * r * 0.945, cy + sa * r * 0.945,
                                    cx + ca * r * 0.985, cy + sa * r * 0.985))
        p.setPen(QPen(blend(main, 0.42), 1.3))
        p.drawLines(major)
        p.setPen(QPen(blend(main, 0.18), 1))
        p.drawLines(minor)

        # 6. Sweeping arcs. Long spans, not dashes — the original's grandeur
        #    came from a few big strokes. Speed is the state: idle drifts,
        #    thinking hurries, speaking runs.
        rate = 1.0 + (1.9 if self.state in ("THINKING", "PROCESSING") else 0.0) \
                   + (1.2 if self.speaking else 0.0)
        for k, (rr, span, count, dirn, col, a, wid) in enumerate((
                (0.955, 118, 2, +1, acc,  0.75, 2.0),
                (0.845, 82,  3, -1, main, 0.38, 1.3),
                (0.760, 150, 1, +1, acc,  0.45, 1.6),
                (0.660, 64,  4, -1, main, 0.26, 1.1),
                (0.545, 128, 2, +1, main, 0.30, 1.2))):
            rad = r * rr
            p.setPen(QPen(blend(col, a), wid))
            box = QRectF(cx - rad, cy - rad, rad * 2, rad * 2)
            base = (t * rate * (9 + k * 6) * dirn) % 360.0
            for sgm in range(count):
                p.drawArc(box, int((base + sgm * (360.0 / count)) * 16),
                          int(span * 16))

        # 7. The voice, as a ring of graduations that grow with it. Kept out at
        #    a wide radius so it never crowds the middle.
        n = 60
        ring = r * 0.415
        spikes = []
        for i in range(n):
            a = math.radians(i * (360.0 / n))
            ca, sa = math.cos(a), math.sin(a)
            wob = 0.5 + 0.5 * math.sin(t * 2.3 + i * 0.42)
            idle = 0.018 + 0.012 * math.sin(t * 1.2 + i * 0.7)
            h = r * (idle + (amp * 0.20 * wob if live else 0.0))
            spikes.append(QLineF(cx + ca * ring, cy + sa * ring,
                                 cx + ca * (ring + h), cy + sa * (ring + h)))
        p.setPen(QPen(blend(acc if live else main, 0.25 + 0.5 * amp), 1.6))
        p.drawLines(spikes)

        # 8. The inner ring the name sits in.
        inner = r * 0.355
        p.setPen(QPen(blend(acc, 0.30 + 0.45 * amp), 1.5))
        p.drawEllipse(QRectF(cx - inner, cy - inner, inner * 2, inner * 2))

        # 9. The name, sized from the string rather than from the radius alone:
        #    "J.A.R.V.I.S" and a name someone renamed to "MAX" are very
        #    different widths, and a fixed fraction of r spills one of them past
        #    the ring it is supposed to sit inside.
        name = self._assistant_name or ""
        if name:
            space = max(1.0, r * 0.018)
            fsz = max(8, int(min(r * 0.105,
                                 (inner * 1.75) / max(1, len(name)) * 1.6 - space)))
            f = px_font(fsz * 1.33, QFont.Weight.Bold)
            f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, space)
            p.setFont(f)
            p.setPen(QPen(blend(qcol(C.WHITE), 0.6 + 0.4 * min(1.0, amp * 2)), 1))
            p.drawText(QRectF(cx - r, cy - fsz, r * 2, fsz * 2),
                       Qt.AlignmentFlag.AlignCenter, name)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():      # device not ready (e.g. 0-size during layout) — skip cleanly
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()

        # The backdrop is one cached pixmap, rebuilt only when the size or the
        # theme changes — so live re-theming still repaints it.
        key = (W, H, C.PRI, C.BG, C.WHITE)
        if self._grid_cache is None or self._grid_key != key:
            self._grid_cache = self._make_grid(W, H)
            self._grid_key = key
        p.drawPixmap(0, 0, self._grid_cache)

        cx, cy = W / 2, H / 2
        fw = min(W, H)
        # The state line and the waveform take the bottom of the canvas; the
        # centrepiece gets the band above them, at any window size.
        sy = min(cy + fw * 0.38, H - 74.0)
        band_t = 30.0
        band_h = max(60.0, sy - 14.0 - band_t)

        if self._web3d is not None and self.hud_style == "face":
            if not self._web3d.isVisible():
                self._sync_web3d_visibility()
        elif self.hud_style == "face" and (self._web3d is not None or self._web3d_pending):
            # WebEngine is still loading its first frame — keep area clean and avoid
            # decoding the 1.1 MB fallback PNG synchronously.
            pass
        elif self.hud_style == "face" and self._ensure_avatar() is not None:
            if getattr(self._avatar, "available", False):
                r_head = min(fw * 0.44, band_h / (self._avatar.SPAN + 0.04))
                head_cy = band_t + band_h * 0.49
            else:
                r_head = min(fw * 0.355, band_h / (self._avatar.SPAN + 0.08))
                head_cy = band_t + (band_h - self._avatar.SPAN * r_head) / 2.0 + r_head
            if self.muted:
                main = acc = qcol(C.MUTED_C)
            else:
                main = qcol(C.PRI)
                if self.speaking:
                    acc = qcol(C.ACC)
                elif self.state in ("THINKING", "PROCESSING"):
                    acc = qcol(C.ACC2)
                elif self.state == "LISTENING":
                    acc = qcol(C.ACC)
                else:
                    acc = qcol(C.PRI)
            self._avatar.paint(p, cx, head_cy, r_head, main, acc, qcol(C.BG))
        elif self._ensure_reactor() is not None:
            ext = type(self._reactor).TOP + type(self._reactor).BOTTOM
            r = min(W * 0.25, band_h / ext)
            core_cy = band_t + (band_h - ext * r) / 2.0 + type(self._reactor).TOP * r
            self._paint_core(p, cx, core_cy, r, W, band_h)
        else:
            r = min(W * 0.46, band_h / 2.0)
            self._paint_core_classic(p, cx, band_t + band_h / 2.0, r, W, band_h)

        # state line: glowing cyan crystal badge + spaced capitals between pulsing rules
        if self.muted:
            txt, col = "MUTED", qcol(C.MUTED_C)
        elif self.speaking:
            txt, col = "SPEAKING", qcol(C.ACC)
        elif self.state in ("THINKING", "PROCESSING"):
            txt, col = self.state, qcol(C.ACC2)
        elif self.state == "LISTENING":
            txt, col = "LISTENING", qcol(C.ACC)
        else:
            txt, col = str(self.state), qcol(C.PRI)
        p.setFont(px_font(13, QFont.Weight.DemiBold, spacing=5))
        tw = p.fontMetrics().horizontalAdvance(txt)
        pill_w = min(W - 40.0, tw + 56.0)
        pill_rect = QRectF(cx - pill_w / 2.0, sy - 2.0, pill_w, 26.0)
        pill_poly = chamfer(pill_rect, 8.0, ("tl", "tr", "br", "bl"))
        p.setBrush(QBrush(with_alpha(blend(col, 0.14, C.PANEL), 0.86)))
        p.setPen(QPen(with_alpha(col, 0.24), 3.0))
        p.drawPolygon(pill_poly)
        p.setPen(QPen(with_alpha(col, 0.72), 1.0))
        p.drawPolygon(pill_poly)
        p.setPen(QPen(qcol(C.WHITE) if self.state in ("LISTENING", "SPEAKING") and not self.muted else col))
        p.drawText(QRectF(0, sy, W, 22), Qt.AlignmentFlag.AlignCenter, txt)
        pulse = 0.90 if (self._blink or self.speaking or self.muted) else 0.45
        rule = min(116.0, W * 0.13)
        for sgn in (-1, 1):
            x0 = cx + sgn * (pill_w / 2.0 + 10)
            lg = QLinearGradient(x0, 0, x0 + sgn * rule, 0)
            lg.setColorAt(0.0, with_alpha(col, pulse))
            lg.setColorAt(1.0, with_alpha(col, 0.0))
            p.setPen(QPen(QBrush(lg), 1.2))
            p.drawLine(QLineF(x0, sy + 11, x0 + sgn * rule, sy + 11))

        # waveform — glowing cyan blue crystal capsules with smooth amplitude animation
        wy = sy + 46
        N = 40
        span = min(W * 0.62, 420.0)
        bw = span / N
        amp = self._amp_disp
        mid = (N - 1) / 2.0
        wx0 = cx - span / 2
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(N):
            if self.muted:
                hgt, c = 2.6, with_alpha(qcol(C.MUTED_C), 0.72)
            else:
                env = (1.0 - abs(i - mid) / mid) ** 0.65
                shimmer = 0.55 + 0.45 * math.sin(self._tick * 0.18 + i * 0.7)
                idle = 2.6 + 1.0 * math.sin(self._tick * 0.09 + i * 0.55)
                hgt = max(2.4, min(24.0, idle + amp * 21.0 * env * shimmer))
                c = (blend(qcol(C.WHITE), 0.30 + 0.40 * env, col) if amp > 0.05
                     else blend(qcol(C.ACC), 0.38 + 0.42 * env, qcol(C.PRI)))
            x = wx0 + i * bw
            w = max(2.6, min(4.2, bw - 3.0))
            rx = w * 0.5
            if not self.muted:
                p.setBrush(QBrush(with_alpha(c, 0.24 if amp > 0.06 else 0.14)))
                p.drawRoundedRect(QRectF(x - 1.2, wy - hgt * 0.65, w + 2.4, hgt * 1.3), rx + 1.2, rx + 1.2)
            p.setBrush(QBrush(c))
            p.drawRoundedRect(QRectF(x, wy - hgt * 0.5, w, hgt), rx, rx)

        p.end()   # end deterministically so the backing store never flushes an active painter
