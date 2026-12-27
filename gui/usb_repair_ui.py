"""
gui/usb_repair_ui.py — Sky-blue diamond crystal USB Master Repair Dashboard.

Top-level frameless QDialog so native WebGL (3D anime avatar) can never render
over its controls. Runs all scans, event log reads, and recovery operations on
background threads so the UI stays responsive.
"""

from __future__ import annotations

import threading
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QProgressBar, QPushButton, QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)

from core.usb_repair import (
    STATUS_CORRUPTED,
    STATUS_HARDWARE_FAILURE,
    STATUS_HEALTHY,
    STATUS_RECOVERY_REQUIRED,
    STATUS_REPAIRED,
    STATUS_REPAIRING,
    USBRepairEngine,
    detect_recovery_tools,
    get_storage_event_logs,
    get_usb_driver_diagnostics,
    list_usb_devices,
)
from gui.liquid_glass import glass_dialog_qss
from gui.style import btn_css, hud_font, mono_font
from gui.theme import C


def _status_col(status: str) -> str:
    if status in (STATUS_HEALTHY, STATUS_REPAIRED):
        return C.GREEN
    if status in (STATUS_CORRUPTED, STATUS_RECOVERY_REQUIRED, STATUS_HARDWARE_FAILURE):
        return C.RED
    if status == STATUS_REPAIRING:
        return C.ACC
    return C.PRI


