"""
core/career_intelligence.py — Secure Public-Profile-Only Career Intelligence Engine.

STRICT LINKEDIN & SECURITY POLICY:
- Uses ONLY the owner's publicly accessible LinkedIn profile URL or public username/ID.
- NEVER asks for, accepts, stores, or processes passwords, OAuth tokens, cookies,
  session tokens, OTPs, or recovery codes.
- NEVER bypasses authentication, privacy restrictions, or access controls.
- NEVER modifies the actual LinkedIn account — all profile improvements are read-only drafts.
- NEVER fabricates job openings, deadlines, salaries, or eligibility requirements.
- Applies `core.privacy_shield` to all saved free-text fields.
- Stores locally in gitignored `config/career_profile.json` and `memory/career_data.json`.
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

_BASE_DIR = Path(__file__).resolve().parent.parent
PROFILE_PATH = _BASE_DIR / "config" / "career_profile.json"
DATA_PATH = _BASE_DIR / "memory" / "career_data.json"
_LOCK = threading.RLock()

_SLUG_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9\-_]{1,98}[A-Za-z0-9])?$")
_FORBIDDEN_AUTH_RE = re.compile(
    r"(?i)(password|passwd|otp|cookie|session[_-]?token|li_at|oauth|access[_-]?token|recovery[_-]?code|bearer\s+)"
)

ALLOWED_OPPORTUNITY_STATUSES: tuple[str, ...] = (
    "SAVED", "PREPARING", "APPLIED", "INTERVIEW", "OFFER", "REJECTED",
)

CORE_SKILLS: tuple[str, ...] = (
    "Python", "Java", "AI/ML", "Cloud Computing", "Cybersecurity",
    "Web Development", "Data Structures", "DBMS", "Communication",
    "Aptitude", "Interview Prep",
)

_INTERVIEW_BANKS: dict[str, list[str]] = {
    "hr": [
        "Tell me about yourself and what motivates you to apply for this role.",
        "Describe a challenge you faced on a project and how you handled it.",
        "What are your biggest strengths and one area you are actively improving?",
        "Where do you see yourself growing professionally over the next two years?",
    ],
    "technical": [
        "Explain the difference between a list and a tuple in Python and when you use each.",
        "How do you debug a slow or crashing application systematically?",
        "Explain REST APIs and HTTP status codes (200, 400, 401, 403, 404, 500).",
        "How do hash maps achieve average O(1) lookup time?",
    ],
    "ai_ml": [
        "Explain overfitting vs. underfitting and two ways to reduce overfitting.",
        "How would you evaluate a classification model on an imbalanced dataset?",
        "What is the difference between supervised, unsupervised, and reinforcement learning?",
        "Walk me through an AI or LLM project you have built or want to build.",
    ],
    "cloud": [
        "Compare IaaS, PaaS, and SaaS with real-world examples.",
        "How do you secure API keys and secrets in a cloud deployment?",
        "Explain horizontal vs. vertical scaling and when to choose each.",
    ],
    "cybersecurity": [
        "Explain the CIA triad (Confidentiality, Integrity, Availability) with examples.",
        "What is the difference between authentication and authorization?",
        "How do you protect a web app from SQL injection and XSS?",
    ],
    "internship": [
        "Why are you interested in this specific internship and what do you hope to learn?",
        "Tell me about a mini-project or coursework you are most proud of.",
        "How do you manage deadlines when balancing college and project work?",
    ],
    "campus": [
        "Why should our company hire you as a fresher?",
        "Tell me about a time you collaborated in a team under tight deadlines.",
        "Are you comfortable learning new technologies quickly? Give an example.",
    ],
    "behavioral": [
        "Describe a time you received critical feedback and what you changed.",
        "Tell me about a mistake you made in a project and how you resolved it.",
        "Describe a situation where you had to learn something unfamiliar fast.",
    ],
}

_SKILL_ROADMAPS: dict[str, list[str]] = {
    "Python": ["Core syntax & data types", "Functions, OOP & modules", "File I/O, JSON & error handling", "FastAPI / PyQt6 mini-project", "Unit testing with pytest"],
    "Java": ["OOP pillars & collections", "Exception handling & streams", "JDBC & Spring Boot basics", "DSA problem solving in Java"],
    "AI/ML": ["NumPy & Pandas", "Scikit-learn supervised models", "Model evaluation metrics", "Deep learning / PyTorch basics", "RAG & LLM engineering project"],
    "Cloud Computing": ["Linux & networking basics", "IAM & secret management", "Compute, storage & containers (Docker)", "CI/CD pipeline deployment"],
    "Cybersecurity": ["CIA triad & OWASP Top 10", "AuthN / AuthZ & TLS", "Secure coding & input validation", "Basic network & log analysis"],
    "Web Development": ["Semantic HTML & responsive CSS", "JavaScript & TypeScript", "React component architecture", "REST API integration"],
    "Data Structures": ["Arrays, strings & hash maps", "Stacks, queues & linked lists", "Trees, graphs & BFS/DFS", "Dynamic programming patterns"],
    "DBMS": ["Relational schema & normalization", "SQL joins & indexing", "Transactions & ACID", "Query optimization"],
    "Communication": ["60-second self introduction", "STAR behavioral storytelling", "Explaining technical projects simply", "Email & LinkedIn outreach etiquette"],
    "Aptitude": ["Percentages, ratios & probability", "Time, speed & work", "Logical puzzles & data interpretation", "Timed mock drills"],
    "Interview Prep": ["Resume & LinkedIn polish", "3 project walkthrough scripts", "Core CS fundamentals revision", "5 mock HR + technical interviews"],
}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.is_file():
        return dict(default)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else dict(default)
    except Exception:
        return dict(default)


def _sanitize_text(text: str, limit: int = 500) -> str:
    s = str(text or "").strip()
    if _FORBIDDEN_AUTH_RE.search(s):
        return "[REDACTED_AUTH_DATA]"
    try:
        from core.privacy_shield import scan_text
        ps = scan_text(s, source="career_intelligence")
        if ps.blocked:
            return ps.redacted_text[:limit]
    except Exception:
        pass
    return s[:limit]


# ── Phase 1: Strict Public LinkedIn Profile Management ──────────────────────

def validate_linkedin_public_url(raw: str) -> tuple[bool, str, str, str]:
    """
    Validate a public LinkedIn URL or username/ID.
    Returns (ok, normalized_url, username, error_message).
    Strictly rejects auth tokens, cookies, passwords, OTPs, and non-LinkedIn URLs.
    """
    s = (raw or "").strip()
    if not s:
        return False, "", "", "Please enter a public LinkedIn profile URL or username."
    if _FORBIDDEN_AUTH_RE.search(s):
        return False, "", "", "Security policy: passwords, OTPs, cookies, and tokens are strictly forbidden."

    # Bare username/slug
    if "://" not in s and "/" not in s:
        slug = s.lstrip("@").strip()
        if not _SLUG_RE.match(slug):
            return False, "", "", "Invalid public LinkedIn username format (letters, numbers, hyphens, underscores only)."
        return True, f"https://www.linkedin.com/in/{slug}/", slug, ""

    # Full URL
    if not s.lower().startswith(("https://", "http://")):
        s = "https://" + s
    parsed = urlparse(s)
    host = (parsed.hostname or "").lower()
    if host not in ("linkedin.com", "www.linkedin.com", "in.linkedin.com"):
        return False, "", "", "Only official public LinkedIn URLs (linkedin.com/in/<username>) are accepted."
    if parsed.query or parsed.fragment:
        # Reject query parameters to avoid accidentally storing tracking/session tokens
        return False, "", "", "Please provide a clean public LinkedIn URL without query strings or tokens."

    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2 or parts[0].lower() != "in":
        return False, "", "", "URL must point to a public profile: https://www.linkedin.com/in/<username>/"
    slug = parts[1].strip()
    if not _SLUG_RE.match(slug):
        return False, "", "", "Invalid public LinkedIn profile ID in URL."
    return True, f"https://www.linkedin.com/in/{slug}/", slug, ""


def get_public_profile(profile_path: Optional[Path] = None) -> dict[str, Any]:
    p = Path(profile_path) if profile_path else PROFILE_PATH
    data = _read_json(p, {"url": "", "username": "", "tracking_paused": False, "updated_at": ""})
    return {
        "url": str(data.get("url") or ""),
        "username": str(data.get("username") or ""),
        "tracking_paused": bool(data.get("tracking_paused", False)),
        "updated_at": str(data.get("updated_at") or ""),
    }


def save_public_profile(raw_url_or_id: str, profile_path: Optional[Path] = None) -> dict[str, Any]:
    ok, url, slug, err = validate_linkedin_public_url(raw_url_or_id)
    if not ok:
        return {"ok": False, "error": err}
    p = Path(profile_path) if profile_path else PROFILE_PATH
    with _LOCK:
        cur = get_public_profile(p)
        payload = {
            "url": url,
            "username": slug,
            "tracking_paused": cur["tracking_paused"],
            "access_mode": "public_profile_only",
            "updated_at": _now(),
        }
        _atomic_write(p, payload)
    return {"ok": True, "profile": payload}


def set_career_tracking_paused(paused: bool, profile_path: Optional[Path] = None) -> dict[str, Any]:
    p = Path(profile_path) if profile_path else PROFILE_PATH
    with _LOCK:
        cur = get_public_profile(p)
        cur["tracking_paused"] = bool(paused)
        cur["access_mode"] = "public_profile_only"
        cur["updated_at"] = _now()
        _atomic_write(p, cur)
    return {"ok": True, "profile": cur}


def delete_public_profile(profile_path: Optional[Path] = None) -> dict[str, Any]:
    p = Path(profile_path) if profile_path else PROFILE_PATH
    with _LOCK:
        if p.exists():
            p.unlink()
    return {"ok": True, "deleted": True}


# ── Phase 2: Read-Only Profile Analyzer & Optimization Drafts ───────────────

def analyze_profile_draft(
    *,
    headline: str = "",
    about: str = "",
    skills: Optional[list[str]] = None,
    education: str = "",
    projects: str = "",
    certifications: str = "",
    experience: str = "",
) -> dict[str, Any]:
    """
    Analyze publicly visible or owner-pasted profile sections and return
    honest completeness score + read-only improvement drafts.
    Never modifies LinkedIn or bypasses authentication.
    """
    h = _sanitize_text(headline, 220)
    ab = _sanitize_text(about, 1200)
    sk = [_sanitize_text(x, 60) for x in (skills or []) if str(x).strip()]
    edu = _sanitize_text(education, 300)
    proj = _sanitize_text(projects, 600)
    cert = _sanitize_text(certifications, 400)
    exp = _sanitize_text(experience, 600)

    missing: list[str] = []
    suggestions: list[str] = []
    score = 0

    if len(h) >= 25:
        score += 18
    else:
        missing.append("Strong Headline")
        suggestions.append("Headline draft: 'Aspiring AI & Software Engineer | Python · AI/ML · Cloud · Building Real-World Projects'")
    if len(ab) >= 80:
        score += 18
    else:
        missing.append("Detailed About Section")
        suggestions.append("About draft: Summarize your core focus, 2 key projects with outcomes, top technical skills, and internship goal in 3 short paragraphs.")
    if len(sk) >= 5:
        score += 18
    else:
        missing.append("Skills (at least 5 core skills)")
        suggestions.append("Add core skills matching target roles: Python, SQL, Git, Data Structures, REST APIs, Cloud Basics, Problem Solving.")
    if edu:
        score += 12
    else:
        missing.append("Education")
    if proj:
        score += 16
    else:
        missing.append("Projects with measurable impact")
        suggestions.append("Add 2–3 projects stating Problem → Tech Stack → Result (with GitHub links).")
    if cert:
        score += 9
    else:
        missing.append("Certifications")
    if exp:
        score += 9
    else:
        suggestions.append("If you have no formal experience yet, highlight hackathons, open-source contributions, or college lab projects.")

    return {
        "score": min(100, score),
        "missing_sections": missing,
        "suggestions": suggestions,
        "read_only_note": "All edits are drafts only — MIKEY never modifies your LinkedIn account.",
    }


# ── Phase 3: Opportunity Tracker & Skill Matching ───────────────────────────

def _empty_data() -> dict[str, Any]:
    return {
        "opportunities": [],
        "skills": {s: 0 for s in CORE_SKILLS},
        "interview_history": [],
    }


def compute_skill_match(
    user_skills: list[str],
    required_skills: list[str],
    preferred_skills: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Compute honest skill match percentage, eligibility tier, and missing skills."""
    u = {s.strip().lower() for s in (user_skills or []) if s.strip()}
    req = [s.strip() for s in (required_skills or []) if s.strip()]
    pref = [s.strip() for s in (preferred_skills or []) if s.strip()]
    if not req:
        return {
            "match_pct": 0.0,
            "eligibility": "POTENTIALLY_ELIGIBLE",
            "missing_required": [],
            "missing_preferred": pref,
            "roadmap": [],
        }

    req_hits = [s for s in req if s.lower() in u]
    missing_req = [s for s in req if s.lower() not in u]
    pref_hits = [s for s in pref if s.lower() in u]
    missing_pref = [s for s in pref if s.lower() not in u]

    req_score = len(req_hits) / len(req)
    pref_score = (len(pref_hits) / len(pref)) if pref else req_score
    pct = round((req_score * 0.8 + pref_score * 0.2) * 100.0, 1)

    if req_score >= 0.75:
        elig = "ELIGIBLE"
    elif req_score >= 0.40:
        elig = "POTENTIALLY_ELIGIBLE"
    else:
        elig = "NOT_ELIGIBLE"

    roadmap = [f"Study & practice: {sk}" for sk in missing_req[:5]]
    return {
        "match_pct": pct,
        "eligibility": elig,
        "missing_required": missing_req,
        "missing_preferred": missing_pref,
        "roadmap": roadmap,
    }


