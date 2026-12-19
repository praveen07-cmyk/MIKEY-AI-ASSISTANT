"""
core/project_intel.py — Real Local Project Intelligence & Checkpoint Engine.

Provides:
- Workspace boundary enforcement (prevents path traversal outside project root).
- Codebase indexing (Python AST symbols/imports + TS/JS/HTML/CSS metadata).
- Cross-file dependency analysis.
- Local keyword/TF-style semantic search across indexed files.
- Static security vulnerability scan (no untrusted code execution).
- Evidence-based Project Health Score (0-100) with transparent deductions.
- Controlled checkpoint & rollback snapshots (in `.mikey_dev/checkpoints/`).

All analysis runs 100% locally without sending source code to any cloud API.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import re
import shutil
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Optional

IGNORE_DIRS = frozenset({
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
    ".mikey_dev", ".pytest_cache", ".mypy_cache", ".next", ".turbo", ".idea",
    ".vscode", "site-packages", "coverage",
})

CODE_EXTENSIONS = frozenset({
    ".py", ".js", ".jsx", ".ts", ".tsx", ".json", ".md", ".yaml", ".yml",
    ".html", ".css", ".toml", ".sql", ".sh", ".ps1",
})

MAX_INDEX_FILES = 600
MAX_FILE_BYTES = 300_000

# Static security rules (regex pattern, severity, title, advice)
_SECURITY_RULES: list[tuple[re.Pattern, str, str, str]] = [
    (re.compile(r"(?i)(api[_-]?key|secret|password|token)\s*=\s*['\"][A-Za-z0-9_\-]{12,}['\"]"),
     "high", "Possible hardcoded credential", "Move secrets to config/api_keys.json or environment variables."),
    (re.compile(r"(?<![.\w])eval\s*\("),
     "high", "Use of eval()", "Avoid eval(); use ast.literal_eval() or safe parsing."),
    (re.compile(r"(?<![.\w])exec\s*\("),
     "high", "Use of exec()", "Avoid executing dynamic strings as code."),
    (re.compile(r"subprocess\.[A-Za-z_]+\([^)]*shell\s*=\s*True"),
     "medium", "subprocess called with shell=True", "Pass an argument list with shell=False to prevent injection."),
    (re.compile(r"pickle\.loads?\s*\("),
     "high", "Unsafe pickle deserialization", "Prefer JSON for untrusted or external data."),
    (re.compile(r"except\s*:\s*(?:pass|\.\.\.)?$"),
     "low", "Broad bare except block", "Catch specific exception types and log or handle errors."),
    (re.compile(r"dangerouslySetInnerHTML"),
     "medium", "React dangerouslySetInnerHTML usage", "Sanitize HTML content before rendering to prevent XSS."),
    (re.compile(r"verify\s*=\s*False"),
     "medium", "TLS certificate verification disabled", "Keep verify=True for HTTPS requests."),
]


def resolve_safe_path(workspace: Path, rel_path: str) -> Path:
    """Resolve a path strictly inside `workspace`; raises ValueError on traversal."""
    root = workspace.resolve()
    target = (root / rel_path).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Path escapes authorized workspace: {rel_path}") from exc
    return target


def _tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]{1,}", text.lower()) if len(t) > 1]


class ProjectIndex:
    """In-memory index of an authorized project workspace."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.files: dict[str, dict] = {}
        self.dependencies: dict[str, list[str]] = {}
        self.reverse_deps: dict[str, list[str]] = defaultdict(list)
        self.security_findings: list[dict] = []
        self.syntax_errors: list[dict] = []
        self.indexed_at: float = 0.0
        self._doc_tokens: dict[str, Counter] = {}

    def scan(self, max_files: int = MAX_INDEX_FILES) -> dict:
        self.files.clear()
        self.dependencies.clear()
        self.reverse_deps.clear()
        self.security_findings.clear()
        self.syntax_errors.clear()
        self._doc_tokens.clear()

        count = 0
        total_lines = 0
        ext_counts: Counter = Counter()

        for path in self._iter_files():
            if count >= max_files:
                break
            rel = str(path.relative_to(self.root)).replace("\\", "/")
            try:
                size = path.stat().st_size
                if size > MAX_FILE_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue

            count += 1
            lines = text.splitlines()
            total_lines += len(lines)
            ext = path.suffix.lower()
            ext_counts[ext] += 1

            info: dict = {
                "path": rel,
                "ext": ext,
                "lines": len(lines),
                "bytes": size,
                "symbols": [],
                "imports": [],
                "todo_count": len(re.findall(r"\b(TODO|FIXME|HACK|BUG)\b", text)),
            }

            if ext == ".py":
                self._analyze_python(rel, text, info)
            elif ext in (".js", ".jsx", ".ts", ".tsx"):
                self._analyze_js_ts(text, info)

            # Security scan (skip rule definitions themselves to avoid self-hits)
            if rel not in ("core/project_intel.py", "actions/project_reviewer.py") and ext in (".py", ".js", ".jsx", ".ts", ".tsx", ".ps1", ".sh"):
                self._scan_security(rel, lines)

            self.files[rel] = info
            self.dependencies[rel] = sorted(set(info["imports"]))
            for imp in self.dependencies[rel]:
                self.reverse_deps[imp].append(rel)

            # Lightweight TF token counter for local semantic-ish search
            toks = _tokenize(rel + " " + " ".join(info["symbols"]) + " " + text[:8000])
            self._doc_tokens[rel] = Counter(toks)

        self.indexed_at = time.time()
        health = self.compute_health_score()
        return {
            "root": str(self.root),
            "file_count": count,
            "total_lines": total_lines,
            "extensions": dict(ext_counts.most_common(12)),
            "syntax_errors": len(self.syntax_errors),
            "security_findings": len(self.security_findings),
            "health": health,
        }

    def _iter_files(self):
        stack = [self.root]
        while stack:
            cur = stack.pop()
            try:
                entries = list(cur.iterdir())
            except OSError:
                continue
            for entry in entries:
                name = entry.name
                if entry.is_dir():
                    if name in IGNORE_DIRS or name.startswith(".") and name not in (".github",):
                        continue
                    stack.append(entry)
                elif entry.is_file() and entry.suffix.lower() in CODE_EXTENSIONS:
                    yield entry

    def _analyze_python(self, rel: str, text: str, info: dict) -> None:
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as e:
            self.syntax_errors.append({
                "file": rel,
                "line": e.lineno or 0,
                "message": e.msg or "SyntaxError",
            })
            return

        symbols = []
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                symbols.append(node.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.append(node.module.split(".")[0])
        info["symbols"] = symbols[:60]
        info["imports"] = imports[:60]

    @staticmethod
    def _analyze_js_ts(text: str, info: dict) -> None:
        symbols = re.findall(
            r"\b(?:export\s+)?(?:function|class|const|interface|type)\s+([A-Za-z_][A-Za-z0-9_]*)",
            text,
        )
        imports = re.findall(r"""from\s+['"]([^'"]+)['"]""", text)
        info["symbols"] = list(dict.fromkeys(symbols))[:60]
        info["imports"] = list(dict.fromkeys(imports))[:60]

    def _scan_security(self, rel: str, lines: list[str]) -> None:
        in_doc = False
        for idx, line in enumerate(lines, start=1):
            stripped = line.strip()
            if rel.endswith(".py") and (stripped.startswith('"""') or stripped.startswith("'''")):
                marker = stripped[:3]
                if stripped.count(marker) == 1:
                    in_doc = not in_doc
                continue
            if in_doc or stripped.startswith("#") or stripped.startswith("//"):
                continue
            for pat, sev, title, advice in _SECURITY_RULES:
                if pat.search(line):
                    self.security_findings.append({
                        "file": rel,
                        "line": idx,
                        "severity": sev,
                        "title": title,
                        "advice": advice,
                    })
                    break

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """TF-IDF-weighted local search across indexed files."""
        q_tokens = _tokenize(query)
        if not q_tokens or not self._doc_tokens:
            return []
        n_docs = len(self._doc_tokens)
        df = Counter()
        for counts in self._doc_tokens.values():
            for qt in set(q_tokens):
                if qt in counts:
                    df[qt] += 1

        scored = []
        for rel, counts in self._doc_tokens.items():
            score = 0.0
            for qt in q_tokens:
                tf = counts.get(qt, 0)
                if tf > 0:
                    idf = math.log((1 + n_docs) / (1 + df[qt])) + 1.0
                    score += (1.0 + math.log(tf)) * idf
            if score > 0:
                info = self.files[rel]
                scored.append({
                    "file": rel,
                    "score": round(score, 2),
                    "lines": info["lines"],
                    "symbols": info["symbols"][:8],
                })
        scored.sort(key=lambda r: r["score"], reverse=True)
        return scored[:limit]

    def compute_health_score(self) -> dict:
        """Evidence-based Project Health Score (0-100) from actual scan findings."""
        score = 100
        reasons = []

        if self.syntax_errors:
            ded = min(40, len(self.syntax_errors) * 10)
            score -= ded
            reasons.append(f"-{ded}: {len(self.syntax_errors)} Python syntax error(s)")

        high_sec = sum(1 for f in self.security_findings if f["severity"] == "high")
        med_sec = sum(1 for f in self.security_findings if f["severity"] == "medium")
        if high_sec:
            ded = min(30, high_sec * 6)
            score -= ded
            reasons.append(f"-{ded}: {high_sec} high-severity security finding(s)")
        if med_sec:
            ded = min(15, med_sec * 3)
            score -= ded
            reasons.append(f"-{ded}: {med_sec} medium-severity security finding(s)")

        large_files = sum(1 for f in self.files.values() if f["lines"] > 1200)
        if large_files:
            ded = min(10, large_files * 2)
            score -= ded
            reasons.append(f"-{ded}: {large_files} very large file(s) (>1200 lines)")

        todos = sum(f.get("todo_count", 0) for f in self.files.values())
        if todos > 20:
            ded = min(8, (todos - 20) // 5)
            if ded > 0:
                score -= ded
                reasons.append(f"-{ded}: {todos} TODO/FIXME/HACK marker(s)")

        has_tests = any("test" in rel.lower() for rel in self.files)
        if not has_tests:
            score -= 5
            reasons.append("-5: no test files detected")

        score = max(0, min(100, score))
        grade = (
            "A" if score >= 90 else
            "B" if score >= 80 else
            "C" if score >= 65 else
            "D" if score >= 50 else
            "F"
        )
        return {"score": score, "grade": grade, "reasons": reasons}

    def dependency_summary(self, limit: int = 12) -> list[dict]:
        """Top most-referenced internal/external modules across the project."""
        items = [
            {"module": mod, "referenced_by": len(files)}
            for mod, files in self.reverse_deps.items()
        ]
        items.sort(key=lambda x: x["referenced_by"], reverse=True)
        return items[:limit]

    def summary_for_prompt(self, max_chars: int = 2500) -> str:
        """Compact factual project summary for AI model context (cached)."""
        if not self.files:
            self.scan()
        health = self.compute_health_score()
        lines = [
            f"Workspace: {self.root}",
            f"Files indexed: {len(self.files)} | Health: {health['score']}/100 ({health['grade']})",
            f"Syntax errors: {len(self.syntax_errors)} | Security findings: {len(self.security_findings)}",
            "Top modules: " + ", ".join(
                f"{d['module']}({d['referenced_by']})" for d in self.dependency_summary(8)
            ),
            "Key files:",
        ]
        for rel, info in list(self.files.items())[:25]:
            sym = ", ".join(info["symbols"][:4])
            lines.append(f"  - {rel} ({info['lines']}L)" + (f" [{sym}]" if sym else ""))
        return "\n".join(lines)[:max_chars]


# ── Checkpoints & Rollback Manager ───────────────────────────────────────────

class CheckpointManager:
    """Saves lightweight file snapshots before edits so changes can be rolled back."""

    def __init__(self, workspace: str | Path):
        self.root = Path(workspace).resolve()
        self.cp_dir = self.root / ".mikey_dev" / "checkpoints"

    def create(self, label: str, rel_paths: list[str]) -> dict:
        ts = time.strftime("%Y%m%d_%H%M%S")
        safe_label = re.sub(r"[^A-Za-z0-9_-]+", "_", label or "cp")[:32]
        cid = f"{ts}_{safe_label}"
        dest = self.cp_dir / cid
        dest.mkdir(parents=True, exist_ok=True)

        saved = []
        missing = []
        for rel in rel_paths:
            src = resolve_safe_path(self.root, rel)
            if src.is_file():
                out = dest / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, out)
                digest = hashlib.sha256(src.read_bytes()).hexdigest()[:16]
                saved.append({"path": rel, "sha256": digest})
            else:
                missing.append(rel)

        meta = {
            "id": cid,
            "label": label,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "files": saved,
            "missing_at_capture": missing,
        }
        (dest / "_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return meta

    def list_checkpoints(self) -> list[dict]:
        if not self.cp_dir.exists():
            return []
        out = []
        for d in sorted(self.cp_dir.iterdir(), reverse=True):
            meta_file = d / "_meta.json"
            if d.is_dir() and meta_file.is_file():
                try:
                    out.append(json.loads(meta_file.read_text(encoding="utf-8")))
                except Exception:
                    pass
        return out

    def rollback(self, checkpoint_id: str) -> dict:
        cp_path = (self.cp_dir / checkpoint_id).resolve()
        try:
            cp_path.relative_to(self.cp_dir.resolve())
        except ValueError as exc:
            raise ValueError("Invalid checkpoint ID") from exc
        meta_file = cp_path / "_meta.json"
        if not meta_file.is_file():
            return {"ok": False, "error": f"Checkpoint not found: {checkpoint_id}"}

        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        restored = []
        for entry in meta.get("files", []):
            rel = entry["path"]
            src = cp_path / rel
            dst = resolve_safe_path(self.root, rel)
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                restored.append(rel)
        return {"ok": True, "id": checkpoint_id, "restored": restored}
