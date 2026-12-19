"""
actions/project_reviewer.py — Intelligent file analysis, project review, safe fixes & dev env launcher.

Design principles:
  - Fast & offline-first: real Python AST + multi-language static/security/performance/
    architecture checks run locally in milliseconds without burning API quota.
  - Optional AI enrichment via `core.gemini` (gracefully skipped on quota/network errors).
  - Security & privacy: skips `.git`, `node_modules`, `.venv`, `dist`, `build`, caches,
    and binary files; masks suspected secret values; never reads unrelated personal files.
  - Safety: `apply_fix` ALWAYS creates a timestamped backup under `.mikey_backups/` AND
    parks the write behind `core.confirm.request()` so no file is overwritten without
    explicit user confirmation.
  - Displays structured findings directly in MIKEY's HUD via `player.show_review()` /
    `player.show_content()`.
"""
from __future__ import annotations

import ast
import collections
import concurrent.futures
import datetime
import json
import os
import py_compile
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from core import confirm, outcome

_SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "env", "__pycache__",
    "dist", "build", ".next", ".nuxt", "target", "coverage",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".mikey_backups",
    ".idea", ".vscode", ".web3d_cache",
}

_EXT_LANG = {
    ".py": "Python",
    ".js": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".jsx": "React (JSX)",
    ".ts": "TypeScript",
    ".tsx": "React (TSX)",
    ".java": "Java",
    ".html": "HTML",
    ".htm": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".json": "JSON",
    ".yml": "YAML",
    ".yaml": "YAML",
    ".md": "Markdown",
    ".sql": "SQL",
    ".sh": "Shell",
    ".ps1": "PowerShell",
    ".bat": "Batch",
    ".log": "Log",
    ".txt": "Text",
}

_CODE_EXTS = {
    ".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
    ".java", ".html", ".htm", ".css", ".scss", ".sql", ".sh", ".ps1",
}

_ENTRY_NAMES = {
    "main.py", "app.py", "server.py", "manage.py", "index.js", "index.ts",
    "index.tsx", "App.tsx", "App.jsx", "Main.java", "pom.xml", "build.gradle",
    "package.json", "requirements.txt", "pyproject.toml", "Dockerfile",
    "docker-compose.yml", "README.md", "readme.md",
}

_MAX_FILE_BYTES = 250_000
_MAX_SCAN_FILES = 400

_SECRET_RE = re.compile(
    r"""(?i)\b(api[_-]?key|secret|password|passwd|access[_-]?token|auth[_-]?token|private[_-]?key)\b\s*[:=]\s*["']([^"'\n]{8,})["']"""
)
_HTTP_URL_RE = re.compile(r"""http://(?!localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])[A-Za-z0-9.-]+\.[A-Za-z]{2,}""")
_TODO_RE = re.compile(r"\b(TODO|FIXME|HACK|XXX|BUG)\b")
_LOG_ERR_RE = re.compile(
    r"(traceback|exception|error\b|fatal\b|critical\b|failed\b|timeout|permission denied|403|401|500|out of quota|syntaxerror|typeerror|keyerror|attributeerror|modulenotfounderror)",
    re.I,
)
_LOG_WARN_RE = re.compile(r"\b(warn|warning|deprecated|retry|reconnecting)\b", re.I)


def _search_roots() -> list[Path]:
    home = Path.home()
    roots = [
        Path.cwd(),
        Path(__file__).resolve().parent.parent,
        Path("D:/"),
        Path("D:/Mikey Asst"),
        home / "Desktop",
        home / "OneDrive" / "Desktop",
        home / "Documents",
        home / "Projects",
    ]
    seen: set[str] = set()
    out: list[Path] = []
    for r in roots:
        try:
            key = str(r.resolve()).lower()
            if r.exists() and key not in seen:
                seen.add(key)
                out.append(r)
        except Exception:
            continue
    return out


def _resolve_target(raw_path: str) -> Path | None:
    """Resolve an explicit path or fuzzy project folder name across known dev roots."""
    if not raw_path:
        return None
    cleaned = str(raw_path).strip().strip('"').strip("'")
    p = Path(cleaned).expanduser()
    if p.exists():
        return p.resolve()

    # Check direct child under common dev roots first
    target_norm = re.sub(r"[^a-z0-9]", "", cleaned.lower())
    for root in _search_roots():
        cand = root / cleaned
        if cand.exists():
            return cand.resolve()

    # Fuzzy match directory names up to depth 2 under common dev roots
    best: Path | None = None
    for root in _search_roots():
        try:
            for child in root.iterdir():
                if not child.is_dir() or child.name in _SKIP_DIRS or child.name.startswith("$"):
                    continue
                cname = re.sub(r"[^a-z0-9]", "", child.name.lower())
                if target_norm and (target_norm == cname or target_norm in cname or cname in target_norm):
                    return child.resolve()
                # Check depth 2
                try:
                    for sub in child.iterdir():
                        if not sub.is_dir() or sub.name in _SKIP_DIRS:
                            continue
                        sname = re.sub(r"[^a-z0-9]", "", sub.name.lower())
                        if target_norm and (target_norm == sname or target_norm in sname):
                            best = sub.resolve()
                            break
                except Exception:
                    continue
        except Exception:
            continue
    return best