def add_opportunity(
    *,
    company: str,
    title: str,
    location: str = "",
    kind: str = "Internship",
    required_skills: Optional[list[str]] = None,
    preferred_skills: Optional[list[str]] = None,
    deadline: str = "",
    compensation: str = "",
    application_url: str = "",
    source: str = "Manual / Official Page",
    data_path: Optional[Path] = None,
) -> dict[str, Any]:
    comp = _sanitize_text(company, 120)
    ttl = _sanitize_text(title, 160)
    if not comp or not ttl:
        return {"ok": False, "error": "Company name and job title are required."}
    url = (application_url or "").strip()
    if url and not url.lower().startswith(("https://", "http://")):
        return {"ok": False, "error": "Official application link must start with https:// or http://."}

    p = Path(data_path) if data_path else DATA_PATH
    with _LOCK:
        store = _read_json(p, _empty_data())
        item = {
            "id": f"opp_{uuid.uuid4().hex[:8]}",
            "company": comp,
            "title": ttl,
            "location": _sanitize_text(location, 100),
            "type": _sanitize_text(kind, 40),
            "required_skills": [_sanitize_text(s, 50) for s in (required_skills or []) if str(s).strip()],
            "preferred_skills": [_sanitize_text(s, 50) for s in (preferred_skills or []) if str(s).strip()],
            "deadline": _sanitize_text(deadline, 40),
            "compensation": _sanitize_text(compensation, 60),
            "application_url": url[:300],
            "source": _sanitize_text(source, 80),
            "status": "SAVED",
            "discovered_at": _now(),
        }
        store.setdefault("opportunities", []).append(item)
        _atomic_write(p, store)
    return {"ok": True, "opportunity": item}


