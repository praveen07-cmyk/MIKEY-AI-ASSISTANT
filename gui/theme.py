"""gui/theme.py — Palette, typography and the configuration values every part of the HUD reads.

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

if platform.system() == "Windows":
    _WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
else:
    _WIN_HIDE: dict = {}

# Qt's video backend prints the ffmpeg stream banner — codec, bitrate, the
# whole signed googlevideo URL — to the console for every stream it opens. That
# is two screenfuls per video, it looks like an error to anyone reading the log,
# and it puts a URL carrying the viewer's IP address into a terminal people
# paste into bug reports. Silenced here, before Qt initialises its logging.
# An explicit setting from the user is left alone.
os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.*=false")

from PyQt6.QtCore import (
    QEasingCurve, QLineF, QMimeData, QObject, QParallelAnimationGroup, QPointF,
    QPoint, QPropertyAnimation, QRect, QRectF, QSize, QSizeF, Qt, QTimer,
    QUrl, pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush, QColor, QConicalGradient, QDragEnterEvent, QDropEvent, QFont,
    QFontDatabase, QKeySequence, QLinearGradient, QPainter, QPainterPath,
    QPen, QPixmap, QRadialGradient, QShortcut,
)
# Video playback for the HUD. Part of PyQt6, so it costs no new dependency —
# but the multimedia plugins are a separate piece of the Qt install and can be
# absent on a stripped-down system, so a failure here disables one feature
# rather than stopping JARVIS from starting.
try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PyQt6.QtMultimediaWidgets import QGraphicsVideoItem
    HAVE_VIDEO = True
except Exception as _e:            # noqa: BLE001 - reported, never fatal
    QAudioOutput = QMediaPlayer = QGraphicsVideoItem = None
    HAVE_VIDEO = False
    print(f"[Video] playback unavailable ({_e}) — the HUD will not show video.")

from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QPushButton, QScrollArea, QSizePolicy, QSplitter,
    QGraphicsScene, QGraphicsView, QGraphicsPixmapItem,
    QStackedWidget, QTextEdit, QVBoxLayout, QWidget, QProgressBar, QSlider,
)

# Lazy-loaded so importing gui.theme does not pull in numpy (~420 ms) when the
# 3D VRM viewport is active. Call get_holo_avatar() if the fallback head is needed.
HoloAvatar = None


def get_holo_avatar():
    global HoloAvatar
    if HoloAvatar is None:
        try:
            from core.avatar import HoloAvatar as _HA
            HoloAvatar = _HA
        except Exception:      # pragma: no cover — HUD must never die over cosmetics
            return None
    return HoloAvatar


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent

BASE_DIR   = _base_dir()
CONFIG_DIR = BASE_DIR / "config"
API_FILE   = CONFIG_DIR / "api_keys.json"


def _read_full_config() -> dict:
    """Read api_keys.json config dict. Returns {} on any error."""
    try:
        return json.loads(API_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


# Single source of truth for the official app branding — window title, header,
# and status strip stay consistent everywhere.
APP_VERSION  = "AI ASSISTANT"
APP_PROTOCOL = "MIKEY"

_DEFAULT_W, _DEFAULT_H = 980, 700
_MIN_W,     _MIN_H     = 820, 580
_LEFT_W  = 148
_RIGHT_W = 340

_OS = platform.system()  # "Windows" | "Darwin" | "Linux"


class C:
    BG        = "#080d18"
    PANEL     = "#101827"
    PANEL2    = "#142238"
    BORDER    = "#1e3a5f"
    BORDER_B  = "#87ceeb"
    BORDER_A  = "#2d5d8a"
    PRI       = "#87ceeb"
    PRI_DIM   = "#4ca6d8"
    PRI_GHO   = "#0e243d"
    ACC       = "#00d9ff"
    ACC2      = "#bfefff"
    GREEN     = "#00e6b8"
    GREEN_D   = "#0b7a68"
    RED       = "#ff6b6b"
    MUTED_C   = "#e06c75"
    TEXT      = "#eaf6ff"
    TEXT_DIM  = "#6c92b4"
    TEXT_MED  = "#bfefff"
    WHITE     = "#eaf8ff"
    DARK      = "#060b14"
    BAR_BG    = "#0d1626"


# Keys tied to the accent colour — status semantics (GREEN, RED, MUTED_C) stay fixed.
_HUE_LINKED = (
    "BG", "PANEL", "PANEL2", "BORDER", "BORDER_B", "BORDER_A",
    "PRI", "PRI_DIM", "PRI_GHO", "ACC", "ACC2",
    "TEXT", "TEXT_DIM", "TEXT_MED", "WHITE", "DARK", "BAR_BG",
)
_PALETTE_DEFAULTS: dict[str, str] = {k: getattr(C, k) for k in _HUE_LINKED}

DEFAULT_UI_COLOR = _PALETTE_DEFAULTS["PRI"]


def apply_ui_accent(accent_hex: str) -> bool:
    """
    Re-derives the entire Liquid Glass palette (including ACC/ACC2 glow,
    neutral obsidian black, charcoal, silver, white, and all chromatic hues).
    Painted elements (Liquid Glass backdrop, cards, header, gauges, rings) read
    class C live on every paint; stylesheet widgets update via retheme_all_widgets().
    """
    import colorsys

    accent_hex = (accent_hex or "").strip().lower()
    if accent_hex.startswith("#") and len(accent_hex) == 4:
        accent_hex = "#" + "".join(ch * 2 for ch in accent_hex[1:])
    if not (accent_hex.startswith("#") and len(accent_hex) == 7):
        return False
    try:
        int(accent_hex[1:], 16)
    except ValueError:
        return False

    if accent_hex == _PALETTE_DEFAULTS["PRI"].lower():
        for k, v in _PALETTE_DEFAULTS.items():
            setattr(C, k, v)
        return True

    def _hsv(h: str) -> tuple[float, float, float]:
        r = int(h[1:3], 16) / 255
        g = int(h[3:5], 16) / 255
        b = int(h[5:7], 16) / 255
        return colorsys.rgb_to_hsv(r, g, b)

    base_h             = _hsv(_PALETTE_DEFAULTS["PRI"])[0]
    acc_h, acc_s, acc_v = _hsv(accent_hex)

    # Pure Black / Midnight Black / Dark Charcoal -> true obsidian neutral theme
    if acc_s < 0.08 and acc_v < 0.22:
        neutral = {
            "BG": "#030305", "DARK": "#010102", "PANEL": "#0c0c10", "PANEL2": "#16161c",
            "BAR_BG": "#09090d", "BORDER": "#262630", "BORDER_A": "#3c3c4a", "BORDER_B": "#98a2b3",
            "PRI": "#d0d5dd", "PRI_DIM": "#7d8594", "PRI_GHO": "#17191f",
            "ACC": "#e4e7ec", "ACC2": "#f2f4f7",
            "TEXT": "#f2f4f7", "TEXT_DIM": "#7f8794", "TEXT_MED": "#cbd5e1", "WHITE": "#ffffff",
        }
        for k, v in neutral.items():
            setattr(C, k, v)
        return True

    # White / Silver / Grey -> clean graphite-titanium neutral theme
    if acc_s < 0.08:
        neutral = {
            "BG": "#0c0e12", "DARK": "#08090c", "PANEL": "#151820", "PANEL2": "#1f2430",
            "BAR_BG": "#10131a", "BORDER": "#333947", "BORDER_A": "#525b70", "BORDER_B": "#e2e8f0",
            "PRI": "#e2e8f0", "PRI_DIM": "#94a3b8", "PRI_GHO": "#232834",
            "ACC": accent_hex if acc_v > 0.65 else "#cbd5e1", "ACC2": "#f8fafc",
            "TEXT": "#f8fafc", "TEXT_DIM": "#94a3b8", "TEXT_MED": "#e2e8f0", "WHITE": "#ffffff",
        }
        for k, v in neutral.items():
            setattr(C, k, v)
        return True

    dh = acc_h - base_h
    sat_scale = max(0.75, min(1.18, acc_s / 0.85)) if acc_s > 0.1 else 0.2
    for key, hex0 in _PALETTE_DEFAULTS.items():
        h, s, v = _hsv(hex0)
        new_s = min(1.0, s * sat_scale)
        # Keep text crisp and legible regardless of accent hue
        if key in ("TEXT", "WHITE"):
            new_s = min(0.16, new_s)
        elif key == "ACC":
            new_s = max(0.82, min(1.0, acc_s))
            v = max(0.88, v)
        r, g, b = colorsys.hsv_to_rgb((h + dh) % 1.0, new_s, v)
        setattr(C, key, "#{:02x}{:02x}{:02x}".format(
            int(r * 255 + 0.5), int(g * 255 + 0.5), int(b * 255 + 0.5)))
    return True


def current_palette() -> dict[str, str]:
    """A snapshot of the accent-linked colours currently on class C."""
    return {k: getattr(C, k) for k in _HUE_LINKED}


def retheme_all_widgets(old: dict[str, str], new: dict[str, str]) -> None:
    """
    LIVE full theme change. Replaces the old palette colours (case-insensitively)
    in EVERY widget's stylesheet across the app and forces a clean repaint.
    """
    mapping: dict[str, str] = {}
    for k in old:
        o = old[k].lower()
        n = new.get(k, old[k]).lower()
        if o != n:
            mapping[o] = n
            mapping[o.upper()] = n
    if not mapping:
        return
    app = QApplication.instance()
    if app is None:
        return
    for w in app.allWidgets():
        try:
            ss = w.styleSheet()
            if ss:
                s2 = ss
                for o, n in mapping.items():
                    if o in s2:
                        s2 = s2.replace(o, n)
                if s2 != ss:
                    w.setStyleSheet(s2)
            w.update()
        except Exception:
            pass


def qcol(h: str, a: int = 255) -> QColor:
    c = QColor(h); c.setAlpha(a); return c