def _iter_project_files(root: Path, max_files: int = _MAX_SCAN_FILES) -> tuple[list[Path], bool]:
    files: list[Path] = []
    truncated = False
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".mikey_backup")
        )
        for fn in sorted(filenames):
            if fn.lower().startswith(".env"):
                # Record .env only by name for presence warning; never read its values.
                files.append(Path(dirpath) / fn)
            else:
                files.append(Path(dirpath) / fn)
            if len(files) >= max_files:
                truncated = True
                return files, truncated
    return files, truncated


def _read_text_safe(p: Path) -> str | None:
    try:
        if p.name.lower().startswith(".env"):
            return None  # Never inspect raw .env secrets
        if p.stat().st_size > _MAX_FILE_BYTES:
            return None
        return p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None


def _mask_secret(match: re.Match[str]) -> str:
    key, val = match.group(1), match.group(2)
    if len(val) <= 6:
        return f'{key}="***"'
    return f'{key}="{val[:3]}***{val[-2:]}"'


def _add_finding(
    findings: list[dict[str, str]],
    severity: str,
    category: str,
    heading: str,
    detail: str,
    quote: str = "",
    suggestion: str = "",
) -> None:
    if len(findings) >= 80:
        return
    findings.append({
        "severity": severity,  # 'serious' | 'caution' | 'note'
        "category": category,
        "heading": heading,
        "detail": detail,
        "quote": quote[:180],
        "suggestion": suggestion,
    })


def _analyze_python_ast(rel: str, text: str, findings: list[dict[str, str]]) -> None:
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError as e:
        _add_finding(
            findings, "serious", "bug",
            f"Syntax error in {rel}:{e.lineno or 1}",
            f"Python could not parse this file: {e.msg}.",
            quote=(e.text or "").strip(),
            suggestion="Fix the syntax error before running the project.",
        )
        return

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end_ln = getattr(node, "end_lineno", None)
            if end_ln and (end_ln - node.lineno) > 120:
                _add_finding(
                    findings, "note", "quality",
                    f"Long function `{node.name}` ({end_ln - node.lineno} lines) in {rel}:{node.lineno}",
                    "Very long functions are harder to test, debug, and optimize.",
                    suggestion="Split into smaller focused helper functions.",
                )
            for default in node.args.defaults + [d for d in node.args.kw_defaults if d is not None]:
                if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                    _add_finding(
                        findings, "caution", "bug",
                        f"Mutable default argument in `{node.name}` ({rel}:{node.lineno})",
                        "Mutable defaults are shared across calls and can cause subtle state bugs.",
                        suggestion="Default to `None` and initialize inside the function body.",
                    )
        elif isinstance(node, ast.ExceptHandler):
            if node.type is None:
                _add_finding(
                    findings, "caution", "quality",
                    f"Bare `except:` in {rel}:{node.lineno}",
                    "Catching everything hides KeyboardInterrupt, SystemExit, and real bugs.",
                    suggestion="Catch specific exception types (or `Exception`) and log or handle them.",
                )
        elif isinstance(node, ast.Call):
            fn_name = ""
            if isinstance(node.func, ast.Name):
                fn_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                fn_name = node.func.attr
            if fn_name in ("eval", "exec"):
                _add_finding(
                    findings, "serious", "security",
                    f"Dynamic code execution `{fn_name}()` in {rel}:{node.lineno}",
                    "Executing arbitrary strings can lead to remote code execution if input is untrusted.",
                    suggestion="Replace with `ast.literal_eval()` or explicit parsing/dispatch.",
                )
            elif fn_name in ("run", "Popen", "call", "check_output"):
                for kw in node.keywords:
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        _add_finding(
                            findings, "serious", "security",
                            f"`subprocess.{fn_name}(..., shell=True)` in {rel}:{node.lineno}",
                            "Passing `shell=True` enables command injection when arguments contain user input.",
                            suggestion="Pass a list of arguments with `shell=False`.",
                        )
            if fn_name == "load" and isinstance(node.func, ast.Attribute):
                mod = getattr(node.func.value, "id", "")
                if mod == "yaml":
                    has_loader = any(kw.arg == "Loader" for kw in node.keywords)
                    if not has_loader:
                        _add_finding(
                            findings, "serious", "security",
                            f"Unsafe `yaml.load()` in {rel}:{node.lineno}",
                            "Loading untrusted YAML without `SafeLoader` can execute arbitrary Python objects.",
                            suggestion="Use `yaml.safe_load()` instead.",
                        )
                elif mod == "pickle":
                    _add_finding(
                        findings, "serious", "security",
                        f"`pickle.load()` in {rel}:{node.lineno}",
                        "Unpickling untrusted data can execute arbitrary code.",
                        suggestion="Prefer JSON or another safe serialization format.",
                    )
            for kw in node.keywords:
                if kw.arg == "verify" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                    _add_finding(
                        findings, "serious", "security",
                        f"TLS verification disabled (`verify=False`) in {rel}:{node.lineno}",
                        "Disabling certificate verification exposes requests to man-in-the-middle attacks.",
                        suggestion="Keep TLS verification enabled and fix the root certificate store if needed.",
                    )
        elif isinstance(node, ast.ImportFrom) and node.names and any(a.name == "*" for a in node.names):
            _add_finding(
                findings, "note", "quality",
                f"Wildcard import in {rel}:{node.lineno}",
                "`from ... import *` pollutes the namespace and hides where symbols come from.",
                suggestion="Import explicit names.",
            )


