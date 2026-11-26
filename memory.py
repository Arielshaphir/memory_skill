#!/usr/bin/env python3
"""memory.py v2.1 - curated project memory for coding agents (stdlib only).

See SKILL.md for the workflow. Storage layout:
  <repo>/.memory/        summary.md, active.md, state.json, entries/NNNN-slug.md
  ~/.agent-memory/       candidates.json, patterns.md
Override with MEMORY_ROOT (the .memory directory) and MEMORY_GLOBAL.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

VERSION = "2.1"
CAP = 50
STALE_DAYS = 90
DUP_THRESHOLD = 0.5
MAX_BODY_CHARS = 4000
MAX_CODE_LINES = 10
MAX_TITLE_CHARS = 120
MAINTAIN_EVERY = 10          # suggest `maintain` after this many `context` runs
COMMITS_SHOWN = 5
ROLE_LINE_LIMIT = 2          # role-prefixed lines tolerated before text counts as a transcript

TYPES = {
    "decision": ["Context", "Decision", "Alternatives", "Consequences"],
    "bug": ["Symptom", "Root cause", "Fix", "Verification", "Prevention"],
    "coupling": ["Coupled items", "Why hidden", "Keep in sync by"],
    "constraint": ["Constraint", "Reason", "Scope"],
    "fact": ["Fact"],
    "pattern": ["Pattern", "When to use", "Evidence"],
}
SOURCES = ["observed", "user", "docs", "inferred"]
CONFIDENCE = ["low", "medium", "high"]
STATUSES = ["active", "pinned", "demoted", "obsolete"]
LIVE = ("active", "pinned")
FIELDS = ["id", "type", "title", "tags", "files", "source", "confidence",
          "status", "created", "reviewed", "supersedes", "superseded_by"]
LIST_FIELDS = ("tags", "files", "supersedes", "superseded_by")
GLOBAL_TYPES = ("pattern", "decision")

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|token)\s*[:=]\s*\S{6,}"),
    re.compile(r"(?i)\b[a-z]+://[^\s:/]+:[^\s@/]+@"),
]
TRANSCRIPT_PATTERNS = [
    re.compile(r"(?im)^\s*(user|assistant|human|ai|system)\s*:"),
    re.compile(r"(?i)</?(thinking|scratchpad|reasoning)>"),
    re.compile(r"(?i)\blet me think step by step\b"),
]
FENCE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.S)
SECTION_RE = re.compile(r"(?m)^##[ \t]+(.+?)[ \t]*$")
WORD_RE = re.compile(r"[a-z0-9_]+")
STOPWORDS = frozenset(
    "the and for with that this from into are was were has have not but you your "
    "when then than they them its our out use used using via per can will should "
    "would could also only just been being does did done any all".split()
)

INDEX_START = "<!-- memory-index:start -->"
INDEX_END = "<!-- memory-index:end -->"
SUMMARY_TEMPLATE = f"""# Project memory summary

<!-- Human-written overview: what this project is, main components, how to
build/test, and anything a new session must know first. Keep it short. -->

{INDEX_START}
{INDEX_END}
"""
ACTIVE_TEMPLATE = "# Active task\n\n_No active task._\n"

RULES_START = "<!-- project-memory:start -->"
RULES_END = "<!-- project-memory:end -->"
INSTRUCTION_FILES = {
    "agents": "AGENTS.md",
    "claude": "CLAUDE.md",
    "cursor": ".cursor/rules/memory.mdc",
    "copilot": ".github/copilot-instructions.md",
}
CURSOR_HEADER = ("---\ndescription: Project memory workflow\n"
                 "alwaysApply: true\n---\n\n")
HOOK_MARK = "memory.py context"
CONTEXT_REMINDER = ("Reminder: search before editing non-trivial areas "
                    "(python memory.py search <terms>); at task end propose "
                    "at most 3 memory candidates and write them only after approval.")


def rules_block(script: str) -> str:
    return (f"{RULES_START}\n"
            "## Project memory\n"
            "Curated memory lives in `.memory/` (see SKILL.md).\n"
            f"1. At the start of every session, run `python {script} context` before touching code.\n"
            f"2. Before changing a non-trivial area, run `python {script} search <terms>`.\n"
            "3. At task end, propose at most 3 memory candidates. Write them only after I approve.\n"
            "4. Never store secrets, transcripts, or code copies.\n"
            f"{RULES_END}\n")


def upsert_block(text: str, block: str) -> str:
    if RULES_START in text and RULES_END in text:
        pat = re.compile(re.escape(RULES_START) + r".*?" + re.escape(RULES_END) + r"\n?", re.S)
        return pat.sub(lambda _m: block, text, count=1)
    return (text.rstrip() + "\n\n" if text.strip() else "") + block


def script_ref(root: Path) -> str:
    me = Path(__file__).resolve()
    try:
        return me.relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(me)


class MemoryFail(Exception):
    """User-facing error; printed without a traceback."""


# ---------------------------------------------------------------- helpers


def today() -> str:
    return dt.date.today().isoformat()


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def split_list(value) -> list[str]:
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return [x.strip() for x in str(value or "").split(",") if x.strip()]