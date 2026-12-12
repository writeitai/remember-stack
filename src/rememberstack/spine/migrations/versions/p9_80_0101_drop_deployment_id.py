"""D182: data rows carry no ``deployment_id``; only the ``deployments`` row does.

One database holds one deployment (D68), so the column repeated one constant
on every row, key and index. This revision removes it from every table except
``deployments``, which it limits to one row, and keeps every row:

1. lock ``deployments`` and every changed table against writes, then refuse
   a database with more than one ``deployments`` row, or with a data
   row whose ``deployment_id`` is not that row's (not every table had a
   foreign key proving it);
2. record the owner and grants of the views and functions that read the
   column, then drop them (views dependents first);
3. drop every foreign key that includes the column, then the column itself,
   which drops the primary keys, unique keys and indexes that contain it
   (on a partitioned table the drop reaches every partition);
4. key the five one-row state tables by ``singleton``;
5. recreate the keys, indexes and foreign keys without the column, from the
   explicit statements below. They were generated from the catalog at
   ``p9_75_0096`` and checked against ``p9_79_0100``, whose only differences
   are D181's ``entity_survivors`` keys and survivor functions and views
   (``p9_76_0097`` adds only an expression index that does not name the
   column). A unique key whose remaining columns equal the primary key is not
   recreated: ``UNIQUE (deployment_id, doc_id)`` was only the target of
   composite foreign keys, which now reference ``PRIMARY KEY (doc_id)``.
   Foreign keys that only pointed at ``deployments`` are not recreated. An
   index on ``deployment_id`` alone under a predicate now indexes the primary
   key under the same predicate;
6. recreate the functions and views without the column and restore the
   recorded owners and grants.

The view DDL below is the authored source of every ``memory_v1`` view and of
the private helpers they read; the query-space manifest reads it. The
downgrade refuses: recovery is a restore from a backup taken before the
upgrade.
"""

from collections.abc import Sequence
from typing import Final

from alembic import op
from sqlalchemy import Connection
from sqlalchemy import text

from rememberstack.spine.migrations._helpers import apply_ddl
from rememberstack.spine.migrations._helpers import apply_view_ddl
from rememberstack.spine.migrations._helpers import set_comment

revision: str = "p9_80_0101"
down_revision: str | None = "p9_79_0100"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SINGLETON_TABLES: Final = (
    "deployment_processing_layers",
    "identity_convergence_generations",
    "perimeter_state",
    "saved_query_registry_state",
    "surface_cost_meter_state",
)
"""Tables that hold one row of deployment-level state, keyed by ``singleton``."""

_DROPPED_VIEWS: Final = (
    "rememberstack_graph_internal.relations_current",
    "rememberstack_graph_internal.relations_history",
    "rememberstack_graph_internal.entities_live",
    "rememberstack_graph_internal.documents_live",
    "rememberstack_graph_internal.crossrefs_live",
    "memory_v1.testimony_currency_events_visible",
    "memory_v1.tags_current",
    "memory_v1.page_evidence_visible",
    "memory_v1.identity_events_visible",
    "memory_v1.mentions_live",
    "memory_v1.graph_edges_visible_history",
    "memory_v1.graph_edges_current",
    "memory_v1.fact_claim_evidence_live",
    "memory_v1.evidence_lineage",
    "memory_v1.entity_aliases_current",
    "memory_v1.document_tags_live",
    "memory_v1.document_effective_periods_live",
    "memory_v1.document_crossrefs_live",
    "memory_v1.contradiction_members_current",
    "memory_v1.facts_current",
    "memory_v1.facts_visible_history",
    "memory_v1.claims_canonical",
    "memory_v1.claim_occurrences_live",
    "memory_v1.chunks_all_versions_live",
    "memory_v1.changes_visible",
    "memory_v1.pages_live",
    "public.v_memory_page_citation_visible",
    "public.v_memory_fact_visible",
    "memory_v1.entities_current",
    "memory_v1.entity_document_mentions",
    "public.v_memory_mention_current_content",
    "memory_v1.chunks_live",
    "memory_v1.sections_live",
    "public.v_memory_fact_source_qualified",
    "public.v_memory_evidence_lineage_live",
    "public.v_memory_fact_claim_live",
    "memory_v1.claims_live",
    "public.v_memory_claim_history_by_id",
    "public.v_memory_claim_carried_periodised",
    "memory_v1.claims_visible_history",
    "memory_v1.documents_live",
    "memory_v1.document_versions_visible",
    "public.v_graph_survivor",
    "public.v_memory_entity_survivor",
    "public.v_cost_receipts",
)
"""Every view that read the column, and every view built on one, dependents first."""

_DROPPED_FUNCTIONS: Final = (
    "memory_v1.effective_intervals(uuid, uuid[], timestamptz)",
    "memory_v1.fact_in_scope_support(uuid, text, uuid, text, timestamptz, timestamptz, timestamptz, timestamptz, timestamptz)",
    "memory_v1.facts_as_of(timestamptz, timestamptz, integer)",
    "memory_v1.graph_citation_path(uuid, uuid, uuid, integer, integer, integer, integer, integer)",
    "memory_v1.graph_neighborhood(uuid, uuid, integer, text[], timestamptz, timestamptz, integer, integer, integer, integer)",
    "memory_v1.graph_path(uuid, uuid, uuid, integer, text[], timestamptz, timestamptz, integer, integer, integer, integer)",
    "memory_v1.versions_in_scope(uuid, text, timestamptz, timestamptz, timestamptz, timestamptz, timestamptz, uuid[])",
    "public.document_effective_intervals_at(uuid, uuid[], timestamptz)",
    "public.document_periodised_at(uuid, uuid, timestamptz)",
    "public.refresh_document_version_scope(uuid, uuid)",
    "public.upsert_document_entity_binding(uuid, uuid, text, uuid, text, uuid, timestamptz)",
    "public.entity_survivor_terminal(uuid, uuid)",
    "public.entity_survivors_expected(uuid, uuid, uuid)",
    "public.reconcile_entity_survivors(uuid, uuid, integer)",
    "public.refresh_entity_survivors(uuid, uuid)",
    "rememberstack_graph_internal.relation_evidence_in_scope(uuid, uuid, timestamptz, timestamptz, timestamptz)",
)
"""Functions whose signature or result loses the column; recreated below."""

_DROPPED_NAMES: Final = frozenset(
    signature.split("(", 1)[0] for signature in _DROPPED_FUNCTIONS
)

_RECREATED_FUNCTIONS: Final = (
    "memory_v1.effective_intervals",
    "memory_v1.fact_in_scope_support",
    "memory_v1.facts_as_of",
    "memory_v1.graph_citation_path",
    "memory_v1.graph_neighborhood",
    "memory_v1.graph_path",
    "memory_v1.versions_in_scope",
    "public.document_effective_intervals_at",
    "public.document_periodised_at",
    "public.document_version_scope_lineage_write",
    "public.document_version_scope_representation_write",
    "public.entity_survivor_terminal",
    "public.entity_survivors_expected",
    "public.maintain_document_entity_binding",
    "public.maintain_entity_survivors",
    "public.reconcile_entity_survivors",
    "public.refresh_document_version_scope",
    "public.refresh_entity_survivors",
    "public.saved_query_versions_reject_content_mutation",
    "public.upsert_document_entity_binding",
    "rememberstack_graph_internal.relation_evidence_in_scope",
)
"""Every function whose owner and grants are carried across the rewrite."""

_TABLES: Final = (
    "aliases",
    "application_context_bindings",
    "assured_operations",
    "canary_cases",
    "chunk_claims",
    "chunk_search",
    "chunks",
    "claim_extraction_decisions",
    "claims",
    "connector_sync_cycles",
    "content_objects",
    "cost_ledger",
    "deployment_extension_packs",
    "deployment_processing_layers",
    "document_crossrefs",
    "document_effective_periods",
    "document_effective_time_events",
    "document_entity_bindings",
    "document_metadata",
    "document_names",
    "document_people",
    "document_reference_generations",
    "document_representations",
    "document_sections",
    "document_skeleton_checks",
    "document_structure_generations",
    "document_tags",
    "document_version_scope",
    "document_versions",
    "documents",
    "entities",
    "entity_survivors",
    "entity_types",
    "eval_runs",
    "fact_applications",
    "fact_window_review_attempts",
    "forgets",
    "golden_claim_labels",
    "golden_pairs",
    "grounding_audits",
    "identity_check_requests",
    "identity_convergence_generations",
    "identity_pair_verdicts",
    "ingest_principals",
    "knowledge_artifact_evidence",
    "knowledge_artifacts",
    "knowledge_compilations",
    "knowledge_dispatches",
    "knowledge_page_rules",
    "knowledge_page_watches",
    "knowledge_plan_decisions",
    "knowledge_plan_runs",
    "knowledge_quarantines",
    "knowledge_refresh_queue",
    "knowledge_rule_keys",
    "knowledge_subscriptions",
    "managed_ingest_measurements",
    "managed_provider_projection_facts",
    "managed_provider_projection_reuse",
    "mentions",
    "merge_events",
    "normalization_outputs",
    "normalize_observation_staging",
    "obs_flush_entity_units",
    "obs_flush_version_state",
    "observation_adjudications",
    "observation_evidence",
    "observations",
    "p1_search_channels",
    "perimeter_state",
    "pipeline_component_versions",
    "predicates",
    "processing_layer_gaps",
    "processing_state",
    "projection_snapshots",
    "relation_adjudications",
    "relation_evidence",
    "relations",
    "resolution_decisions",
    "resolution_exclusions",
    "resolver_versions",
    "review_queue",
    "saved_queries",
    "saved_query_audit",
    "saved_query_registry_state",
    "saved_query_versions",
    "scope_interests",
    "scopes",
    "selection_results",
    "surface_cost_ledger",
    "surface_cost_meter_state",
    "tags",
    "template_public_chunk_claims",
    "template_public_chunks",
    "template_public_claim_extraction_decisions",
    "template_public_mentions",
    "template_public_resolution_decisions",
    "template_public_surface_cost_ledger",
    "template_public_testimony_currency_events",
    "testimony_currency_events",
)

_DROP_FOREIGN_KEYS: Final = (
    "ALTER TABLE aliases DROP CONSTRAINT aliases_deployment_id_entity_id_fkey",
    "ALTER TABLE aliases DROP CONSTRAINT aliases_deployment_id_fkey",
    "ALTER TABLE application_context_bindings DROP CONSTRAINT application_context_bindings_deployment_id_application_id_fkey",
    "ALTER TABLE application_context_bindings DROP CONSTRAINT application_context_bindings_deployment_id_entity_id_fkey",
    "ALTER TABLE assured_operations DROP CONSTRAINT assured_operations_deployment_id_fkey",
    "ALTER TABLE canary_cases DROP CONSTRAINT canary_cases_deployment_id_fkey",
    "ALTER TABLE chunk_search DROP CONSTRAINT chunk_search_deployment_id_fkey",
    "ALTER TABLE connector_sync_cycles DROP CONSTRAINT connector_sync_cycles_deployment_id_fkey",
    "ALTER TABLE content_objects DROP CONSTRAINT content_objects_deployment_id_fkey",
    "ALTER TABLE cost_ledger DROP CONSTRAINT cost_ledger_deployment_id_fkey",
    "ALTER TABLE cost_ledger DROP CONSTRAINT cost_ledger_deployment_id_processing_id_fkey",
    "ALTER TABLE deployment_extension_packs DROP CONSTRAINT deployment_extension_packs_deployment_id_fkey",
    "ALTER TABLE deployment_processing_layers DROP CONSTRAINT deployment_processing_layers_deployment_id_fkey",
    "ALTER TABLE document_crossrefs DROP CONSTRAINT document_crossrefs_deployment_id_fkey",
    "ALTER TABLE document_crossrefs DROP CONSTRAINT document_crossrefs_deployment_id_from_doc_id_from_version__fkey",
    "ALTER TABLE document_crossrefs DROP CONSTRAINT document_crossrefs_deployment_id_from_version_id_generatio_fkey",
    "ALTER TABLE document_crossrefs DROP CONSTRAINT document_crossrefs_deployment_id_to_doc_id_fkey",
    "ALTER TABLE document_effective_periods DROP CONSTRAINT document_effective_periods_deployment_id_doc_id_version_id_fkey",
    "ALTER TABLE document_effective_periods DROP CONSTRAINT document_effective_periods_deployment_id_fkey",
    "ALTER TABLE document_effective_time_events DROP CONSTRAINT document_effective_time_events_deployment_id_doc_id_fkey",
    "ALTER TABLE document_effective_time_events DROP CONSTRAINT document_effective_time_events_deployment_id_fkey",
    "ALTER TABLE document_entity_bindings DROP CONSTRAINT document_entity_bindings_deployment_id_doc_id_fkey",
    "ALTER TABLE document_entity_bindings DROP CONSTRAINT document_entity_bindings_deployment_id_entity_id_fkey",
    "ALTER TABLE document_metadata DROP CONSTRAINT document_metadata_deployment_id_version_id_fkey",
    "ALTER TABLE document_names DROP CONSTRAINT document_names_deployment_id_version_id_fkey",
    "ALTER TABLE document_people DROP CONSTRAINT document_people_deployment_id_version_id_fkey",
    "ALTER TABLE document_reference_generations DROP CONSTRAINT document_reference_generation_deployment_id_doc_id_version_fkey",
    "ALTER TABLE document_reference_generations DROP CONSTRAINT document_reference_generations_deployment_id_fkey",
    "ALTER TABLE document_representations DROP CONSTRAINT document_representations_deployment_id_fkey",
    "ALTER TABLE document_representations DROP CONSTRAINT document_representations_deployment_id_version_id_fkey",
    "ALTER TABLE document_sections DROP CONSTRAINT document_sections_deployment_id_doc_id_fkey",
    "ALTER TABLE document_sections DROP CONSTRAINT document_sections_deployment_id_fkey",
    "ALTER TABLE document_sections DROP CONSTRAINT document_sections_deployment_id_version_id_fkey",
    "ALTER TABLE document_skeleton_checks DROP CONSTRAINT document_skeleton_checks_deployment_id_doc_id_fkey",
    "ALTER TABLE document_skeleton_checks DROP CONSTRAINT document_skeleton_checks_deployment_id_fkey",
    "ALTER TABLE document_skeleton_checks DROP CONSTRAINT document_skeleton_checks_deployment_id_representation_id_fkey",
    "ALTER TABLE document_skeleton_checks DROP CONSTRAINT document_skeleton_checks_deployment_id_version_id_fkey",
    "ALTER TABLE document_structure_generations DROP CONSTRAINT document_structure_generation_deployment_id_representation_fkey",
    "ALTER TABLE document_structure_generations DROP CONSTRAINT document_structure_generations_deployment_id_doc_id_fkey",
    "ALTER TABLE document_structure_generations DROP CONSTRAINT document_structure_generations_deployment_id_fkey",
    "ALTER TABLE document_structure_generations DROP CONSTRAINT document_structure_generations_deployment_id_version_id_fkey",
    "ALTER TABLE document_tags DROP CONSTRAINT document_tags_deployment_id_doc_id_fkey",
    "ALTER TABLE document_tags DROP CONSTRAINT document_tags_deployment_id_tag_id_fkey",
    "ALTER TABLE document_version_scope DROP CONSTRAINT document_version_scope_deployment_id_doc_id_version_id_fkey",
    "ALTER TABLE document_version_scope DROP CONSTRAINT document_version_scope_deployment_id_fkey",
    "ALTER TABLE document_versions DROP CONSTRAINT document_versions_deployment_id_content_hash_fkey",
    "ALTER TABLE document_versions DROP CONSTRAINT document_versions_deployment_id_doc_id_fkey",
    "ALTER TABLE document_versions DROP CONSTRAINT document_versions_deployment_id_fkey",
    "ALTER TABLE document_versions DROP CONSTRAINT document_versions_deployment_id_version_id_current_represe_fkey",
    "ALTER TABLE document_versions DROP CONSTRAINT fk_document_versions_ingest_principal",
    "ALTER TABLE documents DROP CONSTRAINT documents_deployment_id_doc_id_current_version_id_fkey",
    "ALTER TABLE documents DROP CONSTRAINT documents_deployment_id_document_entity_id_fkey",
    "ALTER TABLE documents DROP CONSTRAINT documents_deployment_id_fkey",
    "ALTER TABLE entities DROP CONSTRAINT entities_deployment_id_fkey",
    "ALTER TABLE entities DROP CONSTRAINT entities_deployment_id_merged_into_fkey",
    "ALTER TABLE entity_survivors DROP CONSTRAINT entity_survivors_deployment_id_member_entity_id_fkey",
    "ALTER TABLE entity_survivors DROP CONSTRAINT entity_survivors_deployment_id_terminal_entity_id_fkey",
    "ALTER TABLE entity_types DROP CONSTRAINT entity_types_deployment_id_fkey",
    "ALTER TABLE entity_types DROP CONSTRAINT entity_types_deployment_id_parent_type_fkey",
    "ALTER TABLE entity_types DROP CONSTRAINT entity_types_deployment_id_scope_id_fkey",
    "ALTER TABLE eval_runs DROP CONSTRAINT eval_runs_deployment_id_fkey",
    "ALTER TABLE fact_applications DROP CONSTRAINT fact_applications_deployment_id_claim_id_normalizer_versio_fkey",
    "ALTER TABLE fact_applications DROP CONSTRAINT fact_applications_deployment_id_object_entity_id_fkey",
    "ALTER TABLE fact_applications DROP CONSTRAINT fact_applications_deployment_id_subject_entity_id_fkey",
    "ALTER TABLE fact_applications DROP CONSTRAINT fact_applications_deployment_id_support_observation_id_fkey",
    "ALTER TABLE fact_applications DROP CONSTRAINT fact_applications_deployment_id_support_relation_id_fkey",
    "ALTER TABLE fact_window_review_attempts DROP CONSTRAINT fact_window_review_attempts_deployment_id_fkey",
    "ALTER TABLE forgets DROP CONSTRAINT forgets_deployment_id_fkey",
    "ALTER TABLE golden_claim_labels DROP CONSTRAINT golden_claim_labels_deployment_id_fkey",
    "ALTER TABLE golden_pairs DROP CONSTRAINT golden_pairs_deployment_id_fkey",
    "ALTER TABLE grounding_audits DROP CONSTRAINT grounding_audits_deployment_id_fkey",
    "ALTER TABLE identity_check_requests DROP CONSTRAINT identity_check_requests_deployment_id_fkey",
    "ALTER TABLE identity_convergence_generations DROP CONSTRAINT identity_convergence_generations_deployment_id_fkey",
    "ALTER TABLE identity_pair_verdicts DROP CONSTRAINT identity_pair_verdicts_deployment_id_entity_id_high_fkey",
    "ALTER TABLE identity_pair_verdicts DROP CONSTRAINT identity_pair_verdicts_deployment_id_entity_id_low_fkey",
    "ALTER TABLE identity_pair_verdicts DROP CONSTRAINT identity_pair_verdicts_deployment_id_fkey",
    "ALTER TABLE ingest_principals DROP CONSTRAINT ingest_principals_deployment_id_fkey",
    "ALTER TABLE knowledge_artifact_evidence DROP CONSTRAINT knowledge_artifact_evidence_deployment_id_artifact_id_fkey",
    "ALTER TABLE knowledge_artifact_evidence DROP CONSTRAINT knowledge_artifact_evidence_deployment_id_fkey",
    "ALTER TABLE knowledge_artifact_evidence DROP CONSTRAINT knowledge_artifact_evidence_deployment_id_relation_id_fkey",
    "ALTER TABLE knowledge_artifacts DROP CONSTRAINT knowledge_artifacts_deployment_id_fkey",
    "ALTER TABLE knowledge_artifacts DROP CONSTRAINT knowledge_artifacts_deployment_id_parent_artifact_id_fkey",
    "ALTER TABLE knowledge_artifacts DROP CONSTRAINT knowledge_artifacts_deployment_id_scope_id_fkey",
    "ALTER TABLE knowledge_compilations DROP CONSTRAINT knowledge_compilations_deployment_id_artifact_id_fkey",
    "ALTER TABLE knowledge_compilations DROP CONSTRAINT knowledge_compilations_deployment_id_fkey",
    "ALTER TABLE knowledge_dispatches DROP CONSTRAINT knowledge_dispatches_deployment_id_fkey",
    "ALTER TABLE knowledge_page_rules DROP CONSTRAINT knowledge_page_rules_deployment_id_artifact_id_fkey",
    "ALTER TABLE knowledge_page_rules DROP CONSTRAINT knowledge_page_rules_deployment_id_fkey",
    "ALTER TABLE knowledge_page_watches DROP CONSTRAINT knowledge_page_watches_deployment_id_watched_artifact_id_fkey",
    "ALTER TABLE knowledge_page_watches DROP CONSTRAINT knowledge_page_watches_deployment_id_watcher_artifact_id_fkey",
    "ALTER TABLE knowledge_plan_decisions DROP CONSTRAINT knowledge_plan_decisions_deployment_id_fkey",
    "ALTER TABLE knowledge_plan_decisions DROP CONSTRAINT knowledge_plan_decisions_deployment_id_scope_id_fkey",
    "ALTER TABLE knowledge_plan_runs DROP CONSTRAINT knowledge_plan_runs_deployment_id_fkey",
    "ALTER TABLE knowledge_plan_runs DROP CONSTRAINT knowledge_plan_runs_deployment_id_scope_id_fkey",
    "ALTER TABLE knowledge_quarantines DROP CONSTRAINT knowledge_quarantines_deployment_id_artifact_id_fkey",
    "ALTER TABLE knowledge_quarantines DROP CONSTRAINT knowledge_quarantines_deployment_id_fkey",
    "ALTER TABLE knowledge_refresh_queue DROP CONSTRAINT knowledge_refresh_queue_deployment_id_artifact_id_fkey",
    "ALTER TABLE knowledge_refresh_queue DROP CONSTRAINT knowledge_refresh_queue_deployment_id_fkey",
    "ALTER TABLE knowledge_refresh_queue DROP CONSTRAINT knowledge_refresh_queue_deployment_id_scope_id_fkey",
    "ALTER TABLE knowledge_subscriptions DROP CONSTRAINT knowledge_subscriptions_deployment_id_fkey",
    "ALTER TABLE knowledge_subscriptions DROP CONSTRAINT knowledge_subscriptions_deployment_id_scope_id_fkey",
    "ALTER TABLE managed_ingest_measurements DROP CONSTRAINT managed_ingest_measurements_deployment_id_fkey",
    "ALTER TABLE managed_provider_projection_facts DROP CONSTRAINT managed_provider_projection_f_deployment_id_application_id_fkey",
    "ALTER TABLE merge_events DROP CONSTRAINT merge_events_deployment_id_absorbed_id_fkey",
    "ALTER TABLE merge_events DROP CONSTRAINT merge_events_deployment_id_fkey",
    "ALTER TABLE merge_events DROP CONSTRAINT merge_events_deployment_id_survivor_id_fkey",
    "ALTER TABLE normalization_outputs DROP CONSTRAINT normalization_outputs_deployment_id_claim_id_fkey",
    "ALTER TABLE normalize_observation_staging DROP CONSTRAINT normalize_observation_staging_deployment_id_application_id_fkey",
    "ALTER TABLE observation_adjudications DROP CONSTRAINT observation_adjudications_deployment_id_fkey",
    "ALTER TABLE observation_adjudications DROP CONSTRAINT observation_adjudications_deployment_id_observation_id_fkey",
    "ALTER TABLE observation_adjudications DROP CONSTRAINT observation_adjudications_deployment_id_related_observatio_fkey",
    "ALTER TABLE observations DROP CONSTRAINT observations_deployment_id_fkey",
    "ALTER TABLE observations DROP CONSTRAINT observations_deployment_id_subject_entity_id_fkey",
    "ALTER TABLE p1_search_channels DROP CONSTRAINT p1_search_channels_deployment_id_fkey",
    "ALTER TABLE perimeter_state DROP CONSTRAINT perimeter_state_deployment_id_fkey",
    "ALTER TABLE pipeline_component_versions DROP CONSTRAINT pipeline_component_versions_deployment_id_fkey",
    "ALTER TABLE predicates DROP CONSTRAINT predicates_deployment_id_fkey",
    "ALTER TABLE predicates DROP CONSTRAINT predicates_deployment_id_parent_predicate_fkey",
    "ALTER TABLE predicates DROP CONSTRAINT predicates_deployment_id_scope_id_fkey",
    "ALTER TABLE processing_state DROP CONSTRAINT processing_state_deployment_id_fkey",
    "ALTER TABLE projection_snapshots DROP CONSTRAINT projection_snapshots_deployment_id_fkey",
    "ALTER TABLE relation_adjudications DROP CONSTRAINT relation_adjudications_deployment_id_fkey",
    "ALTER TABLE relation_adjudications DROP CONSTRAINT relation_adjudications_deployment_id_related_relation_id_fkey",
    "ALTER TABLE relation_adjudications DROP CONSTRAINT relation_adjudications_deployment_id_relation_id_fkey",
    "ALTER TABLE relations DROP CONSTRAINT relations_deployment_id_fkey",
    "ALTER TABLE relations DROP CONSTRAINT relations_deployment_id_object_entity_id_fkey",
    "ALTER TABLE relations DROP CONSTRAINT relations_deployment_id_predicate_fkey",
    "ALTER TABLE relations DROP CONSTRAINT relations_deployment_id_subject_entity_id_fkey",
    "ALTER TABLE resolution_exclusions DROP CONSTRAINT resolution_exclusions_deployment_id_entity_id_high_fkey",
    "ALTER TABLE resolution_exclusions DROP CONSTRAINT resolution_exclusions_deployment_id_entity_id_low_fkey",
    "ALTER TABLE resolution_exclusions DROP CONSTRAINT resolution_exclusions_deployment_id_fkey",
    "ALTER TABLE resolver_versions DROP CONSTRAINT resolver_versions_deployment_id_fkey",
    "ALTER TABLE review_queue DROP CONSTRAINT review_queue_deployment_id_fkey",
    "ALTER TABLE saved_queries DROP CONSTRAINT saved_queries_deployment_id_fkey",
    "ALTER TABLE saved_query_registry_state DROP CONSTRAINT saved_query_registry_state_deployment_id_fkey",
    "ALTER TABLE saved_query_versions DROP CONSTRAINT saved_query_versions_deployment_id_query_id_fkey",
    "ALTER TABLE scope_interests DROP CONSTRAINT scope_interests_deployment_id_fkey",
    "ALTER TABLE scope_interests DROP CONSTRAINT scope_interests_deployment_id_scope_id_fkey",
    "ALTER TABLE scopes DROP CONSTRAINT scopes_deployment_id_fkey",
    "ALTER TABLE selection_results DROP CONSTRAINT selection_results_deployment_id_fkey",
    "ALTER TABLE surface_cost_ledger DROP CONSTRAINT surface_cost_ledger_deployment_id_fkey",
    "ALTER TABLE surface_cost_meter_state DROP CONSTRAINT surface_cost_meter_state_deployment_id_fkey",
)

_ADD_KEYS: Final = (
    "ALTER TABLE aliases ADD CONSTRAINT aliases_entity_id_normalized_lemma_provenance_key UNIQUE (entity_id, normalized_lemma, provenance)",
    "ALTER TABLE application_context_bindings ADD CONSTRAINT application_context_bindings_pkey PRIMARY KEY (application_id, ordinal)",
    "ALTER TABLE application_context_bindings ADD CONSTRAINT application_context_bindings_application_id_e_key UNIQUE (application_id, entity_id)",
    "ALTER TABLE assured_operations ADD CONSTRAINT assured_operations_name_version_key UNIQUE (name, version)",
    "ALTER TABLE chunk_search ADD CONSTRAINT chunk_search_pkey PRIMARY KEY (chunk_id)",
    "ALTER TABLE content_objects ADD CONSTRAINT content_objects_pkey PRIMARY KEY (content_hash)",
    "ALTER TABLE cost_ledger ADD CONSTRAINT cost_ledger_processing_id_attempt_call_key_key UNIQUE (processing_id, attempt, call_key)",
    "ALTER TABLE deployment_extension_packs ADD CONSTRAINT deployment_extension_packs_pkey PRIMARY KEY (pack_id)",
    "ALTER TABLE document_effective_time_events ADD CONSTRAINT document_effective_time_events_pkey PRIMARY KEY (doc_id, event_at)",
    "ALTER TABLE document_entity_bindings ADD CONSTRAINT document_entity_bindings_pkey PRIMARY KEY (doc_id, canonical_lemma, entity_id)",
    "ALTER TABLE document_metadata ADD CONSTRAINT document_metadata_pkey PRIMARY KEY (version_id)",
    "ALTER TABLE document_names ADD CONSTRAINT document_names_pkey PRIMARY KEY (version_id, observed_at)",
    "ALTER TABLE document_people ADD CONSTRAINT document_people_pkey PRIMARY KEY (version_id, role, ordinal)",
    "ALTER TABLE document_reference_generations ADD CONSTRAINT document_reference_generation_version_id_gene_key UNIQUE (version_id, generation_id)",
    "ALTER TABLE document_reference_generations ADD CONSTRAINT document_reference_generation_version_id_orig_key UNIQUE (version_id, origin, request_seq)",
    "ALTER TABLE document_representations ADD CONSTRAINT document_representations_version_id_represent_key UNIQUE (version_id, representation_id)",
    "ALTER TABLE document_tags ADD CONSTRAINT document_tags_pkey PRIMARY KEY (doc_id, tag_id)",
    "ALTER TABLE document_version_scope ADD CONSTRAINT document_version_scope_pkey PRIMARY KEY (version_id)",
    "ALTER TABLE document_versions ADD CONSTRAINT document_versions_doc_id_version_id_key UNIQUE (doc_id, version_id)",
    "ALTER TABLE document_versions ADD CONSTRAINT document_versions_doc_id_version_no_key UNIQUE (doc_id, version_no)",
    "ALTER TABLE documents ADD CONSTRAINT documents_source_kind_source_ref_key UNIQUE (source_kind, source_ref)",
    "ALTER TABLE entity_survivors ADD CONSTRAINT entity_survivors_pkey PRIMARY KEY (member_entity_id)",
    "ALTER TABLE entity_types ADD CONSTRAINT entity_types_pkey PRIMARY KEY (type)",
    "ALTER TABLE fact_applications ADD CONSTRAINT fact_applications_claim_id_normalizer_version_key UNIQUE (claim_id, normalizer_version, output_kind, output_ordinal, adjudicator_version)",
    "ALTER TABLE fact_window_review_attempts ADD CONSTRAINT fact_window_review_attempts_pkey PRIMARY KEY (fact_kind, fact_id, input_digest)",
    "ALTER TABLE forgets ADD CONSTRAINT forgets_doc_id_key UNIQUE (doc_id)",
    "ALTER TABLE identity_check_requests ADD CONSTRAINT identity_check_requests_pkey PRIMARY KEY (entity_id)",
    "ALTER TABLE identity_pair_verdicts ADD CONSTRAINT identity_pair_verdicts_pkey PRIMARY KEY (entity_id_low, entity_id_high)",
    "ALTER TABLE ingest_principals ADD CONSTRAINT ingest_principals_kind_external_ref_key UNIQUE (kind, external_ref)",
    "ALTER TABLE knowledge_artifacts ADD CONSTRAINT knowledge_artifacts_git_path_key UNIQUE (git_path)",
    "ALTER TABLE knowledge_subscriptions ADD CONSTRAINT knowledge_subscriptions_name_key UNIQUE (name)",
    "ALTER TABLE managed_ingest_measurements ADD CONSTRAINT managed_ingest_measurements_opaque_lineage_id_key UNIQUE (opaque_lineage_id, opaque_source_version_id)",
    "ALTER TABLE managed_ingest_measurements ADD CONSTRAINT managed_ingest_measurements_one_per_version UNIQUE (version_id)",
    "ALTER TABLE managed_provider_projection_facts ADD CONSTRAINT managed_provider_projection_facts_pkey PRIMARY KEY (kind, fact_id)",
    "ALTER TABLE managed_provider_projection_reuse ADD CONSTRAINT managed_provider_projection_reuse_pkey PRIMARY KEY (kind, coordinate_id, follows_support, measurement_id)",
    "ALTER TABLE normalization_outputs ADD CONSTRAINT normalization_outputs_pkey PRIMARY KEY (claim_id, normalizer_version)",
    "ALTER TABLE normalize_observation_staging ADD CONSTRAINT normalize_observation_staging_pkey PRIMARY KEY (version_id, application_id)",
    "ALTER TABLE obs_flush_entity_units ADD CONSTRAINT obs_flush_entity_units_version_id_normalizer__key UNIQUE (version_id, normalizer_version, subject_entity_id)",
    "ALTER TABLE obs_flush_version_state ADD CONSTRAINT obs_flush_version_state_pkey PRIMARY KEY (version_id, normalizer_version)",
    "ALTER TABLE p1_search_channels ADD CONSTRAINT p1_search_channels_pkey PRIMARY KEY (target, channel)",
    "ALTER TABLE pipeline_component_versions ADD CONSTRAINT pipeline_component_versions_pkey PRIMARY KEY (component, version)",
    "ALTER TABLE predicates ADD CONSTRAINT predicates_pkey PRIMARY KEY (predicate)",
    "ALTER TABLE processing_layer_gaps ADD CONSTRAINT processing_layer_gaps_pkey PRIMARY KEY (version_id, layer)",
    "ALTER TABLE processing_state ADD CONSTRAINT processing_state_target_kind_target_id_stage__key UNIQUE (target_kind, target_id, stage, component_version)",
    "ALTER TABLE projection_snapshots ADD CONSTRAINT projection_snapshots_plane_version_key UNIQUE (plane, version)",
    "ALTER TABLE resolution_exclusions ADD CONSTRAINT resolution_exclusions_pkey PRIMARY KEY (entity_id_low, entity_id_high)",
    "ALTER TABLE resolver_versions ADD CONSTRAINT resolver_versions_pkey PRIMARY KEY (resolver_version)",
    "ALTER TABLE saved_queries ADD CONSTRAINT saved_queries_namespace_name_key UNIQUE (namespace, name)",
    "ALTER TABLE scopes ADD CONSTRAINT scopes_slug_key UNIQUE (slug)",
    "ALTER TABLE selection_results ADD CONSTRAINT selection_results_pkey PRIMARY KEY (chunk_id, extractor_version)",
    "ALTER TABLE tags ADD CONSTRAINT tags_pkey PRIMARY KEY (tag_id)",
)

