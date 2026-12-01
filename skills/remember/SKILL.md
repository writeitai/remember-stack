---
name: remember
description: Use self-hosted RememberStack to look up decisions, architecture, and source evidence, or to store documents and reconcile uncertain writes. Use when a user asks what was decided, what changed, when something was true, or where a remembered fact came from.
---

# Remember

Use the configured `remember` MCP server. If it is missing, follow [Connect your coding agent](https://remember.dev/docs/start/connect-your-agent) or use the [CLI](https://remember.dev/docs/reference/cli) against the same self-hosted engine. Use the deployment the user selected.

## Look up a decision

1. Call `resolve_entity` for named people, projects, or systems. If several matches could change the answer, ask which one the user meant.
2. Call `facts_context` with the question and any resolved entity IDs. Use `time.mode="current"` for what holds now, `"at"` for a specific instant, `"overlap"` for an interval, or `"history"` for changes and past events.
3. Use `claims_and_sources_context` for exact wording or when facts leave a gap. Use `combined_context` when you need both. For a question that needs structured joins or counts, call `describe_query_space` before `query_sql`.
4. Cite the supporting document and passage. Report contradictions, ambiguity, and missing evidence. `valid_from` and `valid_until` describe when a fact held. `asserted_at` tells you when the source said it. Use the source's date to interpret phrases such as “last week.”

## Store a document

When the user asks you to save a document, call `ingest` with one body. Use `text` and `filename` for a short note, or follow the [MCP ingest reference](https://remember.dev/docs/reference/mcp#ingest) for a file. Keep `source_kind` and `source_ref` stable when updating a named source. Save the `doc_id`, `version_id`, and `content_hash` from the receipt. To confirm that the document is stored, call `search_documents` with its `doc_id` in `doc_ids`. Follow `pipeline.poll_with` to check `pipeline_readiness` until it returns `ready: true` before you query the new content. Report a parked conversion or `dead_letter` stage with the affected version. See the [first workflow](https://remember.dev/docs/start/skills#store-and-find-a-note).

## Recover from a failed request

- Retry reads such as `resolve_entity`, `facts_context`, `search_documents`, and `pipeline_readiness` after a timeout or transient service error. Use bounded backoff for repeated failures. On HTTP `429` or an MCP error with `retry_after`, wait the specified time before retrying a safe operation. For `concurrency_limited`, also let in-flight work finish. See [admission limits](https://remember.dev/docs/reference/http-api#admission-limits).
- After a `5xx`, timeout or lost write reply, report the unknown outcome and inspect current state. Version history shows commits so far. The earlier attempt may still commit, even after a gateway `502` or `504`. For archive or unarchive, read the current archive state. For reference replacements, check the reference generations. An older write can undo an intervening change.
- Ask for explicit user confirmation before calling `forget_document`. Forget permanently erases the document's content.
- Follow the ingest error's `agent_action`. If `allow_forgotten=true` was sent or you cannot establish that the same `doc_id` was retained, ask the user to decide again. If the body was a path, report the path and any version key. The file may have changed, so do not resend it. For a keyless request, leave the key out and let the user decide whether to resend.
- To prepare an inline ingest that may need replay, reserve a unique `version_key` with an explicit source pair before the first send. Keep the original bytes and parameters. Even with this key, report the uncertainty and do not resend automatically. A replay can reapply tags, names and periods and re-resolves tag selectors. It requires stable tag bindings through registration and serialized writes until every earlier attempt can no longer commit. A `version_key_conflict` for that reserved key and original payload identifies the committed version. Read current state separately. See [Retrying ingest](https://remember.dev/docs/reference/http-api/ingest#retrying-ingest).