def list_opportunities(data_path: Optional[Path] = None) -> list[dict[str, Any]]:
    p = Path(data_path) if data_path else DATA_PATH
    return list(_read_json(p, _empty_data()).get("opportunities") or [])


def update_opportunity_status(opp_id: str, status: str, data_path: Optional[Path] = None) -> dict[str, Any]:
    st = (status or "").strip().upper()
    if st not in ALLOWED_OPPORTUNITY_STATUSES:
        return {"ok": False, "error": f"Invalid status. Allowed: {ALLOWED_OPPORTUNITY_STATUSES}"}
    p = Path(data_path) if data_path else DATA_PATH
    with _LOCK:
        store = _read_json(p, _empty_data())
        for item in store.get("opportunities") or []:
            if item.get("id") == opp_id:
                item["status"] = st
                _atomic_write(p, store)
                return {"ok": True, "opportunity": item}
    return {"ok": False, "error": f"Opportunity not found: {opp_id}"}


def delete_opportunity(opp_id: str, data_path: Optional[Path] = None) -> dict[str, Any]:
    p = Path(data_path) if data_path else DATA_PATH
    with _LOCK:
        store = _read_json(p, _empty_data())
        before = len(store.get("opportunities") or [])
        store["opportunities"] = [x for x in (store.get("opportunities") or []) if x.get("id") != opp_id]
        if len(store["opportunities"]) == before:
            return {"ok": False, "error": f"Opportunity not found: {opp_id}"}
        _atomic_write(p, store)
    return {"ok": True, "deleted": opp_id}