_CREATE_INDEXES: Final = (
    "CREATE INDEX ix_aliases_lemma_exact ON aliases USING btree (normalized_lemma)",
    "CREATE INDEX ix_application_context_entity ON application_context_bindings USING btree (entity_id, application_id)",
    "CREATE UNIQUE INDEX uq_assured_operation_active ON assured_operations USING btree (name) WHERE (status = 'active'::ontology_status)",
    "CREATE INDEX ix_chunk_search_embedding_model ON chunk_search USING btree (embedding_model)",
    "CREATE INDEX ix_chunks_claimify_reuse ON chunks USING btree (doc_id, claimify_input_hash)",
    "CREATE INDEX ix_chunks_doc ON chunks USING btree (doc_id)",
    "CREATE INDEX ix_chunks_policy_embed ON chunks USING btree (policy_generation, embedding_version)",
    "CREATE INDEX ix_chunks_reuse ON chunks USING btree (doc_id, extraction_input_hash)",
    "CREATE INDEX ix_chunks_reuse_identity ON chunks USING btree (doc_id, reuse_identity_hash) WHERE (reuse_identity_hash IS NOT NULL)",
    "CREATE INDEX ix_cxd_drops ON claim_extraction_decisions USING btree (reason) WHERE (decision_type = 'selection_drop'::extraction_decision_type)",
    # ix_claims_audit: indexed only deployment_id; now the primary key under the same predicate
    "CREATE INDEX ix_claims_audit ON claims USING btree (claim_id) WHERE (audit_status = 'sampled_fail'::grounding_audit_status)",
    "CREATE INDEX ix_claims_canonical_window ON claims USING btree ((\nCASE\n    WHEN ((claim_valid_from IS NULL) OR (claim_valid_precision = 'unknown'::claim_valid_precision)) THEN NULL::timestamp with time zone\n    WHEN (claim_valid_precision = 'day'::claim_valid_precision) THEN (date_trunc('day'::text, (claim_valid_from AT TIME ZONE 'UTC'::text)) AT TIME ZONE 'UTC'::text)\n    WHEN (claim_valid_precision = 'month'::claim_valid_precision) THEN (date_trunc('month'::text, (claim_valid_from AT TIME ZONE 'UTC'::text)) AT TIME ZONE 'UTC'::text)\n    WHEN (claim_valid_precision = 'quarter'::claim_valid_precision) THEN (date_trunc('quarter'::text, (claim_valid_from AT TIME ZONE 'UTC'::text)) AT TIME ZONE 'UTC'::text)\n    WHEN (claim_valid_precision = 'year'::claim_valid_precision) THEN (date_trunc('year'::text, (claim_valid_from AT TIME ZONE 'UTC'::text)) AT TIME ZONE 'UTC'::text)\n    ELSE claim_valid_from\nEND), claim_canonical_end(claim_valid_from, claim_valid_until, claim_valid_precision)) WHERE (\nCASE\n    WHEN ((claim_valid_from IS NULL) OR (claim_valid_precision = 'unknown'::claim_valid_precision)) THEN NULL::timestamp with time zone\n    WHEN (claim_valid_precision = 'day'::claim_valid_precision) THEN (date_trunc('day'::text, (claim_valid_from AT TIME ZONE 'UTC'::text)) AT TIME ZONE 'UTC'::text)\n    WHEN (claim_valid_precision = 'month'::claim_valid_precision) THEN (date_trunc('month'::text, (claim_valid_from AT TIME ZONE 'UTC'::text)) AT TIME ZONE 'UTC'::text)\n    WHEN (claim_valid_precision = 'quarter'::claim_valid_precision) THEN (date_trunc('quarter'::text, (claim_valid_from AT TIME ZONE 'UTC'::text)) AT TIME ZONE 'UTC'::text)\n    WHEN (claim_valid_precision = 'year'::claim_valid_precision) THEN (date_trunc('year'::text, (claim_valid_from AT TIME ZONE 'UTC'::text)) AT TIME ZONE 'UTC'::text)\n    ELSE claim_valid_from\nEND IS NOT NULL)",
    "CREATE INDEX ix_claims_current ON claims USING btree (doc_id) WHERE is_current_testimony",
    "CREATE INDEX ix_claims_doc ON claims USING btree (doc_id)",
    "CREATE INDEX ix_claims_embedding_model ON claims USING btree (embedding_model)",
    # ix_claims_flagged: indexed only deployment_id; now the primary key under the same predicate
    "CREATE INDEX ix_claims_flagged ON claims USING btree (claim_id) WHERE (kept_flagged = true)",
    "CREATE INDEX ix_claims_valid_window ON claims USING btree (claim_valid_from, claim_valid_until) WHERE (claim_valid_precision <> 'unknown'::claim_valid_precision)",
    "CREATE INDEX ix_content_objects_raw_uri ON content_objects USING btree (raw_uri)",
    "CREATE INDEX ix_cost_budget_window ON cost_ledger USING btree (stage, lane, occurred_at)",
    "CREATE INDEX ix_cost_export ON cost_ledger USING btree (occurred_at, cost_id)",
    "CREATE INDEX ix_crossrefs_from ON document_crossrefs USING btree (from_version_id, generation_id, from_section_key, crossref_id)",
    "CREATE INDEX ix_crossrefs_incoming ON document_crossrefs USING btree (to_doc_id, to_section_key, from_doc_id, from_version_id, crossref_id) WHERE (to_doc_id IS NOT NULL)",
    "CREATE INDEX ix_crossrefs_pending ON document_crossrefs USING btree (to_source_kind, to_source_ref) WHERE (to_doc_id IS NULL)",
    "CREATE INDEX ix_effective_periods_declared_at ON document_effective_periods USING btree (declared_at)",
    "CREATE INDEX ix_effective_periods_lineage ON document_effective_periods USING btree (doc_id, effective_from)",
    "CREATE INDEX ix_effective_periods_retracted_at ON document_effective_periods USING btree (retracted_at) WHERE (retracted_at IS NOT NULL)",
    "CREATE UNIQUE INDEX ux_effective_periods_live_start ON document_effective_periods USING btree (doc_id, effective_from) WHERE (retracted_at IS NULL)",
    "CREATE INDEX ix_effective_time_events_at ON document_effective_time_events USING btree (event_at)",
    "CREATE INDEX ix_document_entity_bindings_entity ON document_entity_bindings USING btree (entity_id, doc_id)",
    "CREATE INDEX ix_document_metadata_family ON document_metadata USING btree (family, created_at DESC)",
    "CREATE INDEX ix_document_metadata_thread ON document_metadata USING btree (thread_ref) WHERE (thread_ref IS NOT NULL)",
    "CREATE INDEX ix_document_people_address ON document_people USING btree (normalized_address)",
    "CREATE UNIQUE INDEX ux_reference_generations_active ON document_reference_generations USING btree (version_id, origin) WHERE (status = 'active'::text)",
    "CREATE INDEX ix_sections_doc_key ON document_sections USING btree (doc_id, section_key) WHERE (section_key IS NOT NULL)",
    "CREATE INDEX ix_sections_role ON document_sections USING btree (role)",
    "CREATE UNIQUE INDEX ux_sections_key ON document_sections USING btree (structure_generation_id, section_key) WHERE (section_key IS NOT NULL)",
    "CREATE INDEX ix_document_tags_tag ON document_tags USING btree (tag_id, doc_id)",
    "CREATE INDEX ix_version_scope_in_force ON document_version_scope USING gist (in_force) WHERE selectable",
    "CREATE INDEX ix_version_scope_lineage ON document_version_scope USING btree (doc_id)",
    "CREATE INDEX ix_version_scope_pending ON document_version_scope USING gist (in_force) WHERE (NOT selectable)",
    "CREATE INDEX ix_docversions_hash ON document_versions USING btree (content_hash)",
    "CREATE INDEX ix_docversions_status ON document_versions USING btree (status) WHERE (status <> 'ready'::document_status)",
    "CREATE UNIQUE INDEX ux_docversions_version_key ON document_versions USING btree (doc_id, version_key) WHERE (version_key IS NOT NULL)",
    'CREATE INDEX ix_documents_entity ON documents USING btree (document_entity_id, ((doc_id)::text) COLLATE "C") WHERE (document_entity_id IS NOT NULL)',
    "CREATE INDEX ix_documents_inventory_order ON documents USING btree (first_seen_at DESC, doc_id DESC) WHERE (deleted_at IS NULL)",
    # ix_documents_live: indexed only deployment_id; now the primary key under the same predicate
    "CREATE INDEX ix_documents_live ON documents USING btree (doc_id) WHERE (deleted_at IS NULL)",
    "CREATE INDEX ix_entity_survivors_terminal ON entity_survivors USING btree (terminal_entity_id, member_entity_id)",
    "CREATE INDEX ix_entity_types_parent ON entity_types USING btree (parent_type)",
    "CREATE INDEX ix_eval_suite_ver ON eval_runs USING btree (suite, ran_at)",
    "CREATE INDEX ix_fact_applications_observation_support ON fact_applications USING btree (support_observation_id, claim_id) WHERE (support_observation_id IS NOT NULL)",
    "CREATE INDEX ix_fact_applications_pending ON fact_applications USING btree (subject_entity_id, admission_sequence) WHERE (applied_at IS NULL)",
    "CREATE INDEX ix_fact_applications_relation_support ON fact_applications USING btree (support_relation_id, claim_id) WHERE (support_relation_id IS NOT NULL)",
    "CREATE INDEX ix_forgets_source ON forgets USING btree (source_identity_hash) WHERE (source_identity_hash IS NOT NULL)",
    "CREATE INDEX ix_identity_check_requests_due ON identity_check_requests USING btree (retry_after, requested_at, entity_id) WHERE (parked_at IS NULL)",
    "CREATE INDEX ix_identity_pair_verdicts_guard_refused ON identity_pair_verdicts USING btree (entity_id_low, entity_id_high) WHERE (outcome = 'guard_refused'::text)",
    # ix_kartifacts_stale: indexed only deployment_id; now the primary key under the same predicate
    "CREATE INDEX ix_kartifacts_stale ON knowledge_artifacts USING btree (artifact_id) WHERE (status = 'stale'::knowledge_artifact_status)",
    "CREATE INDEX ix_kcompilations_pending_cycle ON knowledge_compilations USING btree (cycle_id, compiled_at) WHERE ((git_commit IS NULL) AND (failed_at IS NULL))",
    "CREATE INDEX ix_kdispatch_pending ON knowledge_dispatches USING btree (status) WHERE (status = 'pending'::refresh_status)",
    "CREATE UNIQUE INDEX ux_kdispatch_pending_subscription ON knowledge_dispatches USING btree (subscription_id) WHERE (status = 'pending'::refresh_status)",
    "CREATE INDEX ix_kplan_proposed ON knowledge_plan_decisions USING btree (decided_at) WHERE (status = 'proposed'::plan_decision_status)",
    "CREATE INDEX ix_kplan_runs_deployment ON knowledge_plan_runs USING btree (completed_at DESC)",
    "CREATE INDEX ix_krefresh_runnable ON knowledge_refresh_queue USING btree (status, not_before) WHERE (status = 'pending'::refresh_status)",
    "CREATE UNIQUE INDEX ux_krefresh_open_authored_review ON knowledge_refresh_queue USING btree (artifact_id) WHERE ((trigger = 'authored_review'::knowledge_trigger) AND (processed_at IS NULL))",
    "CREATE INDEX ix_krule_keys_lookup ON knowledge_rule_keys USING btree (key_kind, key_value)",
    "CREATE INDEX ix_managed_ingest_measurements_terminal ON managed_ingest_measurements USING btree (accepted_at) WHERE (delivery_state = 'accepted'::text)",
    "CREATE INDEX ix_managed_provider_projection_facts_application ON managed_provider_projection_facts USING btree (application_id)",
    "CREATE INDEX ix_mentions_deployment_chunk ON mentions USING btree (chunk_id)",
    "CREATE INDEX ix_mentions_doc ON mentions USING btree (doc_id)",
    "CREATE INDEX ix_merge_events_recent ON merge_events USING btree (decided_at DESC, merge_id DESC)",
    "CREATE INDEX ix_normalize_obs_staging_version ON normalize_observation_staging USING btree (version_id, normalizer_version)",
    "CREATE INDEX ix_normalize_staging_application ON normalize_observation_staging USING btree (application_id, version_id)",
    "CREATE INDEX ix_obs_flush_units_entity ON obs_flush_entity_units USING btree (subject_entity_id)",
    "CREATE INDEX ix_obs_flush_units_version ON obs_flush_entity_units USING btree (version_id, normalizer_version)",
    "CREATE INDEX ix_observations_block ON observations USING btree (subject_entity_id) WHERE (invalidated_at IS NULL)",
    "CREATE INDEX ix_observations_embedding_model ON observations USING btree (embedding_model)",
    "CREATE INDEX ix_observations_entity ON observations USING btree (subject_entity_id)",
    "CREATE INDEX ix_observations_profile_salience_v2 ON observations USING btree (subject_entity_id, evidence_count DESC, updated_at DESC, observation_id) WHERE ((invalidated_at IS NULL) AND (evidence_count > 0))",
    "CREATE INDEX ix_predicates_other ON predicates USING btree (usage_count DESC) WHERE (tier = 'other'::ontology_tier)",
    "CREATE INDEX ix_layer_gaps_open ON processing_layer_gaps USING btree (layer, doc_id) WHERE (discharged_at IS NULL)",
    "CREATE INDEX ix_procstate_chunk_extract ON processing_state USING btree (stage, target_kind, component_version, status) WHERE ((stage = 'extract_claims'::pipeline_stage) AND (target_kind = 'chunk'::processing_target))",
    "CREATE INDEX ix_procstate_claim_normalize ON processing_state USING btree (stage, target_kind, component_version, status) WHERE ((stage = 'normalize_relations'::pipeline_stage) AND (target_kind = 'claim'::processing_target))",
    "CREATE INDEX ix_procstate_discard_pending ON processing_state USING btree (content_hash) WHERE ((stage = 'discard_object'::pipeline_stage) AND (status <> 'succeeded'::processing_status))",
    "CREATE INDEX ix_procstate_dlq ON processing_state USING btree (stage) WHERE (status = 'dead_letter'::processing_status)",
    "CREATE INDEX ix_procstate_due ON processing_state USING btree (stage, lane, not_before, enqueued_at, processing_id) WHERE (status = ANY (ARRAY['pending'::processing_status, 'failed'::processing_status]))",
    "CREATE INDEX ix_procstate_entity_obs_flush ON processing_state USING btree (stage, target_kind, component_version, status) WHERE ((stage = 'adjudicate_observations'::pipeline_stage) AND (target_kind = 'entity'::processing_target))",
    "CREATE INDEX ix_procstate_running_lease ON processing_state USING btree (stage, lease_until) WHERE (status = 'running'::processing_status)",
    "CREATE UNIQUE INDEX ux_snapshot_latest ON projection_snapshots USING btree (plane) WHERE is_latest",
    "CREATE INDEX ix_relations_block_obj ON relations USING btree (object_entity_id, predicate)",
    "CREATE INDEX ix_relations_block_subj ON relations USING btree (subject_entity_id, predicate, object_entity_id)",
    "CREATE INDEX ix_relations_embedding_model ON relations USING btree (embedding_model)",
    "CREATE INDEX ix_relations_live ON relations USING btree (subject_entity_id) WHERE (invalidated_at IS NULL)",
    "CREATE INDEX ix_relations_predicate ON relations USING btree (predicate)",
    "CREATE INDEX ix_relations_profile_object_salience_v2 ON relations USING btree (object_entity_id, evidence_count DESC, updated_at DESC, relation_id) WHERE ((invalidated_at IS NULL) AND (evidence_count > 0))",
    "CREATE INDEX ix_relations_profile_subject_salience_v2 ON relations USING btree (subject_entity_id, evidence_count DESC, updated_at DESC, relation_id) WHERE ((invalidated_at IS NULL) AND (evidence_count > 0))",
    "CREATE INDEX ix_resdec_entity ON resolution_decisions USING btree (entity_id)",
    "CREATE INDEX ix_resdec_entity_live ON resolution_decisions USING btree (entity_id, mention_id) WHERE (superseded_by IS NULL)",
    "CREATE INDEX ix_resdec_explicit ON resolution_decisions USING btree (decided_at, decision_id) WHERE (decided_by = 'human'::decision_actor)",
    "CREATE INDEX ix_review_pending ON review_queue USING btree (expected_impact DESC) WHERE (status = 'pending'::review_status)",
    "CREATE INDEX saved_query_audit_by_deployment ON saved_query_audit USING btree (created_at)",
    "CREATE INDEX saved_query_versions_by_status ON saved_query_versions USING btree (status)",
    "CREATE INDEX saved_query_versions_drafts_by_author ON saved_query_versions USING btree (author_principal) WHERE (status = 'draft'::saved_query_status)",
    "CREATE INDEX ix_selection_results_representation ON selection_results USING btree (representation_id, extractor_version)",
    "CREATE INDEX ix_selection_results_reuse ON selection_results USING btree (selection_input_hash)",
    "CREATE INDEX ix_surface_cost_export ON surface_cost_ledger USING btree (occurred_at, cost_id)",
    "CREATE UNIQUE INDEX ux_tags_name ON tags USING btree (lower(name))",
    "CREATE INDEX ix_currency_doc ON testimony_currency_events USING btree (doc_id, occurred_at)",
)

_ADD_FOREIGN_KEYS: Final = (
    "ALTER TABLE aliases ADD CONSTRAINT aliases_entity_id_fkey FOREIGN KEY (entity_id) REFERENCES entities (entity_id) ON DELETE CASCADE",
    "ALTER TABLE application_context_bindings ADD CONSTRAINT application_context_bindings_application_id_fkey FOREIGN KEY (application_id) REFERENCES fact_applications (application_id) ON DELETE CASCADE",
    "ALTER TABLE application_context_bindings ADD CONSTRAINT application_context_bindings_entity_id_fkey FOREIGN KEY (entity_id) REFERENCES entities (entity_id)",
    "ALTER TABLE cost_ledger ADD CONSTRAINT cost_ledger_processing_id_fkey FOREIGN KEY (processing_id) REFERENCES processing_state (processing_id)",
    "ALTER TABLE document_crossrefs ADD CONSTRAINT document_crossrefs_from_doc_id_from_version__fkey FOREIGN KEY (from_doc_id, from_version_id) REFERENCES document_versions (doc_id, version_id)",
    "ALTER TABLE document_crossrefs ADD CONSTRAINT document_crossrefs_from_version_id_generatio_fkey FOREIGN KEY (from_version_id, generation_id) REFERENCES document_reference_generations (version_id, generation_id)",
    "ALTER TABLE document_crossrefs ADD CONSTRAINT document_crossrefs_to_doc_id_fkey FOREIGN KEY (to_doc_id) REFERENCES documents (doc_id)",
    "ALTER TABLE document_effective_periods ADD CONSTRAINT document_effective_periods_doc_id_version_id_fkey FOREIGN KEY (doc_id, version_id) REFERENCES document_versions (doc_id, version_id)",
    "ALTER TABLE document_effective_time_events ADD CONSTRAINT document_effective_time_events_doc_id_fkey FOREIGN KEY (doc_id) REFERENCES documents (doc_id)",
    "ALTER TABLE document_entity_bindings ADD CONSTRAINT document_entity_bindings_doc_id_fkey FOREIGN KEY (doc_id) REFERENCES documents (doc_id) ON DELETE CASCADE",
    "ALTER TABLE document_entity_bindings ADD CONSTRAINT document_entity_bindings_entity_id_fkey FOREIGN KEY (entity_id) REFERENCES entities (entity_id) ON DELETE CASCADE",
    "ALTER TABLE document_metadata ADD CONSTRAINT document_metadata_version_id_fkey FOREIGN KEY (version_id) REFERENCES document_versions (version_id) ON DELETE CASCADE",
    "ALTER TABLE document_names ADD CONSTRAINT document_names_version_id_fkey FOREIGN KEY (version_id) REFERENCES document_metadata (version_id) ON DELETE CASCADE",
    "ALTER TABLE document_people ADD CONSTRAINT document_people_version_id_fkey FOREIGN KEY (version_id) REFERENCES document_metadata (version_id) ON DELETE CASCADE",
    "ALTER TABLE document_reference_generations ADD CONSTRAINT document_reference_generation_doc_id_version_fkey FOREIGN KEY (doc_id, version_id) REFERENCES document_versions (doc_id, version_id)",
    "ALTER TABLE document_representations ADD CONSTRAINT document_representations_version_id_fkey FOREIGN KEY (version_id) REFERENCES document_versions (version_id) ON DELETE CASCADE",
    "ALTER TABLE document_sections ADD CONSTRAINT document_sections_doc_id_fkey FOREIGN KEY (doc_id) REFERENCES documents (doc_id) ON DELETE CASCADE",
    "ALTER TABLE document_sections ADD CONSTRAINT document_sections_version_id_fkey FOREIGN KEY (version_id) REFERENCES document_versions (version_id) ON DELETE CASCADE",
    "ALTER TABLE document_skeleton_checks ADD CONSTRAINT document_skeleton_checks_doc_id_fkey FOREIGN KEY (doc_id) REFERENCES documents (doc_id) ON DELETE CASCADE",
    "ALTER TABLE document_skeleton_checks ADD CONSTRAINT document_skeleton_checks_representation_id_fkey FOREIGN KEY (representation_id) REFERENCES document_representations (representation_id) ON DELETE CASCADE",
    "ALTER TABLE document_skeleton_checks ADD CONSTRAINT document_skeleton_checks_version_id_fkey FOREIGN KEY (version_id) REFERENCES document_versions (version_id) ON DELETE CASCADE",
    "ALTER TABLE document_structure_generations ADD CONSTRAINT document_structure_generation_representation_fkey FOREIGN KEY (representation_id) REFERENCES document_representations (representation_id) ON DELETE CASCADE",
    "ALTER TABLE document_structure_generations ADD CONSTRAINT document_structure_generations_doc_id_fkey FOREIGN KEY (doc_id) REFERENCES documents (doc_id) ON DELETE CASCADE",
    "ALTER TABLE document_structure_generations ADD CONSTRAINT document_structure_generations_version_id_fkey FOREIGN KEY (version_id) REFERENCES document_versions (version_id) ON DELETE CASCADE",
    "ALTER TABLE document_tags ADD CONSTRAINT document_tags_doc_id_fkey FOREIGN KEY (doc_id) REFERENCES documents (doc_id) ON DELETE CASCADE",
    "ALTER TABLE document_tags ADD CONSTRAINT document_tags_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES tags (tag_id) ON DELETE CASCADE",
    "ALTER TABLE document_version_scope ADD CONSTRAINT document_version_scope_doc_id_version_id_fkey FOREIGN KEY (doc_id, version_id) REFERENCES document_versions (doc_id, version_id) ON DELETE CASCADE",
    "ALTER TABLE document_versions ADD CONSTRAINT document_versions_content_hash_fkey FOREIGN KEY (content_hash) REFERENCES content_objects (content_hash)",
    "ALTER TABLE document_versions ADD CONSTRAINT document_versions_doc_id_fkey FOREIGN KEY (doc_id) REFERENCES documents (doc_id) ON DELETE CASCADE",
    "ALTER TABLE document_versions ADD CONSTRAINT document_versions_version_id_current_represe_fkey FOREIGN KEY (version_id, current_representation_id) REFERENCES document_representations (version_id, representation_id)",
    "ALTER TABLE document_versions ADD CONSTRAINT fk_document_versions_ingest_principal FOREIGN KEY (ingested_by_principal_id) REFERENCES ingest_principals (principal_id) ON DELETE SET NULL (ingested_by_principal_id) NOT VALID",
    "ALTER TABLE documents ADD CONSTRAINT documents_doc_id_current_version_id_fkey FOREIGN KEY (doc_id, current_version_id) REFERENCES document_versions (doc_id, version_id)",
    "ALTER TABLE documents ADD CONSTRAINT documents_document_entity_id_fkey FOREIGN KEY (document_entity_id) REFERENCES entities (entity_id) ON DELETE SET NULL (document_entity_id)",
    "ALTER TABLE entities ADD CONSTRAINT entities_merged_into_fkey FOREIGN KEY (merged_into) REFERENCES entities (entity_id)",
    "ALTER TABLE entity_survivors ADD CONSTRAINT entity_survivors_member_entity_id_fkey FOREIGN KEY (member_entity_id) REFERENCES entities (entity_id) ON DELETE CASCADE",
    "ALTER TABLE entity_survivors ADD CONSTRAINT entity_survivors_terminal_entity_id_fkey FOREIGN KEY (terminal_entity_id) REFERENCES entities (entity_id) ON DELETE CASCADE",
    "ALTER TABLE entity_types ADD CONSTRAINT entity_types_parent_type_fkey FOREIGN KEY (parent_type) REFERENCES entity_types (type)",
    "ALTER TABLE entity_types ADD CONSTRAINT entity_types_scope_id_fkey FOREIGN KEY (scope_id) REFERENCES scopes (scope_id) ON DELETE SET NULL (scope_id)",
    "ALTER TABLE fact_applications ADD CONSTRAINT fact_applications_claim_id_normalizer_versio_fkey FOREIGN KEY (claim_id, normalizer_version) REFERENCES normalization_outputs (claim_id, normalizer_version) ON DELETE CASCADE",
    "ALTER TABLE fact_applications ADD CONSTRAINT fact_applications_object_entity_id_fkey FOREIGN KEY (object_entity_id) REFERENCES entities (entity_id)",
    "ALTER TABLE fact_applications ADD CONSTRAINT fact_applications_subject_entity_id_fkey FOREIGN KEY (subject_entity_id) REFERENCES entities (entity_id)",
    "ALTER TABLE fact_applications ADD CONSTRAINT fact_applications_support_observation_id_fkey FOREIGN KEY (support_observation_id) REFERENCES observations (observation_id) ON DELETE SET NULL (support_observation_id)",
    "ALTER TABLE fact_applications ADD CONSTRAINT fact_applications_support_relation_id_fkey FOREIGN KEY (support_relation_id) REFERENCES relations (relation_id) ON DELETE SET NULL (support_relation_id)",
    "ALTER TABLE identity_pair_verdicts ADD CONSTRAINT identity_pair_verdicts_entity_id_high_fkey FOREIGN KEY (entity_id_high) REFERENCES entities (entity_id)",
    "ALTER TABLE identity_pair_verdicts ADD CONSTRAINT identity_pair_verdicts_entity_id_low_fkey FOREIGN KEY (entity_id_low) REFERENCES entities (entity_id)",
    "ALTER TABLE knowledge_artifact_evidence ADD CONSTRAINT knowledge_artifact_evidence_artifact_id_fkey FOREIGN KEY (artifact_id) REFERENCES knowledge_artifacts (artifact_id) ON DELETE CASCADE",
    "ALTER TABLE knowledge_artifact_evidence ADD CONSTRAINT knowledge_artifact_evidence_relation_id_fkey FOREIGN KEY (relation_id) REFERENCES relations (relation_id) ON DELETE CASCADE",
    "ALTER TABLE knowledge_artifacts ADD CONSTRAINT knowledge_artifacts_parent_artifact_id_fkey FOREIGN KEY (parent_artifact_id) REFERENCES knowledge_artifacts (artifact_id)",
    "ALTER TABLE knowledge_artifacts ADD CONSTRAINT knowledge_artifacts_scope_id_fkey FOREIGN KEY (scope_id) REFERENCES scopes (scope_id) ON DELETE SET NULL (scope_id)",
    "ALTER TABLE knowledge_compilations ADD CONSTRAINT knowledge_compilations_artifact_id_fkey FOREIGN KEY (artifact_id) REFERENCES knowledge_artifacts (artifact_id) ON DELETE CASCADE",
    "ALTER TABLE knowledge_page_rules ADD CONSTRAINT knowledge_page_rules_artifact_id_fkey FOREIGN KEY (artifact_id) REFERENCES knowledge_artifacts (artifact_id) ON DELETE CASCADE",
    "ALTER TABLE knowledge_page_watches ADD CONSTRAINT knowledge_page_watches_watched_artifact_id_fkey FOREIGN KEY (watched_artifact_id) REFERENCES knowledge_artifacts (artifact_id) ON DELETE CASCADE",
    "ALTER TABLE knowledge_page_watches ADD CONSTRAINT knowledge_page_watches_watcher_artifact_id_fkey FOREIGN KEY (watcher_artifact_id) REFERENCES knowledge_artifacts (artifact_id) ON DELETE CASCADE",
    "ALTER TABLE knowledge_plan_decisions ADD CONSTRAINT knowledge_plan_decisions_scope_id_fkey FOREIGN KEY (scope_id) REFERENCES scopes (scope_id) ON DELETE CASCADE",
    "ALTER TABLE knowledge_plan_runs ADD CONSTRAINT knowledge_plan_runs_scope_id_fkey FOREIGN KEY (scope_id) REFERENCES scopes (scope_id) ON DELETE CASCADE",
    "ALTER TABLE knowledge_quarantines ADD CONSTRAINT knowledge_quarantines_artifact_id_fkey FOREIGN KEY (artifact_id) REFERENCES knowledge_artifacts (artifact_id) ON DELETE CASCADE",
    "ALTER TABLE knowledge_refresh_queue ADD CONSTRAINT knowledge_refresh_queue_artifact_id_fkey FOREIGN KEY (artifact_id) REFERENCES knowledge_artifacts (artifact_id) ON DELETE CASCADE",
    "ALTER TABLE knowledge_refresh_queue ADD CONSTRAINT knowledge_refresh_queue_scope_id_fkey FOREIGN KEY (scope_id) REFERENCES scopes (scope_id) ON DELETE CASCADE",
    "ALTER TABLE knowledge_subscriptions ADD CONSTRAINT knowledge_subscriptions_scope_id_fkey FOREIGN KEY (scope_id) REFERENCES scopes (scope_id) ON DELETE CASCADE",
    "ALTER TABLE managed_provider_projection_facts ADD CONSTRAINT managed_provider_projection_f_application_id_fkey FOREIGN KEY (application_id) REFERENCES fact_applications (application_id) ON DELETE CASCADE",
    "ALTER TABLE merge_events ADD CONSTRAINT merge_events_absorbed_id_fkey FOREIGN KEY (absorbed_id) REFERENCES entities (entity_id)",
    "ALTER TABLE merge_events ADD CONSTRAINT merge_events_survivor_id_fkey FOREIGN KEY (survivor_id) REFERENCES entities (entity_id)",
    "ALTER TABLE normalization_outputs ADD CONSTRAINT normalization_outputs_claim_id_fkey FOREIGN KEY (claim_id) REFERENCES claims (claim_id) ON DELETE CASCADE",
    "ALTER TABLE normalize_observation_staging ADD CONSTRAINT normalize_observation_staging_application_id_fkey FOREIGN KEY (application_id) REFERENCES fact_applications (application_id) ON DELETE CASCADE",
    "ALTER TABLE observation_adjudications ADD CONSTRAINT observation_adjudications_observation_id_fkey FOREIGN KEY (observation_id) REFERENCES observations (observation_id)",
    "ALTER TABLE observation_adjudications ADD CONSTRAINT observation_adjudications_related_observatio_fkey FOREIGN KEY (related_observation_id) REFERENCES observations (observation_id)",
    "ALTER TABLE observations ADD CONSTRAINT observations_subject_entity_id_fkey FOREIGN KEY (subject_entity_id) REFERENCES entities (entity_id)",
    "ALTER TABLE predicates ADD CONSTRAINT predicates_parent_predicate_fkey FOREIGN KEY (parent_predicate) REFERENCES predicates (predicate)",
    "ALTER TABLE predicates ADD CONSTRAINT predicates_scope_id_fkey FOREIGN KEY (scope_id) REFERENCES scopes (scope_id) ON DELETE SET NULL (scope_id)",
    "ALTER TABLE relation_adjudications ADD CONSTRAINT relation_adjudications_related_relation_id_fkey FOREIGN KEY (related_relation_id) REFERENCES relations (relation_id)",
    "ALTER TABLE relation_adjudications ADD CONSTRAINT relation_adjudications_relation_id_fkey FOREIGN KEY (relation_id) REFERENCES relations (relation_id)",
    "ALTER TABLE relations ADD CONSTRAINT relations_object_entity_id_fkey FOREIGN KEY (object_entity_id) REFERENCES entities (entity_id)",
    "ALTER TABLE relations ADD CONSTRAINT relations_predicate_fkey FOREIGN KEY (predicate) REFERENCES predicates (predicate) ON UPDATE CASCADE",
    "ALTER TABLE relations ADD CONSTRAINT relations_subject_entity_id_fkey FOREIGN KEY (subject_entity_id) REFERENCES entities (entity_id)",
    "ALTER TABLE resolution_exclusions ADD CONSTRAINT resolution_exclusions_entity_id_high_fkey FOREIGN KEY (entity_id_high) REFERENCES entities (entity_id)",
    "ALTER TABLE resolution_exclusions ADD CONSTRAINT resolution_exclusions_entity_id_low_fkey FOREIGN KEY (entity_id_low) REFERENCES entities (entity_id)",
    "ALTER TABLE saved_query_versions ADD CONSTRAINT saved_query_versions_query_id_fkey FOREIGN KEY (query_id) REFERENCES saved_queries (query_id) ON DELETE CASCADE",
    "ALTER TABLE scope_interests ADD CONSTRAINT scope_interests_scope_id_fkey FOREIGN KEY (scope_id) REFERENCES scopes (scope_id) ON DELETE CASCADE",
)