def _analyze_code_text(rel: str, ext: str, text: str, findings: list[dict[str, str]]) -> None:
    lines = text.splitlines()
    if len(lines) > 800:
        _add_finding(
            findings, "note", "architecture",
            f"Large source file {rel} ({len(lines)} lines)",
            "Large monolithic files slow down navigation, testing, and maintenance.",
            suggestion="Consider decomposing into cohesive modules.",
        )

    for idx, line in enumerate(lines, 1):
        # Hardcoded secret scan (always mask values)
        sm = _SECRET_RE.search(line)
        if sm:
            val = sm.group(2)
            if not any(tok in val.lower() for tok in ("your_", "placeholder", "example", "changeme", "<", "${")):
                _add_finding(
                    findings, "serious", "security",
                    f"Possible hardcoded secret in {rel}:{idx}",
                    "Hardcoded credentials risk accidental leaks in Git or backups.",
                    quote=_mask_secret(sm),
                    suggestion="Move secrets into environment variables or a gitignored config file.",
                )
        # Insecure plain HTTP external URLs
        hm = _HTTP_URL_RE.search(line)
        if hm and not line.strip().startswith(("#", "//", "/*", "*")):
            _add_finding(
                findings, "caution", "security",
                f"Insecure HTTP URL in {rel}:{idx}",
                "External plain HTTP requests are unencrypted.",
                quote=line.strip(),
                suggestion="Use HTTPS when supported.",
            )
        # JS/TS/React XSS & API issues
        if ext in (".js", ".jsx", ".ts", ".tsx", ".html"):
            if "dangerouslySetInnerHTML" in line or ".innerHTML =" in line or ".innerHTML=" in line:
                _add_finding(
                    findings, "serious", "security",
                    f"Potential XSS sink in {rel}:{idx}",
                    "Direct HTML injection can execute untrusted scripts if input is not sanitized.",
                    quote=line.strip(),
                    suggestion="Render plain text/JSX or sanitize HTML with DOMPurify.",
                )
            if re.search(r"\beval\s*\(", line) and not line.strip().startswith(("//", "*")):
                _add_finding(
                    findings, "serious", "security",
                    f"`eval()` call in {rel}:{idx}",
                    "Dynamic evaluation is both a security and performance risk.",
                    quote=line.strip(),
                    suggestion="Replace with safe structured parsing.",
                )
            if re.search(r"console\.log\(", line) and not line.strip().startswith(("//", "*")):
                if sum(1 for ln in lines if "console.log(" in ln) >= 6:
                    _add_finding(
                        findings, "note", "quality",
                        f"Excessive `console.log` calls in {rel}",
                        "Debug logging clutters production output and can leak runtime data.",
                        suggestion="Use a gated logger or remove stray debug logs.",
                    )
                    break
        # SQL injection heuristic
        if re.search(r"""(SELECT|INSERT|UPDATE|DELETE)\s+.+(%s|\{|\+\s*[A-Za-z_])""", line, re.I):
            if ("f\"" in line or "f'" in line or ".format(" in line) and "execute" in text.lower():
                _add_finding(
                    findings, "serious", "security",
                    f"Possible interpolated SQL query in {rel}:{idx}",
                    "Interpolating variables into SQL risks SQL injection.",
                    quote=line.strip(),
                    suggestion="Use parameterized queries (`?` or `%s` placeholders with parameter tuples).",
                )
        # Weak hashing
        if re.search(r"\b(hashlib\.md5|hashlib\.sha1|MessageDigest\.getInstance\(['\"](MD5|SHA-?1))", line, re.I):
            _add_finding(
                findings, "caution", "security",
                f"Weak hash algorithm in {rel}:{idx}",
                "MD5 and SHA-1 are collision-prone and unsuitable for passwords or integrity.",
                quote=line.strip(),
                suggestion="Use SHA-256 for digests or Argon2/bcrypt/scrypt for passwords.",
            )
        # API integration: requests call without timeout=
        if ext == ".py" and re.search(r"\brequests\.(get|post|put|delete|patch)\s*\(", line):
            window = "\n".join(lines[idx - 1 : min(len(lines), idx + 4)])
            if "timeout=" not in window:
                _add_finding(
                    findings, "caution", "api",
                    f"HTTP request without timeout in {rel}:{idx}",
                    "External requests without a timeout can hang threads indefinitely.",
                    quote=line.strip(),
                    suggestion="Pass an explicit `timeout=10` (or connect/read tuple).",
                )
        # Backend security: overly permissive CORS with credentials
        if ext == ".py" and "allow_origins" in line and '"*"' in line and "allow_credentials=True" in text:
            _add_finding(
                findings, "serious", "security",
                f"Wildcard CORS with credentials in {rel}:{idx}",
                "Combining `allow_origins=['*']` with `allow_credentials=True` weakens origin isolation.",
                quote=line.strip(),
                suggestion="Restrict `allow_origins` to explicit trusted frontend origins.",
            )
        # UI/UX & accessibility: <img> without alt attribute
        if ext in (".html", ".htm", ".jsx", ".tsx") and "<img " in line.lower():
            if "alt=" not in line.lower():
                _add_finding(
                    findings, "note", "ui_ux",
                    f"Image missing `alt` attribute in {rel}:{idx}",
                    "Missing alt text hurts accessibility and fallback display if the image fails to load.",
                    quote=line.strip(),
                    suggestion="Add a descriptive `alt` attribute (or `alt=\"\"` if decorative).",
                )
        # API integration: hardcoded localhost endpoint in frontend source
        if ext in (".js", ".jsx", ".ts", ".tsx") and re.search(r"""https?://(localhost|127\.0\.0\.1):\d+""", line):
            if not line.strip().startswith(("//", "/*", "*")):
                _add_finding(
                    findings, "note", "api",
                    f"Hardcoded localhost URL in {rel}:{idx}",
                    "Hardcoded local endpoints break when deployed or accessed from another device.",
                    quote=line.strip(),
                    suggestion="Read the base API URL from an environment/config variable.",
                )
        # TODO/FIXME count tracked below


    todo_hits = sum(1 for ln in lines if _TODO_RE.search(ln))
    if todo_hits >= 5:
        _add_finding(
            findings, "note", "quality",
            f"{todo_hits} TODO/FIXME markers in {rel}",
            "Open markers often point to incomplete features or known edge cases.",
            suggestion="Review and resolve or track them in an issue list.",
        )

    if ext == ".py":
        _analyze_python_ast(rel, text, findings)


