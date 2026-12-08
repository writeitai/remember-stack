# The Observation Layer — Non-Graph Facts with Temporal Validity (Design)

> **D118 amendment (2026-09-07; effective when merged).** Observations have one mutable world window and contextual identity (§§2–3). Kind/date gates, seed authority and occurrence unions are superseded. Fixed-period historical facts remain believed after their world interval ends.
> [Authoritative contract and supersession map](mutable_fact_windows_design.md#10-authority-and-supersession-map).
> Conflicting temporal rules in the historical body below are superseded by that map.
>
> **D175 amendment (2026-12-08).** The retired `ObservationAdjudicator`
> generative pair-verdict ladder (`observation_adjudication.py`) and its legacy
> `eval/contradiction.py` suite are removed. Observation adjudication runs
> exclusively through `FactAdjudicator` over `SystemOnePort`
> ([System One fact adjudication](jev_adjudication_design.md)). The
> `observations`, `observation_evidence`, and `observation_adjudications` tables
> and D43's two-layer semantics remain live and unchanged.

> **Binding D98 amendment (2026-08-27).** Relations are the only fact kind
> mapped as live graph edges over PostgreSQL views. Observations remain
> PostgreSQL facts and P1 search targets but are not graph elements. There is no
> P2 projection/generation; pre-D98 “projects to P2” wording means only this
> live relation-edge mapping.

How the system records and time-travels facts that are **about one entity but not links between two
entities** — a headcount, a balance, a fiscal revenue, a founding date, a status — *without* forcing
them into the typed graph and *without* a governed attribute vocabulary. Binding design for decision
**D43**. It sits beside the **relations** layer (D2–D5/D18, unchanged) and builds on D3 (supersession
over verdicts, never claims), D4 (the cheap-first blocking cascade), D6 (validity has one home), D94
(P1 is a private PostgreSQL projection), D18 (the graph holds only entities), and D41 (claims carry an immutable
asserted-validity interval).

> **Reading this cold (CLAUDE.md Rule 1).** You need no prior context. A **claim** is an atomic,
> immutable, natural-language assertion *as a source made it* (the evidence record — never edited). A
> **relation** is a believed `(subject_entity → predicate → object_entity)` fact — the kind a graph can
> hold as an edge. An **observation** (this doc) is a believed fact whose object is a **value or
> statement about a single entity** ("Acme's headcount is 600"), *not* a link to another entity — so it
> is **not** a graph edge. **Bi-temporal** means two clocks: *valid-time* (when the fact held in the
> world — `valid_from`/`valid_until`) and *transaction-time* (when we believed it —
> `ingested_at`/`invalidated_at`). **Supersession** = a newer belief closing an older one's validity
> window. **Blocking** = cheaply narrowing to the handful of existing rows a new fact might conflict
> with, before spending any expensive comparison.

## 1. Two canonical layers, split by what a fact *is*

A document yields claims; normalization (E3) turns claims into the facts the system *believes*. Those
facts come in two shapes, and D43 keeps them in **two separate canonical tables** rather than one:

- **Relations** — both ends are entities: `(Alice) —works_for→ (Acme)`. Typed (governed predicate),
  because a graph needs typed edges. This is the **only** layer that projects to the graph (P2).
- **Observations** — the object is a *value or statement* about one entity: `(Acme) · headcount · 600`,
  `(Acme) · fiscal_revenue · $5M (FY2023)`. A value like `600` or `$5M` is not an entity and by D18 can
  never be a graph node — so observations are **not** graph edges and never enter P2.

Both carry the same bi-temporal windows and the same supersession machinery *in spirit*, so a changing
headcount time-travels exactly as a changing employment does. They differ in two ways that matter:

| | Relations | Observations |
|---|---|---|
| object | another **entity** | a **value/statement** about the subject |
| typed by | a **governed predicate** (registry) | **nothing** — no attribute vocabulary |
| supersession slot | `(subject, predicate, object)` exact key | the **resolved entity** (+ semantic narrowing) |
| projects to graph (P2)? | **yes** (D18) | **no** |
| projects to search (P1)? | yes (fact-label) | yes (observation label + optional value) |

**Why two tables, not one merged "facts" table.** A relation and an observation can never describe the
*same* belief (entity-object vs value-object are disjoint), so the D6 "one belief home" rule — which
exists to stop the *same* fact living in two places and drifting — is not at stake. Two simple,
disjoint layers beat one polymorphic table whose every row must carry both an entity-object arm and a
literal-object arm. (A unified typed table *was* designed and rejected — see §4.)

### Running example

- **Doc B** (a 2024 filing): *"Acme's headcount was 500 at year-end 2023; revenue was \$5M for FY2023."*
- **Doc C** (a 2025 report): *"Acme now employs around 600 people."*
- **Doc D** (a different 2024 source): *"Acme's FY2023 revenue was \$7M."*
- **Periodised policy editions** (D140 §8.2): a 2024 fee schedule says *"Acme's standard filing fee is \$50"* (in force from `2024-01-01`), and a 2025 edition updates it to *"\$75"* (in force from `2025-01-01`).

On the streaming Decision-API path (`FactAdjudicator`, `updates = ()`,
`contradict_with = ()`), E3 writes:
- **Headcount measurements:** O1 ("Acme's headcount was 500", bounded to its
  reported date `[2023-12-31, 2024-01-01)`, `day`) from Doc B, and O2 ("Acme now
  employs around 600 people", `valid_from = 2025-01`, `open` as an explicitly
  ongoing state) as a distinct `NEW` observation from Doc C. Both dated
  observations stand in history ordered by `valid_from` (a later report does
  not silently overwrite or cap an earlier reported measurement).
- **Periodised policy rule (D140 §8.2):** when the 2025 fee schedule takes
  effect on `2025-01-01`, the 2025 assertion opens a new observation for \$75
  with `[2025-01-01, open)` via `_jev_new_fact()`, while the 2024 claim's
  derived `source_in_force` shortens to `[2024-01-01, 2025-01-01)`, making the
  \$50 fact's `period_basis` stale and queuing `FactWindowReviewer` to close
  its `valid_until` at `2025-01-01` — so *"fee in mid-2024?"* returns **\$50**
  and *"fee now?"* returns **\$75**.
- **FY2023 revenue conflict:** Doc B writes revenue-\$5M (FY2023). When Doc D
  ("FY2023 revenue was \$7M") arrives, System One either matches the \$5M
  observation with `stance = contradicts` (attaching Doc D's claim to
  `observation_evidence` with `stance = 'contradicts'` and incrementing
  `contradict_count` so both claims surface together) or keeps \$7M as a
  distinct coexisting observation (`match = NEW` or below `confidence_floor`).
  In neither case is one figure silently overwritten.

## 2. What an observation is

An observation is a believed value/statement about **one resolved entity**, with bi-temporal validity
and evidence. The row is deliberately lean (full DDL: `postgres_schema_design.md` §9.A):

- `subject_entity_id` — the **anchor**, always a resolved canonical entity. This is the supersession
  blocking key.
- `statement` — the canonical natural-language form of the observed fact ("Acme's headcount is 600",
  "Acme's FY2023 revenue was \$5M"). This holds **everything** the value carries — the number, the unit,
  and any reporting period ("FY2023") — and is embedded in the P1 fact projection for retrieval.
  There is deliberately **no structured `value` column, no period column, no fingerprint**: the value and
  the period are matched *semantically* by the adjudicator, exactly the way the *property* is (see §3).
  This keeps the layer fully consistent with its own untyped premise — nothing about a fact is given a
  typed slot. (If cross-entity numeric range queries — "all entities with revenue > \$5M" — ever become a
  real requirement, an optional structured `value` is a clean, additive change at that point; it is left
  out now because the core memory use is entity-anchored recall, not cross-entity range scans.)
- the **bi-temporal** quartet (`valid_from`/`valid_until` = world-validity, `ingested_at`/`invalidated_at`
  = belief-time), a generated `status` mirror of `invalidated_at` (one validity home, D6),
  `evidence_count` (distinct current-testimony lineages supporting — D54) / `contradict_count`
  (distinct current-testimony lineages contradicting — note this is distinct from *conflicting
  observations*, which are linked by `contradiction_group`),
  `confidence`, and `contradiction_group` (set when two observations conflict and both must stand).

There is **no governed attribute key, no `value_domain`, no `unit_dimension`, no `cardinality`, no
structured value/period column, and no typed exclusion constraint.** The only DB guards are FK-to-entity
and basic temporal sanity. Everything about *which observations are the same thing* and *whether a new
one supersedes* is decided by the
adjudicator (§3), not the schema. (`status` reuses the existing `relation_status` enum — `active` /
`invalidated` — intentionally, as a common fact-status type shared with relations.)

## 3. Contextual Decision-API adjudication (D118, D121, D126, D175)

Observation adjudication shares the single D118/D121/D126/D175 `FactAdjudicator`
pipeline with relations — blocked on the resolved canonical entity closure
(`subject_entity_id`) under `application_block`, with no `RankEmbedCache`
vector cache and no generative small-to-frontier LLM ladder:

1. **Block and nominate (`fact_application_inputs.py`, D118, D123).** Under the
   entity's canonical closure (`subject_entity_id = ANY(:members)` and
   `invalidated_at IS NULL`), nominate a bounded candidate set: exact statement
   matches first, then PostgreSQL full-text relevance (`to_tsvector`/`ts_rank_cd`),
   unioned with up to 8 shared-context candidates from D123 context bindings.
   Completed historical facts remain candidates so date corrections can attach
   to them; dates are never hard identity vetoes.
