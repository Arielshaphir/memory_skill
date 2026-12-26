#!/usr/bin/env python3
"""memory.py v2.1 - curated project memory for coding agents (stdlib only).

Stage 3 complete implementation: init, context, active, template, add, list, show,
search, pin, unpin, restore, review, obsolete, maintain, promote, global, install.
Storage layout:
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
MAINTAIN_EVERY = 10
COMMITS_SHOWN = 5
ROLE_LINE_LIMIT = 2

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
FIELDS = [
    "id", "type", "title", "tags", "files", "source", "confidence",
    "status", "created", "reviewed", "supersedes", "superseded_by",
]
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
CURSOR_HEADER = (
    "---\ndescription: Project memory workflow\n"
    "alwaysApply: true\n---\n\n"
)
HOOK_MARK = "memory.py context"
CONTEXT_REMINDER = (
    "Reminder: search before editing non-trivial areas "
    "(python memory.py search <terms>); at task end propose "
    "at most 3 memory candidates and write them only after approval."
)


def rules_block(script: str) -> str:
    return (
        f"{RULES_START}\n"
        "## Project memory\n"
        "Curated memory lives in `.memory/` (see SKILL.md).\n"
        f"1. At the start of every session, run `python {script} context` before touching code.\n"
        f"2. Before changing a non-trivial area, run `python {script} search <terms>`.\n"
        "3. At task end, propose at most 3 memory candidates. Write them only after I approve.\n"
        "4. Never store secrets, transcripts, or code copies.\n"
        f"{RULES_END}\n"
    )


def upsert_block(text: str, block: str) -> str:
    if RULES_START in text and RULES_END in text:
        pat = re.compile(re.escape(RULES_START) + r".*?" + re.escape(RULES_END) + r"\n?", re.S)
        return pat.sub(lambda _m: block, text, count=1)
    return (text.rstrip() + "\n\n" if text.strip() else "") + block


def script_ref(root: Path) -> str:
    me = Path(__file__).resolve()
    try:
        return me.relative_to(repo_root(root).resolve()).as_posix()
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


def slugify(text: str, max_len: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (slug[:max_len].rstrip("-") or "entry")


def memory_root() -> Path:
    env = os.environ.get("MEMORY_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.cwd() / ".memory").resolve()


def global_root() -> Path:
    env = os.environ.get("MEMORY_GLOBAL")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / ".agent-memory").resolve()


def repo_root(root: Path) -> Path:
    return root.parent if root.name == ".memory" else Path.cwd().resolve()


def ensure_initialized(root: Path) -> None:
    if not root.exists() or not (root / "entries").exists():
        raise MemoryFail(f"Memory not initialized at {root}. Run `python memory.py init` first.")


def load_state(root: Path) -> dict:
    p = root / "state.json"
    if not p.exists():
        return {"context_runs": 0, "active_updated": None}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"context_runs": 0, "active_updated": None}


def save_state(root: Path, state: dict) -> None:
    write_atomic(root / "state.json", json.dumps(state, indent=2) + "\n")


# ------------------------------------------------------- parsing & storage


def format_frontmatter(meta: dict) -> str:
    lines = ["---"]
    for key in FIELDS:
        val = meta.get(key, [] if key in LIST_FIELDS else "")
        if key in LIST_FIELDS:
            val_str = ", ".join(split_list(val))
        else:
            val_str = str(val if val is not None else "")
        lines.append(f"{key}: {val_str}")
    lines.append("---")
    return "\n".join(lines)


def parse_entry(path: Path) -> tuple[dict, str]:
    raw = path.read_text(encoding="utf-8")
    if not raw.startswith("---\n"):
        raise MemoryFail(f"Malformed entry (missing frontmatter): {path.name}")
    parts = raw.split("---\n", 2)
    if len(parts) < 3:
        raise MemoryFail(f"Malformed entry (unclosed frontmatter): {path.name}")
    fm_text, body = parts[1], parts[2].lstrip("\n")
    meta: dict = {}
    for line in fm_text.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k, v = k.strip(), v.strip()
        if k in LIST_FIELDS:
            meta[k] = split_list(v)
        elif k == "id":
            meta[k] = int(v) if v.isdigit() else v
        else:
            meta[k] = v
    return meta, body


def write_entry(path: Path, meta: dict, body: str) -> None:
    text = f"{format_frontmatter(meta)}\n\n{body.strip()}\n"
    write_atomic(path, text)


def iter_entries(root: Path) -> list[tuple[Path, dict, str]]:
    entries_dir = root / "entries"
    if not entries_dir.exists():
        return []
    out: list[tuple[Path, dict, str]] = []
    for p in sorted(entries_dir.glob("*.md")):
        meta, body = parse_entry(p)
        out.append((p, meta, body))
    out.sort(key=lambda item: int(item[1].get("id", 0)))
    return out


def find_entry(root: Path, entry_id: int) -> tuple[Path, dict, str]:
    for path, meta, body in iter_entries(root):
        if int(meta.get("id", 0)) == entry_id:
            return path, meta, body
    raise MemoryFail(f"Entry #{entry_id} not found.")


def next_id(root: Path) -> int:
    entries = iter_entries(root)
    if not entries:
        return 1
    return max(int(meta.get("id", 0)) for _, meta, _ in entries) + 1


def parse_sections(body: str) -> dict[str, str]:
    matches = list(SECTION_RE.finditer(body))
    sections: dict[str, str] = {}
    for i, m in enumerate(matches):
        name = m.group(1).strip()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        sections[name] = body[start:end].strip()
    return sections


def render_template(entry_type: str) -> str:
    return "\n\n".join(f"## {sec}\n" for sec in TYPES[entry_type]) + "\n"


def validate_content(title: str, body: str, entry_type: str, force: bool = False) -> None:
    if not title or not title.strip():
        raise MemoryFail("Title cannot be empty.")
    if len(title) > MAX_TITLE_CHARS:
        raise MemoryFail(f"Title exceeds {MAX_TITLE_CHARS} characters.")
    if len(body) > MAX_BODY_CHARS:
        raise MemoryFail(f"Body exceeds {MAX_BODY_CHARS} characters ({len(body)}).")

    for pat in SECRET_PATTERNS:
        if pat.search(title) or pat.search(body):
            raise MemoryFail("Rejected: content looks like it contains a secret or credential.")

    role_lines = len(re.findall(TRANSCRIPT_PATTERNS[0], body))
    if role_lines > ROLE_LINE_LIMIT:
        raise MemoryFail("Rejected: content looks like a chat transcript.")
    for pat in TRANSCRIPT_PATTERNS[1:]:
        if pat.search(body):
            raise MemoryFail("Rejected: content looks like a reasoning trace or transcript.")

    for block in FENCE_RE.findall(body):
        lines = block.strip().splitlines()
        if len(lines) > MAX_CODE_LINES:
            raise MemoryFail(
                f"Rejected: code block has {len(lines)} lines (max {MAX_CODE_LINES}). "
                "Reference file:line instead."
            )

    if not force:
        sections = parse_sections(body)
        missing = [s for s in TYPES[entry_type] if not sections.get(s)]
        if missing:
            raise MemoryFail(
                f"Missing or empty required section(s) for '{entry_type}': {', '.join(missing)}. "
                f"Use `python memory.py template {entry_type}` or pass --force."
            )


def enforce_cap(root: Path) -> list[int]:
    entries = iter_entries(root)
    live = [(p, m, b) for p, m, b in entries if m.get("status") in LIVE]
    if len(live) <= CAP:
        return []
    active = [(p, m, b) for p, m, b in live if m.get("status") == "active"]
    active.sort(key=lambda x: (str(x[1].get("reviewed", "")), int(x[1].get("id", 0))))
    overflow = len(live) - CAP
    demoted: list[int] = []
    for p, m, b in active[:overflow]:
        m["status"] = "demoted"
        write_entry(p, m, b)
        demoted.append(int(m["id"]))
    return demoted


# --------------------------------------------------------------- git info


def run_git(cwd: Path, args: list[str]) -> str:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return res.stdout.strip() if res.returncode == 0 else ""
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""


def changed_files(cwd: Path) -> set[str]:
    files: set[str] = set()
    for cmd in (["diff", "--name-only"], ["diff", "--cached", "--name-only"], ["ls-files", "-m"]):
        out = run_git(cwd, cmd)
        for line in out.splitlines():
            p = line.strip().replace("\\", "/")
            if p:
                files.add(p)
    return files


# --------------------------------------------------------------- commands


def cmd_init(_args: argparse.Namespace) -> int:
    root = memory_root()
    (root / "entries").mkdir(parents=True, exist_ok=True)
    summary = root / "summary.md"
    active = root / "active.md"
    state = root / "state.json"
    if not summary.exists():
        write_atomic(summary, SUMMARY_TEMPLATE)
    if not active.exists():
        write_atomic(active, ACTIVE_TEMPLATE)
    if not state.exists():
        save_state(root, {"context_runs": 0, "active_updated": None})
    print(f"Initialized project memory at {root}")
    return 0


def cmd_active(args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)
    active_path = root / "active.md"

    if args.set is not None:
        text = sys.stdin.read() if args.set == "-" else args.set
        if not text.strip().startswith("#"):
            text = f"# Active task\n\n{text.strip()}\n"
        else:
            text = text.strip() + "\n"
        write_atomic(active_path, text)
        state = load_state(root)
        state["active_updated"] = dt.datetime.now().isoformat(timespec="seconds")
        save_state(root, state)
        print("Updated active.md")
        return 0

    print(active_path.read_text(encoding="utf-8").strip())
    return 0


def cmd_context(_args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)
    state = load_state(root)
    state["context_runs"] = int(state.get("context_runs", 0)) + 1
    save_state(root, state)

    summary = (root / "summary.md").read_text(encoding="utf-8").strip()
    active = (root / "active.md").read_text(encoding="utf-8").strip()
    entries = iter_entries(root)
    pinned = [(m, b) for _, m, b in entries if m.get("status") == "pinned"]

    print(summary)
    print("\n---\n")
    print(active)

    if pinned:
        print("\n---\n\n# Pinned entries\n")
        for m, _ in pinned:
            print(f"- [#{m['id']}] ({m['type']}) {m['title']}")

    cwd = repo_root(root)
    status_out = run_git(cwd, ["status", "--short"])
    if status_out:
        print("\n---\n\n# Working tree changes\n")
        print(status_out)

    git_args = ["log", f"-n{COMMITS_SHOWN}", "--oneline"]
    if state.get("active_updated"):
        git_args.append(f"--since={state['active_updated']}")
    log_out = run_git(cwd, git_args)
    if log_out:
        print("\n---\n\n# Recent commits\n")
        print(log_out)

    print(f"\n---\n\n{CONTEXT_REMINDER}")
    if state["context_runs"] % MAINTAIN_EVERY == 0:
        print("Note: consider running `python memory.py maintain`.")
    return 0


def cmd_template(args: argparse.Namespace) -> int:
    print(render_template(args.type), end="")
    return 0


def build_body_from_args(args: argparse.Namespace) -> str:
    if args.body_file:
        if args.body_file == "-":
            return sys.stdin.read()
        p = Path(args.body_file)
        if not p.exists():
            raise MemoryFail(f"Body file not found: {p}")
        return p.read_text(encoding="utf-8")

    if args.section:
        parts: list[str] = []
        for item in args.section:
            if "=" not in item:
                raise MemoryFail(f"Invalid --section '{item}'. Expected 'Name=text'.")
            name, text = item.split("=", 1)
            parts.append(f"## {name.strip()}\n{text.strip()}")
        return "\n\n".join(parts) + "\n"

    raise MemoryFail("Provide --body-file PATH (or -) or at least one --section 'Name=text'.")


def cmd_add(args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)

    body = build_body_from_args(args)
    validate_content(args.title, body, args.type, force=args.force)

    eid = next_id(root)
    supersedes_ids = [int(x) for x in split_list(args.supersedes) if x.isdigit()]
    now = today()
    meta = {
        "id": eid,
        "type": args.type,
        "title": args.title.strip(),
        "tags": split_list(args.tags),
        "files": split_list(args.files),
        "source": args.source,
        "confidence": args.confidence,
        "status": "pinned" if args.pin else "active",
        "created": now,
        "reviewed": now,
        "supersedes": [str(x) for x in supersedes_ids],
        "superseded_by": [],
    }

    filename = f"{eid:04d}-{slugify(args.title)}.md"
    entry_path = root / "entries" / filename
    write_entry(entry_path, meta, body)

    for old_id in supersedes_ids:
        try:
            old_path, old_meta, old_body = find_entry(root, old_id)
            old_meta["status"] = "obsolete"
            sup_by = split_list(old_meta.get("superseded_by", []))
            if str(eid) not in sup_by:
                sup_by.append(str(eid))
            old_meta["superseded_by"] = sup_by
            write_entry(old_path, old_meta, old_body)
        except MemoryFail:
            print(f"Warning: superseded entry #{old_id} not found.", file=sys.stderr)

    demoted = enforce_cap(root)
    print(f"Added [#{eid}] ({args.type}, {meta['status']}) -> {entry_path.name}")
    if demoted:
        print(f"Cap ({CAP}) exceeded; demoted: {', '.join(f'#{i}' for i in demoted)}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)
    entries = iter_entries(root)

    shown = 0
    for _, meta, _ in entries:
        status = meta.get("status", "active")
        if not args.all and status not in LIVE:
            continue
        if args.type and meta.get("type") != args.type:
            continue
        pin_mark = "*" if status == "pinned" else " "
        print(
            f"{pin_mark} #{int(meta['id']):04d} [{meta['type']:<10}] "
            f"({status:<8}) {meta['title']}"
        )
        shown += 1

    if shown == 0:
        print("No matching entries.")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)
    path, _, _ = find_entry(root, args.id)
    print(path.read_text(encoding="utf-8").strip())
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)

    terms = [t.lower() for t in args.terms if t.strip()]
    if not terms:
        raise MemoryFail("Provide at least one search term.")

    changed = changed_files(repo_root(root))
    scored: list[tuple[int, int, dict]] = []

    for _, meta, body in iter_entries(root):
        status = meta.get("status", "active")
        if not args.all and status not in LIVE:
            continue

        title_l = str(meta.get("title", "")).lower()
        tags_l = " ".join(split_list(meta.get("tags", []))).lower()
        files_norm = {f.replace("\\", "/").lstrip("./") for f in split_list(meta.get("files", []))}
        sections = parse_sections(body)
        symptom_l = sections.get("Symptom", "").lower() if meta.get("type") == "bug" else ""
        body_l = body.lower()

        score = 0
        for term in terms:
            if term in title_l:
                score += 50
            if term in tags_l:
                score += 35
            if term in symptom_l:
                score += 25
            if term in body_l:
                score += 10

        if changed and (files_norm & changed):
            score += 15

        if score > 0:
            scored.append((score, int(meta.get("id", 0)), meta))

    scored.sort(key=lambda item: (-item[0], item[1]))
    if args.limit is not None:
        scored = scored[: max(0, args.limit)]

    if not scored:
        print("No matching entries.")
        return 0

    for score, eid, meta in scored:
        print(
            f"[{score:>3}] #{eid:04d} ({meta.get('type')}, {meta.get('status')}) "
            f"{meta.get('title')}"
        )
    return 0


def cmd_pin(args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)
    path, meta, body = find_entry(root, args.id)
    meta["status"] = "pinned"
    meta["reviewed"] = today()
    write_entry(path, meta, body)
    demoted = enforce_cap(root)
    print(f"Pinned #{args.id}")
    if demoted:
        print(f"Cap ({CAP}) exceeded; demoted: {', '.join(f'#{i}' for i in demoted)}")
    return 0


def cmd_unpin(args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)
    path, meta, body = find_entry(root, args.id)
    if meta.get("status") == "pinned":
        meta["status"] = "active"
    meta["reviewed"] = today()
    write_entry(path, meta, body)
    print(f"Unpinned #{args.id} (status={meta['status']})")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)
    path, meta, body = find_entry(root, args.id)
    meta["status"] = "active"
    meta["reviewed"] = today()
    write_entry(path, meta, body)
    demoted = enforce_cap(root)
    print(f"Restored #{args.id} to active")
    if demoted:
        print(f"Cap ({CAP}) exceeded; demoted: {', '.join(f'#{i}' for i in demoted)}")
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)
    path, meta, body = find_entry(root, args.id)
    meta["reviewed"] = today()
    if args.confidence:
        meta["confidence"] = args.confidence
    write_entry(path, meta, body)
    print(f"Reviewed #{args.id} (reviewed={meta['reviewed']}, confidence={meta.get('confidence')})")
    return 0


def cmd_obsolete(args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)
    path, meta, body = find_entry(root, args.id)
    meta["status"] = "obsolete"
    if args.by is not None:
        sup_by = split_list(meta.get("superseded_by", []))
        if str(args.by) not in sup_by:
            sup_by.append(str(args.by))
        meta["superseded_by"] = sup_by

    note = f"\n\n<!-- obsolete ({today()}): {args.reason.strip()} -->\n"
    if f"obsolete ({today()}):" not in body:
        body = body.rstrip() + note
    write_entry(path, meta, body)
    print(f"Marked #{args.id} as obsolete")
    return 0


def tokens_for_similarity(title: str, body: str) -> set[str]:
    words = {w for w in WORD_RE.findall(f"{title} {body}".lower()) if w not in STOPWORDS and len(w) > 1}
    return words


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def rebuild_summary_index(root: Path, entries: list[tuple[Path, dict, str]]) -> None:
    summary_path = root / "summary.md"
    text = summary_path.read_text(encoding="utf-8") if summary_path.exists() else SUMMARY_TEMPLATE

    live_entries = [m for _, m, _ in entries if m.get("status") in LIVE]
    lines = ["", "## Index", ""]
    for m in live_entries:
        lines.append(f"- [#{int(m['id']):04d}] ({m['type']}, {m['status']}) {m['title']}")
    lines.append("")
    block = f"{INDEX_START}" + "\n".join(lines) + f"{INDEX_END}"

    if INDEX_START in text and INDEX_END in text:
        pat = re.compile(re.escape(INDEX_START) + r".*?" + re.escape(INDEX_END), re.S)
        updated = pat.sub(lambda _m: block, text, count=1)
    else:
        updated = text.rstrip() + "\n\n" + block + "\n"
    write_atomic(summary_path, updated)


def cmd_maintain(_args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)

    demoted = enforce_cap(root)
    entries = iter_entries(root)
    rebuild_summary_index(root, entries)

    cutoff = dt.date.today() - dt.timedelta(days=STALE_DAYS)
    stale: list[int] = []
    live_items: list[tuple[int, str, set[str]]] = []

    for _, meta, body in entries:
        eid = int(meta.get("id", 0))
        status = meta.get("status", "active")
        rev_str = str(meta.get("reviewed", ""))
        try:
            if status in LIVE and rev_str and dt.date.fromisoformat(rev_str) < cutoff:
                stale.append(eid)
        except ValueError:
            pass
        if status in LIVE:
            live_items.append((eid, str(meta.get("title", "")), tokens_for_similarity(str(meta.get("title", "")), body)))

    dups: list[tuple[int, int, float]] = []
    for i in range(len(live_items)):
        id_a, _, tok_a = live_items[i]
        for j in range(i + 1, len(live_items)):
            id_b, _, tok_b = live_items[j]
            sim = jaccard(tok_a, tok_b)
            if sim >= DUP_THRESHOLD:
                dups.append((id_a, id_b, sim))

    state = load_state(root)
    state["context_runs"] = 0
    state["last_maintained"] = today()
    save_state(root, state)

    print(f"Maintain complete: live={len(live_items)}/{CAP}, demoted={demoted}, stale={stale}, duplicates={len(dups)}")
    for a, b, sim in dups:
        print(f"  duplicate candidate: #{a} <-> #{b} (similarity={sim:.2f})")
    return 0


def load_candidates(groot: Path) -> dict:
    p = groot / "candidates.json"
    if not p.exists():
        return {"candidates": []}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("candidates"), list):
            return data
    except json.JSONDecodeError:
        pass
    return {"candidates": []}


def save_candidates(groot: Path, data: dict) -> None:
    write_atomic(groot / "candidates.json", json.dumps(data, indent=2) + "\n")


def rebuild_global_patterns(groot: Path, data: dict) -> None:
    promoted = [c for c in data.get("candidates", []) if len(c.get("projects", [])) >= 2]
    lines = ["# Promoted global patterns", ""]
    if not promoted:
        lines.append("_No patterns promoted to global yet (requires 2+ distinct projects)._")
    else:
        for c in promoted:
            proj = ", ".join(c.get("projects", []))
            lines.append(f"## [{c['type']}] {c['title']}")
            lines.append(f"- Confirmed projects: {proj}")
            lines.append(f"- Updated: {c.get('updated', today())}")
            lines.append("")
            lines.append(c.get("body", "").strip())
            lines.append("")
    write_atomic(groot / "patterns.md", "\n".join(lines).strip() + "\n")


def cmd_promote(args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)
    _, meta, body = find_entry(root, args.id)

    etype = str(meta.get("type", ""))
    if etype not in GLOBAL_TYPES:
        raise MemoryFail(f"Only {', '.join(GLOBAL_TYPES)} entries can be promoted (got '{etype}').")

    groot = global_root()
    groot.mkdir(parents=True, exist_ok=True)
    data = load_candidates(groot)

    proj_key = str(repo_root(root))
    title = str(meta.get("title", "")).strip()
    key = f"{etype}:{title.lower()}"
    now = today()

    found = None
    for item in data["candidates"]:
        if item.get("key") == key:
            found = item
            break

    if found is None:
        found = {
            "key": key,
            "type": etype,
            "title": title,
            "body": body.strip(),
            "projects": [proj_key],
            "created": now,
            "updated": now,
        }
        data["candidates"].append(found)
    else:
        projects = list(dict.fromkeys(found.get("projects", [])))
        if proj_key not in projects:
            projects.append(proj_key)
        found["projects"] = projects
        found["body"] = body.strip()
        found["updated"] = now

    save_candidates(groot, data)
    rebuild_global_patterns(groot, data)

    count = len(found["projects"])
    if count >= 2:
        print(f"Promoted #{args.id} ('{title}') to GLOBAL patterns ({count} projects).")
    else:
        print(f"Recorded #{args.id} ('{title}') as global candidate (1/2 projects).")
    return 0


def cmd_global(args: argparse.Namespace) -> int:
    groot = global_root()
    if args.candidates:
        data = load_candidates(groot)
        cands = data.get("candidates", [])
        if not cands:
            print("No global candidates.")
            return 0
        for c in cands:
            projs = len(c.get("projects", []))
            print(f"- [{c.get('type')}] {c.get('title')} (projects={projs})")
        return 0

    patterns_path = groot / "patterns.md"
    if not patterns_path.exists():
        print("No promoted global patterns yet.")
        return 0
    print(patterns_path.read_text(encoding="utf-8").strip())
    return 0


def install_claude_hook(repo: Path, script: str) -> Path:
    settings_path = repo / ".claude" / "settings.json"
    data: dict = {}
    if settings_path.exists():
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}

    hooks = data.setdefault("hooks", {})
    session_hooks = hooks.setdefault("SessionStart", [])
    cmd = f"python {script} context"

    already = any(
        HOOK_MARK in json.dumps(entry)
        for entry in session_hooks
    )
    if not already:
        session_hooks.append({
            "matcher": "",
            "hooks": [{"type": "command", "command": cmd}],
        })

    write_atomic(settings_path, json.dumps(data, indent=2) + "\n")
    return settings_path


def cmd_install(args: argparse.Namespace) -> int:
    root = memory_root()
    ensure_initialized(root)
    repo = repo_root(root)
    script = script_ref(root)
    block = rules_block(script)

    targets = args.target or [k for k, rel in INSTRUCTION_FILES.items() if (repo / rel).exists()]
    if not targets:
        targets = ["agents"]

    updated_files: list[str] = []
    for t in targets:
        rel = INSTRUCTION_FILES[t]
        target_path = repo / rel
        existing = target_path.read_text(encoding="utf-8") if target_path.exists() else ""
        if t == "cursor" and not existing.strip():
            existing = CURSOR_HEADER
        new_text = upsert_block(existing, block)
        write_atomic(target_path, new_text)
        updated_files.append(rel)

    msg = f"Installed memory rules in: {', '.join(updated_files)}"
    if args.hook:
        hook_path = install_claude_hook(repo, script)
        msg += f" | configured SessionStart hook in {hook_path.relative_to(repo)}"
    print(msg)
    return 0


# ----------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=f"Project memory CLI (v{VERSION})")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Initialize .memory/ in current repository")
    sub.add_parser("context", help="Print summary, active task, pinned entries, and git status")

    p_active = sub.add_parser("active", help="Show or update active.md")
    p_active.add_argument("--set", dest="set", default=None, help="Set active task text (or '-' for stdin)")

    p_tpl = sub.add_parser("template", help="Print a markdown skeleton for an entry type")
    p_tpl.add_argument("type", choices=sorted(TYPES.keys()))

    p_add = sub.add_parser("add", help="Add a new memory entry")
    p_add.add_argument("--type", required=True, choices=sorted(TYPES.keys()))
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--tags", default="")
    p_add.add_argument("--files", default="")
    p_add.add_argument("--source", default="observed", choices=SOURCES)
    p_add.add_argument("--confidence", default="medium", choices=CONFIDENCE)
    p_add.add_argument("--pin", action="store_true")
    p_add.add_argument("--supersedes", default="")
    p_add.add_argument("--force", action="store_true", help="Skip required section check")
    p_add.add_argument("--body-file", default=None)
    p_add.add_argument("--section", action="append", default=[])

    p_list = sub.add_parser("list", help="List memory entries")
    p_list.add_argument("--type", default=None, choices=sorted(TYPES.keys()))
    p_list.add_argument("--all", action="store_true", help="Include demoted and obsolete entries")

    p_show = sub.add_parser("show", help="Show a single entry by ID")
    p_show.add_argument("id", type=int)

    p_search = sub.add_parser("search", help="Search entries by terms")
    p_search.add_argument("terms", nargs="+")
    p_search.add_argument("--all", action="store_true", help="Include demoted and obsolete entries")
    p_search.add_argument("--limit", type=int, default=None)

    for name, help_txt in (
        ("pin", "Pin an entry to exempt it from demotion"),
        ("unpin", "Unpin an entry back to active"),
        ("restore", "Restore a demoted or obsolete entry to active"),
    ):
        sub_p = sub.add_parser(name, help=help_txt)
        sub_p.add_argument("id", type=int)

    p_review = sub.add_parser("review", help="Mark an entry as reviewed today")
    p_review.add_argument("id", type=int)
    p_review.add_argument("--confidence", default=None, choices=CONFIDENCE)

    p_obs = sub.add_parser("obsolete", help="Mark an entry as obsolete")
    p_obs.add_argument("id", type=int)
    p_obs.add_argument("--reason", required=True)
    p_obs.add_argument("--by", type=int, default=None)

    sub.add_parser("maintain", help="Enforce cap, detect stale/duplicates, rebuild summary index")

    p_prom = sub.add_parser("promote", help="Record a pattern/decision as a global candidate")
    p_prom.add_argument("id", type=int)

    p_glob = sub.add_parser("global", help="Show promoted global patterns")
    p_glob.add_argument("--candidates", action="store_true", help="Show global candidates")

    p_inst = sub.add_parser("install", help="Install agent instruction rules and optional hook")
    p_inst.add_argument(
        "--target",
        action="append",
        choices=sorted(INSTRUCTION_FILES.keys()),
        default=[],
    )
    p_inst.add_argument("--hook", action="store_true", help="Add Claude Code SessionStart hook")

    return p


DISPATCH = {
    "init": cmd_init,
    "context": cmd_context,
    "active": cmd_active,
    "template": cmd_template,
    "add": cmd_add,
    "list": cmd_list,
    "show": cmd_show,
    "search": cmd_search,
    "pin": cmd_pin,
    "unpin": cmd_unpin,
    "restore": cmd_restore,
    "review": cmd_review,
    "obsolete": cmd_obsolete,
    "maintain": cmd_maintain,
    "promote": cmd_promote,
    "global": cmd_global,
    "install": cmd_install,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return DISPATCH[args.cmd](args)
    except MemoryFail as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())