def _git_status(root: Path) -> str:
    if not (root / ".git").exists():
        return "not a git repository"
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "status", "--short"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0),
        )
        if r.returncode != 0:
            return "git unavailable"
        lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
        return f"clean" if not lines else f"{len(lines)} modified/untracked file(s)"
    except Exception:
        return "git unavailable"


def _save_git_checkpoint_meta(root: Path, bdir: Path) -> str:
    """Save current Git commit ref and unstaged diff inside backup folder (never mutates repo)."""
    if not (root / ".git").exists():
        return ""
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5, creationflags=flags,
        )
        diff = subprocess.run(
            ["git", "-C", str(root), "diff"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=8, creationflags=flags,
        )
        meta_lines = []
        if head.returncode == 0 and head.stdout.strip():
            meta_lines.append(f"HEAD: {head.stdout.strip()}")
        if diff.returncode == 0 and diff.stdout.strip():
            (bdir / "git_diff.patch").write_text(diff.stdout, encoding="utf-8")
            meta_lines.append("Saved working-tree diff to git_diff.patch")
        if meta_lines:
            (bdir / "git_checkpoint.txt").write_text("\n".join(meta_lines) + "\n", encoding="utf-8")
            return "; ".join(meta_lines)
    except Exception:
        pass
    return ""


def _create_backup(target: Path) -> tuple[Path | None, int, str]:
    """Create a safe timestamped backup of a file or project's source files."""
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    if target.is_file():
        bdir = target.parent / ".mikey_backups" / ts
        bdir.mkdir(parents=True, exist_ok=True)
        dest = bdir / target.name
        shutil.copy2(target, dest)
        git_note = _save_git_checkpoint_meta(target.parent, bdir)
        return bdir, 1, git_note
    if target.is_dir():
        bdir = target / ".mikey_backups" / ts
        files, _ = _iter_project_files(target, max_files=300)
        copied = 0
        for f in files:
            if f.name.lower().startswith(".env"):
                continue
            if f.suffix.lower() not in _CODE_EXTS and f.name not in _ENTRY_NAMES:
                continue
            try:
                if f.stat().st_size > _MAX_FILE_BYTES:
                    continue
                rel = f.relative_to(target)
                dest = bdir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dest)
                copied += 1
            except Exception:
                continue
        git_note = _save_git_checkpoint_meta(target, bdir)
        return bdir, copied, git_note
    return None, 0, "target path does not exist"


