"""
gui/coding_studio_ui.py — MIKEY Autonomous Software Engineering Studio Workspace.

Liquid Glass multi-panel IDE reusing MIKEY's existing engines:
- Left: Project Explorer (workspace file tree)
- Center: Multi-tab code editor
- Right: MIKEY Coding Agent planner & activity log (via MasterSupervisor)
- Bottom: Controlled terminal, test output & quality scan console
- Top toolbar: New Project, Open, Save, Run, Quality Scan, Git Checkpoint
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QListWidget, QMessageBox, QPlainTextEdit, QPushButton, QSplitter,
    QTabWidget, QVBoxLayout, QWidget,
)

from core import coding_studio as cs
from gui.code_editor import CodeEditorWidget, DiffReviewDialog
from gui.liquid_glass import glass_dialog_qss
from gui.style import px_font


class CodingStudioDialog(QDialog):
    def __init__(self, workspace: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("MIKEY — Autonomous Coding Studio")
        self.resize(1120, 720)
        self._workspace: Path | None = Path(workspace).resolve() if workspace else None
        self._editors: dict[str, CodeEditorWidget] = {}
        self._preview_handle: dict | None = None
        self._index: cs.ProjectIndex | None = None
        self.setStyleSheet(glass_dialog_qss())

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Top toolbar
        bar = QHBoxLayout()
        title = QLabel("💻  MIKEY CODING STUDIO")
        title.setFont(px_font(12, QFont.Weight.Bold, spacing=1.2))
        bar.addWidget(title)
        bar.addSpacing(10)
        for lbl, slot in (
            ("NEW PROJECT", self._new_project),
            ("OPEN", self._open_project),
            ("SAVE", self._save_current),
            ("REVIEW DIFF", self._review_diff),
            ("INDEX", self._index_project),
            ("RUN", self._run_project),
            ("PREVIEW", self._preview_project),
            ("QUALITY SCAN", self._quality_scan),
            ("GIT CHECKPOINT", self._git_checkpoint),
        ):
            b = QPushButton(lbl)
            b.clicked.connect(slot)
            bar.addWidget(b)
        bar.addStretch()
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(30, 28)
        close_btn.setStyleSheet("padding: 0px; font-weight: 700;")
        close_btn.clicked.connect(self.close)
        bar.addWidget(close_btn)
        root.addLayout(bar)

        # Main horizontal splitter (Explorer | Editor | Agent)
        main_split = QSplitter(Qt.Orientation.Horizontal)

        left_w = QWidget()
        left_lay = QVBoxLayout(left_w)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.addWidget(QLabel("PROJECT EXPLORER"))
        self._file_list = QListWidget()
        self._file_list.itemDoubleClicked.connect(lambda it: self._open_file(it.text()))
        left_lay.addWidget(self._file_list)
        main_split.addWidget(left_w)

        self._tabs = QTabWidget()
        self._tabs.setTabsClosable(True)
        self._tabs.tabCloseRequested.connect(self._close_tab)
        main_split.addWidget(self._tabs)

        right_w = QWidget()
        right_lay = QVBoxLayout(right_w)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.addWidget(QLabel("CODING AGENT"))
        self._agent_log = QPlainTextEdit()
        self._agent_log.setReadOnly(True)
        self._agent_log.setFont(px_font(11, mono=True))
        right_lay.addWidget(self._agent_log, 1)
        prompt_row = QHBoxLayout()
        self._agent_in = QLineEdit()
        self._agent_in.setPlaceholderText("Describe a feature, fix, or plan…")
        self._agent_in.returnPressed.connect(self._plan_agent_task)
        prompt_row.addWidget(self._agent_in, 1)
        btn_ask = QPushButton("PLAN")
        btn_ask.clicked.connect(self._plan_agent_task)
        prompt_row.addWidget(btn_ask)
        right_lay.addLayout(prompt_row)
        main_split.addWidget(right_w)
        main_split.setSizes([210, 620, 290])

        # Vertical split (Top IDE | Bottom Terminal)
        vert_split = QSplitter(Qt.Orientation.Vertical)
        vert_split.addWidget(main_split)

        term_w = QWidget()
        term_lay = QVBoxLayout(term_w)
        term_lay.setContentsMargins(0, 0, 0, 0)
        term_lay.addWidget(QLabel("TERMINAL & OUTPUT"))
        self._terminal = QPlainTextEdit()
        self._terminal.setReadOnly(True)
        self._terminal.setFont(px_font(11, mono=True))
        term_lay.addWidget(self._terminal, 1)
        cmd_row = QHBoxLayout()
        self._cmd_in = QLineEdit()
        self._cmd_in.setPlaceholderText("Run command inside workspace (e.g. python app.py)")
        self._cmd_in.returnPressed.connect(self._exec_cmd)
        cmd_row.addWidget(self._cmd_in, 1)
        btn_run = QPushButton("EXEC")
        btn_run.clicked.connect(self._exec_cmd)
        cmd_row.addWidget(btn_run)
        term_lay.addLayout(cmd_row)
        vert_split.addWidget(term_w)
        vert_split.setSizes([520, 170])

        root.addWidget(vert_split, 1)
        if self._workspace and self._workspace.is_dir():
            self._refresh_tree()

    def _log_term(self, text: str) -> None:
        self._terminal.appendPlainText(text)

    def _refresh_tree(self) -> None:
        self._file_list.clear()
        if not self._workspace:
            return
        for rel in cs.list_workspace_files(self._workspace):
            self._file_list.addItem(rel)

    def _new_project(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose Folder for New Project")
        if not folder:
            return
        tpl, ok = QInputDialog.getItem(self, "Project Template", "Select type:", list(cs.SUPPORTED_TEMPLATES), 0, False)
        if not ok:
            return
        res = cs.create_project(folder, name=Path(folder).name, template=tpl)
        if not res["ok"]:
            QMessageBox.warning(self, "Create Project Failed", res["error"])
            return
        self._workspace = Path(res["workspace"])
        self._refresh_tree()
        self._log_term(f"[NEW] Created {tpl} project at {self._workspace}: {', '.join(res['created'])}")
        if res["created"]:
            self._open_file(res["created"][0])

    def _open_project(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Open Project Workspace")
        if not folder:
            return
        self._workspace = Path(folder).resolve()
        self._refresh_tree()
        self._log_term(f"[OPEN] Workspace: {self._workspace}")

    def _open_file(self, rel: str) -> None:
        if not self._workspace:
            return
        if rel in self._editors:
            idx = self._tabs.indexOf(self._editors[rel])
            if idx >= 0:
                self._tabs.setCurrentIndex(idx)
            return
        res = cs.read_workspace_file(self._workspace, rel)
        if not res["ok"]:
            QMessageBox.warning(self, "Open Failed", res["error"])
            return
        ed = CodeEditorWidget(filename=rel)
        ed.setPlainText(res["content"])
        self._editors[rel] = ed
        idx = self._tabs.addTab(ed, rel)
        self._tabs.setCurrentIndex(idx)

    def _close_tab(self, idx: int) -> None:
        w = self._tabs.widget(idx)
        for rel, ed in list(self._editors.items()):
            if ed is w:
                self._editors.pop(rel, None)
                break
        self._tabs.removeTab(idx)

    def _save_current(self) -> None:
        if not self._workspace or self._tabs.count() == 0:
            return
        idx = self._tabs.currentIndex()
        rel = self._tabs.tabText(idx)
        ed = self._editors.get(rel)
        if ed is None:
            return
        res = cs.write_workspace_file(self._workspace, rel, ed.toPlainText())
        if not res["ok"]:
            QMessageBox.warning(self, "Save Failed", res["error"])
            return
        self._log_term(f"[SAVE] {rel} ({res['bytes']} bytes)")

    def _exec_cmd(self) -> None:
        if not self._workspace:
            self._log_term("[ERR] Open or create a project workspace first.")
            return
        cmd = self._cmd_in.text().strip()
        if not cmd:
            return
        self._cmd_in.clear()
        self._log_term(f"> {cmd}")
        res = cs.run_workspace_command(self._workspace, cmd)
        if res.get("stdout"):
            self._log_term(res["stdout"].rstrip())
        if res.get("stderr"):
            self._log_term(res["stderr"].rstrip())
        if res.get("error"):
            self._log_term(f"[BLOCKED/ERR] {res['error']}")

    def _run_project(self) -> None:
        if not self._workspace:
            self._log_term("[ERR] Open or create a project workspace first.")
            return
        if (self._workspace / "app.py").is_file():
            self._cmd_in.setText("python app.py")
            self._exec_cmd()
        elif (self._workspace / "index.html").is_file():
            self._log_term(f"[PREVIEW] Open {self._workspace / 'index.html'} in your browser.")
        else:
            self._log_term("[RUN] No default entry point found (expected app.py or index.html).")

    def _quality_scan(self) -> None:
        if not self._workspace:
            self._log_term("[ERR] Open or create a project workspace first.")
            return
        res = cs.scan_workspace_quality(self._workspace)
        self._log_term(f"[QUALITY] Checked {res['files_checked']} files — {res['issue_count']} issue(s).")
        for iss in res["issues"]:
            self._log_term(f"  [{iss['severity']}] {iss['file']}: {iss['message']}")

    def _git_checkpoint(self) -> None:
        if not self._workspace:
            self._log_term("[ERR] Open or create a project workspace first.")
            return
        res = cs.git_checkpoint(self._workspace)
        if res["ok"]:
            self._log_term(f"[GIT] {res.get('message') or res.get('stdout', 'Checkpoint saved.').strip()}")
        else:
            self._log_term(f"[GIT ERR] {res.get('error') or res.get('stderr')}")

    def _review_diff(self) -> None:
        if not self._workspace:
            self._log_term("[ERR] Open a project workspace first.")
            return
        diffs = []
        for rel, ed in self._editors.items():
            disk = cs.read_workspace_file(self._workspace, rel)
            old_txt = disk.get("content", "") if disk.get("ok") else ""
            new_txt = ed.toPlainText()
            if old_txt != new_txt:
                diffs.append({
                    "path": rel,
                    "operation": "modify",
                    "diff": cs.compute_unified_diff(old_txt, new_txt, rel),
                })
        if not diffs:
            self._log_term("[DIFF] No unsaved changes to review.")
            return
        dlg = DiffReviewDialog(diffs, parent=self)
        if dlg.exec() and dlg.approved:
            for d in diffs:
                ed = self._editors.get(d["path"])
                if ed is not None:
                    cs.write_workspace_file(self._workspace, d["path"], ed.toPlainText())
            self._log_term(f"[DIFF] Approved and saved {len(diffs)} file(s).")

    def _index_project(self) -> None:
        if not self._workspace:
            self._log_term("[ERR] Open a project workspace first.")
            return
        self._index = cs.ProjectIndex(self._workspace)
        res = self._index.build_incremental()
        self._log_term(
            f"[INDEX] Indexed {res['total_indexed']} file(s) "
            f"(updated={res['updated']}, unchanged={res['unchanged']})."
        )

    def _preview_project(self) -> None:
        if not self._workspace:
            self._log_term("[ERR] Open a project workspace first.")
            return
        if not (self._workspace / "index.html").is_file():
            self._log_term("[PREVIEW] No index.html in workspace root. Run your dev server from TERMINAL.")
            return
        if self._preview_handle:
            cs.stop_static_preview(self._preview_handle)
        handle = cs.start_static_preview(self._workspace)
        if not handle.get("ok"):
            self._log_term(f"[PREVIEW ERR] {handle.get('error')}")
            return
        self._preview_handle = handle
        self._log_term(f"[PREVIEW] Serving localhost at {handle['url']}")
        try:
            from PyQt6.QtCore import QUrl
            from PyQt6.QtWebEngineWidgets import QWebEngineView
            pv = QDialog(self)
            pv.setWindowTitle(f"MIKEY Live Preview — {handle['url']}")
            pv.resize(1024, 680)
            lay = QVBoxLayout(pv)
            view = QWebEngineView(pv)
            view.load(QUrl(handle["url"]))
            lay.addWidget(view, 1)
            pv.finished.connect(lambda _: cs.stop_static_preview(handle))
            pv.show()
        except Exception as exc:
            self._log_term(f"[PREVIEW] Embedded WebEngine unavailable ({exc}). Open {handle['url']} in browser.")

    def closeEvent(self, event):
        if self._preview_handle:
            cs.stop_static_preview(self._preview_handle)
            self._preview_handle = None
        super().closeEvent(event)

    def _plan_agent_task(self) -> None:
        task = self._agent_in.text().strip()
        if not task:
            return
        self._agent_in.clear()
        try:
            from core.master_supervisor import get_master_supervisor
            sp = get_master_supervisor().plan(task)
            self._agent_log.appendPlainText(
                f"TASK: {task}\n  Role: {sp.agent} | Complexity: {sp.complexity}\n"
                f"  Route: {sp.model_choice.provider}/{sp.model_choice.model}\n"
            )
        except Exception as exc:
            self._agent_log.appendPlainText(f"[PLAN ERR] {exc}")
