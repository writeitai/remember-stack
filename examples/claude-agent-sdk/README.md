# Claude Agent SDK with RememberStack over MCP

RememberStack is an open-source memory engine for AI agents, and `remember` is
its Python package. By default, each [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/mcp)
run starts with no memory of earlier runs.

This example connects a Python Claude Agent SDK agent directly to
`remember mcp`, the Model Context Protocol (MCP) server included in `remember`,
over standard input and output. One run stores a decision, and a later run
recalls it with its source, without writing custom tool wrappers in Python.

Setting `tools=[]`, `strict_mcp_config=True`, `setting_sources=[]`,
`permission_mode="dontAsk"`, and `allowed_tools=["mcp__remember__*"]` disables
Claude Code's built-in file and shell tools so the agent can call only the
tools from the `remember` MCP server.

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
  --title "Invoice exporter ownership" \
  --source-ref "invoice-exporter-owner" \
  --filename "2026-09-18-invoice-decision.md" \
  --source-modified-at "2026-09-18T10:00:00Z" \
  "On 18 September 2026, Marta Novak took over ownership of the invoice exporter and moved its release from November to December."
```

`store` starts one Claude Agent SDK session that calls `mcp__remember__ingest`,
then waits until RememberStack finishes processing the document version.

Now start a fresh agent run to recall the decision with its source:

```bash
python agent.py ask "Who owns the invoice exporter, and when does it release?"
```

## Run the offline test suite

```bash
pytest -c /dev/null --rootdir . -q
```
