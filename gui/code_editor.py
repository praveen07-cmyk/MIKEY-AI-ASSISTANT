"""
gui/code_editor.py — Lightweight Syntax Highlighter, Line-Number Editor & Diff Viewer.

Zero external dependencies (uses native PyQt6 QSyntaxHighlighter + QPlainTextEdit).
Supports: Python, JavaScript, TypeScript, JSX, TSX, HTML, CSS, JSON, SQL,
YAML, Markdown, Bash, PowerShell.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QRect, QSize, Qt
from PyQt6.QtGui import (
    QColor, QFont, QPainter, QSyntaxHighlighter, QTextCharFormat, QTextFormat,
)
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QListWidget, QPlainTextEdit,
    QPushButton, QSplitter, QTextEdit, QVBoxLayout, QWidget,
)

from gui.liquid_glass import glass_dialog_qss
from gui.style import px_font

_EXT_LANG: dict[str, str] = {
    ".py": "python", ".js": "js", ".jsx": "js", ".ts": "js", ".tsx": "js",
    ".mjs": "js", ".cjs": "js", ".html": "html", ".htm": "html", ".css": "css",
    ".json": "json", ".sql": "sql", ".yml": "yaml", ".yaml": "yaml",
    ".md": "markdown", ".sh": "bash", ".bash": "bash", ".ps1": "powershell",
}

_KEYWORDS: dict[str, list[str]] = {
    "python": [
        "def", "class", "import", "from", "return", "if", "elif", "else",
        "for", "while", "try", "except", "finally", "with", "as", "pass",
        "break", "continue", "lambda", "yield", "async", "await", "True",
        "False", "None", "and", "or", "not", "in", "is", "raise", "assert",
    ],
    "js": [
        "function", "const", "let", "var", "return", "if", "else", "for",
        "while", "switch", "case", "break", "try", "catch", "finally",
        "import", "export", "from", "default", "class", "extends", "new",
        "async", "await", "true", "false", "null", "undefined", "type",
        "interface", "readonly", "typeof",
    ],
    "sql": [
        "SELECT", "FROM", "WHERE", "INSERT", "INTO", "VALUES", "UPDATE", "SET",
        "DELETE", "CREATE", "TABLE", "ALTER", "DROP", "JOIN", "LEFT", "RIGHT",
        "INNER", "ON", "GROUP", "BY", "ORDER", "LIMIT", "AND", "OR", "NOT", "NULL",
    ],
    "bash": ["if", "then", "else", "fi", "for", "in", "do", "done", "export", "echo", "exit", "function", "return"],
    "powershell": ["param", "if", "else", "elseif", "foreach", "for", "while", "return", "function", "try", "catch", "finally"],
}


def detect_language(filename: str) -> str:
    return _EXT_LANG.get(Path(filename).suffix.lower(), "plain")


def _fmt(color: str, bold: bool = False, italic: bool = False) -> QTextCharFormat:
    f = QTextCharFormat()
    f.setForeground(QColor(color))
    if bold:
        f.setFontWeight(QFont.Weight.Bold)
    if italic:
        f.setFontItalic(True)
    return f


class MultiLangHighlighter(QSyntaxHighlighter):
    """Fast regex-based syntax highlighter tuned for dark sapphire Liquid Glass."""

    def __init__(self, document, language: str = "plain"):
        super().__init__(document)
        self.language = (language or "plain").lower()
        self._rules: list[tuple[re.Pattern, QTextCharFormat]] = []
        self._build_rules()

    def _build_rules(self) -> None:
        self._rules.clear()
        f_kw = _fmt("#38bdf8", bold=True)
        f_str = _fmt("#7ef2b8")
        f_num = _fmt("#f5c26b")
        f_com = _fmt("#6d8fb0", italic=True)
        f_fn = _fmt("#00e5ff")
        f_tag = _fmt("#7ceeff", bold=True)

        kws = _KEYWORDS.get(self.language, [])
        if kws:
            flags = re.IGNORECASE if self.language in ("sql", "powershell") else 0
            pat = r"\b(?:" + "|".join(re.escape(k) for k in kws) + r")\b"
            self._rules.append((re.compile(pat, flags), f_kw))

        if self.language in ("python", "js"):
            self._rules.append((re.compile(r"\bdef\s+([A-Za-z_]\w*)|\bfunction\s+([A-Za-z_]\w*)"), f_fn))
        if self.language == "html":
            self._rules.append((re.compile(r"</?[A-Za-z0-9\-]+|/?\s*>"), f_tag))
            self._rules.append((re.compile(r"<!--.*?-->"), f_com))
        if self.language == "css":
            self._rules.append((re.compile(r"[a-zA-Z\-]+\s*(?=:)"), f_tag))
            self._rules.append((re.compile(r"/\*.*?\*/"), f_com))
        if self.language == "json":
            self._rules.append((re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"\s*(?=:)'), f_tag))
        if self.language == "yaml":
            self._rules.append((re.compile(r"^\s*[A-Za-z0-9_\-]+\s*(?=:)"), f_tag))
        if self.language == "markdown":
            self._rules.append((re.compile(r"^#{1,6}\s.*$"), f_fn))

        # Common strings & numbers
        self._rules.append((re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|\'[^\'\\]*(?:\\.[^\'\\]*)*\''), f_str))
        self._rules.append((re.compile(r"\b\d+(?:\.\d+)?\b"), f_num))

        # Comments
        if self.language in ("python", "yaml", "bash", "powershell"):
            self._rules.append((re.compile(r"#[^\n]*"), f_com))
        elif self.language == "js":
            self._rules.append((re.compile(r"//[^\n]*"), f_com))
        elif self.language == "sql":
            self._rules.append((re.compile(r"--[^\n]*"), f_com))

    def highlightBlock(self, text: str) -> None:
        for pat, fmt in self._rules:
            for m in pat.finditer(text):
                self.setFormat(m.start(), m.end() - m.start(), fmt)


class _LineNumberArea(QWidget):
    def __init__(self, editor: "CodeEditorWidget"):
        super().__init__(editor)
        self._editor = editor

    def sizeHint(self) -> QSize:
        return QSize(self._editor.line_number_area_width(), 0)

    def paintEvent(self, event) -> None:
        self._editor.line_number_area_paint_event(event)


class CodeEditorWidget(QPlainTextEdit):
    """Code editor with line numbers, current-line highlight, syntax highlighting, and auto-indent."""

    def __init__(self, filename: str = "", parent=None):
        super().__init__(parent)
        self.setFont(px_font(12, mono=True))
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * 4)
        self.language = detect_language(filename)
        self._highlighter = MultiLangHighlighter(self.document(), self.language)
        self._gutter = _LineNumberArea(self)

        self.blockCountChanged.connect(self._update_gutter_width)
        self.updateRequest.connect(self._update_gutter)
        self.cursorPositionChanged.connect(self._highlight_current_line)
        self._update_gutter_width(0)
        self._highlight_current_line()

    def line_number_area_width(self) -> int:
        digits = max(2, len(str(max(1, self.blockCount()))))
        return 14 + self.fontMetrics().horizontalAdvance("9") * digits

    def _update_gutter_width(self, _):
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)

    def _update_gutter(self, rect, dy):
        if dy:
            self._gutter.scroll(0, dy)
        else:
            self._gutter.update(0, rect.y(), self._gutter.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._update_gutter_width(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cr = self.contentsRect()
        self._gutter.setGeometry(QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height()))

    def line_number_area_paint_event(self, event):
        p = QPainter(self._gutter)
        p.fillRect(event.rect(), QColor(6, 18, 34, 210))
        block = self.firstVisibleBlock()
        num = block.blockNumber()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + round(self.blockBoundingRect(block).height())
        p.setFont(self.font())
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                p.setPen(QColor("#5f83a6"))
                p.drawText(0, top, self._gutter.width() - 6, self.fontMetrics().height(),
                           Qt.AlignmentFlag.AlignRight, str(num + 1))
            block = block.next()
            top = bottom
            bottom = top + round(self.blockBoundingRect(block).height())
            num += 1

    def _highlight_current_line(self):
        extra = []
        if not self.isReadOnly():
            sel = QTextEdit.ExtraSelection()
            sel.format.setBackground(QColor(0, 212, 255, 22))
            sel.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
            sel.cursor = self.textCursor()
            sel.cursor.clearSelection()
            extra.append(sel)
        self.setExtraSelections(extra)

    def keyPressEvent(self, event):
        # Basic smart auto-indent on Enter
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            line = self.textCursor().block().text()
            indent = re.match(r"^\s*", line).group(0)
            if line.rstrip().endswith((":", "{", "(")):
                indent += "    "
            super().keyPressEvent(event)
            self.insertPlainText(indent)
            return
        super().keyPressEvent(event)


class _DiffHighlighter(QSyntaxHighlighter):
    def highlightBlock(self, text: str) -> None:
        if text.startswith("+++") or text.startswith("---") or text.startswith("@@"):
            self.setFormat(0, len(text), _fmt("#00e5ff", bold=True))
        elif text.startswith("+"):
            f = QTextCharFormat()
            f.setForeground(QColor("#7ef2b8"))
            f.setBackground(QColor(16, 82, 54, 95))
            self.setFormat(0, len(text), f)
        elif text.startswith("-"):
            f = QTextCharFormat()
            f.setForeground(QColor("#ff9aa2"))
            f.setBackground(QColor(102, 24, 34, 95))
            self.setFormat(0, len(text), f)


class DiffReviewDialog(QDialog):
    """Unified diff review modal allowing owner approval/rejection before applying changes."""

    def __init__(self, diffs: list[dict[str, Any]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("MIKEY — Review Proposed Code Diff")
        self.resize(860, 560)
        self.setStyleSheet(glass_dialog_qss())
        self._diffs = diffs
        self.approved = False

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"Review {len(diffs)} proposed file change(s):"))
        split = QSplitter(Qt.Orientation.Horizontal)
        self._list = QListWidget()
        for d in diffs:
            self._list.addItem(f"[{d.get('operation', 'modify').upper()}] {d.get('path', '')}")
        self._list.currentRowChanged.connect(self._show_row)
        split.addWidget(self._list)

        self._view = QPlainTextEdit()
        self._view.setReadOnly(True)
        self._view.setFont(px_font(11, mono=True))
        self._hl = _DiffHighlighter(self._view.document())
        split.addWidget(self._view)
        split.setSizes([240, 620])
        lay.addWidget(split, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_rej = QPushButton("REJECT")
        btn_rej.clicked.connect(self.reject)
        btn_ok = QPushButton("APPROVE && APPLY")
        btn_ok.clicked.connect(self._accept)
        btns.addWidget(btn_rej)
        btns.addWidget(btn_ok)
        lay.addLayout(btns)
        if diffs:
            self._list.setCurrentRow(0)

    def _show_row(self, row: int) -> None:
        if 0 <= row < len(self._diffs):
            self._view.setPlainText(self._diffs[row].get("diff", ""))

    def _accept(self) -> None:
        self.approved = True
        self.accept()
