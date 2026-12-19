"""
gui/security_ui.py — Sky-blue diamond crystal UI for MIKEY Owner-Only Security.

All colours come from `gui.theme.C` and fonts from `gui.style` so the app's
sky-blue diamond crystal theme and live re-theme stay intact.
Biometric capture (voice / webcam) happens strictly in RAM on worker threads
and raw recordings/frames are discarded immediately — never saved to disk.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QProgressBar, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from core.owner_security import (
    DENIED_RESPONSE,
    FaceVerifier,
    OwnerSecurityManager,
)
from gui.style import btn_css, hud_font, mono_font, px_font
from gui.theme import BASE_DIR, C


def _load_logo_pixmap(size: int = 44) -> Optional[QPixmap]:
    for name in ("mikey_logo.png", "mikey_avatar.png"):
        p = BASE_DIR / "config" / name
        if p.exists():
            pm = QPixmap(str(p))
            if not pm.isNull():
                return pm.scaled(
                    size, size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
    return None


def _record_ram_audio(seconds: float = 2.6, sample_rate: int = 16000) -> Optional[np.ndarray]:
    """Record a short mono int16 snippet purely into RAM (never saved to disk)."""
    try:
        import sounddevice as sd
        frames = int(seconds * sample_rate)
        data = sd.rec(frames, samplerate=sample_rate, channels=1, dtype="int16")
        sd.wait()
        return data.reshape(-1).copy()
    except Exception:
        return None


def _panel_css() -> str:
    return (
        f"background: {C.PANEL};"
        f"border: 2px solid {C.BORDER_B};"
        f"border-radius: 10px;"
    )


def _input_css() -> str:
    return (
        f"QLineEdit {{ background: {C.DARK}; color: {C.TEXT}; "
        f"border: 1px solid {C.BORDER_A}; border-radius: 5px; padding: 6px 10px; }}"
        f"QLineEdit:focus {{ border: 1px solid {C.PRI}; }}"
    )


def _combo_css() -> str:
    return (
        f"QComboBox {{ background: {C.DARK}; color: {C.TEXT}; "
        f"border: 1px solid {C.BORDER_A}; border-radius: 5px; padding: 4px 8px; }}"
        f"QComboBox QAbstractItemView {{ background: {C.PANEL2}; color: {C.TEXT}; "
        f"selection-background-color: {C.PRI_GHO}; }}"
    )


def _checkbox_css() -> str:
    return (
        f"QCheckBox {{ color: {C.TEXT}; spacing: 8px; background: transparent; }}"
        f"QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {C.BORDER_B}; "
        f"border-radius: 3px; background: {C.DARK}; }}"
        f"QCheckBox::indicator:checked {{ background: {C.PRI}; border-color: {C.ACC}; }}"
    )


# ── Unauthorized Access Warning Banner ───────────────────────────────────────

class UnauthorizedBanner(QFrame):
    """Compact high-visibility warning banner shown on unauthorized attempts."""

    dismissed = pyqtSignal()

    def __init__(self, detail: str = "", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("UnauthorizedBanner")
        self.setStyleSheet(
            f"#UnauthorizedBanner {{ background: {C.PANEL}; "
            f"border: 1px solid {C.RED}; border-radius: 8px; }}"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 10, 8)
        lay.setSpacing(10)

        icon = QLabel("⚠")
        icon.setFont(hud_font(14, QFont.Weight.Bold))
        icon.setStyleSheet(f"color: {C.RED}; background: transparent; border: none;")
        lay.addWidget(icon)

        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        title = QLabel("UNAUTHORIZED ACCESS BLOCKED")
        title.setFont(px_font(11, QFont.Weight.Bold, spacing=1.4))
        title.setStyleSheet(f"color: {C.RED}; background: transparent; border: none;")
        text_col.addWidget(title)

        msg = QLabel(DENIED_RESPONSE + (f"  ({detail})" if detail else ""))
        msg.setFont(mono_font(9))
        msg.setWordWrap(True)
        msg.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
        text_col.addWidget(msg)
        lay.addLayout(text_col, stretch=1)

        btn_x = QPushButton("✕")
        btn_x.setFixedSize(26, 26)
        btn_x.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_x.setStyleSheet(btn_css("dim"))
        btn_x.clicked.connect(self.dismissed.emit)
        lay.addWidget(btn_x)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.dismissed.emit)
        self._timer.start(8000)


# ── Owner Lock Screen Overlay ────────────────────────────────────────────────

class OwnerLockOverlay(QDialog):
    """Top-level opaque lock screen modal matching the sky-blue diamond crystal theme.

    Implemented as a frameless QDialog so native WebGL/Chromium surfaces
    (QWebEngineView 3D anime character) can never render on top of it."""

    unlocked = pyqtSignal()
    _verify_done = pyqtSignal(bool, str, str)  # (ok, status, message)

    def __init__(self, manager: OwnerSecurityManager, reason: str = "", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.mgr = manager
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setObjectName("OwnerLockOverlay")
        self.setStyleSheet(f"#OwnerLockOverlay {{ background: {C.DARK}; border: 2px solid {C.BORDER_B}; }}")
        self._busy = False
        self._recovery_mode = False

        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card = QFrame()
        card.setObjectName("LockCard")
        card.setFixedWidth(430)
        card.setStyleSheet(f"#LockCard {{ {_panel_css()} }}")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(24, 22, 24, 20)
        lay.setSpacing(10)

        # Header with custom MIKEY logo
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        pm = _load_logo_pixmap(44)
        if pm is not None:
            logo_lbl = QLabel()
            logo_lbl.setPixmap(pm)
            logo_lbl.setStyleSheet("background: transparent; border: none;")
            hdr.addWidget(logo_lbl)
        tcol = QVBoxLayout()
        tcol.setSpacing(1)
        title = QLabel("MIKEY LOCKED")
        title.setFont(hud_font(15, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        tcol.addWidget(title)
        sub = QLabel("OWNER-ONLY SECURITY ACTIVE")
        sub.setFont(px_font(10, QFont.Weight.DemiBold, spacing=1.6))
        sub.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        tcol.addWidget(sub)
        hdr.addLayout(tcol, stretch=1)
        lay.addLayout(hdr)

        self._reason_lbl = QLabel(reason or "Verify owner identity to access MIKEY.")
        self._reason_lbl.setWordWrap(True)
        self._reason_lbl.setFont(mono_font(9))
        self._reason_lbl.setStyleSheet(
            f"color: {C.ACC2}; background: {C.PRI_GHO}; "
            f"border: 1px solid {C.BORDER_A}; border-radius: 6px; padding: 7px 10px;"
        )
        lay.addWidget(self._reason_lbl)

        # PIN entry
        self._pin_input = QLineEdit()
        self._pin_input.setPlaceholderText("Enter Owner PIN / Passphrase")
        self._pin_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._pin_input.setFont(mono_font(11))
        self._pin_input.setStyleSheet(_input_css())
        self._pin_input.returnPressed.connect(self._on_pin_unlock)
        lay.addWidget(self._pin_input)

        # Recovery inputs (hidden unless recovery mode)
        self._rk_input = QLineEdit()
        self._rk_input.setPlaceholderText("Recovery Key (MIKEY-XXXX-XXXX-XXXX)")
        self._rk_input.setFont(mono_font(10))
        self._rk_input.setStyleSheet(_input_css())
        self._rk_input.hide()
        lay.addWidget(self._rk_input)

        self._new_pin_input = QLineEdit()
        self._new_pin_input.setPlaceholderText("New Owner PIN / Passphrase (min 4 chars)")
        self._new_pin_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._new_pin_input.setFont(mono_font(10))
        self._new_pin_input.setStyleSheet(_input_css())
        self._new_pin_input.hide()
        lay.addWidget(self._new_pin_input)

        self._unlock_btn = QPushButton("🔓  UNLOCK WITH OWNER PIN")
        self._unlock_btn.setFixedHeight(34)
        self._unlock_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._unlock_btn.setFont(px_font(11, QFont.Weight.Bold, spacing=1.2))
        self._unlock_btn.setStyleSheet(btn_css("primary"))
        self._unlock_btn.clicked.connect(self._on_pin_unlock)
        lay.addWidget(self._unlock_btn)

        # Biometric buttons
        bio_row = QHBoxLayout()
        bio_row.setSpacing(8)

        self._voice_btn = QPushButton("🎙  VOICE VERIFY")
        self._voice_btn.setFixedHeight(32)
        self._voice_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._voice_btn.setFont(px_font(10, QFont.Weight.DemiBold, spacing=1.0))
        self._voice_btn.setStyleSheet(btn_css("dim"))
        self._voice_btn.clicked.connect(self._on_voice_verify)
        self._voice_btn.setVisible(self.mgr.is_voice_auth_active())
        bio_row.addWidget(self._voice_btn)

        self._face_btn = QPushButton("◉  FACE VERIFY")
        self._face_btn.setFixedHeight(32)
        self._face_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._face_btn.setFont(px_font(10, QFont.Weight.DemiBold, spacing=1.0))
        self._face_btn.setStyleSheet(btn_css("dim"))
        self._face_btn.clicked.connect(self._on_face_verify)
        self._face_btn.setVisible(self.mgr.is_face_auth_active())
        bio_row.addWidget(self._face_btn)

        if self.mgr.is_voice_auth_active() or self.mgr.is_face_auth_active():
            lay.addLayout(bio_row)

        self._status_lbl = QLabel("")
        self._status_lbl.setWordWrap(True)
        self._status_lbl.setFont(mono_font(9))
        self._status_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        lay.addWidget(self._status_lbl)

        self._recover_toggle = QPushButton("Forgot PIN? Use Owner Recovery Key")
        self._recover_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._recover_toggle.setFont(mono_font(8))
        self._recover_toggle.setStyleSheet(
            f"QPushButton {{ color: {C.PRI}; background: transparent; border: none; text-align: left; }}"
            f"QPushButton:hover {{ color: {C.ACC}; }}"
        )
        self._recover_toggle.clicked.connect(self._toggle_recovery)
        lay.addWidget(self._recover_toggle)

        note = QLabel("Biometric checks are not 100% foolproof — PIN/Passphrase remains the primary root credential.")
        note.setWordWrap(True)
        note.setFont(mono_font(8))
        note.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        lay.addWidget(note)

        outer.addWidget(card)
        self._verify_done.connect(self._on_verify_done)

    def set_reason(self, reason: str, unauthorized: bool = False) -> None:
        color = C.RED if unauthorized else C.ACC2
        border = C.RED if unauthorized else C.BORDER_A
        self._reason_lbl.setText(reason)
        self._reason_lbl.setStyleSheet(
            f"color: {color}; background: {C.PRI_GHO}; "
            f"border: 1px solid {border}; border-radius: 6px; padding: 7px 10px;"
        )

    def _toggle_recovery(self) -> None:
        self._recovery_mode = not self._recovery_mode
        self._pin_input.setVisible(not self._recovery_mode)
        self._rk_input.setVisible(self._recovery_mode)
        self._new_pin_input.setVisible(self._recovery_mode)
        if self._recovery_mode:
            self._unlock_btn.setText("🔑  RECOVER & RESET PIN")
            self._recover_toggle.setText("← Back to PIN Unlock")
        else:
            self._unlock_btn.setText("🔓  UNLOCK WITH OWNER PIN")
            self._recover_toggle.setText("Forgot PIN? Use Owner Recovery Key")

    def _on_pin_unlock(self) -> None:
        if self._busy:
            return
        if self._recovery_mode:
            rk = self._rk_input.text().strip()
            new_pin = self._new_pin_input.text()
            res, next_rk = self.mgr.verify_recovery_key(rk, new_pin)
            if res.ok:
                self._status_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent; border: none;")
                self._status_lbl.setText(f"Recovered! New Recovery Key (SAVE THIS): {next_rk}")
                QTimer.singleShot(4500, self.unlocked.emit)
            else:
                self._status_lbl.setStyleSheet(f"color: {C.RED}; background: transparent; border: none;")
                self._status_lbl.setText(res.message)
                self.set_reason(res.message, unauthorized=True)
            return

        pin = self._pin_input.text()
        self._pin_input.clear()
        res = self.mgr.verify_pin(pin)
        if res.ok:
            self.unlocked.emit()
        else:
            self._status_lbl.setStyleSheet(f"color: {C.RED}; background: transparent; border: none;")
            self._status_lbl.setText(res.message)
            self.set_reason(res.message, unauthorized=(res.status == "denied"))

    def _on_voice_verify(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._status_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        self._status_lbl.setText("Listening locally for 2.6s... (not saved or uploaded)")

        def _work():
            audio = _record_ram_audio(seconds=2.6, sample_rate=16000)
            if audio is None:
                self._verify_done.emit(False, "error", "Could not access microphone.")
                return
            res = self.mgr.verify_voice_sample(audio, sample_rate=16000, unlock_on_match=True)
            del audio
            self._verify_done.emit(res.ok, res.status, f"{res.message} (conf: {res.confidence:.0%})")

        threading.Thread(target=_work, daemon=True, name="sec-voice-verify").start()

    def _on_face_verify(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._status_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        self._status_lbl.setText("Checking camera locally... (no footage recorded or saved)")

        def _work():
            frames = FaceVerifier.capture_frames_webcam(count=4)
            if not frames:
                self._verify_done.emit(False, "error", "Could not access webcam.")
                return
            best = None
            for f in frames:
                res = self.mgr.verify_face_frame(f, unlock_on_match=True)
                best = res
                if res.ok:
                    break
            frames.clear()
            if best is None:
                self._verify_done.emit(False, "error", "No frames captured.")
                return
            self._verify_done.emit(best.ok, best.status, f"{best.message} (conf: {best.confidence:.0%})")

        threading.Thread(target=_work, daemon=True, name="sec-face-verify").start()

    def _on_verify_done(self, ok: bool, status: str, msg: str) -> None:
        self._busy = False
        if ok:
            self._status_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent; border: none;")
            self._status_lbl.setText(msg)
            self.unlocked.emit()
        else:
            color = C.RED if status in ("denied", "replay_suspected", "locked") else C.ACC2
            self._status_lbl.setStyleSheet(f"color: {color}; background: transparent; border: none;")
            self._status_lbl.setText(msg)
            if status in ("denied", "replay_suspected"):
                self.set_reason(msg, unauthorized=True)


# ── Owner Security Settings & Enrollment Overlay ─────────────────────────────

class OwnerSecurityOverlay(QDialog):
    """Top-level opaque Owner Security Settings modal (protected by owner auth).

    Implemented as a frameless QDialog so native WebGL/Chromium surfaces
    (QWebEngineView 3D anime character) can never paint over its controls."""

    closed = pyqtSignal()
    lock_requested = pyqtSignal()
    _bg_msg = pyqtSignal(bool, str)
    _bg_progress = pyqtSignal(int, str)

    def __init__(self, manager: OwnerSecurityManager, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.mgr = manager
        self._closing_emitted = False
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.FramelessWindowHint
        )
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setObjectName("OwnerSecurityOverlay")
        self.setStyleSheet(
            f"#OwnerSecurityOverlay {{ {_panel_css()} }}"
            f"QScrollBar:vertical {{ background: {C.DARK}; width: 8px; border-radius: 4px; }}"
            f"QScrollBar::handle:vertical {{ background: {C.BORDER_B}; min-height: 24px; border-radius: 4px; }}"
            f"QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}"
        )
        self._busy = False

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(8)

        # Header
        hdr = QHBoxLayout()
        pm = _load_logo_pixmap(28)
        if pm is not None:
            l = QLabel()
            l.setPixmap(pm)
            l.setStyleSheet("background: transparent; border: none;")
            hdr.addWidget(l)
        title = QLabel("🛡  OWNER SECURITY & AUTHENTICATION")
        title.setFont(hud_font(12, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        hdr.addWidget(title, stretch=1)
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(28, 28)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(btn_css("dim"))
        close_btn.clicked.connect(self._close)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        # Scroll body
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("background: transparent; border: none;")
        body_w = QWidget()
        body_w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(body_w)
        lay.setContentsMargins(2, 2, 6, 2)
        lay.setSpacing(9)
        scroll.setWidget(body_w)
        root.addWidget(scroll, stretch=1)

        # Status summary
        self._summary_lbl = QLabel("")
        self._summary_lbl.setWordWrap(True)
        self._summary_lbl.setFont(mono_font(9))
        self._summary_lbl.setStyleSheet(
            f"color: {C.ACC2}; background: {C.PRI_GHO}; "
            f"border: 1px solid {C.BORDER_A}; border-radius: 6px; padding: 7px 10px;"
        )
        lay.addWidget(self._summary_lbl)

        # Section: Owner PIN Setup / Update
        pin_hdr = QLabel("1. OWNER PIN / PASSPHRASE (REQUIRED FOR OWNER CONTROL)")
        pin_hdr.setFont(px_font(10, QFont.Weight.Bold, spacing=1.2))
        pin_hdr.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        lay.addWidget(pin_hdr)

        self._cur_pin = QLineEdit()
        self._cur_pin.setPlaceholderText("Current Owner PIN (required if already set)")
        self._cur_pin.setEchoMode(QLineEdit.EchoMode.Password)
        self._cur_pin.setStyleSheet(_input_css())
        lay.addWidget(self._cur_pin)

        pin_row = QHBoxLayout()
        self._new_pin = QLineEdit()
        self._new_pin.setPlaceholderText("New Owner PIN / Passphrase (min 4 chars)")
        self._new_pin.setEchoMode(QLineEdit.EchoMode.Password)
        self._new_pin.setStyleSheet(_input_css())
        pin_row.addWidget(self._new_pin, stretch=1)
        pin_btn = QPushButton("SAVE PIN")
        pin_btn.setFixedHeight(32)
        pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        pin_btn.setStyleSheet(btn_css("primary"))
        pin_btn.clicked.connect(self._on_save_pin)
        pin_row.addWidget(pin_btn)
        lay.addLayout(pin_row)

        self._recovery_out = QLineEdit()
        self._recovery_out.setReadOnly(True)
        self._recovery_out.setPlaceholderText("One-time Recovery Key will appear here after saving PIN")
        self._recovery_out.setStyleSheet(_input_css())
        self._recovery_out.hide()
        lay.addWidget(self._recovery_out)

        # Section: Security toggles
        opt_hdr = QLabel("2. AUTHENTICATION SETTINGS")
        opt_hdr.setFont(px_font(10, QFont.Weight.Bold, spacing=1.2))
        opt_hdr.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        lay.addWidget(opt_hdr)

        self._chk_voice = QCheckBox("Enable Owner Voice Authentication (local speaker recognition)")
        self._chk_voice.setStyleSheet(_checkbox_css())
        self._chk_voice.toggled.connect(self._on_save_toggles)
        lay.addWidget(self._chk_voice)

        self._chk_face = QCheckBox("Enable Face Authentication (local webcam — never recorded/saved)")
        self._chk_face.setStyleSheet(_checkbox_css())
        self._chk_face.toggled.connect(self._on_save_toggles)
        lay.addWidget(self._chk_face)

        self._chk_autolock = QCheckBox("Enable Auto Lock (locks on Windows lock or idle timeout)")
        self._chk_autolock.setStyleSheet(_checkbox_css())
        self._chk_autolock.toggled.connect(self._on_save_toggles)
        lay.addWidget(self._chk_autolock)

        sens_row = QHBoxLayout()
        sens_lbl = QLabel("Authentication Sensitivity:")
        sens_lbl.setFont(mono_font(9))
        sens_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
        sens_row.addWidget(sens_lbl)
        self._cmb_sens = QComboBox()
        self._cmb_sens.addItems(["low", "medium", "high"])
        self._cmb_sens.setStyleSheet(_combo_css())
        self._cmb_sens.currentTextChanged.connect(self._on_save_toggles)
        sens_row.addWidget(self._cmb_sens)

        idle_lbl = QLabel("  Idle Auto-Lock (min):")
        idle_lbl.setFont(mono_font(9))
        idle_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
        sens_row.addWidget(idle_lbl)
        self._cmb_idle = QComboBox()
        self._cmb_idle.addItems(["1", "3", "5", "10", "15", "30", "0"])
        self._cmb_idle.setStyleSheet(_combo_css())
        self._cmb_idle.currentTextChanged.connect(self._on_save_toggles)
        sens_row.addWidget(self._cmb_idle)
        lay.addLayout(sens_row)

        # Section: Biometric Enrollment
        bio_hdr = QLabel("3. BIOMETRIC REGISTRATION (LOCAL ENCRYPTED VAULT ONLY)")
        bio_hdr.setFont(px_font(10, QFont.Weight.Bold, spacing=1.2))
        bio_hdr.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        lay.addWidget(bio_hdr)

        bio_btns = QHBoxLayout()
        self._btn_reg_voice = QPushButton("🎙  REGISTER / UPDATE VOICE")
        self._btn_reg_voice.setFixedHeight(32)
        self._btn_reg_voice.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_reg_voice.setStyleSheet(btn_css("primary"))
        self._btn_reg_voice.clicked.connect(self._on_register_voice)
        bio_btns.addWidget(self._btn_reg_voice)

        self._btn_reg_face = QPushButton("◉  REGISTER / UPDATE FACE")
        self._btn_reg_face.setFixedHeight(32)
        self._btn_reg_face.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_reg_face.setStyleSheet(btn_css("primary"))
        self._btn_reg_face.clicked.connect(self._on_register_face)
        bio_btns.addWidget(self._btn_reg_face)
        lay.addLayout(bio_btns)

        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setFixedHeight(8)
        self._progress.setTextVisible(False)
        self._progress.setStyleSheet(
            f"QProgressBar {{ background: {C.BAR_BG}; border: 1px solid {C.BORDER}; border-radius: 4px; }}"
            f"QProgressBar::chunk {{ background: {C.PRI}; border-radius: 3px; }}"
        )
        self._progress.hide()
        lay.addWidget(self._progress)

        self._msg_lbl = QLabel("")
        self._msg_lbl.setWordWrap(True)
        self._msg_lbl.setFont(mono_font(9))
        self._msg_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        lay.addWidget(self._msg_lbl)

        # Section: Lock / Reset
        act_hdr = QLabel("4. LOCK & RESET")
        act_hdr.setFont(px_font(10, QFont.Weight.Bold, spacing=1.2))
        act_hdr.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        lay.addWidget(act_hdr)

        act_row = QHBoxLayout()
        lock_btn = QPushButton("🔒  LOCK MIKEY NOW")
        lock_btn.setFixedHeight(32)
        lock_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        lock_btn.setStyleSheet(btn_css("dim"))
        lock_btn.clicked.connect(self._on_lock_now)
        act_row.addWidget(lock_btn)

        reset_btn = QPushButton("↺  RESET OWNER AUTH")
        reset_btn.setFixedHeight(32)
        reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_btn.setStyleSheet(btn_css("dim"))
        reset_btn.clicked.connect(self._on_reset_auth)
        act_row.addWidget(reset_btn)
        lay.addLayout(act_row)

        disc = QLabel(
            "Privacy & Security Notice: Voiceprints and face descriptors are stored encrypted in "
            "config/owner_security.enc on this device only. Raw webcam footage and voice recordings "
            "are never saved or uploaded. Biometric recognition is NOT 100% foolproof and is paired "
            "with your Owner PIN/Passphrase and recovery key."
        )
        disc.setWordWrap(True)
        disc.setFont(mono_font(8))
        disc.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        lay.addWidget(disc)

        self._bg_msg.connect(self._on_bg_msg)
        self._bg_progress.connect(self._on_bg_progress)
        self._loading = True
        self._refresh()
        self._loading = False

    def _refresh(self) -> None:
        st = self.mgr.get_status()
        self._chk_voice.setChecked(st["voice_auth_enabled"])
        self._chk_face.setChecked(st["face_auth_enabled"])
        self._chk_autolock.setChecked(st["auto_lock_enabled"])
        idx = self._cmb_sens.findText(st["sensitivity"])
        if idx >= 0:
            self._cmb_sens.setCurrentIndex(idx)
        idle_s = str(st["auto_lock_minutes"])
        i2 = self._cmb_idle.findText(idle_s)
        if i2 >= 0:
            self._cmb_idle.setCurrentIndex(i2)

        v_str = "ENROLLED" if st["voice_enrolled"] else "NOT SET"
        f_str = "ENROLLED" if st["face_enrolled"] else "NOT SET"
        p_str = "SET" if st["configured"] else "NOT SET"
        self._summary_lbl.setText(
            f"Status: {st['status_label']}   |   PIN: {p_str}   |   "
            f"Voiceprint: {v_str}   |   Face: {f_str}"
        )

    def _require_unlocked_or_msg(self) -> bool:
        if self.mgr.is_configured() and self.mgr.is_locked():
            self._set_msg(False, "MIKEY is locked. Unlock with your Owner PIN first to modify security settings.")
            return False
        return True

    def _set_msg(self, ok: bool, msg: str) -> None:
        self._msg_lbl.setStyleSheet(
            f"color: {C.GREEN if ok else C.RED}; background: transparent; border: none;"
        )
        self._msg_lbl.setText(msg)

    def _on_save_pin(self) -> None:
        res, rk = self.mgr.setup_owner_pin(self._new_pin.text(), self._cur_pin.text())
        self._cur_pin.clear()
        self._new_pin.clear()
        self._set_msg(res.ok, res.message)
        if res.ok and rk:
            self._recovery_out.setText(rk)
            self._recovery_out.show()
            self._set_msg(True, "Owner PIN saved! Copy and keep your one-time Recovery Key shown above safely.")
        self._refresh()

    def _on_save_toggles(self) -> None:
        if getattr(self, "_loading", False):
            return
        if not self._require_unlocked_or_msg():
            self._loading = True
            self._refresh()
            self._loading = False
            return
        from memory.config_manager import (
            save_owner_auth_sensitivity,
            save_owner_auto_lock_enabled,
            save_owner_auto_lock_minutes,
            save_owner_face_auth_enabled,
            save_owner_voice_auth_enabled,
        )
        save_owner_voice_auth_enabled(self._chk_voice.isChecked())
        save_owner_face_auth_enabled(self._chk_face.isChecked())
        save_owner_auto_lock_enabled(self._chk_autolock.isChecked())
        save_owner_auth_sensitivity(self._cmb_sens.currentText())
        try:
            save_owner_auto_lock_minutes(int(self._cmb_idle.currentText()))
        except ValueError:
            pass
        self._set_msg(True, "Security settings saved.")
        self._refresh()

    def _on_register_voice(self) -> None:
        if self._busy or not self._require_unlocked_or_msg():
            return
        self._busy = True
        self._progress.show()
        self._progress.setValue(5)
        self._set_msg(True, "Speak naturally for 3 short samples (held in RAM only)...")

        def _work():
            samples = []
            for i in range(3):
                self._bg_progress.emit(10 + i * 28, f"Recording owner voice sample {i + 1}/3... speak normally")
                arr = _record_ram_audio(seconds=2.8, sample_rate=16000)
                if arr is not None:
                    samples.append(arr)
                time.sleep(0.25)
            self._bg_progress.emit(95, "Extracting encrypted speaker embedding...")
            res = self.mgr.enroll_voice(samples, sample_rate=16000)
            samples.clear()
            self._bg_msg.emit(res.ok, res.message)

        threading.Thread(target=_work, daemon=True, name="sec-voice-enroll").start()

    def _on_register_face(self) -> None:
        if self._busy or not self._require_unlocked_or_msg():
            return
        self._busy = True
        self._progress.show()
        self._progress.setValue(10)
        self._set_msg(True, "Look directly at your webcam... (frames processed in RAM, never saved)")

        def _work():
            self._bg_progress.emit(40, "Capturing face frames locally...")
            frames = FaceVerifier.capture_frames_webcam(count=6)
            self._bg_progress.emit(85, "Computing encrypted face template...")
            res = self.mgr.enroll_face(frames)
            frames.clear()
            self._bg_msg.emit(res.ok, res.message)

        threading.Thread(target=_work, daemon=True, name="sec-face-enroll").start()

    def _on_bg_progress(self, pct: int, msg: str) -> None:
        self._progress.setValue(pct)
        self._msg_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        self._msg_lbl.setText(msg)

    def _on_bg_msg(self, ok: bool, msg: str) -> None:
        self._busy = False
        self._progress.setValue(100 if ok else 0)
        self._set_msg(ok, msg)
        self._refresh()

    def _on_lock_now(self) -> None:
        if not self.mgr.is_configured():
            self._set_msg(False, "Set an Owner PIN first before locking MIKEY.")
            return
        self.mgr.lock("Locked manually by owner.")
        self.lock_requested.emit()
        self._close()

    def _on_reset_auth(self) -> None:
        cred = self._cur_pin.text().strip()
        if not cred and self.mgr.is_configured():
            self._set_msg(False, "Enter your Current Owner PIN (or Recovery Key) in the top box to reset.")
            return
        is_rk = cred.upper().startswith("MIKEY-")
        res = self.mgr.reset_auth(cred, is_recovery=is_rk)
        self._cur_pin.clear()
        self._set_msg(res.ok, res.message)
        self._refresh()

    def _close(self) -> None:
        if not self._closing_emitted:
            self._closing_emitted = True
            self.closed.emit()
        self.accept()

    def closeEvent(self, event) -> None:
        if not self._closing_emitted:
            self._closing_emitted = True
            self.closed.emit()
        super().closeEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._close()
            return
        super().keyPressEvent(event)
