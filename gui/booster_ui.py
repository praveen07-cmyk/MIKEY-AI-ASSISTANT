"""
gui/booster_ui.py — Sky-blue diamond crystal Storage & RAM Booster Dashboard.

Top-level frameless QDialog so native WebGL (3D anime avatar) can never render
over its controls. Displays only genuine OS telemetry and real USB status.
"""

from __future__ import annotations

import threading
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton,
    QTextEdit, QVBoxLayout, QWidget,
)

from core.storage_ram_booster import (
    PROFILES,
    StorageRAMBooster,
    check_readyboost_eligibility,
    inspect_laptop_performance,
    inspect_pagefile,
)
from gui.liquid_glass import glass_dialog_qss
from gui.style import btn_css, hud_font, mono_font
from gui.theme import C


class BoosterDialog(QDialog):
    """USB Storage Workspace & RAM Optimization Dashboard."""

    closed = pyqtSignal()
    _bg_status = pyqtSignal(dict)
    _bg_text = pyqtSignal(str)

    def __init__(self, booster: StorageRAMBooster, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.booster = booster
        self._closing_emitted = False
        self._last_usb: Optional[dict] = None
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setObjectName("BoosterDialog")
        self.setStyleSheet(glass_dialog_qss())

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(9)

        hdr = QHBoxLayout()
        title = QLabel("⚡  USB STORAGE & RAM OPTIMIZATION ENGINE")
        title.setFont(hud_font(12, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        hdr.addWidget(title, stretch=1)
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(28, 28)
        close_btn.setStyleSheet(btn_css("dim"))
        close_btn.clicked.connect(self._close)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        # Profile selector
        prow = QHBoxLayout()
        plbl = QLabel("Performance Profile:")
        plbl.setFont(mono_font(9))
        plbl.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
        prow.addWidget(plbl)
        self._prof_cmb = QComboBox()
        for k, spec in PROFILES.items():
            self._prof_cmb.addItem(spec["label"], k)
        idx = self._prof_cmb.findData(self.booster.get_profile()["id"])
        if idx >= 0:
            self._prof_cmb.setCurrentIndex(idx)
        self._prof_cmb.setStyleSheet(f"QComboBox {{ background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER_A}; padding: 4px 8px; }}")
        self._prof_cmb.currentIndexChanged.connect(self._on_profile_changed)
        prow.addWidget(self._prof_cmb, stretch=1)
        ref_btn = QPushButton("↻  REFRESH")
        ref_btn.setFixedHeight(28)
        ref_btn.setStyleSheet(btn_css("primary"))
        ref_btn.clicked.connect(self._refresh)
        prow.addWidget(ref_btn)
        root.addLayout(prow)

        # RAM bar
        # RAM bar + >85% high-usage warning banner
        self._ram_warn = QLabel("⚠ HIGH RAM USAGE (>85%) — Click OPTIMIZE RAM or close unused browser/IDE tabs.")
        self._ram_warn.setWordWrap(True)
        self._ram_warn.setFont(mono_font(9))
        self._ram_warn.setStyleSheet(
            f"color: {C.RED}; background: {C.PRI_GHO}; border: 1px solid {C.RED}; border-radius: 6px; padding: 6px 10px;"
        )
        self._ram_warn.hide()
        root.addWidget(self._ram_warn)

        self._ram_lbl = QLabel("RAM: reading...")
        self._ram_lbl.setFont(mono_font(9))
        self._ram_lbl.setStyleSheet(f"color: {C.ACC2}; background: transparent;")
        root.addWidget(self._ram_lbl)
        self._ram_bar = QProgressBar()
        self._ram_bar.setFixedHeight(10)
        self._ram_bar.setRange(0, 100)
        self._ram_bar.setStyleSheet(
            f"QProgressBar {{ background: {C.BAR_BG}; border: 1px solid {C.BORDER}; border-radius: 5px; }}"
            f"QProgressBar::chunk {{ background: {C.PRI}; border-radius: 4px; }}"
        )
        root.addWidget(self._ram_bar)

        # Actions
        bar = QHBoxLayout()
        for label, fn, style in (
            ("⚡ OPTIMIZE RAM", self._optimize_ram, "primary"),
            ("📊 PERF REPORT", self._perf_report, "dim"),
            ("📄 PAGEFILE", self._check_pagefile, "dim"),
            ("🚀 READYBOOST", self._check_readyboost, "dim"),
            ("📁 DUAL WORKSPACE", self._init_ws, "dim"),
            ("🧹 CLEAN TEMP", self._clean_temp, "dim"),
        ):
            b = QPushButton(label)
            b.setFixedHeight(30)
            b.setStyleSheet(btn_css(style))
            b.clicked.connect(fn)
            bar.addWidget(b)
        root.addLayout(bar)

        self._out = QTextEdit()
        self._out.setReadOnly(True)
        self._out.setFont(mono_font(9))
        self._out.setStyleSheet(f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER}; border-radius: 6px; padding: 8px;")
        root.addWidget(self._out, stretch=1)

        note = QLabel("Note: USB storage is used for MIKEY workspace/caches/backups — it is NOT equivalent to physical RAM.")
        note.setFont(mono_font(8))
        note.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        root.addWidget(note)

        self._bg_status.connect(self._render_status)
        self._bg_text.connect(self._out.setPlainText)
        self._refresh()

    def _refresh(self) -> None:
        threading.Thread(
            target=lambda: self._bg_status.emit(self.booster.get_dashboard_status()),
            daemon=True, name="booster-status",
        ).start()

    def _render_status(self, st: dict) -> None:
        m = st["memory"]
        self._last_usb = st["usb"]
        self._ram_bar.setValue(int(m["ram_percent"]))
        self._ram_warn.setVisible(m["ram_percent"] >= 85.0)
        self._ram_lbl.setText(
            f"RAM: {m['used_ram_gb']} / {m['total_ram_gb']} GB ({m['ram_percent']}%)  |  "
            f"Pressure: {m['memory_pressure']}  |  CPU: {m['cpu_percent']}%  |  "
            f"MIKEY RSS: {m['mikey_rss_mb']} MB"
        )
        u = st["usb"]
        usb_line = (
            f"USB: {u['drive_letter']}: ({u['label']}) — {u['model']} | {u['file_system']} | "
            f"{u['free_gb']} / {u['size_gb']} GB free | Health: {u['health_status']}"
            if u else "USB: No USB flash drive detected."
        )
        rec = st["recommended_profile"]
        lines = [
            f"Active Profile: {st['profile']['label']} — {st['profile']['description']}",
            f"Recommended Profile: {PROFILES[rec]['label']}",
            "",
            usb_line,
            f"Allocated USB Workspace Limit: {st['usb_alloc_limit_gb']} GB",
            f"Swap / Committed: {m['swap_used_gb']} / {m['swap_total_gb']} GB ({m['swap_percent']}%)",
            f"MIKEY Leak Monitor: delta={st['leak_check']['delta_mb']} MB (suspected={st['leak_check']['suspected_leak']})",
        ]
        self._out.setPlainText("\n".join(lines))

    def _on_profile_changed(self) -> None:
        key = self._prof_cmb.currentData()
        if not key:
            return
        res = self.booster.set_profile(key)
        self._out.setPlainText(f"Profile set to {res.get('label', key)}.\n{res.get('description', '')}")

    def _optimize_ram(self) -> None:
        res = self.booster.optimize_mikey_memory()
        self._out.setPlainText(
            "=== SAFE MIKEY MEMORY OPTIMIZATION ===\n"
            f"Before: {res['before_mb']} MB  →  After: {res['after_mb']} MB  (Freed: {res['freed_mb']} MB)\n"
            f"Python GC collected: {res['gc_objects_collected']} objects\n"
            f"Cleared internal cache entries: {res['cleared_cache_entries']}\n"
            "(No Windows processes closed; no standby memory flushed.)"
        )

    def _check_pagefile(self) -> None:
        self._out.setPlainText("Inspecting Windows virtual memory (read-only)...")
        threading.Thread(
            target=lambda: self._bg_text.emit(self._fmt_pagefile(inspect_pagefile())),
            daemon=True, name="booster-pf",
        ).start()

    @staticmethod
    def _fmt_pagefile(pf: dict) -> str:
        lines = [
            "=== WINDOWS VIRTUAL MEMORY (READ-ONLY) ===",
            f"Installed RAM: {pf['installed_ram_gb']} GB  |  Auto-Managed: {pf['auto_managed']}",
        ]
        for f in pf.get("pagefiles", []):
            lines.append(f"  - {f.get('Name')}  allocated={f.get('AllocatedBaseSize')} MB  used={f.get('CurrentUsage')} MB")
        lines.append("\nRecommendation: " + pf["recommendation"])
        return "\n".join(lines)

    def _check_readyboost(self) -> None:
        self._out.setPlainText("Checking ReadyBoost compatibility...")
        threading.Thread(
            target=lambda: self._bg_text.emit(self._fmt_rb(check_readyboost_eligibility())),
            daemon=True, name="booster-rb",
        ).start()

    @staticmethod
    def _fmt_rb(rb: dict) -> str:
        lines = [
            "=== READYBOOST COMPATIBILITY ===",
            f"Eligible: {'YES' if rb.get('eligible') else 'NO'}",
            f"OS Boot Drive is SSD/NVMe: {rb.get('os_is_ssd')}",
            f"SysMain Running: {rb.get('sysmain_running')}",
        ]
        for issue in rb.get("issues", []):
            lines.append(f"  - {issue}")
        lines.append("\n" + rb.get("note", ""))
        return "\n".join(lines)

    def _perf_report(self) -> None:
        self._out.setPlainText("Collecting live laptop performance metrics...")
        def _work():
            r = inspect_laptop_performance()
            m = r["memory"]
            lines = [
                "=== LAPTOP PERFORMANCE REPORT (LIVE) ===",
                f"Power Plan: {r['power_plan']}",
                f"RAM: {m['used_ram_gb']} / {m['total_ram_gb']} GB ({m['ram_percent']}%) — Pressure: {m['memory_pressure']}",
                f"CPU: {m['cpu_percent']}%  |  MIKEY RSS: {m['mikey_rss_mb']} MB  |  Threads: {m['mikey_threads']}",
                "",
                "Top Memory Processes:",
                *(f"  - {p['name']} (PID {p['pid']}): {p['ram_mb']} MB" for p in r["top_memory_processes"]),
            ]
            self._bg_text.emit("\n".join(lines))
        threading.Thread(target=_work, daemon=True, name="booster-perf").start()

    def _init_ws(self) -> None:
        if not self._last_usb or not self._last_usb.get("drive_letter"):
            self._out.setPlainText("No USB drive detected.")
            return
        res = self.booster.init_dual_workspaces(self._last_usb["drive_letter"])
        self._out.setPlainText(
            f"Dual workspaces created:\n  Storage Booster: {res['storage_booster']}\n  RAM Booster: {res['ram_booster']}"
            if res.get("ok") else f"Blocked: {res.get('error')}"
        )

    def _clean_temp(self) -> None:
        if not self._last_usb or not self._last_usb.get("drive_letter"):
            self._out.setPlainText("No USB drive detected.")
            return
        res = self.booster.clean_safe_temp(self._last_usb["drive_letter"])
        self._out.setPlainText(
            f"Safe temp cleanup complete: removed={res['removed']}, freed={res['freed_mb']} MB"
        )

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
