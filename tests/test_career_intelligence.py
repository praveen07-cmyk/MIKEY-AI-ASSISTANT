"""
tests/test_career_intelligence.py — Phase 7 Security & Functional Tests.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import career_intelligence as ci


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

    # 1. Public LinkedIn URL validation
    ok1, url1, slug1, _ = ci.validate_linkedin_public_url("https://www.linkedin.com/in/praveen-dev/")
    check("url.valid_full", ok1 and slug1 == "praveen-dev" and url1 == "https://www.linkedin.com/in/praveen-dev/")

    ok2, url2, slug2, _ = ci.validate_linkedin_public_url("praveen-dev")
    check("url.valid_username", ok2 and slug2 == "praveen-dev" and "linkedin.com/in/praveen-dev/" in url2)

    ok3, _, _, err3 = ci.validate_linkedin_public_url("https://evil.com/in/praveen")
    check("url.rejects_non_linkedin", not ok3, err3)

    ok4, _, _, err4 = ci.validate_linkedin_public_url("https://www.linkedin.com/in/praveen/?session_token=abc")
    check("url.rejects_tokens_and_query", not ok4, err4)

    ok5, _, _, err5 = ci.validate_linkedin_public_url("password=secret123")
    check("url.rejects_password", not ok5, err5)

    ok6, _, _, err6 = ci.validate_linkedin_public_url("li_at=cookie_value")
    check("url.rejects_cookie", not ok6, err6)

    # 2. Storage, pause, delete & draft analyzer
    with tempfile.TemporaryDirectory() as td:
        pp = Path(td) / "career_profile.json"
        dp = Path(td) / "career_data.json"

        res = ci.save_public_profile("praveen-dev", profile_path=pp)
        check("profile.save_and_read", res["ok"] and ci.get_public_profile(pp)["username"] == "praveen-dev")
        check("profile.no_tmp_leftover", not pp.with_suffix(".tmp").exists())

        ci.set_career_tracking_paused(True, profile_path=pp)
        check("profile.pause_toggle", ci.get_public_profile(pp)["tracking_paused"] is True)

        an = ci.analyze_profile_draft(headline="Short", about="Short", skills=["Python"])
        check("analyzer.detects_missing", an["score"] < 50 and len(an["missing_sections"]) >= 3, str(an))

        # 3. Opportunity tracker & skill matching
        add_bad = ci.add_opportunity(company="Acme", title="AI Intern", application_url="javascript:alert(1)", data_path=dp)
        check("opp.rejects_bad_url", not add_bad["ok"])

        add_ok = ci.add_opportunity(
            company="Acme AI", title="ML Intern",
            required_skills=["Python", "SQL", "ML"],
            preferred_skills=["Docker"],
            application_url="https://careers.example.com/ml-intern",
            data_path=dp,
        )
        check("opp.add_and_list", add_ok["ok"] and len(ci.list_opportunities(dp)) == 1)
        oid = add_ok["opportunity"]["id"]
        check("opp.update_status", ci.update_opportunity_status(oid, "APPLIED", data_path=dp)["ok"])

        match = ci.compute_skill_match(["Python", "SQL", "ML"], ["Python", "SQL", "ML"], ["Docker"])
        check("match.eligible_pct", match["eligibility"] == "ELIGIBLE" and match["match_pct"] == 80.0, str(match))

        match_low = ci.compute_skill_match(["Python"], ["Python", "Java", "AWS", "K8s"])
        check("match.not_eligible", match_low["eligibility"] == "NOT_ELIGIBLE" and len(match_low["missing_required"]) == 3)

        # 4. HR Interview Coach
        q = ci.get_interview_question("hr", 0)
        ev_empty = ci.evaluate_interview_answer(q["question"], "")
        ev_good = ci.evaluate_interview_answer(
            q["question"],
            "First, I built a Python AI assistant project where I fixed 5 bugs and improved latency by 40%. "
            "Because of that result, I learned how to design reliable systems and collaborate clearly with users.",
        )
        check("coach.empty_and_good", ev_empty["score"] == 0 and ev_good["score"] >= 80, f"good={ev_good}")

        # 5. Skill Mentor & full deletion
        ci.update_skill_progress("Python", 75, data_path=dp)
        check("mentor.progress_and_plan", ci.get_skill_progress(dp)["Python"] == 75 and len(ci.get_daily_plan(dp)) == 3)

        ci.delete_all_career_data(profile_path=pp, data_path=dp)
        check("data.delete_all", not pp.exists() and not dp.exists())

    # 6. .gitignore check
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    check("security.gitignored", "config/career_profile.json" in gi and "memory/career_data.json" in gi)

    print(f"[SUMMARY] PASSED={passed} FAILED={failed} TOTAL={passed + failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run_tests())