D182_FUNCTION_DDL: Final = r"""
CREATE OR REPLACE FUNCTION public.document_periodised_at(p_doc_id uuid, p_believed_at timestamp with time zone)
 RETURNS boolean
 LANGUAGE sql
 STABLE PARALLEL SAFE
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
  SELECT coalesce(
    (
      SELECT e.event = 'declared'
      FROM public.document_effective_time_events AS e
      WHERE e.doc_id = p_doc_id
        AND e.event_at <= p_believed_at
      ORDER BY e.event_at DESC
      LIMIT 1
    ),
    false
  )
$function$
;
CREATE OR REPLACE FUNCTION public.document_effective_intervals_at(p_doc_ids uuid[], p_believed_at timestamp with time zone)
 RETURNS TABLE(doc_id uuid, version_id uuid, period_id uuid, effective_from timestamp with time zone, effective_until timestamp with time zone, until_declared boolean)
 LANGUAGE sql
 STABLE PARALLEL SAFE
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
  SELECT
    p.doc_id,
    p.version_id,
    p.period_id,
    p.effective_from,
    coalesce(
      p.effective_until,
      lead(p.effective_from) OVER (PARTITION BY p.doc_id ORDER BY p.effective_from)
    ),
    p.effective_until IS NOT NULL
  FROM public.document_effective_periods AS p
  JOIN public.documents AS d
    ON d.doc_id = p.doc_id
   AND d.deleted_at IS NULL
  JOIN public.document_versions AS v
    ON v.doc_id = p.doc_id
   AND v.version_id = p.version_id
   AND v.deleted_at IS NULL
  WHERE p.doc_id = ANY(p_doc_ids)
    AND p.declared_at <= p_believed_at
    AND (p.retracted_at IS NULL OR p.retracted_at > p_believed_at)
$function$
;
CREATE OR REPLACE FUNCTION public.refresh_document_version_scope(p_doc_id uuid)
 RETURNS void
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
BEGIN
  -- Current belief is every live declaration and the latest mode event,
  -- evaluated at infinity: writers stamp rows with the instant they took
  -- after locking the lineage, which is later than this transaction's now().
  -- One rewrite of a lineage at a time: concurrent writers of the same lineage
  -- would otherwise each delete the rows they can see and collide on insert.
  -- The triggers are deferred to commit, so this lock is taken after the
  -- transaction's own row locks and never inside another writer's lock order.
  PERFORM pg_advisory_xact_lock(
    hashtextextended(
      'document_version_scope:' || p_doc_id::text, 0
    )
  );
  DELETE FROM public.document_version_scope
  WHERE doc_id = p_doc_id;
  INSERT INTO public.document_version_scope (
    doc_id, version_id, in_force, periodised, selectable
  )
  WITH lineage AS (
    SELECT d.doc_id, d.current_version_id,
           public.document_periodised_at(
             d.doc_id, 'infinity'
           ) AS periodised
    FROM public.documents AS d
    WHERE d.doc_id = p_doc_id
      AND d.deleted_at IS NULL
  ),
  intervals AS (
    SELECT i.version_id,
           range_agg(tstzrange(i.effective_from, i.effective_until, '[)')) AS in_force
    FROM public.document_effective_intervals_at(
      ARRAY[p_doc_id], 'infinity'
    ) AS i
    GROUP BY i.version_id
  )
  SELECT
    v.doc_id,
    v.version_id,
    CASE
      WHEN l.periodised THEN coalesce(i.in_force, '{}'::tstzmultirange)
      WHEN v.version_id = l.current_version_id THEN '{(,)}'::tstzmultirange
      ELSE '{}'::tstzmultirange
    END,
    l.periodised,
    v.status = 'ready' AND r.representation_id IS NOT NULL
  FROM lineage AS l
  JOIN public.document_versions AS v
    ON v.doc_id = l.doc_id
   AND v.deleted_at IS NULL
  LEFT JOIN intervals AS i ON i.version_id = v.version_id
  LEFT JOIN public.document_representations AS r
    ON r.version_id = v.version_id
   AND r.representation_id = v.current_representation_id
   AND r.status = 'ready';
END
$function$
;
CREATE OR REPLACE FUNCTION public.document_version_scope_lineage_write()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
BEGIN
  IF TG_OP = 'DELETE' THEN
    PERFORM public.refresh_document_version_scope(OLD.doc_id);
    RETURN OLD;
  END IF;
  PERFORM public.refresh_document_version_scope(NEW.doc_id);
  RETURN NEW;
END
$function$
;
CREATE OR REPLACE FUNCTION public.document_version_scope_representation_write()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE
  lineage uuid;
BEGIN
  SELECT v.doc_id INTO lineage
  FROM public.document_versions AS v
  WHERE v.version_id = NEW.version_id;
  IF lineage IS NOT NULL THEN
    PERFORM public.refresh_document_version_scope(lineage);
  END IF;
  RETURN NEW;
END
$function$
;
CREATE OR REPLACE FUNCTION public.upsert_document_entity_binding(p_doc_id uuid, p_canonical_lemma text, p_entity_id uuid, p_contract text, p_anchor_decision_id uuid, p_anchor_decided_at timestamp with time zone)
 RETURNS void
 LANGUAGE plpgsql
AS $function$
DECLARE
  incoming_rank integer;
BEGIN
  incoming_rank := CASE p_contract
    WHEN 'document-t0-v1' THEN 1
    WHEN 'document-t0-v2' THEN 2
    WHEN 'explicit' THEN 3
  END;
  IF incoming_rank IS NULL THEN
    RAISE EXCEPTION 'unknown document binding contract %', p_contract;
  END IF;
  INSERT INTO document_entity_bindings AS stored (
    doc_id, canonical_lemma, entity_id, recorded_contract,
    anchor_decision_id, anchor_decided_at
  ) VALUES (
    p_doc_id, p_canonical_lemma, p_entity_id, p_contract,
    p_anchor_decision_id, p_anchor_decided_at
  )
  ON CONFLICT (doc_id, canonical_lemma, entity_id)
  DO UPDATE SET
    recorded_contract = CASE
      WHEN incoming_rank > CASE stored.recorded_contract
                             WHEN 'document-t0-v1' THEN 1
                             WHEN 'document-t0-v2' THEN 2
                             ELSE 3
                           END
      THEN p_contract
      ELSE stored.recorded_contract
    END,
    anchor_decision_id = CASE
      WHEN p_anchor_decision_id IS NOT NULL
       AND ((p_contract = 'document-t0-v2'
             AND (stored.recorded_contract = 'document-t0-v1'
                  OR stored.anchor_decision_id IS NULL
                  OR (p_anchor_decided_at, p_anchor_decision_id)
                     > (stored.anchor_decided_at, stored.anchor_decision_id)))
            OR (p_contract = 'document-t0-v1'
                AND stored.recorded_contract = 'document-t0-v1'))
      THEN p_anchor_decision_id
      WHEN stored.recorded_contract = 'document-t0-v1'
       AND p_contract <> 'document-t0-v1'
      THEN NULL
      ELSE stored.anchor_decision_id
    END,
    anchor_decided_at = CASE
      WHEN p_anchor_decision_id IS NOT NULL
       AND ((p_contract = 'document-t0-v2'
             AND (stored.recorded_contract = 'document-t0-v1'
                  OR stored.anchor_decision_id IS NULL
                  OR (p_anchor_decided_at, p_anchor_decision_id)
                     > (stored.anchor_decided_at, stored.anchor_decision_id)))
            OR (p_contract = 'document-t0-v1'
                AND stored.recorded_contract = 'document-t0-v1'))
      THEN p_anchor_decided_at
      WHEN stored.recorded_contract = 'document-t0-v1'
       AND p_contract <> 'document-t0-v1'
      THEN NULL
      ELSE stored.anchor_decided_at
    END;
END;
$function$
;
CREATE OR REPLACE FUNCTION public.maintain_document_entity_binding()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
DECLARE
  coordinate jsonb;
  coordinate_contract text;
  coordinate_doc_id uuid;
  mention_doc_id uuid;
  coordinate_lemma text;
  derived_contract text;
  is_anchor boolean;
BEGIN
  coordinate := NEW.features -> 'document_t0';
  coordinate_contract := coordinate ->> 'contract';
  IF coordinate_contract IS NULL
     OR coordinate_contract NOT IN ('document-t0-v1', 'document-t0-v2') THEN
    RETURN NEW;
  END IF;

  coordinate_doc_id := CAST(coordinate ->> 'doc_id' AS uuid);
  SELECT mention.doc_id INTO mention_doc_id
  FROM mentions mention
  WHERE mention.mention_id = NEW.mention_id
  ORDER BY mention.created_at DESC
  LIMIT 1;
  IF mention_doc_id IS NULL OR mention_doc_id IS DISTINCT FROM coordinate_doc_id THEN
    RAISE EXCEPTION '% decision doc_id disagrees with its mention',
      coordinate_contract;
  END IF;
  coordinate_lemma := coordinate ->> 'canonical_lemma';
  IF coordinate_lemma IS NULL OR coordinate_lemma = '' THEN
    RAISE EXCEPTION '% decision has no canonical lemma', coordinate_contract;
  END IF;

  IF NEW.decided_by = 'human' THEN
    derived_contract := 'explicit';
    is_anchor := false;
  ELSIF coordinate_contract = 'document-t0-v2' THEN
    derived_contract := 'document-t0-v2';
    is_anchor := coalesce(NEW.features ->> 'recognition_basis' IN (
      't3_match', 't4_match', 'mint_no_candidates', 'mint_names_only',
      't4_new', 't4_unsure'
    ), false);
  ELSE
    derived_contract := 'document-t0-v1';
    is_anchor := NEW.method = 'T4_small' AND NOT NEW.is_new_entity;
  END IF;

  PERFORM upsert_document_entity_binding(
    coordinate_doc_id, coordinate_lemma, NEW.entity_id,
    derived_contract,
    CASE WHEN is_anchor THEN NEW.decision_id ELSE NULL END,
    CASE WHEN is_anchor THEN NEW.decided_at ELSE NULL END
  );
  RETURN NEW;
END;
$function$
;
CREATE OR REPLACE FUNCTION public.saved_query_versions_reject_content_mutation()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
  IF NEW.sql IS DISTINCT FROM OLD.sql
     OR NEW.query_hash IS DISTINCT FROM OLD.query_hash
     OR NEW.parameter_schema IS DISTINCT FROM OLD.parameter_schema
     OR NEW.declared_result_schema IS DISTINCT FROM OLD.declared_result_schema
     OR NEW.declared_interpretation IS DISTINCT FROM OLD.declared_interpretation
     OR NEW.query_space_major IS DISTINCT FROM OLD.query_space_major
     OR NEW.default_limits IS DISTINCT FROM OLD.default_limits
     OR NEW.author_principal IS DISTINCT FROM OLD.author_principal
     OR NEW.created_at IS DISTINCT FROM OLD.created_at
     OR NEW.query_id IS DISTINCT FROM OLD.query_id
     OR NEW.version IS DISTINCT FROM OLD.version
  THEN
    RAISE EXCEPTION
      'saved_query_versions content is immutable after insert'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$function$
;
CREATE OR REPLACE FUNCTION memory_v1.versions_in_scope(mode text, at timestamp with time zone DEFAULT NULL::timestamp with time zone, range_start timestamp with time zone DEFAULT NULL::timestamp with time zone, range_end timestamp with time zone DEFAULT NULL::timestamp with time zone, evaluated_at timestamp with time zone DEFAULT now(), believed_at timestamp with time zone DEFAULT NULL::timestamp with time zone, doc_ids uuid[] DEFAULT NULL::uuid[])
 RETURNS TABLE(doc_id uuid, version_id uuid, representation_id uuid, effective_from timestamp with time zone, effective_until timestamp with time zone)
 LANGUAGE plpgsql
 STABLE PARALLEL SAFE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
#variable_conflict use_column
DECLARE
  p_evaluated timestamptz := coalesce(versions_in_scope.evaluated_at, now());
  p_at timestamptz := versions_in_scope.at;
  p_believed timestamptz := versions_in_scope.believed_at;
  p_doc_ids uuid[] := versions_in_scope.doc_ids;
  p_window tstzrange;
BEGIN
  IF versions_in_scope.mode = 'current' THEN
    p_window := tstzrange(p_evaluated, p_evaluated, '[]');
  ELSIF versions_in_scope.mode = 'at' THEN
    IF p_at IS NULL THEN
      RAISE EXCEPTION 'versions_in_scope mode at requires at'
        USING ERRCODE = 'invalid_parameter_value';
    END IF;
    p_window := tstzrange(p_at, p_at, '[]');
  ELSIF versions_in_scope.mode = 'overlap' THEN
    IF versions_in_scope.range_start IS NULL OR versions_in_scope.range_end IS NULL THEN
      RAISE EXCEPTION 'versions_in_scope mode overlap requires range_start and range_end'
        USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF versions_in_scope.range_end < versions_in_scope.range_start THEN
      RAISE EXCEPTION 'versions_in_scope range_end precedes range_start'
        USING ERRCODE = 'invalid_parameter_value';
    END IF;
    p_window := tstzrange(versions_in_scope.range_start, versions_in_scope.range_end, '[]');
  ELSIF versions_in_scope.mode = 'history' THEN
    -- every interval that started at or before the evaluation instant
    p_window := tstzrange(NULL, p_evaluated, '[]');
  ELSE
    RAISE EXCEPTION 'versions_in_scope mode must be current, at, overlap or history'
      USING ERRCODE = 'invalid_parameter_value';
  END IF;

  IF p_believed IS NULL THEN
    RETURN QUERY
    SELECT s.doc_id, s.version_id, v.current_representation_id,
           lower(interval_range), upper(interval_range)
    FROM public.document_version_scope AS s
    JOIN public.document_versions AS v
      ON v.version_id = s.version_id
    CROSS JOIN LATERAL unnest(s.in_force) AS interval_range
    WHERE s.selectable
      AND s.in_force && p_window
      AND interval_range && p_window
      AND (p_doc_ids IS NULL OR s.doc_id = ANY(p_doc_ids))
    ORDER BY s.doc_id, lower(interval_range) NULLS FIRST, s.version_id;
    RETURN;
  END IF;

  IF p_doc_ids IS NULL THEN
    RAISE EXCEPTION 'versions_in_scope with believed_at requires doc_ids'
      USING ERRCODE = 'invalid_parameter_value';
  END IF;

  RETURN QUERY
  WITH lineage AS (
    SELECT d.doc_id, d.current_version_id,
           public.document_periodised_at(d.doc_id, p_believed) AS periodised
    FROM public.documents AS d
    WHERE d.doc_id = ANY(p_doc_ids)
      AND d.deleted_at IS NULL
  ),
  candidate AS (
    SELECT i.doc_id, i.version_id,
           tstzrange(i.effective_from, i.effective_until, '[)') AS interval_range
    FROM public.document_effective_intervals_at(p_doc_ids, p_believed) AS i
    JOIN lineage AS l ON l.doc_id = i.doc_id AND l.periodised
    UNION ALL
    SELECT l.doc_id, l.current_version_id, '(,)'::tstzrange
    FROM lineage AS l
    WHERE NOT l.periodised AND l.current_version_id IS NOT NULL
  )
  SELECT c.doc_id, c.version_id, v.current_representation_id,
         lower(c.interval_range), upper(c.interval_range)
  FROM candidate AS c
  JOIN public.document_version_scope AS s
    ON s.version_id = c.version_id
   AND s.selectable
  JOIN public.document_versions AS v
    ON v.version_id = c.version_id
  WHERE c.interval_range && p_window
  ORDER BY c.doc_id, lower(c.interval_range) NULLS FIRST, c.version_id;
END
$function$
;
CREATE OR REPLACE FUNCTION memory_v1.effective_intervals(doc_ids uuid[], believed_at timestamp with time zone DEFAULT now())
 RETURNS TABLE(doc_id uuid, version_id uuid, period_id uuid, effective_from timestamp with time zone, effective_until timestamp with time zone, until_declared boolean)
 LANGUAGE sql
 STABLE PARALLEL SAFE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
  SELECT i.doc_id, i.version_id, i.period_id, i.effective_from,
         i.effective_until, i.until_declared
  FROM public.document_effective_intervals_at(
    effective_intervals.doc_ids,
    coalesce(effective_intervals.believed_at, now())
  ) AS i
  ORDER BY i.doc_id, i.effective_from, i.period_id
$function$
;
CREATE OR REPLACE FUNCTION memory_v1.fact_in_scope_support(fact_kind text, fact_id uuid, mode text, at timestamp with time zone DEFAULT NULL::timestamp with time zone, range_start timestamp with time zone DEFAULT NULL::timestamp with time zone, range_end timestamp with time zone DEFAULT NULL::timestamp with time zone, evaluated_at timestamp with time zone DEFAULT now(), believed_at timestamp with time zone DEFAULT NULL::timestamp with time zone)
 RETURNS boolean
 LANGUAGE plpgsql
 STABLE PARALLEL SAFE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
#variable_conflict use_column
DECLARE
  p_evaluated timestamptz := coalesce(fact_in_scope_support.evaluated_at, now());
  p_believed timestamptz := coalesce(fact_in_scope_support.believed_at, p_evaluated);
  occurrence_docs uuid[];
  occurrence_versions uuid[];
  has_support boolean;
BEGIN
  IF fact_in_scope_support.fact_kind NOT IN ('relation', 'observation') THEN
    RAISE EXCEPTION 'fact_in_scope_support fact_kind must be relation or observation'
      USING ERRCODE = 'invalid_parameter_value';
  END IF;

  has_support := EXISTS (
    SELECT 1 FROM public.relation_evidence AS e
    WHERE fact_in_scope_support.fact_kind = 'relation'
      AND e.relation_id = fact_in_scope_support.fact_id
      AND e.stance = 'supports'
    UNION ALL
    SELECT 1 FROM public.observation_evidence AS e
    WHERE fact_in_scope_support.fact_kind = 'observation'
      AND e.observation_id = fact_in_scope_support.fact_id
      AND e.stance = 'supports'
  );

  -- the non-deleted versions of live lineages whose current reading (D65)
  -- carries a supporting claim; an occurrence left in a replaced
  -- representation does not count
  SELECT array_agg(DISTINCT c.doc_id), array_agg(DISTINCT c.version_id)
  INTO occurrence_docs, occurrence_versions
  FROM (
    -- supporting evidence; a fact with none at all (D54 zero-support,
    -- contradiction-only) is judged by its evidence of either stance
    SELECT e.claim_id FROM public.relation_evidence AS e
    WHERE fact_in_scope_support.fact_kind = 'relation'
      AND e.relation_id = fact_in_scope_support.fact_id
      AND (e.stance = 'supports' OR NOT has_support)
    UNION
    SELECT e.claim_id FROM public.observation_evidence AS e
    WHERE fact_in_scope_support.fact_kind = 'observation'
      AND e.observation_id = fact_in_scope_support.fact_id
      AND (e.stance = 'supports' OR NOT has_support)
  ) AS support
  JOIN public.chunk_claims AS cc
    ON cc.claim_id = support.claim_id
  JOIN public.chunks AS c
    ON c.chunk_id = cc.chunk_id
  JOIN public.document_versions AS v
    ON v.version_id = c.version_id
   AND v.doc_id = c.doc_id
   AND v.deleted_at IS NULL
   AND v.current_representation_id = c.representation_id
  JOIN public.documents AS d
    ON d.doc_id = c.doc_id
   AND d.deleted_at IS NULL;

  IF occurrence_docs IS NULL THEN
    RETURN false;
  END IF;

  -- evidence of a lineage without declared periods is not time-restricted
  IF EXISTS (
    SELECT 1 FROM unnest(occurrence_docs) AS lineage(doc_id)
    WHERE NOT public.document_periodised_at(lineage.doc_id, p_believed)
  ) THEN
    RETURN true;
  END IF;

  RETURN EXISTS (
    SELECT 1
    FROM memory_v1.versions_in_scope(
      fact_in_scope_support.mode,
      fact_in_scope_support.at,
      fact_in_scope_support.range_start,
      fact_in_scope_support.range_end,
      p_evaluated,
      p_believed,
      occurrence_docs
    ) AS selected
    WHERE selected.version_id = ANY(occurrence_versions)
  );
END
$function$
;
CREATE OR REPLACE FUNCTION memory_v1.facts_as_of(valid_at timestamp with time zone, believed_at timestamp with time zone, max_rows integer DEFAULT 200)
 RETURNS TABLE(fact_kind text, fact_id uuid, subject_entity_id uuid, predicate text, object_entity_id uuid, statement text, fact_label text, valid_from timestamp with time zone, valid_until timestamp with time zone, ingested_at timestamp with time zone, invalidated_at timestamp with time zone, contradiction_group uuid, confidence real, evidence_count_current bigint, contradict_count_current bigint, support_state_current text, applied_valid_at timestamp with time zone, applied_believed_at timestamp with time zone, identity_regime text, valid_precision text, temporal_match text)
 LANGUAGE sql
 STABLE PARALLEL SAFE
 SET search_path TO 'memory_v1', 'pg_catalog'
AS $function$
  SELECT
    f.fact_kind,
    f.fact_id,
    f.subject_entity_id,
    f.predicate,
    f.object_entity_id,
    f.statement,
    f.fact_label,
    f.valid_from,
    f.valid_until,
    f.ingested_at,
    f.invalidated_at,
    f.contradiction_group,
    f.confidence,
    f.evidence_count_current,
    f.contradict_count_current,
    f.support_state_current,
    facts_as_of.valid_at,
    facts_as_of.believed_at,
    'current'::text,
    f.valid_precision,
    'confirmed'::text
  FROM memory_v1.facts_visible_history AS f
  WHERE (f.ingested_at IS NULL OR f.ingested_at <= facts_as_of.believed_at)
    AND (f.invalidated_at IS NULL OR f.invalidated_at > facts_as_of.believed_at)
    AND rememberstack_graph_internal.fact_believed_at(f.fact_kind, f.fact_id, facts_as_of.believed_at)
    AND f.valid_from <= facts_as_of.valid_at
    AND (f.valid_precision='open' OR f.valid_until > facts_as_of.valid_at)
  ORDER BY f.fact_kind, f.fact_id
  -- Zero means zero. Clamping an explicit 0 up to 1 would answer a question
  -- the caller did not ask, which §4.3 forbids: clamp, or reject, but never
  -- change what was asked into something else.
  LIMIT least(
    greatest(coalesce(facts_as_of.max_rows, 200), 0),
    1000
  )
$function$
;
CREATE OR REPLACE FUNCTION rememberstack_graph_internal.relation_evidence_in_scope(relation_id uuid, valid_at timestamp with time zone, believed_at timestamp with time zone, evaluated_at timestamp with time zone)
 RETURNS boolean
 LANGUAGE sql
 STABLE PARALLEL SAFE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
  SELECT CASE
    -- a store that never declared a period has nothing to time-restrict:
    -- its traversal keeps the graph view's surviving-provenance rule
    WHEN NOT EXISTS (
      SELECT 1 FROM public.document_effective_periods AS p
    ) THEN true
    WHEN $3 IS NOT NULL AND $3 < $4 AND (
      EXISTS (
        SELECT 1 FROM public.document_effective_periods AS p
        WHERE p.declared_at > $3
      )
      OR EXISTS (
        SELECT 1 FROM public.document_effective_periods AS p
        WHERE p.retracted_at > $3
      )
      OR EXISTS (
        SELECT 1 FROM public.document_effective_time_events AS m
        WHERE m.event_at > $3
      )
    ) THEN
      -- a past belief instant the ledgers have moved on from: read them, as
      -- the query space does; otherwise the current projection is exactly
      -- the belief at that instant and answers by primary keys
      memory_v1.fact_in_scope_support(
        'relation', $1, 'at', coalesce($2, $4), NULL, NULL, $4, $3
      )
    ELSE (
      EXISTS (
        SELECT 1
        FROM public.relation_evidence AS e
        JOIN public.chunk_claims AS cc
          ON cc.claim_id = e.claim_id
        JOIN public.chunks AS ch
          ON ch.chunk_id = cc.chunk_id
        JOIN public.document_versions AS v
          ON v.version_id = ch.version_id
         AND v.current_representation_id = ch.representation_id
        JOIN public.document_version_scope AS s
          ON s.version_id = ch.version_id
        WHERE e.relation_id = $1
          AND e.stance = 'supports'
          AND (NOT s.periodised
               OR (s.selectable
                   AND s.in_force && tstzrange(coalesce($2, $4), coalesce($2, $4), '[]')))
      )
      OR (
        NOT EXISTS (
          SELECT 1 FROM public.relation_evidence AS e
          WHERE e.relation_id = $1 AND e.stance = 'supports'
        )
        AND EXISTS (
          SELECT 1
          FROM public.relation_evidence AS e
          JOIN public.chunk_claims AS cc
            ON cc.claim_id = e.claim_id
          JOIN public.chunks AS ch
            ON ch.chunk_id = cc.chunk_id
          JOIN public.document_versions AS v
            ON v.version_id = ch.version_id
           AND v.current_representation_id = ch.representation_id
          JOIN public.document_version_scope AS s
            ON s.version_id = ch.version_id
          WHERE e.relation_id = $1
            AND (NOT s.periodised
                 OR (s.selectable
                     AND s.in_force && tstzrange(coalesce($2, $4), coalesce($2, $4), '[]')))
        )
      )
    )
  END
$function$
;
CREATE OR REPLACE FUNCTION memory_v1.graph_citation_path(from_doc_id uuid, to_doc_id uuid, max_depth integer DEFAULT 6, max_paths integer DEFAULT 3, expansion_budget integer DEFAULT 2000, frontier_budget integer DEFAULT 1000, time_budget_ms integer DEFAULT 1000)
 RETURNS TABLE(row_kind text, hops integer, crossref_ids uuid[], document_ids uuid[], truncated boolean, truncation_reason text, examined_edges bigint, returned_paths bigint, effective_depth integer, effective_expansion_budget integer, effective_frontier_budget integer, effective_result_budget integer, effective_time_budget_ms integer, evaluated_at timestamp with time zone)
 LANGUAGE plpgsql
 STABLE
 SET search_path TO 'memory_v1', 'pg_catalog'
AS $function$
#variable_conflict use_column
DECLARE
  depth_cap integer := least(greatest(coalesce(max_depth, 6), 1), 6);
  expansion_cap integer := least(greatest(coalesce(expansion_budget, 2000), 1), 2000);
  frontier_cap integer := least(greatest(coalesce(frontier_budget, 1000), 1), 1000);
  result_cap integer := least(greatest(coalesce(max_paths, 3), 1), 10);
  time_cap integer := least(greatest(coalesce(time_budget_ms, 1000), 1), 5000);
  started_at timestamptz := clock_timestamp();
  operation_at timestamptz := statement_timestamp();
  frontier jsonb[] := ARRAY[
    jsonb_build_object(
      'head', from_doc_id::text,
      'nodes', to_jsonb(ARRAY[from_doc_id]),
      'edges', '[]'::jsonb
    )
  ];
  next_frontier jsonb[] := ARRAY[]::jsonb[];
  found_paths jsonb[] := ARRAY[]::jsonb[];
  current_path jsonb;
  candidate jsonb;
  path_nodes uuid[];
  path_edges uuid[];
  head_id uuid;
  edge_record record;
  level integer;
  examined bigint := 0;
  was_truncated boolean := coalesce(max_depth, 6) > 6;
  reason text := CASE WHEN coalesce(max_depth, 6) > 6 THEN 'depth_budget' END;
BEGIN
  <<levels>>
  FOR level IN 1..depth_cap LOOP
    next_frontier := ARRAY[]::jsonb[];
    found_paths := ARRAY[]::jsonb[];
    FOREACH current_path IN ARRAY frontier LOOP
      head_id := (current_path ->> 'head')::uuid;
      SELECT coalesce(array_agg(value::uuid), ARRAY[]::uuid[])
        INTO path_nodes
        FROM jsonb_array_elements_text(current_path -> 'nodes') AS value;
      SELECT coalesce(array_agg(value::uuid), ARRAY[]::uuid[])
        INTO path_edges
        FROM jsonb_array_elements_text(current_path -> 'edges') AS value;

      FOR edge_record IN
        SELECT x.crossref_id, x.to_doc_id
        FROM rememberstack_graph_internal.crossrefs_live AS x
        WHERE x.from_doc_id = head_id
        ORDER BY x.crossref_id
        LIMIT greatest(expansion_cap - examined + 1, 1)
      LOOP
        IF examined >= expansion_cap THEN
          was_truncated := true;
          reason := 'expansion_budget';
          found_paths := ARRAY[]::jsonb[];
          EXIT levels;
        END IF;
        examined := examined + 1;
        IF extract(epoch FROM clock_timestamp() - started_at) * 1000 > time_cap THEN
          was_truncated := true;
          reason := 'time_budget';
          found_paths := ARRAY[]::jsonb[];
          EXIT levels;
        END IF;
        IF edge_record.to_doc_id = ANY(path_nodes)
           OR edge_record.crossref_id = ANY(path_edges) THEN
          CONTINUE;
        END IF;
        candidate := jsonb_build_object(
          'head', edge_record.to_doc_id::text,
          'nodes', to_jsonb(path_nodes || edge_record.to_doc_id),
          'edges', to_jsonb(path_edges || edge_record.crossref_id)
        );
        IF edge_record.to_doc_id = graph_citation_path.to_doc_id THEN
          found_paths := found_paths || candidate;
        ELSE
          next_frontier := next_frontier || candidate;
          IF cardinality(next_frontier) > frontier_cap THEN
            was_truncated := true;
            reason := 'frontier_budget';
            found_paths := ARRAY[]::jsonb[];
            EXIT levels;
          END IF;
        END IF;
      END LOOP;
    END LOOP;

    IF cardinality(found_paths) > 0 THEN
      EXIT;
    END IF;
    frontier := next_frontier;
    IF cardinality(frontier) = 0 THEN
      EXIT;
    END IF;
  END LOOP;

  IF NOT was_truncated AND cardinality(found_paths) > result_cap THEN
    was_truncated := true;
    reason := 'result_budget';
  END IF;
  returned_paths := CASE
    WHEN was_truncated AND reason IN ('expansion_budget', 'frontier_budget', 'time_budget')
    THEN 0
    ELSE least(cardinality(found_paths), result_cap)
  END;

  IF returned_paths > 0 THEN
    FOR candidate IN
      SELECT item
      FROM unnest(found_paths) AS item
      ORDER BY item -> 'edges', item -> 'nodes'
      LIMIT result_cap
    LOOP
      row_kind := 'data';
      hops := jsonb_array_length(candidate -> 'edges');
      SELECT array_agg(value::uuid) INTO crossref_ids
        FROM jsonb_array_elements_text(candidate -> 'edges') AS value;
      SELECT array_agg(value::uuid) INTO document_ids
        FROM jsonb_array_elements_text(candidate -> 'nodes') AS value;
      truncated := was_truncated;
      truncation_reason := reason;
      examined_edges := examined;
      effective_depth := depth_cap;
      effective_expansion_budget := expansion_cap;
      effective_frontier_budget := frontier_cap;
      effective_result_budget := result_cap;
      effective_time_budget_ms := time_cap;
      evaluated_at := operation_at;
      RETURN NEXT;
    END LOOP;
  END IF;

  row_kind := 'status';
  hops := NULL;
  crossref_ids := NULL;
  document_ids := NULL;
  truncated := was_truncated;
  truncation_reason := reason;
  examined_edges := examined;
  effective_depth := depth_cap;
  effective_expansion_budget := expansion_cap;
  effective_frontier_budget := frontier_cap;
  effective_result_budget := result_cap;
  effective_time_budget_ms := time_cap;
  evaluated_at := operation_at;
  RETURN NEXT;
END
$function$
;
CREATE OR REPLACE FUNCTION memory_v1.graph_neighborhood(start_entity_id uuid, max_depth integer DEFAULT 2, predicates text[] DEFAULT NULL::text[], valid_at timestamp with time zone DEFAULT NULL::timestamp with time zone, believed_at timestamp with time zone DEFAULT NULL::timestamp with time zone, max_results integer DEFAULT 100, expansion_budget integer DEFAULT 2000, frontier_budget integer DEFAULT 1000, time_budget_ms integer DEFAULT 1000)
 RETURNS TABLE(row_kind text, hops integer, relation_ids uuid[], node_ids uuid[], truncated boolean, truncation_reason text, examined_edges bigint, returned_paths bigint, effective_depth integer, effective_expansion_budget integer, effective_frontier_budget integer, effective_result_budget integer, effective_time_budget_ms integer, applied_valid_at timestamp with time zone, applied_believed_at timestamp with time zone)
 LANGUAGE plpgsql
 STABLE
 SET search_path TO 'memory_v1', 'pg_catalog'
 SET enable_seqscan TO 'off'
AS $function$
#variable_conflict use_column
DECLARE
  depth_cap integer := least(greatest(coalesce(max_depth, 2), 1), 4);
  expansion_cap integer := least(greatest(coalesce(expansion_budget, 2000), 1), 2000);
  frontier_cap integer := least(greatest(coalesce(frontier_budget, 1000), 1), 1000);
  result_cap integer := least(greatest(coalesce(max_results, 100), 1), 500);
  time_cap integer := least(greatest(coalesce(time_budget_ms, 1000), 1), 5000);
  started_at timestamptz := clock_timestamp();
  clock_valid timestamptz := coalesce(valid_at, statement_timestamp());
  clock_believed timestamptz := coalesce(believed_at, statement_timestamp());
  frontier jsonb[] := ARRAY[
    jsonb_build_object(
      'head', start_entity_id::text,
      'nodes', to_jsonb(ARRAY[start_entity_id]),
      'edges', '[]'::jsonb
    )
  ];
  next_frontier jsonb[] := ARRAY[]::jsonb[];
  result_buffer jsonb[] := ARRAY[]::jsonb[];
  seen_vertices uuid[] := ARRAY[start_entity_id];
  current_path jsonb;
  candidate jsonb;
  path_nodes uuid[];
  path_edges uuid[];
  head_id uuid;
  neighbor_id uuid;
  edge_record record;
  unpacked_path_ordinal bigint;
  level integer;
  examined bigint := 0;
  was_truncated boolean := coalesce(max_depth, 2) > 4;
  reason text := CASE WHEN coalesce(max_depth, 2) > 4 THEN 'depth_budget' END;
BEGIN
  IF (valid_at IS NULL) <> (believed_at IS NULL) THEN
    RAISE EXCEPTION 'a bitemporal traversal takes both clocks or neither'
      USING ERRCODE = 'invalid_parameter_value';
  END IF;

  <<levels>>
  FOR level IN 1..depth_cap LOOP
    next_frontier := ARRAY[]::jsonb[];
    unpacked_path_ordinal := NULL;
    -- Plan one indexed adjacency statement per BFS level, not one copy of the
    -- survivor/provenance views per frontier node.
    FOR edge_record IN
      SELECT ordered.* FROM (
      SELECT path.current_path, path.path_ordinal, head.head_id, edge.*
      FROM unnest(frontier) WITH ORDINALITY
        AS path(current_path, path_ordinal)
      CROSS JOIN LATERAL (
        SELECT (path.current_path ->> 'head')::uuid AS head_id
      ) AS head
      CROSS JOIN LATERAL (
        SELECT candidate.*
        FROM (
          SELECT h.relation_id, h.subject_entity_id, h.object_entity_id
          FROM rememberstack_graph_internal.relations_history AS h
          WHERE h.subject_entity_id = head.head_id
            AND (
              (valid_at IS NULL
               AND h.ingested_at <= clock_believed
               AND h.invalidated_at IS NULL)
              OR
              (valid_at IS NOT NULL
               AND (h.ingested_at IS NULL OR h.ingested_at <= clock_believed)
               AND (h.invalidated_at IS NULL
                    OR h.invalidated_at > clock_believed))
            )
            AND h.valid_from <= clock_valid
            AND (h.valid_precision='open' OR h.valid_until > clock_valid)
            AND (predicates IS NULL OR h.predicate = ANY(predicates))
          UNION ALL
          SELECT h.relation_id, h.subject_entity_id, h.object_entity_id
          FROM rememberstack_graph_internal.relations_history AS h
          WHERE h.object_entity_id = head.head_id
            AND h.subject_entity_id <> head.head_id
            AND (
              (valid_at IS NULL
               AND h.ingested_at <= clock_believed
               AND h.invalidated_at IS NULL)
              OR
              (valid_at IS NOT NULL
               AND (h.ingested_at IS NULL OR h.ingested_at <= clock_believed)
               AND (h.invalidated_at IS NULL
                    OR h.invalidated_at > clock_believed))
            )
            AND h.valid_from <= clock_valid
            AND (h.valid_precision='open' OR h.valid_until > clock_valid)
            AND (predicates IS NULL OR h.predicate = ANY(predicates))
        ) AS candidate
        ORDER BY candidate.relation_id
      ) AS edge
      ORDER BY path.path_ordinal, edge.relation_id
      OFFSET 0
      ) AS ordered
      WHERE (valid_at IS NULL OR rememberstack_graph_internal.fact_believed_at(
          'relation', ordered.relation_id, clock_believed))
        AND rememberstack_graph_internal.relation_evidence_in_scope(
        ordered.relation_id, clock_valid,
        clock_believed, statement_timestamp())
      ORDER BY ordered.path_ordinal, ordered.relation_id
      LIMIT greatest(expansion_cap - examined + 1, 1)
    LOOP
      head_id := edge_record.head_id;
      IF unpacked_path_ordinal IS DISTINCT FROM edge_record.path_ordinal THEN
        current_path := edge_record.current_path;
        SELECT coalesce(array_agg(value::uuid), ARRAY[]::uuid[])
          INTO path_nodes
          FROM jsonb_array_elements_text(current_path -> 'nodes') AS value;
        SELECT coalesce(array_agg(value::uuid), ARRAY[]::uuid[])
          INTO path_edges
          FROM jsonb_array_elements_text(current_path -> 'edges') AS value;
        unpacked_path_ordinal := edge_record.path_ordinal;
      END IF;
      IF examined >= expansion_cap THEN
        was_truncated := true;
        reason := 'expansion_budget';
        EXIT;
      END IF;
      examined := examined + 1;
      IF extract(epoch FROM clock_timestamp() - started_at) * 1000 > time_cap THEN
        was_truncated := true;
        reason := 'time_budget';
        EXIT;
      END IF;
      neighbor_id := CASE
        WHEN edge_record.subject_entity_id = head_id
        THEN edge_record.object_entity_id
        ELSE edge_record.subject_entity_id
      END;
      IF neighbor_id = ANY(path_nodes) OR neighbor_id = ANY(seen_vertices) THEN
        CONTINUE;
      END IF;
      candidate := jsonb_build_object(
        'head', neighbor_id::text,
        'nodes', to_jsonb(path_nodes || neighbor_id),
        'edges', to_jsonb(path_edges || edge_record.relation_id)
      );
      next_frontier := next_frontier || candidate;
      IF cardinality(next_frontier) > frontier_cap THEN
        next_frontier := next_frontier[1:frontier_cap];
        was_truncated := true;
        reason := 'frontier_budget';
        EXIT;
      END IF;
    END LOOP;

    SELECT coalesce(array_agg(item ORDER BY item -> 'edges'), ARRAY[]::jsonb[])
      INTO frontier
      FROM (
        SELECT DISTINCT ON ((candidate_item ->> 'head')::uuid) candidate_item AS item
        FROM unnest(next_frontier) AS candidate_item
        ORDER BY (candidate_item ->> 'head')::uuid, candidate_item -> 'edges'
      ) AS selected;
    IF cardinality(frontier) = 0 THEN
      EXIT;
    END IF;
    result_buffer := result_buffer || frontier;
    SELECT seen_vertices || coalesce(
      array_agg((item ->> 'head')::uuid), ARRAY[]::uuid[]
    ) INTO seen_vertices FROM unnest(frontier) AS item;
    IF was_truncated
       AND reason IN ('expansion_budget', 'frontier_budget', 'time_budget') THEN
      EXIT levels;
    END IF;
    IF cardinality(result_buffer) > result_cap THEN
      was_truncated := true;
      reason := 'result_budget';
      EXIT;
    END IF;
  END LOOP;

  returned_paths := least(cardinality(result_buffer), result_cap);
  FOR candidate IN
    SELECT item
    FROM unnest(result_buffer) AS item
    ORDER BY jsonb_array_length(item -> 'edges'), item -> 'edges', item -> 'nodes'
    LIMIT result_cap
  LOOP
    row_kind := 'data';
    hops := jsonb_array_length(candidate -> 'edges');
    SELECT array_agg(value::uuid) INTO relation_ids
      FROM jsonb_array_elements_text(candidate -> 'edges') AS value;
    SELECT array_agg(value::uuid) INTO node_ids
      FROM jsonb_array_elements_text(candidate -> 'nodes') AS value;
    truncated := was_truncated;
    truncation_reason := reason;
    examined_edges := examined;
    effective_depth := depth_cap;
    effective_expansion_budget := expansion_cap;
    effective_frontier_budget := frontier_cap;
    effective_result_budget := result_cap;
    effective_time_budget_ms := time_cap;
    applied_valid_at := clock_valid;
    applied_believed_at := clock_believed;
    RETURN NEXT;
  END LOOP;

  row_kind := 'status';
  hops := NULL;
  relation_ids := NULL;
  node_ids := NULL;
  truncated := was_truncated;
  truncation_reason := reason;
  examined_edges := examined;
  returned_paths := least(cardinality(result_buffer), result_cap);
  effective_depth := depth_cap;
  effective_expansion_budget := expansion_cap;
  effective_frontier_budget := frontier_cap;
  effective_result_budget := result_cap;
  effective_time_budget_ms := time_cap;
  applied_valid_at := clock_valid;
  applied_believed_at := clock_believed;
  RETURN NEXT;
END
$function$
;
CREATE OR REPLACE FUNCTION memory_v1.graph_path(from_entity_id uuid, to_entity_id uuid, max_depth integer DEFAULT 4, predicates text[] DEFAULT NULL::text[], valid_at timestamp with time zone DEFAULT NULL::timestamp with time zone, believed_at timestamp with time zone DEFAULT NULL::timestamp with time zone, max_paths integer DEFAULT 3, expansion_budget integer DEFAULT 2000, frontier_budget integer DEFAULT 1000, time_budget_ms integer DEFAULT 1000)
 RETURNS TABLE(row_kind text, hops integer, relation_ids uuid[], node_ids uuid[], truncated boolean, truncation_reason text, examined_edges bigint, returned_paths bigint, effective_depth integer, effective_expansion_budget integer, effective_frontier_budget integer, effective_result_budget integer, effective_time_budget_ms integer, applied_valid_at timestamp with time zone, applied_believed_at timestamp with time zone)
 LANGUAGE plpgsql
 STABLE
 SET search_path TO 'memory_v1', 'pg_catalog'
 SET enable_seqscan TO 'off'
AS $function$
#variable_conflict use_column
DECLARE
  depth_cap integer := least(greatest(coalesce(max_depth, 4), 1), 6);
  expansion_cap integer := least(greatest(coalesce(expansion_budget, 2000), 1), 2000);
  frontier_cap integer := least(greatest(coalesce(frontier_budget, 1000), 1), 1000);
  result_cap integer := least(greatest(coalesce(max_paths, 3), 1), 10);
  time_cap integer := least(greatest(coalesce(time_budget_ms, 1000), 1), 5000);
  started_at timestamptz := clock_timestamp();
  clock_valid timestamptz := coalesce(valid_at, statement_timestamp());
  clock_believed timestamptz := coalesce(believed_at, statement_timestamp());
  frontier jsonb[] := ARRAY[
    jsonb_build_object(
      'head', from_entity_id::text,
      'nodes', to_jsonb(ARRAY[from_entity_id]),
      'edges', '[]'::jsonb
    )
  ];
  next_frontier jsonb[] := ARRAY[]::jsonb[];
  found_paths jsonb[] := ARRAY[]::jsonb[];
  current_path jsonb;
  candidate jsonb;
  path_nodes uuid[];
  path_edges uuid[];
  head_id uuid;
  neighbor_id uuid;
  edge_record record;
  unpacked_path_ordinal bigint;
  level integer;
  examined bigint := 0;
  was_truncated boolean := coalesce(max_depth, 4) > 6;
  reason text := CASE WHEN coalesce(max_depth, 4) > 6 THEN 'depth_budget' END;
BEGIN
  IF (valid_at IS NULL) <> (believed_at IS NULL) THEN
    RAISE EXCEPTION 'a bitemporal traversal takes both clocks or neither'
      USING ERRCODE = 'invalid_parameter_value';
  END IF;

  <<levels>>
  FOR level IN 1..depth_cap LOOP
    next_frontier := ARRAY[]::jsonb[];
    found_paths := ARRAY[]::jsonb[];
    unpacked_path_ordinal := NULL;
    -- Equal-length alternatives share one planned adjacency statement while
    -- path ordinality preserves the canonical deterministic expansion order.
    FOR edge_record IN
      SELECT ordered.* FROM (
      SELECT path.current_path, path.path_ordinal, head.head_id, edge.*
      FROM unnest(frontier) WITH ORDINALITY
        AS path(current_path, path_ordinal)
      CROSS JOIN LATERAL (
        SELECT (path.current_path ->> 'head')::uuid AS head_id
      ) AS head
      CROSS JOIN LATERAL (
        SELECT candidate.*
        FROM (
          SELECT h.relation_id, h.subject_entity_id, h.object_entity_id
          FROM rememberstack_graph_internal.relations_history AS h
          WHERE h.subject_entity_id = head.head_id
            AND (
              (valid_at IS NULL
               AND h.ingested_at <= clock_believed
               AND h.invalidated_at IS NULL)
              OR
              (valid_at IS NOT NULL
               AND (h.ingested_at IS NULL OR h.ingested_at <= clock_believed)
               AND (h.invalidated_at IS NULL
                    OR h.invalidated_at > clock_believed))
            )
            AND h.valid_from <= clock_valid
            AND (h.valid_precision='open' OR h.valid_until > clock_valid)
            AND (predicates IS NULL OR h.predicate = ANY(predicates))
          UNION ALL
          SELECT h.relation_id, h.subject_entity_id, h.object_entity_id
          FROM rememberstack_graph_internal.relations_history AS h
          WHERE h.object_entity_id = head.head_id
            AND h.subject_entity_id <> head.head_id
            AND (
              (valid_at IS NULL
               AND h.ingested_at <= clock_believed
               AND h.invalidated_at IS NULL)
              OR
              (valid_at IS NOT NULL
               AND (h.ingested_at IS NULL OR h.ingested_at <= clock_believed)
               AND (h.invalidated_at IS NULL
                    OR h.invalidated_at > clock_believed))
            )
            AND h.valid_from <= clock_valid
            AND (h.valid_precision='open' OR h.valid_until > clock_valid)
            AND (predicates IS NULL OR h.predicate = ANY(predicates))
        ) AS candidate
        ORDER BY candidate.relation_id
      ) AS edge
      ORDER BY path.path_ordinal, edge.relation_id
      OFFSET 0
      ) AS ordered
      WHERE (valid_at IS NULL OR rememberstack_graph_internal.fact_believed_at(
          'relation', ordered.relation_id, clock_believed))
        AND rememberstack_graph_internal.relation_evidence_in_scope(
        ordered.relation_id, clock_valid,
        clock_believed, statement_timestamp())
      ORDER BY ordered.path_ordinal, ordered.relation_id
      LIMIT greatest(expansion_cap - examined + 1, 1)
    LOOP
      head_id := edge_record.head_id;
      IF unpacked_path_ordinal IS DISTINCT FROM edge_record.path_ordinal THEN
        current_path := edge_record.current_path;
        SELECT coalesce(array_agg(value::uuid), ARRAY[]::uuid[])
          INTO path_nodes
          FROM jsonb_array_elements_text(current_path -> 'nodes') AS value;
        SELECT coalesce(array_agg(value::uuid), ARRAY[]::uuid[])
          INTO path_edges
          FROM jsonb_array_elements_text(current_path -> 'edges') AS value;
        unpacked_path_ordinal := edge_record.path_ordinal;
      END IF;
      IF examined >= expansion_cap THEN
        was_truncated := true;
        reason := 'expansion_budget';
        found_paths := ARRAY[]::jsonb[];
        EXIT levels;
      END IF;
      examined := examined + 1;
      IF extract(epoch FROM clock_timestamp() - started_at) * 1000 > time_cap THEN
        was_truncated := true;
        reason := 'time_budget';
        found_paths := ARRAY[]::jsonb[];
        EXIT levels;
      END IF;
      neighbor_id := CASE
        WHEN edge_record.subject_entity_id = head_id
        THEN edge_record.object_entity_id
        ELSE edge_record.subject_entity_id
      END;
      IF neighbor_id = ANY(path_nodes)
         OR edge_record.relation_id = ANY(path_edges) THEN
        CONTINUE;
      END IF;
      candidate := jsonb_build_object(
        'head', neighbor_id::text,
        'nodes', to_jsonb(path_nodes || neighbor_id),
        'edges', to_jsonb(path_edges || edge_record.relation_id)
      );
      IF neighbor_id = to_entity_id THEN
        found_paths := found_paths || candidate;
      ELSE
        next_frontier := next_frontier || candidate;
        IF cardinality(next_frontier) > frontier_cap THEN
          was_truncated := true;
          reason := 'frontier_budget';
          found_paths := ARRAY[]::jsonb[];
          EXIT levels;
        END IF;
      END IF;
    END LOOP;

    IF cardinality(found_paths) > 0 THEN
      EXIT;
    END IF;
    frontier := next_frontier;
    IF cardinality(frontier) = 0 THEN
      EXIT;
    END IF;
  END LOOP;

  IF NOT was_truncated AND cardinality(found_paths) > result_cap THEN
    was_truncated := true;
    reason := 'result_budget';
  END IF;
  returned_paths := CASE
    WHEN was_truncated AND reason IN ('expansion_budget', 'frontier_budget', 'time_budget')
    THEN 0
    ELSE least(cardinality(found_paths), result_cap)
  END;

  IF returned_paths > 0 THEN
    FOR candidate IN
      SELECT item
      FROM unnest(found_paths) AS item
      ORDER BY item -> 'edges', item -> 'nodes'
      LIMIT result_cap
    LOOP
      row_kind := 'data';
      hops := jsonb_array_length(candidate -> 'edges');
      SELECT array_agg(value::uuid) INTO relation_ids
        FROM jsonb_array_elements_text(candidate -> 'edges') AS value;
      SELECT array_agg(value::uuid) INTO node_ids
        FROM jsonb_array_elements_text(candidate -> 'nodes') AS value;
      truncated := was_truncated;
      truncation_reason := reason;
      examined_edges := examined;
      effective_depth := depth_cap;
      effective_expansion_budget := expansion_cap;
      effective_frontier_budget := frontier_cap;
      effective_result_budget := result_cap;
      effective_time_budget_ms := time_cap;
      applied_valid_at := clock_valid;
      applied_believed_at := clock_believed;
      RETURN NEXT;
    END LOOP;
  END IF;

  row_kind := 'status';
  hops := NULL;
  relation_ids := NULL;
  node_ids := NULL;
  truncated := was_truncated;
  truncation_reason := reason;
  examined_edges := examined;
  effective_depth := depth_cap;
  effective_expansion_budget := expansion_cap;
  effective_frontier_budget := frontier_cap;
  effective_result_budget := result_cap;
  effective_time_budget_ms := time_cap;
  applied_valid_at := clock_valid;
  applied_believed_at := clock_believed;
  RETURN NEXT;
END
$function$
;

CREATE OR REPLACE FUNCTION public.entity_survivor_terminal(p_entity_id uuid)
RETURNS uuid
LANGUAGE plpgsql STABLE AS $$
DECLARE
  current_id uuid := p_entity_id;
  next_id uuid;
  visited uuid[] := ARRAY[]::uuid[];
BEGIN
  LOOP
    SELECT entity.merged_into INTO next_id
    FROM entities AS entity
    WHERE entity.entity_id = current_id;
    IF NOT FOUND THEN
      RETURN NULL;
    END IF;
    IF next_id IS NULL THEN
      RETURN current_id;
    END IF;
    visited := visited || current_id;
    IF next_id = ANY(visited) THEN
      RETURN NULL;
    END IF;
    current_id := next_id;
  END LOOP;
END;
$$;

CREATE OR REPLACE FUNCTION public.refresh_entity_survivors(p_entity_id uuid)
RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
  terminal uuid := entity_survivor_terminal(p_entity_id);
  members uuid[];
  removed integer;
  written integer;
BEGIN
  WITH RECURSIVE subtree(entity_id) AS (
    SELECT p_entity_id
    UNION
    SELECT child.entity_id
    FROM subtree
    JOIN entities AS child ON child.merged_into = subtree.entity_id
  )
  SELECT array_agg(entity_id ORDER BY entity_id) INTO members FROM subtree;

  IF terminal IS NULL THEN  -- a cycle: no survivor, no rows
    DELETE FROM entity_survivors AS stored
    WHERE stored.member_entity_id = ANY(members);
    GET DIAGNOSTICS removed = ROW_COUNT;
    RETURN removed;
  END IF;
  INSERT INTO entity_survivors AS stored (member_entity_id, terminal_entity_id)
  SELECT member.entity_id, terminal
  FROM unnest(members) AS member(entity_id)
  ORDER BY member.entity_id
  ON CONFLICT (member_entity_id) DO UPDATE
    SET terminal_entity_id = EXCLUDED.terminal_entity_id
    WHERE stored.terminal_entity_id IS DISTINCT FROM EXCLUDED.terminal_entity_id;
  GET DIAGNOSTICS written = ROW_COUNT;
  RETURN written;
END;
$$;

CREATE OR REPLACE FUNCTION public.entity_survivors_expected(p_first uuid, p_last uuid)
RETURNS TABLE (member_entity_id uuid, terminal_entity_id uuid)
LANGUAGE sql STABLE AS $$
  SELECT expected.member_entity_id, expected.terminal_entity_id
  FROM (
    SELECT entity.entity_id AS member_entity_id,
           entity_survivor_terminal(entity.entity_id) AS terminal_entity_id
    FROM entities AS entity
    WHERE entity.entity_id BETWEEN p_first AND p_last
  ) AS expected
  WHERE expected.terminal_entity_id IS NOT NULL
$$;

CREATE OR REPLACE FUNCTION public.reconcile_entity_survivors(p_after uuid, p_limit integer)
RETURNS TABLE (last_entity_id uuid, repaired integer)
LANGUAGE plpgsql AS $$
DECLARE
  batch_first uuid;
  batch_last uuid;
  differing boolean;
  removed integer;
  written integer;
BEGIN
  -- Two statements rather than one with "p_after IS NULL OR ...", so each
  -- reads one range of the entities key.
  IF p_after IS NULL THEN
    -- uuid has no min() or max(); the ordered arrays give both ends.
    SELECT (array_agg(batch.entity_id ORDER BY batch.entity_id))[1],
           (array_agg(batch.entity_id ORDER BY batch.entity_id DESC))[1]
    INTO batch_first, batch_last
    FROM (
      SELECT entity.entity_id
      FROM entities AS entity
      ORDER BY entity.entity_id
      LIMIT p_limit
    ) AS batch;
  ELSE
    -- uuid has no min() or max(); the ordered arrays give both ends.
    SELECT (array_agg(batch.entity_id ORDER BY batch.entity_id))[1],
           (array_agg(batch.entity_id ORDER BY batch.entity_id DESC))[1]
    INTO batch_first, batch_last
    FROM (
      SELECT entity.entity_id
      FROM entities AS entity
      WHERE entity.entity_id > p_after
      ORDER BY entity.entity_id
      LIMIT p_limit
    ) AS batch;
  END IF;
  IF batch_last IS NULL THEN
    RETURN QUERY SELECT NULL::uuid, 0;
    RETURN;
  END IF;

  -- One statement, one snapshot, which the STABLE helpers share: redirects
  -- and stored rows commit together, so any difference seen here is real
  -- drift or a backfill gap.
  SELECT EXISTS (
    SELECT 1
    FROM entity_survivors_expected(batch_first, batch_last) AS expected
    FULL JOIN (
      SELECT stored.member_entity_id, stored.terminal_entity_id
      FROM entity_survivors AS stored
      WHERE stored.member_entity_id BETWEEN batch_first AND batch_last
    ) AS stored ON stored.member_entity_id = expected.member_entity_id
    WHERE expected.terminal_entity_id IS DISTINCT FROM stored.terminal_entity_id
  ) INTO differing;
  IF NOT differing THEN
    RETURN QUERY SELECT batch_last, 0;
    RETURN;
  END IF;

  -- Repair with no merge, un-merge or forget sweep running (D166 §12 epoch;
  -- the same key as the engine's identity-epoch lock). The statements below
  -- each take a new snapshot after the lock is granted.
  PERFORM pg_advisory_xact_lock(hashtextextended('identity-epoch', 0));
  DELETE FROM entity_survivors AS stored
  WHERE stored.member_entity_id BETWEEN batch_first AND batch_last
    AND NOT EXISTS (
      SELECT 1
      FROM entity_survivors_expected(batch_first, batch_last) AS expected
      WHERE expected.member_entity_id = stored.member_entity_id
    );
  GET DIAGNOSTICS removed = ROW_COUNT;
  INSERT INTO entity_survivors AS stored (member_entity_id, terminal_entity_id)
  SELECT expected.member_entity_id, expected.terminal_entity_id
  FROM entity_survivors_expected(batch_first, batch_last) AS expected
  ORDER BY expected.member_entity_id
  ON CONFLICT (member_entity_id) DO UPDATE
    SET terminal_entity_id = EXCLUDED.terminal_entity_id
    WHERE stored.terminal_entity_id IS DISTINCT FROM EXCLUDED.terminal_entity_id;
  GET DIAGNOSTICS written = ROW_COUNT;
  RETURN QUERY SELECT batch_last, removed + written;
END;
$$;

CREATE OR REPLACE FUNCTION public.maintain_entity_survivors() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' AND NEW.merged_into IS NULL THEN
    -- A new entity is its own survivor, and no other transaction can see it
    -- yet to redirect into it, so this holds at any isolation level.
    INSERT INTO entity_survivors (member_entity_id, terminal_entity_id)
    VALUES (NEW.entity_id, NEW.entity_id);
    RETURN NULL;
  END IF;
  -- Only at READ COMMITTED does each statement below see what other redirect
  -- writers and backfill batches committed before it (D181 §5.1).
  IF current_setting('transaction_isolation') <> 'read committed' THEN
    RAISE EXCEPTION 'entity redirects must be written at READ COMMITTED (D181), not %',
      current_setting('transaction_isolation')
      USING ERRCODE = 'object_not_in_prerequisite_state';
  END IF;
  PERFORM refresh_entity_survivors(NEW.entity_id);
  RETURN NULL;
END;
$$;

COMMENT ON FUNCTION memory_v1.effective_intervals(uuid[], timestamp with time zone) IS
  'D140 section 2.2: the in-force interval of every declared effective period known at believed_at (default now) of the non-deleted versions of the given live lineages, whatever their processing status. The end is the declared end, else the next known declared start in the lineage, else open (until_declared says which). Bounded by the caller''s lineage list.';
COMMENT ON FUNCTION memory_v1.fact_in_scope_support(text, uuid, text, timestamp with time zone, timestamp with time zone, timestamp with time zone, timestamp with time zone, timestamp with time zone) IS
  'D140 section 8.1: the evidence gate. True when at least one claim supporting the relation or observation occurs in a version the time scope selects, or in a non-deleted version of a lineage that has no declared effective periods at the belief instant. believed_at defaults to evaluated_at. It is a visibility rule on evidence and never changes counts, windows or currency.';
COMMENT ON FUNCTION memory_v1.graph_citation_path(uuid, uuid, integer, integer, integer, integer, integer) IS
  'rememberstack.live_graph_helper/v2:chosen-window graph_citation_path';
COMMENT ON FUNCTION memory_v1.graph_neighborhood(uuid, integer, text[], timestamp with time zone, timestamp with time zone, integer, integer, integer, integer) IS
  'rememberstack.live_graph_helper/v2:chosen-window graph_neighborhood';
COMMENT ON FUNCTION memory_v1.graph_path(uuid, uuid, integer, text[], timestamp with time zone, timestamp with time zone, integer, integer, integer, integer) IS
  'rememberstack.live_graph_helper/v2:chosen-window graph_path';
COMMENT ON FUNCTION memory_v1.versions_in_scope(text, timestamp with time zone, timestamp with time zone, timestamp with time zone, timestamp with time zone, timestamp with time zone, uuid[]) IS
  'D140 section 3.2: the non-deleted ready versions (with a ready current representation) a time scope selects, one row per selecting in-force interval. mode is current, at (requires at), overlap (requires range_start and range_end, both inclusive) or history. A lineage with declared effective periods contributes the versions in force; every other live lineage contributes its served version with null bounds. Without believed_at it reads the current-belief projection and may cover the whole deployment or the given doc_ids; with believed_at, doc_ids is required and the declaration and mode ledgers are evaluated as known then.';
COMMENT ON FUNCTION public.entity_survivor_terminal(uuid) IS
  'D181: follow merged_into from one entity by primary key and return its terminal, or NULL for a missing entity or a cycle. Reads only the authority, never entity_survivors.';
COMMENT ON FUNCTION public.entity_survivors_expected(uuid, uuid) IS
  'D181: the rows entity_survivors must hold for the entity IDs from p_first to p_last, computed from the authority.';
COMMENT ON FUNCTION public.maintain_entity_survivors() IS
  'D181: entities trigger body; write a new entity''s own row, or recompute the subtree of a changed or newly merged entity in the writer''s transaction, which must then run at READ COMMITTED.';
COMMENT ON FUNCTION public.reconcile_entity_survivors(uuid, integer) IS
  'D181 backfill and D180 reconciliation: check the next p_limit entity IDs after p_after (from the first when NULL) against the authority in one statement; only when they differ, take the identity epoch exclusive and repair. Returns the batch''s last entity ID (NULL when none remain) and the rows repaired.';
COMMENT ON FUNCTION public.refresh_entity_survivors(uuid) IS
  'D181: recompute the stored survivors of one entity and everything redirecting into it from the authority; write only the rows that change. Returns the number of rows written or deleted.';
COMMENT ON FUNCTION public.document_effective_intervals_at(uuid[], timestamp with time zone) IS
  'D140 section 2.2: the in-force interval of every declaration known at the belief instant (declared at or before it and not retracted by then) of the non-deleted versions of the given live lineages. The end is the declared end, else the next known declared start in the lineage, else open. Processing status is deliberately ignored.';
COMMENT ON FUNCTION public.document_periodised_at(uuid, timestamp with time zone) IS
  'D140: whether a lineage is periodised at a belief instant, i.e. its latest effective-time event at or before that instant is declared.';
COMMENT ON FUNCTION public.document_version_scope_lineage_write() IS
  'D140 trigger: refresh the written row''s lineage in document_version_scope. Used on tables that carry doc_id.';
COMMENT ON FUNCTION public.document_version_scope_representation_write() IS
  'D140 trigger: a representation became (or stopped being) ready; refresh its version''s lineage in document_version_scope.';
COMMENT ON FUNCTION public.refresh_document_version_scope(uuid) IS
  'D140: rewrite one lineage''s document_version_scope rows from the declaration and mode ledgers and the version rows, as currently believed. Called by the lineage-write triggers; idempotent, so a rebuild equals the maintained projection.';
COMMENT ON FUNCTION public.upsert_document_entity_binding(uuid, text, uuid, text, uuid, timestamp with time zone) IS
  'D167 §3.1.2 shared upsert: the contract only rises; a v2 anchor replaces a
   v1 anchor, no anchor, or an older v2 anchor by (decided_at, decision_id), so
   commit order never matters; a v1 anchor is written only onto a v1 row; a
   rise from v1 clears a v1 anchor; an explicit write keeps a v2 anchor.';
COMMENT ON FUNCTION rememberstack_graph_internal.relation_evidence_in_scope(uuid, timestamp with time zone, timestamp with time zone, timestamp with time zone) IS
  'D140 §8.1 evidence gate for one relation edge, at the valid instant: true when a supporting occurrence (or, for a relation with no supporting evidence at all, an occurrence of either stance) lies in a selected version or a live undeclared version, in that version''s current reading. A belief instant that some later declaration, retraction or mode event has moved past reads the declaration ledgers (memory_v1.fact_in_scope_support); otherwise the current projection answers. SECURITY DEFINER over private evidence; EXECUTE for the graph and query roles, whose traversal helpers call it on every candidate edge before expansion and limits.';
"""
"""The functions that read the column, rewritten without it."""

