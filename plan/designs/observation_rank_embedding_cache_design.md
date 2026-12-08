# Historical pointer: Observation rank embedding cache

**Status:** Superseded and withdrawn by [D118](../../decisions.md#d118-immutable-claims-mutable-facts-one-world-time-window) and [D175](../../decisions.md#d175-decision-api-only-adjudication) (2026-12-08).

This unaccepted pre-D118 design proposed a write-path embedding cache
(`RankEmbedCache`) for `observation_adjudication.py._rank` in the legacy
`ObservationAdjudicator`. D118 replaced `ObservationAdjudicator`'s direct write
path with `FactAdjudicator` and full-text plus context candidate nomination
(`fact_application_inputs.py`), and D175 deletes the retired
`observation_adjudication.py` and orphaned `rank_embed_cache.py` modules.

Current binding contracts:
- Fact adjudication and candidate nomination: [mutable fact windows](mutable_fact_windows_design.md), [contextual fact nomination](contextual_fact_nomination_design.md), and [System One fact adjudication](jev_adjudication_design.md).
- P1 observation vectors: [PostgreSQL P1 search projection](postgres_p1_search_projection_design.md).
- Historical research: [observation rank embedding cache analysis](../analysis/observation_rank_embedding_cache.md) and [decision-API-only adjudication analysis](../analysis/decision_api_only_adjudication.md).
