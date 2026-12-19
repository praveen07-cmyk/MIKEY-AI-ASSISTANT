"""
gui/github_ui.py — Sky-blue diamond crystal GitHub Management & Maintenance dialog.

Top-level frameless QDialog so native WebGL (3D anime avatar) can never render
over its controls. Displays only real GitHub API / local Git data — never
fabricates fake repositories or exposes stored tokens.
"""

from __future__ import annotations

import threading
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)

from core.github_manager import GitHubManager
from gui.style import btn_css, hud_font, mono_font, px_font
from gui.theme import C


class GitHubManagerDialog(QDialog):
    """Unified GitHub Account, Repo Health, Git Workflow & Maintenance dialog."""

    closed = pyqtSignal()
    _bg_status = pyqtSignal(dict)
    _bg_repos = pyqtSignal(dict)
    _bg_overview = pyqtSignal(dict)
    _bg_text = pyqtSignal(str, str)  # (target, text)

    def __init__(self, manager: GitHubManager, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.mgr = manager
        self._closing_emitted = False
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setObjectName("GitHubManagerDialog")
        self.setStyleSheet(
            f"#GitHubManagerDialog {{ background: {C.PANEL}; border: 2px solid {C.BORDER_B}; border-radius: 10px; }}"
            f"QTabWidget::pane {{ border: 1px solid {C.BORDER_A}; background: {C.DARK}; border-radius: 6px; }}"
            f"QTabBar::tab {{ background: {C.PANEL2}; color: {C.TEXT_DIM}; padding: 7px 12px; "
            f"border: 1px solid {C.BORDER}; border-bottom: none; border-top-left-radius: 5px; border-top-right-radius: 5px; }}"
            f"QTabBar::tab:selected {{ background: {C.DARK}; color: {C.PRI}; border-color: {C.BORDER_B}; }}"
            f"QScrollBar:vertical {{ background: {C.DARK}; width: 8px; border-radius: 4px; }}"
            f"QScrollBar::handle:vertical {{ background: {C.BORDER_B}; min-height: 24px; border-radius: 4px; }}"
            f"QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(9)

        hdr = QHBoxLayout()
        title = QLabel("🐙  GITHUB MANAGEMENT & REPO MAINTAINER")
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

        self._ws_lbl = QLabel(f"Workspace: {self.mgr.workspace}")
        self._ws_lbl.setFont(mono_font(8))
        self._ws_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        root.addWidget(self._ws_lbl)

        tabs = QTabWidget()
        tabs.addTab(self._build_repos_tab(), "Account & Repos")
        tabs.addTab(self._build_git_tab(), "Git & Code Review")
        tabs.addTab(self._build_maint_tab(), "Maintenance & Releases")
        tabs.addTab(self._build_token_tab(), "Token Setup")
        root.addWidget(tabs, stretch=1)

        self._bg_status.connect(self._on_status)
        self._bg_repos.connect(self._on_repos)
        self._bg_overview.connect(self._on_overview)
        self._bg_text.connect(self._on_text)
        self._refresh_account()

    def _box(self) -> QTextEdit:
        t = QTextEdit()
        t.setReadOnly(True)
        t.setFont(mono_font(9))
        t.setStyleSheet(
            f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER}; border-radius: 6px; padding: 8px;"
        )
        return t

    # ── Tab 1: Account & Repos ───────────────────────────────────────────────

    def _build_repos_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        self._acct_lbl = QLabel("Checking GitHub connection...")
        self._acct_lbl.setWordWrap(True)
        self._acct_lbl.setFont(mono_font(9))
        self._acct_lbl.setStyleSheet(
            f"color: {C.ACC2}; background: {C.PRI_GHO}; border: 1px solid {C.BORDER_A}; border-radius: 6px; padding: 7px 10px;"
        )
        lay.addWidget(self._acct_lbl)

        row = QHBoxLayout()
        self._repo_cmb = QComboBox()
        self._repo_cmb.setStyleSheet(
            f"QComboBox {{ background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER_A}; padding: 5px 8px; }}"
        )
        row.addWidget(self._repo_cmb, stretch=1)
        inspect_btn = QPushButton("INSPECT REPO")
        inspect_btn.setFixedHeight(30)
        inspect_btn.setStyleSheet(btn_css("primary"))
        inspect_btn.clicked.connect(self._inspect_selected_repo)
        row.addWidget(inspect_btn)
        ref_btn = QPushButton("↻")
        ref_btn.setFixedSize(30, 30)
        ref_btn.setStyleSheet(btn_css("dim"))
        ref_btn.clicked.connect(self._refresh_account)
        row.addWidget(ref_btn)
        lay.addLayout(row)

        self._repo_out = self._box()
        lay.addWidget(self._repo_out, stretch=1)
        return w

    def _refresh_account(self) -> None:
        threading.Thread(
            target=lambda: self._bg_status.emit(self.mgr.get_account_status()),
            daemon=True, name="gh-acct",
        ).start()

    def _on_status(self, st: dict) -> None:
        if st.get("connected"):
            self._acct_lbl.setText(
                f"Connected: {st.get('name')} (@{st.get('login')})  |  "
                f"Public Repos: {st.get('public_repos')}  |  git: {'yes' if st.get('git_installed') else 'no'}"
            )
            threading.Thread(
                target=lambda: self._bg_repos.emit(self.mgr.list_repositories(30)),
                daemon=True, name="gh-repos",
            ).start()
        else:
            self._acct_lbl.setText(
                f"Status: {st.get('status', 'disconnected').upper()} — {st.get('message', '')}  |  "
                f"git: {'yes' if st.get('git_installed') else 'no'}  |  gh CLI: {'yes' if st.get('gh_cli') else 'no'}"
            )
            self._repo_out.setPlainText(
                "No real GitHub data shown because no authorized token is connected.\n"
                "Open the 'Token Setup' tab to connect a fine-grained Personal Access Token."
            )

    def _on_repos(self, res: dict) -> None:
        self._repo_cmb.clear()
        if not res.get("ok"):
            self._repo_out.setPlainText(f"Could not list repos: {res.get('error')}")
            return
        repos = res.get("repos", [])
        for r in repos:
            self._repo_cmb.addItem(f"{r['full_name']} ({r['language']})", r["full_name"])
        lines = [f"Authorized repositories ({len(repos)}):", ""]
        for r in repos:
            vis = "PRIVATE" if r["private"] else "PUBLIC"
            lines.append(f"- {r['full_name']} [{vis}]  lang={r['language']}  issues={r['open_issues_count']}  updated={r['updated_at']}")
        self._repo_out.setPlainText("\n".join(lines))

    def _inspect_selected_repo(self) -> None:
        full = self._repo_cmb.currentData()
        if not full:
            return
        self._repo_out.setPlainText(f"Fetching live overview for {full}...")
        threading.Thread(
            target=lambda: self._bg_overview.emit(self.mgr.get_repo_overview(full)),
            daemon=True, name="gh-overview",
        ).start()

    def _on_overview(self, ov: dict) -> None:
        if not ov.get("ok"):
            self._repo_out.setPlainText(f"Error: {ov.get('error')}")
            return
        alerts = ov["security_alerts_open"]
        alert_str = str(alerts) if alerts is not None else "unavailable (token permission required)"
        lines = [
            f"Repository: {ov['full_name']}  (default branch: {ov['default_branch']})",
            f"Branches ({len(ov['branches'])}): {', '.join(ov['branches'][:12])}",
            f"Open Issues: {len(ov['open_issues'])}  |  Open PRs: {len(ov['open_prs'])}  |  Security Alerts: {alert_str}",
            "",
            "Recent Commits:",
        ]
        lines.extend(f"  {c['sha']}  {c['message']} ({c['author']})" for c in ov["commits"][:8])
        if ov["ci_runs"]:
            lines.append("\nCI / Workflow Runs:")
            lines.extend(f"  - {r['name']}: {r['status']}" for r in ov["ci_runs"])
        if ov["open_prs"]:
            lines.append("\nOpen Pull Requests:")
            lines.extend(f"  #{p['number']} {p['title']} ({p['head']} → {p['base']})" for p in ov["open_prs"][:8])
        self._repo_out.setPlainText("\n".join(lines))

    # ── Tab 2: Local Git Workflow & Pre-Commit Review ────────────────────────

    def _build_git_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        for label, fn in (
            ("STATUS", self._git_status),
            ("AI DIFF REVIEW", self._git_review),
        ):
            b = QPushButton(label)
            b.setFixedHeight(30)
            b.setStyleSheet(btn_css("primary"))
            b.clicked.connect(fn)
            bar.addWidget(b)
        self._branch_in = QLineEdit()
        self._branch_in.setPlaceholderText("New branch name (e.g. feat/my-update)")
        self._branch_in.setStyleSheet(
            f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER_A}; border-radius: 5px; padding: 5px 8px;"
        )
        bar.addWidget(self._branch_in, stretch=1)
        br_btn = QPushButton("CREATE BRANCH")
        br_btn.setFixedHeight(30)
        br_btn.setStyleSheet(btn_css("dim"))
        br_btn.clicked.connect(self._git_branch)
        bar.addWidget(br_btn)
        lay.addLayout(bar)

        commit_row = QHBoxLayout()
        self._commit_in = QLineEdit()
        self._commit_in.setPlaceholderText("Conventional commit message (e.g. feat: add ...)")
        self._commit_in.setStyleSheet(
            f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER_A}; border-radius: 5px; padding: 5px 8px;"
        )
        commit_row.addWidget(self._commit_in, stretch=1)
        cm_btn = QPushButton("SAFE COMMIT")
        cm_btn.setFixedHeight(30)
        cm_btn.setStyleSheet(btn_css("dim"))
        cm_btn.clicked.connect(self._git_commit)
        commit_row.addWidget(cm_btn)
        lay.addLayout(commit_row)

        self._git_out = self._box()
        lay.addWidget(self._git_out, stretch=1)
        return w

    def _git_status(self) -> None:
        st = self.mgr.local_git_status()
        if not st.get("ok"):
            self._git_out.setPlainText(f"Git status: {st.get('error')}")
            return
        lines = [
            f"Branch: {st['branch']}" + ("  [PROTECTED]" if st["protected"] else ""),
            f"Changed entries: {len(st['status_lines'])}",
            "",
            *(st["status_lines"] or ["(clean working tree)"]),
            "",
            "Recent commits:",
            *(st["recent_commits"] or ["(none)"]),
        ]
        self._git_out.setPlainText("\n".join(lines))

    def _git_review(self) -> None:
        rv = self.mgr.review_changes()
        if not rv.get("ok"):
            self._git_out.setPlainText(f"Review: {rv.get('error')}")
            return
        self._commit_in.setText(rv["suggested_commit"])
        lines = [
            f"Branch: {rv['branch']}  |  Protected: {rv['protected']}  |  Changed: {rv['changed_files']}",
            f"Safe to commit: {'YES' if rv['safe_to_commit'] else 'NO (BLOCKED)'}",
            f"Suggested commit: {rv['suggested_commit']}",
        ]
        if rv["findings"]:
            lines.append("\nFindings:")
            lines.extend(f"  [{f['severity'].upper()}] {f['issue']}" for f in rv["findings"])
        if rv["diff_preview"]:
            lines.append("\nDiff preview:\n" + rv["diff_preview"])
        self._git_out.setPlainText("\n".join(lines))

    def _git_branch(self) -> None:
        res = self.mgr.create_branch(self._branch_in.text())
        self._git_out.setPlainText(str(res.get("message") or res.get("error") or res))

    def _git_commit(self) -> None:
        res = self.mgr.safe_commit(self._commit_in.text())
        if res.get("ok"):
            self._git_out.setPlainText(f"Committed on {res['branch']}:\n{res['message']}")
        else:
            self._git_out.setPlainText(f"Commit blocked: {res.get('error')}")

    # ── Tab 3: Maintenance & Release Notes ───────────────────────────────────

    def _build_maint_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        m_btn = QPushButton("🔍  ANALYZE MAINTENANCE")
        m_btn.setFixedHeight(30)
        m_btn.setStyleSheet(btn_css("primary"))
        m_btn.clicked.connect(self._run_maint)
        bar.addWidget(m_btn)

        rn_btn = QPushButton("📝  GENERATE RELEASE NOTES")
        rn_btn.setFixedHeight(30)
        rn_btn.setStyleSheet(btn_css("dim"))
        rn_btn.clicked.connect(self._gen_notes)
        bar.addWidget(rn_btn)
        bar.addStretch()
        lay.addLayout(bar)

        self._maint_out = self._box()
        lay.addWidget(self._maint_out, stretch=1)
        return w

    def _run_maint(self) -> None:
        self._maint_out.setPlainText("Running repository maintenance analysis...")

        def _work():
            r = self.mgr.analyze_maintenance()
            h = r["health"]
            lines = [
                f"Workspace: {r['workspace']}",
                f"Health Score: {h['score']}/100 (Grade {h['grade']})",
                f"Files: {r['file_count']}  |  Lines: {r['total_lines']:,}",
                "",
                "Standard Repo Checks:",
                *(f"  [{'OK' if v else 'MISSING'}] {k}" for k, v in r["checks"].items()),
            ]
            if r["suggestions"]:
                lines.append("\nSuggestions:")
                lines.extend(f"  - {s}" for s in r["suggestions"])
            self._bg_text.emit("maint", "\n".join(lines))

        threading.Thread(target=_work, daemon=True, name="gh-maint").start()

    def _gen_notes(self) -> None:
        st = self.mgr.local_git_status()
        if not st.get("ok"):
            self._maint_out.setPlainText(f"Release notes need a git repo: {st.get('error')}")
            return
        self._maint_out.setPlainText(self.mgr.generate_release_notes(st["recent_commits"]))

    def _on_text(self, target: str, text: str) -> None:
        if target == "maint":
            self._maint_out.setPlainText(text)

    # ── Tab 4: Secure Token Setup ────────────────────────────────────────────

    def _build_token_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        info = QLabel(
            "Connect using a fine-grained GitHub Personal Access Token (least-privilege permissions).\n"
            "Tokens are stored in config/api_keys.json via config_manager and are NEVER displayed or logged."
        )
        info.setWordWrap(True)
        info.setFont(mono_font(9))
        info.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        lay.addWidget(info)

        self._tok_in = QLineEdit()
        self._tok_in.setEchoMode(QLineEdit.EchoMode.Password)
        self._tok_in.setPlaceholderText("Paste fine-grained GitHub PAT (hidden)")
        self._tok_in.setStyleSheet(
            f"background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.BORDER_A}; border-radius: 5px; padding: 7px 10px;"
        )
        lay.addWidget(self._tok_in)

        row = QHBoxLayout()
        save_btn = QPushButton("SAVE & TEST")
        save_btn.setFixedHeight(32)
        save_btn.setStyleSheet(btn_css("primary"))
        save_btn.clicked.connect(self._save_token)
        row.addWidget(save_btn)

        rem_btn = QPushButton("REMOVE TOKEN")
        rem_btn.setFixedHeight(32)
        rem_btn.setStyleSheet(btn_css("dim"))
        rem_btn.clicked.connect(self._remove_token)
        row.addWidget(rem_btn)
        row.addStretch()
        lay.addLayout(row)

        self._tok_msg = QLabel(
            "Token status: CONFIGURED" if self.mgr.is_token_configured() else "Token status: NOT SET"
        )
        self._tok_msg.setFont(mono_font(9))
        self._tok_msg.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        lay.addWidget(self._tok_msg)
        lay.addStretch()
        return w

    def _save_token(self) -> None:
        tok = self._tok_in.text().strip()
        self._tok_in.clear()
        res = self.mgr.save_token(tok)
        if res.get("ok"):
            self._tok_msg.setStyleSheet(f"color: {C.GREEN}; background: transparent;")
            self._tok_msg.setText("Token saved. Refreshing GitHub connection...")
            self._refresh_account()
        else:
            self._tok_msg.setStyleSheet(f"color: {C.RED}; background: transparent;")
            self._tok_msg.setText(str(res.get("error")))

    def _remove_token(self) -> None:
        res = self.mgr.remove_token()
        if res.get("ok"):
            self._tok_msg.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            self._tok_msg.setText("Token removed.")
            self._refresh_account()
        else:
            self._tok_msg.setStyleSheet(f"color: {C.RED}; background: transparent;")
            self._tok_msg.setText(str(res.get("error")))

    def _pick_workspace(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Git Repository Workspace", str(self.mgr.workspace))
        if folder:
            res = self.mgr.set_workspace(folder)
            if res.get("ok"):
                self._ws_lbl.setText(f"Workspace: {self.mgr.workspace}")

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
