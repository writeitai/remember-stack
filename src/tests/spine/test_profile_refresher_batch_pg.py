"""PostgreSQL proofs for D164 batched profile refresh (moved from the D164 suite).

The batched refresher survives D166 unchanged; these tests keep its exact
equivalence with the single-entity prepare/commit path, and its commit,
fail-closed and contention behaviour, covered.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from datetime import UTC
from decimal import Decimal
import hashlib
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL
from uuid import UUID
from uuid import uuid4
from uuid import uuid5

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.core.embedding_input_policy import embedding_text_hash
from rememberstack.core.entity_profile_input import entity_profile_embedding_input
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import EmbeddingRequest
from rememberstack.model import EmbeddingResponse
from rememberstack.model import ProviderCallUsage
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.ports.p1_index import ENTITY_INPUT_POLICY
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS
from rememberstack.ports.profile_refresher import ProfileRefreshContendedError
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import EntityProfileRefresher
from rememberstack.spine import profile_refresher as refresher_module
from rememberstack.spine.profile_refresher import _PreparedProfile
from rememberstack.spine.profile_refresher import _vector_literal
from rememberstack.spine.profile_refresher import PROFILE_EMBED_BATCH_SIZE
from rememberstack.spine.profile_refresher import PROFILE_REFRESH_MAX_ATTEMPTS
from rememberstack.spine.profile_refresher import profile_refresh_targets
from rememberstack.spine.profile_refresher import ProfileRefreshResult
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("d164b000-0000-0000-0000-000000000001")
_EMBED_MODEL = "d164-test-embed"


def _unit_vector(
    *, key: str, basis: tuple[float, ...] | None = None
) -> tuple[float, ...]:
    """Build one deterministic unit-length P1 vector."""
    if basis is not None:
        raw = list(basis) + [0.0] * (P1_VECTOR_DIMENSIONS - len(basis))
    else:
        digest = hashlib.sha256(key.encode("utf-8")).digest()
        raw = [0.0] * P1_VECTOR_DIMENSIONS
        for idx in range(16):
            raw[idx] = ((digest[idx] / 255.0) * 2.0) - 1.0
    norm = sum(v * v for v in raw) ** 0.5
    if norm == 0.0:
        raw[0] = 1.0
        norm = 1.0
    return tuple(v / norm for v in raw)


class _RecordingHashProvider(FakeModelProvider):
    """Deterministic embedder keyed strictly by text hash, recording every request."""

    def __init__(
        self,
        *,
        overrides_by_hash: dict[str, tuple[float, ...]] | None = None,
        overrides_by_substring: dict[str, tuple[float, ...]] | None = None,
        on_embed: Any = None,
    ) -> None:
        super().__init__()
        self._overrides_by_hash = dict(overrides_by_hash or {})
        self._overrides_by_substring = dict(overrides_by_substring or {})
        self._on_embed = on_embed
        self.requests: list[EmbeddingRequest] = []

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        self.requests.append(request)
        if self._on_embed is not None:
            self._on_embed(len(self.requests), request)
        vectors: list[tuple[float, ...]] = []
        for item in request.texts:
            digest = embedding_text_hash(item)
            if digest in self._overrides_by_hash:
                vectors.append(self._overrides_by_hash[digest])
                continue
            matched: tuple[float, ...] | None = None
            for needle, vector in self._overrides_by_substring.items():
                if needle in item:
                    matched = vector
                    break
            vectors.append(matched if matched is not None else _unit_vector(key=digest))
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


class _CostLedgerMeter:
    """Record profile embed calls into both an in-memory list and real cost_ledger."""

    def __init__(
        self,
        *,
        engine: Engine,
        deployment_id: UUID,
        processing_id: UUID,
        attempt: int = 1,
    ) -> None:
        self._engine = engine
        self._deployment_id = deployment_id
        self._processing_id = processing_id
        self._attempt = attempt
        self.call_keys: list[str] = []

    def record(
        self,
        *,
        call_key: str,
        tier: str | None,
        usage: ProviderCallUsage,
        outcome: str = "ok",
    ) -> None:
        self.call_keys.append(call_key)
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO cost_ledger (cost_id, deployment_id, processing_id,"
                    " stage, lane, target_kind, target_id, component_version, attempt,"
                    " call_key, model_name, tier, tokens_in, tokens_out, cost_usd,"
                    " latency_ms, outcome, occurred_at) VALUES"
                    " (:cost_id, :deployment_id, :processing_id, 'refresh_profile',"
                    " NULL, 'entity', :deployment_id, 'd164-test', :attempt,"
                    " :call_key, :model_name, :tier, :tokens_in, :tokens_out,"
                    " :cost_usd, :latency_ms, CAST(:outcome AS surface_cost_outcome),"
                    " clock_timestamp())"
                ),
                {
                    "cost_id": uuid4(),
                    "deployment_id": self._deployment_id,
                    "processing_id": self._processing_id,
                    "attempt": self._attempt,
                    "call_key": call_key,
                    "model_name": usage.model_name,
                    "tier": tier,
                    "tokens_in": usage.tokens_in,
                    "tokens_out": usage.tokens_out,
                    "cost_usd": usage.cost_usd,
                    "latency_ms": usage.latency_ms,
                    "outcome": outcome,
                },
            )


class _SingleEntityRefresher(EntityProfileRefresher):
    """The single-entity prepare/commit loop, batched only at the provider.

    Each target is prepared and committed in its own transaction through the
    refresher's single-entity path; only the embedding requests are grouped
    exactly as D164 groups them. D164's ``refresh_many`` must equal this in
    embedding texts, batch composition, call keys, results and stored rows.
    """

    def refresh_many(
        self,
        *,
        deployment_id: UUID,
        entity_ids: tuple[UUID, ...],
        meter: CostMeterPort | None = None,
        call_key: str = "refresh_profile",
    ) -> tuple[ProfileRefreshResult, ...]:
        with self._engine.connect() as connection:
            targets = profile_refresh_targets(
                connection=connection,
                deployment_id=deployment_id,
                entity_ids=entity_ids,
            )
        completed: dict[UUID, ProfileRefreshResult] = {}
        pending = targets
        for attempt in range(1, PROFILE_REFRESH_MAX_ATTEMPTS + 1):
            prepared: list[tuple[UUID, _PreparedProfile]] = []
            for entity_id in pending:
                candidate = self._prepare(
                    deployment_id=deployment_id, entity_id=entity_id
                )
                if isinstance(candidate, ProfileRefreshResult):
                    completed[entity_id] = candidate
                else:
                    prepared.append((entity_id, candidate))
            retry: list[UUID] = []
            for start in range(0, len(prepared), PROFILE_EMBED_BATCH_SIZE):
                batch = prepared[start : start + PROFILE_EMBED_BATCH_SIZE]
                response = self._model_provider.embed(
                    request=EmbeddingRequest(
                        model=self._embedding_model,
                        texts=tuple(item.profile_input for _, item in batch),
                        dimensions=P1_VECTOR_DIMENSIONS,
                    )
                )
                if meter is not None:
                    meter.record(
                        call_key=f"{call_key}:batch:{batch[0][0]}:optimistic:{attempt}",
                        tier="profile_embed",
                        usage=response.usage,
                    )
                for (entity_id, candidate), vector in zip(
                    batch, response.vectors, strict=True
                ):
                    result = self._commit_if_current(
                        deployment_id=deployment_id,
                        entity_id=entity_id,
                        prepared=candidate,
                        vector_literal=_vector_literal(vector),
                    )
                    if result is None:
                        retry.append(entity_id)
                    else:
                        completed[entity_id] = result
            if not retry:
                return tuple(completed[entity_id] for entity_id in targets)
            pending = tuple(retry)
        raise ProfileRefreshContendedError("oracle refresh did not settle")


def _snapshot_profiles(engine: Engine) -> dict[str, object]:
    """Every stored profile column and the identity checks the commits queued."""
    with engine.connect() as connection:
        entities = [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT entity_id, status::text AS status, merged_into,"
                    " profile_summary, embedding::text AS embedding,"
                    " embedding_model, embedding_input_policy_version,"
                    " embedding_text_hash FROM entities WHERE deployment_id = :d"
                    " ORDER BY entity_id"
                ),
                {"d": _DEPLOYMENT_ID},
            ).mappings()
        ]
        requested = sorted(
            str(entity_id)
            for entity_id in connection.execute(
                text(
                    "SELECT entity_id FROM identity_check_requests"
                    " WHERE deployment_id = :d"
                ),
                {"d": _DEPLOYMENT_ID},
            ).scalars()
        )
    return {"entities": entities, "identity_check_requests": requested}


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Migrate a disposable PostgreSQL 18 database to head and expose its engine."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip(
            "REMEMBERSTACK_DATABASE_URL is required for D164 convergence proofs"
        )
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()


def _reset_deployment(engine: Engine) -> None:
    """Truncate and bootstrap a clean deployment for one test."""
    with engine.begin() as connection:
        for table in (
            "cost_ledger",
            "processing_state",
            "merge_events",
            "review_queue",
            "resolution_exclusions",
            "resolution_decisions",
            "mentions",
            "aliases",
            "relations",
            "observations",
        ):
            connection.execute(text(f"TRUNCATE TABLE {table} CASCADE"))
        connection.execute(text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="d164-convergence-test",
            name="D164 convergence proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


def _seed_processing_row(engine: Engine) -> UUID:
    """Insert one processing_state row for real cost_ledger FK tests."""
    processing_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO processing_state (processing_id, deployment_id,"
                " target_kind, target_id, stage, lane, component_version,"
                " content_hash, status, payload) VALUES (:pid, :dep, 'entity',"
                " :dep, 'refresh_profile', NULL, 'd164-test', 'd164-hash',"
                " 'pending', '{}'::jsonb)"
            ),
            {"pid": processing_id, "dep": _DEPLOYMENT_ID},
        )
    return processing_id


def _deterministic_uuid(label: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"d164-fixture:{label}")


def _seed_refresher_equivalence_fixture(engine: Engine) -> tuple[UUID, ...]:
    """Seed 135 entities with mixed states: stale, current, empty, retired, merged, dated."""
    _reset_deployment(engine)
    entity_ids: list[UUID] = []
    with engine.begin() as connection:
        for i in range(135):
            eid = _deterministic_uuid(f"ref-eq-{i:04d}")
            entity_ids.append(eid)
            status = "retired" if i == 134 else "active"
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id,"
                    " canonical_name, normalized_name, status)"
                    " VALUES (:e, :d, :n, :l, :s)"
                ),
                {
                    "e": eid,
                    "d": _DEPLOYMENT_ID,
                    "n": f"Entity {i:03d}",
                    "l": f"entity {i:03d}",
                    "s": status,
                },
            )
        # Merge entity 10 into entity 9: the survivor renders the member's facts,
        # the member keeps no profile (D166 §13).
        connection.execute(
            text(
                "UPDATE entities SET status = 'merged', merged_into = :survivor"
                " WHERE entity_id = :member"
            ),
            {"survivor": entity_ids[9], "member": entity_ids[10]},
        )
        # Seed observations for 0..130 (leaving 131..133 empty and 134 retired).
        for i in range(131):
            valid_from = datetime(2023, 1, 1, tzinfo=UTC) if i % 7 == 0 else None
            valid_until = datetime(2024, 6, 1, tzinfo=UTC) if i % 7 == 0 else None
            precision = "day" if i % 7 == 0 else "unknown"
            window_claim_ids = (
                [_deterministic_uuid(f"ref-obs-claim-{i:04d}")] if i % 7 == 0 else []
            )
            connection.execute(
                text(
                    "INSERT INTO observations (observation_id, deployment_id,"
                    " subject_entity_id, statement, evidence_count,"
                    " valid_from, valid_until, valid_precision, window_claim_ids,"
                    " normalizer_version)"
                    " VALUES (:oid, :d, :e, :st, :ec, :vf, :vu, :vp,"
                    " CAST(:wc AS uuid[]), 'd164-eq')"
                ),
                {
                    "oid": _deterministic_uuid(f"ref-obs-{i:04d}"),
                    "d": _DEPLOYMENT_ID,
                    "e": entity_ids[i],
                    "st": f"Entity {i:03d} has property {i}",
                    "ec": (i % 5) + 1,
                    "vf": valid_from,
                    "vu": valid_until,
                    "vp": precision,
                    "wc": window_claim_ids,
                },
            )
        # Relation from merged member 10 to entity 11 (rendered under the survivor).
        connection.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id,"
                " evidence_count, normalizer_version)"
                " VALUES (:rid, :d, :s, 'works_for', :o, 3, 'd164-eq')"
            ),
            {
                "rid": _deterministic_uuid("ref-rel-10-11"),
                "d": _DEPLOYMENT_ID,
                "s": entity_ids[10],
                "o": entity_ids[11],
            },
        )
        # Give entity 131 (empty) and entity 134 (retired) stale non-null caches to clear.
        for idx in (131, 134):
            connection.execute(
                text(
                    "UPDATE entities SET profile_summary = 'stale cache',"
                    " embedding = CAST(:vec AS vector), embedding_model = :model,"
                    " embedding_input_policy_version = :policy,"
                    " embedding_text_hash = 'stale-hash'"
                    " WHERE entity_id = :e"
                ),
                {
                    "e": entity_ids[idx],
                    "vec": _vector_literal(_unit_vector(key=f"stale-{idx}")),
                    "model": _EMBED_MODEL,
                    "policy": ENTITY_INPUT_POLICY,
                },
            )
    # Pre-populate entity 0..5 as already-current.
    EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=engine,
        model_provider=_RecordingHashProvider(),
        embedding_model=_EMBED_MODEL,
    ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=tuple(entity_ids[:6]))
    return tuple(entity_ids)


def test_profile_refresher_batched_equivalence_and_call_keys(
    database_engine: Engine,
) -> None:
    """D164 ``refresh_many`` equals the single-entity path exactly: embedding
    texts, batch composition, call keys, results and stored rows, including a
    target that drifts during the first embedding and is retried."""

    def run(refresher_type: type[EntityProfileRefresher]) -> dict[str, Any]:
        entity_ids = _seed_refresher_equivalence_fixture(database_engine)
        pid = _seed_processing_row(database_engine)
        meter = _CostLedgerMeter(
            engine=database_engine, deployment_id=_DEPLOYMENT_ID, processing_id=pid
        )
        mutated = False
        drift_target = sorted(entity_ids, key=str)[20]

        def _on_embed(call_no: int, request: EmbeddingRequest) -> None:
            nonlocal mutated
            del request
            if call_no == 1 and not mutated:
                mutated = True
                with database_engine.begin() as conn:
                    conn.execute(
                        text(
                            "INSERT INTO observations (observation_id, deployment_id,"
                            " subject_entity_id, statement, evidence_count,"
                            " normalizer_version) VALUES (:oid, :d, :e,"
                            " 'Concurrent drift fact', 99, 'd164-eq')"
                        ),
                        {
                            "oid": _deterministic_uuid("ref-drift-obs"),
                            "d": _DEPLOYMENT_ID,
                            "e": drift_target,
                        },
                    )

        provider = _RecordingHashProvider(on_embed=_on_embed)
        results = refresher_type(
            engine=database_engine,
            model_provider=provider,
            embedding_model=_EMBED_MODEL,
            identity_interval_s=60.0,
        ).refresh_many(
            deployment_id=_DEPLOYMENT_ID,
            entity_ids=entity_ids,
            meter=meter,
            call_key="refresh_eq",
        )
        return {
            "entity_ids": entity_ids,
            "drift_target": drift_target,
            "results": results,
            "batches": [request.texts for request in provider.requests],
            "call_keys": list(meter.call_keys),
            "state": _snapshot_profiles(database_engine),
        }

    oracle = run(_SingleEntityRefresher)
    batched = run(EntityProfileRefresher)
    assert len(batched["batches"]) >= 3  # 2 batches on attempt 1 + 1 retry batch
    assert batched["batches"] == oracle["batches"]
    assert batched["call_keys"] == oracle["call_keys"]
    assert len(set(batched["call_keys"])) == len(batched["call_keys"])
    assert batched["results"] == oracle["results"]
    assert batched["state"] == oracle["state"]
    by_id = {result.entity_id: result for result in batched["results"]}
    entity_ids = batched["entity_ids"]
    assert set(entity_ids) <= set(by_id)
    assert by_id[batched["drift_target"]].updated is True
    assert by_id[entity_ids[0]].updated is False  # pre-populated, already current
    assert by_id[entity_ids[131]].has_evidence is False  # empty: cleared
    assert by_id[entity_ids[134]].has_evidence is False  # retired: cleared
    # D166 §13: the merged member keeps no profile and is never embedded
    assert by_id[entity_ids[10]].has_evidence is False
    member = next(
        row
        for row in batched["state"]["entities"]
        if row["entity_id"] == entity_ids[10]
    )
    assert member["status"] == "merged"
    assert member["profile_summary"] is None
    assert member["embedding_text_hash"] is None


def test_profile_refresher_commit_skips_already_current_and_guards_returning_mismatch(
    database_engine: Engine,
) -> None:
    """Commit skips concurrently-populated current rows and raises on RETURNING mismatch."""
    _reset_deployment(database_engine)
    e1 = _deterministic_uuid("commit-edge-1")
    e2 = _deterministic_uuid("commit-edge-2")
    with database_engine.begin() as conn:
        for eid, name, stmt in (
            (e1, "Alpha", "Alpha works in Prague"),
            (e2, "Beta", "Beta works in Vienna"),
        ):
            conn.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id,"
                    " canonical_name, normalized_name) VALUES (:e, :d, :n, :l)"
                ),
                {"e": eid, "d": _DEPLOYMENT_ID, "n": name, "l": name.lower()},
            )
            conn.execute(
                text(
                    "INSERT INTO observations (observation_id, deployment_id,"
                    " subject_entity_id, statement, evidence_count,"
                    " normalizer_version) VALUES (:o, :d, :e, :st, 1, 'd164')"
                ),
                {"o": uuid4(), "d": _DEPLOYMENT_ID, "e": eid, "st": stmt},
            )

    # (a) Populate e1 concurrently during the embed call with its exact current profile.
    e1_input = entity_profile_embedding_input(
        canonical_name="Alpha",
        profile_summary="Alpha works in Prague",
        salient_facts=("Alpha works in Prague",),
    )
    e1_hash = embedding_text_hash(e1_input)
    concurrent_vec = _unit_vector(key="concurrent-e1-vector")

    def _populate_e1(call_no: int, request: EmbeddingRequest) -> None:
        del call_no, request
        with database_engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE entities SET profile_summary = 'Alpha works in Prague',"
                    " embedding = CAST(:vec AS vector), embedding_model = :model,"
                    " embedding_input_policy_version = :policy,"
                    " embedding_text_hash = :h WHERE entity_id = :e"
                ),
                {
                    "vec": _vector_literal(concurrent_vec),
                    "model": _EMBED_MODEL,
                    "policy": ENTITY_INPUT_POLICY,
                    "h": e1_hash,
                    "e": e1,
                },
            )

    results = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=_RecordingHashProvider(on_embed=_populate_e1),
        embedding_model=_EMBED_MODEL,
    ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=(e1, e2))
    by_id = {r.entity_id: r for r in results}
    assert by_id[e1].updated is False
    assert by_id[e1].has_evidence is True
    assert by_id[e1].input_hash == e1_hash
    assert by_id[e2].updated is True
    assert by_id[e2].has_evidence is True

    # (b) RETURNING mismatch via a PostgreSQL BEFORE UPDATE trigger suppressing e2.
    with database_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE entities SET profile_summary = NULL, embedding = NULL,"
                " embedding_model = NULL, embedding_input_policy_version = NULL,"
                " embedding_text_hash = NULL WHERE deployment_id = :d"
            ),
            {"d": _DEPLOYMENT_ID},
        )
        conn.execute(
            text(
                f"""
                CREATE OR REPLACE FUNCTION d164_drop_e2_update() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN
                  IF NEW.entity_id = '{e2}'::uuid AND NEW.embedding IS NOT NULL THEN
                    RETURN NULL;
                  END IF;
                  RETURN NEW;
                END;
                $$;
                CREATE TRIGGER tr_d164_drop_e2
                  BEFORE UPDATE ON entities
                  FOR EACH ROW EXECUTE FUNCTION d164_drop_e2_update();
                """
            )
        )
    try:
        with pytest.raises(RuntimeError, match="batch update mismatch"):
            EntityProfileRefresher(
                identity_interval_s=60.0,
                engine=database_engine,
                model_provider=_RecordingHashProvider(),
                embedding_model=_EMBED_MODEL,
            ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=(e1, e2))
    finally:
        with database_engine.begin() as conn:
            conn.execute(text("DROP TRIGGER IF EXISTS tr_d164_drop_e2 ON entities"))
            conn.execute(text("DROP FUNCTION IF EXISTS d164_drop_e2_update()"))


def _seed_stale_entities(engine: Engine, *, count: int) -> tuple[UUID, ...]:
    """Seed `count` entities that all hold stale non-null profiles and current facts."""
    _reset_deployment(engine)
    ids = tuple(
        sorted((_deterministic_uuid(f"stale-{i:04d}") for i in range(count)), key=str)
    )
    stale_vec = _vector_literal(_unit_vector(key="stale-seed"))
    with engine.begin() as conn:
        for i, eid in enumerate(ids):
            conn.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id,"
                    " canonical_name, normalized_name, profile_summary,"
                    " embedding, embedding_model, embedding_input_policy_version,"
                    " embedding_text_hash)"
                    " VALUES (:e, :d, :n, :l, 'OLD STALE SUMMARY',"
                    " CAST(:vec AS vector), :model, :policy, 'old-stale-hash')"
                ),
                {
                    "e": eid,
                    "d": _DEPLOYMENT_ID,
                    "n": f"Stale {i:04d}",
                    "l": f"stale {i:04d}",
                    "vec": stale_vec,
                    "model": _EMBED_MODEL,
                    "policy": ENTITY_INPUT_POLICY,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO observations (observation_id, deployment_id,"
                    " subject_entity_id, statement, evidence_count,"
                    " normalizer_version) VALUES (:o, :d, :e, :st, 1, 'd164')"
                ),
                {
                    "o": _deterministic_uuid(f"stale-obs-{i:04d}"),
                    "d": _DEPLOYMENT_ID,
                    "e": eid,
                    "st": f"Stale {i:04d} fresh observation",
                },
            )
    return ids


def test_profile_refresher_fail_closed_mid_embed_failure(
    database_engine: Engine,
) -> None:
    """Fail on embed batch 2 of 4: batches 0-1 stay committed, 2-3 cleared, retry skips 0-1."""
    ids = _seed_stale_entities(database_engine, count=200)

    def _fail_batch_3(call_no: int, request: EmbeddingRequest) -> None:
        del request
        if call_no == 3:
            raise RuntimeError("simulated embedder outage on batch 2 of 4")

    with pytest.raises(RuntimeError, match="simulated embedder outage"):
        EntityProfileRefresher(
            identity_interval_s=60.0,
            engine=database_engine,
            model_provider=_RecordingHashProvider(on_embed=_fail_batch_3),
            embedding_model=_EMBED_MODEL,
        ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=ids)

    batch_0_1 = set(ids[: 2 * PROFILE_EMBED_BATCH_SIZE])
    batch_2_3 = set(ids[2 * PROFILE_EMBED_BATCH_SIZE :])
    with database_engine.connect() as conn:
        rows = {
            UUID(str(eid)): (summary, has_emb, model, policy, h)
            for eid, summary, has_emb, model, policy, h in conn.execute(
                text(
                    "SELECT entity_id, profile_summary, embedding IS NOT NULL,"
                    " embedding_model, embedding_input_policy_version,"
                    " embedding_text_hash FROM entities WHERE deployment_id = :d"
                ),
                {"d": _DEPLOYMENT_ID},
            )
        }
    for eid in batch_0_1:
        assert rows[eid][1] is True and rows[eid][0] != "OLD STALE SUMMARY"
    for eid in batch_2_3:
        assert rows[eid] == (None, False, None, None, None)

    retry_provider = _RecordingHashProvider()
    retry_results = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=retry_provider,
        embedding_model=_EMBED_MODEL,
    ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=ids)
    # Zero embedding calls for batches 0-1; only batches 2-3 embedded!
    assert sum(len(req.texts) for req in retry_provider.requests) == len(batch_2_3)
    assert [len(req.texts) for req in retry_provider.requests] == [64, 8]
    by_id = {r.entity_id: r for r in retry_results}
    assert all(not by_id[eid].updated for eid in batch_0_1)
    assert all(by_id[eid].updated for eid in batch_2_3)


def test_profile_refresher_fail_closed_optimistic_exhaustion(
    database_engine: Engine,
) -> None:
    """Repeated concurrent mutations exhaust retries with every stale target cleared NULL."""
    ids = _seed_stale_entities(database_engine, count=70)
    counter = 0

    def _mutate_every_call(call_no: int, request: EmbeddingRequest) -> None:
        nonlocal counter
        del call_no, request
        counter += 1
        with database_engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE observations SET statement = statement || ' v' || :n,"
                    " updated_at = now() WHERE deployment_id = :d"
                ),
                {"n": counter, "d": _DEPLOYMENT_ID},
            )

    with pytest.raises(ProfileRefreshContendedError):
        EntityProfileRefresher(
            identity_interval_s=60.0,
            engine=database_engine,
            model_provider=_RecordingHashProvider(on_embed=_mutate_every_call),
            embedding_model=_EMBED_MODEL,
        ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=ids)

    assert counter >= PROFILE_REFRESH_MAX_ATTEMPTS
    with database_engine.connect() as conn:
        non_null = conn.execute(
            text(
                "SELECT count(*) FROM entities WHERE deployment_id = :d"
                " AND num_nonnulls(profile_summary, embedding, embedding_model,"
                "   embedding_input_policy_version, embedding_text_hash) > 0"
            ),
            {"d": _DEPLOYMENT_ID},
        ).scalar_one()
    assert non_null == 0


def test_profile_refresher_prepare_lock_timeout_continues_remaining_chunks(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lock timeout on chunk 1 of 3 still clears chunks 0 and 2, zero embed calls, raises Contended."""
    ids = _seed_stale_entities(database_engine, count=140)
    chunk_0 = set(ids[:PROFILE_EMBED_BATCH_SIZE])
    chunk_1 = set(ids[PROFILE_EMBED_BATCH_SIZE : 2 * PROFILE_EMBED_BATCH_SIZE])
    chunk_2 = set(ids[2 * PROFILE_EMBED_BATCH_SIZE :])
    locked_entity = ids[PROFILE_EMBED_BATCH_SIZE + 5]

    monkeypatch.setattr(
        refresher_module,
        "_SET_PROFILE_TIMEOUTS",
        text(
            "SELECT set_config('statement_timeout', '150ms', true),"
            " set_config('idle_in_transaction_session_timeout', '15s', true)"
        ),
    )
    provider = _RecordingHashProvider()

    with database_engine.begin() as holder:
        holder.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"{_DEPLOYMENT_ID}:obs:{locked_entity}"},
        )
        with pytest.raises(ProfileRefreshContendedError):
            EntityProfileRefresher(
                identity_interval_s=60.0,
                engine=database_engine,
                model_provider=provider,
                embedding_model=_EMBED_MODEL,
            ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=ids)

    assert provider.requests == []
    with database_engine.connect() as conn:
        cleared = {
            UUID(str(eid))
            for eid in conn.execute(
                text(
                    "SELECT entity_id FROM entities WHERE deployment_id = :d"
                    " AND profile_summary IS NULL AND embedding IS NULL"
                ),
                {"d": _DEPLOYMENT_ID},
            ).scalars()
        }
    assert chunk_0 <= cleared
    assert chunk_2 <= cleared
    assert chunk_1.isdisjoint(cleared)


