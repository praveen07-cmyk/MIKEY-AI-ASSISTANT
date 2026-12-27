"""
tests/test_career_v2.py — Phase 12 Tests for MIKEY Career Intelligence 2.0.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import career_intelligence as ci
from core import career_resume as cr


def run_tests() -> int:
    passed = 0
    failed = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"[PASS] {name}")
        else:
            failed += 1
            print(f"[FAIL] {name}: {detail}")

    sample_resume = """
Praveen P.
praveen@example.com | +91 9876543210 | linkedin.com/in/praveen-dev | github.com/praveen07-cmyk

Summary
Motivated Computer Science student building Python, AI/ML, and desktop automation applications.

Education
B.E. Computer Science and Engineering (2023 - 2027)

Skills
Python, SQL, Git, GitHub, FastAPI, Machine Learning, Pandas, Data Structures, REST API

Projects
- Built MIKEY AI Assistant using Python and PyQt6, reducing repeated lookup latency by 40%.
- Implemented automated test suite with 51 passing unit and integration tests.

Experience
- Completed AI engineering mini-internship project deploying REST API services.
"""
    jd = "Looking for AI/ML Python Intern with Python, Machine Learning, SQL, Docker, and Git experience."

    # 1. Section extraction
    secs = cr.extract_resume_sections(sample_resume)
    check("resume.extracts_contact", secs["contact"]["has_email"] and secs["contact"]["has_linkedin"] and secs["contact"]["has_github"])
    check("resume.extracts_core_sections", all(secs[k] for k in ("summary", "education", "skills", "projects", "experience")))

    # 2. ATS scoring & honest disclaimer
    ats = cr.score_ats_compatibility(sample_resume, jd)
    check("ats.score_range_and_estimate", 55 <= ats["overall_score"] <= 100 and ats["is_estimate"] is True, str(ats))
    check("ats.detects_missing_docker", "docker" in ats["missing_keywords"], str(ats["missing_keywords"]))
    check("ats.has_disclaimer", "does not guarantee" in ats["disclaimer"].lower())

    # 3. JD Matching
    match = cr.match_resume_to_job(sample_resume, jd)
    check("match.computes_eligibility", match["eligibility"] in ("ELIGIBLE", "POTENTIALLY_ELIGIBLE") and "python" in match["strengths"], str(match))

    # 4. TXT, DOCX export & re-parse round-trip
    with tempfile.TemporaryDirectory() as td:
        txt_p = Path(td) / "sample.txt"
        txt_p.write_text(sample_resume, encoding="utf-8")
        pr_txt = cr.parse_resume_file(txt_p)
        check("parse.txt_ok", pr_txt["ok"] and pr_txt["parser"] == "txt")

        docx_p = Path(td) / "out_resume.docx"
        ex = cr.build_ats_resume_docx(
            full_name="Praveen P.",
            contact_line="praveen@example.com | github.com/praveen07-cmyk",
            summary=secs["summary"],
            education=secs["education"],
            skills=secs["skills"],
            projects=secs["projects"],
            experience=secs["experience"],
            output_path=docx_p,
        )
        check("export.docx_created", ex["ok"] and docx_p.is_file() and ex["size_bytes"] > 1000, str(ex))

        pr_docx = cr.parse_resume_file(docx_p)
        check("parse.docx_roundtrip", pr_docx["ok"] and "MIKEY AI Assistant" in pr_docx["text"], str(pr_docx.get("error")))

        # Save & delete resume record
        sr = cr.save_resume_record("test_resume", sample_resume, store_dir=Path(td))
        check("resume.save_and_delete", sr["ok"] and cr.delete_resume_record("test_resume", store_dir=Path(td))["ok"])

        # Privacy Shield redacts card/CVV inside TXT resume
        priv_p = Path(td) / "priv.txt"
        priv_p.write_text("Summary\nCard 4111 1111 1111 1111 CVV 999\nPython", encoding="utf-8")
        pr_priv = cr.parse_resume_file(priv_p)
        check("security.privacy_shield_in_resume", pr_priv["ok"] and "4111" not in pr_priv["text"] and "999" not in pr_priv["text"], pr_priv.get("text", ""))

    # 5. Interview Question Database & Weekly Report
    qs = ci.list_interview_questions(category="ai_ml")
    check("interview.db_filters_ai_ml", len(qs) >= 2 and all(q["classification"] in ("COMMON", "AI_GENERATED", "PUBLICLY_REPORTED", "VERIFIED") for q in qs), str(qs))
    rep = ci.generate_weekly_report()
    check("report.weekly_generated", "CAREER REPORT" in rep.upper())

    # 6. .gitignore check
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    check("security.resumes_gitignored", "memory/resumes/" in gi)

    print(f"[SUMMARY] PASSED={passed} FAILED={failed} TOTAL={passed + failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run_tests())