D182_VIEW_DDL: Final = r"""
CREATE VIEW v_cost_receipts (
  source,
  cost_id,
  work_id,
  stage,
  lane,
  attempt,
  surface,
  call_key,
  outcome,
  model_name,
  tokens_in,
  tokens_out,
  cost_usd,
  latency_ms,
  occurred_at
) AS
 SELECT 'worker'::text AS source,
    cost_ledger.cost_id,
    cost_ledger.processing_id AS work_id,
    cost_ledger.stage::text AS stage,
    cost_ledger.lane::text AS lane,
    cost_ledger.attempt,
    NULL::text AS surface,
    cost_ledger.call_key,
    cost_ledger.outcome::text AS outcome,
    cost_ledger.model_name,
    cost_ledger.tokens_in,
    cost_ledger.tokens_out,
    cost_ledger.cost_usd,
    cost_ledger.latency_ms,
    cost_ledger.occurred_at
   FROM cost_ledger
UNION ALL
 SELECT 'surface'::text AS source,
    surface_cost_ledger.cost_id,
    surface_cost_ledger.request_id AS work_id,
    NULL::text AS stage,
    NULL::text AS lane,
    NULL::smallint AS attempt,
    surface_cost_ledger.surface::text AS surface,
    (surface_cost_ledger.call_site || ':'::text) || surface_cost_ledger.ordinal::text AS call_key,
    surface_cost_ledger.outcome::text AS outcome,
    surface_cost_ledger.model_name,
    surface_cost_ledger.tokens_in,
    surface_cost_ledger.tokens_out,
    surface_cost_ledger.cost_usd,
    surface_cost_ledger.latency_ms,
    surface_cost_ledger.occurred_at
   FROM surface_cost_ledger;

CREATE VIEW v_memory_entity_survivor (
  entity_id,
  survivor_entity_id
) AS
 SELECT member_entity_id AS entity_id,
    terminal_entity_id AS survivor_entity_id
   FROM entity_survivors stored;
COMMENT ON VIEW v_memory_entity_survivor IS
  'Private survivor of every entity (D181), read from entity_survivors, which every redirect change maintains in its own transaction: an entity without a redirect is its own survivor; a merged entity''s survivor is the terminal of its chain. Cyclic or dangling redirects yield no row. A bounded internal graph role may receive exact-column read access.';

CREATE VIEW v_graph_survivor (
  entity_id,
  survivor
) AS
 SELECT entity_id,
    survivor_entity_id AS survivor
   FROM v_memory_entity_survivor;

CREATE VIEW memory_v1.document_versions_visible (
  version_id, -- Stable identity of this observed snapshot of the lineage.
  doc_id, -- The lineage this version belongs to, joinable to documents_live.
  version_no, -- One-based ordinal of the version within its lineage.
  content_hash, -- Hash of the immutable bytes this version observed, shared by lineages carrying identical content.
  source_version_ref, -- The connector revision or etag for this snapshot, null when the source has none.
  status, -- Processing status of the version, such as ready or failed.
  current_representation_id, -- The reading of this version that is currently live, null while no reading has completed.
  ingested_at, -- Transaction-time origin: when this deployment ingested the snapshot.
  source_modified_at, -- When the source says this snapshot was authored, null when the source gives no date.
  published_at, -- The document's own publication date for this snapshot, null when unknown.
  language, -- Detected primary language of this snapshot, null when undetected.
  superseded_at, -- When a newer version became current, null while this version is still the lineage's current one.
  is_current_version -- True only for the lineage's current snapshot.
) AS
 SELECT v.version_id,
    v.doc_id,
    v.version_no,
    v.content_hash,
    v.source_version_ref,
    v.status::text AS status,
    v.current_representation_id,
    v.ingested_at,
    v.source_modified_at,
    v.published_at,
    v.language,
    v.superseded_at,
    NOT v.version_id IS DISTINCT FROM d.current_version_id AS is_current_version
   FROM document_versions v
     JOIN documents d ON d.doc_id = v.doc_id AND d.deleted_at IS NULL
  WHERE v.deleted_at IS NULL;
COMMENT ON VIEW memory_v1.document_versions_visible IS
  'One row per non-tombstoned version of a live document lineage, keyed by version_id and joined to documents_live on doc_id. A tombstoned version and every version of a forgotten lineage are absent, which is why the whole schema authorizes version-derived rows through this relation rather than through document_versions directly. This is version history, not fact history: is_current_version says which snapshot the lineage currently points at, and no column here asserts what the system currently believes to be true. The view carries no counts.';

CREATE VIEW memory_v1.documents_live (
  doc_id, -- Stable lineage identity, unique within the deployment and never reused.
  source_kind, -- The connector family that produced the lineage, such as google_drive or upload.
  source_ref, -- The connector-native stable identifier, null for one-shot sources that have none.
  source_uri, -- The original location of the source, null when the source has no addressable location.
  title, -- Best-effort human title of the lineage, which is orientation text rather than asserted evidence.
  versioning_mode, -- The D55 currency mode of the lineage, either snapshot or living.
  origin, -- The D42 provenance stamp, either external or system_generated.
  first_seen_at, -- The instant this deployment first observed the lineage.
  last_observed_at, -- The instant the connector last observed the lineage, null when it has never been re-observed.
  current_version_id, -- The lineage's current snapshot, null when no non-tombstoned current version exists.
  current_version_no, -- The one-based ordinal of the current version within the lineage, null when there is no visible current version.
  current_version_status, -- Processing status of the current version, null when there is no visible current version.
  current_representation_id, -- The current ready reading of the current version, null when no ready representation exists.
  has_current_ready_content, -- True only when the lineage has a ready current version and a ready current representation, which is the precondition every current-content relation joins on.
  source_modified_at, -- When the source says the current snapshot was authored, which dates derived testimony.
  published_at, -- The document's own publication date on the current version, null when unknown.
  language, -- Detected primary language of the current version, null when undetected.
  archived_at -- When the lineage was archived (D159): its testimony ended and it is kept as history; null while live. Search and the context operations leave an archived lineage out unless asked.
) AS
 SELECT d.doc_id,
    d.source_kind,
    d.source_ref,
    d.source_uri,
    d.title,
    d.versioning_mode::text AS versioning_mode,
    d.origin::text AS origin,
    d.first_seen_at,
    d.last_observed_at,
    v.version_id AS current_version_id,
    v.version_no AS current_version_no,
    v.status::text AS current_version_status,
    r.representation_id AS current_representation_id,
    r.representation_id IS NOT NULL AND v.status = 'ready'::document_status AS has_current_ready_content,
    v.source_modified_at,
    v.published_at,
    v.language,
    d.archived_at
   FROM documents d
     LEFT JOIN document_versions v ON v.doc_id = d.doc_id AND v.version_id = d.current_version_id AND v.deleted_at IS NULL
     LEFT JOIN document_representations r ON r.version_id = v.version_id AND r.representation_id = v.current_representation_id AND r.status = 'ready'::text
  WHERE d.deleted_at IS NULL;
COMMENT ON VIEW memory_v1.documents_live IS
  'One row per document lineage that has not been forgotten, keyed by doc_id: the inventory. An archived lineage (D159) is listed with archived_at set; its claims are not current testimony, so every current-testimony relation leaves it out. A lineage hidden by forget is absent, and the current version and representation coordinates are produced only from a non-tombstoned version and a ready representation, so no column can name removed state. The two optional joins project coordinates of an already authorized lineage and admit no row of their own. This is a live-content relation, not a fact or evidence relation: title and source metadata are orientation, never asserted evidence, and the view carries no counts and no clock semantics beyond the observation instants it names.';

CREATE VIEW memory_v1.claims_visible_history (
  claim_id, -- Stable identity of this immutable claim.
  doc_id, -- The live lineage that asserted the claim.
  version_id, -- The non-tombstoned version the claim was extracted from.
  representation_id, -- The reading whose character offsets the claim's anchors use.
  chunk_id, -- The chunk the claim was extracted from.
  claim_text, -- The standalone assertion as extracted, which is source testimony rather than adjudicated truth.
  source_span, -- The verbatim slice of the source the claim derives from.
  char_start, -- Start character offset of source_span within the named representation's markdown.
  char_end, -- End character offset of source_span within the named representation's markdown.
  added_context, -- The substrings decontextualization added, each with the bundle source it came from.
  temporal_class, -- How the claim behaves over time, either static, dynamic, or atemporal; null when unclassified.
  is_attributed, -- True when the claim preserves an attribution, so it entails that someone said it rather than that it holds.
  audit_status, -- Result of the sampled independent grounding audit, defaulting to unaudited.
  kept_flagged, -- True when selection kept the claim but marked it for review.
  extractor_version, -- The extractor generation that produced the claim, which is part of the D54 extraction basis.
  asserted_at, -- Assertion-event time: when the source asserted this, null when the source carries no date.
  claim_valid_from, -- Immutable start of the world-time interval the SOURCE asserted, null for unbounded-before or unknown.
  claim_valid_until, -- Immutable end of that interval, null for open-per-source or unknown as disambiguated by claim_valid_precision.
  claim_valid_precision, -- Granularity of the asserted interval, from unknown through instant, day, month, quarter, and year to open.
  claim_valid_kind, -- Which world-interval was asserted, such as event_time or measurement_period; null when unclassified.
  ingested_at, -- Transaction-time: when this deployment extracted the claim.
  source_kind, -- The connector family of the asserting lineage.
  source_handle, -- Stable human-usable handle for the asserting lineage, formed from its connector-native identity.
  is_current_testimony -- True while this claim is the current transcription of its chunk under D54; false once a newer extraction generation or a living-mode version move superseded it.
) AS
 SELECT c.claim_id,
    c.doc_id,
    ch.version_id,
    ch.representation_id,
    c.chunk_id,
    c.claim_text,
    c.source_span,
    c.char_start,
    c.char_end,
    c.added_context,
    c.temporal_class::text AS temporal_class,
    c.is_attributed,
    c.audit_status::text AS audit_status,
    c.kept_flagged,
    c.extractor_version,
    c.asserted_at,
    c.claim_valid_from,
    c.claim_valid_until,
    c.claim_valid_precision::text AS claim_valid_precision,
    c.claim_valid_kind::text AS claim_valid_kind,
    c.ingested_at,
    dl.source_kind,
    (dl.source_kind || ':'::text) || COALESCE(dl.source_ref, dl.doc_id::text) AS source_handle,
    c.is_current_testimony
   FROM claims c
     JOIN chunks ch ON ch.chunk_id = c.chunk_id AND ch.doc_id = c.doc_id
     JOIN memory_v1.document_versions_visible vv ON vv.version_id = ch.version_id AND vv.doc_id = ch.doc_id
     JOIN document_representations representation ON representation.version_id = ch.version_id AND representation.representation_id = ch.representation_id AND representation.status = 'ready'::text
     JOIN memory_v1.documents_live dl ON dl.doc_id = c.doc_id;
COMMENT ON VIEW memory_v1.claims_visible_history IS
  'One row per claim whose source lineage is live and whose source version is not tombstoned, keyed by claim_id and joined to documents_live on doc_id and to document_versions_visible on version_id. This relation is IMMUTABLE SOURCE TESTIMONY and never answers what currently holds: claim_valid_from and claim_valid_until are the inclusive stored D41 window (an instant has equal endpoints). World-time overlap MUST use claims_canonical.canon_start / canon_end, which are the half-open canonical bounds; filtering these raw columns as a current-truth or overlap predicate is the wrong query — use facts_current for what holds now, and claims_canonical for as-of testimony. A null claim_valid_from means unbounded-before or unknown and a null claim_valid_until means open-per-source or unknown, disambiguated by claim_valid_precision. Claims of forgotten lineages and tombstoned versions are absent; is_current_testimony is D54 bookkeeping and never validity. The view carries no counts.';

CREATE VIEW v_memory_claim_carried_periodised (
  claim_id,
  doc_id,
  source_kind,
  source_handle,
  asserted_at,
  claim_valid_from,
  claim_valid_until,
  claim_valid_precision,
  claim_valid_kind
) AS
 SELECT c.claim_id,
    c.doc_id,
    dl.source_kind,
    (dl.source_kind || ':'::text) || COALESCE(dl.source_ref, dl.doc_id::text) AS source_handle,
    c.asserted_at,
    c.claim_valid_from,
    c.claim_valid_until,
    c.claim_valid_precision::text AS claim_valid_precision,
    c.claim_valid_kind::text AS claim_valid_kind
   FROM claims c
     JOIN memory_v1.documents_live dl ON dl.doc_id = c.doc_id
  WHERE c.is_current_testimony AND (EXISTS ( SELECT 1
           FROM document_version_scope mode_row
          WHERE mode_row.doc_id = c.doc_id AND mode_row.periodised)) AND NOT (EXISTS ( SELECT 1
           FROM memory_v1.claims_visible_history origin
          WHERE origin.claim_id = c.claim_id)) AND (EXISTS ( SELECT 1
           FROM chunk_claims occurrence
             JOIN chunks ch ON ch.chunk_id = occurrence.chunk_id AND ch.doc_id = c.doc_id
             JOIN document_versions v ON v.version_id = ch.version_id AND v.current_representation_id = ch.representation_id AND v.deleted_at IS NULL
             JOIN document_representations representation ON representation.representation_id = ch.representation_id AND representation.status = 'ready'::text
          WHERE occurrence.claim_id = c.claim_id));
COMMENT ON VIEW v_memory_claim_carried_periodised IS
  'D140 §3.4: current-testimony claims of periodised lineages whose origin version is no longer visible but which a non-deleted version still carries in its current reading (a D56 reuse occurrence). D135 keeps such a claim current; this view lets the fact authority views count and show it through that occurrence. Claims whose origin is visible are absent (claims_visible_history already has them). Not part of memory_v1 and never granted to a query role.';

CREATE VIEW v_memory_claim_history_by_id (
  claim_id,
  doc_id
) AS
 SELECT claim.claim_id,
    claim.doc_id
   FROM claims claim
     JOIN memory_v1.documents_live doc ON doc.doc_id = claim.doc_id
  WHERE (EXISTS ( SELECT 1
           FROM LATERAL ( SELECT ch.version_id,
                    ch.representation_id
                   FROM chunks ch
                  WHERE ch.chunk_id = claim.chunk_id AND NOT ch.doc_id IS DISTINCT FROM claim.doc_id
                 OFFSET 0) origin
             CROSS JOIN LATERAL ( SELECT 1 AS "?column?"
                   FROM memory_v1.document_versions_visible version
                  WHERE version.doc_id = claim.doc_id AND version.version_id = origin.version_id
                 OFFSET 0) visible
             CROSS JOIN LATERAL ( SELECT 1 AS "?column?"
                   FROM document_representations reading
                  WHERE reading.version_id = origin.version_id AND reading.representation_id = origin.representation_id AND reading.status = 'ready'::text
                 OFFSET 0) ready));
COMMENT ON VIEW v_memory_claim_history_by_id IS
  'Private native fact source lookup. Binds a claim origin to its live document, visible version and ready reading, including a superseded version or replaced reading. Broad SQL uses claims_visible_history.';

CREATE VIEW memory_v1.claims_live (
  claim_id, -- Stable identity of this immutable claim.
  doc_id, -- The live lineage that asserted the claim.
  version_id, -- The non-tombstoned version the claim was extracted from.
  representation_id, -- The reading whose character offsets the claim's anchors use.
  chunk_id, -- The chunk the claim was extracted from.
  claim_text, -- The standalone assertion as extracted, which is source testimony rather than adjudicated truth.
  source_span, -- The verbatim slice of the source the claim derives from.
  char_start, -- Start character offset of source_span within the named representation's markdown.
  char_end, -- End character offset of source_span within the named representation's markdown.
  added_context, -- The substrings decontextualization added, each with the bundle source it came from.
  temporal_class, -- How the claim behaves over time, either static, dynamic, or atemporal; null when unclassified.
  is_attributed, -- True when the claim preserves an attribution, so it entails that someone said it rather than that it holds.
  audit_status, -- Result of the sampled independent grounding audit, defaulting to unaudited.
  kept_flagged, -- True when selection kept the claim but marked it for review.
  extractor_version, -- The extractor generation that produced the claim, which is part of the D54 extraction basis.
  asserted_at, -- Assertion-event time: when the source asserted this, null when the source carries no date.
  claim_valid_from, -- Immutable start of the world-time interval the SOURCE asserted, null for unbounded-before or unknown.
  claim_valid_until, -- Immutable end of that interval, null for open-per-source or unknown as disambiguated by claim_valid_precision.
  claim_valid_precision, -- Granularity of the asserted interval, from unknown through instant, day, month, quarter, and year to open.
  claim_valid_kind, -- Which world-interval was asserted, such as event_time or measurement_period; null when unclassified.
  ingested_at, -- Transaction-time: when this deployment extracted the claim.
  source_kind, -- The connector family of the asserting lineage.
  source_handle -- Stable human-usable handle for the asserting lineage, formed from its connector-native identity.
) AS
 SELECT claim_id,
    doc_id,
    version_id,
    representation_id,
    chunk_id,
    claim_text,
    source_span,
    char_start,
    char_end,
    added_context,
    temporal_class,
    is_attributed,
    audit_status,
    kept_flagged,
    extractor_version,
    asserted_at,
    claim_valid_from,
    claim_valid_until,
    claim_valid_precision,
    claim_valid_kind,
    ingested_at,
    source_kind,
    source_handle
   FROM memory_v1.claims_visible_history h
  WHERE is_current_testimony;
COMMENT ON VIEW memory_v1.claims_live IS
  'One row per current-testimony claim, keyed by claim_id: the subset of claims_visible_history whose D54 currency flag is still set. Like every claim relation this is IMMUTABLE SOURCE TESTIMONY, and "live" here means current transcription of a live source, never current truth: a claim in this relation can be contradicted by the adjudicated worldview, and querying its validity window to answer what holds now is the wrong query — start from facts_current and follow fact_claim_evidence_live back to here. The stored claim_valid_* window is inclusive D41 storage; world-time overlap belongs on claims_canonical. Claims of forgotten lineages and tombstoned versions are absent, and this relation is the sole claim input to the D54 counting path. The view carries no counts.';

CREATE VIEW v_memory_fact_claim_live (
  fact_kind,
  fact_id,
  claim_id,
  stance,
  doc_id,
  source_kind,
  source_handle,
  asserted_at,
  claim_valid_from,
  claim_valid_until,
  claim_valid_precision,
  claim_valid_kind,
  linked_at
) AS
 SELECT 'relation'::text AS fact_kind,
    evidence.relation_id AS fact_id,
    evidence.claim_id,
    evidence.stance::text AS stance,
    claim.doc_id,
    claim.source_kind,
    claim.source_handle,
    claim.asserted_at,
    claim.claim_valid_from,
    claim.claim_valid_until,
    claim.claim_valid_precision,
    claim.claim_valid_kind,
    evidence.created_at AS linked_at
   FROM relation_evidence evidence
     JOIN ( SELECT claims_live.claim_id,
            claims_live.doc_id,
            claims_live.source_kind,
            claims_live.source_handle,
            claims_live.asserted_at,
            claims_live.claim_valid_from,
            claims_live.claim_valid_until,
            claims_live.claim_valid_precision,
            claims_live.claim_valid_kind
           FROM memory_v1.claims_live
        UNION ALL
         SELECT v_memory_claim_carried_periodised.claim_id,
            v_memory_claim_carried_periodised.doc_id,
            v_memory_claim_carried_periodised.source_kind,
            v_memory_claim_carried_periodised.source_handle,
            v_memory_claim_carried_periodised.asserted_at,
            v_memory_claim_carried_periodised.claim_valid_from,
            v_memory_claim_carried_periodised.claim_valid_until,
            v_memory_claim_carried_periodised.claim_valid_precision,
            v_memory_claim_carried_periodised.claim_valid_kind
           FROM v_memory_claim_carried_periodised) claim ON claim.claim_id = evidence.claim_id AND claim.doc_id = evidence.doc_id
UNION ALL
 SELECT 'observation'::text AS fact_kind,
    evidence.observation_id AS fact_id,
    evidence.claim_id,
    evidence.stance::text AS stance,
    claim.doc_id,
    claim.source_kind,
    claim.source_handle,
    claim.asserted_at,
    claim.claim_valid_from,
    claim.claim_valid_until,
    claim.claim_valid_precision,
    claim.claim_valid_kind,
    evidence.created_at AS linked_at
   FROM observation_evidence evidence
     JOIN ( SELECT claims_live.claim_id,
            claims_live.doc_id,
            claims_live.source_kind,
            claims_live.source_handle,
            claims_live.asserted_at,
            claims_live.claim_valid_from,
            claims_live.claim_valid_until,
            claims_live.claim_valid_precision,
            claims_live.claim_valid_kind
           FROM memory_v1.claims_live
        UNION ALL
         SELECT v_memory_claim_carried_periodised.claim_id,
            v_memory_claim_carried_periodised.doc_id,
            v_memory_claim_carried_periodised.source_kind,
            v_memory_claim_carried_periodised.source_handle,
            v_memory_claim_carried_periodised.asserted_at,
            v_memory_claim_carried_periodised.claim_valid_from,
            v_memory_claim_carried_periodised.claim_valid_until,
            v_memory_claim_carried_periodised.claim_valid_precision,
            v_memory_claim_carried_periodised.claim_valid_kind
           FROM v_memory_claim_carried_periodised) claim ON claim.claim_id = evidence.claim_id AND claim.doc_id = evidence.doc_id;
COMMENT ON VIEW v_memory_fact_claim_live IS
  'Private single authority for a current-testimony claim-to-fact association. It binds every evidence row to the exact live claim lineage but deliberately does not assert that the referenced fact is visible; public fact relations add v_memory_fact_visible exactly once. Not part of memory_v1 and never granted to a query role.';

CREATE VIEW v_memory_evidence_lineage_live (
  fact_kind,
  fact_id,
  doc_id,
  stance,
  source_kind,
  source_handle,
  claim_count,
  representative_claim_id,
  asserted_from,
  asserted_to
) AS
 SELECT fact_kind,
    fact_id,
    doc_id,
    stance,
    source_kind,
    source_handle,
    count(*) AS claim_count,
    (array_agg(claim_id ORDER BY asserted_at DESC NULLS LAST, claim_id))[1] AS representative_claim_id,
    min(asserted_at) AS asserted_from,
    max(asserted_at) AS asserted_to
   FROM v_memory_fact_claim_live evidence
  GROUP BY fact_kind, fact_id, doc_id, stance, source_kind, source_handle;
COMMENT ON VIEW v_memory_evidence_lineage_live IS
  'Private single authority for D54 current-testimony lineage aggregation, at one fact by document lineage by stance. It consumes v_memory_fact_claim_live and deliberately does not assert fact visibility; public fact relations add v_memory_fact_visible exactly once. Not part of memory_v1 and never granted to a query role.';

CREATE VIEW v_memory_fact_source_qualified (
  fact_kind,
  fact_id,
  subject_entity_id,
  predicate,
  object_entity_id,
  statement,
  fact_label,
  valid_from,
  valid_until,
  ingested_at,
  invalidated_at,
  contradiction_group,
  confidence,
  evidence_count_current,
  contradict_count_current,
  support_state_current,
  valid_precision
) AS
 SELECT fact.fact_kind,
    fact.fact_id,
    fact.subject_entity_id,
    fact.predicate,
    fact.object_entity_id,
    fact.statement,
    fact.fact_label,
    fact.valid_from,
    fact.valid_until,
    fact.ingested_at,
    fact.invalidated_at,
    fact.contradiction_group,
    fact.confidence,
    counts.supports AS evidence_count_current,
    counts.contradicts AS contradict_count_current,
        CASE
            WHEN (EXISTS ( SELECT 1
               FROM review_queue queue
              WHERE queue.item_kind = 'support_withdrawn'::review_item_kind AND (queue.status = ANY (ARRAY['pending'::review_status, 'deferred'::review_status])) AND (queue.candidate ->> 'fact_kind'::text) = fact.fact_kind AND (queue.candidate ->> 'fact_id'::text) = fact.fact_id::text AND NOT (EXISTS ( SELECT 1
                       FROM claims moot_claim
                         JOIN documents moot_document ON moot_document.doc_id = moot_claim.doc_id
                      WHERE moot_claim.claim_id = ((queue.candidate ->> 'claim_id'::text)::uuid) AND moot_document.archived_at IS NOT NULL)))) THEN 'withdrawn'::text
            ELSE 'current'::text
        END AS support_state_current,
    fact.valid_precision
   FROM ( SELECT 'relation'::text AS "?column?",
            r.relation_id,
            subject_survivor.survivor_entity_id,
            r.predicate,
            object_survivor.survivor_entity_id,
            NULL::text AS text,
            r.fact_label,
            r.valid_from,
            r.valid_until,
            r.ingested_at,
            r.invalidated_at,
            r.contradiction_group,
            r.confidence,
            r.valid_precision::text AS valid_precision
           FROM relations r
             JOIN v_memory_entity_survivor subject_survivor ON subject_survivor.entity_id = r.subject_entity_id
             JOIN v_memory_entity_survivor object_survivor ON object_survivor.entity_id = r.object_entity_id
          WHERE (EXISTS ( SELECT 1
                   FROM relation_evidence evidence
                     JOIN ( SELECT claims_visible_history.claim_id,
                            claims_visible_history.doc_id
                           FROM memory_v1.claims_visible_history
                        UNION ALL
                         SELECT v_memory_claim_carried_periodised.claim_id,
                            v_memory_claim_carried_periodised.doc_id
                           FROM v_memory_claim_carried_periodised) claim ON claim.claim_id = evidence.claim_id AND claim.doc_id = evidence.doc_id
                  WHERE evidence.relation_id = r.relation_id))
        UNION ALL
         SELECT 'observation'::text,
            o.observation_id,
            subject_survivor.survivor_entity_id,
            NULL::text AS text,
            NULL::uuid AS uuid,
            o.statement,
            o.obs_label,
            o.valid_from,
            o.valid_until,
            o.ingested_at,
            o.invalidated_at,
            o.contradiction_group,
            o.confidence,
            o.valid_precision::text AS valid_precision
           FROM observations o
             JOIN v_memory_entity_survivor subject_survivor ON subject_survivor.entity_id = o.subject_entity_id
          WHERE (EXISTS ( SELECT 1
                   FROM observation_evidence evidence
                     JOIN ( SELECT claims_visible_history.claim_id,
                            claims_visible_history.doc_id
                           FROM memory_v1.claims_visible_history
                        UNION ALL
                         SELECT v_memory_claim_carried_periodised.claim_id,
                            v_memory_claim_carried_periodised.doc_id
                           FROM v_memory_claim_carried_periodised) claim ON claim.claim_id = evidence.claim_id AND claim.doc_id = evidence.doc_id
                  WHERE evidence.observation_id = o.observation_id))) fact(fact_kind, fact_id, subject_entity_id, predicate, object_entity_id, statement, fact_label, valid_from, valid_until, ingested_at, invalidated_at, contradiction_group, confidence, valid_precision)
     LEFT JOIN LATERAL ( SELECT count(*) FILTER (WHERE lineage.stance = 'supports'::text) AS supports,
            count(*) FILTER (WHERE lineage.stance = 'contradicts'::text) AS contradicts
           FROM v_memory_evidence_lineage_live lineage
          WHERE lineage.fact_kind = fact.fact_kind AND lineage.fact_id = fact.fact_id) counts ON true;
COMMENT ON VIEW v_memory_fact_source_qualified IS
  'Private D153 source and presentation authority. Preserves D140 historical or carried claim coordinates and D54 live lineage counts; entity endpoints still require entities_current. Never granted to a query role.';

CREATE VIEW memory_v1.sections_live (
  section_id, -- Stable identity of this section node.
  doc_id, -- The live lineage the section belongs to.
  version_id, -- The lineage's current version, whose bytes this section indexes.
  representation_id, -- The current ready reading whose character offsets this section uses.
  structure_generation_id, -- The D79 structure generation that produced this tree, always the representation's current generation.
  parent_section_id, -- The parent node in the section tree, null for the root section.
  node_path, -- Materialized path such as 0.2.1, unique within the structure generation.
  heading_level, -- Source heading depth from one to six, null when the section carries no heading.
  title, -- Section title as read from the source, null when the section has none.
  normalized_title, -- Case-folded and trimmed title used for stable matching, empty when there is no title.
  role, -- Structural role of the section, such as body, references, or boilerplate.
  ordinal, -- Position of the section among its siblings.
  block_start, -- First block ordinal of the section on the deterministic block grid.
  block_end, -- Last block ordinal of the section, inclusive.
  char_start, -- Start character offset of the section within this representation's markdown.
  char_end, -- End character offset of the section within this representation's markdown.
  page_start, -- First source page of the section, null when the source is not paginated.
  page_end, -- Last source page of the section, null when the source is not paginated.
  summary, -- Section summary generated for navigation and context; it is labeled orientation text and is never asserted evidence.
  section_key, -- Stable source-chosen key of the section from a trailing heading attribute, unique within the structure generation, null when the heading declares none.
  own_content_hash, -- Hash of the section's own ordered block hashes with its children excluded, null until the section has been indexed.
  subtree_content_hash -- Hash of every block hash in the section span including its children, null until the section has been indexed.
) AS
 SELECT s.section_id,
    s.doc_id,
    s.version_id,
    s.representation_id,
    s.structure_generation_id,
    parent.section_id AS parent_section_id,
    s.node_path,
    s.heading_level,
    s.title,
    s.normalized_title,
    s.role::text AS role,
    s.ordinal,
    s.block_start,
    s.block_end,
    s.char_start,
    s.char_end,
    s.page_start,
    s.page_end,
    s.summary,
    s.section_key,
    s.own_content_hash,
    s.subtree_content_hash
   FROM document_sections s
     JOIN memory_v1.documents_live dl ON dl.doc_id = s.doc_id AND dl.current_version_id = s.version_id AND dl.current_representation_id = s.representation_id AND dl.has_current_ready_content
     JOIN document_representations r ON r.version_id = s.version_id AND r.representation_id = s.representation_id AND r.current_structure_generation_id = s.structure_generation_id
     LEFT JOIN document_sections parent ON parent.section_id = s.parent_section_id AND parent.doc_id = s.doc_id AND parent.version_id = s.version_id AND parent.representation_id = s.representation_id AND parent.structure_generation_id = s.structure_generation_id;
COMMENT ON VIEW memory_v1.sections_live IS
  'One row per section of the current ready representation of a live lineage, keyed by section_id and joined to documents_live on doc_id. Sections of a superseded version, of a non-ready reading, of a superseded D79 structure generation, and of a forgotten lineage are all absent, so a node_path resolves to exactly one live tree. Character and block offsets are meaningful only against the named representation. The summary column is orientation text, not evidence, and the view carries no counts and no validity clocks.';

CREATE VIEW memory_v1.chunks_live (
  chunk_id, -- Stable identity of this retrieval unit within the current reading.
  doc_id, -- The live lineage the chunk belongs to.
  version_id, -- The lineage's current version the chunk was cut from.
  representation_id, -- The current ready reading whose block grid and offsets the chunk uses.
  section_id, -- The section containing the chunk, null when the chunk has no section in the current structure generation.
  ordinal, -- Position of the chunk within the document.
  block_start, -- First block ordinal packed into the chunk.
  block_end, -- Last block ordinal packed into the chunk, inclusive.
  char_start, -- Start character offset of the chunk within this representation's markdown.
  char_end, -- End character offset of the chunk within this representation's markdown.
  token_count, -- Token length of the chunk, null when it was never measured.
  chunk_content_hash, -- Hash of the chunk's ordered block hashes, which is its content identity.
  extraction_input_hash, -- Hash of the stable extraction inputs, which is the reuse key that avoids re-extracting unchanged content.
  embedding_text_hash, -- Hash of the exact text that was embedded under the D80 policy, null when the chunk has not been embedded.
  location_facts, -- The deterministic D80 location facts as structured data, null when no policy generation has stamped the chunk.
  location_header, -- The deterministic D80 location header prepended to the embedded text; it is generated orientation text and is never asserted evidence.
  embedding_input_policy_version, -- The D80 embedding-input policy in force for this chunk, null when unstamped.
  policy_generation, -- The generation label of that policy application, null when unstamped.
  embedder_generation, -- The embedder generation that produced the chunk vector, null when the chunk has not been embedded.
  chunker_version, -- The chunker configuration that produced this cut, null on rows written before the stamp existed.
  prefixer_version, -- The context-prefixer generation for this chunk, null when no prefix was generated.
  created_at, -- When the chunk row was written, which is a processing instant rather than a world-time clock.
  text_origin_at -- When the words of the chunk were first written in this lineage as far as the engine knows, which dates its fresh claims; null on chunks cut before the time was recorded or when the version has no date.
) AS
 SELECT c.chunk_id,
    c.doc_id,
    c.version_id,
    c.representation_id,
    sec.section_id,
    c.ordinal,
    c.block_start,
    c.block_end,
    c.char_start,
    c.char_end,
    c.token_count,
    c.chunk_content_hash,
    c.extraction_input_hash,
    c.embedding_text_hash,
    c.location_facts_json AS location_facts,
    c.location_header,
    c.embedding_input_policy_version,
    c.policy_generation,
    c.embedding_version AS embedder_generation,
    c.chunker_version,
    c.prefixer_version,
    c.created_at,
    c.text_origin_at
   FROM chunks c
     JOIN memory_v1.documents_live dl ON dl.doc_id = c.doc_id AND dl.current_version_id = c.version_id AND dl.current_representation_id = c.representation_id AND dl.has_current_ready_content
     LEFT JOIN memory_v1.sections_live sec ON sec.section_id = c.section_id AND sec.doc_id = c.doc_id AND sec.version_id = c.version_id AND sec.representation_id = c.representation_id;
COMMENT ON VIEW memory_v1.chunks_live IS
  'One row per chunk coordinate in the current ready representation of a live lineage, keyed by chunk_id and joined to documents_live on doc_id and to sections_live on section_id. This relation is metadata only and deliberately carries no authoritative body column: chunk text is returned solely by the confirmed body-fetch path, which re-verifies the coordinate and the content and embedding hashes before any bytes leave the system. Chunks of superseded versions, non-ready readings, and forgotten lineages are absent, and a section_id is exposed only when that section belongs to the representation''s current structure generation. The location header is generated orientation text, never evidence; the view carries no counts and no validity clocks.';

CREATE VIEW v_memory_mention_current_content (
  mention_id,
  doc_id,
  version_id,
  representation_id,
  chunk_id,
  section_id,
  claim_id,
  surface_form,
  normalized_lemma,
  canonical_name_form,
  emitted_type, -- Vacated after D96: this compatibility output position always returns NULL because extraction emits entity names rather than type classes; the source and canonical spellings remain available on this mention.
  type_confidence, -- Vacated after D96: this compatibility output position always returns NULL because extraction no longer produces an entity-class confidence; resolution confidence remains available separately.
  language,
  char_start,
  char_end,
  created_at,
  survivor_entity_id,
  resolution_method,
  resolution_confidence,
  resolution_is_new_entity,
  resolved_at
) AS
 SELECT m.mention_id,
    cl.doc_id,
    cl.version_id,
    cl.representation_id,
    cl.chunk_id,
    cl.section_id,
    mc.claim_id,
    m.surface_form,
    m.normalized_lemma,
    m.canonical_name_form,
    NULL::text AS emitted_type,
    NULL::real AS type_confidence,
    m.language,
    m.char_start,
    m.char_end,
    m.created_at,
    s.survivor_entity_id,
    live.method::text AS resolution_method,
    live.confidence AS resolution_confidence,
    live.is_new_entity AS resolution_is_new_entity,
    live.decided_at AS resolved_at
   FROM mentions m
     JOIN memory_v1.chunks_live cl ON cl.chunk_id = m.chunk_id AND cl.doc_id = m.doc_id
     LEFT JOIN memory_v1.claims_visible_history mc ON mc.claim_id = m.claim_id AND mc.doc_id = cl.doc_id
     LEFT JOIN LATERAL ( SELECT rd.entity_id,
            rd.method,
            rd.confidence,
            rd.is_new_entity,
            rd.decided_at
           FROM resolution_decisions rd
          WHERE rd.mention_id = m.mention_id AND rd.superseded_by IS NULL
          ORDER BY rd.decided_at DESC, rd.decision_id DESC
         LIMIT 1) live ON true
     LEFT JOIN LATERAL ( SELECT survivor.survivor_entity_id
           FROM v_memory_entity_survivor survivor
          WHERE survivor.entity_id = live.entity_id
         OFFSET 0) s ON true;
COMMENT ON VIEW v_memory_mention_current_content IS
  'Private single definition of a mention in current content: exactly one row per mention whose chunk is a current-content chunk of the lineage the mention itself names, carrying the mention''s coordinates and the survivor of its one live, unsuperseded resolution decision. Both mentions_live and entity_document_mentions are projections of this relation, so a count and the transcript it counts cannot disagree. Not part of memory_v1 and never granted to a query role. emitted_type and type_confidence are vacated (always NULL) after D96.';

CREATE VIEW memory_v1.entity_document_mentions (
  entity_id, -- The survivor entity, with merge redirects already resolved.
  doc_id, -- The live lineage the entity is mentioned in.
  mention_count, -- Exact count of the mentions of this survivor in this lineage's current content.
  first_mentioned_at, -- When the earliest counted mention was recorded.
  last_mentioned_at -- When the latest counted mention was recorded.
) AS
 SELECT h.survivor_entity_id AS entity_id,
    h.doc_id,
    count(*) AS mention_count,
    min(h.created_at) AS first_mentioned_at,
    max(h.created_at) AS last_mentioned_at
   FROM v_memory_mention_current_content h
     JOIN entities e ON e.entity_id = h.survivor_entity_id AND e.status = 'active'::entity_status
  GROUP BY h.survivor_entity_id, h.doc_id;
COMMENT ON VIEW memory_v1.entity_document_mentions IS
  'One row per survivor entity and live document lineage, keyed by (entity_id, doc_id) and joined to entities_current on entity_id and documents_live on doc_id. The mention count is EXACT rather than sampled or capped, and it counts exactly the mentions this deployment can still show: one for every row of mentions_live in this lineage whose resolution names this survivor, and nothing else. Mentions of forgotten lineages, mentions of superseded versions and non-current readings, mentions with no chunk coordinate, mentions whose own lineage disagrees with their chunk''s, and mentions whose resolution has been superseded are therefore counted nowhere — a mention of superseded content is not live content and is not counted. Merge redirects are resolved before counting, so a merged entity contributes to its survivor and never appears on its own. The clocks are mention-recording instants, not world-validity, and this relation carries no evidence and no fact semantics.';

CREATE VIEW memory_v1.entities_current (
  entity_id, -- Stable survivor identity, which is never reused and never rewritten by a merge.
  entity_type, -- Vacated after D96: this compatibility output position always returns NULL because identity is the entity_id and no entity class is stored; use observation or profile fact text for kind-like retrieval.
  canonical_name, -- Preferred display name of the entity.
  normalized_name, -- Accent-folded lower-case form of the canonical name, used for matching.
  type_confidence, -- Vacated after D96: this compatibility output position always returns NULL because the removed entity-class vote has no confidence value; identity decisions are recorded by resolution tier and confidence instead.
  profile_summary, -- Registry-maintained blurb about the entity; it is labeled orientation text and is never asserted evidence.
  live_mention_count, -- Exact count of the mentions of this entity in the CURRENT content of live lineages, which is zero when every mention of it survives only in a superseded version.
  live_document_count, -- Exact count of the live document lineages whose CURRENT content mentions this entity, which is zero for the same reason.
  graph_degree, -- Deprecated compatibility scalar fixed at zero after D98; consumers compute live relation degree from PostgreSQL adjacency.
  created_at, -- When the entity was minted.
  updated_at -- When the entity registry row was last maintained.
) AS
 SELECT e.entity_id,
    NULL::text AS entity_type,
    e.canonical_name,
    e.normalized_name,
    NULL::real AS type_confidence,
    e.profile_summary,
    live.mention_count AS live_mention_count,
    live.document_count AS live_document_count,
    e.graph_degree::bigint AS graph_degree,
    e.created_at,
    e.updated_at
   FROM entities e
     LEFT JOIN LATERAL ( SELECT COALESCE(sum(edm.mention_count), 0::numeric)::bigint AS mention_count,
            count(*) AS document_count
           FROM memory_v1.entity_document_mentions edm
          WHERE edm.entity_id = e.entity_id) live ON true
  WHERE e.status = 'active'::entity_status AND e.merged_into IS NULL AND (EXISTS ( WITH members(entity_id) AS (
                 SELECT e.entity_id
                UNION ALL
                 SELECT survivor.entity_id
                   FROM v_memory_entity_survivor survivor
                  WHERE survivor.survivor_entity_id = e.entity_id AND survivor.entity_id <> e.entity_id
                )
         SELECT 1
           FROM members
          WHERE (EXISTS ( SELECT 1
                   FROM documents document
                  WHERE document.document_entity_id = members.entity_id AND document.deleted_at IS NULL
                  ORDER BY (document.doc_id::text COLLATE "C")
                 OFFSET 0
                 LIMIT 1)) OR (EXISTS ( SELECT 1
                   FROM LATERAL ( SELECT decision.mention_id,
                            decision.decision_id
                           FROM resolution_decisions decision
                          WHERE decision.entity_id = members.entity_id AND decision.superseded_by IS NULL
                         OFFSET 0) resolved
                     CROSS JOIN LATERAL ( SELECT latest_1.decision_id
                           FROM resolution_decisions latest_1
                          WHERE latest_1.mention_id = resolved.mention_id AND latest_1.superseded_by IS NULL
                          ORDER BY latest_1.decided_at DESC, latest_1.decision_id DESC
                         LIMIT 1) latest
                     CROSS JOIN LATERAL ( SELECT mention_1.doc_id,
                            mention_1.chunk_id
                           FROM mentions mention_1
                          WHERE mention_1.mention_id = resolved.mention_id AND latest.decision_id = resolved.decision_id
                         OFFSET 0) mention
                     CROSS JOIN LATERAL ( SELECT chunk_1.doc_id,
                            chunk_1.version_id,
                            chunk_1.representation_id
                           FROM chunks chunk_1
                          WHERE chunk_1.chunk_id = mention.chunk_id AND chunk_1.doc_id = mention.doc_id
                         OFFSET 0) chunk
                     CROSS JOIN LATERAL ( SELECT version_1.version_id
                           FROM memory_v1.document_versions_visible version_1
                          WHERE version_1.version_id = chunk.version_id AND version_1.doc_id = chunk.doc_id
                         OFFSET 0) version
                     CROSS JOIN LATERAL ( SELECT representation_1.representation_id
                           FROM document_representations representation_1
                          WHERE representation_1.version_id = version.version_id AND representation_1.representation_id = chunk.representation_id AND representation_1.status = 'ready'::text
                         OFFSET 0) representation))));
COMMENT ON VIEW memory_v1.entities_current IS
  'One row per externally visible survivor entity, keyed by entity_id. Membership requires SURVIVING PROVENANCE, which is an explicit association to at least one live document lineage: a mention of this survivor in any non-tombstoned version of a live lineage, or a live document-entity bridge. An entity whose every source has been forgotten is therefore absent rather than orphaned, and merged entities are absent because a merge redirects to a survivor instead of rewriting history. MEMBERSHIP AND THE COUNTS ANSWER DIFFERENT QUESTIONS, and the difference is deliberate: the two counts are exact over CURRENT content only — they equal this entity''s rows in mentions_live and entity_document_mentions — so an entity whose only mention sits in a superseded version of a live lineage is published here with both counts at zero and has no row in entity_document_mentions at all. A zero count is not an absence of provenance. graph_degree is a deprecated compatibility scalar fixed at zero after D98 because current adjacency is computed from live PostgreSQL relations; profile_summary is orientation text, never evidence; and the clocks are registry maintenance instants that carry no world-validity meaning. After D96, entity_type and type_confidence are vacated (always NULL); identity is the entity_id.';

CREATE VIEW v_memory_fact_visible (
  fact_kind,
  fact_id,
  subject_entity_id,
  predicate,
  object_entity_id,
  statement,
  fact_label,
  valid_from,
  valid_until,
  ingested_at,
  invalidated_at,
  contradiction_group,
  confidence,
  evidence_count_current,
  contradict_count_current,
  support_state_current,
  valid_precision
) AS
 SELECT fact_kind,
    fact_id,
    subject_entity_id,
    predicate,
    object_entity_id,
    statement,
    fact_label,
    valid_from,
    valid_until,
    ingested_at,
    invalidated_at,
    contradiction_group,
    confidence,
    evidence_count_current,
    contradict_count_current,
    support_state_current,
    valid_precision
   FROM v_memory_fact_source_qualified fact
  WHERE (EXISTS ( SELECT 1
           FROM memory_v1.entities_current subject
          WHERE subject.entity_id = fact.subject_entity_id)) AND (fact_kind = 'observation'::text OR (EXISTS ( SELECT 1
           FROM memory_v1.entities_current object
          WHERE object.entity_id = fact.object_entity_id)));
COMMENT ON VIEW v_memory_fact_visible IS
  'Private single authority for historically visible fact membership. A relation or observation appears only when every entity endpoint resolves to entities_current and at least one evidence association binds a fully visible historical claim coordinate. Both facts_visible_history and fact_claim_evidence_live consume this helper, so the fact catalog and its evidence bridge cannot disagree. Not part of memory_v1 and never granted to a query role.';

CREATE VIEW v_memory_page_citation_visible (
  artifact_id,
  role,
  target_kind,
  target_id,
  claim_chunk_content_hash
) AS
 SELECT e.artifact_id,
    e.role::text AS role,
        CASE
            WHEN e.claim_lineage_id IS NOT NULL THEN 'claim'::text
            ELSE 'document'::text
        END AS target_kind,
    COALESCE(e.claim_lineage_id, e.doc_id) AS target_id,
    e.claim_chunk_content_hash
   FROM knowledge_artifact_evidence e
  WHERE (e.claim_lineage_id IS NOT NULL OR e.relation_id IS NULL) AND (EXISTS ( SELECT 1
           FROM memory_v1.documents_live d
          WHERE d.doc_id = COALESCE(e.claim_lineage_id, e.doc_id)))
UNION ALL
 SELECT e.artifact_id,
    e.role::text AS role,
    'relation'::text AS target_kind,
    e.relation_id AS target_id,
    e.claim_chunk_content_hash
   FROM knowledge_artifact_evidence e
  WHERE e.claim_lineage_id IS NULL AND e.relation_id IS NOT NULL AND (EXISTS ( SELECT 1
           FROM v_memory_fact_visible fact
          WHERE fact.fact_kind = 'relation'::text AND fact.fact_id = e.relation_id));
COMMENT ON VIEW v_memory_page_citation_visible IS
  'Private single definition of a knowledge citation whose target is still visible: one row per citation link whose cited lineage is live or whose cited relation still has surviving provenance. Both the membership gate of pages_live and the per-link projection of page_evidence_visible read it, so a page cannot be published with provenance its links cannot show. Not part of memory_v1 and never granted to a query role.';

CREATE VIEW memory_v1.pages_live (
  artifact_id, -- Stable identity of this knowledge artifact.
  layer, -- Content tier of the artifact, one of K1, K2, or K3.
  page_kind, -- Ownership contract of the body, either compiled when machine-owned or authored when human-owned.
  git_path, -- Path of the artifact's file in the knowledge repository.
  kind, -- Free-form editorial kind such as summary or profile, null when unset.
  parent_artifact_id, -- Parent artifact in the compile tree, exposed only while that parent is itself visible and null otherwise.
  page_summary, -- Writer-emitted abstract of the page; it is compiled orientation prose and is never asserted evidence.
  status, -- Lifecycle status of the artifact, one of active, stale, or quarantined.
  last_compiled_at, -- When the artifact was last compiled, null when it has never been compiled.
  is_stale, -- True when a compiled artifact is known to lag its inputs, either by status or by an unprocessed refresh.
  open_review_flags, -- Exact count of unprocessed authored-review flags on the artifact, always zero for a compiled page.
  redaction_required -- True when an open authored-review flag asks the author to redact content.
) AS
 SELECT a.artifact_id,
    a.layer::text AS layer,
    a.page_kind::text AS page_kind,
    a.git_path,
    a.kind,
    parent.artifact_id AS parent_artifact_id,
    a.page_summary,
    a.status::text AS status,
    a.last_compiled_at,
    a.page_kind = 'compiled'::knowledge_page_kind AND (a.status = 'stale'::knowledge_artifact_status OR (EXISTS ( SELECT 1
           FROM knowledge_refresh_queue q
          WHERE q.artifact_id = a.artifact_id AND q.processed_at IS NULL))) AS is_stale,
    flags.open_review_flags,
    flags.redaction_required
   FROM knowledge_artifacts a
     LEFT JOIN knowledge_artifacts parent ON parent.artifact_id = a.parent_artifact_id AND parent.status <> 'tombstoned'::knowledge_artifact_status AND (EXISTS ( SELECT 1
           FROM v_memory_page_citation_visible pc
          WHERE pc.artifact_id = parent.artifact_id))
     CROSS JOIN LATERAL ( SELECT count(*) AS open_review_flags,
            COALESCE(bool_or(COALESCE((q.payload ->> 'redaction_required'::text)::boolean, false)), false) AS redaction_required
           FROM knowledge_refresh_queue q
          WHERE q.artifact_id = a.artifact_id AND q.trigger = 'authored_review'::knowledge_trigger AND q.processed_at IS NULL AND a.page_kind = 'authored'::knowledge_page_kind) flags
  WHERE a.status <> 'tombstoned'::knowledge_artifact_status AND (EXISTS ( SELECT 1
           FROM v_memory_page_citation_visible c
          WHERE c.artifact_id = a.artifact_id));
COMMENT ON VIEW memory_v1.pages_live IS
  'One row per visible knowledge artifact, keyed by artifact_id and joined to page_evidence_visible on artifact_id. Membership is FAIL-CLOSED ON PROVENANCE as well as on status: an artifact appears only while it is not tombstoned AND at least one of its citations still points at a visible target, so a page whose every cited source has been forgotten leaves with them instead of surviving as compiled prose about content this deployment can no longer show. Both page kinds carry citations, so an artifact with none is anomalous rather than ordinary: it is absent here and counted in the operator quarantine report, where it can be recompiled or retired. A tombstoned parent, and a parent that is itself absent for either reason, is reported as null rather than dangling. Everything textual here is COMPILED ORIENTATION PROSE AT COMPILED GRAIN: page_summary is a writer''s abstract of cited evidence and can never be promoted to a live fact, and the artifact body itself lives in the knowledge repository rather than in this schema. The review-flag count is exact over unprocessed flags, is_stale means the compiled page is known to lag its inputs, and last_compiled_at is a processing instant rather than a validity clock.';

CREATE VIEW memory_v1.changes_visible (
  object_kind, -- Which kind of change event this is, naming both the changed object and the transition.
  event_id, -- Identity of the event within its own source, unique together with object_kind.
  object_id, -- The object that changed, joinable to the relation named by object_kind.
  occurred_at, -- When the change occurred, which is a transaction-time instant and never world validity.
  label -- Short human-readable label for the changed object, drawn only from objects that are themselves visible.
) AS
 WITH visible_facts AS MATERIALIZED (
         SELECT v_memory_fact_visible.fact_kind,
            v_memory_fact_visible.fact_id,
            v_memory_fact_visible.subject_entity_id,
            v_memory_fact_visible.predicate,
            v_memory_fact_visible.object_entity_id,
            v_memory_fact_visible.statement,
            v_memory_fact_visible.fact_label,
            v_memory_fact_visible.valid_from,
            v_memory_fact_visible.valid_until,
            v_memory_fact_visible.ingested_at,
            v_memory_fact_visible.invalidated_at,
            v_memory_fact_visible.contradiction_group,
            v_memory_fact_visible.confidence
           FROM v_memory_fact_visible
        )
 SELECT 'relation_ingest'::text AS object_kind,
    h.fact_id AS event_id,
    h.fact_id AS object_id,
    h.ingested_at AS occurred_at,
    COALESCE(h.fact_label, h.predicate) AS label
   FROM visible_facts h
  WHERE h.fact_kind = 'relation'::text
UNION ALL
 SELECT 'relation_invalidation'::text AS object_kind,
    h.fact_id AS event_id,
    h.fact_id AS object_id,
    h.invalidated_at AS occurred_at,
    COALESCE(h.fact_label, h.predicate) AS label
   FROM visible_facts h
  WHERE h.fact_kind = 'relation'::text AND h.invalidated_at IS NOT NULL
UNION ALL
 SELECT 'relation_supersession'::text AS object_kind,
    ra.adjudication_id AS event_id,
    h.fact_id AS object_id,
    ra.decided_at AS occurred_at,
    COALESCE(h.fact_label, h.predicate) AS label
   FROM relation_adjudications ra
     JOIN visible_facts h ON h.fact_kind = 'relation'::text AND h.fact_id = ra.relation_id
  WHERE ra.outcome = 'supersede'::adjudication_outcome
UNION ALL
 SELECT 'observation_ingest'::text AS object_kind,
    h.fact_id AS event_id,
    h.fact_id AS object_id,
    h.ingested_at AS occurred_at,
    COALESCE(h.fact_label, h.statement) AS label
   FROM visible_facts h
  WHERE h.fact_kind = 'observation'::text
UNION ALL
 SELECT 'observation_invalidation'::text AS object_kind,
    h.fact_id AS event_id,
    h.fact_id AS object_id,
    h.invalidated_at AS occurred_at,
    COALESCE(h.fact_label, h.statement) AS label
   FROM visible_facts h
  WHERE h.fact_kind = 'observation'::text AND h.invalidated_at IS NOT NULL
UNION ALL
 SELECT 'observation_supersession'::text AS object_kind,
    oa.adjudication_id AS event_id,
    h.fact_id AS object_id,
    oa.decided_at AS occurred_at,
    COALESCE(h.fact_label, h.statement) AS label
   FROM observation_adjudications oa
     JOIN visible_facts h ON h.fact_kind = 'observation'::text AND h.fact_id = oa.observation_id
  WHERE oa.outcome = 'supersede'::adjudication_outcome
UNION ALL
 SELECT 'claim_ingest'::text AS object_kind,
    c.claim_id AS event_id,
    c.claim_id AS object_id,
    c.ingested_at AS occurred_at,
    "left"(c.claim_text, 120) AS label
   FROM memory_v1.claims_visible_history c
UNION ALL
 SELECT 'knowledge_page_compilation'::text AS object_kind,
    kc.compilation_id AS event_id,
    p.artifact_id AS object_id,
    kc.compiled_at AS occurred_at,
    p.git_path AS label
   FROM knowledge_compilations kc
     JOIN memory_v1.pages_live p ON p.artifact_id = kc.artifact_id;
COMMENT ON VIEW memory_v1.changes_visible IS
  'One row per externally visible change event, keyed by the synthetic pair (object_kind, event_id): every union arm names its own transition in object_kind and supplies an identifier from its own source table, so the underlying identifier spaces cannot collide. Each arm reads an already invariant-bearing relation or joins one, so a change event appears only while its object is still visible. THERE IS DELIBERATELY NO DELETION ARM: forgetting a lineage, tombstoning a version, or retiring a page removes the affected events instead of announcing the removal, and labels are drawn only from visible objects, so neither the event set nor the label text can become a side channel for what was forgotten. The occurrence clock is transaction time and never world validity, the feed is uncapped at the relation level so a caller bounds it with an ordinary predicate, and the view carries no counts and asserts no facts.';

CREATE VIEW memory_v1.chunks_all_versions_live (
  chunk_id, -- Stable identity of this retrieval unit within its version's current reading.
  doc_id, -- The live lineage the chunk belongs to.
  version_id, -- The non-deleted ready version the chunk was cut from, which need not be the lineage's served version.
  representation_id, -- The version's current ready reading whose block grid and offsets the chunk uses.
  section_id, -- The section containing the chunk, null when the chunk has no section in the reading's current structure generation.
  ordinal, -- Position of the chunk within its version.
  block_start, -- First block ordinal packed into the chunk.
  block_end, -- Last block ordinal packed into the chunk, inclusive.
  char_start, -- Start character offset of the chunk within this representation's markdown.
  char_end, -- End character offset of the chunk within this representation's markdown.
  token_count, -- Token length of the chunk, null when it was never measured.
  chunk_content_hash, -- Hash of the chunk's ordered block hashes, which is its content identity.
  extraction_input_hash, -- Hash of the stable extraction inputs, which is the reuse key that avoids re-extracting unchanged content.
  embedding_text_hash, -- Hash of the exact text that was embedded under the D80 policy, null when the chunk has not been embedded.
  location_facts, -- The deterministic D80 location facts as structured data, null when no policy generation has stamped the chunk.
  location_header, -- The deterministic D80 location header prepended to the embedded text; it is generated orientation text and is never asserted evidence.
  embedding_input_policy_version, -- The D80 embedding-input policy in force for this chunk, null when unstamped.
  policy_generation, -- The generation label of that policy application, null when unstamped.
  embedder_generation, -- The embedder generation that produced the chunk vector, null when the chunk has not been embedded.
  chunker_version, -- The chunker configuration that produced this cut, null on rows written before the stamp existed.
  prefixer_version, -- The context-prefixer generation for this chunk, null when no prefix was generated.
  created_at, -- When the chunk row was written, which is a processing instant rather than a world-time clock.
  text_origin_at -- When the words of the chunk were first written in this lineage as far as the engine knows, which dates its fresh claims; null on chunks cut before the time was recorded or when the version has no date.
) AS
 SELECT c.chunk_id,
    c.doc_id,
    c.version_id,
    c.representation_id,
    sec.section_id,
    c.ordinal,
    c.block_start,
    c.block_end,
    c.char_start,
    c.char_end,
    c.token_count,
    c.chunk_content_hash,
    c.extraction_input_hash,
    c.embedding_text_hash,
    c.location_facts_json AS location_facts,
    c.location_header,
    c.embedding_input_policy_version,
    c.policy_generation,
    c.embedding_version AS embedder_generation,
    c.chunker_version,
    c.prefixer_version,
    c.created_at,
    c.text_origin_at
   FROM chunks c
     JOIN memory_v1.document_versions_visible v ON v.version_id = c.version_id AND v.doc_id = c.doc_id AND v.status = 'ready'::text AND v.current_representation_id = c.representation_id
     JOIN document_representations r ON r.version_id = c.version_id AND r.representation_id = c.representation_id AND r.status = 'ready'::text
     LEFT JOIN document_sections sec ON sec.section_id = c.section_id AND sec.doc_id = c.doc_id AND sec.version_id = c.version_id AND sec.representation_id = c.representation_id AND sec.structure_generation_id = r.current_structure_generation_id;
COMMENT ON VIEW memory_v1.chunks_all_versions_live IS
  'One row per chunk coordinate in the current ready representation of any non-deleted ready version of a live lineage, keyed by chunk_id and joined to document_versions_visible on version_id. It is the relation time-scoped reads select from through versions_in_scope, so it includes versions that are no longer, or not yet, the lineage''s served version; chunks_live keeps meaning served-version chunks. Like chunks_live it is metadata only and carries no authoritative body column. Chunks of deleted versions, of non-ready readings and of forgotten lineages are absent, and a section_id is exposed only when that section belongs to the reading''s current structure generation. The view carries no counts and no validity clocks.';

CREATE VIEW memory_v1.claim_occurrences_live (
  claim_id, -- The claim carried by this chunk occurrence.
  chunk_id, -- The current-content chunk that carries the claim.
  derivation_kind, -- How this occurrence was derived from the source, such as passthrough, asr, or ocr; null when the reading recorded no label.
  doc_id, -- The live lineage carrying the occurrence.
  version_id, -- The lineage's current version carrying the occurrence.
  representation_id, -- The current ready reading carrying the occurrence.
  section_id, -- The section containing the carrying chunk, null when the chunk has no section in the current structure generation.
  evidence_mode, -- How mediated this occurrence is, such as source_expression or model_observation; null when the reading recorded no mode.
  source_locators, -- The resolved source locator set for this occurrence, null when the reading resolved none.
  attached_at, -- When this occurrence was first recorded, which is a processing instant rather than a world-time clock.
  evidence_spans -- The complete ordered list of supporting body ranges for this occurrence, origin first, as {char_start, char_end} objects in the carrying representation.
) AS
 SELECT DISTINCT ON (cc.claim_id, cc.chunk_id, cc.derivation_kind) cc.claim_id,
    cc.chunk_id,
    cc.derivation_kind,
    cl.doc_id,
    cl.version_id,
    cl.representation_id,
    cl.section_id,
    cc.evidence_mode,
    cc.source_locators,
    cc.created_at AS attached_at,
    cc.evidence_spans
   FROM chunk_claims cc
     JOIN memory_v1.chunks_live cl ON cl.chunk_id = cc.chunk_id
     JOIN memory_v1.claims_visible_history ch ON ch.claim_id = cc.claim_id AND ch.doc_id = cl.doc_id
  ORDER BY cc.claim_id, cc.chunk_id, cc.derivation_kind, cc.created_at, cc.evidence_mode;
COMMENT ON VIEW memory_v1.claim_occurrences_live IS
  'One row per current claim occurrence, keyed by (claim_id, chunk_id, derivation_kind) with null derivation kinds treated as equal, and joined to claims_visible_history on claim_id and to chunks_live on chunk_id. It is the explicit association answering which current chunk, version, representation, and section carry a claim, and evidence_spans is the complete body support for that occurrence. Repeated attachments collapse to the earliest, so attached_at is the first time the occurrence was recorded. Occurrences in superseded versions, non-ready readings, and forgotten lineages are absent. Claim char_start/char_end remain the immutable origin; they are not the complete evidence list. The view carries no counts and no validity clocks.';

CREATE VIEW memory_v1.claims_canonical (
  claim_id, -- Stable identity of this immutable claim.
  doc_id, -- The live lineage that asserted the claim.
  version_id, -- The non-tombstoned version the claim was extracted from.
  representation_id, -- The reading whose character offsets the claim's anchors use.
  chunk_id, -- The chunk the claim was extracted from.
  claim_text, -- The standalone assertion as extracted, which is source testimony rather than adjudicated truth.
  source_span, -- The verbatim slice of the source the claim derives from.
  char_start, -- Start character offset of source_span within the named representation's markdown.
  char_end, -- End character offset of source_span within the named representation's markdown.
  added_context, -- The substrings decontextualization added, each with the bundle source it came from.
  temporal_class, -- How the claim behaves over time, either static, dynamic, or atemporal; null when unclassified.
  is_attributed, -- True when the claim preserves an attribution, so it entails that someone said it rather than that it holds.
  audit_status, -- Result of the sampled independent grounding audit, defaulting to unaudited.
  kept_flagged, -- True when selection kept the claim but marked it for review.
  extractor_version, -- The extractor generation that produced the claim, which is part of the D54 extraction basis.
  asserted_at, -- Assertion-event time: when the source asserted this, null when the source carries no date.
  claim_valid_from, -- Immutable inclusive start of the world-time interval the SOURCE asserted, null for unbounded-before or unknown.
  claim_valid_until, -- Immutable inclusive end of that interval, null for open-per-source or unknown as disambiguated by claim_valid_precision.
  claim_valid_precision, -- Granularity of the asserted interval, from unknown through instant, day, month, quarter, and year to open.
  claim_valid_kind, -- Which world-interval was asserted, such as event_time or measurement_period; null when unclassified.
  ingested_at, -- Transaction-time: when this deployment extracted the claim.
  source_kind, -- The connector family of the asserting lineage.
  source_handle, -- Stable human-usable handle for the asserting lineage, formed from its connector-native identity.
  is_current_testimony, -- True while this claim is the current transcription of its chunk under D54; false once a newer extraction generation or a living-mode version move superseded it.
  canon_start, -- Inclusive start of the half-open canonical window (D107 §5); null when precision is unknown.
  canon_end -- Exclusive end of the half-open canonical window; null when the window is open or unknown.
) AS
 SELECT c.claim_id,
    c.doc_id,
    ch.version_id,
    ch.representation_id,
    c.chunk_id,
    c.claim_text,
    c.source_span,
    c.char_start,
    c.char_end,
    c.added_context,
    c.temporal_class::text AS temporal_class,
    c.is_attributed,
    c.audit_status::text AS audit_status,
    c.kept_flagged,
    c.extractor_version,
    c.asserted_at,
    c.claim_valid_from,
    c.claim_valid_until,
    c.claim_valid_precision::text AS claim_valid_precision,
    c.claim_valid_kind::text AS claim_valid_kind,
    c.ingested_at,
    dl.source_kind,
    (dl.source_kind || ':'::text) || COALESCE(dl.source_ref, dl.doc_id::text) AS source_handle,
    c.is_current_testimony,
        CASE
            WHEN c.claim_valid_from IS NULL OR c.claim_valid_precision = 'unknown'::claim_valid_precision THEN NULL::timestamp with time zone
            WHEN c.claim_valid_precision = 'day'::claim_valid_precision THEN (date_trunc('day'::text, (c.claim_valid_from AT TIME ZONE 'UTC'::text)) AT TIME ZONE 'UTC'::text)
            WHEN c.claim_valid_precision = 'month'::claim_valid_precision THEN (date_trunc('month'::text, (c.claim_valid_from AT TIME ZONE 'UTC'::text)) AT TIME ZONE 'UTC'::text)
            WHEN c.claim_valid_precision = 'quarter'::claim_valid_precision THEN (date_trunc('quarter'::text, (c.claim_valid_from AT TIME ZONE 'UTC'::text)) AT TIME ZONE 'UTC'::text)
            WHEN c.claim_valid_precision = 'year'::claim_valid_precision THEN (date_trunc('year'::text, (c.claim_valid_from AT TIME ZONE 'UTC'::text)) AT TIME ZONE 'UTC'::text)
            ELSE c.claim_valid_from
        END AS canon_start,
        CASE
            WHEN c.claim_valid_from IS NULL OR c.claim_valid_precision = 'unknown'::claim_valid_precision THEN NULL::timestamp with time zone
            WHEN c.claim_valid_precision = 'open'::claim_valid_precision THEN NULL::timestamp with time zone
            WHEN c.claim_valid_precision = 'instant'::claim_valid_precision THEN c.claim_valid_from + '00:00:00.000001'::interval
            WHEN c.claim_valid_precision = 'day'::claim_valid_precision THEN ((date_trunc('day'::text, (COALESCE(c.claim_valid_until, c.claim_valid_from) AT TIME ZONE 'UTC'::text)) + '1 day'::interval) AT TIME ZONE 'UTC'::text)
            WHEN c.claim_valid_precision = 'month'::claim_valid_precision THEN ((date_trunc('month'::text, (COALESCE(c.claim_valid_until, c.claim_valid_from) AT TIME ZONE 'UTC'::text)) + '1 mon'::interval) AT TIME ZONE 'UTC'::text)
            WHEN c.claim_valid_precision = 'quarter'::claim_valid_precision THEN ((date_trunc('quarter'::text, (COALESCE(c.claim_valid_until, c.claim_valid_from) AT TIME ZONE 'UTC'::text)) + '3 mons'::interval) AT TIME ZONE 'UTC'::text)
            WHEN c.claim_valid_precision = 'year'::claim_valid_precision THEN ((date_trunc('year'::text, (COALESCE(c.claim_valid_until, c.claim_valid_from) AT TIME ZONE 'UTC'::text)) + '1 year'::interval) AT TIME ZONE 'UTC'::text)
            ELSE NULL::timestamp with time zone
        END AS canon_end
   FROM claims c
     JOIN chunks ch ON ch.chunk_id = c.chunk_id AND ch.doc_id = c.doc_id
     JOIN memory_v1.document_versions_visible vv ON vv.version_id = ch.version_id AND vv.doc_id = ch.doc_id
     JOIN document_representations representation ON representation.version_id = ch.version_id AND representation.representation_id = ch.representation_id AND representation.status = 'ready'::text
     JOIN memory_v1.documents_live dl ON dl.doc_id = c.doc_id;
COMMENT ON VIEW memory_v1.claims_canonical IS
  'One row per historically visible claim with surviving lineage, keyed by claim_id, carrying the stored inclusive D41 window beside the half-open canonical bounds that every overlap predicate must use (D107 §5). canon_start is inclusive and canon_end exclusive; both are null when precision is unknown, and canon_end is also null for an open window. Overlap is a.start < b.end AND b.start < a.end with a null end as unbounded. This relation is IMMUTABLE SOURCE TESTIMONY: it never answers what currently holds. Claims of forgotten lineages and tombstoned versions are absent.';

CREATE VIEW memory_v1.facts_visible_history (
  fact_kind, -- Which fact layer this row belongs to, either relation or observation.
  fact_id, -- Stable identity of the adjudicated fact.
  subject_entity_id, -- Survivor identity of the subject entity, with merge redirects resolved.
  predicate, -- The governed predicate of a relation, null for an observation.
  object_entity_id, -- Survivor identity of the object entity of a relation, null for an observation.
  statement, -- The canonical statement of an observation, null for a relation.
  fact_label, -- Human-readable sentence for the fact, null when no label has been generated.
  valid_from, -- Canonical inclusive world-time start; NULL means unknown.
  valid_until, -- Canonical exclusive world-time end; NULL means unknown unless valid_precision is open.
  ingested_at, -- Raw transaction-time start: when the system first believed the fact.
  invalidated_at, -- Raw transaction-time end: when the system learned the fact was superseded, null while it is still believed.
  contradiction_group, -- Shared identifier of an unadjudicated contradiction, null when the fact is in no contradiction group.
  confidence, -- Aggregate confidence over the fact's evidence, null when never scored.
  evidence_count_current, -- LIVE count of distinct current-testimony lineages supporting the fact, read now and never a historical reconstruction.
  contradict_count_current, -- LIVE count of distinct current-testimony lineages contradicting the fact, read now and never a historical reconstruction.
  support_state_current, -- LIVE support state, exactly current or withdrawn, derived now from the open review queue and never a stored column.
  valid_precision -- Chosen world-date precision; unknown and partial boundaries are distinct from explicitly open.
) AS
 SELECT fact_kind,
    fact_id,
    subject_entity_id,
    predicate,
    object_entity_id,
    statement,
    fact_label,
    valid_from,
    valid_until,
    ingested_at,
    invalidated_at,
    contradiction_group,
    confidence,
    evidence_count_current,
    contradict_count_current,
    support_state_current,
    valid_precision
   FROM v_memory_fact_visible fact;
COMMENT ON VIEW memory_v1.facts_visible_history IS
  'Historically visible adjudicated facts with one canonical world window and separate system timestamps. Membership requires surviving provenance. Unknown dates and partial windows are possible temporal matches, not proof of being current; open precision explicitly means ongoing. Completed windows remain believed history while invalidated_at is NULL. Evidence counts and support state are current testimony, not reconstructed historical counts.';

CREATE VIEW memory_v1.facts_current (
  fact_kind, -- Which fact layer this row belongs to, either relation or observation.
  fact_id, -- Stable identity of the adjudicated fact.
  subject_entity_id, -- Survivor identity of the subject entity, with merge redirects resolved.
  predicate, -- The governed predicate of a relation, null for an observation.
  object_entity_id, -- Survivor identity of the object entity of a relation, null for an observation.
  statement, -- The canonical statement of an observation, null for a relation.
  fact_label, -- Human-readable sentence for the fact, null when no label has been generated.
  valid_from, -- Canonical inclusive world-time start; NULL means unknown.
  valid_until, -- Canonical exclusive world-time end; NULL means unknown unless valid_precision is open.
  ingested_at, -- Transaction-time start: when the system first believed the fact.
  contradiction_group, -- Shared identifier of an unadjudicated contradiction, null when the fact is in no contradiction group.
  confidence, -- Aggregate confidence over the fact's evidence, null when never scored.
  evidence_count, -- Exact count of distinct current-testimony lineages supporting the fact.
  contradict_count, -- Exact count of distinct current-testimony lineages contradicting the fact.
  support_state, -- Exactly current or withdrawn, derived at read time from the open review queue.
  evaluated_at, -- The single statement instant at which both clocks were applied, shared by every current relation referenced in the same statement.
  valid_precision -- Chosen world-date precision; unknown and partial boundaries are distinct from explicitly open.
) AS
 SELECT h.fact_kind,
    h.fact_id,
    h.subject_entity_id,
    h.predicate,
    h.object_entity_id,
    h.statement,
    h.fact_label,
    h.valid_from,
    h.valid_until,
    h.ingested_at,
    h.contradiction_group,
    h.confidence,
    h.evidence_count_current AS evidence_count,
    h.contradict_count_current AS contradict_count,
    h.support_state_current AS support_state,
    clock.evaluated_at,
    h.valid_precision
   FROM ( SELECT statement_timestamp() AS evaluated_at) clock
     CROSS JOIN memory_v1.facts_visible_history h
  WHERE h.ingested_at <= clock.evaluated_at AND h.invalidated_at IS NULL AND h.valid_from <= clock.evaluated_at AND (h.valid_precision = 'open'::text OR h.valid_until > clock.evaluated_at);
COMMENT ON VIEW memory_v1.facts_current IS
  'Confirmed facts holding at the single evaluated_at instant and still believed. Unknown or partial windows are excluded from this strict current view; inspect facts_visible_history for possible matches and historical achievements. A NULL end alone never establishes ongoing validity. Counts are distinct current testimony lineages.';

CREATE VIEW memory_v1.contradiction_members_current (
  contradiction_group, -- The shared identifier binding the members of one unadjudicated contradiction.
  fact_kind, -- Which fact layer this member belongs to, either relation or observation.
  fact_id, -- Stable identity of the member fact.
  fact_label, -- Human-readable sentence for the member, null when no label has been generated.
  valid_from, -- World-time start of the member, null for unknown or always.
  valid_until, -- World-time end of the member, null while the member is open.
  ingested_at, -- Transaction-time start: when the system first believed the member.
  evidence_count, -- Exact count of distinct current-testimony lineages supporting the member.
  contradict_count, -- Exact count of distinct current-testimony lineages contradicting the member.
  support_state, -- Exactly current or withdrawn, derived at read time from the open review queue.
  evaluated_at -- The single statement instant at which both clocks were applied, shared with every other current relation in the statement.
) AS
 SELECT contradiction_group,
    fact_kind,
    fact_id,
    fact_label,
    valid_from,
    valid_until,
    ingested_at,
    evidence_count,
    contradict_count,
    support_state,
    evaluated_at
   FROM memory_v1.facts_current f
  WHERE contradiction_group IS NOT NULL;
COMMENT ON VIEW memory_v1.contradiction_members_current IS
  'One row per current member of a contradiction group, keyed by (contradiction_group, fact_kind, fact_id) and joined to facts_current on (fact_kind, fact_id). A contradiction group is the system declining to silently pick a winner, so both sides stand and are visible here with their own clocks, counts, and support state. Membership, clocks, and the shared evaluation instant are inherited unchanged from facts_current, including the half-open world-time interval and the surviving-provenance requirement. Because arbitrary SQL can still filter this relation down to one side, a result built from it carries no platform guarantee that co-members are complete: that guarantee belongs to the assured operations. The counts are exact counts of distinct current-testimony lineages, and support state is derived at read time.';

CREATE VIEW memory_v1.document_crossrefs_live (
  crossref_id, -- Stable identity of this reference made by one source version.
  from_doc_id, -- The live lineage whose version makes the reference.
  to_doc_id, -- The live lineage the reference resolves to.
  kind, -- What the reference does, such as cites, links_to, refers_to, amends, or implements.
  context, -- Bounded surrounding text of the reference, truncated to 500 characters.
  created_at, -- When the reference row was written, which is a processing instant rather than a world-time clock.
  from_version_id, -- The non-deleted version that makes the reference.
  from_section_key, -- The section key of the source section, null when the reference is not attributed to a keyed section.
  to_section_key, -- The section key the reference names in the target, null when it names the whole document.
  binding, -- Either floating, meaning whichever target versions are in force when read, or pinned, meaning one named target version.
  origin, -- Either extracted by the engine or supplied by a caller.
  source_label, -- The caller's own opaque type code for the reference, returned verbatim and null when none was supplied.
  change_effective_from, -- For an amends reference with a known date, when the change takes effect; null otherwise.
  change_date_known -- For an amends reference, whether the source states when the change takes effect; null for every other kind.
) AS
 SELECT x.crossref_id,
    source.doc_id AS from_doc_id,
    target.doc_id AS to_doc_id,
    x.kind::text AS kind,
    "left"(x.context, 500) AS context,
    x.created_at,
    x.from_version_id,
    x.from_section_key,
    x.to_section_key,
    x.binding::text AS binding,
    x.origin::text AS origin,
    x.source_label,
    x.change_effective_from,
    x.change_date_known
   FROM document_crossrefs x
     JOIN document_reference_generations generation ON generation.version_id = x.from_version_id AND generation.generation_id = x.generation_id AND generation.status = 'active'::text
     JOIN memory_v1.document_versions_visible source ON source.version_id = x.from_version_id AND source.doc_id = x.from_doc_id
     JOIN memory_v1.documents_live target ON target.doc_id = x.to_doc_id
  WHERE x.resolved AND x.to_doc_id IS NOT NULL AND target.archived_at IS NULL;
COMMENT ON VIEW memory_v1.document_crossrefs_live IS
  'One row per resolved reference made by a live source version to a live target lineage, keyed by crossref_id and joined to document_versions_visible on from_version_id and to documents_live on to_doc_id. Only references of the active generation of their source version and origin appear, so a replaced reference set never shows through. An unresolved reference, a reference whose target was never ingested, and one whose source version or either lineage has been deleted or forgotten are absent rather than half-resolved, so this relation never reveals that a document once existed. The raw citation text and the target as named by the source are deliberately not exposed, because they are retained even after a target is forgotten; the bounded context is truncated to 500 characters. The creation clock is a processing instant, and the view carries no counts and asserts no facts.';

CREATE VIEW memory_v1.document_effective_periods_live (
  period_id, -- Stable identity of this declared effective period.
  doc_id, -- The live lineage whose version the period belongs to.
  version_id, -- The non-deleted version declared in force, of any processing status.
  effective_from, -- Inclusive start of the period, as declared by the caller.
  effective_until, -- Exclusive end of the period: the declared end, else the next declared start in the lineage, null when the period is open.
  until_declared, -- True when effective_until was declared rather than derived from the next declared start.
  declared_at -- When the declaration became known, which is a belief-axis instant rather than a world-time clock.
) AS
 SELECT p.period_id,
    p.doc_id,
    p.version_id,
    p.effective_from,
    COALESCE(p.effective_until, lead(p.effective_from) OVER (PARTITION BY p.doc_id ORDER BY p.effective_from)) AS effective_until,
    p.effective_until IS NOT NULL AS until_declared,
    p.declared_at
   FROM document_effective_periods p
     JOIN memory_v1.document_versions_visible v ON v.version_id = p.version_id AND v.doc_id = p.doc_id
  WHERE p.retracted_at IS NULL;
COMMENT ON VIEW memory_v1.document_effective_periods_live IS
  'One row per currently known declared effective period, keyed by period_id and joined to document_versions_visible on version_id. A period says when the publisher holds the version''s text to be in force; it is declared by a caller and never inferred. The end is derived from the next declared start of a non-deleted version of the lineage when no end was declared, so declaring a new edition shortens its predecessor without a write to it. Retracted declarations, declarations of deleted versions and every declaration of a forgotten lineage are absent. The view carries no counts; fact validity windows are a separate clock.';

CREATE VIEW memory_v1.document_tags_live (
  doc_id, -- The live lineage carrying the tag, joinable to documents_live.
  tag_id, -- The registered tag assigned to the lineage, joinable to tags_current.
  name, -- The tag's current name, so a renamed tag shows its new name on every lineage that carries it.
  assigned_at -- When the tag was first assigned to the lineage, a registry instant rather than a world-time clock.
) AS
 SELECT a.doc_id,
    a.tag_id,
    t.name,
    a.assigned_at
   FROM document_tags a
     JOIN tags t ON t.tag_id = a.tag_id
     JOIN memory_v1.documents_live d ON d.doc_id = a.doc_id;
COMMENT ON VIEW memory_v1.document_tags_live IS
  'One row per tag assignment on a live document lineage, keyed by (doc_id, tag_id) and joined to documents_live on doc_id and to tags_current on tag_id. Tags belong to the lineage, not to a version, so every version of the document carries them, and they are never part of what the memory extracts or believes: a chunk inherits its document''s tags through doc_id, a claim through its occurrences, and a fact through its supporting claims in fact_claim_evidence_live. A deleted or forgotten lineage has no rows, and neither does a deleted tag. The view carries no counts.';

CREATE VIEW memory_v1.entity_aliases_current (
  alias_id, -- Stable identity of this alias row.
  source_entity_id, -- The entity the alias was originally recorded against, which may since have been merged away.
  entity_id, -- The survivor entity the alias currently names, joinable to entities_current.
  alias_text, -- The surface form as observed or as canonicalized.
  normalized_lemma, -- Accent-folded lower-case match key for the alias.
  provenance, -- Where the alias came from, either source when observed in a document or llm_canonical when emitted by the extractor.
  confidence, -- Confidence that this surface really names the entity, null when never scored.
  first_seen, -- When the alias was first recorded.
  last_seen -- When the alias was last observed.
) AS
 SELECT a.alias_id,
    a.entity_id AS source_entity_id,
    ec.entity_id,
    a.alias_text,
    a.normalized_lemma,
    a.provenance::text AS provenance,
    a.confidence,
    a.first_seen,
    a.last_seen
   FROM aliases a
     JOIN v_memory_entity_survivor s ON s.entity_id = a.entity_id
     JOIN memory_v1.entities_current ec ON ec.entity_id = s.survivor_entity_id;
COMMENT ON VIEW memory_v1.entity_aliases_current IS
  'One row per current alias-to-survivor mapping, keyed by alias_id and joined to entities_current on entity_id. Merge redirects are resolved, so an alias recorded against a since-merged entity now names the survivor while source_entity_id preserves where it was recorded. An alias whose survivor has no surviving provenance is absent, because membership is inherited from entities_current. The clocks are observation instants rather than validity, and the view carries no counts.';

CREATE VIEW memory_v1.evidence_lineage (
  fact_kind, -- Which fact layer the evidence points at, either relation or observation.
  fact_id, -- The adjudicated fact this lineage supports or contradicts.
  doc_id, -- The live document lineage that is the counted unit of corroboration.
  stance, -- Exactly supports or contradicts.
  source_kind, -- The connector family of the lineage.
  source_handle, -- Stable human-usable handle for the lineage, formed from its connector-native identity.
  claim_count, -- How many current-testimony claims in this lineage take this stance, which is DESCRIPTIVE ONLY and is never an evidence count.
  representative_claim_id, -- The most recently asserted claim of this lineage and stance, chosen deterministically as a readable exemplar.
  asserted_from, -- Earliest assertion instant among those claims, null when none of them carries a date.
  asserted_to -- Latest assertion instant among those claims, null when none of them carries a date.
) AS
 SELECT lineage.fact_kind,
    lineage.fact_id,
    lineage.doc_id,
    lineage.stance,
    lineage.source_kind,
    lineage.source_handle,
    lineage.claim_count,
    lineage.representative_claim_id,
    lineage.asserted_from,
    lineage.asserted_to
   FROM v_memory_evidence_lineage_live lineage
     JOIN v_memory_fact_visible fact ON fact.fact_kind = lineage.fact_kind AND fact.fact_id = lineage.fact_id;
COMMENT ON VIEW memory_v1.evidence_lineage IS
  'One row per fact, current-testimony document lineage, and stance, keyed by (fact_kind, fact_id, doc_id, stance) and joined to the fact relations on (fact_kind, fact_id) and to documents_live on doc_id. THIS RELATION IS THE SOLE PUBLIC INPUT FOR D54 EVIDENCE COUNTS: an evidence count is the number of rows here for a fact and stance, which is exactly the number of distinct current-testimony source lineages, so repeating an assertion inside one document and re-extracting the same document both leave every count unchanged while a genuinely independent second source moves it by one. claim_count is descriptive colour about how loudly one lineage says it and must never be summed into an evidence count. Evidence from forgotten lineages and from superseded testimony is absent. The assertion range is source-asserted event time, not fact validity.';

CREATE VIEW memory_v1.fact_claim_evidence_live (
  fact_kind, -- Which fact layer the association points at, either relation or observation.
  fact_id, -- The adjudicated fact this claim supports or contradicts.
  claim_id, -- The current-testimony claim on the other side of the bridge.
  stance, -- Exactly supports or contradicts, matching the shipped evidence stance vocabulary.
  doc_id, -- The live lineage that asserted the claim, which is the unit D54 counts.
  source_kind, -- The connector family of that lineage.
  source_handle, -- Stable human-usable handle for that lineage, formed from its connector-native identity.
  asserted_at, -- When the source asserted the claim, null when the source carries no date.
  claim_valid_from, -- Immutable start of the world-time interval the SOURCE asserted, null for unbounded-before or unknown.
  claim_valid_until, -- Immutable end of that interval, null for open-per-source or unknown.
  claim_valid_precision, -- Granularity of the asserted interval, from unknown through instant to open.
  claim_valid_kind, -- Which world-interval was asserted, null when unclassified.
  linked_at -- When the association was recorded, which is a processing instant rather than a validity clock.
) AS
 SELECT evidence.fact_kind,
    evidence.fact_id,
    evidence.claim_id,
    evidence.stance,
    evidence.doc_id,
    evidence.source_kind,
    evidence.source_handle,
    evidence.asserted_at,
    evidence.claim_valid_from,
    evidence.claim_valid_until,
    evidence.claim_valid_precision,
    evidence.claim_valid_kind,
    evidence.linked_at
   FROM v_memory_fact_claim_live evidence
     JOIN LATERAL ( SELECT 1 AS "?column?"
           FROM v_memory_fact_visible fact
          WHERE fact.fact_kind = evidence.fact_kind AND fact.fact_id = evidence.fact_id
         LIMIT 1) visible ON true;
COMMENT ON VIEW memory_v1.fact_claim_evidence_live IS
  'One row per current claim-to-fact association, keyed by (fact_kind, fact_id, claim_id, stance) and joined to facts_current or facts_visible_history on (fact_kind, fact_id) and to claims_live on claim_id. This is the AUDITABLE BRIDGE between the two truth layers: it records which immutable testimony supports or contradicts an adjudicated fact, and stance is exactly supports or contradicts. Only current testimony from live lineages appears, and an association whose denormalized lineage disagrees with its claim''s lineage is treated as mismatched state and dropped rather than exposed. The claim-validity columns are the SOURCE''s asserted interval, inclusive at both endpoints and never the fact''s validity; a null endpoint is unbounded or unknown. The view carries no counts: aggregate evidence_lineage instead.';

CREATE VIEW memory_v1.graph_edges_current (
  relation_id, -- Stable identity of the relation this edge projects.
  subject_entity_id, -- Survivor identity of the edge's source entity, guaranteed present in entities_current.
  object_entity_id, -- Survivor identity of the edge's target entity, guaranteed present in entities_current.
  predicate, -- The governed predicate carried by the edge.
  fact_label, -- Human-readable sentence for the relation, null when no label has been generated.
  valid_from, -- World-time start of the relation, null for unknown or always.
  valid_until, -- World-time end of the relation, null while it is open; the interval is half-open.
  ingested_at, -- Transaction-time start: when the system first believed the relation.
  contradiction_group, -- Shared identifier of an unadjudicated contradiction, null when the edge is in no contradiction group.
  confidence, -- Aggregate confidence over the relation's evidence, null when never scored.
  evidence_count, -- Exact count of distinct current-testimony lineages supporting the relation.
  contradict_count, -- Exact count of distinct current-testimony lineages contradicting the relation.
  support_state, -- Exactly current or withdrawn, derived at read time from the open review queue.
  evaluated_at -- The single statement instant at which both clocks were applied, shared with every other current relation in the statement.
) AS
 SELECT fact_id AS relation_id,
    subject_entity_id,
    object_entity_id,
    predicate,
    fact_label,
    valid_from,
    valid_until,
    ingested_at,
    contradiction_group,
    confidence,
    evidence_count,
    contradict_count,
    support_state,
    evaluated_at
   FROM memory_v1.facts_current f
  WHERE fact_kind = 'relation'::text AND (EXISTS ( SELECT 1
           FROM memory_v1.entities_current subject
          WHERE subject.entity_id = f.subject_entity_id)) AND (EXISTS ( SELECT 1
           FROM memory_v1.entities_current object
          WHERE object.entity_id = f.object_entity_id));
COMMENT ON VIEW memory_v1.graph_edges_current IS
  'One row per current relation edge, keyed by relation_id and joined to entities_current on subject_entity_id and object_entity_id. This is the LIVE graph surface, evaluated in PostgreSQL rather than read from a projection: it inherits the facts_current membership rule, the same half-open world-time interval, and the same shared evaluation instant, which is emitted on every row. Both endpoints are survivor identities and both are required to be visible entities, so an edge is dropped as a unit rather than dangling into an entity that has no surviving provenance. The counts are exact counts of distinct current-testimony lineages, and support state is derived at read time from the open review queue. Observations never project here, because they are entity-anchored facts rather than edges.';

CREATE VIEW memory_v1.graph_edges_visible_history (
  relation_id, -- Stable identity of the relation this edge projects.
  subject_entity_id, -- Survivor identity of the edge's source entity, guaranteed present in entities_current.
  object_entity_id, -- Survivor identity of the edge's target entity, guaranteed present in entities_current.
  predicate, -- The governed predicate carried by the edge.
  fact_label, -- Human-readable sentence for the relation, null when no label has been generated.
  valid_from, -- Raw world-time start of the relation, null for unknown or always.
  valid_until, -- Raw world-time end of the relation, null while it has not been capped; the interval is half-open.
  ingested_at, -- Raw transaction-time start: when the system first believed the relation.
  invalidated_at, -- Raw transaction-time end: when the system learned the relation was superseded, null while it is still believed.
  contradiction_group, -- Shared identifier of an unadjudicated contradiction, null when the edge is in no contradiction group.
  confidence, -- Aggregate confidence over the relation's evidence, null when never scored.
  evidence_count_current, -- LIVE count of distinct current-testimony lineages supporting the relation, read now and never a historical reconstruction.
  contradict_count_current, -- LIVE count of distinct current-testimony lineages contradicting the relation, read now and never a historical reconstruction.
  support_state_current -- LIVE support state, exactly current or withdrawn, read now and never a historical reconstruction.
) AS
 SELECT fact_id AS relation_id,
    subject_entity_id,
    object_entity_id,
    predicate,
    fact_label,
    valid_from,
    valid_until,
    ingested_at,
    invalidated_at,
    contradiction_group,
    confidence,
    evidence_count_current,
    contradict_count_current,
    support_state_current
   FROM memory_v1.facts_visible_history h
  WHERE fact_kind = 'relation'::text AND (EXISTS ( SELECT 1
           FROM memory_v1.entities_current subject
          WHERE subject.entity_id = h.subject_entity_id)) AND (EXISTS ( SELECT 1
           FROM memory_v1.entities_current object
          WHERE object.entity_id = h.object_entity_id));
COMMENT ON VIEW memory_v1.graph_edges_visible_history IS
  'One row per historically visible relation edge, keyed by relation_id and joined to entities_current on both endpoint columns. Membership requires surviving historical provenance and two visible survivor endpoints, so a relation whose sources have all been forgotten disappears and an edge is never left dangling. Both clocks are RAW: world time is half-open, transaction time is bounded by ingested_at and invalidated_at, a null endpoint is unbounded or unknown, and membership here is not a claim that the edge currently holds. The three columns suffixed _current are LIVE CURRENT-TESTIMONY VALUES READ NOW and never assert that those counts or that support state held at any historical instant; they come from evidence_lineage and from the open support_withdrawn review row respectively.';

CREATE VIEW memory_v1.mentions_live (
  mention_id, -- Stable identity of this mention in the immutable mention transcript.
  doc_id, -- The live lineage the mention occurs in.
  version_id, -- The lineage's current version the mention occurs in.
  representation_id, -- The current ready reading whose offsets the mention anchors use.
  chunk_id, -- The current-content chunk the mention occurs in.
  section_id, -- The section containing the mention, null when the chunk has no section in the current structure generation.
  claim_id, -- The claim the mention occurs in, exposed only while that claim is itself visible and null otherwise.
  surface_form, -- The mention exactly as it appeared in the source.
  normalized_lemma, -- Accent-folded lower-case form of the surface form.
  canonical_name_form, -- The nominative or canonical form the extractor emitted, null when it emitted none.
  emitted_type, -- Vacated after D96: this compatibility output position always returns NULL because extraction emits entity names rather than type classes; the source and canonical spellings remain available on this mention.
  type_confidence, -- Vacated after D96: this compatibility output position always returns NULL because extraction no longer produces an entity-class confidence; resolution confidence remains available separately.
  language, -- Language of the mention, null when undetected.
  char_start, -- Start character offset of the mention within the named representation's markdown, null when unrecorded.
  char_end, -- End character offset of the mention within the named representation's markdown, null when unrecorded.
  created_at, -- When the mention was recorded, which is a processing instant.
  resolved_entity_id, -- The survivor entity this mention currently resolves to, null while the mention is unresolved or while the entity that decision names is not itself visible.
  resolution_method, -- Which decision tier produced the live resolution, null exactly when resolved_entity_id is null.
  resolution_confidence, -- Confidence of that live resolution, null exactly when resolved_entity_id is null.
  resolution_is_new_entity, -- True when the live resolution minted a new entity, null exactly when resolved_entity_id is null.
  resolved_at -- When the live resolution was decided, null exactly when resolved_entity_id is null.
) AS
 SELECT h.mention_id,
    h.doc_id,
    h.version_id,
    h.representation_id,
    h.chunk_id,
    h.section_id,
    h.claim_id,
    h.surface_form,
    h.normalized_lemma,
    h.canonical_name_form,
    h.emitted_type,
    h.type_confidence,
    h.language,
    h.char_start,
    h.char_end,
    h.created_at,
    ec.entity_id AS resolved_entity_id,
        CASE
            WHEN ec.entity_id IS NULL THEN NULL::text
            ELSE h.resolution_method
        END AS resolution_method,
        CASE
            WHEN ec.entity_id IS NULL THEN NULL::real
            ELSE h.resolution_confidence
        END AS resolution_confidence,
        CASE
            WHEN ec.entity_id IS NULL THEN NULL::boolean
            ELSE h.resolution_is_new_entity
        END AS resolution_is_new_entity,
        CASE
            WHEN ec.entity_id IS NULL THEN NULL::timestamp with time zone
            ELSE h.resolved_at
        END AS resolved_at
   FROM v_memory_mention_current_content h
     LEFT JOIN memory_v1.entities_current ec ON ec.entity_id = h.survivor_entity_id;
COMMENT ON VIEW memory_v1.mentions_live IS
  'One row per mention occurring in current content, keyed by mention_id and joined to chunks_live on chunk_id, documents_live on doc_id, and entities_current on resolved_entity_id. Membership binds every coordinate of the mention: the chunk must be a current-content chunk and the mention''s own lineage must be that chunk''s lineage, so mentions in superseded versions, in non-ready readings, in forgotten lineages, and mentions whose recorded lineage disagrees with their chunk''s are all absent. Resolution is deliberately nullable and UNRESOLVED MENTIONS REMAIN VISIBLE: the five resolution columns are populated together or not at all, from the mention''s single live, unsuperseded decision and only when the survivor that decision names passes the entities_current provenance gate, so a decision pointing at a retired, merged-away, or provenance-free identity leaves the whole resolution null rather than describing a decision whose subject this schema will not show. The claim coordinate is gated the same way and is null unless that claim is itself a visible claim of this lineage. Merge redirects are resolved before exposure. This relation is source transcript, not evidence and not fact; it carries no counts and no validity clocks. After D96, emitted_type and type_confidence are vacated compatibility positions that always return NULL.';

CREATE VIEW memory_v1.identity_events_visible (
  object_kind, -- Which append-only log the event comes from, either resolution_decision or merge_event.
  event_id, -- Identity of the event within its own log, unique together with object_kind.
  entity_id, -- The survivor entity the event is about, joinable to entities_current.
  related_entity_id, -- The counterpart entity of a merge or unmerge, null for a resolution event.
  mention_id, -- The mention a resolution event decided, null for a merge event.
  outcome, -- What the event did, one of linked, new_entity, merge, or unmerge.
  method, -- Which mechanism produced the event, such as a resolution tier or merge_event.
  confidence, -- Confidence recorded for the decision, null when the log records none.
  decided_by, -- Whether the decision was automatic or human.
  decided_at, -- When the decision was made, which is a transaction-time instant.
  is_superseded -- True once a later decision replaced this one, or a later un-merge reversed it.
) AS
 SELECT 'resolution_decision'::text AS object_kind,
    rd.decision_id AS event_id,
    ec.entity_id,
    NULL::uuid AS related_entity_id,
    rd.mention_id,
        CASE
            WHEN rd.is_new_entity THEN 'new_entity'::text
            ELSE 'linked'::text
        END AS outcome,
    rd.method::text AS method,
    rd.confidence,
    rd.decided_by::text AS decided_by,
    rd.decided_at,
    rd.superseded_by IS NOT NULL AS is_superseded
   FROM resolution_decisions rd
     JOIN v_memory_entity_survivor s ON s.entity_id = rd.entity_id
     JOIN memory_v1.entities_current ec ON ec.entity_id = s.survivor_entity_id
     JOIN memory_v1.mentions_live mention ON mention.mention_id = rd.mention_id
UNION ALL
 SELECT 'merge_event'::text AS object_kind,
    me.merge_id AS event_id,
    ec.entity_id,
    me.absorbed_id AS related_entity_id,
    NULL::uuid AS mention_id,
        CASE
            WHEN me.reversed_by IS NOT NULL THEN 'unmerge'::text
            ELSE 'merge'::text
        END AS outcome,
    'merge_event'::text AS method,
    NULL::real AS confidence,
    me.decided_by::text AS decided_by,
    me.decided_at,
    me.reversed_by IS NOT NULL AS is_superseded
   FROM merge_events me
     JOIN v_memory_entity_survivor s ON s.entity_id = me.survivor_id
     JOIN memory_v1.entities_current ec ON ec.entity_id = s.survivor_entity_id;
COMMENT ON VIEW memory_v1.identity_events_visible IS
  'One row per visible identity event, keyed by the synthetic pair (object_kind, event_id): each union arm names its own log in object_kind and supplies that log''s own identifier, so the two identifier spaces cannot collide. Resolution events carry a mention and an outcome of linked or new_entity; they appear only while that exact mention is present in mentions_live, which binds them to the current-content transcript and its complete visibility gate. Merge events carry a counterpart entity and an outcome of merge or unmerge, where a split is recorded as the un-merge that reversed a merge. Every event requires its survivor entity to pass the entities_current provenance gate. Decision clocks are transaction time and carry no world-validity meaning; the view carries no counts and asserts no facts.';

CREATE VIEW memory_v1.page_evidence_visible (
  artifact_id, -- The visible knowledge artifact that carries the citation.
  role, -- What the citation does, one of supports, contradicts, or cites.
  target_kind, -- What is cited, one of claim, relation, or document.
  target_id, -- The cited target: the asserting lineage for a claim citation, the relation for a relation citation, or the lineage for a document citation.
  claim_chunk_content_hashes, -- Sorted chunk-content hashes locating the cited claims inside the lineage, null for non-claim targets; these are locators only and never authorize a read.
  link_count -- Exact number of underlying citation links collapsed into this association.
) AS
 WITH visible_links AS MATERIALIZED (
         SELECT v_memory_page_citation_visible.artifact_id,
            v_memory_page_citation_visible.role,
            v_memory_page_citation_visible.target_kind,
            v_memory_page_citation_visible.target_id,
            v_memory_page_citation_visible.claim_chunk_content_hash
           FROM v_memory_page_citation_visible
        )
 SELECT link.artifact_id,
    link.role,
    link.target_kind,
    link.target_id,
    array_agg(DISTINCT link.claim_chunk_content_hash ORDER BY link.claim_chunk_content_hash) FILTER (WHERE link.claim_chunk_content_hash IS NOT NULL) AS claim_chunk_content_hashes,
    count(*) AS link_count
   FROM visible_links link
     JOIN knowledge_artifacts artifact ON artifact.artifact_id = link.artifact_id AND artifact.status <> 'tombstoned'::knowledge_artifact_status
  GROUP BY link.artifact_id, link.role, link.target_kind, link.target_id;
COMMENT ON VIEW memory_v1.page_evidence_visible IS
  'One row per visible artifact-to-target citation, keyed by (artifact_id, role, target_kind, target_id) and joinable to pages_live on artifact_id, documents_live on target_id for claim and document targets, and the fact relations on target_id for relation targets. EACH TARGET PASSES ITS OWN VISIBILITY GATE: a citation appears only while its cited lineage is live or its cited relation still has surviving provenance, so forgetting a source removes the link rather than leaving a reference to vanished content. The authoritative citation set is evaluated once and joined directly to non-tombstoned artifact status, which is exactly the membership rule pages_live applies, so a visible page always has at least one row here and a link never outlives the page that carries it. A claim citation is a stable coordinate on the asserting LINEAGE, and its chunk content hashes are exposed only as locators inside that already authorized lineage: the hash never authorizes a read and cannot be used to bypass the lineage gate. Because several chunk coordinates in one lineage collapse into one association, link_count reports exactly how many underlying links were collapsed. The view carries no clocks.';

CREATE VIEW memory_v1.tags_current (
  tag_id, -- Stable identity of the tag; assignments point at it, so a rename changes no assignment.
  name, -- The tag's current name with the spelling it was declared with, unique within the deployment ignoring letter case.
  description, -- What the tag means and when to apply it, written by the caller for agents.
  created_at, -- When the tag was registered, a registry instant rather than a world-time clock.
  updated_at -- When the tag's name or description last changed, a registry instant rather than a world-time clock.
) AS
 SELECT tag_id,
    name,
    description,
    created_at,
    updated_at
   FROM tags t;
COMMENT ON VIEW memory_v1.tags_current IS
  'One row per registered document tag, keyed by tag_id. A tag is a caller-declared label with a description, created before any document carries it; its name is unique within the deployment ignoring letter case and is matched that way, so compare names with lower() on both sides. A renamed tag shows only its current name, because there are no aliases, and a deleted tag is absent. Tags are the deployment''s vocabulary rather than content from any source, so forgetting a document does not change this relation. The view carries no counts: join document_tags_live to count the live documents that carry a tag.';

CREATE VIEW memory_v1.testimony_currency_events_visible (
  event_id, -- Stable identity of this append-only transition record.
  claim_id, -- The claim whose testimony currency changed.
  doc_id, -- The live lineage whose basis change drove the transition.
  reconciliation_id, -- The single reconciliation run that emitted the transition, so a retried run is recognizable as one run.
  became_current, -- True when the claim regained currency and false when it lost currency.
  reason, -- Why currency changed, one of reextracted, version_superseded, version_archived, or review_restored.
  from_extractor_version, -- The superseded extractor generation for a re-extraction, null for the other reasons.
  from_version_id, -- The superseded document version, exposed only while that version is itself visible and null otherwise.
  occurred_at -- When the transition occurred, which is a transaction-time instant and never a validity clock.
) AS
 SELECT e.event_id,
    e.claim_id,
    e.doc_id,
    e.reconciliation_id,
    e.became_current,
    e.reason::text AS reason,
    e.from_extractor_version,
    fv.version_id AS from_version_id,
    e.occurred_at
   FROM testimony_currency_events e
     JOIN memory_v1.documents_live dl ON dl.doc_id = e.doc_id
     JOIN memory_v1.claims_visible_history ch ON ch.claim_id = e.claim_id AND ch.doc_id = e.doc_id
     LEFT JOIN memory_v1.document_versions_visible fv ON fv.version_id = e.from_version_id AND fv.doc_id = e.doc_id;
COMMENT ON VIEW memory_v1.testimony_currency_events_visible IS
  'One row per visible D54 testimony-currency transition, keyed by event_id and joined to claims_visible_history on claim_id and to documents_live on doc_id. A currency transition is BOOKKEEPING and never validity: nothing about the claim changes and no fact is adjudicated by it. Transitions of forgotten lineages and of claims whose source version is tombstoned are absent, and from_version_id is null rather than dangling whenever the superseded version is itself no longer visible, so this relation cannot be read as a tombstone side channel. The occurrence instant is transaction time; the view carries no counts and no world-validity clocks.';

CREATE VIEW rememberstack_graph_internal.crossrefs_live (
  crossref_id,
  from_doc_id,
  to_doc_id,
  kind,
  context,
  created_at,
  bindings,
  source_labels
) AS
 SELECT (array_agg(x.crossref_id ORDER BY x.crossref_id))[1] AS crossref_id,
    x.from_doc_id,
    x.to_doc_id,
    x.kind::text AS kind,
    (array_agg(x.context ORDER BY x.crossref_id))[1] AS context,
    (array_agg(x.created_at ORDER BY x.crossref_id))[1] AS created_at,
    array_agg(DISTINCT x.binding::text ORDER BY (x.binding::text)) AS bindings,
    COALESCE(array_agg(DISTINCT x.source_label COLLATE "C" ORDER BY (x.source_label COLLATE "C")) FILTER (WHERE x.source_label IS NOT NULL), ARRAY[]::text[]) AS source_labels
   FROM document_crossrefs x
     JOIN document_reference_generations generation ON generation.version_id = x.from_version_id AND generation.generation_id = x.generation_id AND generation.status = 'active'::text
     JOIN document_version_scope scope ON scope.version_id = x.from_version_id AND scope.doc_id = x.from_doc_id AND scope.selectable AND scope.in_force @> statement_timestamp()
     JOIN documents target ON target.doc_id = x.to_doc_id AND target.deleted_at IS NULL AND target.archived_at IS NULL
  WHERE x.resolved AND x.to_doc_id IS NOT NULL
  GROUP BY x.from_doc_id, x.to_doc_id, x.kind;

CREATE VIEW rememberstack_graph_internal.documents_live (
  doc_id,
  title,
  source_uri,
  published_at
) AS
 SELECT d.doc_id,
    d.title,
    d.source_uri,
    v.published_at
   FROM documents d
     LEFT JOIN document_versions v ON v.version_id = d.current_version_id
  WHERE d.deleted_at IS NULL;

CREATE VIEW rememberstack_graph_internal.entities_live (
  entity_id,
  canonical_name,
  profile_summary
) AS
 SELECT scoped.entity_id,
    scoped.canonical_name,
    scoped.profile_summary
   FROM ( WITH survivor_map AS MATERIALIZED (
                 SELECT survivor.entity_id,
                    survivor.survivor_entity_id
                   FROM v_memory_entity_survivor survivor
                ), provenance AS MATERIALIZED (
                 SELECT survivor.survivor_entity_id AS entity_id
                   FROM mentions mention
                     JOIN chunks chunk ON chunk.chunk_id = mention.chunk_id
                     JOIN document_versions version ON version.version_id = chunk.version_id AND version.doc_id = mention.doc_id AND version.deleted_at IS NULL
                     JOIN documents document ON document.doc_id = version.doc_id AND document.deleted_at IS NULL
                     CROSS JOIN LATERAL ( SELECT decision.entity_id
                           FROM resolution_decisions decision
                          WHERE decision.mention_id = mention.mention_id AND decision.superseded_by IS NULL
                          ORDER BY decision.decided_at DESC, decision.decision_id DESC
                         LIMIT 1) decided
                     JOIN survivor_map survivor ON survivor.entity_id = decided.entity_id
                UNION ALL
                 SELECT survivor.survivor_entity_id
                   FROM documents document
                     JOIN survivor_map survivor ON survivor.entity_id = document.document_entity_id
                  WHERE document.deleted_at IS NULL
                )
         SELECT e.entity_id,
            e.canonical_name,
            e.profile_summary
           FROM entities e
          WHERE e.status = 'active'::entity_status AND (EXISTS ( SELECT 1
                   FROM provenance
                  WHERE provenance.entity_id = e.entity_id))) scoped;

CREATE VIEW rememberstack_graph_internal.relations_history (
  relation_id,
  subject_entity_id,
  object_entity_id,
  predicate,
  valid_from,
  valid_until,
  ingested_at,
  invalidated_at,
  valid_precision
) AS
 SELECT r.relation_id,
    subject.survivor_entity_id AS subject_entity_id,
    object.survivor_entity_id AS object_entity_id,
    r.predicate,
    r.valid_from,
    r.valid_until,
    r.ingested_at,
    r.invalidated_at,
    r.valid_precision::text AS valid_precision
   FROM relations r
     JOIN v_memory_entity_survivor subject ON subject.entity_id = r.subject_entity_id
     JOIN v_memory_entity_survivor object ON object.entity_id = r.object_entity_id
     JOIN rememberstack_graph_internal.entities_live subject_entity ON subject_entity.entity_id = subject.survivor_entity_id
     JOIN rememberstack_graph_internal.entities_live object_entity ON object_entity.entity_id = object.survivor_entity_id
  WHERE (EXISTS ( SELECT 1
           FROM relation_evidence evidence
             JOIN documents evidence_document ON evidence_document.doc_id = evidence.doc_id AND evidence_document.deleted_at IS NULL
          WHERE evidence.relation_id = r.relation_id));

CREATE VIEW rememberstack_graph_internal.relations_current (
  relation_id,
  subject_entity_id,
  object_entity_id,
  predicate,
  valid_from,
  valid_until,
  ingested_at,
  invalidated_at,
  valid_precision
) AS
 SELECT h.relation_id,
    h.subject_entity_id,
    h.object_entity_id,
    h.predicate,
    h.valid_from,
    h.valid_until,
    h.ingested_at,
    h.invalidated_at,
    h.valid_precision
   FROM rememberstack_graph_internal.relations_history h
     CROSS JOIN ( SELECT statement_timestamp() AS evaluated_at) clock
  WHERE h.ingested_at <= clock.evaluated_at AND h.invalidated_at IS NULL AND h.valid_from <= clock.evaluated_at AND (h.valid_precision = 'open'::text OR h.valid_until > clock.evaluated_at);
"""
"""Every view that read the column, rewritten without it, in dependency order."""

