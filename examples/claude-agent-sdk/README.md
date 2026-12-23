# Claude Agent SDK with RememberStack over MCP

RememberStack is an open-source memory engine for AI agents, and `remember` is
its Python package. By default, each [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/mcp)
run starts with no memory of earlier runs.

This example connects a Python Claude Agent SDK agent directly to
`remember mcp`, the Model Context Protocol (MCP) server included in `remember`,
over standard input and output. One run stores a decision, and a fresh run
recalls it with its source, without writing custom tool wrappers in Python.

Both runs keep least-privilege permissions:

- `tools=[]`, `strict_mcp_config=True`, `setting_sources=[]`, and
  `permission_mode="dontAsk"` disable built-in file and shell tools and ignore
  local settings.
- `store` runs `remember mcp` with only `mcp__remember__ingest` allowed.
- `ask` runs `remember mcp --read-only` with only `resolve_entity`,
  `facts_context`, `claims_and_sources_context`, `combined_context`, and
  `search_documents` allowed, so recalled passages cannot trigger a write or
  delete tool.

## Prerequisites

- Python 3.12 or later.
- A running self-hosted RememberStack deployment (`REMEMBER_API_URL`, default
  `http://127.0.0.1:8000`; set `REMEMBER_API_KEY` if your deployment requires
  a token).
- An Anthropic API key (`ANTHROPIC_API_KEY`), or an Anthropic-compatible
  endpoint (`ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN`, with
  `ANTHROPIC_API_KEY=""` and optional `--model` or `CLAUDE_MODEL`).

If you previously ran `remember login` to save credentials for another
deployment, set `REMEMBER_CONFIG_DIR` to an empty directory when connecting to
an unauthenticated local Compose deployment so `remember mcp` does not try to
apply that saved key.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Store in one run, recall in a fresh run

```bash
export REMEMBER_API_URL=http://127.0.0.1:8000
python agent.py store \
  --title "Billing migration cutover" \
  --source-ref "billing-cutover" \
  --filename "2026-09-17-billing-decision.md" \
  --source-modified-at "2026-09-17T09:30:00Z" \
  "On 17 September 2026, Dana Rivera decided the billing migration moves from June to October because the new ledger needs audit sign-off."
```

`store` starts one Claude Agent SDK session that calls `mcp__remember__ingest`,
then waits until RememberStack finishes processing the document version.

Now start a fresh read-only agent run to recall the decision with its source:

```bash
python agent.py ask "When does the billing migration go live, and who decided?"
```

## Run the offline test suite

```bash
pytest -c /dev/null --rootdir . -q
```
