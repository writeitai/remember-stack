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
An inexact matching legacy occurrence invalidates legacy dates for that identity,
including dates that may have passed through a retained tombstoned occurrence.
If the inexact occurrence has been removed, there is no record linking the
date to that window. Existing dates are immutable.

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
statement under the lineage lock checks donor eligibility again and treats
unseen legacy candidates as inexact for the job.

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
also find that committed representation when the approved work resumes.
