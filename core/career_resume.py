"""
core/career_resume.py — Local-Only Resume Parser, ATS Estimator, JD Matcher & DOCX Builder.

PRIVACY & TRUTHFULNESS RULES:
- 100% local processing by default (never uploads resume text externally).
- Supports `.pdf` (pdfplumber / PyPDF2 fallback), `.docx` (python-docx), and `.txt`.
- Original uploaded resume is NEVER modified.
- All ATS scores are clearly labeled as ESTIMATES (never claim to reproduce a
  company's proprietary ATS or guarantee interview selection).
- Never fabricates skills, experience, certifications, CGPA, or projects.
- Applies `core.privacy_shield` scanning before persisting any content.
- Local storage lives under gitignored `memory/resumes/`.
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

_BASE_DIR = Path(__file__).resolve().parent.parent
RESUMES_DIR = _BASE_DIR / "memory" / "resumes"
_LOCK = threading.RLock()

ATS_DISCLAIMER = (
    "Estimated ATS compatibility score only — does not reproduce any company's "
    "proprietary ATS algorithm and does not guarantee selection or interview calls."
)

_SECTION_HEADERS: dict[str, tuple[str, ...]] = {
    "summary": ("summary", "objective", "profile", "about"),
    "education": ("education", "academic", "qualification", "degree"),
    "skills": ("skills", "technical skills", "technologies", "tools", "competencies"),
    "projects": ("projects", "academic projects", "personal projects", "portfolio"),
    "experience": ("experience", "work experience", "internship", "internships", "employment"),
    "certifications": ("certifications", "certificates", "licenses", "courses"),
    "achievements": ("achievements", "awards", "honors", "accomplishments"),
}

_ACTION_VERBS: frozenset[str] = frozenset({
    "built", "developed", "designed", "implemented", "created", "optimized",
    "improved", "automated", "analyzed", "deployed", "tested", "reduced",
    "increased", "led", "managed", "engineered", "integrated", "resolved",
    "debugged", "architected", "delivered", "collaborated", "researched",
})

_TECH_KEYWORDS: frozenset[str] = frozenset({
    "python", "java", "javascript", "typescript", "react", "node", "sql",
    "mysql", "postgresql", "mongodb", "git", "github", "docker", "kubernetes",
    "aws", "azure", "gcp", "cloud", "linux", "rest", "api", "fastapi",
    "django", "flask", "pytorch", "tensorflow", "scikit-learn", "pandas",
    "numpy", "machine learning", "deep learning", "nlp", "llm", "ai", "ml",
    "cybersecurity", "owasp", "networking", "html", "css", "dsa",
    "data structures", "algorithms", "testing", "pytest", "ci/cd",
})

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?:\+?\d[\d\s\-]{8,14}\d)")


def parse_resume_file(file_path: str | Path) -> dict[str, Any]:
    """Parse `.pdf`, `.docx`, or `.txt` resume strictly locally without modifying source."""
    p = Path(file_path)
    if not p.is_file():
        return {"ok": False, "error": f"Resume file not found: {p}"}
    ext = p.suffix.lower()
    text = ""
    parser_used = ""
    try:
        if ext == ".txt":
            text = p.read_text(encoding="utf-8", errors="replace")
            parser_used = "txt"
        elif ext == ".docx":
            import docx  # type: ignore[import-untyped]
            d = docx.Document(str(p))
            parts = [para.text for para in d.paragraphs if para.text.strip()]
            for tbl in d.tables:
                for row in tbl.rows:
                    parts.append(" | ".join(c.text.strip() for c in row.cells if c.text.strip()))
            text = "\n".join(parts)
            parser_used = "python-docx"
        elif ext == ".pdf":
            try:
                import pdfplumber  # type: ignore[import-untyped]
                with pdfplumber.open(str(p)) as pdf:
                    pages = [(pg.extract_text() or "") for pg in pdf.pages]
                text = "\n".join(pages).strip()
                parser_used = "pdfplumber"
            except Exception:
                text = ""
            if not text:
                import PyPDF2  # type: ignore[import-untyped]
                with p.open("rb") as fh:
                    reader = PyPDF2.PdfReader(fh)
                    text = "\n".join((pg.extract_text() or "") for pg in reader.pages).strip()
                parser_used = "PyPDF2"
        else:
            return {"ok": False, "error": f"Unsupported resume format '{ext}'. Use .pdf, .docx, or .txt."}
    except Exception as exc:
        return {"ok": False, "error": f"Failed to parse {p.name}: {type(exc).__name__}: {exc}"}

    if not text.strip():
        return {
            "ok": False,
            "error": "No selectable text extracted. If this is a scanned PDF, enable OCR or upload a text-based PDF/DOCX/TXT.",
        }

    # Privacy Shield check (never leak financial credentials into logs/memory)
    privacy_warning = ""
    try:
        from core.privacy_shield import scan_text
        ps = scan_text(text, source="career_resume")
        if ps.blocked:
            text = ps.redacted_text
            privacy_warning = "Privacy Shield redacted potentially sensitive financial data detected in resume."
    except Exception:
        pass

    sections = extract_resume_sections(text)
    return {
        "ok": True,
        "filename": p.name,
        "format": ext.lstrip("."),
        "parser": parser_used,
        "char_count": len(text),
        "text": text,
        "sections": sections,
        "privacy_warning": privacy_warning,
    }


def extract_resume_sections(text: str) -> dict[str, Any]:
    """Deterministically extract standard resume sections and contact metadata."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    buckets: dict[str, list[str]] = {k: [] for k in _SECTION_HEADERS}
    current: Optional[str] = None

    for ln in lines:
        low = re.sub(r"[:\-_]+$", "", ln.lower()).strip()
        matched = None
        if len(low) <= 32:
            for sec, aliases in _SECTION_HEADERS.items():
                if low in aliases or any(low == a for a in aliases):
                    matched = sec
                    break
        if matched is not None:
            current = matched
            continue
        if current is not None:
            buckets[current].append(ln)

    has_email = bool(_EMAIL_RE.search(text or ""))
    has_phone = bool(_PHONE_RE.search(text or ""))
    has_linkedin = "linkedin.com/in/" in (text or "").lower()
    has_github = "github.com/" in (text or "").lower()

    return {
        "contact": {
            "has_email": has_email,
            "has_phone": has_phone,
            "has_linkedin": has_linkedin,
            "has_github": has_github,
        },
        **{k: "\n".join(v).strip() for k, v in buckets.items()},
    }


