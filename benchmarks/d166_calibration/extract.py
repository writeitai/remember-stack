"""Candidate pairs from one restored, migrated retained store (D166 §11 item 1).

The engine's own job does the work: every profiled active root is queued as an
identity check in the private copy, the job's batch statement resolves each
one's closure spellings, ``_nominate`` nominates exactly as a run would, the
batch's attestation check drops what a run would defer, and ``_build_states``
renders the state Jev would be asked on. Nothing calls a provider: the job is
built with a System One client that refuses every call.

Similarities are measured separately (the nominator ranks by them but does
not return them): the best trigram similarity and a shared Daitch–Mokotoff
code between the two closures' spellings, and the cosine similarity of the
two published profile vectors.
"""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.ports.p1_index import ENTITY_INPUT_POLICY
from rememberstack.spine.identity_convergence import _awaiting_withdrawal
from rememberstack.spine.identity_convergence import _COUNT_CLOSURE_DOCUMENTS
from rememberstack.spine.identity_convergence import _fact_sources
from rememberstack.spine.identity_convergence import _load_closure_aliases
from rememberstack.spine.identity_convergence import _profile_input_hash
from rememberstack.spine.identity_convergence import _swap_state
from rememberstack.spine.identity_convergence import closure_guard_refuses
from rememberstack.spine.identity_convergence import hub_guard_refuses
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import IDENTITY_STATE_RENDERER_VERSION
from rememberstack.spine.identity_convergence import IdentityConvergence
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_convergence import request_identity_checks_on
from rememberstack.workers import P1Settings

_ALL_ROOTS = 1_000_000
"""Batch size and document-count limit large enough for any retained store."""


class _NoProviderCalls:
    """A System One client that refuses every call: extraction is offline."""

    def evaluate(self, **_: object) -> Any:
        raise RuntimeError("calibration extraction makes no provider calls")


