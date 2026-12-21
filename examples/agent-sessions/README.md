# Collect Claude Code and Codex sessions

Decisions made in yesterday's Claude Code thread or last week's Codex run
stay buried in local JSON Lines (`.jsonl`) transcript files. Grepping raw logs
mixes answers with tool output and cannot track what changed over time.

This example imports local Claude Code (`~/.claude/projects/*/*.jsonl`) and
Codex (`~/.codex/sessions/**/*.jsonl`) transcripts into one RememberStack
memory so your agents can recall past decisions with sources.

Each session is rendered as one Markdown document in the speaker-turn format
from `/docs/guides/ingest-conversations`, keeping only user and assistant text
turns (no tool calls, tool output, system prompts, or reasoning) and applying
best-effort regex redaction to common secret patterns. Each session keeps a
stable `(source_kind, source_ref)` source identity with `versioning_mode="living"`,
so re-running skips unchanged sessions and appends new turns as a new version.

## Prerequisites

- A running RememberStack deployment and API credentials (`REMEMBER_API_URL`
  and `REMEMBER_API_KEY`, or configure them interactively with `remember setup`).
- The `remember` Python package (`pip install remember`, or run with
  `uv run --with remember`).

## Usage

Dry run is the default and sends nothing, because document processing incurs
model costs. Choose which sessions to inspect with `--project`, `--since`/`--until`,
or `--all`:

```bash
# List sessions for one project folder and inspect their sizes
python import_sessions.py --project ~/code/billing-app

# Filter by date range (UTC)
python import_sessions.py --since 2026-09-01 --until 2026-09-30

# Ingest matching sessions and wait until they are queryable
python import_sessions.py --project ~/code/billing-app --send --wait
```

Secret redaction uses best-effort pattern matching for common API keys,
tokens, PEM blocks, and `KEY=value` assignments. It is not a guarantee; review
what sessions you select before running `--send`.

## Query later

```bash
remember query "What did we decide about the invoice exporter?"
remember query text "invoice exporter" --combined
```

## Offline tests

```bash
pytest -c /dev/null --rootdir . -q
```