def _extract_jd_keywords(job_description: str, limit: int = 16) -> list[str]:
    low = (job_description or "").lower()
    found: list[str] = []
    for kw in sorted(_TECH_KEYWORDS):
        pat = r"\b" + re.escape(kw) + r"\b"
        if re.search(pat, low):
            found.append(kw)
    if found:
        return found[:limit]
    # Fallback: pick distinctive lowercase words >= 5 chars
    stop = {"about", "their", "which", "would", "could", "should", "using", "build", "working", "years", "skills", "experience", "strong", "ability"}
    seen: set[str] = set()
    for w in re.findall(r"[a-zA-Z]{5,}", low):
        if w not in stop and w not in seen:
            seen.add(w)
            found.append(w)
            if len(found) >= limit:
                break
    return found


def score_ats_compatibility(resume_text: str, job_description: str = "") -> dict[str, Any]:
    """
    Calculate an honest ESTIMATED ATS compatibility score (0–100) with transparent
    factor breakdown and improvement advice.
    """
    txt = (resume_text or "").strip()
    if not txt:
        return {
            "overall_score": 0,
            "is_estimate": True,
            "disclaimer": ATS_DISCLAIMER,
            "error": "Empty resume text.",
        }
    low = txt.lower()
    secs = extract_resume_sections(txt)
    contact = secs["contact"]

    # 1. Section completeness (0-25)
    core_keys = ("summary", "education", "skills", "projects", "experience")
    present_core = sum(1 for k in core_keys if secs.get(k))
    sec_score = round((present_core / len(core_keys)) * 100)
    weak_sections = [k for k in core_keys if not secs.get(k)]

    # 2. Formatting & contact (0-20)
    words = len(txt.split())
    fmt_pts = 0
    if 150 <= words <= 950:
        fmt_pts += 40
    elif words >= 80:
        fmt_pts += 22
    if contact["has_email"]:
        fmt_pts += 20
    if contact["has_phone"]:
        fmt_pts += 15
    if contact["has_linkedin"] or contact["has_github"]:
        fmt_pts += 15
    if "\t" not in txt and len(txt.splitlines()) >= 10:
        fmt_pts += 10
    fmt_score = min(100, fmt_pts)

    # 3. Action verbs & impact (0-15)
    verb_hits = sum(1 for v in _ACTION_VERBS if re.search(rf"\b{v}\b", low))
    has_nums = len(re.findall(r"\b\d+%?\b", txt))
    action_score = min(100, verb_hits * 14 + min(30, has_nums * 6))

    # 4. Skills relevance (0-15)
    tech_hits = [kw for kw in sorted(_TECH_KEYWORDS) if re.search(rf"\b{re.escape(kw)}\b", low)]
    skills_score = min(100, len(tech_hits) * 10)

    # 5. Keyword match against JD (or general tech baseline) (0-25)
    jd_kws = _extract_jd_keywords(job_description) if job_description.strip() else []
    missing_kws: list[str] = []
    matched_kws: list[str] = []
    if jd_kws:
        for kw in jd_kws:
            if re.search(rf"\b{re.escape(kw)}\b", low):
                matched_kws.append(kw)
            else:
                missing_kws.append(kw)
        kw_score = round((len(matched_kws) / len(jd_kws)) * 100)
    else:
        kw_score = skills_score
        matched_kws = tech_hits[:10]

    overall = round(
        sec_score * 0.25
        + fmt_score * 0.20
        + action_score * 0.15
        + skills_score * 0.15
        + kw_score * 0.25
    )

    recs: list[str] = []
    if weak_sections:
        recs.append("Add or clearly label missing sections: " + ", ".join(s.title() for s in weak_sections) + ".")
    if not contact["has_email"]:
        recs.append("Include a professional email address in the header.")
    if not contact["has_linkedin"] and not contact["has_github"]:
        recs.append("Add your public LinkedIn URL and/or GitHub link.")
    if missing_kws:
        recs.append("Only if truthfully accurate, highlight experience with: " + ", ".join(missing_kws[:6]) + ".")
    if verb_hits < 4:
        recs.append("Start project/experience bullets with strong action verbs (Built, Implemented, Optimized, Tested).")
    if has_nums < 2:
        recs.append("Add real measurable results where available (e.g., tests passed, users served, latency reduced).")

    return {
        "overall_score": max(0, min(100, overall)),
        "is_estimate": True,
        "disclaimer": ATS_DISCLAIMER,
        "breakdown": {
            "section_completeness": sec_score,
            "formatting_contact": fmt_score,
            "action_verbs_impact": action_score,
            "skills_relevance": skills_score,
            "keyword_match": kw_score,
        },
        "matched_keywords": matched_kws,
        "missing_keywords": missing_kws,
        "weak_sections": weak_sections,
        "word_count": words,
        "recommendations": recs,
    }