def _summarize_structure(root: Path) -> tuple[str, dict[str, Any]]:
    files, truncated = _iter_project_files(root)
    langs: collections.Counter[str] = collections.Counter()
    entries: list[str] = []
    largest: list[tuple[int, str]] = []
    has_env = False
    for f in files:
        try:
            rel = str(f.relative_to(root)).replace("\\", "/")
            sz = f.stat().st_size
        except Exception:
            continue
        if f.name.lower().startswith(".env"):
            has_env = True
        lang = _EXT_LANG.get(f.suffix.lower(), "Other")
        langs[lang] += 1
        if f.name in _ENTRY_NAMES:
            entries.append(rel)
        largest.append((sz, rel))
    largest.sort(reverse=True)
    top_langs = ", ".join(f"{k}: {v}" for k, v in langs.most_common(8))
    lines = [
        f"Project: {root.name}",
        f"Path: {root}",
        f"Files scanned: {len(files)}" + (" (truncated at limit)" if truncated else ""),
        f"Git: {_git_status(root)}",
        f"Languages: {top_langs or 'none'}",
    ]
    if has_env:
        lines.append("Env file: present (contents skipped for privacy)")
    if entries:
        lines.append("Key files: " + ", ".join(entries[:15]))
    if largest:
        lines.append("Largest files:")
        for sz, rel in largest[:6]:
            lines.append(f"  - {rel} ({sz / 1024:.1f} KB)")
    meta = {
        "files": len(files),
        "truncated": truncated,
        "languages": dict(langs.most_common(10)),
        "entry_points": entries[:15],
        "has_env": has_env,
        "git": _git_status(root),
    }
    return "\n".join(lines), meta


def _analyze_log_file(p: Path) -> tuple[str, list[dict[str, str]]]:
    text = _read_text_safe(p)
    if text is None:
        return "Could not read log file (too large, unreadable, or restricted).", []
    lines = text.splitlines()
    errs = [ln.strip() for ln in lines if _LOG_ERR_RE.search(ln)]
    warns = [ln.strip() for ln in lines if _LOG_WARN_RE.search(ln)]
    freq = collections.Counter(re.sub(r"\d+", "N", e[:100]) for e in errs)
    findings: list[dict[str, str]] = []
    for pat, cnt in freq.most_common(10):
        _add_finding(
            findings, "serious" if cnt >= 2 else "caution", "log",
            f"Error occurred {cnt}x",
            pat,
            suggestion="Inspect the first matching stack trace and fix the root cause.",
        )
    summary = (
        f"Log `{p.name}`: {len(lines)} lines, {len(errs)} error-like line(s), "
        f"{len(warns)} warning line(s)."
    )
    if not findings:
        _add_finding(findings, "note", "log", "No critical error lines matched", "Log looks clean for common error keywords.")
    return summary, findings


def _optional_ai_summary(title: str, digest: str) -> str:
    try:
        from core import gemini
        prompt = (
            f"Summarize the following technical review for '{title}' in 4 concise, practical "
            "bullet points (bugs, security, performance, next step). Use plain simple language.\n\n"
            f"{digest[:5000]}"
        )
        ans = gemini.text(prompt, tier=gemini.FAST)
        return (ans or "").strip()
    except Exception:
        return ""