_DEPLOYMENTS_COMMENT: Final = (
    "Identity root for the one deployment this database serves (D16/D68/D182);"
    " it holds at most one row. Entity spaces, registries, graphs and buckets are"
    " never shared across deployments, and no other table carries deployment_id."
)

_RECORD_VIEW_PRIVILEGES: Final = """
SELECT format('%I.%I', n.nspname, c.relname) AS name,
       quote_ident(pg_get_userbyid(c.relowner)) AS owner,
       CASE WHEN acl.grantee = 0 THEN 'PUBLIC'
            ELSE quote_ident(pg_get_userbyid(acl.grantee)) END AS grantee,
       acl.privilege_type,
       acl.is_grantable
FROM pg_class AS c
JOIN pg_namespace AS n ON n.oid = c.relnamespace
LEFT JOIN LATERAL aclexplode(c.relacl) AS acl ON acl.grantee <> c.relowner
WHERE format('%I.%I', n.nspname, c.relname) = ANY(:names)
"""

_RECORD_VIEW_COLUMN_PRIVILEGES: Final = """
SELECT format('%I.%I', n.nspname, c.relname) AS name,
       quote_ident(a.attname) AS column_name,
       CASE WHEN acl.grantee = 0 THEN 'PUBLIC'
            ELSE quote_ident(pg_get_userbyid(acl.grantee)) END AS grantee,
       acl.privilege_type,
       acl.is_grantable
FROM pg_attribute AS a
JOIN pg_class AS c ON c.oid = a.attrelid
JOIN pg_namespace AS n ON n.oid = c.relnamespace
CROSS JOIN LATERAL aclexplode(a.attacl) AS acl
WHERE a.attnum > 0 AND NOT a.attisdropped AND a.attname <> 'deployment_id'
  AND format('%I.%I', n.nspname, c.relname) = ANY(:names)
ORDER BY 1, 3, 4, 5, a.attnum
"""

