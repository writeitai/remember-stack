# Concise evidence presentation for ordinary adjudication

**Status:** D121, accepted 2026-09-14; binding current state.
**Amended by D174 (2026-12-08):** `sources[]` (`S1`, `S2`, …) carries bounded
document provenance (`source_kind`, `title`, `location`, `tags`, `authors`);
`PROMPT_RENDERER_VERSION` advances to `concise-handles-3`.
**Amended by D175 (2026-12-08):** Fact adjudication runs exclusively on the
Decision API (`SystemOnePort`: `TypeSafeSystemOneClient` + optional
`OpenAIDecisionsClient` backup via `AvailabilityFallbackSystemOne`). The
generative prompt path (`fact-prompt-v1`/`fact-prompt-v2`, `fallback_to_prompt`,
`translator_rejection_note`) is removed; `project_concise_inputs` and
`translate_prompt_decision` remain the state projector and typed translator for
`SystemOnePort`.
**Analysis:** [lean processing evidence](../analysis/lean_processing_contracts.md);
[source metadata in adjudication](../analysis/source_metadata_in_adjudication.md);
[decision-API-only adjudication](../analysis/decision_api_only_adjudication.md).
**Related:** [D120 prompt clarity](processing_prompt_clarity_design.md);
[D126/D175 System One adjudication](jev_adjudication_design.md).

## Decision and boundary

The database prepares a complete validation snapshot so a decision can be checked
after inference. The model needs its semantic evidence, not database bookkeeping.
Derive a deterministic, compact presentation from the same snapshot. Do not use
another model to summarize it. Preserve D118 locking, fingerprinting, compare-and-
swap publication, revalidation, atomic application and source-erasure inventory.

For this projection change, candidate and witness membership are unchanged.
D123 nomination is a separately measured change. Input compaction must not hide
evidence by imposing a smaller token cap and silently dropping rows.

## Model-visible information

Present the incoming assertion; each candidate fact's complete meaning and chosen
world window; original source claims and supporting exact passages; source time
distinct from raw world dates; attribution and testimony currency; bounded
document provenance on each source handle (`S1`, `S2`, …); relevant
support/contradiction links; window-witness links; and original assertions and
their current assignment needed for any permitted support move. Preserve input
limits/truncation disclosures and existing confidence/evidence information that
can affect the decision.

**Source document provenance (D174).** Each entry in `sources[]` represents one
distinct `doc_id` referenced by the snapshot's `claims[]` (first-seen claim
order, `S1`, `S2`, …) and carries the shared compact provenance shape alongside
`handle`:
- **Tombstone exclusion (D159 hide-to-sweep safety):** Only non-tombstoned
  lineages (`documents.deleted_at IS NULL`) populate provenance fields. If a
  `doc_id` in the snapshot is tombstoned (for example, a withdrawn claim on a
  shared fact between D159 hide and sweep), `sources[]` emits the bare
  `{"handle": "S<n>"}` with **no** metadata fields and never falls back to
  `documents.current_version_id`. For a live lineage (`documents.deleted_at IS
  NULL`), lineage-level fields (`source_kind`, and non-empty `tags`) are
  eligible for emission subject to the aggregate provenance budget, while
  version-level fields (`title`, `location`, `authors`) follow the carrier
  consensus rule below (and are omitted when zero attached claims resolve to an
  eligible live carrier).
- `source_kind`: `documents.source_kind` (control chars collapsed, max 64 chars).
- `title`: first non-blank of `(document_metadata.title, documents.title)`,
  trimmed, control chars collapsed, max 200 chars; omitted when absent.
- `location`: first non-blank of (1) `document_metadata.source_path`, (2)
  `documents.source_ref` **only when `documents.source_kind != 'upload'`**
  (one-shot uploads store a SHA-256 content hash in `source_ref`), (3)
  `documents.source_uri`, (4) `document_metadata.file_name`, trimmed, control
  chars collapsed, with **URL sanitization** (if the value carries a
  `<scheme>://` authority **or** a scheme-relative `//<authority>` prefix,
  strip userinfo, query string, and fragment before clipping), max 256 chars;
  omitted when absent.
