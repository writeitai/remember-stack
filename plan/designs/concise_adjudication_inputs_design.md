# Concise evidence presentation for ordinary adjudication

**Status:** D121, accepted 2026-09-14; binding when merged.
**Amended by D174 (2026-12-08):** `sources[]` (`S1`, `S2`, …) carries bounded
document provenance (`source_kind`, `title`, `location`, `tags`, `authors`);
`PROMPT_RENDERER_VERSION` advances to `concise-handles-3`.
**Analysis:** [lean processing evidence](../analysis/lean_processing_contracts.md);
[source metadata in adjudication](../analysis/source_metadata_in_adjudication.md).
**Related:** [D120 prompt clarity](processing_prompt_clarity_design.md).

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
- `source_kind`: `documents.source_kind` (control chars collapsed, max 64 chars).
- `title`: first non-blank of `(document_metadata.title, documents.title)`,
  trimmed, control chars collapsed, max 200 chars; omitted when absent.
- `location`: first non-blank of (1) `document_metadata.source_path`, (2)
  `documents.source_ref` **only when `documents.source_kind != 'upload'`**
  (one-shot uploads store a SHA-256 content hash in `source_ref`), (3)
  `documents.source_uri`, (4) `document_metadata.file_name`, trimmed, control
  chars collapsed, max 256 chars; omitted when absent.
- `tags`: distinct `tags.name` values attached to `doc_id` via `document_tags`,
  sorted by `(lower(name), name)`, capped at 16 (each max 128 chars); omitted
  when empty.
- `authors`: distinct formatted strings from `document_people`
  (`role = 'author'`) on the resolved version, ordered by `ordinal ASC`,
  formatted as `"{display_name} <{address}>"` when both are non-blank and
  distinct or whichever is present, control chars collapsed, capped at 5 (each
  max 128 chars); omitted when empty.

Version-level fields (`document_metadata`, `document_people`) are resolved from
the newest live version (`version_no DESC, version_id DESC`) among the
snapshot's claims for that `doc_id` (via `chunks.version_id`), falling back to
`documents.current_version_id` when no origin chunk row survives (such as a
D140 carried periodised claim). Resolving via `chunks.version_id` ensures newly
ingested versions carry full provenance while E3 runs before
`documents.current_version_id` advances. `ingest_principals` (`kind` and
`external_ref`) is **never** included: `external_ref` is opaque erasable PII
whose deletion does not run `_CLEAR_APPLICATION_INPUTS`, and machine
credentials are not document authors. Provenance is written once per `S`-handle
rather than repeated on every claim row (`source_said_at` remains per claim).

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

Provide a closed model-facing response schema accepting those handles for every
existing operation, including window witnesses, support moves and contradictions.
Translate it through the exact prepared attempt's mapping into the existing
`FactApplicationDecision` and writer. Unknown handles, wrong kinds, ambiguous
names and unhydrated witness names fail validation; never recover by guessing.
A reply for another attempt is rejected by that attempt's compare-and-swap and
input fingerprint, not by the spelling F1.

The renderer/response-adapter version (`PROMPT_RENDERER_VERSION`,
`concise-handles-3` under D174) is included in the adjudicator generation
and prepared-input fingerprint; no new registry is required. Deterministically
rebuild mappings from frozen inputs, or store them as part of the same prepared
payload if necessary; no independently mutable mapping table or second content
cache. A retry of an attempt preserves mappings. A new attempt cannot consume a
reply for an older attempt, even if both contain a name F1. Existing attempt/CAS
and snapshot checks remain authoritative. Publication stores the validated
translated decision under the existing source-existence checks.

The ordinary no-candidate deterministic path continues using internal objects;
it need not round-trip through model handles. Invalid provider references follow
the existing failed-decision retry behavior with no partial writes.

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
whenever any referenced source document is forgotten. Because `ingest_principals`
is excluded, principal deletion cannot strand erasable PII in
`fact_applications.prepared`.
If diagnostic fixtures retain source text, existing deletion and fixture policies
apply. No new data store, model call, lock spanning inference or scheduler.

## Acceptance evidence

- Round-trip every permitted response reference and reject unknown or wrong-kind
  handles. Stale replies fail the existing attempt/CAS/fingerprint checks.
- Compare semantic field membership before/after projection, including identical
  text in different sources, attributed/withdrawn claims and correction witnesses.
- Exercise support moves, new handles, explicit date clearing, contradictions,
  snapshot changes, source deletion and late provider answers under PostgreSQL.
- Measure complete rendered input plus schema tokens against the full snapshot
  on representative small/large inputs. Label reconstructed fixtures honestly.
- Run D120 assertion-preservation scenarios. Mock outputs prove translation and
  application, not real-model semantic quality.

Roll adjudicator generation/protocol fingerprints where required. Public output
schemas need not change merely because internal prompt handles change. Report
measured reduction without promising a fixed ratio or total conversation price.
The alternative of fewer witnesses loses to correctness; the alternative of
model-generated summaries loses to added cost and possible semantic loss.