_RECORD_FUNCTION_PRIVILEGES: Final = """
SELECT format('%I.%I', n.nspname, p.proname) AS name,
       quote_ident(pg_get_userbyid(p.proowner)) AS owner,
       p.proacl IS NULL AS default_acl,
       CASE WHEN acl.grantee = 0 THEN 'PUBLIC'
            ELSE quote_ident(pg_get_userbyid(acl.grantee)) END AS grantee,
       acl.privilege_type,
       acl.is_grantable
FROM pg_proc AS p
JOIN pg_namespace AS n ON n.oid = p.pronamespace
LEFT JOIN LATERAL aclexplode(p.proacl) AS acl ON acl.grantee <> p.proowner
WHERE format('%I.%I', n.nspname, p.proname) = ANY(:names)
"""


#: Non-owner grantees of a freshly created view or function: only the
#: creating role's default privileges can have put them there.
_VIEW_GRANTEES = text(
    "SELECT DISTINCT CASE WHEN acl.grantee = 0 THEN 'PUBLIC'"
    " ELSE quote_ident(pg_get_userbyid(acl.grantee)) END"
    " FROM pg_class AS c CROSS JOIN LATERAL aclexplode(c.relacl) AS acl"
    " WHERE c.oid = CAST(:name AS regclass) AND acl.grantee <> c.relowner"
)
_FUNCTION_GRANTEES = text(
    "SELECT DISTINCT CASE WHEN acl.grantee = 0 THEN 'PUBLIC'"
    " ELSE quote_ident(pg_get_userbyid(acl.grantee)) END"
    " FROM pg_proc AS p CROSS JOIN LATERAL aclexplode(p.proacl) AS acl"
    " WHERE p.oid = CAST(:signature AS regprocedure) AND acl.grantee <> p.proowner"
)


