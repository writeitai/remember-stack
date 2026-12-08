"""The identity and recognition snapshot of one LoCoMo deployment (design §8.2).

The protocol takes one snapshot just before the §5.1 settle step and one just
after it, and the harness ``settle`` command checkpoints both beside the
settle report. A snapshot (``model.IdentitySnapshot``) is one read-only SQL
statement, run with ``psql`` inside the deployment's PostgreSQL container, that
prints one JSON object:

- ``active_entities`` and ``merged_entities``;
- ``recognition_basis``: recognition decisions by ``recognition_basis``;
- ``merges``: every merge event, with both entities' canonical names;
- ``guard_merged``: the pairs whose verdict a guard tripped and that merged at
  the stricter bar (reported, not gated);
- ``current_guard_refusals``: D166 §8.3's query, the engine's own
  ``CURRENT_GUARD_REFUSALS`` under the protocol's pinned identity settings;
- ``provider_calls``: every provider call by ledger, stage and metering tier,
  with calls, calls made on a retried work attempt, failed calls, spend and
  median and 95th-percentile latency. Jev T4 is the worker tier ``T4_small``;
  identity convergence is the worker tier ``identity_pair_jev`` and the
  settle command's ``surface`` call site ``identity_convergence``.

A provider's own retries within one call (for example after a rate limit)
show only in that call's latency.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import bindparam
from sqlalchemy import Float
from sqlalchemy import String
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

from benchmarks.locomo.protocol import IDENTITY_SETTINGS
from rememberstack.spine.identity_convergence import CURRENT_GUARD_REFUSALS
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION


def _guard_pairs(*, source: str) -> str:
    """Aggregate guard pairs from ``source``, named by their entities."""
    return f"""(
      SELECT coalesce(json_agg(json_build_object(
               'entity_id_low', pair.entity_id_low, 'low', low.canonical_name,
               'entity_id_high', pair.entity_id_high, 'high', high.canonical_name,
               'guard_kind', pair.guard_kind, 'p_same', pair.p_same)
             ORDER BY pair.entity_id_low, pair.entity_id_high), '[]'::json)
      FROM ({source}) AS pair
      JOIN entities low
        ON low.deployment_id = :deployment_id
       AND low.entity_id = pair.entity_id_low
      JOIN entities high
        ON high.deployment_id = :deployment_id
       AND high.entity_id = pair.entity_id_high
    )"""


_SNAPSHOT_SQL = f"""
SELECT json_build_object(
  'deployment_id', CAST(:deployment_id AS uuid),
  'active_entities', (
    SELECT count(*) FROM entities
    WHERE deployment_id = :deployment_id AND status = 'active'
  ),
  'merged_entities', (
    SELECT count(*) FROM entities
    WHERE deployment_id = :deployment_id AND status = 'merged'
  ),
  'recognition_basis', (
    SELECT coalesce(json_object_agg(basis.basis, basis.decisions), '{{}}'::json)
    FROM (
      SELECT coalesce(features ->> 'recognition_basis', 'unrecorded') AS basis,
             count(*) AS decisions
      FROM resolution_decisions
      WHERE deployment_id = :deployment_id
      GROUP BY 1
    ) AS basis
  ),
  'merges', (
    SELECT coalesce(json_agg(json_build_object(
             'survivor_id', m.survivor_id, 'survivor', survivor.canonical_name,
             'absorbed_id', m.absorbed_id, 'absorbed', absorbed.canonical_name,
             'decided_by', m.decided_by, 'reversed', m.reversed_by IS NOT NULL)
           ORDER BY m.decided_at, m.merge_id), '[]'::json)
    FROM merge_events m
    JOIN entities survivor
      ON survivor.deployment_id = m.deployment_id
     AND survivor.entity_id = m.survivor_id
    JOIN entities absorbed
      ON absorbed.deployment_id = m.deployment_id
     AND absorbed.entity_id = m.absorbed_id
    WHERE m.deployment_id = :deployment_id
  ),
  'guard_merged', {
    _guard_pairs(
        source=(
            "SELECT entity_id_low, entity_id_high, guard_kind, p_same"
            " FROM identity_pair_verdicts"
            " WHERE deployment_id = :deployment_id AND outcome = 'guard_merged'"
        )
    )
},
  'current_guard_refusals', {_guard_pairs(source=CURRENT_GUARD_REFUSALS.text)},
  'provider_calls', (
    SELECT coalesce(json_agg(json_build_object(
             'ledger', calls.ledger, 'stage', calls.stage, 'tier', calls.tier,
             'calls', calls.calls,
             'retried_attempt_calls', calls.retried_attempt_calls,
             'failed_calls', calls.failed_calls, 'cost_usd', calls.cost_usd,
             'latency_ms_p50', calls.latency_ms_p50,
             'latency_ms_p95', calls.latency_ms_p95)
           ORDER BY calls.ledger, calls.stage, calls.tier), '[]'::json)
    FROM (
      SELECT 'worker' AS ledger, stage::text AS stage,
             coalesce(tier, 'untiered') AS tier, count(*) AS calls,
             count(*) FILTER (WHERE attempt > 1) AS retried_attempt_calls,
             count(*) FILTER (WHERE outcome <> 'ok') AS failed_calls,
             sum(cost_usd) AS cost_usd,
             percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms)
               AS latency_ms_p50,
             percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)
               AS latency_ms_p95
      FROM cost_ledger
      WHERE deployment_id = :deployment_id
      GROUP BY 2, 3
      UNION ALL
      SELECT 'surface', surface::text, call_site, count(*), 0,
             count(*) FILTER (WHERE outcome <> 'ok'), sum(cost_usd),
             percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms),
             percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)
      FROM surface_cost_ledger
      WHERE deployment_id = :deployment_id
      GROUP BY 2, 3
    ) AS calls
  )
)
"""


def identity_report_sql(*, deployment_id: UUID) -> str:
    """The snapshot statement for ``deployment_id``, with every value inlined.

    The §8.3 query is bound to the protocol's pinned identity settings, so a
    snapshot reads the refusals that are current under the protocol, not
    under whatever the deployment was started with.
    """
    statement = text(_SNAPSHOT_SQL).bindparams(
        bindparam("deployment_id", str(deployment_id), type_=String),
        bindparam("merge_threshold", IDENTITY_SETTINGS.merge_threshold, type_=Float),
        bindparam(
            "same_name_merge_threshold",
            IDENTITY_SETTINGS.same_name_merge_threshold,
            type_=Float,
        ),
        bindparam(
            "guarded_merge_accept", IDENTITY_SETTINGS.guarded_merge_accept, type_=Float
        ),
        bindparam("model", IDENTITY_SETTINGS.jev_release, type_=String),
        bindparam("question_version", IDENTITY_PAIR_QUESTION_VERSION, type_=String),
        bindparam(
            "state_fingerprint", IDENTITY_SETTINGS.state_fingerprint(), type_=String
        ),
    )
    compiled = statement.compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
    )
    return f"{compiled};\n"
