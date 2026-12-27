"""
gui/self_healing_ui.py — Sky-blue diamond crystal Self-Healing Dashboard.

Top-level frameless opaque QDialog so the native WebGL 3D avatar can never
occlude its controls. Displays genuine scan results, repair history, and
rollback controls with zero fake progress indicators.
"""

from __future__ import annotations

import threading
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

from core.self_healing import (
    check_update_candidates, get_healing_history, rollback_repair, self_scan,
)
from gui.liquid_glass import glass_dialog_qss
from gui.style import btn_css, hud_font, mono_font
from gui.theme import C


def _color(status: str) -> str:
    s = (status or "").upper()
    if s in ("PASS", "VERIFIED"):
        return "#22c55e"
    if s in ("WARNING", "NOT_VERIFIED"):
        return "#facc15"
    if s in ("FAIL", "BLOCKED", "ROLLED_BACK"):
        return "#ef4444"
    return C.TEXT_DIM


class SelfHealingDialog(QDialog):
    closed = pyqtSignal()
    _scan_done = pyqtSignal(dict)
    _msg_ready = pyqtSignal(str)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._closing_emitted = False
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setObjectName("SelfHealingDialog")
        self.setStyleSheet(glass_dialog_qss())

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(9)

        hdr = QHBoxLayout()
        title = QLabel("🩹  AUTONOMOUS SELF-HEALING & MAINTENANCE")
        title.setFont(hud_font(12, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(title, stretch=1)
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(28, 28)
        close_btn.setStyleSheet(btn_css("dim"))
        close_btn.clicked.connect(self._close)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        bar = QHBoxLayout()
        self._summary = QLabel("Ready — click SCAN NOW to inspect MIKEY subsystems.")
        self._summary.setFont(mono_font(9))
        self._summary.setStyleSheet(f"color: {C.ACC2}; background: transparent;")
        bar.addWidget(self._summary, stretch=1)

        self._scan_btn = QPushButton("🔍  SCAN NOW")
        self._scan_btn.setFixedHeight(28)
        self._scan_btn.setStyleSheet(btn_css("primary"))
        self._scan_btn.clicked.connect(self._on_scan)
        bar.addWidget(self._scan_btn)

        for label, fn in (
            ("↩ ROLL BACK LAST", self._on_rollback_last),
            ("📦 UPDATES", self._on_updates),
            ("📜 VIEW LOGS", self._on_logs),
        ):
            b = QPushButton(label)
            b.setFixedHeight(28)
            b.setStyleSheet(btn_css("dim"))
            b.clicked.connect(fn)
            bar.addWidget(b)
        root.addLayout(bar)

        self._table = QTableWidget(0, 3)
        self._table.setHorizontalHeaderLabels(["Component", "Status", "Detail"])
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self._table, stretch=2)

        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setFont(mono_font(8))
        self._log.setFixedHeight(140)
        self._log.setStyleSheet(
            f"background: {C.DARK}; color: {C.TEXT_DIM}; border: 1px solid {C.BORDER}; border-radius: 6px; padding: 6px;"
        )
        root.addWidget(self._log)

        self._scan_done.connect(self.render_report)
        self._msg_ready.connect(self._log.setPlainText)

        last = get_healing_history().get("last_scan")
        if last:
            self.render_report(last)

    def render_report(self, report: dict) -> None:
        checks = report.get("checks") or []
        self._table.setRowCount(len(checks))
        self._summary.setText(f"Overall: {report.get('overall')}  |  Last Scan: {report.get('timestamp', 'Never')}")
        for r, c in enumerate(checks):
            self._table.setItem(r, 0, QTableWidgetItem(str(c.get("component", ""))))
            si = QTableWidgetItem(str(c.get("status", "")))
            si.setForeground(QColor(_color(str(c.get("status", "")))))
            self._table.setItem(r, 1, si)
            self._table.setItem(r, 2, QTableWidgetItem(str(c.get("detail", ""))))
        self._scan_btn.setEnabled(True)

    def _on_scan(self) -> None:
        self._scan_btn.setEnabled(False)
        self._summary.setText("Scanning MIKEY subsystems...")
        threading.Thread(target=lambda: self._scan_done.emit(self_scan()), daemon=True).start()

    def _on_rollback_last(self) -> None:
        repairs = get_healing_history().get("repairs") or []
        verified = [r for r in repairs if r.get("status") == "VERIFIED" and r.get("checkpoint_id")]
        if not verified:
            self._log.setPlainText("No verified repair checkpoints available to roll back.")
            return
        res = rollback_repair(verified[-1]["checkpoint_id"])
        self._log.setPlainText(f"Rollback result: {res}")

    def _on_updates(self) -> None:
        def _w():
            u = check_update_candidates()
            lines = [f"Installed Package Audit ({u['checked_at']}, auto_upgrade=False):"]
            lines.extend(f"  - {k}: {v}" for k, v in u["packages"].items())
            self._msg_ready.emit("\n".join(lines))
        threading.Thread(target=_w, daemon=True).start()

    def _on_logs(self) -> None:
        hist = get_healing_history()
        repairs = hist.get("repairs") or []
        diags = hist.get("diagnoses") or []
        lines = ["=== REPAIR HISTORY ==="]
        if not repairs:
            lines.append("  (none yet)")
        for r in reversed(repairs[-15:]):
            lines.append(f"  [{r.get('timestamp')}] {r.get('file')} — {r.get('status')} ({r.get('checkpoint_id')})")
        lines.append("\n=== RECENT DIAGNOSES ===")
        if not diags:
            lines.append("  (none yet)")
        for d in reversed(diags[-10:]):
            lines.append(f"  [{d.get('timestamp')}] {d.get('component')}: {d.get('category')} ({d.get('severity')}) — {d.get('recommended_action')}")
        self._log.setPlainText("\n".join(lines))

    def _close(self) -> None:
        if not self._closing_emitted:
            self._closing_emitted = True
            self.closed.emit()
        self.close()

    def reject(self) -> None:
        self._close()
