"""
gui/career_ui.py — Career Intelligence & Public LinkedIn Profile Dialog.

Matches MIKEY's dark navy & cyan crystal theme; runs as an opaque top-level
modal so it never overlaps the 3D anime companion.
STRICT PUBLIC-PROFILE-ONLY UI: zero password, OAuth, cookie, or OTP inputs.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QMessageBox, QProgressBar, QPushButton, QSpinBox, QTabWidget,
    QTextEdit, QVBoxLayout, QWidget,
)

from core import career_intelligence as ci
from core import career_resume as cr
from gui.style import px_font
from gui.theme import C


class CareerIntelligenceDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("MIKEY — Career Intelligence (Public Profile Only)")
        self.resize(760, 620)
        self._q_idx = 0
        from gui.liquid_glass import glass_dialog_qss
        self.setStyleSheet(glass_dialog_qss())

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        title = QLabel("💼  CAREER INTELLIGENCE  ·  PUBLIC PROFILE ONLY")
        title.setFont(px_font(12, QFont.Weight.Bold, spacing=1.4))
        title.setStyleSheet("color: #ffffff;")
        hdr.addWidget(title)
        hdr.addStretch()
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(30, 28)
        close_btn.setStyleSheet("padding: 0px; font-size: 13px; font-weight: 700;")
        close_btn.clicked.connect(self.close)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        note = QLabel("Strict policy: public LinkedIn URL/ID only. No passwords, OAuth, cookies, OTPs, or account edits.")
        note.setStyleSheet("color: #7ceeff; font-size: 11px;")
        root.addWidget(note)

        tabs = QTabWidget()
        tabs.addTab(self._build_profile_tab(), "LinkedIn Profile")
        tabs.addTab(self._build_resume_tab(), "Resume && ATS")
        tabs.addTab(self._build_opps_tab(), "Opportunities")
        tabs.addTab(self._build_coach_tab(), "HR Coach")
        tabs.addTab(self._build_mentor_tab(), "Skill Mentor")
        root.addWidget(tabs, 1)

    def _build_profile_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(8)
        prof = ci.get_public_profile()

        row = QHBoxLayout()
        self._li_input = QLineEdit(prof["url"])
        self._li_input.setPlaceholderText("https://www.linkedin.com/in/your-public-username/")
        row.addWidget(self._li_input, 1)
        btn_save = QPushButton("SAVE")
        btn_save.clicked.connect(self._save_profile)
        row.addWidget(btn_save)
        btn_del = QPushButton("REMOVE")
        btn_del.clicked.connect(self._remove_profile)
        row.addWidget(btn_del)
        lay.addLayout(row)

        self._prof_status = QLabel(
            f"Saved: {prof['url'] or 'None'}  ·  Tracking: {'PAUSED' if prof['tracking_paused'] else 'ACTIVE'}"
        )
        self._prof_status.setStyleSheet("color: #bfefff;")
        lay.addWidget(self._prof_status)

        ctrl = QHBoxLayout()
        btn_pause = QPushButton("PAUSE / RESUME TRACKING")
        btn_pause.clicked.connect(self._toggle_pause)
        ctrl.addWidget(btn_pause)
        btn_wipe = QPushButton("DELETE ALL CAREER DATA")
        btn_wipe.clicked.connect(self._wipe_all)
        ctrl.addWidget(btn_wipe)
        ctrl.addStretch()
        lay.addLayout(ctrl)

        lay.addWidget(QLabel("Draft Profile Analyzer (paste your public headline/about/skills — read-only):"))
        self._draft_headline = QLineEdit()
        self._draft_headline.setPlaceholderText("Headline draft…")
        lay.addWidget(self._draft_headline)
        self._draft_about = QTextEdit()
        self._draft_about.setFixedHeight(78)
        self._draft_about.setPlaceholderText("About section draft…")
        lay.addWidget(self._draft_about)
        self._draft_skills = QLineEdit()
        self._draft_skills.setPlaceholderText("Skills (comma-separated, e.g. Python, SQL, Git, AI/ML)")
        lay.addWidget(self._draft_skills)
        btn_an = QPushButton("ANALYZE DRAFT")
        btn_an.clicked.connect(self._analyze_draft)
        lay.addWidget(btn_an)
        self._draft_out = QTextEdit()
        self._draft_out.setReadOnly(True)
        lay.addWidget(self._draft_out, 1)
        return w

    def _save_profile(self):
        res = ci.save_public_profile(self._li_input.text())
        if not res["ok"]:
            QMessageBox.warning(self, "Invalid Public Profile", res["error"])
            return
        p = res["profile"]
        self._li_input.setText(p["url"])
        self._prof_status.setText(f"Saved: {p['url']}  ·  Tracking: {'PAUSED' if p['tracking_paused'] else 'ACTIVE'}")

    def _remove_profile(self):
        ci.delete_public_profile()
        self._li_input.clear()
        self._prof_status.setText("Saved: None  ·  Tracking: ACTIVE")

    def _toggle_pause(self):
        cur = ci.get_public_profile()
        res = ci.set_career_tracking_paused(not cur["tracking_paused"])
        p = res["profile"]
        self._prof_status.setText(f"Saved: {p['url'] or 'None'}  ·  Tracking: {'PAUSED' if p['tracking_paused'] else 'ACTIVE'}")

    def _wipe_all(self):
        ci.delete_all_career_data()
        self._li_input.clear()
        self._prof_status.setText("All local career data deleted.")
        self._refresh_opps()
        self._refresh_mentor()

    def _analyze_draft(self):
        skills = [s.strip() for s in self._draft_skills.text().split(",") if s.strip()]
        res = ci.analyze_profile_draft(
            headline=self._draft_headline.text(),
            about=self._draft_about.toPlainText(),
            skills=skills,
        )
        lines = [f"Completeness Score: {res['score']}/100"]
        if res["missing_sections"]:
            lines.append("Missing: " + ", ".join(res["missing_sections"]))
        for s in res["suggestions"]:
            lines.append("• " + s)
        lines.append("\n" + res["read_only_note"])
        self._draft_out.setPlainText("\n".join(lines))

    def _build_resume_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(6)
        self._resume_text = ""

        top = QHBoxLayout()
        btn_up = QPushButton("UPLOAD RESUME (.PDF / .DOCX / .TXT)")
        btn_up.clicked.connect(self._upload_resume)
        top.addWidget(btn_up)
        btn_ats = QPushButton("ESTIMATE ATS & MATCH JD")
        btn_ats.clicked.connect(self._run_ats)
        top.addWidget(btn_ats)
        btn_exp = QPushButton("EXPORT ATS .DOCX")
        btn_exp.clicked.connect(self._export_docx)
        top.addWidget(btn_exp)
        lay.addLayout(top)

        self._res_status = QLabel("Local processing only — never uploaded externally without approval.")
        self._res_status.setStyleSheet("color: #7ceeff; font-size: 11px;")
        lay.addWidget(self._res_status)

        lay.addWidget(QLabel("Optional Job Description (for JD alignment & missing keywords):"))
        self._jd_input = QTextEdit()
        self._jd_input.setFixedHeight(78)
        self._jd_input.setPlaceholderText("Paste a job or internship description here…")
        lay.addWidget(self._jd_input)

        self._ats_out = QTextEdit()
        self._ats_out.setReadOnly(True)
        self._ats_out.setPlaceholderText("Upload a resume and click ESTIMATE ATS & MATCH JD to view breakdown.")
        lay.addWidget(self._ats_out, 1)
        return w

    def _upload_resume(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Resume (Local Processing Only)", "",
            "Resumes (*.pdf *.docx *.txt)",
        )
        if not path:
            return
        res = cr.parse_resume_file(path)
        if not res["ok"]:
            QMessageBox.warning(self, "Resume Parse Error", res["error"])
            return
        self._resume_text = res["text"]
        note = f"Loaded: {res['filename']} ({res['parser']}, {res['char_count']} chars)"
        if res.get("privacy_warning"):
            note += f" — {res['privacy_warning']}"
        self._res_status.setText(note)
        self._run_ats()

    def _run_ats(self):
        if not self._resume_text.strip():
            QMessageBox.information(self, "No Resume", "Please upload a resume (.pdf, .docx, or .txt) first.")
            return
        jd = self._jd_input.toPlainText()
        ats = cr.score_ats_compatibility(self._resume_text, jd)
        bd = ats.get("breakdown", {})
        lines = [
            f"Estimated ATS Compatibility Score: {ats['overall_score']}/100  (ESTIMATE ONLY)",
            f"  • Section Completeness: {bd.get('section_completeness', 0)}%",
            f"  • Formatting & Contact: {bd.get('formatting_contact', 0)}%",
            f"  • Action Verbs & Impact: {bd.get('action_verbs_impact', 0)}%",
            f"  • Skills Relevance: {bd.get('skills_relevance', 0)}%",
            f"  • Keyword Match: {bd.get('keyword_match', 0)}%",
        ]
        if ats.get("matched_keywords"):
            lines.append("\nMatched Keywords: " + ", ".join(ats["matched_keywords"]))
        if ats.get("missing_keywords"):
            lines.append("Missing Keywords: " + ", ".join(ats["missing_keywords"]))
        if ats.get("recommendations"):
            lines.append("\nRecommendations:")
            for r in ats["recommendations"]:
                lines.append("  • " + r)
        lines.append("\n" + ats["disclaimer"])
        self._ats_out.setPlainText("\n".join(lines))

    def _export_docx(self):
        if not self._resume_text.strip():
            QMessageBox.information(self, "No Resume", "Upload a resume first to export an ATS-friendly .docx draft.")
            return
        out_path, _ = QFileDialog.getSaveFileName(self, "Save ATS-Friendly Resume", "MIKEY_ATS_Resume.docx", "Word Document (*.docx)")
        if not out_path:
            return
        secs = cr.extract_resume_sections(self._resume_text)
        first_line = next((ln.strip() for ln in self._resume_text.splitlines() if ln.strip()), "Candidate Name")
        res = cr.build_ats_resume_docx(
            full_name=first_line,
            contact_line="",
            summary=secs.get("summary", ""),
            education=secs.get("education", ""),
            skills=secs.get("skills", ""),
            projects=secs.get("projects", ""),
            experience=secs.get("experience", ""),
            certifications=secs.get("certifications", ""),
            output_path=out_path,
        )
        if not res["ok"]:
            QMessageBox.warning(self, "Export Error", res["error"])
            return
        QMessageBox.information(self, "Exported", f"ATS-friendly DOCX saved:\n{res['path']}")

    def _build_opps_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        form = QHBoxLayout()
        self._opp_co = QLineEdit()
        self._opp_co.setPlaceholderText("Company")
        self._opp_title = QLineEdit()
        self._opp_title.setPlaceholderText("Role / Internship Title")
        self._opp_url = QLineEdit()
        self._opp_url.setPlaceholderText("Official https:// apply URL")
        btn_add = QPushButton("ADD")
        btn_add.clicked.connect(self._add_opp)
        form.addWidget(self._opp_co)
        form.addWidget(self._opp_title)
        form.addWidget(self._opp_url)
        form.addWidget(btn_add)
        lay.addLayout(form)
        self._opp_list = QListWidget()
        lay.addWidget(self._opp_list, 1)
        self._refresh_opps()
        return w

    def _add_opp(self):
        res = ci.add_opportunity(
            company=self._opp_co.text(),
            title=self._opp_title.text(),
            application_url=self._opp_url.text(),
        )
        if not res["ok"]:
            QMessageBox.warning(self, "Opportunity Error", res["error"])
            return
        self._opp_co.clear()
        self._opp_title.clear()
        self._opp_url.clear()
        self._refresh_opps()

    def _refresh_opps(self):
        self._opp_list.clear()
        items = ci.list_opportunities()
        if not items:
            self._opp_list.addItem("No opportunities saved yet. Add real official job/internship links above.")
            return
        for it in items:
            self._opp_list.addItem(f"[{it['status']}] {it['company']} — {it['title']}  {it.get('application_url', '')}")

    def _build_coach_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        self._coach_kind = QComboBox()
        self._coach_kind.addItems(["hr", "technical", "ai_ml", "cloud", "cybersecurity", "internship", "campus", "behavioral"])
        top.addWidget(self._coach_kind)
        btn_q = QPushButton("NEXT QUESTION")
        btn_q.clicked.connect(self._next_q)
        top.addWidget(btn_q)
        top.addStretch()
        lay.addLayout(top)
        self._coach_q = QLabel("Click NEXT QUESTION to start your mock interview.")
        self._coach_q.setWordWrap(True)
        self._coach_q.setStyleSheet("color: #ffffff; font-size: 13px; padding: 6px;")
        lay.addWidget(self._coach_q)
        self._coach_ans = QTextEdit()
        self._coach_ans.setPlaceholderText("Type your answer here…")
        lay.addWidget(self._coach_ans, 1)
        btn_ev = QPushButton("EVALUATE ANSWER")
        btn_ev.clicked.connect(self._eval_ans)
        lay.addWidget(btn_ev)
        self._coach_out = QTextEdit()
        self._coach_out.setReadOnly(True)
        self._coach_out.setFixedHeight(110)
        lay.addWidget(self._coach_out)
        return w

    def _next_q(self):
        q = ci.get_interview_question(self._coach_kind.currentText(), self._q_idx)
        self._q_idx += 1
        self._coach_q.setText(f"[{q['type'].upper()} · Q{q['index'] + 1}/{q['total']}]  {q['question']}")
        self._coach_ans.clear()

    def _eval_ans(self):
        ev = ci.evaluate_interview_answer(self._coach_q.text(), self._coach_ans.toPlainText(), self._coach_kind.currentText())
        self._coach_out.setPlainText(
            f"Score: {ev['score']}/100 ({ev['clarity']})\n"
            f"Feedback: {ev['feedback']}\n"
            f"Tip: {ev['stronger_tip']}"
        )

    def _build_mentor_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        upd = QHBoxLayout()
        self._skill_cb = QComboBox()
        self._skill_cb.addItems(list(ci.CORE_SKILLS))
        self._skill_pct = QSpinBox()
        self._skill_pct.setRange(0, 100)
        btn_u = QPushButton("UPDATE PROGRESS %")
        btn_u.clicked.connect(self._update_skill)
        btn_rep = QPushButton("WEEKLY REPORT")
        btn_rep.clicked.connect(lambda: self._mentor_out.setPlainText(ci.generate_weekly_report()))
        upd.addWidget(self._skill_cb)
        upd.addWidget(self._skill_pct)
        upd.addWidget(btn_u)
        upd.addWidget(btn_rep)
        upd.addStretch()
        lay.addLayout(upd)
        self._mentor_out = QTextEdit()
        self._mentor_out.setReadOnly(True)
        lay.addWidget(self._mentor_out, 1)
        self._refresh_mentor()
        return w

    def _update_skill(self):
        ci.update_skill_progress(self._skill_cb.currentText(), self._skill_pct.value())
        self._refresh_mentor()

    def _refresh_mentor(self):
        prog = ci.get_skill_progress()
        lines = ["=== SKILL PROGRESS ==="]
        for s, v in prog.items():
            lines.append(f"  {s:18s} {v:3d}%")
        lines.append("\n=== DAILY FOCUS PLAN ===")
        for item in ci.get_daily_plan():
            lines.append("  • " + item)
        self._mentor_out.setPlainText("\n".join(lines))
