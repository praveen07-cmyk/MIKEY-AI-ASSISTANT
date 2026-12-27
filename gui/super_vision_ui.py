"""
gui/super_vision_ui.py — Sky-blue diamond crystal Super Vision Control Center.

Top-level frameless opaque QDialog so native WebGL 3D avatar can never occlude
its controls. Displays real Windows telemetry, installed apps, active windows,
API health, Owner Security status, verified action ledger, and Emergency Stop.
"""

from __future__ import annotations

import threading
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QTabWidget, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

from core.super_vision import (
    clear_emergency_stop,
    discover_installed_apps,
    get_action_ledger,
    get_super_vision_snapshot,
    is_emergency_stopped,
    trigger_emergency_stop,
)
from gui.liquid_glass import glass_dialog_qss
from gui.style import btn_css, hud_font, mono_font
from gui.theme import C


def _status_color(st: str) -> str:
    s = (st or "").upper()
    if s in ("SUCCESS", "HEALTHY", "PASS"):
        return "#22c55e"
    if s in ("UNVERIFIED", "WARNING", "NOT_INSTALLED"):
        return "#facc15"
    if s in ("FAILED", "DENIED", "BLOCKED", "ERROR"):
        return "#ef4444"
    return C.TEXT_DIM


class SuperVisionDialog(QDialog):
    closed = pyqtSignal()
    _snap_ready = pyqtSignal(dict)
    _apps_ready = pyqtSignal(list)

    def __init__(self, owner_security=None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.owner_security = owner_security
        self._closing_emitted = False

        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setObjectName("SuperVisionDialog")
        self.setStyleSheet(glass_dialog_qss())

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(9)

        # Header + Owner Security pill + Emergency Stop
        hdr = QHBoxLayout()
        title = QLabel("👁  SUPER VISION CONTROL CENTER")
        title.setFont(hud_font(12, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(title, stretch=1)

        self._sec_pill = QLabel("🛡 CHECKING…")
        self._sec_pill.setFont(mono_font(8))
        self._sec_pill.setStyleSheet(f"color: {C.TEXT_DIM}; background: {C.PRI_GHO}; border: 1px solid {C.BORDER_A}; border-radius: 10px; padding: 3px 9px;")
        hdr.addWidget(self._sec_pill)

        self._estop_btn = QPushButton("🛑 EMERGENCY STOP")
        self._estop_btn.setFixedHeight(28)
        self._estop_btn.setStyleSheet(
            f"QPushButton {{ background: rgba(239,68,68,0.2); color: #fca5a5; border: 1px solid #ef4444; border-radius: 5px; padding: 0 10px; font-weight: bold; }}"
        )
        self._estop_btn.clicked.connect(self._toggle_estop)
        hdr.addWidget(self._estop_btn)

        ref = QPushButton("↻ REFRESH")
        ref.setFixedHeight(28)
        ref.setStyleSheet(btn_css("primary"))
        ref.clicked.connect(self.refresh_all)
        hdr.addWidget(ref)

        close_btn = QPushButton("✕")
        close_btn.setFixedSize(28, 28)
        close_btn.setStyleSheet(btn_css("dim"))
        close_btn.clicked.connect(self._close)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        self._sys_lbl = QLabel("Loading live Windows telemetry...")
        self._sys_lbl.setFont(mono_font(9))
        self._sys_lbl.setStyleSheet(f"color: {C.ACC2}; background: transparent;")
        root.addWidget(self._sys_lbl)

        tabs = QTabWidget()
        self._proc_tbl = self._make_table(["PID", "Process", "RAM (MB)", "Protected"])
        self._apps_tbl = self._make_table(["Application", "AppID / Path", "Source"])
        self._win_tbl = self._make_table(["HWND", "Active Window Title"])
        self._api_tbl = self._make_table(["Provider", "Status"])
        self._ledger_tbl = self._make_table(["Task ID", "Time", "Command", "Status", "Verified", "Detail / Error"])

        tabs.addTab(self._proc_tbl, "Processes")
        tabs.addTab(self._apps_tbl, "Installed Apps")
        tabs.addTab(self._win_tbl, "Active Windows")
        tabs.addTab(self._api_tbl, "API Health")
        tabs.addTab(self._ledger_tbl, "Action Ledger")
        root.addWidget(tabs, stretch=1)

        self._snap_ready.connect(self.render_snapshot)
        self._apps_ready.connect(self.render_apps)
        self._sync_estop_btn()
        self.refresh_all()

    @staticmethod
    def _make_table(headers: list[str]) -> QTableWidget:
        t = QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        t.verticalHeader().setVisible(False)
        hh = t.horizontalHeader()
        for i in range(len(headers)):
            mode = QHeaderView.ResizeMode.Stretch if i == len(headers) - 1 else QHeaderView.ResizeMode.ResizeToContents
            hh.setSectionResizeMode(i, mode)
        return t

    def _sync_estop_btn(self) -> None:
        if is_emergency_stopped():
            self._estop_btn.setText("▶ RESUME")
            self._estop_btn.setStyleSheet(
                "QPushButton { background: rgba(34,197,94,0.2); color: #86efac; border: 1px solid #22c55e; border-radius: 5px; padding: 0 10px; font-weight: bold; }"
            )
        else:
            self._estop_btn.setText("🛑 EMERGENCY STOP")
            self._estop_btn.setStyleSheet(
                "QPushButton { background: rgba(239,68,68,0.2); color: #fca5a5; border: 1px solid #ef4444; border-radius: 5px; padding: 0 10px; font-weight: bold; }"
            )

    def _toggle_estop(self) -> None:
        if is_emergency_stopped():
            clear_emergency_stop()
        else:
            trigger_emergency_stop("Owner clicked Emergency Stop in Super Vision.")
        self._sync_estop_btn()
        self.render_ledger(get_action_ledger(40))

    def refresh_all(self) -> None:
        threading.Thread(
            target=lambda: self._snap_ready.emit(get_super_vision_snapshot(self.owner_security)),
            daemon=True, name="sv-snap",
        ).start()
        threading.Thread(
            target=lambda: self._apps_ready.emit(discover_installed_apps()),
            daemon=True, name="sv-apps",
        ).start()

    def render_snapshot(self, s: dict) -> None:
        d_txt = "  |  ".join(f"{k}: {v['free_gb']}GB free ({v['percent']}%)" for k, v in (s.get("disks") or {}).items())
        self._sys_lbl.setText(
            f"CPU: {s.get('cpu_percent')}%  |  RAM: {s.get('ram_used_gb')}/{s.get('ram_total_gb')} GB ({s.get('ram_percent')}%)  |  "
            f"Processes: {s.get('process_count')}  |  {d_txt}"
        )
        sec = s.get("security") or {}
        if sec.get("emergency_stop"):
            st_txt, col = "🛑 EMERGENCY STOP", "#ef4444"
        elif sec.get("locked"):
            st_txt, col = "🛡 LOCKED", "#facc15"
        elif sec.get("configured"):
            st_txt, col = "🛡 PROTECTED", "#22c55e"
        else:
            st_txt, col = "🛡 SETUP REQUIRED", "#facc15"
        self._sec_pill.setText(st_txt)
        self._sec_pill.setStyleSheet(
            f"color: {col}; background: {C.PRI_GHO}; border: 1px solid {col}; border-radius: 10px; padding: 3px 9px;"
        )
        self._sync_estop_btn()

        procs = s.get("top_processes") or []
        self._proc_tbl.setRowCount(len(procs))
        for r, p in enumerate(procs):
            self._proc_tbl.setItem(r, 0, QTableWidgetItem(str(p["pid"])))
            self._proc_tbl.setItem(r, 1, QTableWidgetItem(str(p["name"])))
            self._proc_tbl.setItem(r, 2, QTableWidgetItem(str(p["ram_mb"])))
            self._proc_tbl.setItem(r, 3, QTableWidgetItem("PROTECTED" if p.get("protected") else "—"))

        wins = s.get("active_windows") or []
        self._win_tbl.setRowCount(len(wins))
        for r, w in enumerate(wins):
            self._win_tbl.setItem(r, 0, QTableWidgetItem(str(w["hwnd"])))
            self._win_tbl.setItem(r, 1, QTableWidgetItem(str(w["title"])))

        apis = s.get("apis") or []
        self._api_tbl.setRowCount(len(apis))
        for r, a in enumerate(apis):
            self._api_tbl.setItem(r, 0, QTableWidgetItem(str(a["name"])))
            si = QTableWidgetItem(str(a["status"]))
            si.setForeground(QColor(_status_color(str(a["status"]))))
            self._api_tbl.setItem(r, 1, si)

        self.render_ledger(get_action_ledger(40))

    def render_apps(self, apps: list[dict]) -> None:
        self._apps_tbl.setRowCount(len(apps))
        for r, a in enumerate(apps):
            self._apps_tbl.setItem(r, 0, QTableWidgetItem(str(a["name"])))
            self._apps_tbl.setItem(r, 1, QTableWidgetItem(str(a["app_id"])))
            self._apps_tbl.setItem(r, 2, QTableWidgetItem(str(a["source"])))

    def render_ledger(self, entries: list[dict]) -> None:
        self._ledger_tbl.setRowCount(len(entries))
        for r, e in enumerate(entries):
            self._ledger_tbl.setItem(r, 0, QTableWidgetItem(str(e.get("task_id", ""))))
            self._ledger_tbl.setItem(r, 1, QTableWidgetItem(str(e.get("timestamp", ""))))
            self._ledger_tbl.setItem(r, 2, QTableWidgetItem(str(e.get("command", ""))))
            si = QTableWidgetItem(str(e.get("status", "")))
            si.setForeground(QColor(_status_color(str(e.get("status", "")))))
            self._ledger_tbl.setItem(r, 3, si)
            self._ledger_tbl.setItem(r, 4, QTableWidgetItem("YES" if e.get("verified") else "NO"))
            self._ledger_tbl.setItem(r, 5, QTableWidgetItem(str(e.get("error") or e.get("detail") or "")))

    def _close(self) -> None:
        if not self._closing_emitted:
            self._closing_emitted = True
            self.closed.emit()
        self.close()

    def reject(self) -> None:
        self._close()