def _review_project(root: Path, use_ai: bool = True, save_report: bool = False) -> tuple[str, list[dict[str, str]], Path | None]:
    files, truncated = _iter_project_files(root)
    findings: list[dict[str, str]] = []
    scanned_code = 0
    total_lines = 0
    langs: collections.Counter[str] = collections.Counter()
    has_tests = False
    has_gitignore = (root / ".gitignore").is_file()
    has_readme = any((root / n).is_file() for n in ("README.md", "readme.md", "README.txt"))
    has_env = False

    code_targets: list[tuple[str, str, Path]] = []
    for f in files:
        try:
            rel = str(f.relative_to(root)).replace("\\", "/")
        except Exception:
            continue
        low_rel = rel.lower()
        if "test" in low_rel:
            has_tests = True
        if f.name.lower().startswith(".env"):
            has_env = True
            continue
        ext = f.suffix.lower()
        if ext in _CODE_EXTS:
            code_targets.append((rel, ext, f))

    def _scan_one(item: tuple[str, str, Path]):
        rel, ext, path_obj = item
        text = _read_text_safe(path_obj)
        if text is None:
            return 0, ext, []
        local_findings: list[dict[str, str]] = []
        _analyze_code_text(rel, ext, text, local_findings)
        return text.count("\n") + 1, ext, local_findings

    # Parallel scan across source files for fast large-project reviews.
    max_workers = min(6, max(1, len(code_targets)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        for ln_count, ext, local_f in pool.map(_scan_one, code_targets):
            if ln_count > 0:
                scanned_code += 1
                total_lines += ln_count
                langs[_EXT_LANG.get(ext, ext)] += 1
                for item_f in local_f:
                    if len(findings) < 80:
                        findings.append(item_f)

    if not has_gitignore:
        _add_finding(
            findings, "caution", "security",
            "Missing `.gitignore`",
            "Without `.gitignore`, virtual environments, build outputs, or secrets can be committed accidentally.",
            suggestion="Add a `.gitignore` covering `.env`, `node_modules/`, `.venv/`, and build artifacts.",
        )
    if has_env and not has_gitignore:
        _add_finding(
            findings, "serious", "security",
            "`.env` present without `.gitignore`",
            "Secret environment files risk being pushed to version control.",
            suggestion="Immediately add `.env*` to `.gitignore`.",
        )
    if not has_tests and scanned_code >= 3:
        _add_finding(
            findings, "note", "quality",
            "No automated tests detected",
            "Automated tests prevent regressions when refactoring or optimizing.",
            suggestion="Add basic unit/smoke tests for critical logic and API endpoints.",
        )
    if not has_readme:
        _add_finding(
            findings, "note", "architecture",
            "No README found",
            "Documenting setup, run commands, and architecture speeds up future maintenance.",
        )

    sev_rank = {"serious": 0, "caution": 1, "note": 2}
    findings.sort(key=lambda x: sev_rank.get(x.get("severity", "note"), 3))

    counts = collections.Counter(f["severity"] for f in findings)
    lang_str = ", ".join(f"{k} ({v})" for k, v in langs.most_common(5)) or "mixed"
    summary = (
        f"Reviewed {scanned_code} code files ({total_lines:,} lines; {lang_str}) in {root.name}. "
        f"Found {counts['serious']} serious, {counts['caution']} caution, {counts['note']} note issue(s)."
        + (" (Scan truncated at safety limit.)" if truncated else "")
    )

    if use_ai and findings:
        digest = summary + "\n" + "\n".join(
            f"- [{f['severity']}] {f['heading']}: {f['detail']}" for f in findings[:20]
        )
        ai_note = _optional_ai_summary(root.name, digest)
        if ai_note:
            summary += "\n\nAI Summary:\n" + ai_note

    report_path: Path | None = None
    if save_report:
        report_path = root / "MIKEY_PROJECT_REPORT.md"
        md = [
            f"# MIKEY Project Review — {root.name}",
            f"_Generated: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}_",
            "",
            "## Summary",
            summary,
            "",
            "## Findings",
        ]
        for f in findings:
            md.append(f"### [{f['severity'].upper()}] {f['heading']}")
            md.append(f"- **Category:** {f.get('category', 'general')}")
            md.append(f"- **Detail:** {f['detail']}")
            if f.get("quote"):
                md.append(f"- **Snippet:** `{f['quote']}`")
            if f.get("suggestion"):
                md.append(f"- **Fix:** {f['suggestion']}")
            md.append("")
        report_path.write_text("\n".join(md), encoding="utf-8")

    return summary, findings, report_path


def _verify_python_syntax(root: Path) -> tuple[str, list[dict[str, str]]]:
    files, _ = _iter_project_files(root)
    py_files = [f for f in files if f.suffix.lower() == ".py"]
    findings: list[dict[str, str]] = []
    ok_count = 0
    for f in py_files:
        try:
            py_compile.compile(str(f), doraise=True)
            ok_count += 1
        except py_compile.PyCompileError as e:
            rel = str(f.relative_to(root)).replace("\\", "/")
            _add_finding(findings, "serious", "syntax", f"Compile error in {rel}", str(e.msg))
    summary = f"Syntax check: {ok_count}/{len(py_files)} Python file(s) compiled cleanly."
    return summary, findings


def _plan_organize_files(root: Path) -> tuple[list[tuple[Path, Path]], dict[str, int]]:
    """Compute a safe category move plan for top-level loose files in `root`."""
    cat_map = {
        "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp"},
        "Documents": {".pdf", ".docx", ".doc", ".txt", ".md", ".csv", ".xlsx", ".pptx"},
        "Videos": {".mp4", ".mkv", ".avi", ".mov", ".webm"},
        "Audio": {".mp3", ".wav", ".flac", ".m4a", ".ogg"},
        "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
        "Installers": {".exe", ".msi"},
        "Logs": {".log"},
    }
    moves: list[tuple[Path, Path]] = []
    counts: dict[str, int] = {}
    for entry in sorted(root.iterdir()):
        if not entry.is_file():
            continue
        if entry.name.startswith(".") or entry.name in _ENTRY_NAMES:
            continue
        ext = entry.suffix.lower()
        # Never auto-move source code files inside a project directory
        if ext in _CODE_EXTS:
            continue
        target_cat = None
        for cat, exts in cat_map.items():
            if ext in exts:
                target_cat = cat
                break
        if not target_cat:
            continue
        dest = root / target_cat / entry.name
        if dest != entry:
            moves.append((entry, dest))
            counts[target_cat] = counts.get(target_cat, 0) + 1
    return moves, counts


def _open_dev_env(target: Path, open_explorer: bool = False) -> str:
    opened: list[str] = []
    code_cmd = shutil.which("code") or shutil.which("code.cmd")
    if code_cmd:
        subprocess.Popen(
            [code_cmd, str(target)],
            creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0),
        )
        opened.append("VS Code")
    else:
        # Try default Windows per-user VS Code install path
        local_code = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Microsoft VS Code" / "Code.exe"
        if local_code.is_file():
            subprocess.Popen(
                [str(local_code), str(target)],
                creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0),
            )
            opened.append("VS Code")
    if open_explorer or not opened:
        if os.name == "nt":
            subprocess.Popen(["explorer", str(target)])
            opened.append("File Explorer")
    return outcome.done("project_reviewer", action="open_dev_env", path=str(target), opened=opened)