def _restore_privileges(
    *, connection: Connection, views: list, view_columns: list, functions: list
) -> None:
    """Give each recreated object exactly its recorded owner and grants.

    A recreated object first loses whatever the creating role's default
    privileges gave it, so it ends with the recorded grants and no more.
    Column grants on a view (such as the graph role's grant on two columns of
    ``v_memory_entity_survivor``) are restored for every column that remains.
    """
    owners: dict[str, str] = {}
    for row in views:
        owners[row.name] = row.owner
    for name, owner in owners.items():
        for grantee in connection.execute(_VIEW_GRANTEES, {"name": name}).scalars():
            op.execute(f"REVOKE ALL ON TABLE {name} FROM {grantee}")
        op.execute(f"ALTER VIEW {name} OWNER TO {owner}")
    for row in views:
        if row.grantee is None:
            continue
        option = " WITH GRANT OPTION" if row.is_grantable else ""
        op.execute(
            f"GRANT {row.privilege_type} ON TABLE {row.name} TO {row.grantee}{option}"
        )
    column_grants: dict[tuple[str, str, str, bool], list[str]] = {}
    for row in view_columns:
        key = (row.name, row.grantee, row.privilege_type, row.is_grantable)
        column_grants.setdefault(key, []).append(row.column_name)
    for (name, grantee, privilege, grantable), columns in column_grants.items():
        option = " WITH GRANT OPTION" if grantable else ""
        op.execute(
            f"GRANT {privilege} ({', '.join(columns)}) ON TABLE {name}"
            f" TO {grantee}{option}"
        )

    signatures = {
        name: signature
        for name, signature in connection.execute(
            text(
                "SELECT format('%I.%I', n.nspname, p.proname),"
                " p.oid::regprocedure::text FROM pg_proc AS p"
                " JOIN pg_namespace AS n ON n.oid = p.pronamespace"
                " WHERE format('%I.%I', n.nspname, p.proname) = ANY(:names)"
            ),
            {"names": list(_RECREATED_FUNCTIONS)},
        )
    }
    seen: set[str] = set()
    for row in functions:
        if row.name not in _DROPPED_NAMES:
            # CREATE OR REPLACE kept this function's owner and ACL.
            continue
        signature = signatures[row.name]
        if row.name not in seen:
            # A dropped and recreated function starts from the creating
            # role's defaults: reset it to the recorded owner and ACL.
            seen.add(row.name)
            for grantee in connection.execute(
                _FUNCTION_GRANTEES, {"signature": signature}
            ).scalars():
                op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM {grantee}")
            if row.default_acl:
                # The recorded ACL was PostgreSQL's default: EXECUTE for PUBLIC.
                op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO PUBLIC")
            else:
                op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
            op.execute(f"ALTER FUNCTION {signature} OWNER TO {row.owner}")
        if row.grantee is None:
            continue
        option = " WITH GRANT OPTION" if row.is_grantable else ""
        op.execute(
            f"GRANT {row.privilege_type} ON FUNCTION {signature} TO {row.grantee}{option}"
        )