def extract_store(
    *, engine: Engine, store: str, deployment_id: UUID | None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Nominate and render every askable pair of one store; return pairs and counts.

    The engine must be a private restored copy: the identity check requests
    this queues are written to it.
    """
    # the shipped settings, never the environment: extraction is reproducible
    settings = IdentityConvergenceSettings.model_construct(batch_entities=_ALL_ROOTS)
    embedding_model = P1Settings.model_construct().embedding_model
    job = extraction_job(
        engine=engine, settings=settings, embedding_model=embedding_model
    )
    with engine.begin() as connection:
        deployment_id = deployment_id or UUID(
            str(connection.execute(_ONE_DEPLOYMENT).scalar_one())
        )
        params = {
            "deployment_id": deployment_id,
            "embedding_model": embedding_model,
            "input_policy": ENTITY_INPUT_POLICY,
        }
        active, profiled_ids = connection.execute(_PROFILED_ROOTS, params).one()
        request_identity_checks_on(
            connection=connection,
            deployment_id=deployment_id,
            entity_ids=[UUID(str(value)) for value in profiled_ids or ()],
            interval_s=settings.interval_s,
        )
    batch = job._take_batch(
        deployment_id=deployment_id, taken=set(), ignore_retry_after=True
    )
    sources = {
        request.entity_id: request.lemmas
        for request in batch
        if request.status == "active" and request.profiled
    }
    roots, pairs = job._nominate(deployment_id=deployment_id, sources=sources)
    involved = sorted(
        set(sources) & set(roots) | {node for key in pairs for node in key},
        key=lambda value: value.int,
    )
    salient = job._load_salient(deployment_id=deployment_id, root_ids=involved)
    unattested = {
        root_id
        for root_id in involved
        if _profile_input_hash(
            canonical_name=roots[root_id].canonical_name,
            statements=tuple(fact.statement for fact in salient.get(root_id, ())),
        )
        != roots[root_id].profile_hash
    }
    keys = sorted(
        (key for key in pairs if not unattested & set(key)),
        key=lambda key: (key[0].int, key[1].int),
    )
    with engine.connect() as connection:
        root_ids = {node for key in keys for node in key}
        aliases = _load_closure_aliases(
            connection=connection,
            deployment_id=deployment_id,
            roots=roots,
            root_ids=root_ids,
        )
        fact_sources = _fact_sources(
            connection=connection,
            deployment_id=deployment_id,
            salient=salient,
            root_ids=root_ids,
        )
        pending = _awaiting_withdrawal(
            sources=fact_sources, salient=salient, root_ids=root_ids
        )
        built = job._build_states(
            connection=connection,
            deployment_id=deployment_id,
            roots=roots,
            aliases=aliases,
            salient=salient,
            keys=[key for key in keys if not pending.intersection(key)],
            sources_by_fact=fact_sources,
        )
        asked = list(built)
        documents = {
            root_id: int(
                connection.execute(
                    _COUNT_CLOSURE_DOCUMENTS,
                    {
                        "deployment_id": deployment_id,
                        "member_ids": list(roots[root_id].members),
                        "limit": _ALL_ROOTS,
                    },
                ).scalar_one()
            )
            for root_id in {node for key in asked for node in key}
        }
        spelling = _spelling_similarity(
            connection=connection, keys=asked, lemmas=sources
        )
        vector = _vector_similarity(
            connection=connection, deployment_id=deployment_id, keys=asked
        )
    records = []
    for index, key in enumerate(asked):
        low, high = (roots[node] for node in key)
        trigram, phonetic = spelling.get(index, (0.0, False))
        guard = _guard(
            documents=(documents[key[0]], documents[key[1]]),
            members=(len(low.members), len(high.members)),
            settings=settings,
        )
        nominated_by = sorted(pairs[key].nominated_by)
        state = built[key]
        records.append(
            {
                "pair_id": f"{store}:{key[0]}:{key[1]}",
                "source": {"kind": "store", "store": store},
                "stratum": "guarded" if guard else "main",
                "guard": guard,
                "nominated_by": nominated_by,
                "similarity_band": similarity_band(
                    nominated_by=nominated_by,
                    spelling=trigram,
                    vector=vector.get(index, 0.0),
                ),
                "spelling_similarity": round(trigram, 4),
                "phonetic_match": phonetic,
                "vector_similarity": round(vector.get(index, 0.0), 4),
                "closure_members": [len(low.members), len(high.members)],
                "closure_documents": [documents[key[0]], documents[key[1]]],
                "question_version": IDENTITY_PAIR_QUESTION_VERSION,
                "renderer": IDENTITY_STATE_RENDERER_VERSION,
                "states": {"ab": state, "ba": _swap_state(state)},
            }
        )
    summary = {
        "store": store,
        "deployment_id": str(deployment_id),
        "active_roots": int(active),
        "profiled_roots": len(sources),
        "unattested_roots": len(unattested),
        "pending_roots": len(pending),
        "pairs_nominated": len(pairs),
        "pairs_deferred_unattested": len(pairs) - len(keys),
        "pairs_deferred_pending": len(keys) - len(asked),
        "pairs": len(records),
        "guarded_pairs": sum(record["stratum"] == "guarded" for record in records),
        "hub_document_cap": settings.hub_document_cap,
        "max_closure_members": settings.max_closure_members,
    }
    return records, summary


def extraction_job(
    *, engine: Engine, settings: IdentityConvergenceSettings, embedding_model: str
) -> IdentityConvergence:
    """The engine's identity job, built so that it can make no provider call."""
    return IdentityConvergence(
        engine=engine,
        systemone=_NoProviderCalls(),
        wire_model="calibration-extract",
        profile_refresher=None,
        embedding_model=embedding_model,
        settings=settings,
    )


def similarity_band(*, nominated_by: list[str], spelling: float, vector: float) -> str:
    """The stratum band: trigram similarity when spelling nominated, else vector."""
    if "spelling" not in nominated_by:
        return "vector:" + _bucket(value=vector, edges=_VECTOR_EDGES)
    if spelling < float(_SPELLING_EDGES[0]):
        return "spelling:phonetic"  # nominated by a shared sound-alike code only
    return "spelling:" + _bucket(value=spelling, edges=_SPELLING_EDGES)


_SPELLING_EDGES = ("0.30", "0.50", "0.70", "0.90", "1.00")
_VECTOR_EDGES = ("0.80", "0.85", "0.90", "0.95", "1.00")


def _bucket(*, value: float, edges: tuple[str, ...]) -> str:
    """The ``lower-upper`` band holding ``value``; the last band includes 1.0."""
    for lower, upper in zip(edges, edges[1:], strict=False):
        if value < float(upper) or upper == edges[-1]:
            return f"{lower}-{upper}"
    raise ValueError("a band needs at least two edges")


def _guard(
    *,
    documents: tuple[int, int],
    members: tuple[int, int],
    settings: IdentityConvergenceSettings,
) -> str | None:
    """Which merge guard would refuse the pair (§8.2 rules 3–4), if any."""
    if hub_guard_refuses(
        survivor_documents=documents[0],
        absorbed_documents=documents[1],
        cap=settings.hub_document_cap,
    ):
        return "hub"
    if closure_guard_refuses(
        survivor_members=members[0],
        absorbed_members=members[1],
        cap=settings.max_closure_members,
    ):
        return "closure"
    return None


def _spelling_similarity(
    *,
    connection: Any,
    keys: list[tuple[UUID, UUID]],
    lemmas: Mapping[UUID, frozenset[str]],
) -> dict[int, tuple[float, bool]]:
    """Best trigram similarity and any shared phonetic code, per pair index."""
    rows: tuple[list[int], list[str], list[str]] = ([], [], [])
    for index, (low, high) in enumerate(keys):
        for left in sorted(lemmas.get(low, ())):
            for right in sorted(lemmas.get(high, ())):
                rows[0].append(index)
                rows[1].append(left)
                rows[2].append(right)
    if not rows[0]:
        return {}
    return {
        int(index): (float(best), bool(phonetic))
        for index, best, phonetic in connection.execute(
            _SPELLING_SIMILARITY, {"i": rows[0], "a": rows[1], "b": rows[2]}
        )
    }


def _vector_similarity(
    *, connection: Any, deployment_id: UUID, keys: list[tuple[UUID, UUID]]
) -> dict[int, float]:
    """Cosine similarity of the two published profile vectors, per pair index."""
    if not keys:
        return {}
    return {
        int(index): float(similarity)
        for index, similarity in connection.execute(
            _VECTOR_SIMILARITY,
            {
                "deployment_id": deployment_id,
                "i": list(range(len(keys))),
                "low": [key[0] for key in keys],
                "high": [key[1] for key in keys],
            },
        )
    }


_ONE_DEPLOYMENT = text("SELECT DISTINCT deployment_id FROM entities")

_PROFILED_ROOTS = text(
    """
    SELECT count(*),
           array_agg(entity_id ORDER BY entity_id) FILTER (
             WHERE embedding IS NOT NULL
               AND embedding_text_hash IS NOT NULL
               AND profile_summary IS NOT NULL
               AND embedding_model = :embedding_model
               AND embedding_input_policy_version = :input_policy)
    FROM entities
    WHERE deployment_id = :deployment_id AND status = 'active'
    """
)

_SPELLING_SIMILARITY = text(
    """
    SELECT pair.i, max(similarity(pair.a, pair.b)),
           bool_or(daitch_mokotoff(pair.a) && daitch_mokotoff(pair.b))
    FROM unnest(CAST(:i AS integer[]), CAST(:a AS text[]), CAST(:b AS text[]))
         AS pair(i, a, b)
    GROUP BY pair.i
    """
)

_VECTOR_SIMILARITY = text(
    """
    SELECT pair.i, 1.0 - (low.embedding <=> high.embedding)
    FROM unnest(CAST(:i AS integer[]), CAST(:low AS uuid[]), CAST(:high AS uuid[]))
         AS pair(i, low_id, high_id)
    JOIN entities low
      ON low.deployment_id = :deployment_id AND low.entity_id = pair.low_id
    JOIN entities high
      ON high.deployment_id = :deployment_id AND high.entity_id = pair.high_id
    """
)
