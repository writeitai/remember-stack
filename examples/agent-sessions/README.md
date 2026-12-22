# Collect coding-agent sessions

Claude Code, Codex, Cursor, Antigravity, and Grok each save a local JSON Lines
(`.jsonl`) transcript of a coding session. A decision from yesterday's session
stays in that file. Grepping the raw file mixes the answer with tool output
and cannot track what changed over time.

This example imports those transcripts into one RememberStack memory so your
agents can recall past decisions with sources:

- Claude Code: `~/.claude/projects/*/*.jsonl`
- Codex: `~/.codex/sessions/**/*.jsonl`
- Cursor: `~/.cursor/projects/*/agent-transcripts/*/*.jsonl`
- Antigravity: `~/.gemini/antigravity-cli/brain/*/` and
  `~/.gemini/antigravity/brain/*/`
- Grok: `~/.grok/sessions/*/*/chat_history.jsonl` (helper-agent sessions are skipped)

Each session is rendered as one Markdown document in the speaker-turn format
from `/docs/guides/ingest-conversations`, keeping only user and assistant text
turns (no tool calls, tool output, system prompts, or reasoning) and applying
best-effort regex redaction to common secret patterns. Each session keeps a
stable `(source_kind, source_ref)` source identity with `versioning_mode="living"`,
so re-running skips unchanged sessions and appends new turns as a new version.
`source_ref` is `<tool>/<session-id>`, for example `cursor/cu-billing-001`.

The same walkthrough is published at
`/docs/guides/collect-agent-sessions`.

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
# List the synthetic billing-app sessions and inspect their sizes
python import_sessions.py --project /Users/dev/billing-app \
  --claude-dir fixtures/claude/projects \
  --codex-dir fixtures/codex/sessions \
  --cursor-dir fixtures/cursor/projects \
  --antigravity-dir fixtures/antigravity/brain \
  --grok-dir fixtures/grok/sessions

# List sessions for one project folder on this machine
python import_sessions.py --project ~/code/billing-app

# Filter by date range (UTC)
python import_sessions.py --since 2026-09-01 --until 2026-09-30

# Ingest matching sessions and wait until they are queryable
python import_sessions.py --project ~/code/billing-app --send --wait
```

Omit the `--*-dir` flags to read your own sessions. Filter one tool with
`--tool claude`, `--tool codex`, `--tool cursor`, `--tool antigravity`, or
`--tool grok`. Repeat `--antigravity-dir` to scan an extra brain directory.
The defaults are `~/.claude/projects`, `~/.codex/sessions`,
`~/.cursor/projects`, both Antigravity brain directories above, and
`~/.grok/sessions`.

Secret redaction uses best-effort pattern matching for common API keys,
tokens, PEM blocks, and `KEY=value` assignments. It is not a guarantee; review
what sessions you select before running `--send`. Cursor's project folder is
recovered from the directory name, and that recovery was checked on macOS.
A session whose working directory cannot be read is listed as `unknown` and
is skipped by `--project`.

## Query later

```bash
remember query "What did we decide about the invoice exporter?"
remember query text "invoice exporter" --combined
```

## Offline tests

```bash
pytest -c /dev/null --rootdir . -q
```
