# Planning corpus

Requirements describe what the engine must do in `requirements/`. Accepted
architecture lives in `designs/`; research in `analysis/` is non-binding.
`plans/` owns build order. The canonical numbered authority log is
[decisions.md](../decisions.md). Design acceptance does not establish shipped behavior.

For schema upgrades while the previous release serves, see
[migration compatibility in §6.1](designs/packaging_distribution_design.md#61-migration-compatibility)
and [D160](../decisions.md#d160-keep-the-previous-release-working-through-migrations).
[D161](../decisions.md#d161-release-corpus-read-transactions-before-object-io-and-retry-contended-migrations)
covers lock timeouts, migration retries and the corpus worker's connection lifetime.

For package and release identity, start with [D108's unified distribution
design](designs/unified_remember_distribution_design.md). The
[release-identity analysis](analysis/remember_release_identity_and_pypi_retirement.md)
explains why GitHub preserves the `remember-stack` history while public Python
releases expose only `remember`, and why the retired PyPI name is archived
rather than deleted.

For credentials and client surfaces — the one signed key, the shared
`remember.mcp_tools` catalogue, the `project` routing argument, `remember mcp`
engine and bridge modes, `remember setup`, and the perimeter's signed-key
contract — start with [D136's design](designs/one_key_client_surfaces_design.md)
and its [analysis](analysis/one_key_client_surfaces_analysis.md). It amends the
credential and login parts of D92/D108.

For how `remember ingest` and both SDKs send a file over 100,000,000 bytes —
the host's large-file upload, bounded part concurrency, which requests repeat,
abort and progress — see [D183's design](designs/large_file_client_upload_design.md),
its [analysis](analysis/large_file_client_uploads.md) and the unchosen
[lineage and tags proposal](proposals/large_upload_lineage_and_tags.md).

For the temporal program, start with [D118 mutable fact windows](designs/mutable_fact_windows_design.md)
and the [implementation sequence](plans/temporal_clocks.md). The
[analysis](analysis/lean_mutable_fact_windows.md) explains the independent audits
and rejected alternatives. PR #384 withdraws the old incomplete implementation;
this design does not claim that the replacement runtime ships.

For the processing improvements, see [D120 clear prompts](designs/processing_prompt_clarity_design.md),
[D121 concise evidence](designs/concise_adjudication_inputs_design.md),
[D122 document references](designs/document_reference_context_design.md) and
[D123 contextual nomination](designs/contextual_fact_nomination_design.md).
The [analysis](analysis/lean_processing_contracts.md) explains the costs and
alternatives; the [delivery plan](plans/lean_processing_delivery.md) coordinates
these with D119 multi-span extraction in PR #400. Grouped adjudication remains
an [unchosen proposal](../design/proposals/grouped_fact_adjudication.md).

D107's [canonical arithmetic and extraction](designs/temporal_clocks_design.md)
remain applicable. Its other fact-time rules and the D110–D113 framework are
superseded by D118's explicit authority map. Their documents and SQL remain
marked as historical artifacts; the [PostgreSQL design](designs/postgres_schema_design.md)
no longer incorporates the withdrawn DDL.

For coherent claims and distributed source evidence, start with
[D119 multi-span extraction](designs/multi_span_claim_extraction_design.md).
The [analysis](analysis/multi_span_claim_extraction.md) explains the LoCoMo
findings and reuse constraints. Implementation is not implied by design acceptance.

For which file formats the engine accepts and what it produces from each — the format
registry, full/profile/card postures and extraction eligibility — see
[D133 format conversion](designs/format_conversion_design.md), with D139's
**OCR on every accepted PDF page** in
[the workspace family design](designs/workspace_formats_design.md#7-office-pdf-email-and-notebook-details);
for finding files and
filtering by author or date, [D134 document metadata and search](designs/document_metadata_and_search_design.md).
For the tag registry, caller-assigned tags on documents (`project:…`, `kind:…`) and
filtering every read — including the context operations — by them, see
[D156 document tags](designs/document_tags_design.md), its
[analysis](analysis/document_tags_analysis.md) and [delivery order](plans/document_tags.md).
[D174](../decisions.md#d174-surface-document-provenance-to-entity-recognition-identity-convergence-and-fact-adjudication)
amends D156 §3.4 so T4 recognition, D166 identity convergence (on cache misses)
and fact adjudication read current lineage tags alongside document
`source_kind`, `title`, `location` and `authors` (excluding `ingest_principals`)
while keeping E0/E1/E2 reuse keys untouched and tag writes job-free; see its
[analysis](analysis/source_metadata_in_adjudication.md).
Automatic tagging is the unchosen
[classification rules proposal](proposals/tag_classification_rules.md).
The families actually shipped for workspaces, and how they serve coding agents, are
[D138 workspace formats](designs/workspace_formats_design.md).
The [analysis](analysis/format_coverage_and_conversion_architecture.md) records the
current coverage and rejected alternatives; the
[delivery order](plans/format_coverage_delivery.md) sequences the work.

For entity identity at ingestion time — how a mention is recognized as an
existing entity or a new one — start with
[entity identity §3](designs/entity_identity_and_retrieval_design.md#3-identity-cascade-amends-d17-t0-as-verdict).
[D167](../decisions.md#d167-conservative-recognition-split-early-merge-late)
makes recognition split early (mint when unsure, with a calibrated Jev T4)
and relies on D166's periodic convergence to merge late; see its
[analysis](analysis/conservative_recognition_split_early_merge_late.md) and
[delivery order](plans/conservative_recognition.md). The
[2026-12-07 before/after evaluation](analysis/d166_d167_before_after_evaluation_20261206.md)
measures both changes on LoCoMo `conv-42` and on a private brain corpus.

For how reads resolve merged entities to their survivors, see
[D181 stored entity survivors](designs/entity_survivor_mapping_design.md) and the
[indexed membership analysis](analysis/indexed_current_entity_membership.md).

For conversational anaphora and question-affirmation resolution across dialogue turns,
see [D131 cross-turn conversational anaphora extraction](designs/cross_turn_conversational_anaphora_extraction_design.md)
and the [analysis](analysis/cross_turn_conversational_anaphora_analysis.md).

For the customer corpus mount — type-first document folders containing copied originals
and reader derivatives, idempotent publication, stable handles and per-document erasure —
start with [D155 in E0 §§5–7](designs/e0_files_design.md#5-mounting--the-corpus-is-the-customer-filesystem),
its [analysis](analysis/corpus_document_folders.md) and
[implementation order](plans/corpus_document_folders.md). This is an accepted
design amendment, not a claim that the replacement or mount wrapper ships.

For byte-authoritative ingest MIME and explicit classes on every object write,
see [D132 in the E0 file design](designs/e0_files_design.md#2-storage-layout--object-storage-holds-bodies-postgres-holds-the-index)
and the [analysis](analysis/content_detection_and_object_classes_20260923.md).

For removing a document through the API, SDK, CLI or MCP, see D159's
[archive and forget design](designs/archive_and_forget_design.md) and its
[analysis](analysis/archive_and_forget.md): archive ends the document's testimony and keeps it
as history (the cascade is in the
[evidence lifecycle design §8](designs/evidence_lifecycle_design.md#8-archive-and-forget--removing-a-documents-contribution-uniformly)),
and forget erases it.

For documents whose versions are in force for declared periods (policies, price
lists, standards editions, contract amendments, statutes), stable section keys,
reading text as of a date, and section-level cross-references that are pinned or
floating, start with [D140's design](designs/effective_time_and_section_references_design.md)
and its [analysis](analysis/version_effective_time_and_section_references.md); the
[delivery plan](plans/effective_time_and_section_references.md) says which parts ship
together. It also makes D56's version reuse hold for dated versions (text origin time).

For the sole supported server major, see [D157](../decisions.md#d157-postgresql-18-is-the-reference-server),
its [analysis](analysis/postgres18_reference_server.md) and
[graph runtime contract](designs/p2_graph_design.md#9-postgresql-18-and-extension-posture).

For why ranked search must use its indexes, how it keeps eligibility exact and
reports every early stop, and how semantic recall is measured, start with [D142 in the P1 search design](designs/postgres_p1_search_projection_design.md#8-query-and-filtering-contract),
its [analysis](analysis/index_driven_ranked_search.md), the unchosen
[distinct-text index proposal](proposals/distinct_text_search_index.md) and the
[delivery plan](plans/index_driven_ranked_search.md).

For why every supported read must do work proportional to the page rather than to
the deployment, which derived values are stored at write time and under what contract,
the engine-owned workload catalog and the synthetic growth gate, start with
[D180's read performance design](designs/read_performance_design.md), its
[analysis](analysis/read_performance_growth_policy.md) and
[delivery order](plans/read_performance.md). It amends D149's and D153's scaling stance
and clarifies D89.

For measured SQL-plan amplification during the full LoCoMo campaign, why the
affected scoped searches bypass continuation, and a non-binding comparison of
filter-first ranking with indexed broad search, see the
[reliability investigation](analysis/retrieval_filtering_reliability_20261112.md).
The [D153 shared-eligibility design](designs/shared_retrieval_eligibility_design.md)
was approved by Claude Opus; its [delivery plan](plans/shared_retrieval_eligibility.md)
tracks implementation and qualification separately.

For the full TypeScript counterpart, see [D141 TypeScript client](designs/typescript_client_design.md),
[analysis](analysis/typescript_client_parity.md), the [normative parity inventory](designs/typescript_client_parity.json)
and [delivery gates](plans/typescript_client.md). CLI/MCP are separate package boundaries.

For configurable context result counts, automatic fourfold candidate overfetch,
and the separate full LoCoMo retrieval budget, start with
[context operations](designs/open_query_space_design.md#31-platform-operations)
and the [retrieval-depth analysis](analysis/configurable_context_retrieval_20261022.md).

For concurrent fact projection without a project-wide embedding mutex, see
[PostgreSQL P1 §7.1](designs/postgres_p1_search_projection_design.md#71-concurrent-fact-labeling-and-embedding)
and the [coordination/reuse analysis](analysis/fact_label_concurrency_20261111.md).

For the unpublished historical LoCoMo branch, its superseding PRs and the
general dialogue/attachment instructions carried into Full-v43, see the
[branch audit](analysis/locomo_unpublished_branch_audit_20261111.md). The
[benchmark design](designs/locomo_benchmark_design.md) is the current contract;
the old accumulated development score is not a result for the current profile.

To switch the claims or facts layer off for a deployment, narrow a request to some layers, or
understand how a layer switched on later is backfilled without re-paying for unchanged text,
start with [D143's processing layers design](designs/processing_layers_design.md) and its
[analysis](analysis/processing_layer_toggles.md). For separately authorized one-way managed
upgrades from sources-only to full processing without mutating original receipts or repeating
source work, see [D184's managed layer upgrade design](designs/managed_layer_upgrade_design.md)
and its [analysis](analysis/managed_layer_upgrade_analysis.md).

For parallel ingestion without repeating completed identity decisions when
profiles are enriched, see [D151's commit contract](designs/entity_identity_and_retrieval_design.md#332-parallel-resolution-commits-a-match-against-its-decision-snapshot-d151)
and the [alternatives analysis](analysis/parallel_identity_resolution.md).
[D171](../decisions.md#d171-one-entity-per-document-and-name) adds the rule
that keeps **one entity per document and name** under that parallelism: see
[entity identity §3.1.2](designs/entity_identity_and_retrieval_design.md#312-document-local-t0-anchor-d102-amended-by-d167)
and its [analysis](analysis/one_entity_per_document_and_name.md).

For the non-binding retained-resource inventory and independent storage
admission investigation, see [the analysis](analysis/storage_classification_and_admission.md)
and [candidate contract](proposals/storage_mutation_capture_contract.md). Neither
changes accepted billing policy or establishes a shipped capture capability.

For engine-owned retained-resource classification, native/provider capture
matching and exact storage evidence acknowledgement, see the
[consumer contract](designs/storage_capture_consumer_design.md) and its
[analysis](analysis/storage_capture_consumer_20261111.md). It extends D61's
substrate evidence boundary without adopting the broader financial-permission
proposal or claiming that capture is implemented or qualified.
[D173](../decisions.md#d173-a-forgotten-document-leaves-nothing-a-storage-capture-must-match)
states what a capture does with what a forget leaves: see
[§4.1](designs/storage_capture_consumer_design.md#41-a-capture-during-and-after-a-forget)
and its [analysis](analysis/storage_capture_after_forget_20261208.md).

For the shared browse, ranked-result and SQL pagination contracts, see
[D154](../decisions.md#d154-one-pagination-contract-browse-lists-page-ranked-results-disclose-sql-caps-refuse-silence),
the [retrieval envelope](designs/retrieval_design.md#5-the-response-envelope--the-contract-is-the-answers-self-account-d49),
and the [review corrections analysis](analysis/pagination_review_20261113.md).

For concrete answer values and bounded source-chunk continuation, see the
[consumption contract](designs/retrieval_design.md#8-the-consumption-skill--a-shipped-versioned-deliverable-d51)
and [evidence-fidelity analysis](analysis/evidence_fidelity_20261113.md). That
analysis also records the unresolved extractor-generation/text-origin coupling;
no date-reuse correction is claimed.

For bounded legible identity labels in image observations, with independent OCR
and explicit cache/downstream costs, see [media §2](designs/media_design.md#2-converter-routes-extends-the-d38-router-table)
and the [visual-label analysis](analysis/visual_identity_text_20261113.md).

For batched profile refresh (all-targets batched prepare with per-64-text-batch
durable commits), GIN-indexed neighborhood gather, matching partial salience
indexes on `observations` and `relations` (built and swapped concurrently), and
batched neighborhood attestation, see
[D164's design](designs/bounded_profile_convergence_design.md) and its
[analysis](analysis/bounded_profile_convergence_analysis.md). Its neighborhood half is
superseded by D166 below, and the cross-task ledger continuation
[proposal](proposals/ledger_continued_profile_convergence.md) is withdrawn.

For post-hoc entity identity convergence — the needs-identity-check set written when a
profile changes, the periodic `converge_identities` job, spelling and profile-vector
nomination, Jev `same` / `different` / `insufficient` pair verdicts, the pair decision
log, merge guards, the minimal identity surface
(list and undo merges, record explicit pair decisions), calibration and the LoCoMo settlement
step — start with
[D166's design](designs/periodic_identity_convergence_design.md), its
[analysis](analysis/periodic_identity_convergence_analysis.md) and
[delivery order](plans/periodic_identity_convergence.md). Recognition (the T0–T4
cascade) is unchanged by it.
[D172](../decisions.md#d172-same-name-pairs-their-own-merge-bar-no-hub-guard-one-order-to-refuse)
gives two entities with the same name their own, lower merge bar, exempts them from
the hub guard, asks the second record order only after a first `same`, and ranks
equally similar spelling candidates oldest first; its
evidence and alternatives are in the
[same-name merge bar analysis](analysis/same_name_merge_bar.md).
[D174](../decisions.md#d174-surface-document-provenance-to-entity-recognition-identity-convergence-and-fact-adjudication)
surfaces bounded document provenance (`source_kind`, `title`, `location`, `tags`,
`authors`, `date`; excluding `ingest_principals`) to T4 recognition, D166 identity
convergence and D118/D121/D126 fact adjudication while leaving E2 extraction
unchanged; see its [analysis](analysis/source_metadata_in_adjudication.md).
[D175](../decisions.md#d175-decision-api-only-adjudication) removes the legacy
generative fact-adjudication prompt path (`engine="prompt"`, `fallback_to_prompt`,
`REMEMBERSTACK_FACT_MODEL`, `fact-prompt-v1`/`fact-prompt-v2`) and retired
`ObservationAdjudicator` / `eval/contradiction.py` while keeping `SystemOnePort`
(`TypeSafeSystemOneClient` primary and opt-in `OpenAIDecisionsClient`
availability backup) as the sole adjudication engine, simplifying D174 and
decoupling D140's generative `FactWindowReviewer` onto
`REMEMBERSTACK_E3_NORMALIZE_MODEL`; see
[System One fact adjudication](designs/jev_adjudication_design.md) and its
[analysis](analysis/decision_api_only_adjudication.md).
[D176](../decisions.md#d176-remove-t3-auto-accept-in-entity-recognition-decision-api-only-matching)
removes T3 auto-accept (`t3_accept` / `t3_match`) after D174's paid D22
calibration caught a cross-container T3 canary bypass, routing every
recognition snapshot that reaches inference under D171 to provenance-aware Jev
T4 (`resolver-2026.12d`, T3 ranking only) and pinning unpublished
`RS-LoCoMo-Full-v50` to OpenRouter System One routing.

For classifying transient S3/object-store failures without re-enabling automatic
boto retries (`ObjectStoreUnavailableError`, HTTP 503 with retryable structured
envelope, D158 single-record logging, and worker dependency-outage backoff), see
[D165's design](designs/object_store_unavailable_design.md).

For per-file processing levels (`files_only`, `sources`, `full`), deployment layer ceilings,
managed storage-only admission, O(1) partial-coverage search boundary disclosure, and explicit
per-version promotion, see [D185's design](designs/file_processing_levels_design.md).