- `tags`: distinct `tags.name` values attached to `doc_id` via `document_tags`,
  sorted by `(lower(name), name)`, capped at 16 (each max 128 chars); omitted
  when empty.
- `authors`: distinct formatted strings from `document_people`
  (`role = 'author'`) on the resolved carrying version, ordered by
  `ordinal ASC`, formatted as `"{display_name} <{address}>"` when both are
  non-blank and distinct or whichever is present, control chars collapsed,
  capped at 5 (each max 128 chars); omitted when empty.

**Version attribution and multi-version / unresolved-carrier consensus.** For
each claim in the snapshot, its carrying version is its origin chunk's version
(`chunks.version_id`) when that version is live and visible
(`document_versions.deleted_at IS NULL` and ready current representation), else
a deterministically chosen eligible live carrying version from `chunk_claims`
(`document_versions.deleted_at IS NULL`, ready current representation, ordered
by `version_no DESC, version_id DESC LIMIT 1`). For a non-tombstoned lineage
(`documents.deleted_at IS NULL`), lineage-level fields (`source_kind`, and
non-empty `tags`) are eligible for emission subject to the aggregate provenance
budget; version-level fields (`title`, `location`, `authors`) require
**complete carrier consensus** across all claims attached to that `doc_id` in
the snapshot:
- if **any** attached claim lacks an eligible live carrying version (including
  when zero attached claims resolve to one, or when an uncopied claim from an
  independently tombstoned version sits beside a claim carried by a later live
  version), **omit all version-level fields** (`title`, `location`, `authors`)
  on that `S`-handle while keeping lineage-level fields (`source_kind`, `tags`);
- if all attached claims resolve to live carrying versions but their resolved
  values disagree on a version-level field (`title`, `location`, or `authors`),
  omit that conflicting field rather than attributing one version's author or
  path to older claims.
`ingest_principals` (`kind` and `external_ref`) is **never** included: `external_ref` is opaque erasable PII whose deletion does not run
`_CLEAR_APPLICATION_INPUTS`, and machine credentials are not document authors.
Provenance is written once per `S`-handle rather than repeated on every claim
row (`source_said_at` remains per claim).

**Aggregate request provenance budget and post-budget hashing.** Across all
entries of `sources[]`, total serialized provenance string characters are
capped at **8,000 chars** (starting point, versioned under
`PROMPT_RENDERER_VERSION`). Priority order is the incoming assertion's source
handle first (if present), then remaining handles in deterministic order
(`S1`, `S2`, …). When total characters exceed the cap, fields are trimmed
deterministically from lowest-priority entries backward without ever dropping
any `S`-handle, candidate fact, or claim: (1) drop `authors`, (2) trim `tags`
from the end of each list to empty, (3) drop `title`, (4) drop `location`
(and, if needed at extreme source counts, `source_kind`), preserving bare
handles and complete evidence membership. Both `prepare()` and `apply()`
compute `snapshot_hash()` over this **budgeted** provenance projection, so tag
edits leave `input_hash` unchanged whenever the entire final budgeted
provenance projection is unchanged (for example, description-only edits).

This projection adds no context-only or opposite-plane
fact payload: D123 does not produce one, and the prepared snapshot contains only
same-plane candidates. A future context-only payload would need an explicit
writer and adapter contract. Do not add editable flags, a checker, or a mapping
registry here.

Remove deployment IDs, generation strings, membership hashes, repeated structural
keys and database audit timestamps that provide no semantic authority. Do not
remove reporting dates or source identity: distinct sources with identical words
remain distinct testimony. Keep a documented field mapping from the full snapshot
to the presentation, with each omitted field's administrative purpose.

Factor repeated text into a dictionary referenced by source/claim/assertion rows.
Exact text sharing is storage/presentation deduplication, not evidence identity
deduplication. Preserve each occurrence's source attribution, dates and provenance.
Do not paraphrase or discard qualifications. One source passage can support several
assertions without being copied into each row.

## Short references and response translation

Use deterministic attempt-local names such as F1 (fact), C1 (claim), A1 (assertion)
and E1 (entity). Build bijective typed mappings from the prepared snapshot's stable
ordered rows. New-fact handles occupy a separate namespace. Real deployment IDs
and UUIDs remain internal. These references have no cross-attempt meaning.

