# Registries Design — Entity Resolution, Ontology, Governance

> **Amended by D166 (2026-12-02); delivery state in the [plan](../plans/periodic_identity_convergence.md).** Post-hoc
> identity convergence is a periodic job: changed entities are queued when their
> profile changes, candidate pairs are nominated by spelling and profile vector, and
> Jev decides `same` / `different` / `insufficient`, with every verdict cached in a pair
> decision log. HAC on profile cosine, neighborhood re-decision inside the stages and
> merged rows' member-local profiles are removed. §6 and §8 below describe the current
> contract; the full one is
> [`periodic_identity_convergence_design.md`](periodic_identity_convergence_design.md).

> **D118 amendment (2026-09-07; effective when merged).** Salient fact inputs use one chosen world window and source timestamps. Date-qualified profiles use stable selection; occurrence unions/bases and wall-clock recency are superseded (§§5–6).
> [Authoritative contract and supersession map](mutable_fact_windows_design.md#10-authority-and-supersession-map).
> Conflicting temporal rules in the historical body below are superseded by that map.

> **Binding D167 amendment (2026-11-30).** Recognition splits early; D166's
> periodic convergence merges late. T4 is a calibrated System One Jev `Choice`
> that matches only above `t4_match_accept` and only a candidate with profile
> evidence; otherwise the resolver mints an ordinary entity. No candidate with
> profile evidence means a mint without T4. Document-local replay
> (`document-t0-v2`) replays a document's confident match or mint. Recognition
> writes no cannot-link. Section 3 contains the current cascade; the D100 and
> D102 banners below are superseded where they conflict.

> **Binding D171 amendment (2026-12-07).** One entity per document and name:
> a document's entities for an exact name are the live roots of its counted
> binding rows. None means a first decision, one means a replay, several mean
> a choice among them that never mints, and a decision reached outside the
> lemma lock commits only if they are unchanged
> ([entity identity §3.1.2](entity_identity_and_retrieval_design.md#312-document-local-t0-anchor-d102-amended-by-d167)).
>
> **Binding D174 amendment (2026-12-08).** Both T4 recognition and D166
> periodic identity convergence receive bounded document provenance
> (`source_kind`, `title`, `location`, `tags`, `authors`, `date`; excluding
> `ingest_principals`) alongside profile evidence so cross-container homonyms
> (such as numbered decisions or local services across repositories) are
> distinguished without changing E0/E1/E2 reuse keys or
> `entity-profile-v3:dated-history` embeddings
> ([entity identity §3.2](entity_identity_and_retrieval_design.md#32-same-lemma-two-idsor-one-confidently-selected-candidate),
> [periodic identity convergence §7.1](periodic_identity_convergence_design.md#71-state)).

> **D102 amendment (2026-08-31; superseded in part by D167 and D171).** T0 remains
> candidate-only globally. The first decision for a name inside a catalog
> document may establish a derived exact-name binding; later exact
> canonical-name occurrences replay it as auditable T0 decisions without T3/T4.
> D167 replaced "only a `T4_small` match anchors" with "a confident match or a
> mint anchors". No T1/T2 verdict or source-attribution dependency is added.

> **Binding D98 amendment (2026-08-27).** Registry merges and predicate changes
> flow into the live PostgreSQL graph through normalized views after commit.
> There is no `PROJECT_GRAPH_CYPHER`, Ladybug projection, or P2 rebuild. Scope
> remains a query/compile-time filter over authority; it is not copied graph
> state. D98 also supersedes D11: Louvain/Leiden community assignment,
> community K routing, and community refresh hints are removed. Pre-D98
> graph-projection/community wording below is superseded.

> **Historical D100 amendment (2026-08-31; superseded in part by D167).** T4
> became one joint call over every candidate in the bounded snapshot. Its
> generative model, match bias, first-candidate tie rule and `new` exclusions
> are superseded by D167. No frontier seat, no provisional mint, D99's
> completeness audit, T3 diagnostics, D151 commit checks and recovery behavior
> remain binding; profile convergence is replaced by D166.

> **Historical D99 amendment (2026-08-28; superseded in part by D100).** Identity uncertainty is provisional,
> not a durable negative edge. Candidate completeness, tri-state T4,
> post-profile neighborhood convergence (superseded by D166), T3 gate diagnostics, and the resolver's
> unlocked-provider/operation-specific commit contract (D151) are normative in
> [`entity_identity_and_retrieval_design.md`](entity_identity_and_retrieval_design.md)
> §3. D100 replaced its tri-state T4 and D167 replaced D100's binary T4.

The plane-E substrate that canonicalizes entities and predicates. Distills the registry
research (`plan/analysis/registry_research/SYNTHESIS.md`, R1–R10) and the entity-registry
analysis (`plan/analysis/entity_registry.md`) into binding design. Formalizes objection O5;
decisions **D15–D24** (and D4/D5). Numbers here are starting points to be measured on the
golden set (D22) / a corpus slice — not committed constants.

> **Amended 2026-08-26/28/31 and 2026-11-30 (D95–D96, D99–D100, D102, D167).** Identity, T0-as-verdict, and **entity types**
> (including first-mint `entities.type` and domain/range) are superseded by
> [`entity_identity_and_retrieval_design.md`](entity_identity_and_retrieval_design.md).
> This file remains current for blocking, clustering, review, **predicate** packs,
> and eval harness shape except where that design speaks.

## 1. Role and scope

The registries are **cross-cutting substrate of plane E**, not a layer (D14): layers
*transform* (E0→E3), registries *canonicalize*. Two registries:

- **Entity registry** — maps entity *mentions* to canonical *entity IDs*; the identity
  authority for the whole system.
- **Predicate/type registry** — the governed ontology (D5, D15, D18): entity types, predicates,
  domain/range constraints, synonyms, scope ownership.

Why this is a first-class subsystem with metrics from day one (O5): resolution quality is
load-bearing in three places — the `(entity_id, predicate)` supersession blocking key (D4),
relation evidence aggregation (D2), and graph neighborhood/distance quality (D9). Failure here
is **silent**: a missed merge means a stale fact is served as current with no error. The
asymmetry governs every default — **under-merging degrades gradually; over-merging poisons
catastrophically** — so the system is recall-conservative and reversible throughout.

### Deployment model: one system, N independent instances

The system deploys as **independent instances**, one per problem domain — target deployments
include a personal assistant, the brain of an AI-native agency (development + marketing of
multiple online products), a data-migration project between enterprise systems for a
manufacturing company, and a knowledge engine for a law-related product. Rules:

- **Entity spaces are never shared across deployments.** D16's "one graph, one entity space"
  applies *within* a deployment; separate deployments are separate Postgres
  instances/schemas, separate registries, separate graphs (D68). A client project's data and a
  personal assistant's data must never co-resolve, and no shared operational database routes
  rows for both.
- **Each deployment = the universal core (D18/D64/D69) + chosen extension packs (§4) + its own K2
  scopes.** After Alembic creates structural head, the library-owned typed deployment bootstrap
  creates or verifies the D68 deployment row and §4's exact universal manifest in one transaction.
  The core is identical everywhere; packs and scopes are separate per-deployment choices.
- The multi-scope case *within* one deployment (e.g. the agency: multiple products as K2
  scopes over one shared entity space) is exactly D16's "scopes multiply, truth doesn't".
- **Language is a per-deployment property**: a deployment with Czech (or other
  inflected-language) corpora needs the multilingual matching of §5; English-only deployments
  do not.

## 2. Data model (Postgres — the single authority, D6)

The transcript/verdict epistemics of D2/D3 apply to resolution too: mentions are evidence,
entities are verdicts, resolution is re-adjudicable.

```
mentions (immutable — the transcript)        entities (the registry)
  mention_id, surface_form, normalized_lemma,  entity_id        ← NEVER reused
  context, claim_id|chunk_id, doc_id,          type (→ type registry), canonical_name,
  language, char_span                          status, merged_into (redirect chain),
        │                                       profile_summary, embedding,
        │                                       embedding_model, embedding_input_policy_version,
        │                                       embedding_text_hash
        ▼
resolution_decisions (append-only — the verdict)   aliases
  decision_id, mention_id → entity_id,               alias_id, entity_id, alias_text,
  method (T0–T4), confidence, features jsonb,        normalized_lemma, provenance
  resolver_version, decided_at, superseded_by        (source|llm_canonical),
                                                      confidence, first_seen, last_seen
merge_events (append-only — reversibility)
  merge_id, survivor_id, absorbed_id, evidence,
  pre_merge_membership_snapshot jsonb, decided_at, reversed_by
```

(No `external_ids` table — resolution is registry-self-contained, D20. If a *future*
deployment ingests structured data with its own authoritative keys (internal/domain IDs, not
3rd-party registries), those would attach as aliases or a per-deployment table — out of scope
now.)

Ontology tables:

```
entity_types(type, parent_type → entity_types, description, examples, schema_org_ref, status)
predicates(predicate, parent_predicate, subject_type, object_type, description, examples,
           synonyms[], status ∈ {core,extension,other,deprecated}, scope_id nullable)
scope_interests(scope_id, interest_type ∈ {entity_type,predicate,metadata,keyword}, value)
resolver_versions(resolver_version, tier_config jsonb, thresholds jsonb, configured_at)
```

Invariants: `entity_id` is **never reused**; a merge is a **redirect** (`merged_into`), never a
rewrite (Wikidata model) — everything downstream that stored the old ID still resolves. Live
graph views resolve redirects through the live redirect closure, so a merge/un-merge does not
rewrite or rebuild a copied graph. Reads (`memory_v1`, retrieval and the graph) take the
closure from the stored survivor mapping ([D181](entity_survivor_mapping_design.md)),
maintained by the redirect's own transaction (merge, un-merge or forget sweep) under
[D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment); stored IDs are never
rewritten. Write paths walk the redirects themselves, under the identity epoch: at
application time the proposed survivor resolves through the complete live redirect
closure. The absorbed target must still be active (or already resolve to that same
survivor); otherwise the stale decision is refused for re-evaluation. This prevents a delayed
merge from creating a redirect cycle or silently absorbing a newer cluster under an obsolete
blast-radius calculation.

### Entity profiles — maintenance of `profile_summary` / `embedding`

The registry caches two derived fields per entity, and they are **inputs to the cascade
below**, so their maintenance is owned here. `profile_summary` — a short blurb ("Czech ML
researcher at CTU; works on entity resolution") — is exposed on the live graph vertex
and retrieval (P3 has no entity index under D155), and is given to **T4 adjudication as candidate context** (comparing a new
"J. Novak" mention against a candidate is a much easier judgment when the candidate carries a
profile — the Graphiti lesson). The **profile embedding and its attestation**
live as private derived columns on the canonical entity row (D94); there is no
opaque reference or `p1_entity` mirror table. **T3** compares mention embeddings
against the ready current vector on that row.

They are maintained by the deterministic **profile refresher** composed synchronously after
evidence mutations. There is no profile-writing LLM and no second salient-fact authority. The
refresher evidence-ranks supported open-ended observations and canonical relation prose. Timed
facts are deliberately excluded even before a future `valid_until`: admitting them would make
the exact profile input expire as wall time passes without an evidence mutation to schedule a
refresh. This stable, conservative projection prevents capped facts from outranking replacements,
joins a bounded prefix into
`profile_summary`, and embeds the exact `name + summary + salient facts` input under
`entity-profile-v2`. Hot-path identity traversal uses recursive CTEs anchored at the requested
entity ids; it never materializes the deployment-wide survivor view. The refresher snapshots the
entity and its complete redirect-closure evidence under the identity/evidence locks, commits that
read transaction, and only then calls the provider. A second locked transaction reconstructs the
exact input. If its hash changed, the paid stale vector is metered, discarded, and retried up to a
bounded limit; it is never written. The exact input hash, model, and policy are the debounce and
staleness attestation: unchanged inputs make no provider call. Multi-entity refresh and setup
backfill batch provider inputs to bound policy-cut downtime while retaining per-entity locked
revalidation and exact attestations. Salient-fact selection takes an index-backed bounded prefix
per redirect-closure member and endpoint direction before the final entity-wide rank; no hub can
force an unbounded OR-join or full fact-set window sort while profile locks are held. If evidence
contention exhausts the bounded retries, worker paths leave the stale cache empty and complete
their already-durable evidence work; the later mutation that caused the drift owns another
refresh, avoiding a paid normalizer replay/DLQ loop. Setup and operator surfaces still surface
exhaustion.

New entities have no profile vector until they have evidence. Evidence add/recount/supersession,
merge/un-merge, explicit decisions and terminal fact-review verdicts, archive, and the forget sweep invoke the same
refresher. A survivor profile includes evidence anchored to every entity in its complete redirect
closure. Only active roots carry a profile: merged rows' member-local profiles existed solely
for HAC neighborhood re-decision and are retired by D166 (cleared without a provider call);
merged rows remain excluded from public entity resolution and search. Fact-triggered refresh
resolves raw endpoints to their terminal active survivor, so later lifecycle changes cannot
strand evidence behind a redirect;
the forget sweep refreshes shared survivor ids after it
deletes the document's rows. When no supported fact remains, the
summary, vector, and complete attestation clear together. The resolver independently loads the
current salient facts and reconstructs the expected summary/hash. A mismatch makes T3 see a
missing profile and makes T4 rely on the current facts rather than stale cached prose. Thus a
missed or queued stale refresh can cost the cheap path but cannot authorize a merge. Every
profile write of an active entity also records it in D166's needs-identity-check set in the same
transaction; identity convergence re-checks both profile hashes inside each merge transaction, so
a profile that changed after its verdict cannot authorize a merge.
Boundaries:
the refresher writes only the disposable profile projection and its attestation — never names,
aliases, status, or identity.

The hard policy cut vacates every legacy name-only vector. Deployment setup first finishes its
idempotent registry and saved-query seeds, then scans active entity ids in bounded keyset pages
through this same idempotent refresher before marking the entity semantic channel ready. A
provider failure leaves only that channel unavailable; rerunning setup resumes safely because
already-attested profiles debounce. Setup and explicit-decision embeddings are
attributed to the operational surface-cost ledger; worker-triggered refreshes stay on the worker
attempt ledger.

## 3. Resolution cascade — T0–T4, block-loose / decide-tight (D17)

One canonical cascade. Names block loosely; T3 ranks candidates only, and
only evidence-bearing, calibrated T4 may accept a candidate (D176 removed T3
auto-accept). **Registry-self-contained — no
3rd-party external-authority tier** (D20). D95 makes an exact lemma a candidate
list globally; D102 permits only the document-local replay below. When
recognition is unsure it mints, and D166's periodic convergence merges later
(D167).

| Tier | Mechanism | Role | Where |
|---|---|---|---|
| **T0** | exact match on the canonical name form (LLM-emitted, §5) | candidate generation globally; replay of the entity the document already holds for the exact name (D102/D167/D171) | Postgres |
| **T1** | fuzzy blocking — `pg_trgm` GIN, recall-first low floor | **candidate generation, NOT a decision** | Postgres |
| **T2** | phonetic — Daitch-Mokotoff (`fuzzystrmatch`), **not Soundex** | candidate generation | Postgres |
| **T3** | embedding similarity (`entity-profile-v3:dated-history`) | candidate ranking for T4 only (D176 removed T3 auto-accept) | PostgreSQL P1 (D94) |
| **T4** | one System One Jev `Choice` over the bounded candidates plus `NEW` and `UNSURE`; match only at or above `t4_match_accept`; later identity repair is D166's job and explicit pair decisions, never a review queue | decision (ambiguous band, profile evidence required) | worker |

- **Thresholds are global, golden-set-measured, and versioned** (`resolver_versions`), stamped
  on every decision. No threshold ships without one global P/R curve plus blocking-stratum and
  deciding-tier diagnostics (D17, D22, D96). The suite must measure both label classes and a
  same-lemma/T0 negative canary derived from the normalized surfaces, not the expected-tier
  annotation; any false merge of that canary blocks independently of the global precision
  floor. The old JW≥0.92 / cosine≥0.88 are placeholders to overwrite.
- T0 hits are distinct active entity ids, not alias rows. When no candidate has a
  profile description or salient fact, the resolver mints without T4: a shared
  name is not identity. Otherwise one Jev T4 call receives every candidate in
  the bounded snapshot in deterministic T3-relevance order (D176 removed T3
  auto-accept); only candidates with profile evidence are selectable. A match
  commits only when the chosen
  candidate's probability reaches `t4_match_accept` (calibrated
  on D22); `NEW`, `UNSURE` and below-threshold answers mint an ordinary,
  merge-eligible entity. These outcomes are a document's first decision for a
  name; once the document has an entity for it, the D102 bullet below decides
  instead. Recognition writes no cannot-link. Every decision
  retains candidate completeness/order, T3 scores/gates, the T4 distribution
  and serving model, one bounded T3 outcome reason and one `recognition_basis`
  ([entity identity §3](entity_identity_and_retrieval_design.md#3-identity-cascade-amends-d17-t0-as-verdict)).
- Blocking (T1/T2) sets a hard recall ceiling, so cheap tiers **escalate near-misses to T4**,
  never auto-reject — textual recall is mediocre and over-rejection is a silent hole.
- D102's narrow replay key is `(deployment_id, doc_id, normalized canonical
  name)`. Every decision records the `document-t0-v2` coordinate in features
  and upserts a derived `document_entity_bindings` membership row. A confident
  match (`t4_match`, or historical `t3_match` from pre-D176 releases) or mint
  stores a source decision id
  plus partition time; replays, `document_default` decisions and explicit
  decisions (stored with `decided_by = human`) store membership only.
  A document's entities for a name are the live roots of its
  `document-t0-v2` and `explicit` rows; a merged entity counts as its
  survivor (D171). With none, the mention makes the document's first decision
  through the cascade. With one, it is replayed, whether or not the row's
  anchor is still valid, unless an effective explicit cannot-link separates
  that entity's closure from the closure of another entity bound to the
  document and name under any contract; the mention then takes the cascade.
  That is the released check, now applied to a sole entity whether or not
  its anchor is valid. With several, those entities are the candidates (the
  default, then those with profile evidence, then the rest, cut at the
  blocking limit but never below two). T4 is asked when one other than the
  default has profile evidence: its confident match is committed, otherwise
  the document's default (`document_default`), and nothing is minted. A decision
  reached outside the lemma lock commits only if those entities are
  unchanged, so concurrent mentions of a new name end on one entity. Each
  row records the contract that last wrote it; `document-t0-v1` rows give a
  document no entity and matter only through that explicit cannot-link (an
  unmerge that writes no snapshot decision in a document leaves the restored
  entity's row there v1 and relies on it); they are retained because D166
  counts an entity's documents from them.
  `deployments.document_binding_generation` gates projection completeness and
  survives unrelated resolver-generation bumps. A replay, like every other
  provider-free decision (candidate-free and names-only mints, a
  `document_default` that needs no model call), commits in its first
  lemma-locked transaction. Provider paths commit in a second one, after the
  document check (the document's entities for the name are unchanged); a
  match by the ordinary cascade then checks its canonical target, and a
  new-entity decision rechecks the candidate set. Profile enrichment, alias
  changes and decisions in other documents do not repeat a completed match;
  a peer's first decision for the same document and name does, and the
  repeated attempt replays it without a model call. A replay writes a normal
  mention and decision, citing its source decision id when the entity has a
  valid anchor. T1/T2 never accept, and a different document never inherits
  the binding. The residuals of this rule are listed in
  [entity identity §3.1.2](entity_identity_and_retrieval_design.md#312-document-local-t0-anchor-d102-amended-by-d167).
- Explicit resolution decisions use the same transactional binding writer
  before exposing changed membership. A merged entity's row counts as its
  live survivor; a retired entity's row contributes nothing.
  Archiving a lineage or forgetting it clears the entire document binding
  prefix; removing a version replaces it from the surviving versions'
  decisions in the same transaction (the live-lineage rebuild, under the
  lineage lock the removal holds). Setup and repair clear deployment generation
  readiness before rebuilding; repair replaces each document's rows under its
  lineage lock
  ([entity identity §3.1.2](entity_identity_and_retrieval_design.md#312-document-local-t0-anchor-d102-amended-by-d167)).
- Coreference (D19) is resolved *inside the E2 extraction call* (all languages) so mentions
  arrive with referents already grounded — no dedicated coref model. Likewise, each mention's
  canonical/nominative name form is LLM-emitted at extraction (§5), feeding T0.

## 4. Ontology — universal core + anchored extensions (D15, D18)

### Normative universal-core bootstrap manifest (D18, D64, D69)

This block is the one authoritative, machine-transcribable core manifest. It is data for every
deployment, not migration data and not an extension-pack definition. After structural Alembic head
exists, bootstrap_deployment supplies the same DeploymentBootstrapInput.deployment_id to every row.
The database supplies created_at. No omitted field is an implementation choice.

All eight entity types are roots: parent_type is null for every row. Document is aligned to the
external schema.org CreativeWork class through schema_org_ref; CreativeWork is not a ninth
entity_types row. By contrast, the parent shown for an extension-pack type such as Task under Event
is a real parent_type FK to an existing registry row.

The display order preserves the D18/D64 vocabulary. The executable insert order is exact:
entity_types in display order; related_to first among predicates so the parent FK exists; the other
fifteen predicates in display order; then the predicate_signatures
rows in expansion order. The manifest contains 8 entity_types rows, 16 predicates rows, and 116
derived predicate_signatures rows.

The schema.org anchors below were spot-checked against the canonical schema.org types/properties.
A null predicate anchor means schema.org has no faithful same-direction mapping for the complete
UGM signature; an inverse or narrower property is not recorded as if it were equivalent.
For every predicate, usage_count is the exact insert value zero. It is the sole mutable manifest
column: bootstrap retry accepts any existing non-negative count and does not reset it; every other
listed definition field is compared exactly.

~~~yaml
manifest_version: core-v1
deployment_id_source: DeploymentBootstrapInput.deployment_id
created_at_source: database_default

entity_types:
  - type: Person
    parent_type: null
    description: "A human individual, living, deceased, or fictional."
    examples: ["Ada Lovelace", "Grace Hopper"]
    schema_org_ref: "https://schema.org/Person"
    tier: core
    pack_id: null
    scope_id: null
    status: active
  - type: Organization
    parent_type: null
    description: "A structured group or legal or social entity that acts collectively."
    examples: ["Acme Corporation", "Open Source Initiative"]
    schema_org_ref: "https://schema.org/Organization"
    tier: core
    pack_id: null
    scope_id: null
    status: active
  - type: Place
    parent_type: null
    description: "A physical, geographic, or named location."
    examples: ["Prague", "Building 5"]
    schema_org_ref: "https://schema.org/Place"
    tier: core
    pack_id: null
    scope_id: null
    status: active
  - type: Document
    parent_type: null
    description: "An informational creative work that may be ingested, cited, authored, or discussed."
    examples: ["Quarterly report", "Research paper"]
    schema_org_ref: "https://schema.org/CreativeWork"
    tier: core
    pack_id: null
    scope_id: null
    status: active
  - type: Event
    parent_type: null
    description: "An occurrence bounded by time, place, or participants."
    examples: ["Product launch", "Annual conference"]
    schema_org_ref: "https://schema.org/Event"
    tier: core
    pack_id: null
    scope_id: null
    status: active
  - type: Concept
    parent_type: null
    description: "An abstract idea, topic, category, method, or field of knowledge."
    examples: ["Machine learning", "Supply-chain resilience"]
    schema_org_ref: "https://schema.org/DefinedTerm"
    tier: core
    pack_id: null
    scope_id: null
    status: active
  - type: Project
    parent_type: null
    description: "A coordinated effort with an intended outcome."
    examples: ["ERP migration", "Project Atlas"]
    schema_org_ref: "https://schema.org/Project"
    tier: core
    pack_id: null
    scope_id: null
    status: active
  - type: Product
    parent_type: null
    description: "A good, system, service offering, or tool that people or organizations create or use."
    examples: ["Beacon CRM", "Industrial sensor"]
    schema_org_ref: "https://schema.org/Product"
    tier: core
    pack_id: null
    scope_id: null
    status: active

predicates:
  - predicate: works_for
    parent_predicate: related_to
    description: "Employment or ongoing work relationship from a person to an organization."
    examples: ["Ada works_for Acme"]
    synonyms: ["works_at", "employed_by", "employee_of"]
    schema_org_ref: "https://schema.org/worksFor"
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: true
    exclude_from_graph_distance: false
    status: active
  - predicate: member_of
    parent_predicate: related_to
    description: "Formal or informal membership of a person in an organization."
    examples: ["Ada member_of Standards Council"]
    synonyms: ["belongs_to", "is_member_of"]
    schema_org_ref: "https://schema.org/memberOf"
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: true
    exclude_from_graph_distance: false
    status: active
  - predicate: affiliated_with
    parent_predicate: related_to
    description: "A looser advisory, partner, alumni, or institutional affiliation with an organization."
    examples: ["Ada affiliated_with University Lab", "Acme affiliated_with Trade Alliance"]
    synonyms: ["associated_with", "connected_with"]
    schema_org_ref: null
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: true
    exclude_from_graph_distance: false
    status: active
  - predicate: founded
    parent_predicate: related_to
    description: "Creation or establishment of an organization by a person or organization."
    examples: ["Ada founded Beacon Labs", "Acme founded Acme Research"]
    synonyms: ["established", "started"]
    schema_org_ref: null
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: false
    exclude_from_graph_distance: false
    status: active
  - predicate: located_in
    parent_predicate: related_to
    description: "Physical or operational location of an organization, place, or event within a place."
    examples: ["Acme located_in Prague", "Keynote located_in Hall A"]
    synonyms: ["based_in", "situated_in"]
    schema_org_ref: null
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: true
    exclude_from_graph_distance: false
    status: active
  - predicate: part_of
    parent_predicate: related_to
    description: "Same-kind containment or component relationship."
    examples: ["Division A part_of Acme", "Prague part_of Czechia"]
    synonyms: ["component_of", "contained_in"]
    schema_org_ref: null
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: true
    exclude_from_graph_distance: false
    status: active
  - predicate: authored
    parent_predicate: related_to
    description: "Authorship of a document by a person or organization."
    examples: ["Ada authored Quarterly report"]
    synonyms: ["wrote", "written_by"]
    schema_org_ref: null
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: false
    exclude_from_graph_distance: false
    status: active
  - predicate: created
    parent_predicate: related_to
    description: "Creation of a product or concept by a person or organization, excluding document authorship."
    examples: ["Ada created Beacon CRM", "Acme created Resilience method"]
    synonyms: ["made", "developed"]
    schema_org_ref: null
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: false
    exclude_from_graph_distance: false
    status: active
  - predicate: about
    parent_predicate: related_to
    description: "The entity or topic that a document or event concerns."
    examples: ["Quarterly report about Acme", "Workshop about Machine learning"]
    synonyms: ["concerns", "regarding"]
    schema_org_ref: "https://schema.org/about"
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: false
    exclude_from_graph_distance: false
    status: active
  - predicate: knows_about
    parent_predicate: related_to
    description: "A person's familiarity or expertise concerning a concept."
    examples: ["Ada knows_about Compiler design"]
    synonyms: ["expert_in", "familiar_with"]
    schema_org_ref: "https://schema.org/knowsAbout"
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: false
    exclude_from_graph_distance: false
    status: active
  - predicate: knows
    parent_predicate: related_to
    description: "A social or professional acquaintance between two people."
    examples: ["Ada knows Grace"]
    synonyms: ["acquainted_with"]
    schema_org_ref: "https://schema.org/knows"
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: false
    exclude_from_graph_distance: false
    status: active
  - predicate: participated_in
    parent_predicate: related_to
    description: "Participation by a person or organization in an event or project."
    examples: ["Ada participated_in Annual conference", "Acme participated_in Project Atlas"]
    synonyms: ["took_part_in", "joined"]
    schema_org_ref: null
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: false
    exclude_from_graph_distance: false
    status: active
  - predicate: works_on
    parent_predicate: related_to
    description: "Active work or contribution by a person or organization on a project or product."
    examples: ["Ada works_on Project Atlas", "Acme works_on Beacon CRM"]
    synonyms: ["contributes_to", "develops"]
    schema_org_ref: null
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: true
    exclude_from_graph_distance: false
    status: active
  - predicate: uses
    parent_predicate: related_to
    description: "Adoption or use of a product, system, or tool by a person or organization."
    examples: ["Ada uses Beacon CRM", "Acme uses Industrial sensor"]
    synonyms: ["utilizes", "operates_with"]
    schema_org_ref: null
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: true
    exclude_from_graph_distance: false
    status: active
  - predicate: reports_to
    parent_predicate: related_to
    description: "An organizational reporting line from one person to another person."
    examples: ["Ada reports_to Grace"]
    synonyms: ["managed_by", "answers_to"]
    schema_org_ref: null
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: true
    exclude_from_graph_distance: false
    status: active
  - predicate: related_to
    parent_predicate: null
    description: "A permissive relationship used only when no more specific governed predicate fits."
    examples: ["Project Atlas related_to Beacon CRM"]
    synonyms: ["connected_to"]
    schema_org_ref: null
    tier: core
    pack_id: null
    scope_id: null
    usage_count: 0
    is_change_prone: false
    exclude_from_graph_distance: true
    status: active

predicate_signatures:
  # Derived, never hand-listed (D69, refined 2026-07-18): expand the compact
  # domain/range unions below with the deterministic rule; the expansion yields
  # exactly 116 concrete {predicate, subject_type, object_type} rows.
  expansion_rule:
    product: pair every subject type with every object type, subject-major order
    same_kind: pair each core type with itself (part_of only)
    any: all eight core entity types, in display order
  expanded_row_count: 116
  domain_ranges:
    - {predicate: works_for, subject_types: [Person], object_types: [Organization]}
    - {predicate: member_of, subject_types: [Person], object_types: [Organization]}
    - {predicate: affiliated_with, subject_types: [Person, Organization], object_types: [Organization]}
    - {predicate: founded, subject_types: [Person, Organization], object_types: [Organization]}
    - {predicate: located_in, subject_types: [Organization, Place, Event], object_types: [Place]}
    - {predicate: part_of, same_kind: true}
    - {predicate: authored, subject_types: [Person, Organization], object_types: [Document]}
    - {predicate: created, subject_types: [Person, Organization], object_types: [Product, Concept]}
    - {predicate: about, subject_types: [Document, Event], object_types: any}
    - {predicate: knows_about, subject_types: [Person], object_types: [Concept]}
    - {predicate: knows, subject_types: [Person], object_types: [Person]}
    - {predicate: participated_in, subject_types: [Person, Organization], object_types: [Event, Project]}
    - {predicate: works_on, subject_types: [Person, Organization], object_types: [Project, Product]}
    - {predicate: uses, subject_types: [Person, Organization], object_types: [Product]}
    - {predicate: reports_to, subject_types: [Person], object_types: [Person]}
    - {predicate: related_to, subject_types: any, object_types: any}
~~~

The signature manifest is compact by design: the domain/range unions are the normative source,
and the deterministic expansion (product / same-kind / any) yields exactly 116 concrete rows —
derived and count-asserted at bootstrap and in the packaged manifest, never hand-listed. The
normalizer's parent-chain walk means an enabled extension subtype inherits
the signature of its core ancestor; no wildcard row or ninth catch-all type exists in Postgres.

Universal core, extension definition, and activation are distinct operations. The manifest above
always creates deployment-scoped tier=core rows with pack_id and scope_id null. A system-shipped
extension pack is defined separately in extension_packs and names tier=extension rows with a real
core parent and non-null pack_id. Enabling it for one deployment writes
deployment_extension_packs and then its declared extension registry rows. Pack definition or
activation never changes, replaces, or counts as part of the 8/16/116 universal core.
- **Extend, never fork:** every user type/predicate declares a core parent → blocking, graph
  queries, and cross-scope retrieval always fall back to the core level.
- **Domain/range enforced** exactly as Graphiti's `edge_type_map[(src,tgt)→[rel]]` — the only
  structural ontology gate any surveyed production system ships. Rejects a class of extraction
  hallucinations mechanically. **Not OWL** (no reasoners/cardinality/property-chains).
- **Prompts render from the registry** (types + predicates + descriptions + examples) — defining
  a scope is editing rows, not prompt engineering; captured by prompt-version (D12).
- **Three speeds, one registry:** core (slow, each element a commitment) → scope extensions
  (fast, each an experiment) → `other:<freetext>` escape (ungoverned, monitored — the promotion
  funnel). Frequent `other:` values are the system reporting an ontology gap.
- **Scopes share one graph and one entity space (D16/D98):** a scope's
  vocabulary is a query/compile-time predicate and metadata footprint declared
  in `scope_interests` over the live PostgreSQL graph/fact views, never a
  separate database or Cypher projection.

### How an entity gets its type

Domain/range enforcement needs entity types, so they must be assigned — but this is *not* a
separate subsystem. Type comes free with extraction:

- **The E2 extractor emits the type** alongside the mention, constrained to the registry's type
  enum (8 core + enabled subtypes) — the same registry-rendered-into-the-prompt mechanism as
  predicates; a free-form type label is not allowed (it would fragment like ungoverned
  predicates).
- **A canonical entity's type = the majority / highest-confidence vote** across its mentions'
  types, stored on `entities.type`. Mentions of one entity almost always agree; no
  voting/metonymy machinery is needed — mentions of one entity almost always agree on type.
- **Domain/range (D18) validates relations against entity types.** A relation that fails is
  dropped — and is **re-derivable from its immutable claim** if the entity is later retyped, so
  no quarantine table is needed (claims are the durable record, D2).
- **Cross-mention type disagreement on the core type is a cheap over-merge signal** (Washington
  person/place ⇒ two referents likely merged) — logged as a health signal; a SELECT, not machinery.
- Low-confidence mentions abstain to the `other:` floor, **never** dumped into `Concept`
  (`Concept` is a positive type, not the unknown bin).

A fuller "typing subsystem" (a cascade with GLiNER/authorities, an append-only type-decision
ledger, a relation-quarantine table, elaborate vote reconciliation) was researched and
**deliberately scoped down** — the extraction LLM is already being called, so a cheap-first
typing cascade avoids a cost we already pay; the heavier options are recorded in
`../analysis/entity_typing_research/SYNTHESIS.md` to revisit only if the golden set (D22)
surfaces a specific failure.

### System-shipped extension packs — the "Work" pack

Extension packs are predefined, system-shipped sets of extension types + predicates a
deployment can enable as a unit. **Extensions are not second-class**: an extension type lives
in the same entity space, graph, ER machinery, and relations as core types — the tier is a
*governance* distinction (stability commitment, golden-set obligation), not a capability one.
Packs let work-shaped concepts be first-class entities from day one without burning core
slots or committing every deployment (e.g. the law engine) to them.

**Work pack** (for assistant / agency / project-management deployments):

| Type | Parent | Notes |
|---|---|---|
| `Task` | ⊂ Event | an intended occurrence with a lifecycle |
| `Decision` | ⊂ Event | a commitment made at a point in time |
| `Goal` | ⊂ Concept | a desired state — held, not occurring |

| Predicate | Domain → Range |
|---|---|
| `blocks` | Task → Task |
| `depends_on` | Task → Task |
| `concerns` | Task \| Decision → any |
| `decided_by` | Decision → Person \| Organization |
| `assigned_to` | Task → Person \| Organization |
| `pursues` | Project \| Organization → Goal |

The payoff for `Decision` is the bi-temporal machinery: a decision is *a fact that holds
until reversed* — its standing rides on relations with validity windows, so reversals are
ordinary supersession, "what was the standing decision on X as of March?" is an ordinary
as-of query, and stale decisions get zombie-fact protection like any other relation. K2
scopes still compile narrative decision-logs/task-boards — referencing these entity IDs (the
usual entities-feed-compilation pattern); the pack provides identity + graph linkage +
temporal validity, K2 provides synthesis. Neither replaces the other.

Anticipated future packs (defined when a deployment needs them, not before): legal
(`Statute/Ruling/Contract ⊂ Document`, `Jurisdiction ⊂ Place`), systems/migration
(`System/Module ⊂ Product`, `Requirement ⊂ Document`, `BusinessProcess ⊂ Concept`).

### Predicate watchlist & promotion rule

These predicates were considered for the core/Work pack and **deliberately held back** —
plausible but not yet proven. The default lives in claims (E2); promotion to a typed predicate
happens **on demonstrated demand, not intuition**: when extraction produces a matching
`other:<freetext>` value at volume (the D5 promotion funnel), the periodic review promotes it
into the appropriate pack with a tight signature. Adding one is a registry row; the cost of a
premature core predicate (prompt space, golden-set coverage, a split if it's wrong) is the
reason to wait.

**Two graduations (D64):** `uses` and `reports_to` were promoted into the core (rows 14–15
above) by owner decision — the named deployments made the demand case without waiting for
`other:` volume (an as-is system landscape runs on `uses`; people-centric retrieval runs on
`reports_to`). The rows below remain held back.

| Candidate | Tight signature | Future home |
|---|---|---|
| `owns` / `acquired_by` | Organization → Organization \| Product | business pack |
| `lives_in` | Person → Place | personal pack |
| `enables` | Concept → Concept (tight only) | research scope — guardrailed (see below) |

**Excluded on principle — `causes` and `enables` as general relations.** Causal predicates are
**not** admitted to the core, and `enables` only ever as a tightly-typed `Concept → Concept`
scope experiment. Three reasons: (1) **evidence aggregation fails** — causal claims rarely
repeat verbatim, so they produce thousands of `evidence_count=1` edges instead of a few
well-evidenced ones, and the mechanism that makes relations trustworthy never engages; (2)
**no supersession semantics** — a causal assertion isn't *ended* by an event (the bi-temporal
model), it is *contested by argument* and hedged/conditional, which is exactly what the claims
layer (E2) preserves and the relations layer discards; (3) **no domain/range bite** —
`causes: any → any` waves everything through the one structural gate we trust (D18
`edge_type_map`), and LLMs over-read causation ("leads to / drives / thanks to"), producing
hub nodes that poison graph-distance reranking (D9). The causal *content* is not lost — it
lives in claims, fully searchable with its hedges intact (P1); only graph *traversal over
causality* is forgone, which over LLM-extracted causal edges would be confidently wrong.
Admission ticket (if ever): a scope extension with tight domain/range, extraction gated to
causal-classified claims, and **exclusion from graph-distance reranking**.

## 5. Multilingual / inflected names — LLM canonicalization + deterministic matching tiers

Czech (and Slavic generally) declines names across ~7 cases → ~7 surface forms per name
("Jiří Puc" / "Jiřího Puce" / "Jiřímu Pucovi"), a direct attack on `(entity_id, predicate)`
blocking. Following the "per-mention understanding is free with extraction; at-scale matching
needs cheap tiers" principle (§4, D19), this is handled **without specialized ML models**:

- **Canonicalization is LLM-emitted at extraction** (no UDPipe/MorphoDiTa lemmatizer pass). The
  E2 extractor emits each mention's **nominative/canonical name form** alongside the surface
  form — the same free per-mention output as type and coref. The canonical form is stored as a
  first-class alias (`provenance=llm_canonical`); T0 exact candidate generation runs on it.
- **Residual variants are caught by the deterministic at-scale tiers** (these are cheap Postgres
  built-ins, not ML, and do what the per-mention LLM cannot — match against millions of existing
  aliases): T1 `unaccent` + `pg_trgm` (GIN), T2 `fuzzystrmatch.daitch_mokotoff` (UTF-8-safe,
  GIN-indexable — catches "Nowak/Novak"-class spelling/transliteration variants). Optional
  app-layer BMPM behind a flag only if D-M recall proves short. Transliteration handling only if
  a corpus is confirmed multi-script.
- **Coref is in the E2 call** for all languages (D19) — no dedicated multilingual model.

**Acceptance test:** measured reduction in missed-supersession rate on inflected-name pairs vs a
surface-form baseline. *(Open spike: whether LLM-emitted canonical forms are consistent enough on
inflected proper nouns, and D-M phonetic recall on declined names — measure on a Czech corpus
slice before trusting the multilingual path; no specialized model to fall back on, so the
deterministic tiers must carry the residual.)*

## 6. Clustering & reversibility (D21)

The resolution cascade (§3) only ever produces *pairwise* guesses — "mention A and mention B
are probably the same entity." This section turns those pairwise guesses into actual entity
*groupings* — cheaply, at scale, without catastrophic over-merging, and reversibly. Every rule
below exists because of one asymmetry: **over-merging (fusing two real entities) is catastrophic
and silent; under-merging (missing a match) is gradual and recoverable** — so the machinery is
deliberately paranoid in one direction.

**Never chain the guesses (no "transitive closure").** If the cascade says A≈B and B≈C, we do
**not** conclude A=C. Example: "Jim Smith"≈"J. Smith" and "J. Smith"≈"James Smith" — but Jim and
James may be two different people both abbreviated to "J. Smith". Each link is individually
reasonable; chaining them merges two real people, and a single weak link can fuse two large
groups. So chaining (the technical term is *transitive closure*) is forbidden — everything below
is how we avoid it.

**Nominate loosely, decide on evidence, one pair at a time (D166).** Convergence has
two steps. (1) *Nominate*: for an entity whose profile just changed, collect a few
candidate entities it might be — similar spellings (the trigram and phonetic GIN indexes on
`aliases`, ≥ 0.3 trigram similarity or a shared Daitch–Mokotoff code) and nearest profile
vectors (the HNSW index on `entities.embedding`). This step is cheap and recall-oriented;
it never decides anything. (2) *Decide*: for each candidate pair, Jev — the calibrated
System One model D126 already uses for fact adjudication — answers one typed question,
`same`, `different` or `insufficient`, over both entities' names, profile summaries,
salient facts, source claims and any facts that relate them to each other. The answer
carries a probability per option. Only `same` at or above the pair's merge bar can
merge. The bar is lower for two entities with the same canonical name, where the
question is whether one name was split, than for two different names, where related
things are easily mistaken for one (D172; D166 design §8.1).
`different` above its threshold records a cannot-link that stands while its verdict does
(threshold met under the same verdict key, both profiles unchanged, both entities active;
D166 design §2); everything else waits.

Why not cluster profile vectors (the earlier D21 design, HAC with a cosine cut)? A profile
embedding describes what an entity is *about*. Two closely related but distinct
entities — "Caroline" and "Caroline's support group", or an API endpoint and the service
that implements it — are described by the same facts seen from both ends, so their
vectors are among the closest pairs in the registry. Measured on a hosted deployment, 12
of 15 HAC proposals were such related-but-distinct pairs. Similarity is therefore
allowed to *nominate* and never to *decide*.

**Merge only on a direct verdict.** A merge needs a `same` verdict between the two
current roots themselves, on their current profiles. A~B and B~C never merge A with C.
Merges are star-shaped: in each run, the merge-worthy pairs are grouped into connected
components, and each component makes at most one merge, always into its oldest root (its
anchor). Fragments therefore join one survivor one at a time, and every later comparison
is made against that survivor as it now is. Merging disjoint pairs in parallel would build
a balanced tree of mid-sized entities whose final merge looks like two large entities
meeting, which the guards below refuse.

**Cap runaway groups.** Auto-merge is refused when **both** the survivor's closure and the
absorbed root's closure already hold more than a size limit (starting 50 entities): fusing
two large accumulated groups is the signature of a systematic error, and the pair stays
separate as a recorded guard refusal unless it clears the stricter calibrated bar (D166). A closure that grows by absorbing small fragments one direct verdict at a
time is not limited, because recognition may legitimately leave many fragments of one
widely mentioned referent (D167).

**Converge from what changed, independent of arrival order.** When a document adds
facts, we do **not** re-check the whole registry. The profile refresher records each
active entity whose published profile actually changed in a durable needs-check set;
a periodic work-ledger job drains that set. Order independence comes from the trigger:
whichever of two duplicates gains evidence later is re-checked against the other with
both current profiles, so the same pair is judged on the same evidence whichever document
arrived first. (Which entity a *mention* is attached to is recognition's decision, §3,
not convergence's.)

**Remember every verdict.** Each verdict is stored under a key made of both entities'
profile input hashes, the Jev model, the question version and the state configuration.
A pair is asked again only when one of those changes, so the job can run often and an
unchanged registry costs nothing. Ingestion stages run no identity work at all, and an
idle deployment enqueues no job.

**Keep every merge reversible.** Because over-merges are catastrophic *and* inevitable at scale,
every merge must be undoable. Three mechanisms, all in Postgres (the single authority, D6):
- resolution decisions are **append-only** — a better decision *supersedes* the old one
  (`superseded_by`); nothing is overwritten, so the full history survives;
- each merge records a **"before" snapshot** of which mentions belonged to which entity
  (`merge_events.pre_merge_membership_snapshot`) — to un-merge, replay the snapshot;
- a merge is a **redirect, not a deletion** (`merged_into`): the absorbed entity keeps its ID,
  pointing at the survivor (Wikidata-style), so undoing is just removing the redirect.

No OSS ER system (Splink, dedupe, Zingg, Graphiti) ships un-merge, so building it is genuinely
ours to do. A merge or un-merge rewrites the stored survivor mapping in its own transaction
([D181](entity_survivor_mapping_design.md)), and live graph views read that mapping, so
merge/un-merge visibility needs no secondary rebuild. The redirects stay the authority.

**Distrust promiscuous signals — but decide, never demote (D103).** Some signals look
identifying but aren't — `info@company.com`, a placeholder, a very common name. Senzing's
insight is that a string linking to *many* distinct entities has shown it is **generic, not
identifying**. We do not act on that at the blocking stage. A shipped guard that down-weighted
such lemmas ranked them **ahead of match score**, and its counter counted entity rows rather
than people — so the second row D95 deliberately mints for one real person read as proof the
name was generic. The concern is now carried by the mechanisms that adjudicate identity: T3
profile evidence, T4's calibrated threshold (D167), and convergence's pair verdicts.

**Blast-radius rule.** A merge's *blast radius* is how much it would affect if wrong — roughly the
combined size/connectedness of the two entities (their mention counts + graph degree); it
is recorded on every merge event. Wrongly merging two *hubs* is the worst case of all; for
the automatic decision a hub is an entity whose evidence spans many independent documents,
so when **both** entities are mentioned in more than a few documents (starting 3), and
they are not two entities with the same canonical name as defined below, the pair
merges only above a higher, separately calibrated bar (`guarded_merge_accept`, unset — so
no such merge — until its calibration passes) and otherwise stays separate, with the
refusal recorded (D166). Mention count is not the test, because one long conversation can mention
a single-session fragment a hundred times. A large entity absorbing a fragment confined to
one document — a main "Caroline" and a session's "Caro" — is not a
hub merge and may proceed automatically. Two entities with the same canonical name
(equal and not empty in the resolver's match form;
[D166 design §2](periodic_identity_convergence_design.md#2-vocabulary)) are
not subject to this rule (D172): conservative recognition splits one name into
fragments that each pass the document count before the merge job compares them, so
the rule would keep apart exactly the entities the job exists to join. They merge at
their own bar, and the risk of joining two different things that share a name and
both span several documents is accepted and stated in the
[D166 design §8.2 rule 3](periodic_identity_convergence_design.md#82-merges-direct-one-step-at-a-time-guarded).
The limit on merging two large groups of already merged entities applies to every pair.

**Reversal is explicit.** An applied merge is never split automatically. An explicit
unmerge (HTTP, CLI or MCP, by an agent or a person) replays the merge's snapshot and records
an explicit cannot-link between its survivor and absorbed entity; a "keep apart" pair
decision records an explicit cannot-link between the two named entities, and when they are
already one merged entity it is refused (`already_merged`), naming the merges on the path
between them so the caller unmerges the one it chooses (D166 design §8.4). Either way the
job does not re-merge what was undone, and the newest explicit decision wins over every
automatic one.

**Merged facts are not consolidated.** A merge only redirects the absorbed entity; facts
the two sides had before it stay as adjudicated, so a survivor can show a duplicate fact
twice or an old open state beside a newer one. Evidence arriving after the merge is placed
against the whole merged closure (D166 design §14).

Auto-merge is on by default: recognition is allowed to split when unsure (D167) precisely
because this process merges later.

## 7. Governance — predicate promotion

A periodic job reviews frequent `other:<freetext>` predicates and either maps them to an
existing predicate or promotes them to a scope extension / the core. Promotion = inserting/
retyping rows; live graph views observe retyping immediately. **The one expensive
operation is *splitting* a heavily-used predicate** (D15 flags it; D7 retro-clean does not cover
splits cleanly) — hence start strict with a small core. *(Open: the promotion workflow owner +
the split cost are under-researched — registry SYNTHESIS G5.)*

## 8. Review tooling (D24, D108, D166)

The engine keeps a thin review queue in PostgreSQL (`review_queue`). Each item is a
proposal with a status and a verdict; a resolved item's result is a reversible,
provenance-stamped row — for the historical identity items, in `resolution_decisions` or
`merge_events`. Items are ranked by
`expected_impact = blast_radius × (1 − confidence)`. Adjudication of facts is autonomous
(D3/D43/D107); D108 deleted the general `remember review` CLI, and no surface exposes
fact-review items to humans.

Identity has no review path either (D166, amended 2026-12-02): the convergence job decides
every pair itself, records each outcome on its pair decision row, and writes no review
item; setup retires the queue's remaining `merge_cluster` items and unmerge's ripple
`split_cluster` items (reason `unmerge_supersession_ripple`), which unmerge no longer
writes. What stays reachable is
the ability to correct it:

- **Explicit decisions.** A minimal identity surface — HTTP, `remember identity …`, MCP
  and both SDKs — lists recent merges, unmerges one, and records an explicit pair decision
  (merge, or keep apart)
  ([design §10.1](periodic_identity_convergence_design.md#101-agent-surface-d136-d141-d154)).
  Each is recorded as `decided_by = human` — the stored label for an explicit decision,
  with no attribution of the caller; the newest
  explicit decision wins, and automatic decisions never overwrite one. Every action
  appends a reversible record.

## 9. Scale & schema (D23)

- The D94-amended partition estate has exactly eight parents (schema §12). Six append-only tables use
  monthly RANGE children managed by `pg_partman`: `mentions(created_at)`,
  `resolution_decisions(decided_at)`, `chunks(created_at)`, `chunk_claims(created_at)`,
  `claim_extraction_decisions(decided_at)`, and
  `testimony_currency_events(occurred_at)`. Claims are non-partitioned so the
  current-testimony BM25/HNSW corpus has global ranking statistics without a
  mirror table. Two evidence joins use 64 static,
  migration-created HASH children: `relation_evidence` by `relation_id`, with PRIMARY KEY
  (`relation_id`, `claim_id`), and `observation_evidence` by `observation_id`, with PRIMARY KEY
  (`observation_id`, `claim_id`). The HASH count of 64 is a measured starting point. These hot
  tables are btree-only to cap write amplification and are never fuzzy-scanned.
- Do **not** partition `entities`/`aliases` (≤10⁷, the blocking targets). GIN `gin_trgm_ops` +
  GIN `daitch_mokotoff` blocking stays single-column because each deployment has its own
  Postgres instance/schema (D68): `ix_entities_name_trgm` on
  `entities USING gin (normalized_name gin_trgm_ops)`, `ix_aliases_lemma_trgm` on
  `aliases USING gin (normalized_lemma gin_trgm_ops)`, and `ix_aliases_lemma_dm` on
  `aliases USING gin (daitch_mokotoff(normalized_lemma))`. The alias key is
  `normalized_lemma`. Keep the btree composite `(subject_entity_id, predicate[, object])` on
  `relations`; `btree_gin` is not required.
- T0–T2 in PostgreSQL authority tables; the current T3 profile embedding lives
  on the canonical entity/profile row and is indexed privately (D94). The
  derived vector columns remain outside the public authority surface.
- **Row counts are sized against full extraction** (there is no value gate — D25); size the
  load-test against *ungated* volume.

## 10. Quality & evaluation (D22, O6)

- **Golden EVAL set** (unbiased, human-adjudicated): ~200 pairs/type (~100 hard positives incl.
  synthetic father/son/inflection/married-name + ~100 hard negatives; ~400/type for
  auto-merge-critical types); blocking-stratified positive over-sampling; **Wilson** CIs near
  p≈1. Held strictly separate from any future training set.
- **Per-tier metrics**, canary regression re-run per `resolver_version`.
- **Continuous health metrics:** cluster-size distribution (emerging giant cluster = over-merge),
  singleton rate per type (under-merge), unresolved-mention rate, explicit corrections (unmerges
  and keep-apart decisions) per merge,
  alias-per-entity growth; for D166 identity convergence, needs-check set size and oldest age,
  merges and cannot-links per run, share of `insufficient` verdicts, and outcomes by kind
  (including guard-merged and guard-refused pairs by guard).
- **Identity-verdict calibration (D166):** the Jev merge and cannot-link thresholds are chosen
  on human-labelled entity pairs (Wilson lower bounds on precision of `same` and `different`),
  recorded with the served model and question version, and re-measured when either changes
  ([design §11](periodic_identity_convergence_design.md#11-calibration-d22)).
- **Reversibility is an invariant:** any automated decision must be undoable by replaying lineage
  or by explicit unmerge; what an undo cannot restore is left as decided, not queued for review —
  cross-identity supersessions stay closed (D166).

## 11. Open spikes (do before committing numbers)

1. **Golden-set labeling without circularity** — LLM-propose / human-verify loop; the denominator
   trap (recall needs ~370 true-positive pairs).
2. **LLM canonical-form consistency on inflected proper nouns + D-M phonetic recall** on declined names (no end-to-end
   Czech ER benchmark exists).
3. **Un-merge → bi-temporal supersession ripple** — relation validity windows closed across a
   merged identity are not re-adjudicated on un-merge: D166 leaves them as decided, with no
   record and no review item. Measure how often such a kept closure is wrong (this is where silent supersession failure lives; coordinate
   with E2 Selection's change-of-state never-drop safeguard, D25/D35).
4. **Scale load-test** real mentions-per-doc, GIN index sizes, monthly RANGE cadence, static HASH
   child count (64 is the starting point), and streaming throughput on a corpus slice (sized
   against full extraction — there is no value gate, D25).
5. **Predicate-promotion workflow + split cost** (G5).

## References
Decisions: D4, D5, D6, D7, D8, D9, D11, D15, D16, **D17–D24** (`decisions.md`). Analysis:
`plan/analysis/entity_registry.md`, `plan/analysis/registry_research/` (R1–R10, verify/,
SYNTHESIS.md). Concepts: `plan/analysis/concepts.md`.