2. **Short-circuit empty candidates (0 network calls).** When an entity has no
   candidate observations yet:
   - undated attempts short-circuit in `prepare()` to `_sole_new_fact`
     (`method="novelty_gate"`), creating a new observation immediately;
   - periodised attempts (D140 §8.2) short-circuit locally in `_adjudicate_jev()`
     via `_jev_new_fact()`, dating a single-interval undated claim and
     recording `period_basis`.
3. **Adjudicate via Decision API (`SystemOnePort`, D126, D175).** When
   candidates exist, `FactAdjudicator` projects the locked snapshot into
   attempt-local handles (D121, D174 bounded source provenance) and dispatches
   three parallel typed `Choice` questions (`match`, `stance`, `window_action`)
   over `SystemOnePort` (`TypeSafeSystemOneClient` primary, plus opt-in
   `OpenAIDecisionsClient` availability backup via `AvailabilityFallbackSystemOne`
   on non-ZDR deployments):
   - **`match = F<n>` (`stance = supports`, confidence $\ge$ `confidence_floor`):**
     attach evidence to the existing observation (`observation_evidence`),
     optionally revising or clearing its single mutable world window (`window_action`).
   - **`match = F<n>` (`stance = contradicts`, confidence $\ge$ `confidence_floor`):**
     attach contrary evidence to the matched observation so incompatible
     testimony stays attributable and inspectable without silent overwrite.
   - **`match = NEW` or `confidence < confidence_floor` (0.75):** fail-safe to
     creating a distinct coexisting observation (`coexist` / new identity).
     Sub-floor confidence never merges or overwrites an existing fact.
   - Streaming placement is single-assertion (`updates = ()`, `support_moves = ()`,
     `contradict_with = ()`). When a later versioned document changes declared
     in-force periods (D140 §8.2), `FactWindowReviewer` (`REVIEW_FACT_WINDOWS`,
     generative on `ModelProviderPort`) reviews stale `period_basis` facts to
     cap or revise their windows.
