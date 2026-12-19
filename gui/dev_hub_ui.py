"""
gui/dev_hub_ui.py — Sky-blue diamond crystal AI Tools & Development Hub dialog.

Implemented as a frameless top-level QDialog so the native WebGL 3D anime
avatar can never render over its tabs, inputs, or output logs. All colours come
from `gui.theme.C` and fonts from `gui.style`. Never displays or logs API keys.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QScrollArea, QTabWidget, QTextEdit, QVBoxLayout,
    QWidget,
)

from core.ai_dev_hub import AIDevHub, TASK_MODES
from gui.style import btn_css, hud_font, mono_font, px_font
from gui.theme import C


def _status_color(status: str) -> str:
    if status in ("connected", "configured", "available"):
        return C.GREEN
    if status in ("handoff_only",):
        return C.PRI
    return C.TEXT_DIM


class AIDevHubDialog(QDialog):
    """Unified AI Development Partner & Multi-Tool Integration Hub."""

    closed = pyqtSignal()
    _status_ready = pyqtSignal(list)
    _task_done = pyqtSignal(bool, str, str, str)  # (ok, header, body, error)
    _scan_done = pyqtSignal(dict)

    def __init__(self, hub: AIDevHub, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.hub = hub
        self._closing_emitted = False
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setObjectName("AIDevHubDialog")
        self.setStyleSheet(
            f"#AIDevHubDialog {{ background: {C.PANEL}; border: 2px solid {C.BORDER_B}; border-radius: 10px; }}"
            f"QTabWidget::pane {{ border: 1px solid {C.BORDER_A}; background: {C.DARK}; border-radius: 6px; }}"
            f"QTabBar::tab {{ background: {C.PANEL2}; color: {C.TEXT_DIM}; padding: 7px 14px; "
            f"border: 1px solid {C.BORDER}; border-bottom: none; border-top-left-radius: 5px; border-top-right-radius: 5px; }}"
            f"QTabBar::tab:selected {{ background: {C.DARK}; color: {C.PRI}; border-color: {C.BORDER_B}; }}"
            f"QScrollBar:vertical {{ background: {C.DARK}; width: 8px; border-radius: 4px; }}"
            f"QScrollBar::handle:vertical {{ background: {C.BORDER_B}; min-height: 24px; border-radius: 4px; }}"
            f"QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        title = QLabel("🛠  AI DEV HUB & MULTI-TOOL ORCHESTRATOR")
        title.setFont(hud_font(12, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        hdr.addWidget(title, stretch=1)

        ws_btn = QPushButton("📁  WORKSPACE")
        ws_btn.setFixedHeight(28)
        ws_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ws_btn.setStyleSheet(btn_css("dim"))
        ws_btn.clicked.connect(self._pick_workspace)
        hdr.addWidget(ws_btn)

        close_btn = QPushButton("✕")
        close_btn.setFixedSize(28, 28)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(btn_css("dim"))
        close_btn.clicked.connect(self._close)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        self._ws_lbl = QLabel(f"Workspace: {self.hub.workspace}")
        self._ws_lbl.setFont(mono_font(8))
        self._ws_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        root.addWidget(self._ws_lbl)

        tabs = QTabWidget()
        tabs.addTab(self._build_tools_tab(), "Tools & Status")
        tabs.addTab(self._build_modes_tab(), "Task Modes")
        tabs.addTab(self._build_intel_tab(), "Project Intel")
        tabs.addTab(self._build_antigravity_tab(), "Antigravity Bridge")
        root.addWidget(tabs, stretch=1)

        self._status_ready.connect(self._render_tools)
        self._task_done.connect(self._on_task_done)
        self._scan_done.connect(self._render_scan)
        self._refresh_tools()

    # ── Tab 1: Tools & Live Status ───────────────────────────────────────────

    def _build_tools_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        top = QHBoxLayout()
        lbl = QLabel("Live Integration Status (real checks — no fake connections, no keys shown)")
        lbl.setFont(mono_font(9))
        lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        top.addWidget(lbl, stretch=1)
        ref = QPushButton("↻  REFRESH")
        ref.setFixedHeight(28)
        ref.setCursor(Qt.CursorShape.PointingHandCursor)
        ref.setStyleSheet(btn_css("primary"))
        ref.clicked.connect(self._refresh_tools)
        top.addWidget(ref)
        lay.addLayout(top)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("background: transparent; border: none;")
        self._tools_container = QWidget()
        self._tools_lay = QVBoxLayout(self._tools_container)
        self._tools_lay.setSpacing(6)
        self._tools_lay.addStretch()
        scroll.setWidget(self._tools_container)
        lay.addWidget(scroll, stretch=1)
        return w

    def _refresh_tools(self) -> None:
        threading.Thread(
            target=lambda: self._status_ready.emit(self.hub.get_integrations_status()),
            daemon=True, name="devhub-status",
        ).start()

    def _render_tools(self, items: list[dict]) -> None:
        while self._tools_lay.count():
            child = self._tools_lay.takeAt(0)
            if child.widget():
                child.widget().deleteLater()
        for it in items:
            row = QWidget()
            row.setStyleSheet(
                f"background: {C.PANEL2}; border: 1px solid {C.BORDER}; border-radius: 6px;"
            )
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 7, 10, 7)
            col = _status_color(it["status"])
            name = QLabel(it["name"])
            name.setFont(px_font(10, QFont.Weight.Bold, spacing=0.8))
            name.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
            rl.addWidget(name)
            det = QLabel(it.get("detail", ""))
            det.setFont(mono_font(8))
            det.setWordWrap(True)
            det.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
            rl.addWidget(det, stretch=1)
            st = QLabel(it["status"].upper())
            st.setFont(mono_font(8))
            st.setStyleSheet(f"color: {col}; background: transparent; border: none;")
            rl.addWidget(st)
            self._tools_lay.addWidget(row)
        self._tools_lay.addStretch()

    # ── Tab 2: 10 Intelligent Task Modes ─────────────────────────────────────

    def _build_modes_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        row = QHBoxLayout()
        ml = QLabel("Mode:")
        ml.setFont(mono_font(9))
        ml.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
        row.addWidget(ml)

        self._mode_cmb = QComboBox()
        for key, spec in TASK_MODES.items():
            self._mode_cmb.addItem(spec["label"], key)
        self._mode_cmb.setStyleSheet(
            f"QComboBox {{ background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER_A}; padding: 4px 8px; }}"
        )
        row.addWidget(self._mode_cmb, stretch=1)

        self._chk_ctx = QCheckBox("Include project context")
        self._chk_ctx.setChecked(True)
        self._chk_ctx.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
        row.addWidget(self._chk_ctx)
        lay.addLayout(row)

        self._task_in = QLineEdit()
        self._task_in.setPlaceholderText("Describe your development, debugging, architecture, or research task...")
        self._task_in.setStyleSheet(
            f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER_A}; border-radius: 5px; padding: 7px 10px;"
        )
        self._task_in.returnPressed.connect(self._run_mode_task)
        lay.addWidget(self._task_in)

        self._run_btn = QPushButton("▶  RUN TASK ASYNC")
        self._run_btn.setFixedHeight(32)
        self._run_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._run_btn.setStyleSheet(btn_css("primary"))
        self._run_btn.clicked.connect(self._run_mode_task)
        lay.addWidget(self._run_btn)

        self._task_out = QTextEdit()
        self._task_out.setReadOnly(True)
        self._task_out.setFont(mono_font(9))
        self._task_out.setStyleSheet(
            f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER}; border-radius: 6px; padding: 8px;"
        )
        lay.addWidget(self._task_out, stretch=1)
        return w

    def _run_mode_task(self) -> None:
        text = self._task_in.text().strip()
        if not text:
            return
        mode = self._mode_cmb.currentData() or "ai_developer"
        include_ctx = self._chk_ctx.isChecked()
        self._run_btn.setEnabled(False)
        self._task_out.setPlainText(f"Running {TASK_MODES[mode]['label']} asynchronously...")

        def _work():
            res = self.hub.run_task(text, mode=mode, include_project_context=include_ctx)
            hdr = f"[{res.mode}] provider={res.provider} cached={res.cached} elapsed={res.elapsed_ms}ms"
            self._task_done.emit(res.ok, hdr, res.output, res.error)

        threading.Thread(target=_work, daemon=True, name="devhub-task").start()

    def _on_task_done(self, ok: bool, header: str, body: str, error: str) -> None:
        self._run_btn.setEnabled(True)
        if ok:
            self._task_out.setPlainText(f"{header}\n\n{body}")
        else:
            self._task_out.setPlainText(f"ERROR — {header}\n\n{error}")

    # ── Tab 3: Project Intelligence ──────────────────────────────────────────

    def _build_intel_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        scan_btn = QPushButton("🔍  INDEX & HEALTH SCORE")
        scan_btn.setFixedHeight(30)
        scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        scan_btn.setStyleSheet(btn_css("primary"))
        scan_btn.clicked.connect(self._run_scan)
        bar.addWidget(scan_btn)

        self._search_in = QLineEdit()
        self._search_in.setPlaceholderText("Semantic keyword search across workspace...")
        self._search_in.setStyleSheet(
            f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER_A}; border-radius: 5px; padding: 5px 8px;"
        )
        self._search_in.returnPressed.connect(self._run_search)
        bar.addWidget(self._search_in, stretch=1)

        sbtn = QPushButton("SEARCH")
        sbtn.setFixedHeight(30)
        sbtn.setCursor(Qt.CursorShape.PointingHandCursor)
        sbtn.setStyleSheet(btn_css("dim"))
        sbtn.clicked.connect(self._run_search)
        bar.addWidget(sbtn)

        git_btn = QPushButton("GIT")
        git_btn.setFixedHeight(30)
        git_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        git_btn.setStyleSheet(btn_css("dim"))
        git_btn.clicked.connect(self._show_git)
        bar.addWidget(git_btn)

        plan_btn = QPushButton("PLAN")
        plan_btn.setFixedHeight(30)
        plan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        plan_btn.setStyleSheet(btn_css("dim"))
        plan_btn.clicked.connect(self._show_plan)
        bar.addWidget(plan_btn)
        lay.addLayout(bar)

        self._intel_out = QTextEdit()
        self._intel_out.setReadOnly(True)
        self._intel_out.setFont(mono_font(9))
        self._intel_out.setStyleSheet(
            f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER}; border-radius: 6px; padding: 8px;"
        )
        lay.addWidget(self._intel_out, stretch=1)
        return w

    def _run_scan(self) -> None:
        self._intel_out.setPlainText("Indexing workspace locally (AST + dependencies + security scan)...")
        threading.Thread(
            target=lambda: self._scan_done.emit(self.hub.scan_project()),
            daemon=True, name="devhub-scan",
        ).start()

    def _render_scan(self, data: dict) -> None:
        if not data.get("ok"):
            self._intel_out.setPlainText(f"Access denied / error: {data.get('error')}")
            return
        h = data["health"]
        lines = [
            f"Workspace: {data['root']}",
            f"Health Score: {h['score']}/100  (Grade {h['grade']})",
            f"Files Indexed: {data['file_count']}   |   Total Lines: {data['total_lines']:,}",
            f"Syntax Errors: {data['syntax_errors']}   |   Security Findings: {data['security_findings']}",
            "",
            "Extensions: " + ", ".join(f"{k}: {v}" for k, v in data.get("extensions", {}).items()),
        ]
        if h.get("reasons"):
            lines.append("\nHealth Deductions:")
            lines.extend(f"  {r}" for r in h["reasons"])
        deps = self.hub.index.dependency_summary(10)
        if deps:
            lines.append("\nTop Referenced Modules:")
            lines.extend(f"  - {d['module']} ({d['referenced_by']} files)" for d in deps)
        if self.hub.index.security_findings:
            lines.append("\nSecurity Findings (first 12):")
            for f in self.hub.index.security_findings[:12]:
                lines.append(f"  [{f['severity'].upper()}] {f['file']}:{f['line']} — {f['title']}")
        self._intel_out.setPlainText("\n".join(lines))

    def _run_search(self) -> None:
        q = self._search_in.text().strip()
        if not q:
            return
        hits = self.hub.search_project(q, limit=12)
        if not hits:
            self._intel_out.setPlainText(f"No matches for '{q}'.")
            return
        lines = [f"Search results for '{q}':", ""]
        for h in hits:
            syms = ", ".join(h["symbols"])
            lines.append(f"  {h['file']}  (score {h['score']}, {h['lines']}L)" + (f"\n    symbols: {syms}" if syms else ""))
        self._intel_out.setPlainText("\n".join(lines))

    def _show_git(self) -> None:
        res = self.hub.git_summary()
        if not res.get("ok"):
            self._intel_out.setPlainText(f"Git: {res.get('error')}")
            return
        lines = [
            "=== GIT STATUS ===",
            res["status"] or "(clean working tree)",
            "",
            "=== RECENT COMMITS ===",
            res["recent_commits"] or "(none)",
            "",
            "=== DIFF STAT ===",
            res["diff_stat"] or "(no unstaged diff)",
        ]
        self._intel_out.setPlainText("\n".join(lines))

    def _show_plan(self) -> None:
        goal = self._search_in.text().strip() or "Analyze and improve this project"
        res = self.hub.plan_project(goal)
        if not res.get("ok"):
            self._intel_out.setPlainText(f"Plan denied/error: {res.get('error')}")
            return
        lines = [f"Autonomous Plan for: {res['goal']}", ""]
        for s in res["steps"]:
            gate = "  [CONFIRM REQUIRED]" if s["confirm_required"] else ""
            lines.append(f"  {s['step']}. {s['title']}  (mode={s['mode']}, tool={s['tool']}){gate}")
        self._intel_out.setPlainText("\n".join(lines))

    # ── Tab 4: Antigravity Workspace Bridge ──────────────────────────────────

    def _build_antigravity_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        self._ag_status = QLabel("")
        self._ag_status.setWordWrap(True)
        self._ag_status.setFont(mono_font(9))
        self._ag_status.setStyleSheet(
            f"color: {C.ACC2}; background: {C.PRI_GHO}; border: 1px solid {C.BORDER_A}; border-radius: 6px; padding: 7px 10px;"
        )
        lay.addWidget(self._ag_status)

        self._ag_title = QLineEdit()
        self._ag_title.setPlaceholderText("Task title for Antigravity handoff...")
        self._ag_title.setStyleSheet(
            f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER_A}; border-radius: 5px; padding: 6px 9px;"
        )
        lay.addWidget(self._ag_title)

        self._ag_desc = QTextEdit()
        self._ag_desc.setPlaceholderText("Detailed instructions, requirements, and acceptance criteria...")
        self._ag_desc.setFixedHeight(100)
        self._ag_desc.setStyleSheet(
            f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER_A}; border-radius: 5px; padding: 6px 9px;"
        )
        lay.addWidget(self._ag_desc)

        send_btn = QPushButton("📤  QUEUE TASK FOR ANTIGRAVITY")
        send_btn.setFixedHeight(32)
        send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        send_btn.setStyleSheet(btn_css("primary"))
        send_btn.clicked.connect(self._submit_ag_task)
        lay.addWidget(send_btn)

        self._ag_log = QTextEdit()
        self._ag_log.setReadOnly(True)
        self._ag_log.setFont(mono_font(9))
        self._ag_log.setStyleSheet(
            f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER}; border-radius: 6px; padding: 8px;"
        )
        lay.addWidget(self._ag_log, stretch=1)
        self._refresh_ag()
        return w

    def _refresh_ag(self) -> None:
        st = self.hub.antigravity.status()
        self._ag_status.setText(
            f"Mode: {st['mode']}  |  CLI: {'found' if st['cli_available'] else 'not in PATH'}  |  "
            f"Pending Tasks: {st['pending_tasks']}  |  Results: {st['result_reports']}\n{st['note']}"
        )
        tasks = self.hub.antigravity.list_tasks()
        if not tasks:
            self._ag_log.setPlainText("No queued Antigravity tasks yet.")
        else:
            lines = [f"- [{t['status']}] {t['id']} — {t['title']} ({t['mode']})" for t in tasks]
            self._ag_log.setPlainText("\n".join(lines))

    def _submit_ag_task(self) -> None:
        title = self._ag_title.text().strip() or "MIKEY Task"
        desc = self._ag_desc.toPlainText().strip()
        if not desc:
            return
        res = self.hub.handoff_to_antigravity(title, desc)
        if res.get("ok"):
            self._ag_title.clear()
            self._ag_desc.clear()
            self._refresh_ag()
            self._ag_log.append(f"\nQueued: {res['markdown_file']}")
        else:
            self._ag_log.setPlainText(f"Denied / error: {res.get('error')}")

    def _pick_workspace(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Project Workspace", str(self.hub.workspace))
        if folder:
            res = self.hub.set_workspace(folder)
            if res.get("ok"):
                self._ws_lbl.setText(f"Workspace: {self.hub.workspace}")
                self._refresh_ag()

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
