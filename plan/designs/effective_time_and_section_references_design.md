# Effective time, section keys, and section-level references (D140)

**Status:** binding design. **Decision:** [D140](../../decisions.md#d140-declared-effective-periods-section-keys-and-version-aware-references).
**Analysis:** [version effective time and section references](../analysis/version_effective_time_and_section_references.md).
**Delivery order:** [effective time delivery plan](../plans/effective_time_and_section_references.md).

This design gives the engine six general capabilities:

1. a caller can declare **when each version of a document is in force** (its *effective
   periods*);
2. retrieval can read document text **as of a date**, using the time scope that facts
   already use, and every returned passage, claim and handle addresses the version that was
   selected;
3. **fact reads never present text that is not in force** as their only support (a
   deterministic evidence gate; D118 stays the fact-window authority);
4. a section can carry a **stable key** that identifies it across versions;
5. a new version **reuses the processing of its unchanged chunks** even when its source
   timestamp changed;
6. **cross-references** can run from a section of one version to a section of another
   document, pinned to a named target version or floating to whichever versions are in
   force, and a caller can supply them already resolved.

A running example that has nothing to do with law: *the Travel Policy* of a company.
Edition 1 is in force from 2024-01-01. Edition 2, published on 2025-11-15, is in force from
2026-01-01. Its section 4 `{#per-diem}` changes the daily allowance; section 7
`{#approvals}` says "approvals follow section 3 of the Expense Policy". The Czech statute
book is the corpus that motivated the work (see the analysis §2); it uses exactly the same
mechanisms.

## 1. Concepts

- **Lineage and version** — D55: a lineage (`doc_id`) is the logical document over time; a
  version is one immutable *observation* of its bytes. A keyless ingest is a no-op when
  its bytes match the highest-numbered version and that version is non-deleted. A revert
  (A→B→A) creates a new version that shares the content object.
- **Served version** — `documents.current_version_id`: the newest version whose
  representation has completed processing and that is not deleted
  (`document_catalog.py:642-666`, `lifecycle.py` repoint after deletion). It is *not* the
  newest observed version while a newer one is still processing.
- **Version key** — an optional caller-chosen, immutable identifier of a version, unique
  within its lineage (`edition-2`, a publisher's consolidated-version id). It is the stable
  address used by pinned references (§6.1). It is distinct from `source_version_ref`, which
  stays D55's mutable connector cursor.
- **Effective period** — a half-open interval `[effective_from, effective_until)` during
  which a version's text is *in force* according to its publisher. It is **declared by the
  caller**; the engine never infers it. It is distinct from the other times the engine keeps:

  | Time | Meaning | Where |
  | --- | --- | --- |
  | ingest (system) time | when the engine received the version | `document_versions.ingested_at` |
  | source time | when the source says the snapshot was authored or modified | `source_modified_at` (D55) |
  | text origin time | when the words of a chunk were first written in this lineage | `chunks.text_origin_at` → claim `asserted_at` (§5) |
  | claim validity | the period a sentence says something holds for ("in 2024 …") | `claims.claim_valid_*` (D41) |
  | fact window | the adjudicated period a fact holds | `valid_from`/`valid_until` (D118) |
  | **effective period** | when the publisher says the version's text is the one in force | new (§2) |

  Example: edition 2 of the Travel Policy was *modified* on 2025-11-10, *ingested* on
  2025-11-15, and is *in force* from 2026-01-01.
- **Periodised lineage** — a lineage whose latest effective-time event known at the belief
  instant is `declared` (§2.1, §2.4). The state is set by the first declaration and does not
  revert when declarations are retracted; only an explicit clear records `cleared`. Only
  `snapshot` lineages can be periodised.
- **Section key** — a source-chosen identifier for a section, stable across versions
  (`per-diem`, `approvals`, `par_5`).

## 2. Effective periods

### 2.1 Data model

```sql
-- lineage mode transitions, a ledger like the declarations (§2.4)
CREATE TABLE document_effective_time_events (
  deployment_id   uuid NOT NULL,
  doc_id          uuid NOT NULL,
  event_at        timestamptz NOT NULL DEFAULT now(),
  event           text NOT NULL CHECK (event IN ('declared', 'cleared')),
  PRIMARY KEY (deployment_id, doc_id, event_at),
  FOREIGN KEY (deployment_id, doc_id) REFERENCES documents (deployment_id, doc_id)
);

ALTER TABLE document_versions
  ADD COLUMN version_key text;                              -- immutable once set; §1
CREATE UNIQUE INDEX ux_docversions_version_key
  ON document_versions (deployment_id, doc_id, version_key) WHERE version_key IS NOT NULL;

CREATE TABLE document_effective_periods (
  period_id       uuid PRIMARY KEY,
  deployment_id   uuid NOT NULL,
  doc_id          uuid NOT NULL,
  version_id      uuid NOT NULL,
  effective_from  timestamptz NOT NULL,   -- inclusive
  effective_until timestamptz,            -- exclusive; NULL = until the next declared start (§2.2)
  declared_at     timestamptz NOT NULL DEFAULT now(),
  declared_by     text NOT NULL CHECK (declared_by IN ('ingest', 'period_api')),
  retracted_at    timestamptz,            -- a correction replaced or removed this declaration
  retracted_by_period_id uuid,
  CHECK (effective_until IS NULL OR effective_until > effective_from),
  CHECK (retracted_at IS NULL OR retracted_at >= declared_at),
  -- ownership: the version belongs to this lineage in this deployment
  FOREIGN KEY (deployment_id, doc_id, version_id)
    REFERENCES document_versions (deployment_id, doc_id, version_id)
);
CREATE UNIQUE INDEX ux_effective_periods_live_start
  ON document_effective_periods (deployment_id, doc_id, effective_from) WHERE retracted_at IS NULL;
CREATE INDEX ix_effective_periods_lineage
  ON document_effective_periods (deployment_id, doc_id, effective_from);
```

The composite foreign key uses the existing `UNIQUE (deployment_id, doc_id, version_id)` on
`document_versions`, so a period for lineage A can never name a version of lineage B. There
is no `ON DELETE` action: archive keeps versions and lineages (§9), and periods are removed only
by forget's sweep (D159), which deletes them explicitly.

Rows are a ledger: a correction sets `retracted_at` on the old row and inserts the new one in
the same transaction. The lineage's mode is a second, tiny ledger
(`document_effective_time_events`): the first declaration of an undeclared lineage writes
`declared`, `clear_effective_time` writes `cleared`. A lineage is periodised at belief instant
`b` when its latest event at or before `b` is `declared`. Together the two ledgers reconstruct
exactly what any past reader saw. Every declaration ever made for a live version remains readable, with
the instant it was made and the instant it was retracted; this is what lets a paged read pin
its view of declarations (§3.6). A version may hold **several** live periods (a text that was
withdrawn and later put back into force by declaration rather than re-ingest).

### 2.2 The derived in-force interval

The engine never stores a derived end. Declarations are evaluated **as known at a belief
instant `b`** (by default the request's evaluation instant): a declaration is *known at `b`*
when `declared_at <= b AND (retracted_at IS NULL OR retracted_at > b)`. Among the declarations
of one lineage known at `b` and belonging to non-deleted versions, the **in-force interval** of
a declaration `p` is:

- start = `p.effective_from`;
- end = `p.effective_until` if declared; otherwise the smallest `effective_from` of any other
  such declaration that is greater than `p.effective_from`; otherwise open (`NULL`).

The derivation deliberately **ignores processing status**: whether a version is in force is
the publisher's statement, not a pipeline state. A version that is still converting still ends
its predecessor's interval.

Two access paths compute the same intervals:

- **The current projection** `document_version_scope` holds, for every non-deleted version of
  every live lineage, the intervals *as currently believed*, plus the version's readiness:

  ```sql
  CREATE TABLE document_version_scope (
    deployment_id  uuid NOT NULL,
    doc_id         uuid NOT NULL,
    version_id     uuid NOT NULL,
    in_force       tstzmultirange NOT NULL,  -- periodised: derived intervals; undeclared: served version '{(,)}', others '{}'
    periodised     boolean NOT NULL,
    selectable     boolean NOT NULL,         -- ready with a ready current representation, not deleted
    PRIMARY KEY (deployment_id, version_id),
    FOREIGN KEY (deployment_id, doc_id, version_id) REFERENCES document_versions (deployment_id, doc_id, version_id)
  );
  CREATE INDEX ix_version_scope_in_force ON document_version_scope USING gist (deployment_id, in_force) WHERE selectable;
  ```

  It is rewritten **for one lineage at a time**, in the same transaction as every write that
  can change it: a declaration or retraction, a mode event, a version becoming ready or current,
  a version deletion, or a lineage archive or unarchive. A lineage has a handful of versions, so each rewrite is small.
  It is a projection: dropping and rebuilding it from the ledgers and version rows yields the
  same rows.
- **The belief-pinned function** `memory_v1.effective_intervals(deployment_id, doc_ids uuid[],
  believed_at)` evaluates the ledgers at an earlier belief instant, **for the given lineages
  only** (one window function, `lead(effective_from) OVER (PARTITION BY doc_id ORDER BY
  effective_from)`, over `ix_effective_periods_lineage`). It is used by paged reads whose
  cursor pins a past belief instant (§3.6), always after candidates are known.

The public view `memory_v1.document_effective_periods_live` has period grain: it derives its
rows from the live declaration rows (`effective_intervals` at the current instant), one row per
declaration with its derived end. The projection is used only for version-scope selection.

Consequences a reader should check against the example:

- Declaring edition 2 from 2026-01-01 needs **no write to edition 1**: edition 1's interval
  becomes `[2024-01-01, 2026-01-01)` automatically.
- Versions may be declared in any order (archives are back-filled out of order).
- A **gap** (the policy withdrawn on 2027-06-30 with no successor) is an explicit
  `effective_until` on the last period. A later re-issue declares a new period.
- An explicit end is never overridden by a later start; if a declared end lies after the next
  declared start, the two versions are both in force in the overlap (a transition period).
  Overlap is legal; two live declarations of one lineage with the same start are not (the
  unique index). §3.2 and §6.2 say how readers see the overlap.
- Soft-deleting a version (D135) removes its declarations from evaluation; its neighbours'
  derived ends recompute from the remaining declarations.

### 2.3 Writing periods

- **At ingest.** `POST /ingest` (and SDK `ingest`, MCP `ingest`) gain optional
  `effective_from`, `effective_until` and `version_key` (timezone-aware instants stored in
  UTC). All three require `source_kind`/`source_ref`; periods also require
  `versioning_mode = snapshot`.
  - **One identity rule: a version is its `version_id`; a `version_key` names exactly one
    version and is assigned only when that version is created.** Concretely:
    - A key that is **new** to the lineage always creates a new version, even when the bytes
      equal the latest version's (two publisher editions with identical text are two versions
      sharing one content object; D55's byte no-op applies only to ingests that carry no new
      key).
    - A key that **already names the latest version**, with the same bytes and a non-deleted
      version, is an idempotent retry of that observation (the D55 no-op; the cursor may advance).
    - Any other use of an existing key — different bytes, or a key naming an older version
      (A→B→A) — is rejected with `409 Conflict` naming the version the key belongs to. To put
      an older edition back into force, the caller uses the period API on that version; to
      record a new observation of the same text, the caller sends a new key or none.
    - Without a key, apply the [D55 no-op rule](#1-concepts) to decide whether to create a version.
  - A new version: the declaration is inserted in the version's creating transaction and, if
    the lineage was not periodised, a `declared` event is written.
  - An idempotent ingest records the declaration on the existing version. A period is neither
    snapshot metadata nor extraction input, so this never rewrites anything derived text depends on.
  - A declaration identical to a known one (same version, same start, same end) is a no-op. A
    declaration whose start equals a live declaration of **another** version of the lineage is
    rejected with `409 Conflict` and nothing is written.
- **After ingest.** `PUT /documents/{doc_id}/versions/{version_id}/effective-periods` replaces
  the live declaration set of one version with the given set (each `{effective_from,
  effective_until?}`), retracting removed declarations and inserting new ones atomically; SDK
  `set_effective_periods`. An empty set is allowed: the version then has no in-force interval,
  and the lineage **stays `declared`** (§2.4). The version must belong to the lineage in the
  deployment (checked in the same statement that locks it); it requires `memory:write`.
- **Leaving effective time.** `DELETE /documents/{doc_id}/effective-periods` (SDK
  `clear_effective_time`) retracts every live declaration of the lineage and writes a `cleared`
  event, returning the lineage to served-version semantics for readers believing after that
  instant. It is the
  only way back, so reverting to "the newest version is current" is always an explicit act.
- Periods never trigger document reprocessing: they are not part of any document
  ingestion input — extraction, chunk/claim/fact embedding or structure (§5 keeps them out of
  every key). They do queue a fact window review (§8.2), and a review that moves a window
  shown in an entity profile refreshes that profile's embedding (the accepted owner decision
  in §8.2).

### 2.4 Interaction with versioning modes, currency and the served version

- **Only `snapshot` lineages accept periods.** `living` means "the newest version is the
  standing statement" (D55); a declared period would be a second authority over the same
  question. A request declaring a period on a `living` lineage is rejected (`422`).
- **Periodisation is sticky.** A lineage becomes periodised with its first declaration and
  stays so when declarations are retracted. A `declared` lineage with no interval
  containing the instant contributes nothing to that scope — retracting the last period of a
  withdrawn edition therefore never resurrects it as "current". Only `clear_effective_time`
  returns the lineage to served-version semantics, and it is recorded as an event so a read
  pinned to an earlier belief instant still sees the lineage as periodised.
- **Testimony currency is unchanged.** In `snapshot` mode every version's claims stay current
  testimony (D54); effective periods do not flip currency. Currency answers "should this
  claim count as evidence"; the period answers "was this text in force at T". Evidence counts
  stay per distinct lineage. Which evidence a fact read may *show* is decided by the gate in
  §8, not by currency.
- **The served version keeps its D55/D65 meaning** for every surface that has no time scope
  (lineage listings, the lineage title, P3's lineage path). Time-scoped reads select versions
  through effective intervals (§3).
- **Future-dated versions.** A version whose intervals all start after now is stored,
  processed and readable under `at`/`overlap` scopes at future instants, but invisible to
  `current` until its start passes. Selection is evaluated at read time; no scheduler exists.

## 3. Time-scoped retrieval

### 3.1 One time vocabulary

Every read operation that returns document text, text-derived claims or references gains the
optional `time` argument with the existing modes (`src/remember/models.py` `TemporalScope`,
MCP `_TIME_SCHEMA`): `current` (default), `at`, `overlap`, `history`.

| Surface | Change |
| --- | --- |
| chunk and claim search (HTTP `POST /search/chunks`, `POST /search/claims`; SDK `search_chunks`, `search_claims`) | `SearchRequest.time` |
| `claims_and_sources_context` (MCP, HTTP, SDK) | `time` argument |
| `search_documents` (MCP, HTTP, SDK) | `time` argument (§3.5) |
| `facts_context`, `combined_context`, relation/observation lookups, graph neighbourhood/path | existing `time` also drives the §8 evidence gate |
| `adjacent_chunks` and source-passage hydration | accept a chunk of any non-deleted ready version (§3.3) |
| `document_references`, `section_history` (new, §6.2) | `time` argument |

### 3.2 Which versions a scope selects

Let `b` be the belief instant (§2.2) and `now` the evaluation instant. For a **periodised
lineage**, a version is selected when one of its in-force intervals `[s, e)` known at `b`
satisfies (NULL `e` = open):

| Mode | Condition |
| --- | --- |
| `current` | `s <= now AND (e IS NULL OR e > now)` |
| `at T` | `s <= T AND (e IS NULL OR e > T)` |
| `overlap [a, b']` | `s <= b' AND (e IS NULL OR e > a)` |
| `history` | `s <= now` |

These are exactly the predicates `facts_context` applies to fact windows
(`query_engine.py` `_FACTS_CONTEXT_TIME_PREDICATE`), so the same words mean the same thing on
facts and on text.

Selection additionally requires the version to be non-deleted and `ready` with a ready current
representation. While the version in force at an instant is still processing, its lineage
contributes nothing to that scope — it never serves the text that version replaced.

For an **undeclared** lineage, every mode selects the served version — today's behaviour,
byte for byte. Existing corpora therefore see no change.

Under `current`, a withdrawn edition and an edition not yet in force contribute nothing.
Where two versions of one lineage are both in force (overlapping declarations), both are
selected and results identify each; readers are never given one silently.

The rule exists once, as `memory_v1.versions_in_scope(deployment_id, mode, at, range_start,
range_end, evaluated_at, believed_at DEFAULT NULL, doc_ids DEFAULT NULL)` → `(doc_id, version_id, representation_id,
effective_from, effective_until)`, allowlisted in the open query space. With `believed_at`
omitted it reads the `document_version_scope` projection (current belief) and may be called for
the whole deployment. With `believed_at` it evaluates the ledgers (§2.2) and **requires a
`doc_ids` argument** naming the lineages to evaluate; it never enumerates the deployment at a
past belief, because the projection only knows current belief.

**Query plan (the scale contract).** Scoping is a **predicate of the ranked search's
eligibility check** — the confirmation step of D142's nominate–confirm–continue loop, which
runs before the `k` cut and continues until `k` eligible rows are found or a disclosed stop — never a
pre-computed list of versions and never a filter on finished top-k:

- Chunk and claim search already join each candidate to its version in that eligibility
  check (the D94 rule used by the `documents` filter; executed per D142). The scope adds one probe per
  candidate: `EXISTS (SELECT 1 FROM document_version_scope s WHERE s.deployment_id = … AND
  s.version_id = candidate.version_id AND s.selectable AND s.in_force && :window)` via the
  primary key. Undeclared lineages have their served version in the projection with an
  unbounded range, so one predicate covers every lineage and ranked results are never dropped
  by a later filter.
- Filter-only listings (paged `search_documents`) never enumerate candidates through the scope.
  They walk D134's existing belief-independent lineage order (§3.6) and evaluate the scope for
  each batch of candidate lineages at the pinned belief instant — through the projection when
  the belief instant is still current (no declaration or mode event of those lineages since),
  otherwise through `effective_intervals` for that batch.

Verification target (a starting point, measured in the implementation commits): on a
synthetic corpus of 1 million lineages, 5 million versions and 50 million chunks, scoped
`search_chunks` and `claims_and_sources_context` stay within 1.2× the p95 latency of the same
unscoped query, and a projection rewrite for a lineage with 1,000 versions commits in under
100 ms.

### 3.3 Reading and addressing the selected version

Selection is scoped; addressing is exact. Every scoped result names the version it came from,
and every handle it carries opens that version:

- **Chunks and passages** carry `doc_id`, `version_id`, `representation_id` and their spans in
  that representation. `adjacent_chunks` and passage hydration accept a chunk of any
  non-deleted ready version whose representation is that version's current representation (the
  D65 rule), and never mix versions. `memory_v1.chunks_live` keeps its meaning (served-version
  chunks); the new `memory_v1.chunks_all_versions_live` exposes the current-representation
  chunks of every non-deleted ready version for scoped reads.
- **Source handles** use `source_open(version_id, representation_id)` (D115 already takes a
  version). Under D155 a **P3 path** is the movable, applied corpus folder for
  that selected version/representation. Return it only if the selection is served
  **and** its nullable publication marker matches the computed current export
  digest (including the desired path); otherwise
  `p3_path = null`. `served_version` describes authority currency independently of
  publication. This applies equally to periodised and undeclared lineages; no
  unconditional `documents/<doc_id>` path survives. Persist `doc_id` and exact
  source handles, resolving the folder again after moves. An agent must never be
  directed to another edition than the one it was shown.

### 3.4 Claims under a time scope

D56 attaches one immutable claim to every version-chunk that carried it (`chunk_claims`
occurrences, each with its own `evidence_spans` and locators). Under a scope:

- A claim is selected for a periodised lineage when it has an occurrence in a selected
  version. For undeclared lineages today's currency filter applies unchanged.
- **The returned evidence is the occurrence in the selected version**, not the claim's origin:
  its `chunk_id`, `version_id`, `representation_id`, its per-occurrence `evidence_spans` and
  locators. If several selected versions carry the claim (history, overlap, or overlapping
  declarations), the claim is returned once with one occurrence per selected version, ordered
  by effective start. `effective` (§3.7) describes those occurrences.
- The claim's immutable fields (`claim_text`, `asserted_at`, claim validity) are unchanged.
  An occurrence is always readable even when the claim's origin version was later deleted,
  because hydration never goes through the origin.

This refines D134 §4's "the returned evidence is the claim's origin" for scoped reads of
periodised lineages; unscoped reads and undeclared lineages keep the origin rule.

### 3.5 `search_documents`

`search_documents` keeps D134's **lineage grain**: one result per lineage, judged and
described by one *representative* version, paged by lineage exactly as today. For periodised
lineages the `time` scope defines the candidate versions and `versions` says which of them
may match:

| `versions` | `current`, `at T` (usually one candidate; two when declarations overlap) | `overlap`, `history` (several candidates) |
| --- | --- | --- |
| `current` (default) | only the **latest-starting** candidate is judged; it is the representative | same: only the latest-starting candidate in the window is judged |
| `all` | any candidate may match; the representative is the latest-starting **matching** candidate | same |

"Latest-starting" orders by the start of the version's interval inside the window, then
`version_no`. Every result lists `matching_editions`: each candidate version that matched,
with its version id, `version_key`, intervals and `source_open` handle, so an agent can open
any matching edition without a second call. Undeclared lineages keep D134's meaning of both
settings. There is no option that ignores the scope for periodised lineages: an audit over
all editions uses `time: history` with `versions: all`, and future editions use `overlap` with
a future range.
- Filter-only paging pins the first call's `as_of` instant (D134) **and** uses it as the belief
  instant `b` for declarations, so a period correction made between pages cannot move a row
  across pages.
- Each result from a periodised lineage carries its `effective` intervals and the §3.3 handles.

### 3.6 Paging and belief instant

Every scoped operation that pages records `evaluated_at` and `believed_at` in its cursor and
reuses them for later pages. Ranked single-page searches evaluate both at the request instant.
Browse cursors also bind the deployment identity and all membership filters;
changing project or filters is a cursor error. Page size is not part of the scope.

**The first page's belief instant must be commit-visible.** Ledger rows are stamped while
their writer holds the lineage lock, before it commits. Pinning a plain `now()` would let a
declaration stamped just before the instant, but committed after the first page ran, appear
only from the second page on. So every effective-time write holds a deployment-level guard
(a shared advisory lock) from its stamp to its commit, and the first page takes that guard
exclusively on its own connection, reads the database clock, releases it and only then starts
its snapshot. The returned instant is a watermark: every row stamped at or before it is
committed and visible, and every later write stamps after it. Reads with no pinned belief use
every committed declaration, exactly what the selection projection holds.
Both relation and observation browse lookups acquire this same watermark before
opening their first page's repeatable-read snapshot; `now()` alone is insufficient.

The rule that keeps pages consistent is simple: **the page order never depends on belief;
scope is evaluated at the pinned belief instant for the candidates of each page.** Candidates
come from an order built only on immutable values, so a correction or clear made between pages
cannot remove a candidate from the walk:

- filter-only `search_documents` walks lineages by D134's order — the ingest time of the
  lineage's newest version ingested at or before the cursor's `as_of`, then `doc_id` (ingest
  times are immutable) — takes candidates in batches, evaluates scope and filters at the pinned
  belief instant, and fills the page. A page may scan several batches; the scan is capped (10 ×
  `limit` candidates as a starting point) and returns a cursor with a short page rather than
  exceeding the cap. This walk is the shipped execution: for a filter whose matches are rare,
  the cap bounds one request but the pages needed to reach the matches grow with the
  deployment. Under [D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment) a supported filter reaches its matches through an access path that
  finds them directly; the pinned belief instant, the immutable candidate order and the cursor
  semantics stay binding;
- `document_references` walks reference rows by the index order of §6.2 and `section_history`
  walks one lineage's versions, both immutable orders.
At a reference scan cap, check one candidate in each remaining direction before
returning a cursor. If none remains, `next_cursor` is null even when the last
batch exactly filled the cap; an empty or short page may otherwise continue.

### 3.7 Results carry their period and pending lineages

- Every chunk, passage, claim occurrence and document result from a periodised lineage
  includes `effective: [{from, until, until_declared}]` for its version.
- Scoped responses report lineages whose in-force version for the scope is not ready in a new
  envelope field `Freshness.scope_pending`: `{doc_ids: [...] (at most 50), count, complete}`, so an agent
  can tell "nothing is in force" from "the in-force text is still processing". A lineage is
  reported when the request touched it: it was named by a document filter, it is in the
  answer, or its readable text would have made one of the request's own nominations. For the
  last case, and only when some lineage has an in-force version that is not ready (a partial
  index finds them), each nomination the request ran — same grain (chunk or claim), channel
  (semantic, reusing the query embedding, or BM25) and k — is run once more over just those
  lineages' readable editions; a lineage counts when it scores at least the nomination's k-th
  score (any score when it returned fewer than k) and, for BM25, matches a term. An
  entity-filtered context nominates coverage-first (the number of requested entities an item
  mentions, across all versions, then relevance), so there the probe replays that same
  nomination at the same k with its candidate set widened to the pending lineages' readable
  editions, and a lineage counts when one of its items makes that top k. These probe hits
  only name lineages and never enter the answer.
  The probe runs in the request's ranked-read context (D142); `complete` is false when any
  replayed nomination stopped on a work, deadline or ANN-scan bound instead of filling `k`
  or exhausting its stream, and `count` is then a lower bound.

## 4. Section keys

### 4.1 Source syntax

A heading may end with an attribute block in the Pandoc/kramdown convention:

```markdown
## 4. Per-diem allowance {#per-diem}
### § 5 Scope {#par_5 .provision}
```

The D79 heading parser recognizes a **trailing** `{…}` block on ATX and setext headings, takes
its `#identifier` as the section key and strips the whole block from the stored title (classes
and key=value pairs are ignored). Key syntax: 1–200 characters from `[A-Za-z0-9_.:/-]`;
anything else leaves the heading untouched. Converters that see heading ids in HTML
(`<h2 id="per-diem">`) emit the same attribute. Keys are never produced by a model;
model-anchored fallback sections have no key.

### 4.2 Storage and uniqueness

`document_sections` gains:

- `section_key text` — `NULL` when the heading has none;
- `own_content_hash text` — hash of the section's own ordered block hashes (children
  excluded);
- `subtree_content_hash text` — hash of the ordered block hashes of the section's whole span,
  children included (the parser's section span already includes its children,
  `structure_skeleton.py:111-118`).

Both hashes are deterministic from the D57 block grid. A version can hold several structure
generations (D65 representations, D79 structure generations; sections are unique per
`(structure_generation_id, node_path)` on `main`, migration `p1_04_0019`), so a key is unique
**within a structure generation**: `UNIQUE (structure_generation_id, section_key)` where not
null. A duplicate key in one generation keeps the first occurrence and records a structure
warning; the later headings get no key. Every read that resolves a key — section history,
reference endpoints, first chunk ids — looks it up only in the version's current
representation's current structure generation. Section history and resolved references use
the first block's ordinal for whole chunks and its character start for split pieces when
populating `first_chunk_ids`. [D162 section-entry rule](split_oversized_chunks_design.md#2-split-only-failing-candidates).

The hash columns are nullable at the schema level. Sections created before D140 are backfilled
by a maintenance job that recomputes, from each representation's stored `blocks.json` and the
section's block range (no model, no reprocessing): both hashes, **and the section key** — the
key is a pure function of the stored heading block text, so parsing it again is deterministic.
The backfill reads each grid in its recorded blockizer generation, so the hashes match
the section offsets already stored for that representation.
The backfill updates only `section_key` and the hashes; stored titles, spans and derived
records are untouched. A section whose hashes are still `NULL` has not been indexed yet:
readers treat it as unknown (`changed = null`, and `section_history` reports `not_indexed`, not
`absent`, for such a version).

### 4.3 Using keys

- **Section history** (§6.2) lists a key across versions, ordered by effective start
  (periodised lineages) or by `version_no` (undeclared lineages), with `changed` computed from
  the subtree hash and `own_changed` from the own-block hash, and explicit **absence rows**
  where a selected version lacks the key.
- **Reference endpoints** (§6.1) name sections by key.
- Parsing attribute blocks is a new parser generation (`SKELETON_PARSER_VERSION`). Because
  `structurer_version` is part of the D56 extraction key, the first new version of each
  existing lineage after deployment misses reuse once (a one-time extraction-basis rollover,
  D56/D65). Existing versions are not re-structured; the backfill (§4.2) gives their sections
  keys and hashes.

## 5. Reuse across versions: text origin time

D56 keys extraction reuse on stable inputs. Before D140, the key included the
version's `source_modified_at` and `published_at`. A new modification time changed
the extraction key even for unchanged text. D140 lets a chunk retain the date of
the occurrence whose text it carries forward.

**One per-chunk date.** Each chunk gets `text_origin_at`, and it replaces the version date in
all three places: the reuse key (replacing *both* `source_modified_at` and `published_at`
header facts), the E2 header, and the `asserted_at` of claims freshly extracted from the chunk.
The version's own date remains on the version for everything else.

**Reuse identity.** Each chunk also stores `reuse_identity_hash` — the date-free identity:
own block hashes, neighbour block hashes, the header facts other than dates (title, file name,
source kind, language, the extraction-eligibility policy marker), the blockizer reuse
generation (`07c` shares the `07b` value under [D162](split_oversized_chunks_design.md#3-version-wide-reuse-gate)),
`structurer_version`, `extractor_version`, and canonical converter-origin hashes
of the target and consumed same-section neighbors. Coordinates are relative to
each window; absolute document offsets are excluded. Indexed on `(deployment_id, doc_id,
reuse_identity_hash)`.

**Rule, at chunk creation.** When E1 creates the chunks of a new version of lineage `L`:

1. compute `reuse_identity_hash`;
2. let `d` be the new version's own date, `source_modified_at or published_at` (the value E2
   uses today). A chunk of `L` is an **eligible match** when it has the same
   `reuse_identity_hash`, belongs to a version that is non-deleted at this moment, and has a
   known `text_origin_at` that is **not later than `d`**. Both versions must also pass the
   [D162 reuse gate](split_oversized_chunks_design.md#3-version-wide-reuse-gate).
   Every [legacy window](split_oversized_chunks_design.md#text-origin-across-the-offset-correction)
   involved in a transfer must be exact. The target block run and its immediate
   same-section neighbour runs must have the same spans and hashes in the saved
   grid and the corrected parse of that representation. This applies to saved
   legacy conversions reaching CHUNK for the first time.
   A legacy donor's date also requires a row of the same identity whose stored
   `text_origin_at` equals its own version date, on a corrected grid or a legacy
   grid with an exact window. This evidence can come from a retained row of a
   deleted or split version. The donor itself must satisfy the eligibility
   rules above.
   If `d` is unknown there is no eligible match;
3. with eligible matches, the new chunk's `text_origin_at` is the smallest of their
   `text_origin_at` (ties prefer `07c`, then `version_no` and `ordinal`). Otherwise `text_origin_at = d`
   (possibly `NULL`, today's "date unknown"). If the leading legacy match still
   needs validation after the final locked check, retry CHUNK before recording
   a date. E2 applies its own reuse lookups.

`text_origin_at` is **recorded once and immutable**, like the `asserted_at` it feeds. It is
extraction input: replay (D7) uses the recorded value and never recomputes it. Deleting the
origin version later leaves it intact on descendant chunks and on reused claims. Chunks
created after a deletion can inherit the date through an eligible donor (step 2). Reuse
draws its testimony from non-deleted versions (D55's refinement).

A toolchain change that changes the reuse identity starts a new origin date.
[D162](split_oversized_chunks_design.md#text-origin-across-the-offset-correction)
keeps the `07b` seed in the `07c` identity so exact `07b` windows can preserve
their dates. The `07` seed defines a separate origin generation. Saved-grid replay
still uses the recorded `07` or `07b` coordinates and the original date assignment.
A legacy date has no proof if the only retained rows inherited it.

**Why this is correct.** An inherited date can preserve a Selection key and keep relative expressions anchored to a date no
later than the version's own — the date of the earliest known version, among those not dated
after it, that carried the text. That is a conservative estimate of when the words were
written, not proof of it. The "not later than" condition makes back-filling safe: when a 2026
edition is ingested first and an identical 2024 edition later, the 2024 chunks have no
eligible match (2026 > 2024), take 2024, and are extracted afresh; the 2026 edition's claims
keep the 2026 date they were stamped with (claims are immutable; nothing is re-dated after the
fact). A changed
chunk, or one whose neighbours changed, matches nothing and takes the new version's date —
today's behaviour. Effective periods are never part of any key.

This refines D55's rule that claims' `asserted_at` comes from the version's source time: a
freshly extracted claim's `asserted_at` is its chunk's `text_origin_at`, which is the version's
own date for new text and never later than it.

## 6. Cross-references

### 6.1 Data model

`document_crossrefs` (D36) is extended in place. A row is **one reference made by one source
version**:

```sql
CREATE TYPE crossref_kind    AS ENUM
  ('cites', 'links_to', 'attaches', 'replies_to', 'refers_to', 'amends', 'implements');
CREATE TYPE crossref_binding AS ENUM ('floating', 'pinned');
CREATE TYPE crossref_origin  AS ENUM ('extracted', 'supplied');

CREATE TABLE document_reference_generations (
  generation_id    uuid PRIMARY KEY,
  deployment_id    uuid NOT NULL,
  doc_id           uuid NOT NULL,
  version_id       uuid NOT NULL,
  origin           crossref_origin NOT NULL,
  representation_id uuid,                  -- extracted: the representation the rows' spans index
  crossref_version text,                   -- extracted: the crossreferencer generation
  input_hash       text NOT NULL,          -- supplied: sha256 of the canonical NDJSON body; extracted: hash(representation_id, crossref_version)
  request_seq      bigint,                 -- supplied: per-version order of PUTs (latest intent wins, §6.3)
  artifact_uri     text,                   -- supplied: …/<doc_id>/<content_hash>/references/<input_hash>.ndjson (content-addressed, shared by generations with the same body)
  item_count       integer,
  status           text NOT NULL CHECK (status IN ('pending', 'active', 'rejected', 'superseded')),
  errors           jsonb,                  -- rejected: [{item, field, reason}], bounded
  created_at       timestamptz NOT NULL DEFAULT now(),
  activated_at     timestamptz,
  CHECK ((origin = 'extracted') = (representation_id IS NOT NULL AND crossref_version IS NOT NULL)),
  CHECK ((origin = 'supplied') = (artifact_uri IS NOT NULL)),
  CHECK ((origin = 'supplied') = (request_seq IS NOT NULL)),
  UNIQUE (deployment_id, version_id, generation_id),         -- composite-FK target
  UNIQUE (deployment_id, version_id, origin, request_seq),
  FOREIGN KEY (deployment_id, doc_id, version_id)
    REFERENCES document_versions (deployment_id, doc_id, version_id)
);
-- at most one active generation per source version and origin
CREATE UNIQUE INDEX ux_reference_generations_active
  ON document_reference_generations (deployment_id, version_id, origin) WHERE status = 'active';

CREATE TABLE document_crossrefs (
  crossref_id        uuid PRIMARY KEY,
  deployment_id      uuid NOT NULL,
  from_doc_id        uuid NOT NULL,
  from_version_id    uuid NOT NULL,
  generation_id      uuid NOT NULL,        -- the generation that wrote the row; visible only while it is active
  from_section_key   text,                 -- source section, when known
  from_representation_id uuid,             -- extracted rows: the representation the span indexes
  from_char_start    integer,              -- extracted rows: span in that representation
  from_char_end      integer,
  kind               crossref_kind NOT NULL,
  origin             crossref_origin NOT NULL,
  source_label       text,                 -- caller's own type code, opaque, returned verbatim
  -- target as named by the source (source content; §6.5 governs exposure):
  to_source_kind     text,
  to_source_ref      text,
  to_version_key     text,                 -- pinned: the target's immutable version key (§1)
  to_section_key     text,                 -- NULL = whole document
  binding            crossref_binding NOT NULL DEFAULT 'floating',
  change_effective_from timestamptz,       -- kind = amends with a known date
  change_date_known  boolean,              -- kind = amends: false = the source states no date
  -- resolution:
  to_doc_id          uuid,                 -- resolved target lineage; NULL = not (yet) matched
  resolved           boolean NOT NULL DEFAULT false,
  raw_citation       text,                 -- extracted rows: the citation text as found
  context            text,                 -- bounded surrounding text
  created_at         timestamptz NOT NULL DEFAULT now(),
  CHECK (binding = 'floating' OR to_version_key IS NOT NULL),
  CHECK ((kind = 'amends') = (change_date_known IS NOT NULL)),
  CHECK (kind = 'amends' OR change_effective_from IS NULL),
  CHECK (change_date_known IS NOT TRUE OR change_effective_from IS NOT NULL),
  CHECK (change_date_known IS NOT FALSE OR change_effective_from IS NULL),
  CHECK (from_char_start IS NULL OR from_representation_id IS NOT NULL),
  FOREIGN KEY (deployment_id, from_doc_id, from_version_id)
    REFERENCES document_versions (deployment_id, doc_id, version_id),
  FOREIGN KEY (deployment_id, from_version_id, generation_id)
    REFERENCES document_reference_generations (deployment_id, version_id, generation_id),
  FOREIGN KEY (deployment_id, to_doc_id) REFERENCES documents (deployment_id, doc_id)
);
CREATE INDEX ix_crossrefs_from     ON document_crossrefs (deployment_id, from_version_id, generation_id, from_section_key, crossref_id);
CREATE INDEX ix_crossrefs_incoming ON document_crossrefs (deployment_id, to_doc_id, to_section_key, from_doc_id, from_version_id, crossref_id)
  WHERE to_doc_id IS NOT NULL;
CREATE INDEX ix_crossrefs_pending  ON document_crossrefs (deployment_id, to_source_kind, to_source_ref) WHERE to_doc_id IS NULL;
```

The composite foreign keys make it impossible for a row to name a version of another lineage
or a generation of another version. There are no cascading delete actions (§9).

**One identity rule for reference rows.** Every row belongs to a *generation*: one production of
references for one source `version_id` and one origin. A reader sees a row only while its
generation is `active`, and each `(version, origin)` has at most one active generation, which a
new generation replaces atomically. Supplied and extracted references use the same rule; they
differ only in what starts a generation (§6.3, §6.4). Versions are never identified by content:
an A→B→A version has its own `version_id` and therefore its own generations, even though its
bytes and artifacts are shared with the first A.

**Kinds** (each general; the analysis §4.4 gives the reasoning):

| Kind | Meaning | Examples |
| --- | --- | --- |
| `cites` | bibliographic citation from a reference list | a paper's DOI in its bibliography |
| `links_to` | a hyperlink found in the text | a URL in a wiki page |
| `attaches` | container membership | an e-mail attachment |
| `replies_to` | conversation threading | `In-Reply-To` |
| `refers_to` | an in-text pointer to another passage or document | "see section 4.2", `page#anchor`, "as defined in § 3" |
| `amends` | the source changes the target's text or force | contract amendment 2 changes clause 7 from 1 July; RFC "Updates: 7231"; an amending act |
| `implements` | the source elaborates or executes the target | an implementing regulation; a procedure implementing a policy; a profile of a standard |

An `amends` row always says whether its date is known: `change_date_known = true` with
`change_effective_from`, or `false` when the source states none (an erratum without a date).
Readers never present an unknown date as a timeline point.

**Binding.** A `floating` reference points at whichever target versions are in force when the
reference is read (§6.2). A `pinned` reference names one target version by its immutable
`version_key`; the mutable `source_version_ref` cursor is never used as an address. A pinned
reference to a target version that has no key cannot be expressed; callers who need pinning
assign version keys at ingest.

### 6.2 Reading references

Two operations, on HTTP, SDK and the MCP catalogue (D136 parity). Both read the private tables
through a fixed, authorization-checked operation query (`memory:read`), not through the open
query space.

**`document_references`** — input: either `chunk_id`, or `doc_id` with an optional
`section_key`; `direction` (`outgoing` | `incoming` | `both`, default `both`); optional `kinds`;
`time`; `limit` (default 50, max 200); `cursor`. Responses use `next_cursor`.

*Source side.* With `chunk_id`, the source version is the chunk's version (a chunk id pins its
version) and the source section is the chunk's section; with `doc_id`, the source versions are
those `time` selects. Outgoing rows are references made by those versions from the section and
its descendants (descendant keys are resolved inside the version; at most 1,000 descendant keys
per call as a starting point, beyond which the call returns a `too_broad` negative asking for a
narrower section).

*Time window.* Each source version contributes its **source window**: its in-force intervals
(undeclared lineages: unbounded) intersected with the query window — the instant for
`current`/`at`, `[from, to]` for `overlap`, `(-∞, now]` for `history`. With
`chunk_id` and no `time`, the query window is `(-∞, now]` intersected with the chunk version's
intervals, i.e. "what did this passage point to while it was in force"; for an undeclared
lineage it is the instant `now`.

*Target resolution — a temporal join.* For each reference and each source window `W`:

- **floating, periodised target:** one result row per target version whose in-force interval
  intersects `W`, with `applies_during = interval ∩ W`. Several rows appear when the target was
  amended inside `W` or when target declarations overlap; rows whose `applies_during` overlap
  each other are marked `concurrent = true`. A point query (`current`, `at`) that finds two
  target versions in force returns both, marked concurrent — never one chosen silently.
- **floating, undeclared target:** one row for the served version, `applies_during = W`.
- **pinned:** one row for the version with the named `version_key`, `applies_during = W`, and
  the target version's own intervals shown beside it (a pinned target need not be in force).

A target version is **readable** when it is non-deleted and ready with a ready current
representation — the same `selectable` condition as §3.2. Resolution always picks target
versions by force (or by pinned key) first and checks readability second, and never falls back
to another version when the chosen one is not readable.

Each result row returns: kind, `source_label`, `binding`, context, the source (doc, version,
section key and title, source window), the target (doc, version, representation, section key,
section title, first chunk ids, `applies_during`, `concurrent`) or a **status**:

| Status | Meaning |
| --- | --- |
| `resolved` | target version is readable and (if named) the section is in it |
| `target_processing` | the target version in force (or pinned) exists but is not readable yet; `applies_during` and the version id are returned, section and chunk ids are not |
| `target_unavailable` | no live lineage with the named identity — never ingested, deleted, or forgotten (one status for all three, so deletion is not revealed) |
| `target_not_in_force` | floating: the target lineage is live but no version is in force anywhere in `W` |
| `section_not_in_version` | the readable target version lacks the named key |
| `section_not_indexed` | the readable target version's sections have not been backfilled yet (§4.2), so absence cannot be told |
| `pinned_version_unavailable` | pinned: no live version with the named key |

For every status the row includes the target **as named by the source** (`to_source_kind`,
`to_source_ref`, `to_version_key`, `to_section_key`): it is content of the live source document,
like the passage text that contains the reference. Nothing about an unavailable target beyond
what the source itself says is returned.

*Incoming side.* References whose `to_doc_id` is this lineage (and `to_section_key` is the
given key or one of its descendants' keys in any version of this lineage), made by source
versions that `time` selects in their own lineages; target resolution as above, restricted to
this lineage.

*Order and paging.* Rows are ordered by `(direction, source doc_id, source version_id,
crossref_id, applies_during start, target version_id)` and paged by an opaque keyset cursor
that also pins `evaluated_at` and `believed_at` (§3.6). The incoming query is an index range
scan on `ix_crossrefs_incoming`; the outgoing query on `ix_crossrefs_from`.

**`section_history`** — input: `doc_id`, `section_key`, `time` (default `history`), `limit` (default 50, max 200),
`cursor`. Output, ordered by effective start (periodised) or `version_no` (undeclared): one row
per selected version — version id and number, `version_key`, in-force intervals, and either the
section (title, `own_content_hash`, `subtree_content_hash`, `changed` and `own_changed` relative
to the previous row that contained the key, first chunk ids), or `status = absent` when an
indexed version lacks the key (a removed or repealed section), or `status = not_indexed` when
the version's sections have not been backfilled yet (§4.2) — never `absent` for an unindexed
version. A version still processing is `status = processing`. Incoming `amends` references that
target the section are listed with their `change_effective_from` and `change_date_known`.

The existing directed `graph_citation_path` keeps lineage grain (§7).

### 6.3 Caller-supplied references

`PUT /documents/{doc_id}/versions/{version_id}/references` (SDK `set_references`) with an
NDJSON body, one reference per line, **replacing the version's complete supplied set**. The
body is bounded at 64 MiB; a larger set is rejected with `413`. This is a deliberate **scope
boundary** set on measured evidence. On the motivating corpus — every reference of every
consolidated version of the Czech statute book, 12.2 million references over 113,446 source
versions (analysis §10) — the largest single version carries 13,975 references, 4.16 MB in
this NDJSON shape (mean 283 bytes per line); the 99th percentile version carries 1,406. 64 MiB
is about 15 times the largest measured version. Because references are anchored in the text,
their number grows with the text's length, and a version needing more than 64 MiB would need
roughly 15 times the text of the largest statute. A multipart staging protocol would add state,
expiry and resumption rules for inputs that no measured source produces; if a future corpus
does, raising the bound is a configuration change and the staged route is the documented
alternative (analysis §9). Each item: `kind`, `from_section_key?`, `target:
{source_kind, source_ref, version_key?, section_key?}`, `binding`, `change_effective_from?`,
`change_date_known?` (required for `amends`), `source_label?`, `context?`.

- **Generations: the latest PUT wins.** Each PUT locks the version's row and takes the next
  `request_seq` for the version, so concurrent PUTs are totally ordered by commit. The
  version's **intent** is the newest non-superseded, non-rejected supplied generation (pending
  if one exists, else the active one). In the same transaction:
  - a body equal to the intent's body is an idempotent retry and changes nothing;
  - a body equal to the **active** generation's body while a newer generation is pending
    cancels the pending one (marks it `superseded`); the active generation stays;
  - any other body creates a new `pending` generation with the new `request_seq` and marks
    every older pending generation `superseded` — including a body identical to an older,
    superseded generation (A→B→A of a set is a new generation reusing the stored artifact).
- **Validation is all-or-nothing.** Items are validated as JSON on receipt (malformed → `422`
  naming the line). Section keys are validated against the version's structure: synchronously
  when the version is ready, otherwise by the crossref sub-worker once structure exists. An
  unknown `from_section_key` rejects the **whole set** with `{item, field, reason}` errors; the
  generation's status becomes `rejected` and the previously active generation stays active. The source
  scope of a reference is never broadened.
- The E0 `crossref` sub-worker (D36) materializes a valid pending generation into
  `document_crossrefs` rows with `origin = supplied` and, in the same transaction, marks it
  `active` and the previously active supplied generation `superseded`. Before activating, the
  worker locks the version's row and checks that its generation is still `pending` (not
  superseded by a later PUT); otherwise it discards its rows and stops. The worker is keyed on
  `generation_id`, so a retried job finds the generation already active or superseded and does
  nothing. This is how supplied references
  **write through E0** (Rule 3): the HTTP call records input; the pipeline writes rows.
- `GET /documents/{doc_id}/versions/{version_id}/references` returns the version's generations
  with statuses and errors.
- **Late binding**: `to_source_kind`/`to_source_ref` resolve to `to_doc_id` at materialization
  and, for rows still unresolved, when a lineage with that identity is first ingested (one
  indexed lookup on the ingest path, as D36 §4A specifies). Pinned version keys and section keys
  resolve at read time, so they need no binding step.

### 6.4 Extracted references

The D36 extraction rungs (URLs → `links_to`, containers → `attaches`, thread headers →
`replies_to`, reference-list mining and per-deployment citation grammars → `cites`, cheap-first
resolution with the small-model residue rung) write the same table with `origin = extracted`,
`from_version_id`, `from_representation_id` and spans filled, and — where a matched link
carries an anchor (`page#per-diem`) — `to_section_key` filled and kind `refers_to`. An extracted
generation is identified by `(version_id, representation_id, crossref_version)`: the worker runs
per source version (so A→B→A versions each get their own rows) and is idempotent on that
triple. It becomes `active` — superseding the previous extracted generation — in the same
transaction that makes its representation the version's current representation (the D65 swap),
or immediately when the representation is already current (a crossreferencer bump). Stale
coordinates are therefore never visible, and a converter upgrade never leaves two extracted
generations live. Extracted rows are always
`floating` (extraction cannot know a version key). A deployment that supplies references for a
source kind may disable extraction for it by configuration.

### 6.5 Visibility

- The operations of §6.2 are the only surface that returns unresolved rows or a target as
  named by the source, and only for a live source version.
- The public view `document_crossrefs_live` keeps its rule: only rows whose source version and
  target lineage are live and resolved; it never exposes `to_source_*`, `to_version_key` or
  `raw_citation`.

## 7. Graph and open query space

- **Graph edge.** The `document_crossref` edge stays lineage to lineage. Its source view
  deduplicates to one edge per `(from_doc_id, to_doc_id, kind)` among resolved references made
  by the versions `versions_in_scope` selects under `current`; `crossref_id` is the smallest
  contributing row id. `graph_citation_path` traverses this projection, so it keeps its
  current, structural semantics;
  time-scoped and section-level questions go through `document_references`. Each
  returned citation edge carries `bindings` and `source_labels`: the distinct `binding`
  values and non-null `source_label` values of the references it merges, so a pinned or
  caller-flagged citation stays visible on a path
  ([p2 graph design §4.2](p2_graph_design.md#42-work-bounded-frontier-traversal)).
- **Why sections are not graph vertices.** Section references are read one source or target at
  a time with keyset paging (§6.2); nothing needs multi-hop traversal at section grain, and the
  graph's purpose is entity relations. Adding millions of section vertices would cost memory and
  maintenance without a query that needs them.
- **Public relations and functions.** `memory_v1.document_effective_periods_live` and the
  function `memory_v1.effective_intervals(deployment_id, doc_ids, believed_at)` (§2.2);
  `memory_v1.versions_in_scope(…)` (§3.2); `sections_live` gains `section_key`,
  `own_content_hash`, `subtree_content_hash`; `chunks_live` gains `text_origin_at`;
  `chunks_all_versions_live` (§3.3); `document_crossrefs_live` gains `from_version_id`,
  `from_section_key`, `to_section_key`, `binding`, `origin`, `source_label`,
  `change_effective_from`, `change_date_known` and shows only rows of active generations;
  `memory_v1.fact_in_scope_support(…)` (§8).
  SQL functions name range bounds `range_start`/`range_end` (`from` is a SQL keyword); the
  wire time scope keeps its existing `from`/`to` fields.

## 8. Facts from periodised versions

### 8.1 The evidence gate (deterministic, read time)

Without a gate, a fact supported only by a claim from an edition not yet in force (or already
withdrawn) would be returned by `facts_context` as current, while chunk search correctly
excludes that edition. The gate closes this without touching fact windows:

- A supporting claim is **in scope** for a time scope when it has an occurrence in a version
  that the scope selects (§3.2) **or** an occurrence in a live version of an undeclared lineage
  (whose evidence is not time-restricted by D140). The occurrence must lie in its version's
  **current reading** (the D65 current representation): an occurrence left behind in a
  replaced reading, or only in a deleted version, is not evidence.
- **A fact with no supporting evidence at all** — D54's zero-support case, typically a fact
  that only contradicting claims still mention, which D54 *flags* rather than hides — passes
  the gate when it has an in-scope occurrence of **either** stance. Requiring support would
  hide such facts even in a corpus with no declared periods, contrary to "undeclared lineages
  read as before"; judging them by their evidence of either stance keeps that parity and still
  restricts them in time where periods exist. A fact that *has* supporting evidence needs an
  in-scope supporting occurrence; support that survives only in deleted versions or replaced
  readings does not count, so there is no "no live support, therefore eligible" path.
- Fact reads under a time scope — `facts_context`, `combined_context`, relation/observation
  lookups, graph neighbourhood and path expansion — return a fact only if it passes its own
  D118 window predicate **and** passes the in-scope evidence rule above. The returned
  evidence is limited to in-scope claims, shown through their in-scope occurrences (§3.4).
- **The gate is an eligibility predicate, applied before every relevance bound.** Like entity
  and fact-time eligibility (`decisions.md` D87 context operations: "eligibility constrain[s]
  the candidate set before bounded relevance ranking; a global top-k followed by scope
  filtering is forbidden"), in-scope support is part of the eligibility check of every
  nomination channel (semantic, lexical, entity-anchored and graph expansion) and of
  confirmation, before the relevance cut (for P1 channels, D142's confirmation step).
  Under proposed D163, the current-belief native check binds the fact's raw evidence,
  then its claim occurrences, chunks and readable versions. For a past open-query
  `believed_at`, `fact_in_scope_support` returns false when no qualifying live
  occurrence survives and true when any such occurrence belongs to a lineage
  undeclared at that belief instant. When all surviving lineages were
  periodised, it calls `versions_in_scope` with that belief instant and their
  document IDs and checks for a selected version carrying an occurrence.
  These eligibility and clock semantics are binding; where a fact's surviving
  evidence lineages grow with the deployment, how the check executes falls
  under [D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment).
  `ContextRetrievalBudget.candidate_depth` uses the supplied `candidate_k` or
  defaults to `max(4 × k, 60)`. Evidence is hydrated after confirmation and only
  from in-scope claims.
  [D163 fact gate](shared_retrieval_eligibility_design.md#evidence-driven-d140-time-gate)
- The gate never changes stored counts (D54), windows (D118) or currency; it is a visibility
  rule on evidence.
- **Inside graph traversal.** The graph role that runs traversal cannot read evidence, so it
  is granted exactly one private, deployment-bound predicate,
  `rememberstack_graph_internal.relation_evidence_in_scope(deployment, relation, valid_at,
  believed_at, evaluated_at)` (`SECURITY DEFINER`). The traversal helpers apply it to each BFS
  level's ordered candidate edges before the level's expansion limit, and the one-hop
  statement applies it before its budget, all inside the traversal's own snapshot: an
  ineligible edge never spends a budget or a result slot, and the gate and the traversal can
  never see different data. The gate is evaluated lazily, only until a level's budget is
  filled. A deployment that has never declared a period returns `true` immediately
  and traversal relies on surviving provenance. For other deployments, the helper
  reads the ledgers through `memory_v1.fact_in_scope_support` only when `believed_at`
  precedes `evaluated_at` and a declaration, retraction or effective-time mode event
  in the deployment follows `believed_at`. It uses `document_version_scope` for the
  remaining reads, including past pins with no later event.

- **Conflicting dates.** The gate and the fact window are independent conditions and both
  must hold. If a claim's own validity says "from 2025" but its only occurrences are in an
  edition in force from 2026, a `current` read on 2025-06-01 does not return the fact (no
  in-scope evidence), even though its window contains the instant; an `at 2026-02-01` read
  returns it. Reconciling the window with the edition dates is adjudication's job (§8.2); the
  gate only guarantees that no answer rests solely on text that is not in force at the scope.
- The same predicate is published as `memory_v1.fact_in_scope_support(deployment_id, fact_kind,
  fact_id, mode, at, range_start, range_end, evaluated_at, believed_at DEFAULT NULL)` for
  open-query callers. `believed_at` is the declaration belief instant (§2.2); omitted, it is the
  evaluation instant. Graph helpers that take a `believed_at` forward it, so a query-space
  caller reproduces exactly the evidence set an operation saw. The raw `facts_current` view is
  unchanged and its manifest comment says it does not apply the gate.

### 8.2 Adjudication input and window review

A claim's occurrence **in-force interval set** — the union of the in-force intervals of the
versions it occurs in — is an additional **adjudication input** for E3, shown beside the claim's own
validity. D118's single fact window stays the only fact-time authority: adjudication may use
the interval to propose or bound a window, exactly as it uses a claim's own dates.

**What the adjudicator is shown.** For every supplied claim that occurs in at least one version
of a periodised lineage, the attempt carries `source_in_force`: the union of those versions'
in-force intervals, as UTC bounds with exclusive ends (`until` absent = still in force), taken
from the current-belief projection `document_version_scope` and counting only occurrences in a
non-deleted version's current reading. `source_in_force_also_undated` is added when the same
claim also occurs in a lineage without declared periods. A claim from undated lineages only
gets neither key. An attempt in a corpus without declared periods is therefore byte-for-byte
the attempt it was before D140: same inputs, same fingerprint, no extra model call.

**How Decision-API adjudication dates periodised facts (D126, D175).** Ordinary fact
adjudication runs exclusively on `SystemOnePort` (D175; single-assertion placement with
`updates = ()`). Its deterministic period rule applies on `use_claim` for a matched fact, on
the first-fact empty-candidate shortcut, and on high-confidence `NEW` cases (the sub-floor
coexistence path leaves `window = None`, matching
[System One fact adjudication §4](jev_adjudication_design.md#4-response-translation-and-writer-contract)):
- **First fact (no candidates):** for an undated attempt, `prepare()` short-circuits to
  `_sole_new_fact` (`method="novelty_gate"`). For a periodised attempt, `prepare()` leaves
  `decision=None` so `_adjudicate_jev()` short-circuits locally via `_jev_new_fact()` (still
  zero network calls): a claim with no dates of its own whose text was in force over exactly
  one interval is dated by that interval (midnight UTC bounds at `day` precision; an open
  interval as `open`), citing the claim in `window_claim_ids`, and `apply()` records the
  fact's `period_basis`. Several intervals (text that left and came back) are left undated on
  the streaming path because the deterministic rule cannot choose among them.
- **Later edition changing a rule (example: a price list or statute):** the 2015 and 2020
  editions say "VAT on books is 15%", and the 2024 edition says 10%. When the 10% claim
  arrives, Jev chooses `match = NEW` (distinct value), and `_jev_new_fact()` opens the new
  10% fact with `[2024-01-01, open)` grounded in the 10% claim. Simultaneously, declaring and
  reconciling the 2024 edition shortens the 15% claim's derived `source_in_force` to
  `[2015-01-01, 2024-01-01)`, making the 15% fact's stored `period_basis` stale and queuing
  `REVIEW_FACT_WINDOWS` (`FactWindowReviewer` below), which closes the 15% fact's window to
  `[2015-01-01, 2024-01-01)` grounded in its own 15% claim. Both facts end with grounded
  windows and current `period_basis`.

**Window review when periods move later.** Ordinary adjudication runs when a claim arrives.
Periods can change afterwards without any new assertion: a declaration is corrected or
retracted, a lineage leaves effective time (`clear`), a new version ends its predecessor's
derived interval, or a version or lineage is deleted. The evidence did not change, so no
application would ever reach the adjudicator again. A **window review** closes that gap:

- **Period basis.** Each relation and observation stores `period_basis`, a fingerprint of its
  evidence claims (both stances) that occur in periodised lineages, with their in-force
  intervals (rendered in UTC) and `also_undated` flags, as they were when the fact's window was
  last adjudicated. It is computed set-wise in the database, so a fact with many evidence
  claims is never materialised in a worker. It is recorded by every review and in the
  transaction that applies an ordinary adjudication. A fact with no periodised evidence has
  `NULL`.
- **Consistency: certify only one consistent read.** Every period-dependent input is read by
  **one SQL statement**, so the whole read sees one committed state (READ COMMITTED gives
  each statement its own snapshot). That covers the current bases, which bases are stale,
  the shown claims' periods and, for ordinary application, a digest over the periods of all
  coverable evidence. Two reads that "agree" across separate statements prove nothing: a
  writer can commit between them, and an A → B → A sequence can repeat the same torn
  combination. The rule has three parts:
  1. **Read.** Preparation and final validation each read their period-dependent inputs with
     that one statement.
  2. **Certify.** A basis is stored only if it was produced by a validated one-statement read:
     - a **review** stores the basis from its validated read, which is also the read that
       produced the periods it showed;
     - an **ordinary application**'s evidence changes during its writes, so it works in four
       steps, set out in the next item.
  3. **Order.** A writer that commits after the certifying read leaves that basis stale. The
     fence below makes the writer's fan-out wait for the certifying transaction to commit, so
     the fan-out sees the stale basis and reviews the fact.

  Period writers take no lock. This is deliberate. In-force intervals change not only through
  declarations, clears and deletions, which all pass through the scope projection's deferred
  refresh, but also whenever extraction writes `chunk_claims` for a version, since a version's
  representation becomes current before it is extracted. Freezing periods for the length of
  a decision would need one of two things:
  - an exclusive per-deployment lock in every extraction write of a periodised deployment,
    which would serialise extraction deployment-wide; or
  - a shared lock per lineage for every lineage a decision's evidence touches, which is
    unbounded.

  The rule above makes freezing unnecessary: a change is either visible to the certifying
  read or leaves a stale basis whose review is ordered after the certification.
- **Ordinary application in four steps.**
  1. **Watch, before final validation.** One statement reads, from the prepared inputs (which
     final validation must match), three things:
     - the candidate facts that are already stale;
     - one digest over the in-force periods of every claim the bases can cover: all evidence
       of the candidate facts, both stances, however many, plus the shown claims;
     - the shown claims' periods.

     Only the digest, the stale ids (at most the candidate count) and the shown periods (at
     most 100) reach the worker, so its memory does not grow with a fact's evidence.
  2. **Validate.** The final snapshot must match the prepared fingerprint, and its shown
     periods must equal the watch's. Otherwise the decision is discarded and prepared again.
  3. **Verify.** After the writes, one statement reads the changed facts' bases together with
     the digest over the same claims. An application only adds or removes evidence of shown
     claims, so the set is unchanged. A different digest rolls the whole application back
     for a fresh attempt.
  4. **Store.** The verified bases are stored, except for facts that were already stale: the
     change that made such a fact stale queued its review.
- **The period fence.** Every certifier (ordinary apply and review apply) takes a
  per-deployment advisory lock *shared*. It takes it after the entity adjudication lock and
  before its final validation, and holds it through commit. Lock order: identity epoch, entity
  lock, period fence, then row locks.

  A lineage fan-out takes the same lock *exclusively* before its first page. It holds no
  other lock while doing so, and it reads stored and current bases in one statement.
  - **No deadlock:** the fence is the last advisory lock a certifier takes, and the fan-out
    holds nothing else.
  - **What it costs:** certifiers never wait for each other. A first fan-out page waits for
    in-flight applies (milliseconds each) and holds back new ones only for one bounded page
    query. Inference never runs under it.

  Without the fence, a review could certify basis B, a writer could revert the periods to A,
  that writer's fan-out could see the still-stored A and skip the fact, and only then would
  the review commit B's window.
- **Triggers.** A lineage *review request* is queued — only for a lineage that has ever
  recorded an effective-time event, and never for a forgotten lineage (forget's sweep handles the
  touched facts itself) — in the transaction of the change: a period write that changed
  anything, `clear`, an ingest that declares or corrects a period on an existing version (a D55
  no-op ingest, which no processing follows), an operator version deletion, a lineage
  archive (caller archive, source-deletion finalisation), and late testimony
  retired from an archived or deleted version. A **new** version declared at ingest is reviewed when its
  processing completes (the reconcile stage), not at ingest: until then its reused claims have
  no occurrences in it, so the predecessor's facts would look closed and be reviewed twice. A
  version whose processing never completes (no route, dead letter) is reviewed when it is
  reprocessed or deleted. A request is a `review_fact_windows` job targeting a request id that
  is fresh per change, or derived from the reconcile run or deletion episode so a retry does not
  duplicate it. While a deployment's facts layer is switched off (D143), these jobs are queued but
  not claimed; they run when facts are switched back on
  ([processing layers design §4.4](processing_layers_design.md#44-switching-off-drains-it-never-holds)).
- **Fan-out.** The lineage job walks the live facts with evidence in any version of the
  lineage (deleted versions included, since deleting one changes the intervals) in pages of a
  bounded size (500, a starting value to tune), each page one bounded transaction; a full page
  queues a continuation job carrying its cursor. It queues one review job per fact whose
  current basis differs from the stored one, skipping a fact left with neither periodised nor
  live evidence (its only source was deleted; the lifecycle cascade settled it). It makes no
  model call.
- **Review.** A fact review shows the adjudicator the fact, its current window and window
  claims, and up to 40 evidence claims (window claims first, then claims from periodised
  lineages, then supports, newest first — selected in the database) with their own dates and
  in-force intervals, and asks one question: keep the window, or replace it with a complete
  window grounded in supplied claims. Inputs are read under the entity's adjudication lock,
  and the fact's basis and the shown claims' periods come from the one period statement. The
  model is called with no lock held. The answer is applied only if a re-read under the entity
  lock and the shared period fence (with the fact row locked) yields the same input
  fingerprint, otherwise the job retries; the basis stored is the one that validated read
  produced. A replacement below the adjudication confidence floor
  is not applied. Every review — kept or replaced — appends an
  `{relation,observation}_adjudications` row (`outcome` `update` or `noop`, method
  `small_model`, version `fact-window-review-…`) with the before/after window and both bases,
  and stores the new basis. Because window review synthesizes arbitrary
  canonical UTC bounds rather than choosing among closed candidates, it remains
  generative on `ModelProviderPort` (inheriting the deployment's chat provider
  and ZDR routing), using `E3Settings.normalize_model`
  (`REMEMBERSTACK_E3_NORMALIZE_MODEL`, default `openai/gpt-6-luna`) and
  `FactAdjudicationSettings.confidence_floor` (ordinary fact adjudication uses
  the Decision API exclusively, D175). Deployments that previously set a
  distinct `REMEMBERSTACK_FACT_MODEL` now route new window reviews through
  `REMEMBERSTACK_E3_NORMALIZE_MODEL`; completed answers stored in
  `fact_window_review_attempts` remain preserved and reused because their
  `digest` hashes `FACT_WINDOW_REVIEW_VERSION`, `basis`, `stored_basis`, and
  `presentation` (not the model name). Successful calls meter on
  `tier="fact_adjudication"`; propagated `ProviderCallError`s carrying usage
  are metered **once** at the worker boundary (`workers/base.py`), never
  double-recorded inside `FactWindowReviewer._infer()`.
- **Only the window changes.** A fact's label and vector are computed from its statement
  (the vector attests only the label text), never from its window, so a review never clears,
  relabels or re-embeds the fact. Entity profiles render fact windows: a profile lists its
  entity's best-supported facts with their windows, and its vector attests that exact text.
  A replacement therefore queues a repair of the endpoint entities' profiles, but it does not
  clear their vectors. The production profile refresher re-renders each profile and calls the
  embedding model only when the rendered text differs from the text its vector attests, for
  example when the reviewed fact is shown in the profile and its window moved. A profile that
  does not show the fact costs no call.
  This profile re-embedding is an accepted owner decision (2026-10-22): it refreshes a
  projection whose text genuinely changed, re-processes no document text, and therefore sits
  outside the incremental-ingestion requirement (CLAUDE.md Rule 4). A date-free embedded
  profile was considered and rejected because it saves only that call and has no measured
  matching benefit. If an evaluation ever shows distinct same-name events (two tournaments in
  one month, say) merged into one entity, the remedy is an identity time on such entities
  with a date-compatibility check in entity resolution, not dates in the profile vector
  (backlog issue #509). The repair job is keyed by the review's adjudication
  receipt, so a correction cycle that repeats an earlier input (A → B → A → B) still repairs
  every time.
- **Paid answers are reused.** Before calling the model, a review claims its fact and input
  fingerprint in `fact_window_review_attempts`, recording the job that owns the claim. Retries
  of the same job keep the same owner.
  - If inference fails, the review releases its own claim, so the job's normal retry calls
    the model again.
  - A completed answer is checked before it is stored: it must cite only claims that were
    supplied. An answer that cites anything else is never stored. The claim is released and
    the retry asks again.
  - A stored answer is reused by a retry after a failed apply, and by a duplicate job for the
    same moved basis.
  - A job that finds another job's live claim without an answer does not pay again and does
    not spend its retries. It reschedules itself as a new job that becomes due when that claim
    goes stale. A claim older than 15 minutes (a starting value) may be taken over.

  The row is deleted when its answer is applied. Forget's sweep deletes the rows of the facts it
  touches and clears their `period_basis`.
- **Cost.** A fact whose basis did not move is never reviewed, and a review of a fact whose
  stored basis already matches returns without a model call, so duplicate triggers are free.
  An undated deployment never queues a request and never computes a basis beyond one indexed
  existence probe per applied adjudication; its only other new work is one shared advisory
  lock statement per applied adjudication.

Belief time is the current belief: a review answers "given what is now believed about the
periods, is this window right?", and windows change through the normal mutable-window path,
so open PR #486's belief-time rule applies without special cases.

## 9. Archive and forgetting

Archive (D159) keeps a lineage's rows and sets `documents.archived_at`; an internal version
removal tombstones the version (`document_versions.deleted_at`); rows stay. D140 therefore
specifies visibility, not cascades:

- **Version deleted.** Its declarations stop taking part in interval derivation (§2.2 joins
  non-deleted versions); neighbours' derived ends recompute. Its chunks, claim occurrences,
  reference generations and outgoing references stop being readable (every read joins non-deleted
  versions). Incoming references whose pinned `version_key` named it return
  `pinned_version_unavailable`; floating references simply stop selecting it. The declaration
  ledger rows remain as history, as archive retains all version rows.
- **Lineage archived.** Everything above for all its versions; incoming references return
  `target_unavailable` until it comes back. `to_doc_id` is kept: when the lineage comes back
  (unarchive or a changed version,
  [archive and forget design §2.3](archive_and_forget_design.md#23-undo-and-coming-back)),
  resolution works again without re-binding.
- **Forget (D159).** Forget's sweep explicitly deletes the lineage's period rows,
  effective-time events, `document_version_scope` rows, reference generations and artifacts, and the references it made; for references *to* it made by
  other lineages it sets `to_doc_id = NULL, resolved = false` and keeps the source-named target
  (it is the source's content, like `raw_citation`), so a re-ingest can re-bind it. Deleting
  the chunk and section rows follows the forget sweep; `text_origin_at` values on other lineages
  are unaffected (they never cross lineages).

## 10. Non-goals and scope boundaries

- **Amendment replay.** The engine stores and serves the texts a publisher releases; it does
  not reconstruct a text by applying edit instructions. Sources that publish only base text
  plus amendments need a client-side consolidator.
- **Inferred periods, keys or version keys.** Periods and version keys come only from callers;
  section keys only from the source text. A model never produces them.
- **Periods on `living` lineages** (§2.4).
- **Section vertices in the graph** (§7).
- **Domain vocabulary.** No enum value, flag or field is specific to legislation; callers keep
  their own taxonomies in `source_label`.

## 11. Worked example (Travel Policy)

1. `ingest(travel_v1.md, source_kind="intranet", source_ref="policy/travel",
   version_key="edition-1", effective_from=2024-01-01)` → version 1, interval
   `[2024-01-01, open)`.
2. `ingest(travel_v2.md, …, version_key="edition-2", effective_from=2026-01-01)` on 2025-11-15 →
   version 2. Version 1's interval is now `[2024-01-01, 2026-01-01)`. Chunks unchanged between
   editions match an edition-1 chunk's reuse identity, keep its text origin time (2023-12-10)
   and its extraction key, and are not re-extracted; only section 4 and its neighbours are.
   Version 2 becomes the served version once processed.
3. On 2025-12-01, `search_chunks("daily allowance")` (default `current`) returns edition 1's
   section 4 with `effective: [{from: 2024-01-01, until: 2026-01-01}]`, its version id, and
   `p3_path = null, served_version = false` (P3 now serves edition 2). `facts_context("per diem
   allowance")` returns the edition-1 allowance fact; the edition-2 allowance fact is withheld
   by the evidence gate even though edition 2 is served. With `time={"mode":"at",
   "at":"2026-02-01"}` both searches return edition 2.
4. `set_references(doc, v2, …)` with one NDJSON line `{"kind": "refers_to", "from_section_key":
   "approvals", "target": {"source_kind": "intranet", "source_ref": "policy/expense",
   "section_key": "approvals-process"}, "binding": "floating"}`. The Expense Policy is not
   ingested yet → `target_unavailable` with the target as named. When it is ingested, late
   binding fills `to_doc_id`; `document_references(doc_id, "approvals", time={"mode":
   "overlap", "from": "2026-01-01", "to": "2026-12-31"})` returns one row per
   Expense Policy edition in force during 2026, each with its `applies_during`.
5. On 2027-06-30 the company withdraws the policy: `set_effective_periods(doc, v2, [{from:
   2026-01-01, until: 2027-06-30}])`. From then on `current` returns nothing from this lineage
   and its facts lose their only in-scope evidence for `current`; `at 2026-05-01` still returns
   edition 2; `section_history(doc, "per-diem")` lists both editions and marks edition 2's
   section `changed = true`.
