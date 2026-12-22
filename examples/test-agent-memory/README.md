# Test and verify citation accuracy in a memory-backed agent

RememberStack is an open-source memory engine for AI agents, and `remember` is
its Python client. When a memory-backed agent guesses an ambiguous person's
identity, invents a citation ID, or answers when memory holds no evidence,
those failures go unnoticed unless your test suite checks for them.

This example runs deterministic `pytest` checks against `remember.Client` using
`httpx.MockTransport` (an `httpx` hook that intercepts HTTP requests in
memory), so you can verify client requests, Pydantic response parsing, and
agent guards in CI without a live server or model key:

- **Entity resolution ambiguity**: stops and asks for clarification when
  `resolve_entity` returns more than one candidate, and supports context-ranked
  resolution (`resolve(..., context_entity_ids=...)`).
- **Character-span citation verification**: verifies cited `[C1]` IDs exist in
  the context and checks `chunk_text[char_start - chunk.char_start : char_end -
  chunk.char_start] == claim.source_span` against `adjacent_chunks`.
- **Abstention on missing evidence**: branches on `NegativeKind.UNKNOWN_ENTITY`,
  `NegativeKind.KNOWN_EMPTY`, and `NegativeKind.BOUNDARY` without calling the
  answer model.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Run the offline regression suite

```bash
pytest -c /dev/null --rootdir . -q
```
