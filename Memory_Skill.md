---
name: project-memory
description: Persistent, curated project memory for coding agents. Records decisions (ADR-style), bug notes, hidden couplings, pinned constraints, facts and proven patterns. Use at session start (context), when searching for prior knowledge, and at task end (propose up to 3 memory candidates).
version: 2.1
---

# Project Memory Skill (v2.1)

## Purpose

Keep a small, high-signal memory of things a future session would otherwise
re-learn the hard way: why something was decided, what a bug looked like and
what fixed it, which parts of the code silently depend on each other, and
which constraints must never be violated.

Memory is curated, not logged. If you are not sure something is worth keeping,
don't keep it.

## Never store

- Secrets: keys, tokens, passwords, connection strings, private URLs with credentials.
- Transcripts, chat logs, or chain-of-thought / reasoning traces.
- Generated documents or copies of code. Reference `path/to/file.py:123` instead.
  (Code blocks longer than 10 lines are rejected.)
- Ephemeral task state. That belongs in `active.md`, not in entries.

`memory.py add` rejects content that looks like secrets, transcripts or
large code copies. Do not try to work around the check.

## Layout

```
<repo>/.memory/
  summary.md        # human-written overview + auto-generated index block
  active.md         # current task state (overwritten freely)
  entries/NNNN-slug.md
~/.agent-memory/
  candidates.json   # global pattern candidates with the projects that confirmed them
  patterns.md       # promoted global patterns (proven in 2+ projects)
```

Override locations with `MEMORY_ROOT` and `MEMORY_GLOBAL`.

## Entry types and required sections

| Type         | Use for                                      | Required sections |
|--------------|----------------------------------------------|-------------------|
| `decision`   | ADR / decision note                          | Context, Decision, Alternatives, Consequences |
| `bug`        | Bug note                                     | Symptom, Root cause, Fix, Verification, Prevention |
| `coupling`   | Hidden coupling between files/systems        | Coupled items, Why hidden, Keep in sync by |
| `constraint` | Constraint that must never be violated       | Constraint, Reason, Scope |
| `fact`       | Stable project fact not obvious from code    | Fact |
| `pattern`    | Reusable approach that worked                | Pattern, When to use, Evidence |

Get a skeleton with `python memory.py template <type>`.

Constraints that must never be violated should normally be added with `--pin`.

## Metadata fields

`id, type, title, tags, files, source, confidence, status, created, reviewed,
supersedes, superseded_by`

- `source`: `observed` | `user` | `docs` | `inferred`
- `confidence`: `low` | `medium` | `high`. These are labels only. No numeric
  scores, because they suggest more precision than we have.
- `status`: `active` | `pinned` | `demoted` | `obsolete`
- `reviewed`: date the entry was last confirmed still true

## Workflow

### 1. Session start
Run `python memory.py context`. It prints the summary, the active task, pinned
entries, files changed in the working tree, and up to the last 5 commits since
`active.md` was last updated. Read it before you touch code.

### 2. During the task
- Before you change a non-trivial area, run `python memory.py search <terms>`.
  Results are ranked by title, then tags, then bug `Symptom` text, then entries
  linked to currently changed files, then the body.
- When an entry turns out to be wrong, correct it (see below). Don't work
  around it silently.
- Keep `active.md` current with `python memory.py active --set "..."`.

### 3. Task end: propose up to 3 candidates
Propose **at most 3** memory candidates to the user. Classify each one:

```
Candidate 1
  action:     new | update #N | correct #N | obsolete #N | pin #N
  type:       decision | bug | coupling | constraint | fact | pattern
  scope:      project | global-candidate
  title:      ...
  why keep:   one sentence on what future work this prevents or speeds up
```

Write entries only after the user approves. If nothing meets the bar, say
"No memory candidates."

## Install

Run once per repository:

    python memory.py init
    python memory.py install [--target agents|claude|cursor|copilot] [--hook]

`install` writes a short rule block into the agent instruction file(s)
(`AGENTS.md`, `CLAUDE.md`, `.cursor/rules/memory.mdc`,
`.github/copilot-instructions.md`). With no `--target` it uses the files that
already exist, or creates `AGENTS.md`. The block sits between
`<!-- project-memory:start/end -->` markers, so re-running updates it in place
and never duplicates it. `--hook` adds a Claude Code SessionStart hook that
runs `python memory.py context` automatically.

## Corrections and obsolescence

- Correct: write the replacement with `add ... --supersedes N`. The old entry
  becomes `obsolete` and gets `superseded_by` set.
- Obsolete without a replacement: `python memory.py obsolete N --reason "..."`.
- Confirm still true: `python memory.py review N` (updates `reviewed`).

## Pinning and the 50-entry cap

- Live entries (`active` + `pinned`) are capped at **50**.
- If the cap is exceeded, the least-recently-reviewed `active` entries are
  demoted automatically.
- `pin N` exempts an entry from automatic demotion.

## Maintenance

Run `python memory.py maintain` every ~10 sessions or when `context` asks you to.
It enforces the cap, finds stale entries and likely duplicate pairs, and
regenerates the index block in `summary.md`.

## Global patterns

- `python memory.py promote N` records a `pattern` or `decision` entry as a
  global candidate.
- A candidate becomes global only after confirmation in 2 or more distinct projects.
- `python memory.py global` shows promoted patterns.

## Command reference

```
python memory.py init
python memory.py context
python memory.py active [--set TEXT | --set -]
python memory.py template TYPE
python memory.py add --type TYPE --title T [--tags a,b] [--files p1,p2]
                     [--source S] [--confidence C] [--pin]
                     [--supersedes N[,M]] [--force]
                     (--body-file PATH | --body-file - | --section "Name=text" ...)
python memory.py list [--type TYPE] [--all]
python memory.py show N
python memory.py search TERMS... [--all] [--limit K]
python memory.py pin N | unpin N | restore N
python memory.py review N [--confidence C]
python memory.py obsolete N --reason TEXT [--by M]
python memory.py maintain
python memory.py promote N
python memory.py global [--candidates]
```
