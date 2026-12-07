# Split oversized chunks before embedding (D162)

**Status** Accepted. [Analysis and probe evidence](../analysis/split_oversized_chunks_analysis.md).

## 1. Check the complete embedding input

CHUNK and EMBED_CHUNK apply the ceiling only for the hosted E1 passage binding
`qwen/qwen3-embedding-8b` through OpenRouter with `only: ["nebius/bf16"]`,
`allow_fallbacks: false`, `zdr: true` and `data_collection: deny`. The binding also
allows `order: ["nebius/bf16"]` alongside this allowlist because it selects the
same sole endpoint. Self-host and custom bindings use their existing packing,
embedding and failure paths. Match the normalized embedding request URL
`https://openrouter.ai/api/v1/embeddings`. An explicit default HTTPS port or
upper-case hostname resolves to the same endpoint. [Adapter routing](../../src/rememberstack/adapters/openrouter.py#L1005-L1053).

Use the pinned tokenizer to count the normalized body, optional D80 header and separator, and model special tokens.
The largest header plus one nonblank Unicode scalar must fit. The **16,384-token code constant**
changes only with a release and stays outside work and embedding identities. CHUNK keeps fitting
spans and rechecks them after cuts because the final chunk count can change the D80 header mode.
EMBED_CHUNK checks before new carry-forward or dispatch. Keep ordered batching, attestations
and same-chunk replay. [Pinned Qwen tokenizer](https://huggingface.co/Qwen/Qwen3-Embedding-8B/blob/1d8ad4ca9b3dd8059ad90a75d4983776a23d44af/tokenizer.json).

**Request budget (amendment, 2026-11-28).** The hosted endpoint also rejects a whole request above a
total token size with a non-retryable HTTP 429. In a live probe, 64 inputs totalling 49,137 tokens were
accepted and six inputs totalling about 69k tokens were rejected on every attempt. On the hosted binding,
EMBED_CHUNK therefore splits its ordered provider requests so that each holds at most
`embed_batch_size` inputs and at most **32,768 tokens** in total, counted with the same pinned
tokenizer. Batching changes only which inputs share a request, never an input's text, vector or
identity.

**Request budget on every binding (amendment, 2026-12-07).** A self-host deployment that routed the same
model to plain `nebius` was refused with HTTP 429 at about 28k tokens per request while 18,752 passed.
Count-only batches of 64 chunks crossed that line on every attempt. The worker read the refusal as a
dependency outage, so the item backed off and dead-lettered. The 429 carries the host's rate-limit text
and no size field, so the worker keeps its outage path and does not split on it. Instead, EMBED_CHUNK
bounds every provider request, on every binding, by `embed_batch_size` inputs and by
`REMEMBERSTACK_E1_EMBED_REQUEST_TOKENS` tokens in total (default **16,384**), counted with the pinned
tokenizer. The count is exact for the default model and an estimate for others. An input above the budget
is sent on its own. The hosted binding uses the same budget, which is the per-input ceiling, so it
replaces the 32,768-token constant above.
[Measurements](../analysis/split_oversized_chunks_analysis.md#self-host-request-token-cap-2026-12-07).

## 2. Split only failing candidates

For failing base candidates, cut first at nonblank eligibility changes using E0 blocks and
D133 gap labels. Unlabelled gaps are eligible. Keep whitespace labels, attaching leading space
to the first piece and separator whitespace to the preceding piece. For size cuts, prefer block
seams, recorded turn/page/table-row seams, sentence, line, whitespace, then Unicode scalars.
Markdown table rows end at LF, CRLF or CR. Unicode line separators inside a cell
count as cell text. Blockizer `07c` uses the same line endings to map parser tokens to
original character offsets, so a table's last row reaches the embedding input even when
the document ends without a newline. Existing representations use their stored grid.
[Block offsets and storage](e1_chunks_design.md#2-blocks-and-the-blockizer-d57).
In the first legal tier, cut nearest the midpoint, breaking ties earlier. Keep CRLF together
and nonblank text on both sides. Repeat until each piece fits and their exact bytes reassemble.

Assign UUIDv4 IDs, consecutive document ordinals, half-open E0 spans within the same section
and legacy whitespace token counts. Record inclusive intersected block ordinals, using the
preceding block for both fields on gap-only pieces. Clip source maps and converter origins.
Use each cited span's own chunk to decide whether its raw offsets can narrow, including
spans cited through neighbouring passages and reference cards. `linear_source_offsets`
on an E0 map entry means that each Markdown character has the same relative offset in
one exact raw source range. If the map links Markdown `[0, 40)` to raw `[100, 140)`,
a cited split span `[23, 40)` gets raw offsets `[123, 140)`. Other locators keep the
converter's precision.

Section history and resolved document references populate `first_chunk_ids` within the same
deployment, version and representation. For `span_kind = 'whole'`, including legacy rows,
match `chunk.block_start <= section.block_start <= chunk.block_end`. This covers zero-width
whole chunks. For `span_kind = 'split'`, match the first block's character start with
`chunk.char_start <= section.char_start < chunk.char_end`. Order by `(version_id, ordinal, chunk_id)`.

Use existing key builders on the final grid. Hash exact ordered block fragments and gap bytes
with a split discriminator. Selection and Claimify label a nonblank split window by its
exact span when it overlaps blocks only in whitespace or lies entirely in a gap. This
also applies beside block-backed neighbours. Ground kept propositions with exact spans and D80
typed locations. D122 reads the preceding eight Selection producers in final order, counting
empty results for ineligible pieces. [Passage labels](../../src/rememberstack/core/source_passages.py#L109-L180) · [Producer order](../../src/rememberstack/workers/extraction_references.py#L56-L76).

## 3. Version-wide reuse gate

A grid contains the chunks for one representation and chunker version. Any immutable chunk row
with `span_kind = 'split'` excludes its entire `version_id` as donor and receiver, across
all representations and chunker versions. Intact and legacy rows use `whole`. Use a partial
index on `version_id` over split rows. Check the receiver and filter donors before ranking.
For D140, also check the receiver's final grid awaiting insert.

| Reused product | Existing lookup |
|---|---|
| E1 vectors | [`ChunkCatalog.replay_or_copy_embeddings`](../../src/rememberstack/spine/chunk_catalog.py#L357) |
| E2 Selection | [`SelectionCatalog.prior`](../../src/rememberstack/spine/selection_catalog.py#L102-L138) |
| E2 Claimify | [`ClaimCatalog.prior_extracted_chunk`](../../src/rememberstack/spine/claim_catalog.py#L62-L100) |
| D140 dates | [`ChunkCatalog.save_grid`](../../src/rememberstack/spine/chunk_catalog.py#L92) |

CHUNK packs and checks legacy windows outside the lock. In a
`READ COMMITTED` transaction it locks the lineage row in `documents` exclusively.
Statements issued after acquiring the lock replay a saved grid or resolve
D140 dates and insert the complete grid.
The gate takes effect at grid commit, even before the representation becomes current.
E1/E2 reuse writers take a shared lock on that row, recheck both versions in a fresh
`READ COMMITTED` statement and hold the lock through commit. The recheck, vector copy
into `chunk_search` and `chunks` stamp share one transaction. A blocked donor triggers
another eligible lookup, and a blocked receiver runs fresh. Keep artifact reads and provider
calls outside the locks.

Replay committed results and dates by chunk ID under existing identity checks. E1 checks
for a matching vector and stamp after taking the lineage lock. This covers a retry that
committed after an older attempt read for replay, even if a split has since closed reuse.
Before dispatching a fresh Selection or Claimify call, read the target's committed result
again and check its input hash. This covers a retry that commits while a stale attempt
looks for a donor.
Missing results for a split version run fresh under existing skip rules. New chunks in that
version take its `source_modified_at` or `published_at` (`NULL` if undated). Eligible pairs
keep keys, ranking and remapping.

### Text origin across the offset correction

`07c` shares the `07b` seed in the text-origin hash. Both use the same block text
normalization. A fresh seed would make the next dated version repeat Selection and
Claimify for unchanged chunks. The older `07` seed forms a separate origin generation.
Saved-grid replay supports both `07` and `07b` using their original coordinates.

A matching legacy window is exact when every block in the target chunk and in its
immediate previous and next same-section chunks has the same `(char_start, char_end)`
and `block_hash` as the corresponding block in the `07c` parse of that representation's
own `document.md`. These are the chunks whose hashes enter `reuse_identity_hash`.
The comparison allows a separator elsewhere in the document and a U+2028 at EOF
that leaves the spans unchanged.

Every legacy side of a date transfer must have an exact window, including a
saved `07` or `07b` conversion reaching CHUNK for the first time after the
upgrade. CHUNK checks each legacy receiver using the Markdown and sidecar it
already loaded. An inexact receiver uses its own version date even when a
corrected donor matches its identity. An exact receiver with the same identity
can still inherit.

A legacy donor's date must also be established by a row of the same identity
whose `text_origin_at` equals its own version's date (`source_modified_at`, or
`published_at` when absent). A corrected `07c` row establishes that date from
its saved metadata. A legacy row must also pass the window check. A retained
row from a deleted or split version can establish a date. The donor itself
must pass the version-wide reuse gate and belong to a non-deleted version.

The previous release could give a truncated January occurrence's date to exact
February text under `07b`. If February first reaches CHUNK after the cutover,
reject the truncated January donor. If February already inherited January on
the previous release, its window counts as evidence of February's wording and
the January date still needs an exact January occurrence. An exact January
duplicate can establish that date even alongside the truncated occurrence.
Corrected donors follow the normal date and reuse checks.

If an exact February `07b` window inherited its date from a January `07c`
occurrence, unchanged March text can still inherit January after January is
soft-deleted. The retained January row establishes the date, and February's
window supplies the eligible donor.

For a dated job whose pending grid has no split, a read-only query finds the
legacy donor windows worth checking for the identities eligible to inherit.
It skips an identity when an eligible `07c` donor already has the earliest
date. In a tie, prefer `07c` before version number and
ordinal. Release the database connection before reading `document.md` and
`blocks.json`. Group windows by representation and cache the immutable block
comparisons in a bounded in-process cache. Under the exclusive lock, recheck both
versions' split eligibility and donor deletion. The leading legacy donor or the
window that establishes its date may still need checking, for example if the
corrected donor that won preflight was deleted. End the transaction and validate
the newly needed windows outside the lock, then retry the locked step once.
Another deletion during that read can expose a second unchecked legacy fallback.
If the final locked check still needs validation, abort the grid write and
retry CHUNK under the existing worker attempt limit. The next attempt starts
with current donor eligibility.

When an identity loses its legacy donors, use the earliest eligible corrected
donor or the receiving version's own date. Assigning a fresh date can repeat
Selection and Claimify on that occurrence. Subsequent eligible versions can
inherit the date from an exact occurrence. A repair that changes a block's
normalized text changes the applicable origin and Selection keys for the chunk
and its same-section neighbours. Claimify also sees changes in its preceding-eight-chunk
window. Vectors match chunk content and exact rendered embedding text under the
same policy and model. Section summaries match their rendered blocks, child lines
and prompt configuration. If the repair produces a split row, apply the version-wide
gate to vectors, Selection, Claimify and origin inheritance.

Replay uses the date saved with the chunk. A legacy date with only inherited
occurrences is rejected even if the original inexact rows have been removed.

## 4. Rollout

Add `span_kind` and its partial index online. The `07c` release is a deliberate
[D160](packaging_distribution_design.md#61-migration-compatibility) exception
even when hosted chunk splitting is already enabled. Previous-release STRUCTURE,
CHUNK, Selection (`EXTRACT_CLAIMS`), Claimify (`GROUND_CLAIMS`) and
`SectionIndexBackfill` (run by `setup`) rebuild an unrecognized `07c` sidecar
with legacy offsets. The wrong grid can corrupt section and chunk spans and
leave E2 source passages incomplete, for example by dropping the last row of
a table with U+2028 in a cell. Previous-release CONVERT workers can miss a
committed `07c` reading on retry and run the conversion again.

1. Pause ingestion and drain in-flight work and handoffs for all five worker
   stages on the previous release. Keep this release's workers stopped during
   the drain.
2. Pause work claims by retiring every previous-release CONVERT, STRUCTURE,
   CHUNK, Selection and Claimify worker. Finish or stop every previous-release
   `setup` or standalone `SectionIndexBackfill` runner and keep them stopped.
3. Run this release's `setup` and start its workers once the applicable cutover
   steps are complete. Resume work claims and ingestion.

When first enabling hosted chunk splitting, also drain and retire previous-release
EMBED_CHUNK workers and retire previous-release readers serving section history or
resolved document references before split writes begin. Those readers look up the
section's entry chunk in PostgreSQL. Older queries match by block ordinal alone,
which several pieces of a split block can share. Enable split writes and embedding
fit checks together.

If a previous-release worker or backfill runner is found after `07c` work is
queued, pause ingestion and work claims and retire the old process. If the
previous release left the `07c` work untouched, finish the cutover and let the
incoming workers run it. If an old process may have handled `07c` work, restore
the matching pre-cutover PostgreSQL and object-store backups, then repeat the
cutover and resubmit work received after the backup. Normal retries replay
committed outputs with their saved spans and claims. After any `07c`
representation has been written, rolling back to the previous release requires
the same paired restore, including for unsplit grids. In Compose deployments,
stop the upgraded stack, then select the previous release's Compose file and
images for the restore and restart.

Keep the chunker version and work keys. Retries hand off saved grids as-is.
When CONVERT retries or resumes after admission parking across the offset
correction, reuse the committed `07`, `07b` or `07c` representation for the same
document version, route and converter version. Fresh conversions write `07c`.

The online migration connection uses `READ COMMITTED` before Alembic reads the
revision. The column downgrade checks for split rows in a fresh statement after
acquiring the exclusive lock, so it sees split rows committed during the wait.
If any exist, rolling back past that migration requires restoring a backup from
before the first split writes.

## 5. Terminal failure

For the hosted binding, require exactly one integer response index per requested input.
Every vector arrives as a JSON array of numbers and must be finite, nonzero and of
the configured dimension.
`empty_body` is the successful skip. Isolate failures as needed. Local fit failures and
confirmed per-input size rejections dead-letter as `embedding.input_too_large`.
Other explicit input rejections dead-letter as `embedding.input_rejected`. Honor input
codes from OpenRouter or its upstream provider even when the outer status indicates
capacity or the response is an error-only success envelope. A size code in either
layer takes precedence over other input rejections. Record chunk ID, rendered hash
and binding.

Capacity errors, including error-only HTTP 200 envelopes with a request ID, take bounded
adapter retries. An error-only envelope with a validated inner `402` and
`in_flight_budget_exhausted` takes the same bounded credit-reservation retry as an
HTTP 402 and uses `Retry-After` when supplied. Other hosted replies with an error object
or populated non-object error and no vectors or usage use the worker retry budget.
Pass a valid inner HTTP error code to the worker and diagnostics.
A `408` uses the ledger's dependency-outage backoff and
bare `400`, `401`, `403` and `404` envelopes use ordinary bounded worker retries.
When an error envelope reports usage, normal accounting still applies. With no valid
inner code, diagnostics use status 200. A null error follows the normal data and usage
validation. Keep committed batches and the saved grid.
Use existing ledger operations and D159 unarchive.

A keyless D55 ingest is a no-op if its bytes match the highest-numbered version and that
version is non-deleted. Changed bytes, re-ingest after deletion of the latest version, or a
new D140 key create a successor. D159 forget and re-add with `allow_forgotten=true` starts
a fresh lineage. [Version registration](../../src/rememberstack/spine/document_catalog.py#L221-L250) · [D159 re-ingest](archive_and_forget_design.md#36-re-ingest-guard-and-adding-a-document-back).

## 6. Acceptance

Full-v45 pinned plain `nebius`. BEAM 100K/1 used a self-hosted lab stack. Both bypass the hosted
ceiling. [Published LoCoMo profile and revisions](../../benchmarks/locomo/README.md#published-results) · [Frozen bindings](../analysis/split_oversized_chunks_analysis.md).
Replay frozen LoCoMo and BEAM E0 artifacts, bindings, donors, UUIDs and clocks offline.
Clone the checkpoint after additive migration. Clear candidate target E1/E2 work, `chunks`,
`chunk_search`, `selection_results` and Claimify state (target-owned claims, occurrence links,
decisions and completion stamps). Match exact ordered requests, including routing and framing,
to saved replies. Require zero splits and zero live calls. Compare all `chunks` and `chunk_search`
columns and recomputed D122 order and stamps against the frozen baseline. Also compare
`selection_results` payloads (`output`, `cards`, `truncated`), accepted `claims` rows, and the
target `chunk_claims` links and their occurrence `evidence_spans`. Reapply the saved
downstream claim vectors through the P1 writer before the full claim-row comparison.
Record fixture digests and the replay command.

Test exact bytes, deterministic cuts, provenance, gap-only grounding, header growth and
empty Selection without a call. For both section-entry readers, test version and representation
scoping, ordered fitting-grid IDs, and the split piece containing the first block's start.
For `Lead\u2028\n# Terms {#terms}\n`, require both readers to return the heading chunk
ID at `[5, 5)` on a saved `07b` grid and at `[6, 22)` on a freshly ingested `07c` grid.
Verify the hosted routing payload and preserve request and error parity on self-host and
custom bindings.

In a dated unsplit → split → unsplit lineage, put an intact sibling in a different chunker
generation of the middle version. Test all four reuse paths on both sides with that sibling
still current and matching inputs, including same-date E2 matches and empty results. Race
reuse against a split on either side. Reuse that commits first must replay by chunk ID. If the
split commits first, require an eligible donor or fresh work. Interrupt a vector copy between
upsert and stamp and verify rollback of both tables. Count E1 and both E2 calls and check
pending split dates and claim IDs. Retain ordinary-edit D56 and D122 coverage.

Race first writes for one grid. Rehearse above-cap replay, CHUNK retry after insertion and
EMBED_CHUNK backoff. Verify that a CONVERT retry with a committed legacy grid makes no
converter call and that fresh conversions write `07c`. Exercise exact legacy windows
with U+2028 at EOF and a truncated same-section neighbour. Test a saved `07b`
receiver against a truncated legacy donor and a truncated `07b` receiver
against an exact `07c` donor. Keep a date established
by an exact duplicate and reject a date inherited only from a truncated window in
a three-version lineage. Soft-delete a `07c` origin after an exact `07b`
window inherits its date. Verify that a third version keeps the date through
the `07b` donor using only the `07c` row metadata as proof. Verify that a
corrected donor wins a date tie without reading legacy artifacts. Delete that
donor between preflight and the lineage lock and check that the fallback is
validated outside the lock before the grid commits.
Delete a second corrected donor during that validation and verify that CHUNK
reschedules without inserting a grid. The next attempt keeps the verified
legacy dates, paid outputs and claim IDs.
Verify that an unchecked duplicate that ranks below the verified donor leaves
its date usable.
Test typed failures, retries and D55/D140 no-ops and successors, including a deleted latest version.

## Follow-ups (not part of D162)

Extend lossless splitting to other embedding bindings.
