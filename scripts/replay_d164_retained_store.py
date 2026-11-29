"""Replay D164 vs pre-D164 converging profile refresh on a restored retained store.

Run against an idle restored PostgreSQL 18 database (e.g., the frozen LoCoMo
Full-v45 retained store ``conv-26``, manifest SHA-256
``4db6705f9440099a39c4169bf1a6a0156259c35215a774e20f4acb5f7d5f7439``):

    PYTHONPATH=src:. uv run python scripts/replay_d164_retained_store.py \
        --source-dsn 'postgresql+psycopg://rememberstack:...@127.0.0.1:5432/locomo_conv26'

The script never modifies the source database. For each mode
(``auto_merge_enabled=False`` and ``auto_merge_enabled=True``) and each engine
path (pre-D164 oracle vs D164 batched), it creates an isolated clone via
``CREATE DATABASE ... WITH TEMPLATE ...``, clears a deterministic subset of
entity profiles, replays ``ConvergingProfileRefresher`` with zero live provider
calls (using recorded ``embedding_text_hash -> embedding`` vectors from the
source store backed by deterministic hash-keyed fallback vectors for newly
formed post-merge/post-split profiles), verifies non-vacuous execution, and
asserts zero behavioural diffs across ``entities``, ``aliases``,
``merge_events`` (modulo fresh UUIDs/timestamps), ``review_queue``, and
returned ``NeighborhoodReport`` tuples.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
from time import monotonic
from typing import Any
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy import event
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from rememberstack.adapters.postgres_p1 import PostgresP1Index
from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.core.embedding_input_policy import embedding_text_hash
from rememberstack.model import ClusterConfig
from rememberstack.model import EmbeddingRequest
from rememberstack.model import EmbeddingResponse
from rememberstack.model import NeighborhoodReport
from rememberstack.model import ProviderCallUsage
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS
from rememberstack.spine import ConvergingProfileRefresher
from rememberstack.spine import EntityClusterer
from rememberstack.spine import EntityProfileRefresher
from rememberstack.spine.clustering import _GATHER_NEIGHBORHOOD_MANY
from rememberstack.spine.clustering import _SELECT_ENTITY_LEMMAS
from rememberstack.spine.clustering import _SET_SIMILARITY_THRESHOLD
from rememberstack.spine.entity_registry import normalized_lemma
from tests.spine.d164_pre_oracle import PreD164EntityClusterer
from tests.spine.d164_pre_oracle import PreD164EntityProfileRefresher

_ROOT = Path(__file__).resolve().parents[1]


def _parse_pgvector(literal: str) -> tuple[float, ...]:
    """Parse PostgreSQL vector text literal '[0.1,0.2,...]' into a float tuple."""
    body = literal.strip()
    if body.startswith("[") and body.endswith("]"):
        body = body[1:-1]
    return tuple(float(part) for part in body.split(",") if part)


def _deterministic_vector(input_hash: str) -> tuple[float, ...]:
    """Build a deterministic unit-length fallback vector keyed strictly by input_hash."""
    digest = hashlib.sha256(f"d164-replay:{input_hash}".encode()).digest()
    raw = [0.0] * P1_VECTOR_DIMENSIONS
    for idx in range(32):
        raw[idx] = ((digest[idx] / 255.0) * 2.0) - 1.0
    norm = sum(v * v for v in raw) ** 0.5
    if norm == 0.0:
        raw[0] = 1.0
        norm = 1.0
    return tuple(v / norm for v in raw)


class _HashKeyedReplayProvider(FakeModelProvider):
    """Offline embedder backed by recorded input_hash -> vector mappings."""

    def __init__(self, *, recorded_by_hash: dict[str, tuple[float, ...]]) -> None:
        super().__init__()
        self._recorded = dict(recorded_by_hash)
        self.batches: list[tuple[str, ...]] = []

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        self.batches.append(request.texts)
        vectors: list[tuple[float, ...]] = []
        for item in request.texts:
            digest = embedding_text_hash(item)
            vectors.append(self._recorded.get(digest) or _deterministic_vector(digest))
        return EmbeddingResponse(
            vectors=tuple(vectors),
            usage=ProviderCallUsage(
                model_name=request.model,
                tokens_in=sum(len(t.split()) for t in request.texts),
                tokens_out=0,
                cost_usd=Decimal(0),
                latency_ms=1,
            ),
        )


@contextmanager
def _cloned_database(*, source_dsn: str, tag: str) -> Iterator[str]:
    """Create a private template clone of source_dsn and drop it on exit."""
    url = make_url(source_dsn)
    source_db = url.database
    if not source_db:
        raise ValueError("source_dsn must specify a database name")
    clone_db = f"d164_replay_{tag}_{uuid4().hex[:8]}"
    clone_roles = (f"rememberstack_query_{clone_db}", f"rememberstack_graph_{clone_db}")
    created_roles: list[str] = []
    admin_url = url.set(database="postgres")
    clone_url = url.set(database=clone_db)
    admin_engine = create_engine(admin_url, poolclass=NullPool)
    try:
        with admin_engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as conn:
            quote = conn.dialect.identifier_preparer.quote
            for role in clone_roles:
                exists = conn.execute(
                    text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}
                ).scalar_one_or_none()
                if exists is None:
                    conn.exec_driver_sql(f"CREATE ROLE {quote(role)} NOLOGIN")
                    created_roles.append(role)
            conn.exec_driver_sql(
                f"CREATE DATABASE {quote(clone_db)} WITH TEMPLATE {quote(source_db)}"
            )
        try:
            yield clone_url.render_as_string(hide_password=False)
        finally:
            with admin_engine.connect().execution_options(
                isolation_level="AUTOCOMMIT"
            ) as conn:
                quote = conn.dialect.identifier_preparer.quote
                conn.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                        " WHERE datname = :db AND pid <> pg_backend_pid()"
                    ),
                    {"db": clone_db},
                )
                conn.exec_driver_sql(f"DROP DATABASE IF EXISTS {quote(clone_db)}")
                for role in created_roles:
                    conn.exec_driver_sql(f"DROP ROLE IF EXISTS {quote(role)}")
    finally:
        admin_engine.dispose()


def _extract_source_metadata(
    *, source_dsn: str, deployment_id: UUID | None, embedding_model: str | None
) -> tuple[UUID, str, tuple[UUID, ...], dict[str, tuple[float, ...]]]:
    """Inspect source store read-only: deployment, model, entity IDs, recorded vectors."""
    engine = create_engine(source_dsn, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            if deployment_id is None:
                dep_rows = list(
                    conn.execute(
                        text("SELECT deployment_id FROM deployments")
                    ).scalars()
                )
                if len(dep_rows) != 1:
                    raise RuntimeError(
                        f"expected 1 deployment row, found {len(dep_rows)}; pass --deployment-id"
                    )
                resolved_dep = UUID(str(dep_rows[0]))
            else:
                resolved_dep = deployment_id
            if embedding_model is None:
                model_row = conn.execute(
                    text(
                        "SELECT embedding_model FROM entities"
                        " WHERE deployment_id = :d AND embedding_model IS NOT NULL"
                        " LIMIT 1"
                    ),
                    {"d": resolved_dep},
                ).scalar_one_or_none()
                if model_row is None:
                    raise RuntimeError(
                        "no recorded embedding_model found; pass --embedding-model"
                    )
                resolved_model = str(model_row)
            else:
                resolved_model = embedding_model
            entity_ids = tuple(
                UUID(str(eid))
                for eid in conn.execute(
                    text(
                        "SELECT entity_id FROM entities"
                        " WHERE deployment_id = :d AND status IN ('active', 'merged')"
                        " ORDER BY entity_id"
                    ),
                    {"d": resolved_dep},
                ).scalars()
            )
            recorded_by_hash: dict[str, tuple[float, ...]] = {}
            for text_hash, vec_text in conn.execute(
                text(
                    "SELECT embedding_text_hash, embedding::text"
                    " FROM entities"
                    " WHERE deployment_id = :d"
                    "   AND embedding_text_hash IS NOT NULL"
                    "   AND embedding IS NOT NULL"
                ),
                {"d": resolved_dep},
            ):
                recorded_by_hash[str(text_hash)] = _parse_pgvector(str(vec_text))
    finally:
        engine.dispose()
    return resolved_dep, resolved_model, entity_ids, recorded_by_hash


def _select_clear_subset(
    *, entity_ids: tuple[UUID, ...], fraction: float
) -> tuple[UUID, ...]:
    """Deterministically select a non-empty subset of entity_ids to clear."""
    cutoff = max(1, int(round(fraction * 100)))
    chosen = [
        eid
        for eid in entity_ids
        if (int(hashlib.sha256(str(eid).encode()).hexdigest()[:8], 16) % 100) < cutoff
    ]
    if not chosen and entity_ids:
        chosen = [entity_ids[0]]
    return tuple(chosen)


_ISO_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$"
)


def _normalize_json_value(value: Any, *, merge_id_map: dict[str, str]) -> Any:
    """Normalize freshly minted merge UUIDs and ISO timestamps inside JSON blobs."""
    if isinstance(value, str):
        if value in merge_id_map:
            return merge_id_map[value]
        if _ISO_TIMESTAMP_RE.match(value):
            return "<timestamp>"
        return value
    if isinstance(value, dict):
        return {
            _normalize_json_value(k, merge_id_map=merge_id_map): _normalize_json_value(
                v, merge_id_map=merge_id_map
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [
            _normalize_json_value(item, merge_id_map=merge_id_map) for item in value
        ]
    return value


def _pick_deferral_target(
    *, engine: Engine, deployment_id: UUID, entity_ids: tuple[UUID, ...]
) -> UUID | None:
    """Pick one deterministic member from a >=2-member neighborhood of nominated entities."""
    if not entity_ids:
        return None
    with engine.begin() as conn:
        raw_lemmas = [
            str(lemma)
            for lemma in conn.execute(
                _SELECT_ENTITY_LEMMAS,
                {"deployment_id": deployment_id, "entity_ids": list(entity_ids)},
            ).scalars()
        ]
        norm_lemmas = list(
            dict.fromkeys(normalized_lemma(surface=r) for r in raw_lemmas)
        )
        conn.execute(_SET_SIMILARITY_THRESHOLD)
        counts: dict[str, list[UUID]] = {}
        for start in range(0, len(norm_lemmas), 64):
            chunk = norm_lemmas[start : start + 64]
            for row in conn.execute(
                _GATHER_NEIGHBORHOOD_MANY,
                {"deployment_id": deployment_id, "lemmas": chunk},
            ).mappings():
                counts.setdefault(str(row["lemma"]), []).append(
                    UUID(str(row["entity_id"]))
                )
        for lemma in norm_lemmas:
            members = sorted(set(counts.get(lemma, ())), key=str)
            if len(members) >= 2:
                return members[0]
    return None


def _normalize_reports(
    *, engine: Engine, deployment_id: UUID, reports: tuple[NeighborhoodReport, ...]
) -> tuple[tuple[int, tuple[tuple[str, str], ...], int, bool], ...]:
    """Compare full NeighborhoodReports including merge pairs and black_hole_tightened."""
    with engine.connect() as conn:
        merge_pairs = {
            UUID(str(row["merge_id"])): (
                str(row["survivor_id"]),
                str(row["absorbed_id"]),
            )
            for row in conn.execute(
                text(
                    "SELECT merge_id, survivor_id, absorbed_id"
                    " FROM merge_events WHERE deployment_id = :d"
                ),
                {"d": deployment_id},
            ).mappings()
        }
    return tuple(
        (
            r.members,
            tuple(merge_pairs[mid] for mid in r.merged),
            r.queued_for_review,
            r.black_hole_tightened,
        )
        for r in reports
    )


def _snapshot_store(*, engine: Engine, deployment_id: UUID) -> dict[str, Any]:
    """Capture canonical comparable snapshots across all convergence-owned tables."""
    with engine.connect() as conn:
        entities = [
            {
                "entity_id": str(row["entity_id"]),
                "status": str(row["status"]),
                "merged_into": str(row["merged_into"]) if row["merged_into"] else None,
                "profile_summary": row["profile_summary"],
                "embedding": row["embedding"],
                "embedding_model": row["embedding_model"],
                "embedding_input_policy_version": row["embedding_input_policy_version"],
                "embedding_text_hash": row["embedding_text_hash"],
            }
            for row in conn.execute(
                text(
                    "SELECT entity_id, status::text AS status, merged_into,"
                    " profile_summary, embedding::text AS embedding,"
                    " embedding_model, embedding_input_policy_version,"
                    " embedding_text_hash"
                    " FROM entities WHERE deployment_id = :d ORDER BY entity_id"
                ),
                {"d": deployment_id},
            ).mappings()
        ]
        aliases = [
            {
                "alias_id": str(row["alias_id"]),
                "entity_id": str(row["entity_id"]),
                "alias_text": row["alias_text"],
                "normalized_lemma": row["normalized_lemma"],
                "provenance": str(row["provenance"]),
            }
            for row in conn.execute(
                text(
                    "SELECT alias_id, entity_id, alias_text, normalized_lemma,"
                    " provenance::text AS provenance"
                    " FROM aliases WHERE deployment_id = :d ORDER BY alias_id"
                ),
                {"d": deployment_id},
            ).mappings()
        ]
        raw_merge_rows = list(
            conn.execute(
                text(
                    "SELECT merge_id, survivor_id, absorbed_id, trigger_lemmas,"
                    " blast_radius, decided_by::text AS decided_by, reversed_by,"
                    " evidence, pre_merge_membership_snapshot"
                    " FROM merge_events WHERE deployment_id = :d"
                    " ORDER BY survivor_id, absorbed_id, decided_by,"
                    " trigger_lemmas, blast_radius,"
                    " (reversed_by IS NOT NULL), (evidence->'unmerge_of' IS NOT NULL)"
                ),
                {"d": deployment_id},
            ).mappings()
        )
        merge_id_map = {
            str(row["merge_id"]): f"<merge_event:{idx}>"
            for idx, row in enumerate(raw_merge_rows)
        }
        merge_events = [
            {
                "survivor_id": str(row["survivor_id"]),
                "absorbed_id": str(row["absorbed_id"]),
                "trigger_lemmas": list(row["trigger_lemmas"]),
                "blast_radius": int(row["blast_radius"]),
                "decided_by": str(row["decided_by"]),
                "reversed_by": (
                    merge_id_map.get(str(row["reversed_by"]), "<unknown_merge_event>")
                    if row["reversed_by"] is not None
                    else None
                ),
                "evidence": _normalize_json_value(
                    row["evidence"], merge_id_map=merge_id_map
                ),
                "pre_merge_membership_snapshot": _normalize_json_value(
                    row["pre_merge_membership_snapshot"], merge_id_map=merge_id_map
                ),
            }
            for row in raw_merge_rows
        ]
        review_queue = sorted(
            (
                {
                    "review_id": (
                        str(row["review_id"])
                        if str(row["item_kind"]) == "merge_cluster"
                        else "<ephemeral_review_id>"
                    ),
                    "item_kind": str(row["item_kind"]),
                    "status": str(row["status"]),
                    "candidate": _normalize_json_value(
                        row["candidate"], merge_id_map=merge_id_map
                    ),
                    "blast_radius": int(row["blast_radius"]),
                    "verdict_note": row["verdict_note"],
                }
                for row in conn.execute(
                    text(
                        "SELECT review_id, item_kind::text AS item_kind,"
                        " status::text AS status, candidate, blast_radius, verdict_note"
                        " FROM review_queue WHERE deployment_id = :d"
                        " ORDER BY item_kind, review_id"
                    ),
                    {"d": deployment_id},
                ).mappings()
            ),
            key=lambda item: (
                str(item["item_kind"]),
                str(item["review_id"]),
                json.dumps(item["candidate"], sort_keys=True),
            ),
        )
    return {
        "entities": entities,
        "aliases": aliases,
        "merge_events": merge_events,
        "review_queue": review_queue,
    }


@dataclass(frozen=True)
class _RunSummary:
    label: str
    auto_merge_enabled: bool
    elapsed_s: float
    sql_queries: int
    embed_batches: int
    reports: tuple[tuple[int, tuple[tuple[str, str], ...], int, bool], ...]
    merges_or_splits: int
    queued_reviews: int
    obs_deferrals: int
    snapshot: dict[str, Any]


def _run_one(
    *,
    source_dsn: str,
    deployment_id: UUID,
    embedding_model: str,
    entity_ids: tuple[UUID, ...],
    clear_ids: tuple[UUID, ...],
    recorded_by_hash: dict[str, tuple[float, ...]],
    auto_merge_enabled: bool,
    distance_cut: float,
    use_d164: bool,
) -> _RunSummary:
    """Execute one isolated replay run on a fresh template clone."""
    tag = f"{'d164' if use_d164 else 'pre'}_{'auto' if auto_merge_enabled else 'prop'}"
    with _cloned_database(source_dsn=source_dsn, tag=tag) as clone_dsn:
        config = Config(str(_ROOT / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", clone_dsn)
        command.upgrade(config=config, revision="head")

        engine = create_engine(clone_dsn)
        try:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE entities SET profile_summary = NULL, embedding = NULL,"
                        " embedding_model = NULL,"
                        " embedding_input_policy_version = NULL,"
                        " embedding_text_hash = NULL"
                        " WHERE deployment_id = :d AND entity_id = ANY(:ids)"
                    ),
                    {"d": deployment_id, "ids": list(clear_ids)},
                )

            provider = _HashKeyedReplayProvider(recorded_by_hash=recorded_by_hash)
            refresher = (
                EntityProfileRefresher if use_d164 else PreD164EntityProfileRefresher
            )(engine=engine, model_provider=provider, embedding_model=embedding_model)
            clusterer_cls = EntityClusterer if use_d164 else PreD164EntityClusterer
            captured_reports: list[NeighborhoodReport] = []
            decided_slots = 0

            class _CapturingClusterer(clusterer_cls):  # type: ignore[valid-type, misc]
                def _decide_neighborhood(self, **kwargs: Any) -> Any:
                    nonlocal decided_slots
                    decided_slots += 1
                    return super()._decide_neighborhood(**kwargs)

                def recluster_entities(
                    self, **kwargs: Any
                ) -> tuple[NeighborhoodReport, ...]:
                    out = super().recluster_entities(**kwargs)
                    captured_reports.extend(out)
                    return out

            clusterer = _CapturingClusterer(
                engine=engine,
                entity_index=PostgresP1Index(
                    engine=engine, embedding_model=embedding_model
                ),
                profile_refresher=refresher,
                config=ClusterConfig(
                    auto_merge_enabled=auto_merge_enabled, distance_cut=distance_cut
                ),
            )
            converging = ConvergingProfileRefresher(
                refresher=refresher, clusterer=clusterer
            )

            with engine.connect() as conn:
                initial_merge_count = int(
                    conn.execute(
                        text(
                            "SELECT count(*) FROM merge_events WHERE deployment_id = :d"
                        ),
                        {"d": deployment_id},
                    ).scalar_one()
                )
            query_count = 0
            counting_enabled = True

            def _count_query(*_args: Any) -> None:
                nonlocal query_count
                if counting_enabled:
                    query_count += 1

            event.listen(engine, "before_cursor_execute", _count_query)
            elapsed = 0.0
            try:
                if not auto_merge_enabled:
                    t_ref_start = monotonic()
                    results = refresher.refresh_many(
                        deployment_id=deployment_id, entity_ids=entity_ids
                    )
                    elapsed += monotonic() - t_ref_start

                    nominated_ids = tuple(
                        r.entity_id for r in results if r.has_evidence
                    )
                    counting_enabled = False
                    deferral_target = _pick_deferral_target(
                        engine=engine,
                        deployment_id=deployment_id,
                        entity_ids=nominated_ids,
                    )
                    if deferral_target is not None:
                        with engine.begin() as holder:
                            holder.execute(
                                text(
                                    "SELECT pg_advisory_xact_lock("
                                    "hashtextextended(:key, 0))"
                                ),
                                {"key": f"{deployment_id}:obs:{deferral_target}"},
                            )
                            counting_enabled = True
                            t_rec_start = monotonic()
                            clusterer.recluster_entities(
                                deployment_id=deployment_id, entity_ids=nominated_ids
                            )
                            elapsed += monotonic() - t_rec_start
                            counting_enabled = False
                    else:
                        counting_enabled = True
                        t_rec_start = monotonic()
                        clusterer.recluster_entities(
                            deployment_id=deployment_id, entity_ids=nominated_ids
                        )
                        elapsed += monotonic() - t_rec_start
                else:
                    started = monotonic()
                    converging.refresh_many(
                        deployment_id=deployment_id, entity_ids=entity_ids
                    )
                    elapsed = monotonic() - started
            finally:
                event.remove(engine, "before_cursor_execute", _count_query)

            snapshot = _snapshot_store(engine=engine, deployment_id=deployment_id)
            normalized_reports = _normalize_reports(
                engine=engine,
                deployment_id=deployment_id,
                reports=tuple(captured_reports),
            )
            merges_or_splits = len(snapshot["merge_events"]) - initial_merge_count
            queued_reviews = sum(r.queued_for_review for r in captured_reports)
            multi_member_reports = sum(1 for r in captured_reports if r.members >= 2)
            obs_deferrals = multi_member_reports - decided_slots
            return _RunSummary(
                label=tag,
                auto_merge_enabled=auto_merge_enabled,
                elapsed_s=elapsed,
                sql_queries=query_count,
                embed_batches=len(provider.batches),
                reports=normalized_reports,
                merges_or_splits=merges_or_splits,
                queued_reviews=queued_reviews,
                obs_deferrals=obs_deferrals,
                snapshot=snapshot,
            )
        finally:
            engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-dsn",
        required=True,
        help="SQLAlchemy PostgreSQL DSN of the idle restored retained store.",
    )
    parser.add_argument(
        "--deployment-id",
        type=UUID,
        default=None,
        help="Deployment UUID to replay (defaults to the sole row in deployments).",
    )
    parser.add_argument(
        "--embedding-model",
        default=None,
        help="Embedding model name (defaults to recorded entities.embedding_model).",
    )
    parser.add_argument(
        "--clear-fraction",
        type=float,
        default=0.1,
        help="Deterministic fraction of entity profiles to clear before replay.",
    )
    parser.add_argument(
        "--distance-cut",
        type=float,
        default=0.35,
        help="HAC distance cut for both proposal and auto-merge replay runs.",
    )
    parser.add_argument(
        "--output-json",
        type=Path,
        default=None,
        help="Optional path to write the JSON comparison report.",
    )
    args = parser.parse_args()

    deployment_id, embedding_model, entity_ids, recorded_by_hash = (
        _extract_source_metadata(
            source_dsn=args.source_dsn,
            deployment_id=args.deployment_id,
            embedding_model=args.embedding_model,
        )
    )
    clear_ids = _select_clear_subset(
        entity_ids=entity_ids, fraction=args.clear_fraction
    )

    report: dict[str, Any] = {
        "deployment_id": str(deployment_id),
        "embedding_model": embedding_model,
        "entity_count": len(entity_ids),
        "cleared_count": len(clear_ids),
        "recorded_vector_hashes": len(recorded_by_hash),
        "modes": {},
    }
    failures: list[str] = []

    for auto_merge in (False, True):
        mode_key = "auto_merge_true" if auto_merge else "auto_merge_false"
        pre = _run_one(
            source_dsn=args.source_dsn,
            deployment_id=deployment_id,
            embedding_model=embedding_model,
            entity_ids=entity_ids,
            clear_ids=clear_ids,
            recorded_by_hash=recorded_by_hash,
            auto_merge_enabled=auto_merge,
            distance_cut=args.distance_cut,
            use_d164=False,
        )
        d164 = _run_one(
            source_dsn=args.source_dsn,
            deployment_id=deployment_id,
            embedding_model=embedding_model,
            entity_ids=entity_ids,
            clear_ids=clear_ids,
            recorded_by_hash=recorded_by_hash,
            auto_merge_enabled=auto_merge,
            distance_cut=args.distance_cut,
            use_d164=True,
        )
        diffs: list[str] = []
        if d164.reports != pre.reports:
            diffs.append(
                f"reports mismatch: pre={len(pre.reports)} d164={len(d164.reports)}"
            )
        for table in ("entities", "aliases", "merge_events", "review_queue"):
            if d164.snapshot[table] != pre.snapshot[table]:
                diffs.append(f"table {table} differs between pre-D164 and D164")
        if d164.embed_batches < 1:
            diffs.append("vacuous replay: embed_batches == 0")
        if not auto_merge:
            if d164.queued_reviews < 1:
                diffs.append("vacuous replay: queued_reviews == 0")
            if d164.obs_deferrals < 1:
                diffs.append("vacuous replay: obs_deferrals == 0")
            if d164.obs_deferrals != pre.obs_deferrals:
                diffs.append(
                    f"obs_deferrals mismatch: pre={pre.obs_deferrals}"
                    f" d164={d164.obs_deferrals}"
                )
        elif d164.merges_or_splits < 1:
            diffs.append("vacuous replay: merges_or_splits == 0")

        report["modes"][mode_key] = {
            "pre_d164": {
                "elapsed_s": round(pre.elapsed_s, 3),
                "sql_queries": pre.sql_queries,
                "embed_batches": pre.embed_batches,
                "merges_or_splits": pre.merges_or_splits,
                "queued_reviews": pre.queued_reviews,
                "obs_deferrals": pre.obs_deferrals,
            },
            "d164": {
                "elapsed_s": round(d164.elapsed_s, 3),
                "sql_queries": d164.sql_queries,
                "embed_batches": d164.embed_batches,
                "merges_or_splits": d164.merges_or_splits,
                "queued_reviews": d164.queued_reviews,
                "obs_deferrals": d164.obs_deferrals,
            },
            "diffs": diffs,
        }
        failures.extend(f"{mode_key}: {item}" for item in diffs)

    encoded = json.dumps(report, indent=2, sort_keys=True)
    print(encoded)
    if args.output_json is not None:
        args.output_json.write_text(encoded + "\n", encoding="utf-8")
    if failures:
        raise SystemExit(
            "D164 retained-store replay FAILED:\n- " + "\n- ".join(failures)
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