def project_reviewer(parameters: dict, player=None, session_memory=None) -> str:
    try:
        params = parameters or {}
        action = str(params.get("action") or "review_project").strip().lower().replace("-", "_").replace(" ", "_")
        raw_path = str(params.get("path") or params.get("project") or "").strip()
        use_ai = str(params.get("use_ai", "true")).lower() not in ("false", "0", "no")
        save_report = str(params.get("save_report", "false")).lower() in ("true", "1", "yes")

        aliases = {
            "review": "review_project",
            "audit": "review_project",
            "scan": "review_project",
            "file": "analyze_file",
            "analyze": "analyze_file",
            "log": "analyze_log",
            "logs": "analyze_log",
            "tree": "structure",
            "backup": "create_backup",
            "checkpoint": "create_backup",
            "fix": "apply_fix",
            "open_vscode": "open_dev_env",
            "dev_env": "open_dev_env",
            "open_project": "open_dev_env",
            "verify": "verify_syntax",
            "syntax_check": "verify_syntax",
            "organize": "organize_files",
            "sort_files": "organize_files",
        }
        action = aliases.get(action, action)

        target = _resolve_target(raw_path) if raw_path else None
        if target is None:
            if action == "open_dev_env":
                return outcome.failed("project_reviewer", f"could not locate project folder '{raw_path}'")
            # Fall back to current project directory when analyzing without an explicit path
            target = Path(__file__).resolve().parent.parent

        if action == "open_dev_env":
            return _open_dev_env(target, open_explorer=bool(params.get("explorer", False)))

        if action == "create_backup":
            bdir, copied, git_note = _create_backup(target)
            if bdir is None:
                return outcome.failed("project_reviewer", git_note or "backup failed")
            if player is not None:
                try:
                    player.write_log(f"SYS: Backup created — {copied} file(s) → {bdir}")
                except Exception:
                    pass
            return outcome.done(
                "project_reviewer", action="create_backup", files=copied,
                backup_dir=str(bdir), git=(git_note or None), verified=True,
            )

        if action == "verify_syntax":
            root = target if target.is_dir() else target.parent
            summary, findings = _verify_python_syntax(root)
            if player is not None:
                try:
                    player.show_review(f"SYNTAX CHECK: {root.name}", summary, findings)
                except Exception:
                    pass
            return outcome.done(
                "project_reviewer", action="verify_syntax",
                summary=summary, errors=len(findings), verified=True,
            )

        if action == "organize_files":
            root = target if target.is_dir() else target.parent
            moves, counts = _plan_organize_files(root)
            if not moves:
                return outcome.done("project_reviewer", action="organize_files", moved=0, note="no loose files to organize")
            preview = ", ".join(f"{cat}: {n}" for cat, n in sorted(counts.items()))
            if confirm.pending_title():
                return outcome.ask("project_reviewer", "please resolve the existing confirmation banner first")

            def _do_organize() -> str:
                moved = 0
                for src, dst in moves:
                    try:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        if not dst.exists():
                            shutil.move(str(src), str(dst))
                            moved += 1
                    except Exception:
                        continue
                return f"Organized {moved} file(s) in {root.name} ({preview})."

            return confirm.request(
                key="project_organize_files",
                title=f"Organize {len(moves)} file(s) in {root.name}",
                detail=f"Move loose non-code files into subfolders: {preview}. Source code files are left untouched.",
                run=_do_organize,
            )

        if action == "structure":
            root = target if target.is_dir() else target.parent
            report, meta = _summarize_structure(root)
            if player is not None:
                try:
                    player.show_content(f"PROJECT: {root.name}", report)
                except Exception:
                    pass
            return outcome.done("project_reviewer", action="structure", path=str(root), **meta)

        if action == "analyze_log":
            if not target.is_file():
                return outcome.failed("project_reviewer", "please pass a specific log file path")
            summary, findings = _analyze_log_file(target)
            if player is not None:
                try:
                    player.show_review(f"LOG ANALYSIS: {target.name}", summary, findings)
                except Exception:
                    pass
            return outcome.done("project_reviewer", action="analyze_log", summary=summary, issues=len(findings))

        if action == "analyze_file":
            if not target.is_file():
                return outcome.failed("project_reviewer", f"file not found: {target}")
            if target.suffix.lower() == ".log":
                summary, findings = _analyze_log_file(target)
            else:
                text = _read_text_safe(target)
                if text is None:
                    return outcome.failed("project_reviewer", "file cannot be read (binary, too large, or restricted .env)")
                findings = []
                _analyze_code_text(target.name, target.suffix.lower(), text, findings)
                summary = f"Analyzed {target.name} ({text.count(chr(10)) + 1} lines): {len(findings)} finding(s)."
                if use_ai and findings:
                    ai_note = _optional_ai_summary(target.name, summary + "\n" + json.dumps(findings[:15]))
                    if ai_note:
                        summary += "\n\nAI Summary:\n" + ai_note
            if player is not None:
                try:
                    player.show_review(f"FILE REVIEW: {target.name}", summary, findings)
                except Exception:
                    pass
            return outcome.done("project_reviewer", action="analyze_file", file=str(target), findings=len(findings), summary=summary[:280])

        if action == "review_project":
            root = target if target.is_dir() else target.parent
            summary, findings, report_path = _review_project(root, use_ai=use_ai, save_report=save_report)
            if player is not None:
                try:
                    player.show_review(f"PROJECT REVIEW: {root.name}", summary, findings)
                except Exception:
                    pass
            return outcome.done(
                "project_reviewer",
                action="review_project",
                project=root.name,
                findings=len(findings),
                report_path=(str(report_path) if report_path else None),
                summary=summary[:280],
            )

        if action == "apply_fix":
            if not target.is_file():
                return outcome.failed("project_reviewer", "apply_fix requires a specific existing file path")
            new_content = params.get("new_content")
            if new_content is None:
                return outcome.ask("project_reviewer", "no updated content was provided for apply_fix")
            if confirm.pending_title():
                return outcome.ask("project_reviewer", "please resolve the existing confirmation banner first")
            bdir, copied, git_note = _create_backup(target)
            if bdir is None:
                return outcome.failed("project_reviewer", f"backup failed before edit, aborting: {git_note}")

            def _do_write() -> str:
                target.write_text(str(new_content), encoding="utf-8")
                return f"Updated {target.name} (backup saved at {bdir})."

            return confirm.request(
                key="project_apply_fix",
                title=f"Overwrite {target.name}",
                detail=f"Backup created ({copied} file → {bdir}). Apply updated contents to {target}?",
                run=_do_write,
            )

        return outcome.failed("project_reviewer", f"unsupported action: {action}")
    except Exception as e:
        return outcome.failed("project_reviewer", f"project reviewer error: {e}")