Provide the typed Decision API question contract (`match`, `stance`,
`window_action` `Choice` questions over `SystemOnePort`,
[System One fact adjudication §3](jev_adjudication_design.md#3-state-construction-and-question-design))
accepting those attempt-local candidate handles (`F1`, `F2`, … and `NEW`). The
deterministic translator maps System One's categorical answers into the
internal `PromptFactDecision` (with streaming single-assertion bounds
`updates = ()`, `support_moves = ()`, `contradict_with = ()`, and grounded
single-claim window derivation from `source_world_*` or single-interval
`source_in_force`), then validates and translates through the exact prepared
attempt's mapping into `FactApplicationDecision` and `apply_fact_decision.py`,
which retains its full canonical writer invariants (including multi-fact
operations if invoked by writer-level or review callers). Unknown handles,
wrong kinds, ambiguous names, and unhydrated witness names fail validation;
never recover by guessing. A reply for another attempt is rejected by that
attempt's compare-and-swap and input fingerprint, not by the spelling F1.

The renderer/response-adapter version (`PROMPT_RENDERER_VERSION`,
`concise-handles-3` under D174) is included in the prepared-input fingerprint
(`snapshot_hash`) together with the System One question identity
(`JEV_ADJUDICATOR_VERSION`, retaining the `:jev:` namespace segment); D174 and
D175 keep durable `adjudicator_version` and `active_flush_version()` unchanged
so applied receipts, reused claims, queued flush work, and pending heads remain
compatible. D174 requires **quiescent worker replacement** during rollout (stop
old fact workers before starting new ones); if old and new workers briefly
overlap on one head, CAS protects committed facts while repeated attempt
replacement (`prepare()` / publish loss retry) can occur until only one worker
version remains. `FactAdjudicator.drain()` caps consecutive hash-driven retries
per head (covering **both** publication losses before `apply()` and `apply()`
hash mismatches) at **3 per delivery**, deferring via `defer_fact_stream`
(preserving attempt identity and retry allowance on ordinary deliveries,
including the final ordinary delivery, up to the work ledger's existing
`smallint` ceiling `max_attempts = 32767`, where
`attempts = max_attempts = 32767` cannot be claimed again — an existing
ledger-wide deferral boundary outside D174). No new registry is
required. Deterministically
rebuild mappings from frozen inputs, or store them as part of the same prepared
payload if necessary; no independently mutable mapping table or second content
cache. A retry of an attempt preserves mappings. A new attempt cannot consume a
reply for an older attempt, even if both contain a name F1. Existing attempt/CAS
and snapshot checks remain authoritative. Publication stores the validated
translated decision under the existing source-existence checks.

The ordinary no-candidate deterministic path continues using internal objects;
it need not round-trip through model handles. Invalid provider references follow
the existing failed-decision retry behavior with no partial writes; because
there is no generative prompt engine, the prompt translator-retry loop
(`translator_rejection_note`) is removed (D175).

## Security, deletion and operational consequences

The compact view — including every document provenance field (`source_kind`,
`title`, `location`, `tags`, `authors`) — is untrusted evidence inside trusted
instructions. It grants no
new database access or operations. Do not expose or log secrets while measuring
inputs. Full prepared inputs and translated decisions remain under existing
forget ownership; the projection must not create an untracked durable copy.
Every `doc_id` in `snapshot["sources"]` has at least one `claim_id` in
`fact_applications.input_claim_ids`, so D159 forget's `_CLEAR_APPLICATION_INPUTS`
automatically clears `prepared`, `decision`, `attempt_id`, and `input_hash`
whenever any referenced source document is forgotten; and during the D159
hide-to-sweep interval, the `deleted_at IS NULL` check prevents hidden sources'
metadata from entering any new attempt. Outbound provenance follows the
deployment's configured System One retention policy (including System One ZDR,
account-level Safety Retention settings, and the opt-in `openai_decisions`
backup when enabled on non-ZDR deployments), URL-valued
locations (`<scheme>://` and scheme-relative `//`) strip
credentials/queries/fragments, and provider error diagnostics, validation
errors, exception chains (`__cause__` **and** `__context__`), logs,
`processing_state.last_error`, and `cost_ledger.model_name` across
`TypeSafeSystemOneClient`, `OpenAIDecisionsClient`, and `FactAdjudicator` are
content-free (status, typed error code/flag, field name/expected constraint,
validated serving model ID, route, and request ID only — never raw response
bodies, transport exception prose, JSON fragments, or rejected provider output
values; in-memory `jev_model_unknown` classification populates a typed
attribute on `ProviderCallError` before redaction, both adapters capture typed
status/error fields inside `except` and raise the sanitized exception
**outside** the `except` block so neither `__cause__` nor `__context__` carries
a raw exception, and both validate `body["model"]` against the
requested/configured route model via `jev_served_as_requested` / strict
`typesafe/jev-*` family grammar or configured `backup_model` before persisting
usage) so an error, invalid HTTP 200 answer, or forged/slug-shaped model field echoing document B's metadata
while processing document A cannot persist B's data outside forget ownership.
Because fact adjudication runs exclusively on `SystemOnePort` (D175) and neither
`TypeSafeSystemOneClient` nor `OpenAIDecisionsClient` calls
`OpenRouterModelProvider`, OpenRouter's opt-in chat debug capture
(`adapters/openrouter.py`) is never invoked on fact adjudication calls.
Because `ingest_principals` is excluded, principal deletion cannot strand
erasable PII in `fact_applications.prepared`.
If diagnostic fixtures retain source text, existing deletion and fixture policies
apply. No new data store, model call, lock spanning inference or scheduler.

## Acceptance evidence

- Round-trip every permitted response reference and reject unknown or wrong-kind
  handles. Stale replies fail the existing attempt/CAS/fingerprint checks.
- Compare semantic field membership before/after projection, including identical
  text in different sources, attributed/withdrawn claims and correction witnesses.
- Exercise writer-level (`apply_fact_decision.py`) support moves alongside
  streaming-adjudication new handles, explicit date clearing, contradictions,
  snapshot changes, source deletion and late provider answers under PostgreSQL,
  including D174 hide-to-sweep tests (a new attempt on a surviving document
  during hide-to-sweep emits bare `{"handle": "S<n>"}` for the hidden source,
  and a late reply to an earlier mixed-source attempt fails revalidation),
  multi-version lineage and unresolved-carrier omission on conflict, URL
  sanitization for both `<scheme>://` and scheme-relative `//` URLs,
  content-free diagnostics on HTTP error bodies, invalid HTTP 200 answers,
  malformed and slug-shaped `response.model` values (such as
  `private-project-42` / `typesafe/private-project-42`), and transport
  exceptions echoing synthetic source markers across `TypeSafeSystemOneClient`,
  `OpenAIDecisionsClient`, and `FactAdjudicator` (asserting zero leakage in
  exception strings, `exc.__cause__` and `exc.__context__` both None or
  sanitized, `processing_state.last_error` through `workers/base.py`, logs,
  and `cost_ledger.model_name`, while preserving `jev_model_unknown` 400/404
  classification),
  per-delivery hash-driven retry cap (3, covering both publish losses and
  `apply()` mismatches, deferring via `defer_fact_stream` even on the final
  ordinary delivery below the ledger's `smallint` ceiling `32767` without
  dead-lettering) under flapping tag writes, overlapping old/new worker rollout
  recovery via `defer_fact_stream` (including on the final ordinary delivery
  below the ledger's `smallint` ceiling `32767`) from repeated attempt
  replacement without corrupting facts or stranding the head, and maximum-size
  plus instruction-like metadata tests under the 8,000-char aggregate budget
  through `SystemOnePort` while preserving complete evidence membership.
- Measure complete rendered input plus schema tokens against the full snapshot
  on representative small/large inputs. Label reconstructed fixtures honestly.
- Run D120 assertion-preservation scenarios. Mock outputs prove translation and
  application, not real-model semantic quality.

Roll adjudicator generation/protocol fingerprints where required. Public output
schemas need not change merely because internal prompt handles change. Report
measured reduction without promising a fixed ratio or total conversation price.
The alternative of fewer witnesses loses to correctness; the alternative of
model-generated summaries loses to added cost and possible semantic loss.