# ── Phase 4: HR & Technical Interview Coach ─────────────────────────────────

def get_interview_question(kind: str = "hr", index: int = 0) -> dict[str, Any]:
    key = (kind or "hr").strip().lower()
    bank = _INTERVIEW_BANKS.get(key) or _INTERVIEW_BANKS["hr"]
    q = bank[index % len(bank)]
    return {"type": key if key in _INTERVIEW_BANKS else "hr", "index": index % len(bank), "total": len(bank), "question": q}


def evaluate_interview_answer(question: str, answer: str, kind: str = "hr") -> dict[str, Any]:
    """Evaluate a candidate's answer deterministically for structure, clarity, and depth."""
    ans = _sanitize_text(answer, 1500)
    words = ans.split()
    wc = len(words)
    if wc == 0:
        return {
            "score": 0,
            "clarity": "EMPTY",
            "feedback": "No answer provided yet. Aim for a clear 3–5 sentence response.",
            "stronger_tip": "Use STAR: Situation → Task → Action → Result.",
        }

    low = ans.lower()
    has_structure = any(k in low for k in ("first", "because", "therefore", "result", "learned", "built", "solved", "example", "situation", "action"))
    has_metrics = bool(re.search(r"\b\d+%?|\b(hours|days|users|files|tests|ms|seconds)\b", low))
    has_filler = low.count("umm") + low.count("uhh") + low.count("like basically")

    score = 45
    if 25 <= wc <= 180:
        score += 20
    elif wc >= 10:
        score += 10
    if has_structure:
        score += 20
    if has_metrics:
        score += 15
    score = max(10, min(100, score - has_filler * 5))

    tips: list[str] = []
    if wc < 20:
        tips.append("Expand slightly with a concrete example from a project or coursework.")
    if not has_structure:
        tips.append("Organize your answer with clear transitions (Situation → Action → Result).")
    if not has_metrics:
        tips.append("Add one measurable outcome (e.g., tests passed, speed improved, or feature delivered).")
    if has_filler:
        tips.append("Pause briefly instead of using filler phrases.")

    return {
        "score": score,
        "clarity": "STRONG" if score >= 80 else ("GOOD" if score >= 60 else "NEEDS_WORK"),
        "word_count": wc,
        "feedback": " ".join(tips) if tips else "Clear, well-structured, and specific answer!",
        "stronger_tip": "Tie your final sentence back to the role's impact and what you learned.",
    }


