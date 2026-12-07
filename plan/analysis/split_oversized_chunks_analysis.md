# Oversized E1 chunks

Two of 40 hosted WriteIt documents reportedly failed at EMBED_CHUNK. One chunk had
71,710 characters and only 3,021 whitespace tokens. A smaller budget still leaves
oversized single blocks. E1 cuts after checking the full D80 input, including the location
header, so E0 block identities stay stable. [Base packing](../../src/rememberstack/core/chunker.py#L173-L240) · [D80 render](../../src/rememberstack/core/embedding_input_policy.py#L188-L234).

On 2026-11-27, the pinned hosted OpenRouter route (`qwen/qwen3-embedding-8b`, only
`nebius/bf16`, fallbacks off, zero data retention) accepted one synthetic 52,000-character
input and reported 19,960 input tokens. Single 60,000- and 72,000-character inputs returned
HTTP 429. The accepted input supports a conservative 16,384-token release constant for this
binding. An ambiguous 429 can indicate throttling, so the failures leave the exact limit
unknown. [Routing payload](../../src/rememberstack/adapters/openrouter.py#L1001-L1046).

Full-v45 pinned plain `nebius` for the same model and its adapter sent no ZDR flag for embeddings.
BEAM 100K/1 used a Compose lab deployment, which the harness reads as an existing deployment.
Both frozen replays use their recorded non-hosted bindings.
[Full-v45 profile](https://github.com/writeitai/remember-stack/blob/13ce4a5224709b3e3cda65c429d5915d47e95e89/benchmarks/locomo/protocol.py#L172-L182) · [Full-v45 adapter](https://github.com/writeitai/remember-stack/blob/13ce4a5224709b3e3cda65c429d5915d47e95e89/src/rememberstack/adapters/openrouter.py#L901-L931) · [BEAM lab](../../design/operations/p2-projection-hang-beam-smoke.md#symptom) · [BEAM reader](../../benchmarks/rs_harness_beam/answer_agent.py#L692-L704).

A split can change the text consumed across chunk boundaries, including gaps omitted by legacy
block hashes. A gate keyed by version covers intact siblings across representations and keeps
legacy keys for eligible pairs. Locking the lineage orders reuse with split grid insertion.
Writing copied vectors and stamps together prevents replay from recovering an interrupted
copy after the gate closes. [Copy and stamp](../../src/rememberstack/workers/e1.py#L569-L572) · [Same-chunk replay](../../src/rememberstack/workers/e1.py#L319-L336).

## Post-merge review

An OpenRouter HTTP 200 envelope with an ID, error code 408 and no data or usage
reached embedding usage validation. The worker immediately dead-lettered the
resulting accounting error. The shared OpenRouter capacity classifier handles
explicit capacity errors within a call. It leaves 408 to the worker. Chat also
has generation-usage recovery by ID. Embeddings validate inline usage, so the
error-only envelope needs to raise a provider call error before that validation.

The blockizer used Python's `splitlines()` to translate token line numbers into
offsets. In the locked markdown-it-py 4.2.0, `rules_core/normalize.py` converts
LF, CRLF and CR to LF, and `rules_block/state_block.py` counts LF. A U+2028 in a
cell moved the old end offset onto an earlier row. The split reassembled that
shortened span exactly. Translating only the parser's line endings leaves all
other text inside its block, including a table's last row without a newline.

A plain generation bump would change every D140 text-origin lookup. The next
distinctly dated version would then use its own date for unchanged text,
changing Selection and Claimify keys. Vectors already require matching chunk
content and rendered embedding text, and section summaries hash their rendered
inputs. Retaining the 07b seed in the 07c text-origin key keeps the existing
content and provenance checks. They see changed block hashes where the fix
changes normalized block text. Absolute offsets can move with edits, so adding
them to the paid keys would also discard reuse for untouched text. Rebuilding an
older sidecar with 07c would use new slices with old section and chunk rows.
Reading it under its stored generation keeps those coordinates consistent.

## Follow-up review

The shared origin seed also lets a truncated legacy slice match genuinely new
text. In January, `We ship tomorrow\u2028if the audit passes.` had a legacy
slice ending at the separator. In February, `We ship  tomorrow` has the same
normalized text, span length and origin labels. A February `07b` occurrence
can inherit January's date despite having an exact span of its own. Rejecting
January alone lets March's `07c` occurrence still anchor “tomorrow” to January.
Rejecting every legacy date for an identity with an inexact window also loses
valid dates. A January edition can have two Shipping sections with matching
legacy identities. One carries the exact wording `We ship  tomorrow` and the
other ends in the truncated conditional. A February edit elsewhere preserves
the first section's Selection key only if the exact January occurrence can
establish that date. Check each date for an exact occurrence stamped with its
own version's date. This accepts the duplicate's January date and rejects the
January date carried by February alone, even if the truncated row was erased.
Existing assignments are immutable.

A saved February `07b` conversion can inherit January from an exact `07c`
occurrence. After January is soft-deleted, February is the only eligible donor
for unchanged March text. Looking for proof only on legacy grids discards the
verified January date and can repeat Selection and Claimify. The retained `07c`
row establishes January from its grid generation and own-version date in
PostgreSQL. The February window still needs its own span and hash comparison
before it can donate that date.

A new seed would discard dates for ordinary documents. Rejecting any legacy
document with a Python-only separator would discard dates even when the spans
agree, as when U+2028 is the last character in the document. Comparing only the
target also misses shifted blocks in same-section neighbours consumed by its
identity. Comparing spans and hashes in that window preserves dates for
unaffected windows and detects inexact matches with otherwise identical keys.

Read each relevant legacy Markdown and block sidecar outside the lineage lock
and cache the block comparisons in a bounded worker-local LRU. A corrected
donor wins date ties, which lets the lookup skip legacy validation altogether
when the corrected donor is at least as early as the best legacy donor.
On a cold cache, a CHUNK job can still read O(K) pairs of artifacts for K legacy
representations whose identities need validation. This can recur on later jobs
if legacy dates sort ahead of the corrected date and the comparison was evicted
or the worker restarted. Persisting compatibility would require durable
per-window metadata and lifecycle handling. Two read-only artifact fetches per
uncached representation keep the schema free of that state. A fresh database
statement under the lineage lock checks donor eligibility again. A corrected
donor can win preflight and be deleted before the lock, exposing a legacy
fallback that preflight skipped. Releasing the lock for one more validation pass
preserves reuse in that race. The final locked check requires completed
validation so repeated changes cannot keep a job in preflight indefinitely.

The schema migration is additive. On the previous release, STRUCTURE, CHUNK,
Selection (`EXTRACT_CLAIMS`), Claimify (`GROUND_CLAIMS`) and the
`SectionIndexBackfill` run by `setup` re-blockize an unrecognized `07c` sidecar
with legacy offsets. In `Lead\u2028\n# Terms {#terms}\n`, the legacy grid places
the Terms heading at the empty span `[5, 5)`. The corrected parse places it at
`[6, 22)`. A worker or backfill can use the wrong offsets even when splitting
is already enabled. Pause ingestion and work claims and retire the outgoing
workers and any outgoing setup or section-index backfill runners before
starting the incoming workers.

Section history and resolved document references read section and chunk rows
from PostgreSQL. Their split-specific change is the entry-chunk lookup. A
pre-split reader matches by block ordinal, which several pieces of a split
block can share. Retire those readers and drain and retire EMBED_CHUNK
workers when first enabling hosted chunk splitting. Start split writes with
the embedding fit checks.

`error: "upstream timeout"` carries the same failure signal as an error
object with no data or usage. `error: null` can accompany a successful
response, so usage validation still applies in that case. The ledger already
uses dependency-outage backoff for provider status 408. Preserving a valid
inner status reaches that path without a separate adapter retry policy.
The same validated status lets an inner `402` with
`in_flight_budget_exhausted` use the adapter's existing bounded credit wait.

The CONVERT work generation stayed the same across the blockizer upgrade.
Re-converting on a retry could pay for OCR again even though the previous
attempt committed the artifacts and only its handoff was interrupted. Matching
the version, route and converter on retry lets E0 replay the original reading
and use its stored coordinates. Admission parking refunds the attempt counter
for a text conversion that has already saved its reading, so the lookup must
also find that committed representation when the approved work resumes. The
previous release's CONVERT lookup matches its own blockizer generation, so a
retry can miss a reading already committed under `07c`. Retire CONVERT with
the sidecar consumers at every `07c` cutover.

## Saved conversions and an interrupted cutover

A saved February `07b` conversion can reach CHUNK for the first time after
the upgrade. Checking dates only for `07c` receivers leaves the January
truncation collision above possible on that path. The reverse also matters:
an exact `07c` donor can match a truncated `07b` receiver. Check every legacy
side of the transfer. CHUNK already holds the receiver's Markdown and sidecar,
so this uses the same block comparison without another object read. Checking
per occurrence keeps an exact window eligible when an inexact window shares
its identity. The saved coordinates and existing paid-work keys still apply.

Two corrected donors can disappear in the same CHUNK attempt. If one goes
away before the first lock and another goes away while the newly needed legacy
window is read, the final locked statement can expose a second exact legacy
fallback. Skipping it records a new date and repeats paid extraction for
unchanged text. More in-handler passes would increase the work an attempt can
hold on to under churn. An ordinary worker retry releases the lock, starts
again with current eligibility, and bounds the total effort through the
existing attempt limit.

Selection and Claimify also load the block grid for their source passages.
An old E2 worker can rebuild a `07c` grid and drop the last row from a table
with U+2028 in a cell even when the chunk is whole. If `07c` work has already
been queued and outgoing processes left it untouched, the new release can
finish it. If those processes may have persisted inconsistent spans or
extraction results, normal replay keeps those results. Restoring the
pre-cutover database and object store together restores both the ledger
and the artifacts needed to run the handoff again. For rollback, the previous
release's Compose file and images must start the restored stack. Restarting
workers from the upgraded checkout can create `07c` representations again.

The frozen BEAM manifest includes the recorded blockizer generation in its
hash. Using the live generation as an admission check prevents replay as soon
as it changes. Using it to reconstruct and stamp the sidecar would also
compare different block grids. Rebuilding with the archived generation keeps
the frozen offsets, manifest hash and requests available for comparison.

## Self-host request token cap (2026-12-07)

A self-host evaluation routed `qwen/qwen3-embedding-8b` through OpenRouter to plain `nebius`,
with fallbacks off. It ran at release v0.22.18 and used count-only E1 batches of 64 chunks. One
`embed_chunk` item for a large document dead-lettered after four attempts, from 23:24Z to 23:49Z
on 2026-12-06, and again on two replays. Each attempt logged the adapter's three
upstream-overload retries (2, 4 and 6 seconds) and then raised
`OpenRouterProviderError: OpenRouter /embeddings returned 429: transient capacity retries exhausted`.
The worker classified this as a dependency outage: one-minute and then twenty-minute backoff,
counted against the attempt limit. A replay at 00:10Z with batch size 16 succeeded.

Probes from the same host and route sent N copies of one synthetic 1,172-token input. Token counts
are the 200 responses' `usage.prompt_tokens`, or the per-input count times N for refusals.

| Inputs | Tokens | Result |
|---:|---:|---|
| 8 | 9,376 | 200 |
| 16 | 18,752 (after 45 s idle, 20 s apart) | 200 |
| 24 | ~28,100 | 429 |
| 32 | ~37,500 | 429 |
| 64 | ~75,000 | 429 |

A single small input returned 200. Every refusal carried Nebius's rate-limit text through
OpenRouter: `HTTP 429: You exceeded your rate limits for Qwen/Qwen3-Embedding-8B. Retry the
request after N sec.` The body has no size or token field, so it cannot be told from ordinary
throttling. The limit moves over time. Earlier that day, the same route accepted six batches of 64
chunks for the same documents, averaging about 29.9k tokens per request. A request near 28k tokens
was refused even after the host was idle, so this behaves like a per-request or per-window token
cap that one oversized request can never fit. Waiting cannot fix it.

The fix bounds every E1 request by tokens as well as by count. The 16,384-token default sits below
the smallest refused size and below the 18,752 tokens that passed at the worst observed time. A
rate-limit 429 keeps the existing outage path: bounded in-call retries, then dependency backoff
under the ordinary attempt limit (orchestration design). It is not split, because nothing in it
identifies the input size as the cause.