class USBRepairDialog(QDialog):
    """A-Z USB / Pendrive Master Repair & Recovery Dashboard."""

    closed = pyqtSignal()
    _bg_devices = pyqtSignal(list)
    _bg_line = pyqtSignal(str)
    _bg_result = pyqtSignal(str, str)  # (status, text)
    _bg_busy = pyqtSignal(bool)

    def __init__(self, engine: USBRepairEngine, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.engine = engine
        self._closing_emitted = False
        self._last_scan: Optional[dict] = None
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setObjectName("USBRepairDialog")
        self.setStyleSheet(glass_dialog_qss())

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(9)

        # Header
        hdr = QHBoxLayout()
        title = QLabel("🔌  USB MASTER REPAIR & DATA RECOVERY ENGINE")
        title.setFont(hud_font(12, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        hdr.addWidget(title, stretch=1)

        self._badge = QLabel("IDLE")
        self._badge.setFont(mono_font(9))
        self._badge.setStyleSheet(f"color: {C.PRI}; background: {C.PRI_GHO}; border: 1px solid {C.BORDER_A}; border-radius: 5px; padding: 3px 9px;")
        hdr.addWidget(self._badge)

        close_btn = QPushButton("✕")
        close_btn.setFixedSize(28, 28)
        close_btn.setStyleSheet(btn_css("dim"))
        close_btn.clicked.connect(self._close)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        # Device selector row
        sel = QHBoxLayout()
        self._cmb = QComboBox()
        self._cmb.setStyleSheet(f"QComboBox {{ background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER_A}; padding: 5px 8px; }}")
        self._cmb.currentIndexChanged.connect(self._on_device_selected)
        sel.addWidget(self._cmb, stretch=1)

        ref_btn = QPushButton("↻  DETECT USB")
        ref_btn.setFixedHeight(30)
        ref_btn.setStyleSheet(btn_css("primary"))
        ref_btn.clicked.connect(self._refresh_devices)
        sel.addWidget(ref_btn)
        root.addLayout(sel)

        self._info_lbl = QLabel("Scanning connected USB drives...")
        self._info_lbl.setWordWrap(True)
        self._info_lbl.setFont(mono_font(9))
        self._info_lbl.setStyleSheet(f"color: {C.ACC2}; background: {C.PRI_GHO}; border: 1px solid {C.BORDER_A}; border-radius: 6px; padding: 7px 10px;")
        root.addWidget(self._info_lbl)

        self._progress = QProgressBar()
        self._progress.setFixedHeight(7)
        self._progress.setTextVisible(False)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setStyleSheet(
            f"QProgressBar {{ background: {C.BAR_BG}; border: 1px solid {C.BORDER}; border-radius: 4px; }}"
            f"QProgressBar::chunk {{ background: {C.PRI}; border-radius: 3px; }}"
        )
        root.addWidget(self._progress)

        tabs = QTabWidget()
        tabs.addTab(self._build_diag_tab(), "Diagnostics & Repair")
        tabs.addTab(self._build_history_tab(), "Repair History & Tools")
        root.addWidget(tabs, stretch=1)

        self._bg_devices.connect(self._on_devices)
        self._bg_line.connect(self._append_line)
        self._bg_result.connect(self._on_result)
        self._bg_busy.connect(self._set_busy)
        self._refresh_devices()

    def _build_diag_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        self._btn_scan = QPushButton("🔍  READ-ONLY SCAN")
        self._btn_scan.setFixedHeight(30)
        self._btn_scan.setStyleSheet(btn_css("primary"))
        self._btn_scan.clicked.connect(self._run_scan)
        bar.addWidget(self._btn_scan)

        self._btn_ev = QPushButton("📋  EVENTS & DRIVERS")
        self._btn_ev.setFixedHeight(30)
        self._btn_ev.setStyleSheet(btn_css("dim"))
        self._btn_ev.clicked.connect(self._run_events)
        bar.addWidget(self._btn_ev)

        self._btn_plan = QPushButton("🧭  REPAIR PLAN")
        self._btn_plan.setFixedHeight(30)
        self._btn_plan.setStyleSheet(btn_css("dim"))
        self._btn_plan.clicked.connect(self._show_plan)
        bar.addWidget(self._btn_plan)

        self._btn_rec = QPushButton("💾  RECOVER FILES")
        self._btn_rec.setFixedHeight(30)
        self._btn_rec.setStyleSheet(btn_css("dim"))
        self._btn_rec.clicked.connect(self._run_recover)
        bar.addWidget(self._btn_rec)

        self._btn_fix = QPushButton("🛠  REPAIR (CHKDSK /f)")
        self._btn_fix.setFixedHeight(30)
        self._btn_fix.setStyleSheet(btn_css("dim"))
        self._btn_fix.clicked.connect(self._run_repair)
        bar.addWidget(self._btn_fix)
        lay.addLayout(bar)

        self._out = QTextEdit()
        self._out.setReadOnly(True)
        self._out.setFont(mono_font(9))
        self._out.setStyleSheet(f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER}; border-radius: 6px; padding: 8px;")
        lay.addWidget(self._out, stretch=1)
        return w

    def _build_history_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)
        ref = QPushButton("↻  REFRESH HISTORY & TOOLS")
        ref.setFixedHeight(28)
        ref.setStyleSheet(btn_css("dim"))
        ref.clicked.connect(self._refresh_history)
        lay.addWidget(ref)
        self._hist_out = QTextEdit()
        self._hist_out.setReadOnly(True)
        self._hist_out.setFont(mono_font(9))
        self._hist_out.setStyleSheet(f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER}; border-radius: 6px; padding: 8px;")
        lay.addWidget(self._hist_out, stretch=1)
        self._refresh_history()
        return w

    def _set_badge(self, status: str) -> None:
        col = _status_col(status)
        self._badge.setText(status)
        self._badge.setStyleSheet(f"color: {col}; background: {C.PRI_GHO}; border: 1px solid {col}; border-radius: 5px; padding: 3px 9px;")

    def _set_busy(self, busy: bool) -> None:
        for b in (self._btn_scan, self._btn_ev, self._btn_plan, self._btn_rec, self._btn_fix):
            b.setEnabled(not busy)
        if busy:
            self._progress.setRange(0, 0)
        else:
            self._progress.setRange(0, 100)
            self._progress.setValue(100)

    def _refresh_devices(self) -> None:
        self._info_lbl.setText("Detecting connected USB storage devices...")
        threading.Thread(
            target=lambda: self._bg_devices.emit(list_usb_devices(include_all=False)),
            daemon=True, name="usb-list",
        ).start()

    def _on_devices(self, devs: list) -> None:
        self._cmb.clear()
        if not devs:
            self._info_lbl.setText("No USB flash drives detected. Connect a USB drive and click DETECT USB.")
            self._set_badge("NO USB")
            return
        for d in devs:
            tag = f"{d.drive_letter}: ({d.label or 'Unnamed'})" if d.drive_letter else f"Disk {d.disk_number} ({d.file_system})"
            self._cmb.addItem(f"{tag} — {d.model} [{d.size_gb} GB]", d.to_dict())
        self._on_device_selected()

    def _current_dev(self) -> Optional[dict]:
        return self._cmb.currentData()

    def _on_device_selected(self) -> None:
        d = self._current_dev()
        if not d:
            return
        self._set_badge(d["app_status"])
        ro = "YES" if d["is_read_only"] else "NO"
        self._info_lbl.setText(
            f"Drive: {d['drive_letter'] or '—'}:  |  Model: {d['model']}  |  FS: {d['file_system']}  |  "
            f"Partition: {d['partition_style']}  |  Size: {d['size_gb']} GB ({d['free_gb']} GB free)  |  "
            f"Health: {d['health_status']}  |  Read-Only: {ro}"
        )

    def _append_line(self, line: str) -> None:
        self._out.append(line)

    def _on_result(self, status: str, text: str) -> None:
        self._set_badge(status)
        self._out.setPlainText(text)
        self._refresh_history()

    def _run_scan(self) -> None:
        d = self._current_dev()
        if not d or not d.get("drive_letter"):
            self._out.setPlainText("Select a USB drive with a drive letter first.")
            return
        self._out.clear()
        self._bg_busy.emit(True)
        self._set_badge(STATUS_REPAIRING)

        def _work():
            res = self.engine.scan_readonly(d["drive_letter"], on_line=lambda ln: self._bg_line.emit(ln))
            self._last_scan = res
            self._bg_busy.emit(False)
            if not res.get("ok"):
                self._bg_result.emit(res.get("status", "WARNING"), f"Scan error: {res.get('error')}")
                return
            txt = (
                f"=== READ-ONLY SCAN COMPLETE ({res['drive']}) ===\n"
                f"Status: {res['status']}  |  Issue Type: {res['issue_type']}  |  "
                f"Corruption Entries: {res['corruption_count']}  |  Bad Sectors: {res['bad_sectors']}\n\n"
                f"English: {res['summary_en']}\n"
                f"Tanglish: {res['summary_ta']}\n\n"
                f"--- Output Tail ---\n{res['output_sample']}"
            )
            self._bg_result.emit(res["status"], txt)

        threading.Thread(target=_work, daemon=True, name="usb-scan").start()

    def _run_events(self) -> None:
        self._bg_busy.emit(True)
        self._out.setPlainText("Reading Windows storage event logs and USB PnP driver status...")

        def _work():
            evs = get_storage_event_logs(48, 12)
            drvs = get_usb_driver_diagnostics()
            lines = ["=== RECENT STORAGE EVENT LOGS (48h) ==="]
            if not evs:
                lines.append("(no disk/filesystem/USB errors in the last 48 hours)")
            else:
                lines.extend(f"[{e['level']}] {e['provider']} #{e['id']}: {e['message']}" for e in evs)
            lines.append("\n=== USB & DISK DRIVER STATUS ===")
            if not drvs:
                lines.append("(no driver issues reported)")
            else:
                lines.extend(f"[{dr['status']}] {dr['class']} — {dr['name']} {dr['problem']}" for dr in drvs)
            self._bg_busy.emit(False)
            self._bg_result.emit(self._badge.text(), "\n".join(lines))

        threading.Thread(target=_work, daemon=True, name="usb-events").start()

    def _show_plan(self) -> None:
        if not self._last_scan:
            d = self._current_dev()
            if not d:
                return
            plan = self.engine.build_repair_plan({"status": d["app_status"], "drive": f"{d['drive_letter']}:"})
        else:
            plan = self.engine.build_repair_plan(self._last_scan)
        lines = [
            f"=== REPAIR PLAN ({plan['status']}) ===",
            f"Risk Level: {plan['risk']}",
            f"Requires Explicit Approval: {'YES' if plan['requires_approval'] else 'NO'}",
            "",
            *plan["steps"],
        ]
        self._out.setPlainText("\n".join(lines))

    def _run_recover(self) -> None:
        d = self._current_dev()
        if not d or not d.get("drive_letter"):
            return
        dest = QFileDialog.getExistingDirectory(self, "Choose Separate Healthy Destination Folder")
        if not dest:
            return
        self._bg_busy.emit(True)
        self._out.setPlainText(f"Recovering accessible files from {d['drive_letter']}: to {dest} (with SHA-256 verification)...")

        def _work():
            rep = self.engine.recover_accessible_files(d["drive_letter"], dest)
            self._bg_busy.emit(False)
            if not rep.get("source"):
                self._bg_result.emit(self._badge.text(), f"Recovery blocked: {rep.get('error')}")
                return
            lines = [
                "=== SAFE RECOVERY REPORT ===",
                f"Source: {rep['source']}  →  Destination: {rep['destination']}",
                f"Copied (SHA-256 verified): {rep['copied']}  |  Skipped: {rep['skipped']}  |  Failed: {len(rep['failed'])}",
            ]
            for f in rep["failed"][:20]:
                lines.append(f"  FAILED: {f['file']} — {f['error']}")
            self._bg_result.emit(self._badge.text(), "\n".join(lines))

        threading.Thread(target=_work, daemon=True, name="usb-recover").start()

    def _run_repair(self) -> None:
        d = self._current_dev()
        if not d or not d.get("drive_letter"):
            return
        dl = d["drive_letter"]
        reply = QMessageBox.warning(
            self,
            "Confirm USB Filesystem Repair",
            f"Run CHKDSK {dl}: /f on:\n\n"
            f"  Drive: {dl}: ({d.get('label') or 'Unnamed'})\n"
            f"  Model: {d.get('model')}\n"
            f"  Size: {d.get('size_gb')} GB\n\n"
            "This modifies filesystem metadata on this USB drive only.\n"
            "Back up important files first. Proceed?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._bg_busy.emit(True)
        self._set_badge(STATUS_REPAIRING)

        def _work():
            res = self.engine.run_approved_repair(dl, approved=True)
            self._bg_busy.emit(False)
            if res.get("needs_admin"):
                self._bg_result.emit(
                    "WARNING",
                    f"Administrator privileges are required to run chkdsk {dl}: /f.\n"
                    f"Open PowerShell as Administrator and run:\n  chkdsk {dl}: /f\n\n"
                    f"{res.get('output_tail', '')}",
                )
            elif res.get("ok"):
                self._bg_result.emit(STATUS_REPAIRED, f"Repair finished on {dl}:.\n\n{res.get('output_tail', '')}")
            else:
                self._bg_result.emit("WARNING", f"Repair error: {res.get('error') or res.get('output_tail')}")

        threading.Thread(target=_work, daemon=True, name="usb-repair").start()

    def _refresh_history(self) -> None:
        tools = detect_recovery_tools()
        hist = self.engine.history.load()[-15:]
        lines = [
            "=== RECOVERY TOOLS DETECTED ===",
            ", ".join(f"{k}: {'YES' if v else 'NO'}" for k, v in tools.items()),
            "",
            "=== RECENT REPAIR HISTORY ===",
        ]
        if not hist:
            lines.append("(no operations logged yet)")
        else:
            lines.extend(
                f"{h.get('time')}  [{h.get('action')}] {h.get('drive', '')} status={h.get('status', '')}"
                for h in reversed(hist)
            )
        self._hist_out.setPlainText("\n".join(lines))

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