TOOL = {
    "name": "project_reviewer",
    "description": (
        "Intelligent file analyzer, multi-language code/security/performance/architecture "
        "project reviewer, log analyzer, backup manager, confirmation-gated safe fixer, "
        "and dev environment launcher (opens project in VS Code). Supports Python (AST), "
        "JavaScript, TypeScript, React, Java, HTML, CSS, JSON, YAML, SQL, and logs. "
        "Works fast locally even offline; displays structured findings in the HUD. "
        "Actions: review_project | analyze_file | analyze_log | structure | verify_syntax | "
        "organize_files (confirmation-gated, skips code) | create_backup | apply_fix "
        "(always backs up + asks confirmation) | open_dev_env."
    ),
    "brief": "Reviews projects/files for bugs & security, analyzes logs, backs up, or opens projects in VS Code.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "One of: review_project | analyze_file | analyze_log | structure | "
                    "verify_syntax | organize_files | create_backup | apply_fix | open_dev_env"
                ),
            },
            "path": {
                "type": "STRING",
                "description": "Absolute path or project folder name (e.g. 'Cloud Security', 'D:\\my_app').",
            },
            "use_ai": {
                "type": "BOOLEAN",
                "description": "Optionally enrich local static findings with an AI summary (default true).",
            },
            "save_report": {
                "type": "BOOLEAN",
                "description": "For review_project: write MIKEY_PROJECT_REPORT.md into the project folder.",
            },
            "explorer": {
                "type": "BOOLEAN",
                "description": "For open_dev_env: also open the project folder in File Explorer.",
            },
            "new_content": {
                "type": "STRING",
                "description": "For apply_fix: the full replacement file text (backed up and confirmation-gated).",
            },
        },
        "required": ["action"],
    },
    "handler": project_reviewer,
}