4. **Atomic commit and audit transcript (`apply_fact_decision.py`).** After
   inference completes outside locks, `FactAdjudicator.apply()` re-acquires
   locks, re-reads the snapshot and `snapshot_hash()`, and atomically commits
   the observation row, `observation_evidence`, `fact_applications` receipt,
   and an append-only `observation_adjudications` reason row (including
   before/after windows when changed). Every retry with a completed receipt
   returns the recorded result without re-calling System One.
5. **Qualification contract (supersedes D43's bare-pair eval gate, D175).**
   "Never silently resolve" remains enforced by `FactAdjudicator`'s
   `confidence_floor` coexistence invariant, persisted `observation_adjudications`
   reason rows, and writer invariants — not by a typed schema gate. D43's legacy
   bare-pair contradiction suite (`eval/contradiction.py` over
   `ObservationAdjudicator.judge_statements()`) is superseded and removed by
   D175; live observation adjudication is qualified by `FactAdjudicator` and
   `apply_fact_decision` unit/PostgreSQL integration tests
   (`test_jev_adjudication.py`, `test_observation_adjudication.py`,
   `test_fact_application_writer.py`), D120 assertion-preservation scenarios,
   and LoCoMo regression benchmarks.

### Worked examples

**Distinct changing states — headcount 500 → 600.**

| step | what happens |
|---|---|
| Doc B → "headcount 500 (year-end 2023)" | No candidates on Acme → `_sole_new_fact` inserts **O1** (`statement`="Acme headcount 500", `[2023-12-31, 2024-01-01)`, `day`) with 0 model calls. |
| Doc C → "now employs ≈600" (2025) | Candidate nomination surfaces O1; System One classifies the ongoing 600 statement as `NEW` (distinct proposition/value) → inserts **O2** (`statement`="Acme headcount 600", `valid_from`=2025-01, `open`). Both rows and their `observation_adjudications` receipts persist. |
| Periodised fee amendment (D140 §8.2) | When the 2025 fee schedule (`$75`, in force from `2025-01-01`) ends the 2024 edition's derived `source_in_force`, `FactWindowReviewer` closes the `$50` fee observation's `valid_until` to `2025-01-01` and writes an `observation_adjudications` row with before/after bounds. |

**Both-stand — conflicting FY2023 revenue.** Doc B "FY2023 revenue \$5M" and
Doc D "FY2023 revenue \$7M" are adjudicated over System One: either the
contrary statement attaches with `stance = contradicts` on the same observation
(both claims preserved in `observation_evidence` with `contradict_count`
incremented) or, below `confidence_floor` / on distinct statements, both stand
as coexisting observations. Neither silently overwrites the other.

**Distinct recurring events — seven tournament wins.** Each dated event claim
carries its resolved D41 world date and source metadata (`sources[]`, D174) in
the D121 concise state. System One evaluates proposition and occurrence
equivalence over the full state (including dates and provenance) and classifies
distinct occurrences as `NEW` while attaching true re-mentions of the same win
with `stance = supports`.

### Observation immutability and mutable windows (D118)

An observation's `statement` is immutable; its single chosen world-time window
(`valid_from`, `valid_until`, `valid_precision`) is mutable through grounded
adjudication decisions (D118):

- **Never changes:** `statement` (except D159 forget rewriting a shared
  observation's statement from a surviving supporter).
- **Can change:** the single world-time window (`valid_from` / `valid_until` /
  `valid_precision` via explicit grounded replacement), `invalidated_at` (on
  retraction/lifecycle), `evidence_count` / `contradict_count` / `confidence`,
  and `contradiction_group`.
- **`status='active'` ≠ "holds right now".** `status` mirrors `invalidated_at`
  (belief-time). Completed historical facts keep `invalidated_at IS NULL`;
  world-time queries explicitly choose `current`, `at`, `overlap`, or `history`
  ([mutable fact windows §5](mutable_fact_windows_design.md#5-retrieval-and-understandable-answers)).

### How observation writes run today

1. **Normalize & stage (`NormalizeRelationsHandler`):** E3 normalizes each
   claim into relation and observation assertions, resolves entities (T0–T4),
   and stages durable `fact_applications` rows under `OBSERVATION_APPLICATION_VERSION_JEV`.
2. **Entity flush (`AdjudicateObservationsHandler` → `FactAdjudicator.drain()`):**
   Drains the canonical entity's admitted stream in deterministic source order.
   For each head: `prepare()` locks and snapshots nominated candidates;
   inference runs outside locks (0 network calls on empty candidates, else one
   `SystemOnePort.evaluate()` call); `publish_decision()` records the
   translated decision via CAS; `apply()` revalidates `snapshot_hash()` and
   commits the observation, `observation_evidence`, `fact_applications` receipt,
   and `observation_adjudications` row atomically.
3. **Label & embed (`P1`):** Projects clean observation statements (D129) to P1
   vectors asynchronously for retrieval — never required on the E3 write path.

## 4. Why no typing (the honest rationale)

A fuller design — a **unified, typed `facts` table** with a governed attribute vocabulary
(`value_domain`, `unit_dimension`, `cardinality`) and DB-enforced, schema-gated literal supersession —
was designed and **rejected** (preserved in a closed PR, not on main). The reasons, plainly:

- **The attribute space is not enumerable.** Trying to register every property a source might assert
  about an entity fragments exactly like free-text predicates would, and forces extra LLM typing calls
  whose output is brittle.
- **The typing existed only to make literal supersession *schema-enforced*.** If proposition
  matching and conflict handling are *adjudicated* (as relations always have been), none of
  `value_domain`/`unit_dimension`/`cardinality` is needed — `FactAdjudicator` decides equivalence
  and contradiction at comparison time via `SystemOnePort` (D126, D175).
- **Merging graph and non-graph facts under one polymorphic table** is a heavy mental model (an
  entity-object arm XOR a literal-object arm, multiple exclusion constraints, registry-locking triggers)
  for no truth-level benefit, since the two are disjoint (§1).

What we give up by going untyped is real and named in §7: proposition equivalence and conflict
handling are **adjudicator judgments backed by integration tests and LoCoMo regression benchmarks**,
not schema invariants. For a *memory* system (not a financial ledger), dexterity and a simple mental
model are worth that trade — and the fail-safe-to-coexist default keeps the one hard guarantee intact.

## 5. Retrieval — through the projections

Observations are **storage**; queries go through projections (D9), exactly like everything else:

- **P1 / PostgreSQL** — each observation's `statement`/label is embedded for **semantic search**:
  *"what has Acme's headcount been over time?"* resolves Acme, pulls its observations, orders by
  `valid_from`.
- **P2 / graph** — observations are **never** projected (a value is not a node — D18). Only relations
  reach the graph.
- **as-of** — the same bi-temporal filter as relations: valid-time (`valid_from ≤ t < valid_until`) for
  "what was true at T", transaction-time (`ingested_at ≤ t < COALESCE(invalidated_at, ∞)`) for "what did
  we believe at T". A **period** query ("FY2023 revenue?") is a *semantic* lookup over `statement`
  (Acme + revenue + FY2023), not a structured-column filter: conflicting testimony surfaces either
  through the matched observation's `observation_evidence` (`stance = 'contradicts'`,
  `contradict_count > 0`, where both the supporting \$5M claim and contradicting \$7M claim are
  returned) or as coexisting observations (streaming Jev leaves `contradict_with = ()`, while
  `contradiction_group` remains available in `apply_fact_decision.py` for writer-level/review
  grouping).

The cost of untyped storage shows up here: a query for a *specific* property or value is **semantic**
(over `statement`/label), not an exact typed-key or numeric-column lookup. That is what P1 is built
for. The one thing it does *not* do cheaply is a **cross-entity numeric range scan** ("all entities with
revenue > \$5M") — there is no structured `value` to range over. That is the explicit price of dropping
the typed columns; if such scans become a real requirement, an optional structured `value` is a clean
additive change at that point.

## 6. Schema essentials

Full DDL in `postgres_schema_design.md` §9.A. Three tables, mirroring the relations trio but leaner:

- **`observations`** — the row in §2; entity-anchored, bi-temporal, generated `status`,
  `contradiction_group`, the `statement` + label/embedding refs; FK to `entities` + temporal CHECKs;
  **no structured value/period columns, no typed EXCLUDE, no attribute FK.**
- **`observation_evidence`** — many-to-many join to claims (`HASH(observation_id)`, PK
  `(observation_id, claim_id)` = evidence-once); where corpus redundancy collapses into `evidence_count`.
- **`observation_adjudications`** — the append-only "why" transcript (attach / create / contradict /
  update / noop, with before/after windows when changed), so adjudication history stays auditable
  and replayable on rebuild (D7).

## 7. Consequences, residuals, and what to measure

**Invariants preserved:** claims immutable (D2/D3); the graph holds only entities (D18 — observations
never project); validity has one home per fact (D6 — `status` is generated; relations and observations
are disjoint so they cannot drift); asserted-validity feeds but never overrides the believed window
(D41).

**Residuals — measure before locking (thresholds are starting points, not constants):**
1. **Proposition match and conflict handling are adjudicator judgments, not a schema gate.**
   The safeguard is `FactAdjudicator`'s `confidence_floor` coexistence
   invariant (`0.75`, failing safe to a distinct new observation below the
   floor) plus persisted `observation_adjudications` reason rows, qualified by
   `FactAdjudicator` / `apply_fact_decision` unit and PostgreSQL integration
   tests, D120 assertion-preservation scenarios, and LoCoMo regression
   benchmarks (D43's legacy bare-pair `eval/contradiction.py` suite is
   superseded and removed by D175).
2. **Adjudication cost.** Each non-empty-candidate observation write runs one
   bounded candidate nomination query and one `SystemOnePort.evaluate()` call
   (empty-candidate entities short-circuit with 0 network calls). Monitor
   hub-entity candidate truncation (`potentially_truncated`) at corpus scale.
3. **Specific-property and same-period matching are semantic.** With no typed
   property/period column, equivalence ("fiscal 2023" ≡ "FY2023") is decided by
   System One over the D121 concise state. No cross-entity numeric range scan
   is supported (no structured `value`); see §5.
4. **Observation volume vs. relations.** Size `observations`/`observation_evidence` against full
   extraction; decide partitioning by the same logic as `relation_evidence` (`HASH` by id).

**Out of scope (documented non-goals, not deferrals):** observations do **not** carry a governed
attribute vocabulary or schema-enforced supersession; they never enter the graph. **Attributed
stance is IN scope (D59, resolving the former qualitative-belief question):** "Bob opposes the
pricing change" is an ordinary observation anchored on Bob — an effective state (a changed mind
supersedes; "what did Bob think in March?" is an as-of query; conflicting same-time reports
coexist via `contradiction_group`), on this design's machinery unchanged. *Unattributed*
opinion remains dropped at E2 Selection (D31/D34/D59) and becomes neither a relation nor an
observation.

## References

Decision: `decisions.md` D43 (and D2, D3, D4, D5, D6, D8, D18, D41). Schema:
`postgres_schema_design.md` §9.A (`observations`/`observation_evidence`/`observation_adjudications`).
Normalization: `e2_e3_claims_relations_design.md` §5. Explainer: `plan/analysis/concepts.md`. Open
items (the E2/E3 eval harness): `questions.md`. Attributed stance: D59.