# ── Phase 5: Skill Development Mentor & Progress Tracking ───────────────────

def get_skill_progress(data_path: Optional[Path] = None) -> dict[str, int]:
    p = Path(data_path) if data_path else DATA_PATH
    store = _read_json(p, _empty_data())
    raw = store.get("skills") or {}
    return {s: max(0, min(100, int(raw.get(s, 0)))) for s in CORE_SKILLS}


def update_skill_progress(skill: str, pct: int, data_path: Optional[Path] = None) -> dict[str, Any]:
    if skill not in CORE_SKILLS:
        return {"ok": False, "error": f"Unknown skill: {skill}"}
    val = max(0, min(100, int(pct)))
    p = Path(data_path) if data_path else DATA_PATH
    with _LOCK:
        store = _read_json(p, _empty_data())
        skills = store.setdefault("skills", {s: 0 for s in CORE_SKILLS})
        skills[skill] = val
        _atomic_write(p, store)
    return {"ok": True, "skill": skill, "progress": val}


def get_skill_roadmap(skill: str) -> list[str]:
    return list(_SKILL_ROADMAPS.get(skill, _SKILL_ROADMAPS["Python"]))


def get_daily_plan(data_path: Optional[Path] = None) -> list[str]:
    prog = get_skill_progress(data_path)
    weakest = sorted(prog.items(), key=lambda kv: kv[1])[:3]
    return [f"{name} ({pct}%): {get_skill_roadmap(name)[min(len(get_skill_roadmap(name)) - 1, pct // 25)]}" for name, pct in weakest]