def match_resume_to_job(resume_text: str, job_description: str) -> dict[str, Any]:
    """Compare resume against a job description honestly without fabricating skills."""
    ats = score_ats_compatibility(resume_text, job_description)
    kw_pct = ats.get("breakdown", {}).get("keyword_match", 0)
    if kw_pct >= 75:
        priority = "HIGH"
        elig = "ELIGIBLE"
    elif kw_pct >= 45:
        priority = "MEDIUM"
        elig = "POTENTIALLY_ELIGIBLE"
    else:
        priority = "LOW"
        elig = "SKILL_GAP"

    return {
        "match_pct": kw_pct,
        "estimated_ats_score": ats.get("overall_score", 0),
        "eligibility": elig,
        "application_priority": priority,
        "strengths": ats.get("matched_keywords", []),
        "missing_keywords": ats.get("missing_keywords", []),
        "roadmap": [f"Learn & build proof-of-work in: {k}" for k in ats.get("missing_keywords", [])[:5]],
        "recommendations": ats.get("recommendations", []),
        "disclaimer": ATS_DISCLAIMER,
    }


def build_ats_resume_docx(
    *,
    full_name: str,
    contact_line: str,
    summary: str = "",
    education: str = "",
    skills: str = "",
    projects: str = "",
    experience: str = "",
    certifications: str = "",
    role_template: str = "General Professional",
    output_path: str | Path,
) -> dict[str, Any]:
    """
    Generate a clean, single-column ATS-friendly `.docx` resume using ONLY
    owner-provided facts. Never fabricates details.
    """
    name = (full_name or "").strip()
    if not name:
        return {"ok": False, "error": "Owner name is required to generate a resume."}
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        import docx  # type: ignore[import-untyped]
        from docx.shared import Pt  # type: ignore[import-untyped]

        d = docx.Document()
        p_name = d.add_paragraph()
        r_name = p_name.add_run(name)
        r_name.bold = True
        r_name.font.size = Pt(16)
        if contact_line.strip():
            p_c = d.add_paragraph(contact_line.strip())
            for r in p_c.runs:
                r.font.size = Pt(9.5)

        sections = [
            ("SUMMARY", summary),
            ("EDUCATION", education),
            ("TECHNICAL SKILLS", skills),
            ("PROJECTS", projects),
            ("EXPERIENCE", experience),
            ("CERTIFICATIONS", certifications),
        ]
        for heading, body in sections:
            if not (body or "").strip():
                continue
            d.add_heading(heading, level=2)
            for line in body.splitlines():
                ln = line.strip()
                if not ln:
                    continue
                if ln.startswith(("-", "•", "*")):
                    d.add_paragraph(ln.lstrip("-•* ").strip(), style="List Bullet")
                else:
                    d.add_paragraph(ln)
        d.save(str(out))
        return {
            "ok": True,
            "path": str(out),
            "role_template": role_template,
            "size_bytes": out.stat().st_size,
        }
    except Exception as exc:
        return {"ok": False, "error": f"DOCX export failed: {type(exc).__name__}: {exc}"}


def save_resume_record(name: str, text: str, store_dir: Optional[Path] = None) -> dict[str, Any]:
    """Save parsed resume text locally under gitignored `memory/resumes/`."""
    target_dir = Path(store_dir) if store_dir else RESUMES_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_\-]", "_", (name or "resume"))[:60]
    p = target_dir / f"{safe}.json"
    with _LOCK:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({
                "name": name,
                "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "text": text,
            }, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(tmp, p)
    return {"ok": True, "path": str(p)}


def delete_resume_record(name: str, store_dir: Optional[Path] = None) -> dict[str, Any]:
    target_dir = Path(store_dir) if store_dir else RESUMES_DIR
    safe = re.sub(r"[^A-Za-z0-9_\-]", "_", (name or "resume"))[:60]
    p = target_dir / f"{safe}.json"
    with _LOCK:
        if p.exists():
            p.unlink()
            return {"ok": True, "deleted": True}
    return {"ok": False, "error": f"Resume record not found: {name}"}