# ---------------------------------------------------------------------------
# Measured shape (ported from the D164 suite on origin/main): plans and budget
# ---------------------------------------------------------------------------


def _collect_plan_nodes(
    plan: dict[str, Any],
) -> list[tuple[str, str | None, str | None]]:
    """Flatten every (Node Type, Relation Name, Index Name) in an EXPLAIN JSON tree."""
    nodes: list[tuple[str, str | None, str | None]] = [
        (
            str(plan.get("Node Type", "")),
            str(plan["Relation Name"]) if "Relation Name" in plan else None,
            str(plan["Index Name"]) if "Index Name" in plan else None,
        )
    ]
    for child in plan.get("Plans", ()):
        nodes.extend(_collect_plan_nodes(child))
    return nodes


def _build_measured_shape_corpus(engine: Engine) -> tuple[UUID, ...]:
    """1,364 active entities, 1,133 of them with evidence (the D164 measured shape).

    Each entity with evidence has one observation and one relation to the
    next such entity, as in the D164 suite; the spelling clusters that suite
    also built only mattered to the removed neighbourhood clustering.
    """
    _reset_deployment(engine)
    total_entities = 1364
    profiled_entities = 1133
    entity_ids = [
        _deterministic_uuid(f"scale-ent-{i:04d}") for i in range(total_entities)
    ]
    profiled = entity_ids[:profiled_entities]
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                " normalized_name) VALUES (:entity_id, :deployment_id, :name, :name)"
            ),
            [
                {
                    "entity_id": entity_id,
                    "deployment_id": _DEPLOYMENT_ID,
                    "name": f"entity {index:04d}",
                }
                for index, entity_id in enumerate(entity_ids)
            ],
        )
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:observation_id, :deployment_id, :subject, :statement,"
                " :evidence, 'd164-scale')"
            ),
            [
                {
                    "observation_id": _deterministic_uuid(f"scale-obs-{index:04d}"),
                    "deployment_id": _DEPLOYMENT_ID,
                    "subject": entity_id,
                    "statement": f"Entity {index:04d} operates in sector {index % 19}",
                    "evidence": (index % 5) + 1,
                }
                for index, entity_id in enumerate(profiled)
            ],
        )
        connection.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id, evidence_count,"
                " normalizer_version) VALUES (:relation_id, :deployment_id,"
                " :subject, 'works_for', :object, :evidence, 'd164-scale')"
            ),
            [
                {
                    "relation_id": _deterministic_uuid(f"scale-rel-{index:04d}"),
                    "deployment_id": _DEPLOYMENT_ID,
                    "subject": entity_id,
                    "object": profiled[(index + 1) % profiled_entities],
                    "evidence": (index % 4) + 1,
                }
                for index, entity_id in enumerate(profiled)
            ],
        )
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql("ANALYZE entities, observations, relations")
    return tuple(entity_ids)