def list_interview_questions(
    category: str = "",
    query: str = "",
    classification: str = "",
) -> list[dict[str, Any]]:
    """
    Search/filter the local interview question bank with honest classification tags.
    Never falsely claims a common question was asked by a specific company.
    """
    cat = (category or "").strip().lower()
    q = (query or "").strip().lower()
    cls = (classification or "").strip().upper()
    out: list[dict[str, Any]] = []
    for k, bank in _INTERVIEW_BANKS.items():
        if cat and k != cat:
            continue
        for idx, text in enumerate(bank):
            item_cls = "COMMON"
            if cls and item_cls != cls:
                continue
            if q and q not in text.lower() and q not in k:
                continue
            out.append({
                "id": f"q_{k}_{idx + 1}",
                "category": k,
                "question": text,
                "difficulty": "MEDIUM" if k in ("ai_ml", "cloud", "cybersecurity", "technical") else "EASY",
                "classification": item_cls,
                "source_note": "Standard curated interview practice question (not claimed as a specific company leak).",
            })
    return out


def generate_weekly_report(
    profile_path: Optional[Path] = None,
    data_path: Optional[Path] = None,
) -> str:
    """Generate a concise factual weekly career progress summary from local data."""
    prof = get_public_profile(profile_path)
    opps = list_opportunities(data_path)
    prog = get_skill_progress(data_path)
    by_status: dict[str, int] = {}
    for o in opps:
        st = str(o.get("status") or "SAVED")
        by_status[st] = by_status.get(st, 0) + 1
    avg_skill = round(sum(prog.values()) / max(1, len(prog)), 1)
    lines = [
        "=== WEEKLY CAREER REPORT ===",
        f"LinkedIn Profile: {'Configured' if prof['url'] else 'Not set'}  (Tracking: {'PAUSED' if prof['tracking_paused'] else 'ACTIVE'})",
        f"Opportunities Tracked: {len(opps)}" + (f"  ({', '.join(f'{k}: {v}' for k, v in sorted(by_status.items()))})" if by_status else ""),
        f"Average Skill Progress: {avg_skill}%",
        "Next Focus Plan:",
    ]
    for item in get_daily_plan(data_path):
        lines.append(f"  • {item}")
    return "\n".join(lines)


def delete_all_career_data(profile_path: Optional[Path] = None, data_path: Optional[Path] = None) -> dict[str, Any]:
    dp = Path(data_path) if data_path else DATA_PATH
    pp = Path(profile_path) if profile_path else PROFILE_PATH
    with _LOCK:
        for path in (dp, pp):
            if path.exists():
                path.unlink()
    return {"ok": True, "deleted_all": True}
