# Collect Claude Code and Codex sessions

Import your local Claude Code (`~/.claude/projects/*/*.jsonl`) and Codex
(`~/.codex/sessions/**/*.jsonl`) transcripts into one RememberStack memory.

Each session is rendered as one Markdown document in the
`/docs/guides/ingest-conversations` turn format, keeping only user and
assistant text turns (no tool calls, tool output, system prompts, or reasoning)
and applying best-effort regex redaction to common secret patterns. Each session
keeps a stable `(source_kind, source_ref)` identity in `living` mode, so
re-running skips unchanged sessions and updates grown ones.

## Prerequisites

- A running RememberStack deployment and credentials (`REMEMBER_API_URL` and
  `REMEMBER_API_KEY`, or `remember setup`).
- `remember` installed (`pip install remember` or run with `uv run --with remember`).

## Usage

Dry run is the default and sends nothing. Select sessions with `--project`,
`--since`/`--until`, or `--all`:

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