def test_measured_shape_salient_plan_and_refresh_budget(
    database_engine: Engine,
) -> None:
    """D164 measured shape: ``_SELECT_SALIENT_FACTS`` plans through all three
    ``*_v2`` salience indexes; refreshing 1,364 entities (1,133 with evidence)
    embeds in at most 18 batches and issues at most 2,500 statements, and an
    unchanged second pass embeds nothing within the same statement budget."""
    import json

    from sqlalchemy import event

    from rememberstack.spine.profile_refresher import _SELECT_SALIENT_FACTS

    entity_ids = _build_measured_shape_corpus(database_engine)
    with database_engine.begin() as connection:
        raw = connection.execute(
            text("EXPLAIN (ANALYZE, FORMAT JSON) " + str(_SELECT_SALIENT_FACTS)),
            {
                "deployment_id": _DEPLOYMENT_ID,
                "entity_ids": list(entity_ids[:64]),
                "limit": 16,
            },
        ).scalar_one()
    plan = json.loads(raw) if isinstance(raw, str) else raw
    nodes = _collect_plan_nodes(plan[0]["Plan"])
    indexes = {index for _, _, index in nodes if index is not None}
    assert "ix_observations_profile_salience_v2" in indexes, nodes
    assert "ix_relations_profile_subject_salience_v2" in indexes, nodes
    assert "ix_relations_profile_object_salience_v2" in indexes, nodes

    statements = 0

    def count(*args: Any) -> None:
        nonlocal statements
        del args
        statements += 1

    provider = _RecordingHashProvider()
    refresher = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=provider,
        embedding_model=_EMBED_MODEL,
    )
    event.listen(database_engine, "before_cursor_execute", count)
    try:
        refresher.refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=entity_ids)
        changed_statements = statements
        assert len(provider.requests) <= 18  # ceil(1,133 / 64) == 18
        assert changed_statements <= 2500
        provider.requests.clear()
        statements = 0
        refresher.refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=entity_ids)
        assert provider.requests == []
        assert statements <= 2500
    finally:
        event.remove(database_engine, "before_cursor_execute", count)
