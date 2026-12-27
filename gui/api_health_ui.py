"""
gui/api_health_ui.py — Sky-blue diamond crystal API Health Monitor Dashboard.

Top-level frameless opaque QDialog so native WebGL (3D anime avatar) can never
render over its controls. Never displays excluded providers (e.g. ElevenLabs)
and never displays secrets.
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

from core.api_health_monitor import APIHealthMonitor, is_excluded
from gui.liquid_glass import glass_dialog_qss
from gui.style import btn_css, hud_font, mono_font
from gui.theme import C


def _status_color(status: str) -> str:
    s = (status or "").strip().lower()
    if s == "healthy":
        return "#22c55e"   # Green
    if s == "warning":
        return "#facc15"   # Yellow
    if s == "failed":
        return "#ef4444"   # Red
    return C.TEXT_DIM


class APIHealthDialog(QDialog):
    """Dashboard showing API status, expiry warnings, recovery steps & history."""

    closed = pyqtSignal()
    _bg_results = pyqtSignal(list)

    def __init__(self, monitor: APIHealthMonitor, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.monitor = monitor
        self._closing_emitted = False
        self._rows: list[dict] = []

        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setObjectName("APIHealthDialog")
        self.setStyleSheet(glass_dialog_qss())

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(9)

        # Header
        hdr = QHBoxLayout()
        title = QLabel("🩺  API HEALTH & EXPIRY MONITOR")
        title.setFont(hud_font(12, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        hdr.addWidget(title, stretch=1)
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(28, 28)
        close_btn.setStyleSheet(btn_css("dim"))
        close_btn.clicked.connect(self._close)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        # Summary + Action buttons
        bar = QHBoxLayout()
        self._summary_lbl = QLabel("Ready — click Check All APIs to refresh.")
        self._summary_lbl.setFont(mono_font(9))
        self._summary_lbl.setStyleSheet(f"color: {C.ACC2}; background: transparent;")
        bar.addWidget(self._summary_lbl, stretch=1)

        self._check_all_btn = QPushButton("↻  CHECK ALL APIs")
        self._check_all_btn.setFixedHeight(28)
        self._check_all_btn.setStyleSheet(btn_css("primary"))
        self._check_all_btn.clicked.connect(self._on_check_all)
        bar.addWidget(self._check_all_btn)

        self._retry_btn = QPushButton("⚡  RETRY SELECTED")
        self._retry_btn.setFixedHeight(28)
        self._retry_btn.setStyleSheet(btn_css("dim"))
        self._retry_btn.clicked.connect(self._on_retry_selected)
        bar.addWidget(self._retry_btn)
        root.addLayout(bar)

        # Status table
        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels([
            "Provider", "Status", "Last Checked", "Last Successful Check",
        ])
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemSelectionChanged.connect(self._show_selected_detail)
        root.addWidget(self._table, stretch=2)

        # Detail panel
        dlbl = QLabel("Provider Details & Recovery Steps:")
        dlbl.setFont(mono_font(9))
        dlbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        root.addWidget(dlbl)

        self._detail = QTextEdit()
        self._detail.setReadOnly(True)
        self._detail.setFont(mono_font(9))
        self._detail.setFixedHeight(105)
        self._detail.setStyleSheet(
            f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER_A}; border-radius: 6px; padding: 6px;"
        )
        root.addWidget(self._detail)

        # History panel
        hlbl = QLabel("Recent API Issue History:")
        hlbl.setFont(mono_font(9))
        hlbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        root.addWidget(hlbl)

        self._history_view = QTextEdit()
        self._history_view.setReadOnly(True)
        self._history_view.setFont(mono_font(8))
        self._history_view.setFixedHeight(110)
        self._history_view.setStyleSheet(
            f"background: {C.DARK}; color: {C.TEXT_DIM}; border: 1px solid {C.BORDER}; border-radius: 6px; padding: 6px;"
        )
        root.addWidget(self._history_view)

        self._bg_results.connect(self.populate_results)
        self.populate_results(self.monitor.get_results())

    def populate_results(self, results: list[dict]) -> None:
        """Render non-excluded provider rows and issue history."""
        filtered = [r for r in (results or []) if not is_excluded(str(r.get("id") or ""))]
        self._rows = filtered
        self._table.setRowCount(len(filtered))

        healthy = sum(1 for r in filtered if r.get("status") == "Healthy")
        warn = sum(1 for r in filtered if r.get("status") == "Warning")
        fail = sum(1 for r in filtered if r.get("status") == "Failed")
        self._summary_lbl.setText(
            f"Monitored: {len(filtered)}  |  Healthy: {healthy}  |  Warning: {warn}  |  Failed: {fail}"
        )

        for row, r in enumerate(filtered):
            p_item = QTableWidgetItem(str(r.get("name") or r.get("id") or ""))
            s_text = str(r.get("status") or "Unknown")
            s_item = QTableWidgetItem(s_text)
            s_item.setForeground(QColor(_status_color(s_text)))
            lc_item = QTableWidgetItem(str(r.get("last_checked") or "Never"))
            ls_item = QTableWidgetItem(str(r.get("last_success") or "Never"))
            self._table.setItem(row, 0, p_item)
            self._table.setItem(row, 1, s_item)
            self._table.setItem(row, 2, lc_item)
            self._table.setItem(row, 3, ls_item)

        if filtered:
            self._table.selectRow(0)
            self._show_selected_detail()
        else:
            self._detail.setPlainText("No checks completed yet. Click 'CHECK ALL APIs'.")

        self._refresh_history()
        self._check_all_btn.setEnabled(True)
        self._retry_btn.setEnabled(True)

    def _show_selected_detail(self) -> None:
        row = self._table.currentRow()
        if row < 0 or row >= len(self._rows):
            return
        r = self._rows[row]
        lines = [
            f"Provider       : {r.get('name')} ({r.get('id')})",
            f"Status         : {r.get('status')}  (Latency: {r.get('latency_ms', 0)} ms)",
            f"Expiry         : {r.get('expiry_status') or 'Expiry date unknown'}",
            f"Last Success   : {r.get('last_success') or 'Never'}",
        ]
        if r.get("error_category"):
            lines.append(f"Error Category : {r.get('error_category')}")
        if r.get("error_detail"):
            lines.append(f"Error Detail   : {r.get('error_detail')}")
        if r.get("recovery_steps"):
            lines.append(f"Recovery Steps : {r.get('recovery_steps')}")
        self._detail.setPlainText("\n".join(lines))

    def _refresh_history(self) -> None:
        hist = self.monitor.get_history(limit=25)
        if not hist:
            self._history_view.setPlainText("No API issues recorded.")
            return
        lines = [
            f"[{h.get('detected_at')}] {h.get('provider_name')} — {h.get('status')} ({h.get('error_category')}): {h.get('error_detail')}"
            for h in hist
        ]
        self._history_view.setPlainText("\n".join(lines))

    def _on_check_all(self) -> None:
        self._check_all_btn.setEnabled(False)
        self._retry_btn.setEnabled(False)
        self._summary_lbl.setText("Checking all monitored APIs...")

        def _work():
            res = self.monitor.check_all(force=True)
            self._bg_results.emit(res)

        threading.Thread(target=_work, daemon=True).start()

    def _on_retry_selected(self) -> None:
        row = self._table.currentRow()
        if row < 0 or row >= len(self._rows):
            self._on_check_all()
            return
        pid = str(self._rows[row].get("id") or "")
        if not pid or is_excluded(pid):
            return
        self._check_all_btn.setEnabled(False)
        self._retry_btn.setEnabled(False)
        self._summary_lbl.setText(f"Retrying {pid}...")

        def _work():
            self.monitor.check_provider(pid, force=True)
            self._bg_results.emit(self.monitor.get_results())

        threading.Thread(target=_work, daemon=True).start()

    def _close(self) -> None:
        if self._closing_emitted:
            return
        self._closing_emitted = True
        self.closed.emit()
        self.close()

    def reject(self) -> None:
        self._close()