def upgrade() -> None:
    """Drop the column everywhere but ``deployments`` and rebuild what used it."""
    connection = op.get_bind()
    # Hold off writers (a previous-release process may still run) until commit,
    # so no row can arrive between the ownership check and the column drop.
    op.execute(f"LOCK TABLE deployments, {', '.join(_TABLES)} IN EXCLUSIVE MODE")
    deployments = connection.execute(
        text("SELECT count(*) FROM deployments")
    ).scalar_one()
    if deployments > 1:
        raise RuntimeError(
            f"D182 needs a database that serves one deployment; this one holds {deployments}"
        )
    deployment_id = connection.execute(
        text("SELECT deployment_id FROM deployments")
    ).scalar_one_or_none()
    for table in _TABLES:
        foreign = connection.execute(
            text(
                f"SELECT EXISTS (SELECT 1 FROM {table}"
                " WHERE deployment_id IS DISTINCT FROM :deployment_id)"
            ),
            {"deployment_id": deployment_id},
        ).scalar_one()
        if foreign:
            raise RuntimeError(
                f"D182 found rows in {table} whose deployment_id is not this"
                f" database's deployment ({deployment_id}); it cannot drop the"
                " column without adopting them"
            )
    op.execute("CREATE UNIQUE INDEX deployments_one_row ON deployments ((true))")
    set_comment(target="TABLE deployments", comment=_DEPLOYMENTS_COMMENT)

    views = list(
        connection.execute(
            text(_RECORD_VIEW_PRIVILEGES), {"names": list(_DROPPED_VIEWS)}
        )
    )
    view_columns = list(
        connection.execute(
            text(_RECORD_VIEW_COLUMN_PRIVILEGES), {"names": list(_DROPPED_VIEWS)}
        )
    )
    functions = list(
        connection.execute(
            text(_RECORD_FUNCTION_PRIVILEGES), {"names": list(_RECREATED_FUNCTIONS)}
        )
    )
    if {row.name for row in views} != set(_DROPPED_VIEWS):
        raise RuntimeError(
            "D182 found a different set of views than it was written for"
        )
    if {row.name for row in functions} != set(_RECREATED_FUNCTIONS):
        raise RuntimeError(
            "D182 found a different set of functions than it was written for"
        )

    for view in _DROPPED_VIEWS:
        op.execute(f"DROP VIEW {view}")
    for function in _DROPPED_FUNCTIONS:
        op.execute(f"DROP FUNCTION {function}")
    for statement in _DROP_FOREIGN_KEYS:
        op.execute(statement)
    for table in (*_TABLES,):
        op.execute(f"ALTER TABLE {table} DROP COLUMN deployment_id")
    for table in _SINGLETON_TABLES:
        op.execute(
            f"ALTER TABLE {table} ADD COLUMN singleton boolean NOT NULL DEFAULT true"
            f" CONSTRAINT {table}_singleton_check CHECK (singleton),"
            f" ADD CONSTRAINT {table}_pkey PRIMARY KEY (singleton)"
        )
        set_comment(
            target=f"COLUMN {table}.singleton",
            comment="Always true: the primary key that keeps this table to one row.",
        )
    for statement in (*_ADD_KEYS, *_CREATE_INDEXES, *_ADD_FOREIGN_KEYS):
        op.execute(statement)

    apply_view_ddl(sql=D182_VIEW_DDL)
    apply_ddl(sql=D182_FUNCTION_DDL)
    _restore_privileges(
        connection=connection,
        views=views,
        view_columns=view_columns,
        functions=functions,
    )


def downgrade() -> None:
    """Refuse: the composite keys cannot be rebuilt without a restore."""
    raise RuntimeError(
        "D182 is not reversible; restore the backup taken before the upgrade"
    )
