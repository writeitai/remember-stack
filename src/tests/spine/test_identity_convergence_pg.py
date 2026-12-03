"""PostgreSQL proofs for D166 periodic identity convergence (design §15).

Every Jev answer comes from :class:`RecordingSystemOne`; no provider is ever
called. Names follow the LoCoMo style (Caroline, Melanie, Nate) or are
invented neutral examples.
"""

from __future__ import annotations

from collections.abc import Iterator
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from datetime import timedelta
from datetime import UTC
from decimal import Decimal
import hashlib
from pathlib import Path
import random
import threading
import time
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
from sqlalchemy import event
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.adapters.testing import identity_answer
from rememberstack.adapters.testing import NoopCostMeter
from rememberstack.adapters.testing import RecordingProfileRefresher
from rememberstack.adapters.testing import RecordingSystemOne
from rememberstack.adapters.testing.systemone import ScriptedAnswer
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import EmbeddingRequest
from rememberstack.model import EmbeddingResponse
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderCallUsage
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS
from rememberstack.ports.profile_refresher import ProfileRefreshContendedError
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import EntityProfileRefresher
from rememberstack.spine import ReviewQueue
from rememberstack.spine.identity_convergence import _BACK_OFF_REQUESTS
from rememberstack.spine.identity_convergence import _COMPLETE_REQUESTS
from rememberstack.spine.identity_convergence import _load_closure_aliases
from rememberstack.spine.identity_convergence import _load_roots
from rememberstack.spine.identity_convergence import _RunState
from rememberstack.spine.identity_convergence import _SET_NOMINATION_SETTINGS
from rememberstack.spine.identity_convergence import _VECTOR_NEIGHBOURS
from rememberstack.spine.identity_convergence import _Verdict
from rememberstack.spine.identity_convergence import canonical_pair
from rememberstack.spine.identity_convergence import enqueue_identity_slot_on
from rememberstack.spine.identity_convergence import IdentityConvergence
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_convergence import IdentityRunReport
from rememberstack.spine.identity_convergence import next_slot
from rememberstack.spine.identity_convergence import PairAnswer
from rememberstack.spine.identity_convergence import request_identity_checks_on
from rememberstack.spine.identity_merges import GATHER_NEIGHBORHOOD_MANY
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database
from tests.surfaces.lineage_seed import seed_live_document_lineage

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT = UUID("d1660000-0000-0000-0000-0000000000aa")
_EMBED_MODEL = "d166-test-embed"
_HOUR = 3600.0


# --- doubles ---------------------------------------------------------------


def _unit(*, key: str, basis: tuple[float, ...] | None = None) -> tuple[float, ...]:
    """A deterministic unit vector; ``basis`` pins the leading components."""
    if basis is not None:
        raw = list(basis) + [0.0] * (P1_VECTOR_DIMENSIONS - len(basis))
    else:
        digest = hashlib.sha256(key.encode("utf-8")).digest()
        raw = [0.0] * P1_VECTOR_DIMENSIONS
        for index in range(32):
            raw[8 + index] = (digest[index] / 255.0) * 2.0 - 1.0
    norm = sum(value * value for value in raw) ** 0.5
    return tuple(value / norm for value in raw)


class _VectorProvider(FakeModelProvider):
    """Embed a profile by the first configured name it contains."""

    def __init__(self, *, vectors: Mapping[str, tuple[float, ...]]) -> None:
        super().__init__()
        self._vectors = dict(vectors)
        self.fail_next = False
        self.failing = False
        self.embedded = 0

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        if self.fail_next or self.failing:
            self.fail_next = False
            raise ProviderCallError("simulated embedding outage")
        self.embedded += len(request.texts)
        out: list[tuple[float, ...]] = []
        for item in request.texts:
            first_line = item.split("\n", 1)[0]
            vector = next(
                (value for name, value in self._vectors.items() if name in first_line),
                None,
            )
            out.append(vector if vector is not None else _unit(key=first_line))
        return EmbeddingResponse(
            vectors=tuple(out),
            usage=ProviderCallUsage(
                model_name=request.model,
                tokens_in=1,
                tokens_out=0,
                cost_usd=Decimal(0),
                latency_ms=1,
            ),
        )


def _answer(choice: str, p: float) -> ScriptedAnswer:
    rest = (1.0 - p) / 2
    probabilities: dict[str, float] = {
        option: rest for option in ("same", "different", "insufficient")
    }
    probabilities[choice] = p
    return identity_answer(
        choice=choice,
        p_same=probabilities["same"],
        p_different=probabilities["different"],
        p_insufficient=probabilities["insufficient"],
    )


class _Script:
    """Answer by the two canonical names; default insufficient."""

    def __init__(self) -> None:
        self.verdicts: dict[frozenset[str], ScriptedAnswer] = {}
        self.ordered: dict[tuple[str, str], ScriptedAnswer] = {}
        self.side_effect: Any = None

    def set(self, left: str, right: str, answer: ScriptedAnswer) -> None:
        self.verdicts[frozenset((left, right))] = answer

    def __call__(self, state: Mapping[str, Any]) -> ScriptedAnswer:
        a = state["entity_a"]["names"][0]
        b = state["entity_b"]["names"][0]
        if self.side_effect is not None:
            self.side_effect(a, b)
        if (a, b) in self.ordered:
            return self.ordered[(a, b)]
        return self.verdicts.get(frozenset((a, b)), _answer("insufficient", 0.8))


# --- fixtures --------------------------------------------------------------


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Migrate a disposable PostgreSQL database to head."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for D166 proofs")
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def clean_deployment(database_engine: Engine) -> None:
    """A fresh deployment per proof."""
    with database_engine.begin() as connection:
        for table in (
            "identity_pair_verdicts",
            "identity_check_requests",
            "processing_state",
            "review_queue",
            "merge_events",
            "resolution_exclusions",
            "document_entity_bindings",
            "relations",
            "observations",
            "aliases",
            "resolution_decisions",
            "mentions",
        ):
            connection.execute(text(f"TRUNCATE TABLE {table} CASCADE"))
        connection.execute(text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT,
            slug="d166-identity",
            name="D166 identity proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


class _World:
    """Seed entities, publish profiles and run the job against one deployment."""

    def __init__(
        self,
        engine: Engine,
        *,
        vectors: Mapping[str, tuple[float, ...]] | None = None,
        **settings: Any,
    ) -> None:
        self.engine = engine
        self.provider = _VectorProvider(vectors=vectors or {})
        self.script = _Script()
        self.jev = RecordingSystemOne(script=self.script)
        self.settings = IdentityConvergenceSettings(
            **{"auto_merge_enabled": True, "interval_s": _HOUR, **settings}
        )
        self.ids: dict[str, UUID] = {}
        self._offset = 0
        self._source: tuple[UUID, UUID] | None = None

    def refresher(self) -> EntityProfileRefresher:
        return EntityProfileRefresher(
            engine=self.engine,
            model_provider=self.provider,
            embedding_model=_EMBED_MODEL,
            identity_interval_s=_HOUR,
        )

    def job(self) -> IdentityConvergence:
        return IdentityConvergence(
            engine=self.engine,
            systemone=self.jev,
            model="jev-1.14",
            wire_model="typesafe/jev-1.14",
            profile_refresher=self.refresher(),
            embedding_model=_EMBED_MODEL,
            settings=self.settings,
        )

    def entity(
        self,
        name: str,
        *,
        facts: tuple[str, ...] = (),
        aliases: tuple[str, ...] = (),
        mention_count: int = 0,
        documents: int = 0,
        key: str | None = None,
        evidence: int = 1,
    ) -> UUID:
        """Insert one active entity with facts, aliases and document bindings.

        ``evidence`` is each fact's evidence count, which ranks salient facts.
        """
        entity_id = uuid4()
        self._offset += 1
        label = key or name
        self.ids[label] = entity_id
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                    " normalized_name, mention_count, created_at)"
                    " VALUES (:e, :d, :n, lower(:n), :m,"
                    " now() - make_interval(days => 1000) + make_interval(secs => :o))"
                ),
                {
                    "e": entity_id,
                    "d": _DEPLOYMENT,
                    "n": name,
                    "m": mention_count,
                    "o": self._offset,
                },
            )
            for spelling in (name, *aliases):
                connection.execute(
                    text(
                        "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                        " alias_text, normalized_lemma, provenance)"
                        " VALUES (:a, :d, :e, :t, lower(:t), 'source')"
                    ),
                    {"a": uuid4(), "d": _DEPLOYMENT, "e": entity_id, "t": spelling},
                )
            for statement in facts or (f"{name} is mentioned in a conversation",):
                connection.execute(
                    text(
                        "INSERT INTO observations (observation_id, deployment_id,"
                        " subject_entity_id, statement, evidence_count,"
                        " normalizer_version) VALUES (:o, :d, :e, :s, :c, 'd166')"
                    ),
                    {
                        "o": uuid4(),
                        "d": _DEPLOYMENT,
                        "e": entity_id,
                        "s": statement,
                        "c": evidence,
                    },
                )
        if documents:
            self.bind_documents(entity_id, documents)
        return entity_id

    def bind_documents(self, entity_id: UUID, count: int) -> None:
        """Record ``count`` distinct document memberships for an entity."""
        with self.engine.begin() as connection:
            for _ in range(count):
                doc_id = uuid4()
                connection.execute(
                    text(
                        "INSERT INTO documents (doc_id, deployment_id, source_kind,"
                        " source_ref) VALUES (:doc, :d, 'upload', :ref)"
                    ),
                    {"doc": doc_id, "d": _DEPLOYMENT, "ref": f"d166-{doc_id}"},
                )
                connection.execute(
                    text(
                        "INSERT INTO document_entity_bindings (deployment_id, doc_id,"
                        " canonical_lemma, entity_id) VALUES (:d, :doc, 'x', :e)"
                    ),
                    {"d": _DEPLOYMENT, "doc": doc_id, "e": entity_id},
                )

    def merge_member(self, survivor: UUID, member: UUID) -> None:
        """Redirect ``member`` into ``survivor`` without the job (a prior merge)."""
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE entities SET status = 'merged', merged_into = :s"
                    " WHERE entity_id = :m"
                ),
                {"s": survivor, "m": member},
            )

    def publish(self, *entity_ids: UUID) -> None:
        """Publish profiles through the refresher (which queues the requests).

        Facts are given live supporting testimony first, as extraction gives
        every fact: a fact without eligible support is never shown to Jev.
        """
        self.support_facts()
        self.refresher().refresh_many(
            deployment_id=_DEPLOYMENT, entity_ids=entity_ids or tuple(self.ids.values())
        )

    def support_facts(self) -> None:
        """Give every fact without any evidence one live supporting claim."""
        _support_unsupported_facts(engine=self.engine, world=self)

    def source_document(self, connection: Any) -> tuple[UUID, UUID]:
        """One live document lineage (document, chunk) the test claims cite."""
        if self._source is None:
            doc_id, chunk_id = uuid4(), uuid4()
            seed_live_document_lineage(
                connection=connection,
                deployment_id=_DEPLOYMENT,
                doc_id=doc_id,
                chunk_ids=(chunk_id,),
                label=f"d166-facts-{doc_id.hex[:8]}",
                title="conv-26 session (facts)",
            )
            self._source = (doc_id, chunk_id)
        return self._source

    def run(self, **kwargs: Any) -> Any:
        return self.job().run(
            deployment_id=_DEPLOYMENT, meter=NoopCostMeter(), **kwargs
        )

    def root_of(self, entity_id: UUID) -> UUID:
        with self.engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT status::text, merged_into FROM entities WHERE entity_id=:e"
                ),
                {"e": entity_id},
            ).one()
        return entity_id if row[0] == "active" else self.root_of(UUID(str(row[1])))

    def merges(self) -> list[tuple[UUID, UUID]]:
        with self.engine.connect() as connection:
            return [
                (UUID(str(s)), UUID(str(a)))
                for s, a in connection.execute(
                    text(
                        "SELECT survivor_id, absorbed_id FROM merge_events"
                        " WHERE deployment_id = :d ORDER BY decided_at"
                    ),
                    {"d": _DEPLOYMENT},
                )
            ]

    def proposals(self, status: str = "pending") -> list[dict[str, Any]]:
        with self.engine.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    text(
                        "SELECT review_id, candidate, status::text AS status,"
                        " verdict_note FROM review_queue WHERE deployment_id = :d"
                        " AND item_kind = 'merge_cluster' AND status = :s"
                        " ORDER BY created_at"
                    ),
                    {"d": _DEPLOYMENT, "s": status},
                ).mappings()
            ]

    def requests(self) -> dict[UUID, dict[str, Any]]:
        with self.engine.connect() as connection:
            return {
                UUID(str(row["entity_id"])): dict(row)
                for row in connection.execute(
                    text(
                        "SELECT * FROM identity_check_requests WHERE deployment_id = :d"
                    ),
                    {"d": _DEPLOYMENT},
                ).mappings()
            }

    def slots(self) -> list[datetime]:
        with self.engine.connect() as connection:
            return list(
                connection.execute(
                    text(
                        "SELECT not_before FROM processing_state"
                        " WHERE deployment_id = :d AND stage = 'converge_identities'"
                        " ORDER BY not_before"
                    ),
                    {"d": _DEPLOYMENT},
                ).scalars()
            )

    def clear_slots(self) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "DELETE FROM processing_state WHERE deployment_id = :d"
                    " AND stage = 'converge_identities'"
                ),
                {"d": _DEPLOYMENT},
            )

    def db_now(self) -> datetime:
        with self.engine.connect() as connection:
            return connection.execute(text("SELECT clock_timestamp()")).scalar_one()


def _support_unsupported_facts(*, engine: Engine, world: _World) -> None:
    """One live claim per fact that has no evidence row at all."""
    with engine.begin() as connection:
        doc_id, chunk_id = world.source_document(connection)
        connection.execute(
            text(
                """
                WITH missing AS MATERIALIZED (
                  SELECT 'observation' AS kind, o.observation_id AS fact_id,
                         o.statement AS body, gen_random_uuid() AS claim_id
                  FROM observations o
                  WHERE o.deployment_id = :d
                    AND NOT EXISTS (
                      SELECT 1 FROM observation_evidence e
                      WHERE e.deployment_id = o.deployment_id
                        AND e.observation_id = o.observation_id)
                  UNION ALL
                  SELECT 'relation', r.relation_id, r.predicate, gen_random_uuid()
                  FROM relations r
                  WHERE r.deployment_id = :d
                    AND NOT EXISTS (
                      SELECT 1 FROM relation_evidence e
                      WHERE e.deployment_id = r.deployment_id
                        AND e.relation_id = r.relation_id)
                ), new_claims AS (
                  INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id,
                    claim_text, source_span, char_start, char_end, anchor_ok,
                    window_membership_ok, extractor_version)
                  SELECT claim_id, :d, :doc, :chunk, body, body, 0, 1, true, true,
                         'd166'
                  FROM missing
                ), observation_links AS (
                  INSERT INTO observation_evidence (deployment_id, observation_id,
                    claim_id, stance, normalizer_version, doc_id)
                  SELECT :d, fact_id, claim_id, 'supports', 'd166', :doc
                  FROM missing WHERE kind = 'observation'
                )
                INSERT INTO relation_evidence (deployment_id, relation_id, claim_id,
                  doc_id, stance, normalizer_version)
                SELECT :d, fact_id, claim_id, :doc, 'supports', 'd166'
                FROM missing WHERE kind = 'relation'
                """
            ),
            {"d": _DEPLOYMENT, "doc": doc_id, "chunk": chunk_id},
        )


def _strong_facts(name: str) -> tuple[str, ...]:
    """Eight facts, enough to fill a profile's salient facts (§7.1)."""
    return tuple(f"{name} shared memory number {n}" for n in range(8))


def _pair_calls(jev: RecordingSystemOne) -> list[frozenset[str]]:
    return [
        frozenset(
            (call.state["entity_a"]["names"][0], call.state["entity_b"]["names"][0])
        )
        for call in jev.calls
    ]


# --- 1. triggers and wake-ups ----------------------------------------------


def test_profile_write_requests_written_active_entities_and_one_slot(
    database_engine: Engine,
) -> None:
    """Writes enqueue exactly the written active entities and one slot row."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    melanie = world.entity("Melanie")
    member = world.entity("Mel")
    empty = world.entity("Nobody")
    with database_engine.begin() as connection:
        connection.execute(
            text("DELETE FROM observations WHERE subject_entity_id = :e"), {"e": empty}
        )
    world.merge_member(melanie, member)
    world.publish(caroline, melanie, member, empty)
    assert set(world.requests()) == {caroline, melanie}
    assert len(world.slots()) == 1

    # An unchanged re-touch writes nothing; clearing a profile writes nothing.
    with database_engine.begin() as connection:
        connection.execute(text("DELETE FROM identity_check_requests"))
    world.clear_slots()
    world.publish(caroline, melanie)
    with database_engine.begin() as connection:
        connection.execute(
            text("DELETE FROM observations WHERE subject_entity_id = :e"),
            {"e": caroline},
        )
    world.publish(caroline)
    assert world.requests() == {}
    assert world.slots() == []

    # Twenty triggers within one interval coalesce into one ledger row.
    for _ in range(20):
        with database_engine.begin() as connection:
            request_identity_checks_on(
                connection=connection,
                deployment_id=_DEPLOYMENT,
                entity_ids=(melanie,),
                interval_s=_HOUR,
            )
    assert len(world.slots()) == 1


def test_state_is_capped_and_truncated_as_specified(database_engine: Engine) -> None:
    """§7.1 / §15 unit item: names, strings, sources and linking facts are capped."""
    world = _World(
        database_engine,
        aliases_per_entity=3,
        max_chars_per_text=40,
        sources_per_entity=2,
    )
    long = "x" * 120
    first = world.entity(
        "Caroline",
        key="caroline-1",
        aliases=tuple(f"Caroline variant {n} {long}" for n in range(8)),
        facts=tuple(f"Caroline fact {n} {long}" for n in range(12)),
    )
    second = world.entity(
        "Caroline", key="caroline-2", facts=("Caroline attends a support group",)
    )
    with database_engine.begin() as connection:
        # four distinct linking relations, salient for the second entity
        for n, predicate in enumerate(
            ("works_for", "founded", "member_of", "related_to")
        ):
            connection.execute(
                text(
                    "INSERT INTO relations (relation_id, deployment_id,"
                    " subject_entity_id, predicate, object_entity_id, evidence_count,"
                    " normalizer_version) VALUES (:r, :d, :s, :p, :o, :c, 'd166')"
                ),
                {
                    "r": uuid4(),
                    "d": _DEPLOYMENT,
                    "s": first,
                    "o": second,
                    "p": predicate,
                    "c": n + 1,
                },
            )
        # every observation of the first entity gets a live supporting claim with
        # long text and a long document title; they outrank the relations
        observation_ids = connection.execute(
            text(
                "SELECT observation_id FROM observations WHERE subject_entity_id = :e"
            ),
            {"e": first},
        ).scalars()
        for observation_id in list(observation_ids):
            doc_id, chunk_id, claim_id = uuid4(), uuid4(), uuid4()
            seed_live_document_lineage(
                connection=connection,
                deployment_id=_DEPLOYMENT,
                doc_id=doc_id,
                chunk_ids=(chunk_id,),
                label=f"d166-cap-{claim_id.hex[:8]}",
                title=f"conv-26 session with a long title {long}",
            )
            connection.execute(
                text(
                    "INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id,"
                    " claim_text, source_span, char_start, char_end, anchor_ok,"
                    " window_membership_ok, extractor_version)"
                    " VALUES (:c, :d, :doc, :chunk, :t, :t, 0, 1, true, true, 'd166')"
                ),
                {
                    "c": claim_id,
                    "d": _DEPLOYMENT,
                    "doc": doc_id,
                    "chunk": chunk_id,
                    "t": f"Caroline said something long {long}",
                },
            )
            connection.execute(
                text(
                    "INSERT INTO observation_evidence (deployment_id, observation_id,"
                    " claim_id, stance, normalizer_version, doc_id)"
                    " VALUES (:d, :o, :c, 'supports', 'd166', :doc)"
                ),
                {"d": _DEPLOYMENT, "o": observation_id, "c": claim_id, "doc": doc_id},
            )
        connection.execute(
            text(
                "UPDATE observations SET evidence_count = 10 WHERE subject_entity_id = :e"
            ),
            {"e": first},
        )
    world.publish(first, second)
    world.run()
    state = next(
        call.state
        for call in world.jev.calls
        if {call.state["entity_a"]["names"][0], call.state["entity_b"]["names"][0]}
        == {"Caroline"}
    )
    for side in ("entity_a", "entity_b"):
        entity = state[side]
        assert len(entity["names"]) <= 1 + 3
        assert len(entity["facts"]) <= 8
        assert len(entity["sources"]) <= 2
        texts = [*entity["names"], entity["profile"], *entity["facts"]]
        texts += [value for source in entity["sources"] for value in source.values()]
        assert all(len(str(value)) <= 40 for value in texts if value is not None)
    many = (
        state["entity_a"] if len(state["entity_a"]["names"]) > 1 else state["entity_b"]
    )
    assert len(many["names"]) == 1 + 3
    assert len(many["sources"]) == 2
    for source in many["sources"]:
        assert len(source["claim"]) == 40
        assert len(source["document"]) == 40
    assert len(state["facts_linking_a_and_b"]) == 3
    assert all(len(fact) <= 40 for fact in state["facts_linking_a_and_b"])


def test_sources_show_only_current_eligible_claims(database_engine: Engine) -> None:
    """§7.1: a fact's source is its first current, eligible supporting claim by
    claim_id. Archived testimony, a document whose archive mark is committed
    while its claims are still current testimony (the sync finalizer has not
    withdrawn them yet) and a forgotten (hidden) document never reach Jev,
    even when their claim ids sort first."""
    world = _World(database_engine)
    caroline = world.entity("Caroline", facts=("Caroline attends a support group",))
    other = world.entity("Caroline", key="caroline-2", facts=("Caroline paints",))
    with database_engine.connect() as connection:
        observation_id = connection.execute(
            text(
                "SELECT observation_id FROM observations WHERE subject_entity_id = :e"
            ),
            {"e": caroline},
        ).scalar_one()
    claims = (
        (UUID(int=1), "Archived: Caroline said it in an archived chat", "archived"),
        (UUID(int=2), "Marked: Caroline said it in a chat being archived", "marked"),
        (UUID(int=3), "Forgotten: Caroline said it in a forgotten chat", "forgotten"),
        (UUID(int=4), "Caroline went to the support group yesterday", "live"),
    )
    with database_engine.begin() as connection:
        for claim_id, claim_text, kind in claims:
            doc_id, chunk_id = uuid4(), uuid4()
            seed_live_document_lineage(
                connection=connection,
                deployment_id=_DEPLOYMENT,
                doc_id=doc_id,
                chunk_ids=(chunk_id,),
                label=f"d166-{kind}",
                title=f"conv-26 session ({kind})",
            )
            connection.execute(
                text(
                    "INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id,"
                    " claim_text, source_span, char_start, char_end, anchor_ok,"
                    " window_membership_ok, extractor_version, is_current_testimony)"
                    " VALUES (:c, :d, :doc, :chunk, :t, :t, 0, 1, true, true, 'd166',"
                    " :current)"
                ),
                {
                    "c": claim_id,
                    "d": _DEPLOYMENT,
                    "doc": doc_id,
                    "chunk": chunk_id,
                    "t": claim_text,
                    "current": kind != "archived",
                },
            )
            connection.execute(
                text(
                    "INSERT INTO observation_evidence (deployment_id, observation_id,"
                    " claim_id, stance, normalizer_version, doc_id)"
                    " VALUES (:d, :o, :c, 'supports', 'd166', :doc)"
                ),
                {"d": _DEPLOYMENT, "o": observation_id, "c": claim_id, "doc": doc_id},
            )
            if kind == "forgotten":
                connection.execute(
                    text("UPDATE documents SET deleted_at = now() WHERE doc_id = :doc"),
                    {"doc": doc_id},
                )
            if kind == "marked":
                # the archive mark is committed; the claim is still current
                connection.execute(
                    text(
                        "UPDATE documents SET archived_at = now(),"
                        " archived_by = 'source' WHERE doc_id = :doc"
                    ),
                    {"doc": doc_id},
                )
    world.publish(caroline, other)
    world.run()
    assert world.jev.calls, "the pair was asked"
    sent = [
        side
        for call in world.jev.calls
        for side in (call.state["entity_a"], call.state["entity_b"])
        if side["facts"] and "support group" in side["facts"][0]
    ]
    assert sent, "Caroline's state was sent"
    for side in sent:
        assert side["sources"] == [
            {
                "claim": "Caroline went to the support group yesterday",
                "document": "conv-26 session (live)",
                "date": None,
            }
        ]
    serialized = repr([call.state for call in world.jev.calls])
    assert "Archived:" not in serialized
    assert "Marked:" not in serialized
    assert "Forgotten:" not in serialized


def test_decide_merge_on_an_idle_deployment_enqueues_and_is_processed(
    database_engine: Engine,
) -> None:
    """A human merge queues the survivor and a slot; the next run completes it."""
    world = _World(database_engine)
    nate = world.entity("Nate")
    nathan = world.entity("Nathan Parks")
    world.publish()
    world.run()
    assert world.requests() == {}
    world.clear_slots()
    review_id = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO review_queue (review_id, deployment_id, item_kind,"
                " candidate, blast_radius, confidence, expected_impact)"
                " VALUES (:r, :d, 'merge_cluster', CAST(:c AS jsonb), 1, 0.5, 0.5)"
            ),
            {
                "r": review_id,
                "d": _DEPLOYMENT,
                "c": f'{{"survivor_id": "{nate}", "absorbed_ids": ["{nathan}"]}}',
            },
        )
    ReviewQueue(
        identity_interval_s=_HOUR,
        engine=database_engine,
        profile_refresher=RecordingProfileRefresher(),
    ).decide_merge(
        deployment_id=_DEPLOYMENT, review_id=review_id, verdict="merge", reviewer="t"
    )
    assert nate in world.requests()
    assert len(world.slots()) == 1
    # The merge cleared the survivor's stale profile: the first run heals
    # (republishes) it, which re-queues it; the next run checks and completes.
    assert world.run().healed == 1
    world.run()
    assert world.requests() == {}


def test_decide_merge_queues_the_live_root_not_a_stale_survivor(
    database_engine: Engine,
) -> None:
    """A proposal's survivor merged into a newer root since it was queued:
    apply_merge attaches to the live root, and that root is what gets queued."""
    world = _World(database_engine)
    nate = world.entity("Nate")
    nathan = world.entity("Nathan Parks")
    root = world.entity("Nate Parks")
    world.publish()
    world.run()
    world.merge_member(root, nate)
    with database_engine.begin() as connection:
        connection.execute(text("DELETE FROM identity_check_requests"))
    world.clear_slots()
    review_id = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO review_queue (review_id, deployment_id, item_kind,"
                " candidate, blast_radius, confidence, expected_impact)"
                " VALUES (:r, :d, 'merge_cluster', CAST(:c AS jsonb), 1, 0.5, 0.5)"
            ),
            {
                "r": review_id,
                "d": _DEPLOYMENT,
                "c": f'{{"survivor_id": "{nate}", "absorbed_ids": ["{nathan}"]}}',
            },
        )
    ReviewQueue(
        identity_interval_s=_HOUR,
        engine=database_engine,
        profile_refresher=RecordingProfileRefresher(),
    ).decide_merge(
        deployment_id=_DEPLOYMENT, review_id=review_id, verdict="merge", reviewer="t"
    )
    assert world.root_of(nathan) == root
    assert set(world.requests()) == {root}


def test_final_check_rearms_for_an_in_flight_writer_and_nothing_when_idle(
    database_engine: Engine,
) -> None:
    """Lost-wake-up race through the real entry point: a writer coalesces into
    a committed slot that the work ledger then claims while the writer is
    still open; the claimed run sees nothing, re-arms the next slot without
    waiting, and that slot processes the request once the writer committed."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    world.publish()
    world.run()
    world.clear_slots()
    # Idle and nothing due: the final check enqueues nothing.
    assert world.job().final_check(deployment_id=_DEPLOYMENT) is None
    assert world.slots() == []

    # A pre-existing, committed slot that is due now.
    _claimable_slot(database_engine)
    (slot_start,) = world.slots()
    next_start = slot_start + timedelta(seconds=_HOUR)
    with database_engine.begin() as writer:
        # writer order (§4.1): the request first, then the slot it coalesces into
        writer.execute(
            text(
                "INSERT INTO identity_check_requests (deployment_id, entity_id)"
                " VALUES (:d, :e) ON CONFLICT DO NOTHING"
            ),
            {"d": _DEPLOYMENT, "e": caroline},
        )
        enqueue_identity_slot_on(
            connection=writer,
            deployment_id=_DEPLOYMENT,
            interval_s=_HOUR,
            slot=int(slot_start.timestamp() // _HOUR),
        )
        claimed = _worker_run(world)  # WorkLedger.claim_one of the committed slot
        assert str(claimed.outcome) == "succeeded", claimed
        assert world.jev.calls == []  # the run could not see the request
        assert world.slots() == [slot_start, next_start]
    assert caroline in world.requests()
    # The next slot comes due; its claimed run processes the request.
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_state SET not_before = now()"
                " WHERE stage = 'converge_identities' AND status = 'pending'"
            )
        )
    processed = _worker_run(world)
    assert str(processed.outcome) == "succeeded", processed
    assert processed.processing_id != claimed.processing_id
    assert world.requests() == {}


def test_in_flight_writer_wins_over_an_unrelated_backoff(
    database_engine: Engine,
) -> None:
    """A writer in flight means the immediate next slot, not the backoff slot."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    melanie = world.entity("Melanie")
    world.publish()
    world.run()
    world.clear_slots()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO identity_check_requests (deployment_id, entity_id,"
                " retry_after, failed_attempts) VALUES (:d, :e, now() + interval"
                " '6 hours', 3)"
            ),
            {"d": _DEPLOYMENT, "e": melanie},
        )
    with database_engine.begin() as writer:
        writer.execute(
            text(
                "INSERT INTO identity_check_requests (deployment_id, entity_id)"
                " VALUES (:d, :e)"
            ),
            {"d": _DEPLOYMENT, "e": caroline},
        )
        enqueued = world.job().final_check(deployment_id=_DEPLOYMENT)
        now = world.db_now()
    assert enqueued == datetime.fromtimestamp(
        next_slot(now_epoch_s=now.timestamp(), interval_s=_HOUR) * _HOUR, tz=now.tzinfo
    )


def test_concurrent_request_writers_completions_and_backoffs_never_deadlock(
    database_engine: Engine,
) -> None:
    """Overlapping seeding pages, completions and backoffs, real refresher batch
    commits and real identity runs (verdict writes and merge transactions over
    the same entities) lock rows in one order: no ``40P01``."""
    world = _World(database_engine)

    class _AllSame(_Script):
        def __call__(self, state: Mapping[str, Any]) -> ScriptedAnswer:
            return _answer("same", 0.98)

    world.script = _AllSame()
    world.jev = RecordingSystemOne(script=world.script)
    ids = [
        world.entity(f"Person {index:02d}", aliases=("Person",)) for index in range(40)
    ]
    world.publish()

    def writer(round_no: int) -> None:
        rng = random.Random(166 + round_no)
        sample = rng.sample(ids, 25)
        with database_engine.begin() as connection:
            request_identity_checks_on(
                connection=connection,
                deployment_id=_DEPLOYMENT,
                entity_ids=sample,
                interval_s=_HOUR,
            )
        with database_engine.connect() as connection:
            rows = connection.execute(
                text("SELECT entity_id, request_seq FROM identity_check_requests")
            ).all()
        picked = rng.sample(rows, min(len(rows), 20))
        statement = _COMPLETE_REQUESTS if round_no % 2 else _BACK_OFF_REQUESTS
        params: dict[str, Any] = {
            "deployment_id": _DEPLOYMENT,
            "entity_ids": [UUID(str(row[0])) for row in reversed(picked)],
            "seqs": [int(row[1]) for row in reversed(picked)],
        }
        if statement is _BACK_OFF_REQUESTS:
            params.update(
                codes=["identity_jev_invalid_response"] * len(picked),
                counted=[True] * len(picked),
                interval_s=60.0,
                max_backoff_s=3600.0,
                max_attempts=8,
            )
        with database_engine.begin() as connection:
            connection.execute(statement, params)

    def publisher(round_no: int) -> None:
        sample = random.Random(1660 + round_no).sample(ids, 12)
        with database_engine.begin() as connection:
            # new facts reference their subjects in ascending id order, like
            # every writer that holds several entity locks at once (§12)
            for entity_id in sorted(sample, key=lambda value: value.int):
                connection.execute(
                    text(
                        "INSERT INTO observations (observation_id, deployment_id,"
                        " subject_entity_id, statement, evidence_count,"
                        " normalizer_version) VALUES (:o, :d, :e, :s, 2, 'd166')"
                    ),
                    {
                        "o": uuid4(),
                        "d": _DEPLOYMENT,
                        "e": entity_id,
                        "s": f"Person fact {round_no}",
                    },
                )
        try:
            world.support_facts()
            world.refresher().refresh_many(
                deployment_id=_DEPLOYMENT, entity_ids=tuple(sample)
            )
        except ProfileRefreshContendedError:  # a refresh may lose its retries
            pass

    def converge(round_no: int) -> None:
        del round_no
        world.run(ignore_retry_after=True)

    tasks: list[tuple[Any, int]] = [(writer, n) for n in range(60)]
    tasks += [(publisher, n) for n in range(12)]
    tasks += [(converge, n) for n in range(6)]
    random.Random(166).shuffle(tasks)
    with ThreadPoolExecutor(max_workers=6) as pool:
        # any 40P01 raises here
        list(pool.map(lambda task: task[0](task[1]), tasks))
    assert world.merges(), "real merge transactions ran concurrently"


def test_batch_writes_take_entity_locks_in_the_refreshers_order(
    database_engine: Engine,
) -> None:
    """§12 lock order: with ids A < B < C < D, another transaction holds C
    ``FOR UPDATE``; the apply statement for the pairs (A, D) and (B, C) takes
    its ``FOR SHARE`` locks in id order, so it waits on C holding only A and
    B, the other transaction's request for D ``FOR UPDATE`` is granted, and
    both finish. Locking pair by pair, (A, D) first, would have held D: 40P01."""
    world = _World(database_engine, auto_merge_enabled=False)
    a, b, c, d = sorted(
        (world.entity(f"Person {index}") for index in range(4)),
        key=lambda value: value.int,
    )
    world.publish()
    job = world.job()
    roots, verdicts = _verdicts_on_current_state(
        engine=database_engine, job=job, keys=[(a, d), (b, c)], choice="different"
    )
    state = _RunState(report=IdentityRunReport(), meter=NoopCostMeter(), deadline=0.0)
    keys = frozenset((v.low, v.high) for v in verdicts)
    pool = ThreadPoolExecutor(max_workers=1)
    with database_engine.connect() as holder:
        try:
            holder.execute(text("SET lock_timeout = '20s'"))
            holder.execute(
                text("SELECT 1 FROM entities WHERE entity_id = :e FOR UPDATE"), {"e": c}
            )
            written = pool.submit(
                _apply_verdicts,
                engine=database_engine,
                job=job,
                verdicts=verdicts,
                roots=roots,
                state=state,
            )
            _wait_for_a_lock_wait(database_engine)
            holder.execute(
                text("SELECT 1 FROM entities WHERE entity_id = :e FOR UPDATE"), {"e": d}
            )
            holder.commit()
            assert written.result(timeout=60) == keys
        finally:
            if holder.in_transaction():
                holder.rollback()
            pool.shutdown(wait=True)
    assert state.report.cannot_links == 2
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM identity_pair_verdicts")
            ).scalar_one()
            == 2
        )


# --- 2. sequence guard -------------------------------------------------------


def test_publication_between_read_and_completion_keeps_the_request(
    database_engine: Engine,
) -> None:
    """A newer profile change bumps request_seq; the guarded delete keeps it."""
    world = _World(database_engine)
    caroline = world.entity("Caroline", aliases=("Carol",))
    world.entity("Carolina")
    world.publish()
    bumped: list[bool] = []

    def bump(a: str, b: str) -> None:
        del a, b
        if not bumped:
            bumped.append(True)
            with database_engine.begin() as connection:
                request_identity_checks_on(
                    connection=connection,
                    deployment_id=_DEPLOYMENT,
                    entity_ids=(caroline,),
                    interval_s=_HOUR,
                )

    world.script.side_effect = bump
    world.run()
    assert bumped
    assert caroline in world.requests()
    world.script.side_effect = None
    calls_before = len(world.jev.calls)
    report = world.run()
    assert caroline not in world.requests()
    assert report.pairs_cached >= 1
    assert len(world.jev.calls) == calls_before  # unchanged pair: cached


# --- 3. nomination -----------------------------------------------------------


def test_spelling_and_vector_nomination_with_filters(database_engine: Engine) -> None:
    """Both nominators surface candidates; same-closure, profile-less and
    cannot-linked candidates drop. An ineffective ``legacy_binary`` exclusion
    leaves a pair nominable; an effective ``supported_different`` one is a
    cannot-link."""
    close = _unit(key="", basis=(1.0, 0.05))
    world = _World(
        database_engine,
        vectors={"Nate": close, "Mr Jones": _unit(key="", basis=(1.0, 0.0))},
    )
    nate = world.entity("Nate")
    world.entity("Mr Jones")  # nickname-free: only the vector nominates it
    carolina = world.entity("Carolina")
    # A spelling held only by an absorbed member of another root.
    melanie = world.entity("Melanie")
    member = world.entity("Mel Garden", aliases=("Carolyna",))
    world.merge_member(melanie, member)
    # Profile-less candidate with a matching spelling.
    profileless = world.entity("Caroline-Ann")
    # Cannot-linked against a member later absorbed into another root.
    caro_root = world.entity("Root Person")
    caro_member = world.entity("Carolin")
    world.merge_member(caro_root, caro_member)
    # A member of Carolina's own closure with a near spelling: same root.
    own_member = world.entity("Carolinas")
    world.merge_member(carolina, own_member)
    # Exclusion bases: legacy (ineffective) stays nominable; supported is a link.
    legacy = world.entity("Carolyna")
    supported = world.entity("Karolina")
    world.publish(
        nate, world.ids["Mr Jones"], carolina, melanie, caro_root, legacy, supported
    )
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities SET profile_summary = NULL, embedding = NULL,"
                " embedding_text_hash = NULL WHERE entity_id = :e"
            ),
            {"e": profileless},
        )
        low, high = sorted((carolina, caro_member), key=lambda value: value.int)
        connection.execute(
            text(
                "INSERT INTO resolution_exclusions (deployment_id, entity_id_low,"
                " entity_id_high, reason, created_by, basis, is_effective)"
                " VALUES (:d, :l, :h, 'test', 'human', 'human', true)"
            ),
            {"d": _DEPLOYMENT, "l": low, "h": high},
        )
        for other, basis, effective in (
            (legacy, "legacy_binary", False),
            (supported, "supported_different", True),
        ):
            low, high = sorted((carolina, other), key=lambda value: value.int)
            connection.execute(
                text(
                    "INSERT INTO resolution_exclusions (deployment_id, entity_id_low,"
                    " entity_id_high, reason, created_by, basis, is_effective,"
                    " source_decision_id, source_resolver_version)"
                    " VALUES (:d, :l, :h, 'test', 'auto',"
                    " CAST(:b AS resolution_exclusion_basis), :e,"
                    " CASE WHEN :e THEN gen_random_uuid() END,"
                    " CASE WHEN :e THEN 'resolver-test' END)"
                ),
                {"d": _DEPLOYMENT, "l": low, "h": high, "b": basis, "e": effective},
            )
        connection.execute(text("DELETE FROM identity_check_requests"))
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=(nate, carolina),
            interval_s=_HOUR,
        )
    world.run()
    asked = set(_pair_calls(world.jev))
    assert frozenset(("Nate", "Mr Jones")) in asked  # vector, dissimilar names
    assert frozenset(("Carolina", "Melanie")) in asked  # absorbed member's spelling
    names_asked = {name for pair in asked for name in pair}
    assert "Caroline-Ann" not in names_asked  # profile-less dropped
    assert "Root Person" not in names_asked  # cannot-link through absorbed member
    assert "Carolin" not in names_asked and "Mel Garden" not in names_asked
    assert frozenset(("Carolina", "Carolyna")) in asked  # legacy: nominable
    assert "Karolina" not in names_asked  # supported_different: a cannot-link
    # the own closure member's spelling resolves to Carolina: no self pair
    assert "Carolinas" not in names_asked
    assert all(len(pair) == 2 for pair in asked)
    with database_engine.connect() as connection:
        nominated = {
            str(value)
            for value in connection.execute(
                text(
                    "SELECT DISTINCT array_to_string(nominated_by, ',')"
                    " FROM identity_pair_verdicts"
                )
            ).scalars()
        }
    assert "vector" in ",".join(nominated)
    assert "spelling" in ",".join(nominated)


# --- 4. the pair decision log -----------------------------------------------


def test_cached_verdicts_and_every_key_component_reask_once(
    database_engine: Engine,
) -> None:
    """Equal key: zero calls; changed hash, model, question or state config: one.
    The call carries the pinned release's wire id and the §7.2 question; the
    verdict key stores the release name (§6)."""
    from rememberstack.spine.identity_convergence import identity_question

    world = _World(database_engine)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    world.run()
    assert len(world.jev.calls) == 1
    (call,) = world.jev.calls
    assert call.model == "typesafe/jev-1.14"
    assert call.questions == identity_question()
    with database_engine.connect() as connection:
        assert connection.execute(
            text("SELECT array_agg(DISTINCT model) FROM identity_pair_verdicts")
        ).scalar_one() == ["jev-1.14"]

    def requeue() -> None:
        with database_engine.begin() as connection:
            request_identity_checks_on(
                connection=connection,
                deployment_id=_DEPLOYMENT,
                entity_ids=(caroline,),
                interval_s=_HOUR,
            )

    requeue()
    world.run()
    assert len(world.jev.calls) == 1  # cached
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:o, :d, :e, 'Caroline paints landscapes', 5, 'd166')"
            ),
            {"o": uuid4(), "d": _DEPLOYMENT, "e": caroline},
        )
    world.publish(caroline)
    world.run()
    assert len(world.jev.calls) == 2  # profile hash changed
    for column, value in (
        ("model", "jev-old"),
        ("question_version", "identity-pair-old"),
        ("state_fingerprint", "old-fingerprint"),
    ):
        with database_engine.begin() as connection:
            connection.execute(
                text(f"UPDATE identity_pair_verdicts SET {column} = :v"), {"v": value}
            )
        requeue()
        before = len(world.jev.calls)
        world.run()
        assert len(world.jev.calls) == before + 1


def test_an_alias_change_reasks_a_cached_verdict(database_engine: Engine) -> None:
    """§6: the alias set is part of the decision state. Run 1 records a
    verdict; an alias is added with no profile change and the entity is
    re-queued; run 2 asks again, showing the new alias, instead of reusing
    the cached verdict."""
    world = _World(database_engine, auto_merge_enabled=False)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("insufficient", 0.8))
    world.run()
    assert len(world.jev.calls) == 1
    published = _profile_hash(database_engine, caroline)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                " alias_text, normalized_lemma, provenance)"
                " VALUES (:a, :d, :e, 'Carrie', 'carrie', 'source')"
            ),
            {"a": uuid4(), "d": _DEPLOYMENT, "e": caroline},
        )
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=(caroline,),
            interval_s=_HOUR,
        )
    world.run()
    assert _profile_hash(database_engine, caroline) == published
    assert len(world.jev.calls) == 2
    sides = (
        world.jev.calls[-1].state["entity_a"],
        world.jev.calls[-1].state["entity_b"],
    )
    assert any("Carrie" in side["names"] for side in sides)
    assert world.requests() == {}


def test_only_a_published_change_reasks_a_cached_same(database_engine: Engine) -> None:
    """§6/§7.1: the decision stands on published profiles only. A relation
    between the two entities that is not among either profile's salient facts
    changes nothing (the cached same is reused, no call); once it is salient
    and published, both hashes change and the pair is asked again, with the
    relation as a linking fact.

    Eight stronger facts per entity keep the relation out of the salient
    facts at first."""
    world = _World(database_engine, auto_merge_enabled=False)
    caroline = world.entity("Caroline", facts=_strong_facts("Caroline"), evidence=5)
    carolina = world.entity("Carolina", facts=_strong_facts("Carolina"), evidence=5)
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.97))
    world.run()
    assert len(world.jev.calls) == 1
    relation_id = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id, evidence_count,"
                " normalizer_version) VALUES (:r, :d, :s, 'works_for', :o, 1, 'd166')"
            ),
            {"r": relation_id, "d": _DEPLOYMENT, "s": caroline, "o": carolina},
        )
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=(caroline,),
            interval_s=_HOUR,
        )
    world.script.set("Caroline", "Carolina", _answer("different", 0.95))
    world.run()
    assert len(world.jev.calls) == 1  # not salient: the decision state is unchanged
    with database_engine.begin() as connection:
        connection.execute(
            text("UPDATE relations SET evidence_count = 9 WHERE relation_id = :r"),
            {"r": relation_id},
        )
    world.publish(caroline, carolina)
    world.run()
    assert len(world.jev.calls) == 2
    assert world.jev.calls[-1].state["facts_linking_a_and_b"] == [
        "Caroline works for Carolina"
    ]
    with database_engine.connect() as connection:
        basis = connection.execute(
            text("SELECT basis::text FROM resolution_exclusions")
        ).scalar_one()
    assert basis == "pair_different"
    # §8.3: the first answer's proposal no longer stands; it is retired in the
    # same transaction and can no longer be accepted.
    assert world.proposals() == []
    (retired,) = world.proposals(status="auto_resolved")
    assert "retired by identity pair verdict different" in retired["verdict_note"]
    from rememberstack.model import ReviewDecisionError

    with pytest.raises(ReviewDecisionError, match="already auto_resolved"):
        ReviewQueue(
            identity_interval_s=_HOUR,
            engine=database_engine,
            profile_refresher=world.refresher(),
        ).decide_merge(
            deployment_id=_DEPLOYMENT,
            review_id=retired["review_id"],
            verdict="merge",
            reviewer="t",
        )
    assert world.merges() == []


# --- 5. cannot-links ----------------------------------------------------------


def test_different_writes_pair_different_and_never_overwrites_human(
    database_engine: Engine,
) -> None:
    """§8.1: a confident different is permanent; an automatic write keeps a
    human row. The human rows are committed after nomination, while Jev
    answers, so the apply statement's conflict rule (not the nomination
    filter) keeps them: an effective one, and an ineffective one that only
    the ``basis <> 'human'`` guard protects. After a republication neither
    cannot-linked pair is asked again."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    carolina = world.entity("Carolina")
    smith = world.entity("Caroline Smith")
    carol = world.entity("Carol")
    world.publish()
    for other in ("Carolina", "Caroline Smith", "Carol"):
        world.script.set("Caroline", other, _answer("different", 0.95))
    human = {
        frozenset(("Caroline", "Caroline Smith")): (smith, True),
        frozenset(("Caroline", "Carol")): (carol, False),
    }

    def review(left: str, right: str) -> None:
        found = human.pop(frozenset((left, right)), None)
        if found is None:
            return
        other, effective = found
        low, high = sorted((caroline, other), key=lambda value: value.int)
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO resolution_exclusions (deployment_id, entity_id_low,"
                    " entity_id_high, reason, created_by, basis, is_effective,"
                    " retired_at, retired_by_decision_id)"
                    " VALUES (:d, :l, :h, 'reviewer', 'human', 'human', :e,"
                    " CASE WHEN :e THEN NULL ELSE now() END,"
                    " CASE WHEN :e THEN NULL ELSE gen_random_uuid() END)"
                ),
                {"d": _DEPLOYMENT, "l": low, "h": high, "e": effective},
            )

    world.script.side_effect = review
    report = world.run()
    assert not human  # both rows were committed while Jev answered
    with database_engine.connect() as connection:
        rows = {
            frozenset((UUID(str(row[0])), UUID(str(row[1])))): (
                str(row[2]),
                row[3],
                row[4],
            )
            for row in connection.execute(
                text(
                    "SELECT entity_id_low, entity_id_high, basis::text, is_effective,"
                    " reason FROM resolution_exclusions"
                )
            )
        }
    assert rows[frozenset((caroline, carolina))][:2] == ("pair_different", True)
    assert rows[frozenset((caroline, smith))] == ("human", True, "reviewer")
    assert rows[frozenset((caroline, carol))] == ("human", False, "reviewer")
    assert report.cannot_links == 1
    _add_observation(database_engine, caroline, "Caroline adopted a dog")
    world.publish(caroline)
    calls = len(world.jev.calls)
    world.run()
    asked = set(_pair_calls(world.jev)[calls:])
    assert frozenset(("Caroline", "Carolina")) not in asked
    assert frozenset(("Caroline", "Caroline Smith")) not in asked


# --- 6. anti-chaining and the star rule ---------------------------------------


def test_anti_chaining_merges_only_the_anchor_pair(database_engine: Engine) -> None:
    """A~B and B~C same, A~C insufficient: A absorbs B; C waits for a direct same."""
    world = _World(database_engine)
    a = world.entity("Melanie", key="A")
    b = world.entity("Melanie G", key="B")
    c = world.entity("Melanie Green", key="C")
    world.publish()
    world.script.set("Melanie", "Melanie G", _answer("same", 0.97))
    world.script.set("Melanie G", "Melanie Green", _answer("same", 0.99))
    world.run()
    assert world.merges() == [(a, b)]
    assert world.root_of(c) == c
    # C only ever merges after a direct same against the survivor.
    world.script.set("Melanie", "Melanie Green", _answer("same", 0.96))
    for _ in range(3):
        world.run()
    assert world.root_of(c) == a
    assert world.merges()[-1] == (a, c)


def test_eight_fragments_split_across_batches_converge_in_seven_runs(
    database_engine: Engine,
) -> None:
    """Pairwise same, one document each: the oldest absorbs one per run."""
    world = _World(database_engine, batch_entities=4, max_closure_members=1)

    class _AllSame(_Script):
        def __call__(self, state: Mapping[str, Any]) -> ScriptedAnswer:
            return _answer("same", 0.98)

    world.script = _AllSame()
    world.jev = RecordingSystemOne(script=world.script)
    fragments = [
        world.entity(f"Caroline {index}", aliases=("Caroline",), documents=1)
        for index in range(8)
    ]
    world.publish()
    runs = 0
    while len({world.root_of(f) for f in fragments}) > 1 and runs < 12:
        world.run()
        runs += 1
    assert runs == 7
    assert {world.root_of(f) for f in fragments} == {fragments[0]}
    assert world.proposals() == []  # zero hub or closure refusals
    assert all(survivor == fragments[0] for survivor, _ in world.merges())


def test_guard_refused_anchor_pair_becomes_proposal_and_next_best_merges(
    database_engine: Engine,
) -> None:
    """The refused best pair is proposed; the anchor's next-best pair merges."""
    world = _World(database_engine)
    a = world.entity("Nate", documents=5, key="A")
    b = world.entity("Nate B", documents=5, key="B")
    c = world.entity("Nate C", documents=1, key="C")
    world.publish()
    world.script.set("Nate", "Nate B", _answer("same", 0.99))
    world.script.set("Nate", "Nate C", _answer("same", 0.96))
    world.run()
    assert world.merges() == [(a, c)]
    (proposal,) = world.proposals()
    assert proposal["candidate"]["blocked_by"] == "hub_guard"
    assert proposal["candidate"]["absorbed_ids"] == [str(b)]


def test_refused_anchor_recursion_and_all_refused(database_engine: Engine) -> None:
    """{A, B, C}: (A, B) refused, (B, C) merges C into B; all refused completes."""
    world = _World(database_engine)
    a = world.entity("Nate", documents=5, key="A")
    b = world.entity("Nate B", documents=5, key="B")
    c = world.entity("Nate C", documents=1, key="C")
    world.publish()
    world.script.set("Nate", "Nate B", _answer("same", 0.99))
    world.script.set("Nate B", "Nate C", _answer("same", 0.96))
    world.run()
    assert world.merges() == [(b, c)]
    assert world.root_of(a) == a
    assert [p["candidate"]["absorbed_ids"] for p in world.proposals()] == [[str(b)]]

    # Every pair refused: proposals only, requests complete, nothing re-armed.
    world2 = _World(database_engine)
    with database_engine.begin() as connection:
        connection.execute(text("DELETE FROM identity_check_requests"))
    x = world2.entity("Melanie", documents=5)
    y = world2.entity("Melanie Y", documents=5)
    world2.publish(x, y)
    world2.script.set("Melanie", "Melanie Y", _answer("same", 0.99))
    world2.clear_slots()
    world2.run()
    assert world2.requests() == {}
    assert world2.slots() == []
    assert world2.root_of(x) == x and world2.root_of(y) == y


# --- 7. guards and proposals ----------------------------------------------------


def test_guards_and_proposal_lifecycle(database_engine: Engine) -> None:
    """Hub and closure refusals propose; talkative single-document fragments merge."""
    world = _World(database_engine, max_closure_members=1)
    # Two single-document fragments with over 100 mentions each merge.
    n1 = world.entity("Nate", mention_count=150, documents=1)
    n2 = world.entity("Nate R", mention_count=140, documents=1)
    # A multi-document root with a single-document fragment merges.
    c1 = world.entity("Caroline", documents=6)
    c2 = world.entity("Caroline R", documents=1)
    # Large closure on both sides: refused by the closure guard.
    m1 = world.entity("Melanie", documents=1)
    m2 = world.entity("Melanie R", documents=1)
    world.merge_member(m1, world.entity("Mel One"))
    world.merge_member(m2, world.entity("Mel Two"))
    world.publish(n1, n2, c1, c2, m1, m2)
    for left, right in (
        ("Nate", "Nate R"),
        ("Caroline", "Caroline R"),
        ("Melanie", "Melanie R"),
    ):
        world.script.set(left, right, _answer("same", 0.98))
    world.run()
    assert set(world.merges()) == {(n1, n2), (c1, c2)}
    (proposal,) = world.proposals()
    assert proposal["candidate"]["blocked_by"] == "closure_guard"
    assert proposal["candidate"]["origin"] == "identity_pair"
    # A replayed run inserts nothing new.
    with database_engine.begin() as connection:
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=(m1, m2),
            interval_s=_HOUR,
        )
    world.run()
    assert len(world.proposals()) == 1
    # A newer verdict (on a changed profile) supersedes the older pending proposal.
    world.script.set("Melanie", "Melanie R", _answer("same", 0.995))
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:o, :d, :e, 'Melanie runs a pottery class', 4, 'd166')"
            ),
            {"o": uuid4(), "d": _DEPLOYMENT, "e": m1},
        )
    world.publish(m1)
    world.run()
    (newer,) = world.proposals()
    assert newer["review_id"] != proposal["review_id"]
    (older,) = world.proposals(status="auto_resolved")
    assert older["review_id"] == proposal["review_id"]
    assert str(newer["review_id"]) in older["verdict_note"]


def test_auto_merge_disabled_writes_proposals_only(database_engine: Engine) -> None:
    """With auto-merge off no stored identity changes."""
    world = _World(database_engine, auto_merge_enabled=False)
    world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.99))
    world.run()
    assert world.merges() == []
    (proposal,) = world.proposals()
    assert proposal["candidate"]["blocked_by"] == "auto_merge_disabled"
    assert world.requests() == {}


def test_guard_that_starts_refusing_before_the_merge_proposes(
    database_engine: Engine,
) -> None:
    """Documents gained between verdict and merge transaction: a proposal, not a skip."""
    world = _World(database_engine)
    a = world.entity("Nate")
    b = world.entity("Nate R")
    world.publish()
    world.script.set("Nate", "Nate R", _answer("same", 0.99))

    def grow(left: str, right: str) -> None:
        del left, right
        world.bind_documents(a, 5)
        world.bind_documents(b, 5)

    world.script.side_effect = grow
    world.run()
    assert world.merges() == []
    (proposal,) = world.proposals()
    assert proposal["candidate"]["blocked_by"] == "hub_guard"


# --- 8. stale profile hash ------------------------------------------------------


def test_profile_hash_change_between_verdict_and_merge_skips(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§8.2 step 2: the merge transaction re-reads both hashes. A profile
    republished after the batch applied its verdict and before the merge
    transaction skips the merge; the request stays and a later run asks
    again on the new profile and merges."""
    world = _World(database_engine)
    a = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.99))
    original = IdentityConvergence._merge_pair  # pyright: ignore[reportPrivateUsage]
    drifted: list[bool] = []

    def merge_after_a_publication(self: IdentityConvergence, **kwargs: Any) -> Any:
        if not drifted:
            drifted.append(True)
            _add_observation(database_engine, a, "Caroline adopted a dog")
            world.publish(a)
        return original(self, **kwargs)

    monkeypatch.setattr(IdentityConvergence, "_merge_pair", merge_after_a_publication)
    world.run()
    assert drifted and world.merges() == []
    assert len(world.jev.calls) == 1
    assert a in world.requests()  # not completed: re-checked later
    world.run()
    assert len(world.jev.calls) == 2  # asked again on the new profile
    sides = (
        world.jev.calls[-1].state["entity_a"],
        world.jev.calls[-1].state["entity_b"],
    )
    assert any("Caroline adopted a dog" in side["facts"] for side in sides)
    assert len(world.merges()) == 1


# --- 9. failed survivor refresh is healed --------------------------------------


def test_failed_survivor_refresh_is_healed_by_the_next_run(
    database_engine: Engine,
) -> None:
    """The merge queued the survivor; the next run republishes its profile."""
    world = _World(database_engine)
    a = world.entity("Caroline", facts=("Caroline likes hiking",))
    world.entity("Carolina", facts=("Carolina paints",))
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.99))
    world.provider.fail_next = True  # the post-merge refresh embed fails
    world.run()
    assert len(world.merges()) == 1
    with database_engine.connect() as connection:
        profiled = connection.execute(
            text(
                "SELECT embedding_text_hash IS NOT NULL FROM entities WHERE entity_id = :e"
            ),
            {"e": a},
        ).scalar_one()
    assert profiled is False
    assert a in world.requests()
    report = world.run()
    assert report.healed == 1
    with database_engine.connect() as connection:
        profiled = connection.execute(
            text(
                "SELECT embedding_text_hash IS NOT NULL FROM entities WHERE entity_id = :e"
            ),
            {"e": a},
        ).scalar_one()
    assert profiled is True


def test_survivor_refresh_failing_before_its_own_clear_is_still_healed(
    database_engine: Engine,
) -> None:
    """The merge transaction itself clears the survivor's stale profile, so a
    post-merge refresh that fails before it clears anything (contention on the
    evidence locks, a crash between commit and refresh) still leaves an
    unprofiled survivor the next run heals, never a stale profile hash that
    would let pre-merge verdicts complete the survivor's request."""
    world = _World(database_engine)
    a = world.entity("Caroline", facts=("Caroline likes hiking",))
    world.entity("Carolina", facts=("Carolina paints",))
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.99))
    job = world.job()

    class _Contended(EntityProfileRefresher):
        def refresh_many(self, **kwargs: Any) -> Any:  # type: ignore[override]
            raise ProfileRefreshContendedError("evidence lock busy")

    job._profile_refresher = _Contended(  # pyright: ignore[reportPrivateUsage]
        engine=database_engine,
        model_provider=world.provider,
        embedding_model=_EMBED_MODEL,
        identity_interval_s=_HOUR,
    )
    job.run(deployment_id=_DEPLOYMENT, meter=NoopCostMeter())
    assert len(world.merges()) == 1
    with database_engine.connect() as connection:
        profiled = connection.execute(
            text(
                "SELECT embedding_text_hash IS NOT NULL FROM entities WHERE entity_id = :e"
            ),
            {"e": a},
        ).scalar_one()
    assert profiled is False
    assert a in world.requests()
    report = world.run()
    assert report.healed == 1
    with database_engine.connect() as connection:
        profiled = connection.execute(
            text(
                "SELECT embedding_text_hash IS NOT NULL FROM entities WHERE entity_id = :e"
            ),
            {"e": a},
        ).scalar_one()
    assert profiled is True


# --- 10. failures, backoff, parking --------------------------------------------


def test_jev_failure_backs_off_parks_and_is_released(database_engine: Engine) -> None:
    """A failing request backs off and parks; healthy work proceeds; release works."""
    world = _World(database_engine, max_attempts=2, max_backoff_s=1.5 * _HOUR)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    nate = world.entity("Nate")
    world.entity("Nathan")
    world.publish()
    world.script.set("Nate", "Nathan", _answer("same", 0.99))
    from rememberstack.model import ProviderInvalidResponseError

    original = world.script.__call__

    def failing(state: Mapping[str, Any]) -> ScriptedAnswer:
        names = {state["entity_a"]["names"][0], state["entity_b"]["names"][0]}
        if "Caroline" in names:
            return ProviderInvalidResponseError("malformed")
        return original(state)

    world.jev = RecordingSystemOne(script=failing)
    before = world.db_now()
    world.run(ignore_retry_after=True)
    after = world.db_now()
    requests = world.requests()
    assert requests[caroline]["failed_attempts"] == 1
    # first failure: one interval
    hour = timedelta(seconds=_HOUR)
    assert before + hour <= requests[caroline]["retry_after"] <= after + hour
    assert requests[caroline]["last_error_code"] == "identity_jev_invalid_response"
    assert world.root_of(world.ids["Nathan"]) == nate  # healthy work proceeded
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM resolution_exclusions")
            ).scalar_one()
            == 0
        )
    before = world.db_now()
    world.run(ignore_retry_after=True)
    after = world.db_now()
    parked = world.requests()[caroline]
    assert parked["parked_at"] is not None
    # second failure: two intervals, capped at max_backoff_s (1.5 intervals)
    capped = timedelta(seconds=1.5 * _HOUR)
    assert before + capped <= parked["retry_after"] <= after + capped
    world.clear_slots()
    assert world.job().final_check(deployment_id=_DEPLOYMENT) is None  # parked: idle
    # A profile change releases the parked request.
    with database_engine.begin() as connection:
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=(caroline,),
            interval_s=_HOUR,
        )
    released = world.requests()[caroline]
    assert released["parked_at"] is None and released["failed_attempts"] == 0
    world.run(ignore_retry_after=True)
    world.run(ignore_retry_after=True)
    assert world.requests()[caroline]["parked_at"] is not None
    # Caroline and Carolina share the failing pair, so both are parked.
    assert world.job().release_parked(deployment_id=_DEPLOYMENT) == 2
    assert world.requests()[caroline]["parked_at"] is None


def test_failed_reask_in_a_later_batch_keeps_the_earlier_source_queued(
    database_engine: Engine,
) -> None:
    """Batch 1 decides (A, B) from A; B's profile then changes, so batch 2
    re-asks the same pair from B and Jev fails. The pair has no outcome in
    this run, so A's request must not be completed either."""
    world = _World(database_engine, batch_entities=1)
    a = world.entity("Caroline", facts=("Caroline likes hiking",))
    world.publish(a)
    b = world.entity("Carolina", facts=("Carolina paints",))
    world.publish(b)
    calls = {"n": 0}

    from rememberstack.model import ProviderInvalidResponseError

    def side_effect(left: str, right: str) -> None:
        del left, right
        calls["n"] += 1
        if calls["n"] == 1:  # batch 1 answers; then B's profile is republished
            _add_observation(database_engine, b, "Carolina sculpts in clay")
            world.publish(b)
        else:  # batch 2's re-ask fails
            world.script.set(
                "Caroline", "Carolina", ProviderInvalidResponseError("malformed")
            )

    world.script.side_effect = side_effect
    assert set(world.requests()) == {a, b}
    report = world.run()
    assert calls["n"] == 2, report.as_dict()
    assert a in world.requests()
    assert world.requests()[b]["failed_attempts"] == 1


def test_availability_failure_stops_the_run_early(database_engine: Engine) -> None:
    """A provider outage finishes the batch and opens no new batch."""
    world = _World(database_engine, batch_entities=1)
    world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    world.jev = RecordingSystemOne(
        script=lambda state: ProviderCallError("connect failed")
    )
    report = world.run()
    assert report.stopped_early is True
    assert report.checks == 1
    assert world.merges() == []
    assert all(row["failed_attempts"] <= 1 for row in world.requests().values())


def test_a_jev_outage_backs_off_without_counting_and_never_parks(
    database_engine: Engine,
) -> None:
    """§4.3/§7.3: an outage records its code and a retry time but counts no
    attempt, so however long Jev is down the requests stay queued, and they
    are processed once it returns."""
    world = _World(database_engine, max_attempts=2)
    caroline = world.entity("Caroline")
    carolina = world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.99))
    answering = world.jev
    world.jev = RecordingSystemOne(
        script=lambda state: ProviderCallError("connect failed")
    )
    hour = timedelta(seconds=_HOUR)
    for _ in range(4):  # twice max_attempts
        before = world.db_now()
        world.run(ignore_retry_after=True)
        after = world.db_now()
        requests = world.requests()
        assert set(requests) == {caroline, carolina}
        for row in requests.values():
            assert row["failed_attempts"] == 0
            assert row["parked_at"] is None
            assert row["last_error_code"] == "identity_jev_unavailable"
            assert before + hour <= row["retry_after"] <= after + hour
    world.jev = answering
    world.run(ignore_retry_after=True)
    assert world.root_of(carolina) == world.root_of(caroline)


def test_a_refused_jev_call_fails_its_pair_and_the_run_goes_on(
    database_engine: Engine,
) -> None:
    """§7.3: a refusal of the request (400) is not an outage: the refused pair's sources back
    off and count an attempt, and later batches are still asked."""
    world = _World(database_engine, batch_entities=1)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    nate = world.entity("Nate")
    world.entity("Nathan")
    world.publish()
    world.script.set("Nate", "Nathan", _answer("same", 0.99))
    original = world.script.__call__

    def refusing(state: Mapping[str, Any]) -> ScriptedAnswer:
        names = {state["entity_a"]["names"][0], state["entity_b"]["names"][0]}
        if "Caroline" in names:
            return ProviderCallError("bad request", status_code=400)
        return original(state)

    world.jev = RecordingSystemOne(script=refusing)
    report = world.run()
    assert report.stopped_early is False
    assert world.root_of(world.ids["Nathan"]) == nate
    refused = world.requests()[caroline]
    assert refused["failed_attempts"] == 1
    assert refused["last_error_code"] == "identity_jev_rejected"
    assert refused["parked_at"] is None


def test_a_writer_on_another_database_is_not_in_flight(database_engine: Engine) -> None:
    """§4.1: the final check counts only writers connected to this database.
    A writing transaction on another database of the same instance enqueues
    nothing; one on this database re-arms the next slot."""
    world = _World(database_engine)
    world.clear_slots()
    other = create_engine(database_engine.url.set(database="postgres"))
    try:
        with other.begin() as writer:
            writer.execute(text("SELECT txid_current()"))  # holds its xid lock
            assert world.job().final_check(deployment_id=_DEPLOYMENT) is None
        assert world.slots() == []
        with database_engine.begin() as writer:
            writer.execute(text("SELECT txid_current()"))
            assert world.job().final_check(deployment_id=_DEPLOYMENT) is not None
    finally:
        other.dispose()


# --- 13. stages no longer converge inline ----------------------------------------


def test_profile_refresh_issues_no_gather_attestation_or_cluster_statement(
    database_engine: Engine,
) -> None:
    """§15 item 13: the stages compose the base refresher (proved by
    ``test_stages_compose_the_base_refresher_and_no_convergence``); its
    ``refresh_for_facts`` path, which ``adjudicate_supersession`` and
    ``label_relation`` call with their changed facts, publishes profiles and
    queues requests and issues no gather, attestation or clustering SQL."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    carolina = world.entity("Carolina")
    relation_id = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id, evidence_count,"
                " normalizer_version) VALUES (:r, :d, :s, 'works_for', :o, 2, 'd166')"
            ),
            {"r": relation_id, "d": _DEPLOYMENT, "s": caroline, "o": carolina},
        )
        observation_id = connection.execute(
            text(
                "SELECT observation_id FROM observations WHERE subject_entity_id = :e"
            ),
            {"e": caroline},
        ).scalar_one()
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        del conn, cursor, args
        statements.append(statement)

    event.listen(database_engine, "before_cursor_execute", record)
    try:
        results = world.refresher().refresh_for_facts(
            deployment_id=_DEPLOYMENT,
            relation_ids=(relation_id,),
            observation_ids=(observation_id,),
            call_key="label_relation",
        )
    finally:
        event.remove(database_engine, "before_cursor_execute", record)
    assert {result.entity_id for result in results if result.updated} == {
        caroline,
        carolina,
    }
    joined = "\n".join(statements)
    assert "daitch_mokotoff" not in joined
    assert "similarity(" not in joined
    assert ":cluster" not in joined
    assert "pg_try_advisory" not in joined
    assert "identity_pair_verdicts" not in joined
    assert "INSERT INTO identity_check_requests" in joined
    assert set(world.requests()) == {caroline, carolina}


# --- 19. scheduling ----------------------------------------------------------------


def test_backoff_slot_never_wakes_before_retry_and_parked_enqueues_nothing(
    database_engine: Engine,
) -> None:
    """Backing off to slot start + 2 intervals + 5 s wakes at + 3 intervals."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    world.publish()
    world.run()
    world.clear_slots()
    now = world.db_now()
    current_start = (
        next_slot(now_epoch_s=now.timestamp(), interval_s=_HOUR) - 1
    ) * _HOUR
    retry_after = datetime.fromtimestamp(current_start + 2 * _HOUR + 5, tz=now.tzinfo)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO identity_check_requests (deployment_id, entity_id,"
                " retry_after, failed_attempts) VALUES (:d, :e, :r, 2)"
            ),
            {"d": _DEPLOYMENT, "e": caroline, "r": retry_after},
        )
    enqueued = world.job().final_check(deployment_id=_DEPLOYMENT)
    assert enqueued == datetime.fromtimestamp(current_start + 3 * _HOUR, tz=now.tzinfo)
    world.clear_slots()
    with database_engine.begin() as connection:
        connection.execute(text("UPDATE identity_check_requests SET parked_at = now()"))
    assert world.job().final_check(deployment_id=_DEPLOYMENT) is None
    assert world.slots() == []


# --- 22. order rule ------------------------------------------------------------------


def test_both_orders_disagreeing_yield_insufficient(database_engine: Engine) -> None:
    """With ask_both_orders a merge needs both orders above the threshold."""
    world = _World(database_engine, ask_both_orders=True)
    world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    low_name, high_name = (
        ("Caroline", "Carolina")
        if world.ids["Caroline"].int < world.ids["Carolina"].int
        else ("Carolina", "Caroline")
    )
    world.script.ordered[(low_name, high_name)] = _answer("same", 0.99)
    world.script.ordered[(high_name, low_name)] = _answer("insufficient", 0.6)
    world.run()
    assert len(world.jev.calls) == 2
    assert world.merges() == []
    with database_engine.connect() as connection:
        choice, orders = connection.execute(
            text("SELECT choice, orders_asked FROM identity_pair_verdicts")
        ).one()
    assert (choice, orders) == ("insufficient", 2)
    world.script.ordered[(high_name, low_name)] = _answer("same", 0.97)
    with database_engine.begin() as connection:
        connection.execute(text("UPDATE identity_pair_verdicts SET model = 'old'"))
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=(world.ids["Caroline"],),
            interval_s=_HOUR,
        )
    world.run()
    assert len(world.merges()) == 1


# --- measured-shape load test ---------------------------------------------------------


_SHAPE_CLUSTERS = (76,) + (8,) * 145 + (4,) * 32
"""Referent groups of the measured shape: one 76-entity hub, 145 of 8, 32 of 4."""

_SHAPE_LEMMAS = {76: 76, 8: 2666, 4: 1386}
"""Distinct lemmas per group size: 4,128 in all, so the mean neighbourhood a
lemma gathers is (76·76 + 8·2,666 + 4·1,386) / 4,128 = 7.9 roots, max 76."""


def _shape_stems() -> list[str]:
    """One stem per group with a unique Daitch–Mokotoff code and no shared trigrams.

    Six consonants from distinct sound classes (t=3, s=4, k=5, m=6, p=7, l=8,
    r=9) under a coprime stride, each followed by a varied vowel, so a group's
    spellings match each other phonetically and no other group's.
    """
    consonants, vowels = "tskmplr", "aeiou"
    stems: list[str] = []
    for group in range(len(_SHAPE_CLUSTERS)):
        value = ((group + 1) * 19477) % (7**6)
        vowel = ((group + 1) * 3137) % (5**6)
        chars: list[str] = []
        for _ in range(6):
            chars.append(consonants[value % 7])
            value //= 7
            chars.append(vowels[vowel % 5])
            vowel //= 5
        stems.append("".join(chars))
    return stems


def _seed_measured_shape(engine: Engine) -> tuple[list[UUID], list[UUID]]:
    """The measured shape (design §15): 1,364 active / 1,133 profiled entities, 4,128 lemmas,
    lemma neighbourhoods of mean 7.9 and max 76 roots (asserted by
    :func:`_assert_measured_shape`)."""
    stems = _shape_stems()
    active: list[UUID] = []
    group_of: list[int] = []
    for group, size in enumerate(_SHAPE_CLUSTERS):
        for _ in range(size):
            active.append(uuid5(NAMESPACE_URL, f"d166-load-{len(active)}"))
            group_of.append(group)
    # every 76- and 4-group member is profiled; 929 of the 1,160 8-group
    # members are, the last 231 stay without facts (and so without a profile)
    unprofiled = set(range(76 + 929, 76 + 145 * 8))
    profiled = [
        entity for index, entity in enumerate(active) if index not in unprofiled
    ]
    entity_rows: list[dict[str, object]] = []
    alias_rows: list[dict[str, object]] = []
    observation_rows: list[dict[str, object]] = []
    for index, entity_id in enumerate(active):
        name = f"{stems[group_of[index]]} a{index:04d}"
        entity_rows.append({"e": entity_id, "d": _DEPLOYMENT, "n": name})
        alias_rows.append({"a": uuid4(), "d": _DEPLOYMENT, "e": entity_id, "t": name})
        if index not in unprofiled:
            observation_rows.append(
                {
                    "o": uuid4(),
                    "d": _DEPLOYMENT,
                    "e": entity_id,
                    "s": f"{name} appears in session {index % 19}",
                }
            )
    for size, total in _SHAPE_LEMMAS.items():
        owners = [
            index
            for index, entity_id in enumerate(active)
            if _SHAPE_CLUSTERS[group_of[index]] == size and index not in unprofiled
        ]
        names = sum(
            1
            for index in range(len(active))
            if _SHAPE_CLUSTERS[group_of[index]] == size
        )
        for extra in range(total - names):
            index = owners[extra % len(owners)]
            spelling = f"{stems[group_of[index]]} b{size}{extra:04d}"
            alias_rows.append(
                {"a": uuid4(), "d": _DEPLOYMENT, "e": active[index], "t": spelling}
            )
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                " normalized_name) VALUES (:e, :d, :n, :n)"
            ),
            entity_rows,
        )
        connection.execute(
            text(
                "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                " alias_text, normalized_lemma, provenance)"
                " VALUES (:a, :d, :e, :t, :t, 'source')"
            ),
            alias_rows,
        )
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count,"
                " normalizer_version) VALUES (:o, :d, :e, :s, 1, 'd166')"
            ),
            observation_rows,
        )
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.exec_driver_sql("ANALYZE entities, aliases, observations")
    return active, profiled


def _assert_measured_shape(engine: Engine, *, active: list[UUID]) -> None:
    """The fixture has the shape it claims, measured through the real gather."""
    with engine.begin() as connection:
        lemmas = list(
            connection.execute(
                text(
                    "SELECT DISTINCT normalized_lemma FROM aliases"
                    " WHERE deployment_id = :d ORDER BY 1"
                ),
                {"d": _DEPLOYMENT},
            ).scalars()
        )
        statuses = connection.execute(
            text(
                "SELECT count(*) FILTER (WHERE status = 'active'),"
                " count(*) FILTER (WHERE embedding_text_hash IS NOT NULL)"
                " FROM entities WHERE deployment_id = :d"
            ),
            {"d": _DEPLOYMENT},
        ).one()
        connection.execute(_SET_NOMINATION_SETTINGS)
        sizes: dict[str, int] = {}
        for lemma, _root, _similarity in connection.execute(
            GATHER_NEIGHBORHOOD_MANY, {"deployment_id": _DEPLOYMENT, "lemmas": lemmas}
        ):
            sizes[str(lemma)] = sizes.get(str(lemma), 0) + 1
    assert len(active) == 1364
    assert tuple(statuses) == (1364, 1133)
    assert len(lemmas) == 4128
    assert len(sizes) == 4128  # every lemma gathers at least its own root
    assert max(sizes.values()) == 76
    assert round(sum(sizes.values()) / len(sizes), 1) == 7.9


class _MixedScript(_Script):
    """A fixed third of pairs are ``same``, a third ``different``, the rest
    ``insufficient``, by a hash of the two names."""

    def __call__(self, state: Mapping[str, Any]) -> ScriptedAnswer:
        names = sorted((state["entity_a"]["names"][0], state["entity_b"]["names"][0]))
        bucket = hashlib.sha256("|".join(names).encode("utf-8")).digest()[0] % 3
        if bucket == 0:
            return _answer("same", 0.97)
        if bucket == 1:
            return _answer("different", 0.95)
        return _answer("insufficient", 0.8)


def test_measured_shape_load(database_engine: Engine) -> None:
    """(a) An unchanged document makes no identity work; (b) with every profile
    changed through real publications and auto-merge off (the default), a
    claimed worker slot with the real work-ledger meter writes each 256-entity
    batch's verdicts, cannot-links and proposals in at most 20 statements, plus
    exactly the meter's four receipt statements per Jev call."""
    active, profiled = _seed_measured_shape(database_engine)
    world = _World(database_engine, auto_merge_enabled=False)
    world.script = _MixedScript()
    world.jev = RecordingSystemOne(script=world.script)
    world.publish(*profiled)
    _assert_measured_shape(database_engine, active=active)
    with database_engine.begin() as connection:
        connection.execute(text("DELETE FROM identity_check_requests"))
        connection.execute(text("DELETE FROM processing_state"))

    # (a) re-processing 609 entities with no profile change: zero identity work.
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        del conn, cursor, args
        statements.append(statement)

    event.listen(database_engine, "before_cursor_execute", record)
    try:
        world.publish(*profiled[:609])
    finally:
        event.remove(database_engine, "before_cursor_execute", record)
    assert not any(
        "identity_check_requests" in statement or "processing_state" in statement
        for statement in statements
    )
    report = world.run()
    assert report.checks == 0 and world.jev.calls == []
    assert world.slots() == []

    # (b) every profile changes through a real publication, which queues it.
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " SELECT gen_random_uuid(), :d, entity_id,"
                " canonical_name || ' moved to a new city', 3, 'd166'"
                " FROM entities WHERE entity_id = ANY(:ids)"
            ),
            {"d": _DEPLOYMENT, "ids": profiled},
        )
    world.publish(*profiled)
    assert len(world.requests()) == len(profiled)
    # (b) runs through a claimed worker slot with the real work-ledger meter.
    world.clear_slots()
    _claimable_slot(database_engine)
    run_thread = threading.get_ident()
    captured: list[str] = []

    def capture(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        del conn, cursor, args
        if threading.get_ident() == run_thread:  # not the lease renewal
            captured.append(statement)

    original_nominate = IdentityConvergence._nominate  # pyright: ignore[reportPrivateUsage]
    per_source: dict[UUID, int] = {}

    def count_nominations(self: IdentityConvergence, **kwargs: Any) -> Any:
        roots, pairs = original_nominate(self, **kwargs)
        for pair in pairs.values():
            for source in pair.sources:
                per_source[source] = per_source.get(source, 0) + 1
        return roots, pairs

    event.listen(database_engine, "before_cursor_execute", capture)
    IdentityConvergence._nominate = count_nominations  # type: ignore[method-assign]
    try:
        result = _worker_run(world)
    finally:
        IdentityConvergence._nominate = original_nominate  # type: ignore[method-assign]
        event.remove(database_engine, "before_cursor_execute", capture)
    assert str(result.outcome) == "succeeded", result
    assert world.requests() == {}  # every changed root was checked
    assert world.merges() == []
    # §5: at most name_candidates + vector_candidates = 15 per changed root
    assert per_source and max(per_source.values()) <= 15, max(per_source.values())
    assert world.proposals()
    assert _count(database_engine, "SELECT count(*) FROM resolution_exclusions") > 0
    with database_engine.connect() as connection:
        receipts = connection.execute(
            text(
                "SELECT count(*) FROM cost_ledger WHERE processing_id = :p"
                " AND tier = 'identity_pair_jev'"
            ),
            {"p": result.processing_id},
        ).scalar_one()
    assert receipts == len(world.jev.calls)
    batches: list[list[str]] = []
    for statement in captured:
        if (
            "FROM identity_check_requests" in statement
            and "ORDER BY requested_at" in statement
        ):
            batches.append([statement])  # the take counts toward its batch
        elif batches:
            batches[-1].append(statement)
    full_batches = batches[:-1]  # the last take finds nothing
    assert len(full_batches) == -(-len(profiled) // 256)
    counts: list[int] = []
    receipts_seen = 0
    for batch in full_batches:
        meter = [statement for statement in batch if _is_meter_statement(statement)]
        inserted = sum("INSERT INTO cost_ledger" in st for st in meter)
        # D67: two timeouts, the locked attempt read and the insert per call
        assert len(meter) == 4 * inserted, batch
        receipts_seen += inserted
        counts.append(len(batch) - len(meter))
        # every batch wrote proposals set-based, in one statement
        assert sum("INSERT INTO review_queue" in st for st in batch) == 1
        assert sum("UPDATE review_queue" in st for st in batch) == 1
    assert receipts_seen == len(world.jev.calls)
    assert max(counts) <= 20, counts


def _is_meter_statement(statement: str) -> bool:
    """A statement of ``WorkLedger.record_call`` (one call's receipt)."""
    return (
        "INSERT INTO cost_ledger" in statement
        or (
            "FROM processing_state" in statement
            and "FOR UPDATE" in statement
            and "attempts" in statement
            and "target_kind" in statement
        )
        or statement.startswith("SET LOCAL statement_timeout")
        or statement.startswith("SET LOCAL idle_in_transaction_session_timeout")
    )


def test_nomination_plans_use_the_indexes(database_engine: Engine) -> None:
    """EXPLAIN on a representative batch: both GIN indexes and HNSW, no
    sequential scan on aliases or entities."""
    _, profiled = _seed_measured_shape(database_engine)
    world = _World(database_engine)
    world.publish(*profiled)
    sources = profiled[:256]
    with database_engine.begin() as connection:
        connection.execute(text("ANALYZE entities"))
    with database_engine.begin() as connection:
        lemmas = [
            str(row[0])
            for row in connection.execute(
                text(
                    "SELECT DISTINCT normalized_lemma FROM aliases"
                    " WHERE entity_id = ANY(:ids) ORDER BY 1"
                ),
                {"ids": sources},
            )
        ]
        assert len(lemmas) > 500  # every spelling of a full batch
        connection.execute(_SET_NOMINATION_SETTINGS)
        gather_plan = connection.execute(
            text("EXPLAIN (FORMAT JSON) " + str(GATHER_NEIGHBORHOOD_MANY)),
            {"deployment_id": _DEPLOYMENT, "lemmas": lemmas},
        ).scalar_one()
        connection.execute(_SET_NOMINATION_SETTINGS)
        vector_plan = connection.execute(
            text("EXPLAIN (ANALYZE, FORMAT JSON) " + str(_VECTOR_NEIGHBOURS)),
            {
                "deployment_id": _DEPLOYMENT,
                "source_ids": sources[:20],
                "embedding_model": _EMBED_MODEL,
                "input_policy": "entity-profile-v3:dated-history",
                "limit": 6,
                "floor": 0.99,
            },
        ).scalar_one()

    def nodes(plan: Any) -> list[dict[str, Any]]:
        found = [plan]
        for child in plan.get("Plans", ()):
            found.extend(nodes(child))
        return found

    gather_nodes = nodes(gather_plan[0]["Plan"])
    index_names = {node.get("Index Name") for node in gather_nodes}
    assert "ix_aliases_lemma_trgm" in index_names
    assert "ix_aliases_lemma_dm" in index_names
    assert not any(
        node["Node Type"] == "Seq Scan"
        and node.get("Relation Name") in {"aliases", "entities"}
        for node in gather_nodes
    ), [
        (n["Node Type"], n.get("Relation Name"), n.get("Index Name"))
        for n in gather_nodes
    ]
    vector_nodes = nodes(vector_plan[0]["Plan"])
    hnsw = [
        node
        for node in vector_nodes
        if node.get("Index Name") == "ix_entities_embedding_hnsw"
    ]
    assert hnsw
    # A root with no neighbour above the floor stops after k + 1 index rows.
    assert all(node["Actual Rows"] <= 6 for node in hnsw)
    # ... because the floor is applied outside the lateral limit: no node at
    # or under the Limit above the HNSW scan applies the ">=" floor (only the
    # cheap equality filters sit there), and a node above that Limit does.

    def limit_paths(plan: Any, path: list[dict[str, Any]]) -> list[list[Any]]:
        here = [*path, plan]
        if plan.get("Index Name") == "ix_entities_embedding_hnsw":
            return [here]
        return [
            found
            for child in plan.get("Plans", ())
            for found in limit_paths(child, here)
        ]

    for path in limit_paths(vector_plan[0]["Plan"], []):
        limit_at = max(
            index for index, node in enumerate(path) if node["Node Type"] == "Limit"
        )
        inside = nodes(path[limit_at])
        assert not any(">=" in str(node.get("Filter", "")) for node in inside), [
            (n["Node Type"], n.get("Filter")) for n in inside
        ]
        outside = path[:limit_at]
        assert any(
            ">=" in str(node.get("Filter", "")) + str(node.get("Join Filter", ""))
            for node in outside
        ), [(n["Node Type"], n.get("Filter"), n.get("Join Filter")) for n in outside]
    assert not any(
        node["Node Type"] == "Seq Scan" and node.get("Relation Name") == "entities"
        for node in vector_nodes
    )


def test_timestamps_are_utc(database_engine: Engine) -> None:
    """Sanity: the slot start is aligned to the interval."""
    world = _World(database_engine)
    world.entity("Caroline")
    world.publish()
    (slot,) = world.slots()
    assert slot.timestamp() % _HOUR == 0
    assert slot - world.db_now() <= timedelta(seconds=_HOUR)


# --- review round: revalidation, deadlines, metering, isolation ------------------


def _verdicts_on_current_state(
    *,
    engine: Engine,
    job: IdentityConvergence,
    keys: list[tuple[UUID, UUID]],
    choice: str,
) -> tuple[dict[UUID, Any], list[_Verdict]]:
    """Verdicts as a run would carry them after asking on the published state."""
    root_ids = sorted({node for key in keys for node in key}, key=lambda v: v.int)
    with engine.connect() as connection:
        roots = _load_roots(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            root_ids=root_ids,
            embedding_model=_EMBED_MODEL,
        )
        aliases = _load_closure_aliases(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            roots=roots,
            root_ids=root_ids,
        )
    probabilities = {"same": 0.02, "different": 0.02, "insufficient": 0.02}
    probabilities[choice] = 0.96
    answer = PairAnswer(
        choice=choice,
        p_same=probabilities["same"],
        p_different=probabilities["different"],
        p_insufficient=probabilities["insufficient"],
        confidence=0.96,
    )
    return roots, [
        _Verdict(
            low=low,
            high=high,
            low_profile_hash=str(roots[low].profile_hash),
            high_profile_hash=str(roots[high].profile_hash),
            served_model="typesafe/jev-test",
            key_hash=job._key_hash(  # pyright: ignore[reportPrivateUsage]
                key=(low, high), roots=roots
            ),
            state_hash=job._decision_state(  # pyright: ignore[reportPrivateUsage]
                key=(low, high), roots=roots, aliases=aliases
            ),
            answer=answer,
            nominated_by=("spelling",),
        )
        for low, high in keys
    ]


def _apply_verdicts(
    *,
    engine: Engine,
    job: IdentityConvergence,
    verdicts: list[_Verdict],
    roots: dict[UUID, Any],
    state: _RunState | None = None,
    observed: dict[tuple[UUID, UUID], Any] | None = None,
) -> frozenset[tuple[UUID, UUID]]:
    """One batch apply statement in its own transaction; the pairs written."""
    with engine.begin() as connection:
        written = job._apply(  # pyright: ignore[reportPrivateUsage]
            connection=connection,
            deployment_id=_DEPLOYMENT,
            verdicts=verdicts,
            observed=observed or {(v.low, v.high): None for v in verdicts},
            roots=roots,
            blocked_by={},
            state=state
            or _RunState(
                report=IdentityRunReport(), meter=NoopCostMeter(), deadline=0.0
            ),
        )
    return frozenset(written)


def _wait_for_a_lock_wait(engine: Engine) -> None:
    """Return once some backend waits for a lock (no timing assumption)."""
    limit = time.monotonic() + 30.0
    while time.monotonic() < limit:
        with engine.connect() as connection:
            if connection.execute(
                text("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted)")
            ).scalar_one():
                return
        time.sleep(0.02)
    raise AssertionError("no backend started waiting for a lock")


def _add_observation(engine: Engine, entity_id: UUID, statement: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:o, :d, :e, :s, 4, 'd166')"
            ),
            {"o": uuid4(), "d": _DEPLOYMENT, "e": entity_id, "s": statement},
        )


def _count(engine: Engine, sql: str) -> int:
    with engine.connect() as connection:
        return int(connection.execute(text(sql)).scalar_one())


@pytest.mark.parametrize("choice", ["different", "same"])
def test_profile_republished_while_jev_answers_writes_no_outcome(
    database_engine: Engine, choice: str
) -> None:
    """§8.1: a profile republished while Jev answers makes the answer stale. The
    batch write re-reads both roots under its lock and writes no verdict, no
    cannot-link and no proposal; both requests stay, with no backoff, and the
    next run decides the new profile."""
    world = _World(database_engine, auto_merge_enabled=False)
    caroline = world.entity("Caroline")
    carolina = world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer(choice, 0.97))
    republished: list[bool] = []

    def republish(left: str, right: str) -> None:
        del left, right
        if not republished:
            republished.append(True)
            _add_observation(database_engine, caroline, "Caroline paints landscapes")
            world.publish(caroline)

    world.script.side_effect = republish
    world.run()
    assert republished
    assert _count(database_engine, "SELECT count(*) FROM identity_pair_verdicts") == 0
    assert _count(database_engine, "SELECT count(*) FROM resolution_exclusions") == 0
    assert world.proposals() == []
    requests = world.requests()
    assert {caroline, carolina} <= set(requests)
    assert all(row["failed_attempts"] == 0 for row in requests.values())
    world.script.side_effect = None
    world.run()
    assert _count(database_engine, "SELECT count(*) FROM identity_pair_verdicts") == 1
    if choice == "different":
        assert (
            _count(database_engine, "SELECT count(*) FROM resolution_exclusions") == 1
        )
    else:
        assert len(world.proposals()) == 1
    assert world.requests() == {}


def test_a_slower_proposal_never_closes_a_newer_pending_one(
    database_engine: Engine,
) -> None:
    """§8.3: a new proposal closes only older pending proposals of its pair."""
    world = _World(database_engine, auto_merge_enabled=False)
    caroline = world.entity("Caroline")
    carolina = world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.99))
    low, high = sorted((caroline, carolina), key=lambda value: value.int)
    older, newer = uuid4(), uuid4()
    with database_engine.begin() as connection:
        for review_id, offset in ((older, "-1 hour"), (newer, "1 hour")):
            connection.execute(
                text(
                    "INSERT INTO review_queue (review_id, deployment_id, item_kind,"
                    " candidate, blast_radius, confidence, expected_impact,"
                    " created_at) VALUES (:r, :d, 'merge_cluster', CAST(:c AS jsonb),"
                    " 1, 0.97, 0.03, now() + CAST(:o AS interval))"
                ),
                {
                    "r": review_id,
                    "d": _DEPLOYMENT,
                    "o": offset,
                    "c": (
                        f'{{"origin": "identity_pair", "survivor_id": "{low}",'
                        f' "absorbed_ids": ["{high}"], "p_same": 0.97,'
                        ' "blocked_by": "auto_merge_disabled"}'
                    ),
                },
            )
    world.run()
    pending = {row["review_id"] for row in world.proposals()}
    assert newer in pending  # written later than this run's proposal: kept
    assert older not in pending
    assert len(pending) == 2
    (closed,) = world.proposals(status="auto_resolved")
    assert closed["review_id"] == older


def test_a_verdict_replaced_between_batch_and_merge_skips_the_merge(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§8.2 step 2: the merge proceeds only while the pair's verdict row is the
    one the merge phase read. An overlapping run that rewrote it in between
    makes the merge skip: no merge, the requests stay, and a later run merges
    on the row it reads."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    carolina = world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.99))
    original = IdentityConvergence._merge_pair  # pyright: ignore[reportPrivateUsage]
    rewritten: list[bool] = []

    def merge_after_a_rewrite(self: IdentityConvergence, **kwargs: Any) -> Any:
        if not rewritten:
            rewritten.append(True)
            with database_engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE identity_pair_verdicts"
                        " SET decided_at = decided_at + interval '1 second'"
                    )
                )
        return original(self, **kwargs)

    monkeypatch.setattr(IdentityConvergence, "_merge_pair", merge_after_a_rewrite)
    world.run()
    assert rewritten and world.merges() == []
    requests = world.requests()
    assert {caroline, carolina} <= set(requests)
    assert all(row["failed_attempts"] == 0 for row in requests.values())
    world.run()
    assert len(world.merges()) == 1


class _Clock:
    """A monotonic clock the Jev double advances."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now


def test_jev_asking_stops_at_the_run_deadline(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§4.2: no call is submitted after the run budget; unasked pairs keep their
    requests without failure or backoff, and the next run asks only them."""
    from rememberstack.spine import identity_convergence as module

    clock = _Clock()
    monkeypatch.setattr(module, "time", clock)
    world = _World(
        database_engine, auto_merge_enabled=False, jev_concurrency=1, run_budget_s=25.0
    )
    fragments = [world.entity(f"Caroline {n}", aliases=("Caroline",)) for n in range(4)]
    world.publish()

    def tick(left: str, right: str) -> None:
        del left, right
        clock.now += 10.0  # every answer takes ten seconds

    world.script.side_effect = tick
    report = world.run()
    assert report.stopped_early is True
    assert len(world.jev.calls) == 3  # at 0, 10 and 20 s; none at 30 s
    assert report.pairs_asked == 3
    assert _count(database_engine, "SELECT count(*) FROM identity_pair_verdicts") == 3
    with database_engine.connect() as connection:
        asked = {
            frozenset((UUID(str(low)), UUID(str(high))))
            for low, high in connection.execute(
                text("SELECT entity_id_low, entity_id_high FROM identity_pair_verdicts")
            )
        }
    unasked = {
        frozenset((x, y)) for x in fragments for y in fragments if x != y
    } - asked
    assert len(unasked) == 3
    requests = world.requests()
    assert {node for pair in unasked for node in pair} <= set(requests)
    assert all(row["failed_attempts"] == 0 for row in requests.values())
    assert all(row["retry_after"] <= world.db_now() for row in requests.values())
    clock.now = 0.0
    world.script.side_effect = None
    world.run()
    assert len(world.jev.calls) == 6
    assert _count(database_engine, "SELECT count(*) FROM identity_pair_verdicts") == 6
    assert world.requests() == {}


def _claimable_slot(engine: Engine) -> None:
    """Enqueue the current cadence slot, so the ledger can claim it now."""
    with engine.begin() as connection:
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        enqueue_identity_slot_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            interval_s=_HOUR,
            slot=next_slot(now_epoch_s=now.timestamp(), interval_s=_HOUR) - 1,
        )


def _worker_run(world: _World, job: IdentityConvergence | None = None) -> Any:
    from rememberstack.model import PipelineStage
    from rememberstack.spine import WorkLedger
    from rememberstack.spine import WorkLedgerSettings
    from rememberstack.workers import ConvergeIdentitiesHandler
    from rememberstack.workers import HandlerRegistry
    from rememberstack.workers import Worker

    registry = HandlerRegistry()
    job = job or world.job()
    registry.register(
        stage=PipelineStage.CONVERGE_IDENTITIES,
        handler=ConvergeIdentitiesHandler(build=lambda: job),
    )
    ledger = WorkLedger(engine=world.engine, settings=WorkLedgerSettings())
    return Worker(ledger=ledger, registry=registry).run_one(
        deployment_id=_DEPLOYMENT, stage=PipelineStage.CONVERGE_IDENTITIES, lane=None
    )


def test_every_jev_invocation_has_its_own_ledger_receipt(
    database_engine: Engine,
) -> None:
    """§7.3: within one work attempt a pair re-asked on a changed decision
    state (a profile republished while batch 1 waited for Jev) and both orders
    of a pair are distinct receipts on the real work ledger; none is silently
    deduplicated."""
    world = _World(database_engine, batch_entities=1, ask_both_orders=True)
    caroline = world.entity("Caroline")
    world.publish(caroline)
    carolina = world.entity("Carolina")
    world.publish(carolina)
    world.script.set("Caroline", "Carolina", _answer("same", 0.99))
    republished: list[bool] = []

    def republish(left: str, right: str) -> None:
        del left, right
        if not republished:  # batch 1 asked; the profile changes before batch 2
            republished.append(True)
            _add_observation(database_engine, caroline, "Caroline adopted a dog")
            world.publish(caroline)

    world.script.side_effect = republish
    world.clear_slots()
    _claimable_slot(database_engine)
    result = _worker_run(world)
    assert str(result.outcome) == "succeeded", result
    assert len(world.jev.calls) == 4  # two orders, asked in two batches
    with database_engine.connect() as connection:
        keys = list(
            connection.execute(
                text(
                    "SELECT call_key FROM cost_ledger WHERE processing_id = :p"
                    " AND tier = 'identity_pair_jev'"
                ),
                {"p": result.processing_id},
            ).scalars()
        )
    assert len(keys) == 4 and len(set(keys)) == 4
    assert sorted(key.rsplit(":", 1)[1] for key in keys) == ["ab", "ab", "ba", "ba"]
    assert len({key.split(":")[3] for key in keys}) == 2  # two verdict keys
    assert len({key.split(":")[4] for key in keys}) == 2  # two decision states


def test_an_accounting_error_propagates_after_writing_received_answers(
    database_engine: Engine,
) -> None:
    """§7.3: a paid answer without accounting is not turned into backoff: the
    answers already received are written, then the error reaches the worker
    boundary, which dead-letters the slot as non-retryable."""
    from rememberstack.model import ProviderAccountingError

    world = _World(database_engine, auto_merge_enabled=False, jev_concurrency=8)
    world.entity("Caroline")
    world.entity("Carolina")
    nate = world.entity("Nate")
    nathan = world.entity("Nathan")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("different", 0.95))
    world.script.set("Nate", "Nathan", ProviderAccountingError("usage missing"))
    world.clear_slots()
    _claimable_slot(database_engine)
    result = _worker_run(world)
    assert str(result.outcome) == "dead_lettered", result
    with database_engine.connect() as connection:
        status = connection.execute(
            text("SELECT status::text FROM processing_state WHERE processing_id = :p"),
            {"p": result.processing_id},
        ).scalar_one()
        receipts = connection.execute(
            text("SELECT count(*) FROM cost_ledger WHERE processing_id = :p"),
            {"p": result.processing_id},
        ).scalar_one()
    assert status == "dead_letter"
    assert receipts == 1  # the answered call; the unaccounted one has no usage
    assert _count(database_engine, "SELECT count(*) FROM identity_pair_verdicts") == 1
    assert _count(database_engine, "SELECT count(*) FROM resolution_exclusions") == 1
    requests = world.requests()
    for entity_id in (nate, nathan):
        assert requests[entity_id]["failed_attempts"] == 0
        assert requests[entity_id]["last_error_code"] is None


def test_final_check_reads_a_newer_snapshot_under_a_repeatable_read_engine(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§4.1: the final check runs at READ COMMITTED whatever the engine says.

    The in-flight statement takes its snapshot, then (held at a gate) reads
    ``pg_locks`` only after the writer committed and released its lock. Only
    a newer snapshot for the second statement then sees the request.
    """
    from rememberstack.spine import identity_convergence as module

    world = _World(database_engine)
    caroline = world.entity("Caroline")
    world.publish()
    world.run()
    world.clear_slots()
    with database_engine.begin() as connection:
        connection.execute(text("DELETE FROM identity_check_requests"))
    gate = 166_007
    monkeypatch.setattr(
        module,
        "_WRITERS_IN_FLIGHT",
        text(
            "SELECT EXISTS ("
            " SELECT 1 FROM pg_locks WHERE locktype = 'transactionid'"
            " AND mode = 'ExclusiveLock' AND granted"
            " AND pid IS DISTINCT FROM pg_backend_pid())"
            f" FROM (SELECT pg_advisory_xact_lock_shared({gate})) AS gate"
        ),
    )
    repeatable = create_engine(database_engine.url, isolation_level="REPEATABLE READ")
    job = IdentityConvergence(
        engine=repeatable,
        systemone=world.jev,
        model="jev-1.14",
        wire_model="typesafe/jev-1.14",
        profile_refresher=world.refresher(),
        embedding_model=_EMBED_MODEL,
        settings=world.settings,
    )
    try:
        with database_engine.connect() as holder:
            holder.execute(text(f"SELECT pg_advisory_lock({gate})"))
            holder.commit()
            with database_engine.connect() as writer:
                writer.execute(
                    text(
                        "INSERT INTO identity_check_requests (deployment_id, entity_id)"
                        " VALUES (:d, :e)"
                    ),
                    {"d": _DEPLOYMENT, "e": caroline},
                )
                with ThreadPoolExecutor(max_workers=1) as pool:
                    enqueued = pool.submit(job.final_check, deployment_id=_DEPLOYMENT)
                    _wait_for_a_lock_wait(database_engine)
                    writer.commit()
                    holder.execute(text(f"SELECT pg_advisory_unlock({gate})"))
                    holder.commit()
                    slot = enqueued.result(timeout=60)
    finally:
        repeatable.dispose()
    now = world.db_now()
    assert slot == datetime.fromtimestamp(
        next_slot(now_epoch_s=now.timestamp(), interval_s=_HOUR) * _HOUR, tz=now.tzinfo
    )
    assert world.slots() == [slot]


def test_vector_nomination_caps_tied_neighbours(database_engine: Engine) -> None:
    """§5 step 2: with more than k + 1 identical vectors each source keeps k."""
    shared = _unit(key="", basis=(1.0, 0.0))
    names = ("Ash", "Birch", "Cedar", "Elm", "Fir", "Hazel", "Larch", "Oak")
    world = _World(
        database_engine,
        vectors={name: shared for name in names},
        name_candidates=0,
        vector_candidates=2,
    )
    sources = tuple(world.entity(name) for name in names)
    world.publish()
    job = world.job()
    for source in sources:
        _, pairs = job._nominate(  # pyright: ignore[reportPrivateUsage]
            deployment_id=_DEPLOYMENT, sources={source: frozenset()}
        )
        assert len(pairs) == 2, source
        assert all(pair.nominated_by == {"vector"} for pair in pairs.values())


def test_linking_facts_come_only_from_published_salient_facts(
    database_engine: Engine,
) -> None:
    """§7.1: linking facts are the salient relations of either profile that
    reach the other root's closure, as published (with their time windows);
    a relation outside both salient sets never reaches Jev."""
    world = _World(database_engine)
    caroline = world.entity("Caroline", facts=_strong_facts("Caroline"), evidence=5)
    carolina = world.entity("Carolina", facts=_strong_facts("Carolina"), evidence=5)
    with database_engine.begin() as connection:
        for predicate, valid_from, valid_until, precision, count in (
            (
                "works_for",
                "now() - interval '2 years'",
                "now() - interval '1 year'",
                "instant",
                9,
            ),
            (
                "founded",
                "now() + interval '1 year'",
                "now() + interval '2 years'",
                "instant",
                8,
            ),
            ("member_of", "now() - interval '1 year'", "NULL", "open", 7),
            ("related_to", "NULL", "NULL", "unknown", 1),
        ):
            windowed = precision != "unknown"
            connection.execute(
                text(
                    "INSERT INTO relations (relation_id, deployment_id,"
                    " subject_entity_id, predicate, object_entity_id, evidence_count,"
                    " valid_from, valid_until, valid_precision, window_claim_ids,"
                    " normalizer_version)"
                    f" VALUES (:r, :d, :s, :p, :o, :c, {valid_from}, {valid_until},"
                    " CAST(:precision AS claim_valid_precision),"
                    f" {'ARRAY[gen_random_uuid()]' if windowed else 'ARRAY[]::uuid[]'},"
                    " 'd166')"
                ),
                {
                    "r": uuid4(),
                    "d": _DEPLOYMENT,
                    "s": caroline,
                    "o": carolina,
                    "p": predicate,
                    "c": count,
                    "precision": precision,
                },
            )
    world.publish()
    world.run()
    (call,) = world.jev.calls
    linking = call.state["facts_linking_a_and_b"]
    assert len(linking) == 3
    assert any("works for" in fact for fact in linking)
    assert any("founded" in fact for fact in linking)
    assert any("is a member of" in fact for fact in linking)
    assert not any("is related to" in fact for fact in linking)  # not salient
    published = [*call.state["entity_a"]["facts"], *call.state["entity_b"]["facts"]]
    assert all(fact in published for fact in linking)


def test_hub_count_stops_early_per_member(database_engine: Engine) -> None:
    """§8.2 rule 3: each member reads at most cap + 1 documents in index order."""
    from rememberstack.spine.identity_convergence import _COUNT_CLOSURE_DOCUMENTS

    world = _World(database_engine)
    members = [world.entity(f"Melanie {n}") for n in range(4)]
    for member in members:
        world.bind_documents(member, 120)
    with database_engine.begin() as connection:
        connection.execute(text("ANALYZE document_entity_bindings"))
        params = {"deployment_id": _DEPLOYMENT, "member_ids": members, "limit": 4}
        assert connection.execute(_COUNT_CLOSURE_DOCUMENTS, params).scalar_one() == 4
        plan = connection.execute(
            text("EXPLAIN (ANALYZE, FORMAT JSON) " + str(_COUNT_CLOSURE_DOCUMENTS)),
            params,
        ).scalar_one()

    def nodes(node: Any, depth: int = 0) -> list[tuple[int, dict[str, Any]]]:
        found = [(depth, node)]
        for child in node.get("Plans", ()):
            found.extend(nodes(child, depth + 1))
        return found

    flat = nodes(plan[0]["Plan"])
    scans = [
        node
        for _, node in flat
        if str(node.get("Index Name", "")).startswith(
            "ix_document_entity_bindings_entity"
        )
    ]
    assert scans, [(node["Node Type"], node.get("Index Name")) for _, node in flat]
    limits = [node for _, node in flat if node["Node Type"] == "Limit"]
    # the outer cap and one per-member limit, executed once per member
    assert any(
        node.get("Actual Loops", 1) >= 1 and node["Actual Rows"] <= 4 for node in limits
    )
    per_member = [node for node in limits if node.get("Actual Loops", 1) > 1]
    assert per_member, limits
    read = sum(node["Actual Rows"] * node.get("Actual Loops", 1) for node in scans)
    assert read < 4 * 120 / 2, read  # far fewer than every membership row


def test_gather_matches_a_per_lemma_oracle(database_engine: Engine) -> None:
    """D164's indexed gather, projected to (lemma, root, best similarity), equals
    a straightforward per-lemma query, under a session threshold of 0.8."""
    from rememberstack.spine.identity_merges import GATHER_NEIGHBORHOOD_MANY

    world = _World(database_engine)
    spellings = {
        "anchor": "abcdefghij",
        "near": "abcdefxxxx",
        "low": "abcxxxxxxx",
        "exact_a": "abcdefghijkl",
        "exact_b": "abcdefmnopqr",  # similarity exactly 0.3 with exact_a
        "schmidt": "schmidt",
        "shmit": "shmit",  # phonetic-only match for schmidt
        "katherine": "katherine",
        "catherine": "catherine",
        "cafe": "café",
        "short": "al",
    }
    ids = {label: world.entity(text_, key=label) for label, text_ in spellings.items()}
    # multi-hop redirect: leaf -> mid -> root
    root = world.entity("Root Target", key="root")
    mid = world.entity("Mid Alias", key="mid", aliases=("leaf token",))
    leaf = world.entity("Leaf Token", key="leaf")  # its own spelling: leaf token
    world.merge_member(root, mid)
    world.merge_member(mid, leaf)
    # a redirect ending at a retired terminal, and a redirect cycle
    retired = world.entity("Leaf Token Retired", key="retired", aliases=("leaf token",))
    dead_end = world.entity("Leaf Token Gone", key="gone", aliases=("leaf token",))
    cycle_a = world.entity("Leaf Token Cycle A", key="cycle-a", aliases=("leaf token",))
    cycle_b = world.entity("Leaf Token Cycle B", key="cycle-b", aliases=("leaf token",))
    with database_engine.begin() as connection:
        connection.execute(
            text("UPDATE entities SET status = 'retired' WHERE entity_id = :e"),
            {"e": retired},
        )
        for member, target in (
            (dead_end, retired),
            (cycle_a, cycle_b),
            (cycle_b, cycle_a),
        ):
            connection.execute(
                text(
                    "UPDATE entities SET status = 'merged', merged_into = :t"
                    " WHERE entity_id = :e"
                ),
                {"e": member, "t": target},
            )
        checks = connection.execute(
            text(
                "SELECT similarity('abcdefghijkl', 'abcdefmnopqr') = 0.3::real,"
                " daitch_mokotoff('abcdefghijkl') && daitch_mokotoff('abcdefmnopqr'),"
                " similarity('schmidt', 'shmit') < 0.3,"
                " daitch_mokotoff('schmidt') && daitch_mokotoff('shmit')"
            )
        ).one()
    assert tuple(checks) == (True, False, True, True)
    lemmas: list[str | None] = [
        *sorted(set(spellings.values())),
        "abcdexxxxx",
        "leaf token",
        "",
        "   ",
        None,
    ]
    oracle_sql = text(
        """
        WITH RECURSIVE matched AS (
          SELECT entity_id, similarity(normalized_lemma, :lemma) AS similarity
          FROM aliases
          WHERE deployment_id = :deployment_id
            AND (similarity(normalized_lemma, :lemma) >= 0.3
                 OR daitch_mokotoff(normalized_lemma) && daitch_mokotoff(:lemma))
        ), up(origin_id, entity_id, status, merged_into, path) AS (
          SELECT e.entity_id, e.entity_id, e.status, e.merged_into, ARRAY[e.entity_id]
          FROM entities e
          WHERE e.deployment_id = :deployment_id
            AND e.entity_id IN (SELECT entity_id FROM matched)
          UNION ALL
          SELECT up.origin_id, p.entity_id, p.status, p.merged_into,
                 up.path || p.entity_id
          FROM up JOIN entities p
            ON p.deployment_id = :deployment_id AND p.entity_id = up.merged_into
          WHERE up.status = 'merged' AND NOT p.entity_id = ANY(up.path)
        )
        SELECT up.entity_id, max(matched.similarity)
        FROM matched
        JOIN entities origin
          ON origin.deployment_id = :deployment_id
         AND origin.entity_id = matched.entity_id
         AND origin.status IN ('active', 'merged')
        JOIN up ON up.origin_id = matched.entity_id AND up.status = 'active'
        GROUP BY up.entity_id
        """
    )
    with database_engine.connect() as connection:
        connection.execute(text("SET pg_trgm.similarity_threshold = 0.8"))
        connection.commit()
        oracle = {
            (lemma, UUID(str(root_id)), float(similarity))
            for lemma in lemmas
            if lemma is not None
            for root_id, similarity in connection.execute(
                oracle_sql, {"deployment_id": _DEPLOYMENT, "lemma": lemma}
            )
        }
        connection.commit()
        with connection.begin():
            connection.execute(_SET_NOMINATION_SETTINGS)
            gathered = {
                (str(lemma), UUID(str(root_id)), float(similarity))
                for lemma, root_id, similarity in connection.execute(
                    GATHER_NEIGHBORHOOD_MANY,
                    {"deployment_id": _DEPLOYMENT, "lemmas": lemmas},
                )
            }
        threshold = connection.execute(
            text("SHOW pg_trgm.similarity_threshold")
        ).scalar_one()
        connection.execute(text("RESET pg_trgm.similarity_threshold"))
        connection.commit()
    assert float(threshold) == pytest.approx(0.8)  # the pin was transaction-local
    assert gathered == oracle
    by_lemma: dict[str, set[UUID]] = {}
    for lemma, root_id, _ in gathered:
        by_lemma.setdefault(lemma, set()).add(root_id)
    assert {ids["exact_a"], ids["exact_b"]} <= by_lemma["abcdefghijkl"]
    assert ids["shmit"] in by_lemma["schmidt"]
    assert by_lemma["leaf token"] == {root}  # retired terminal and cycle excluded
    assert "" not in by_lemma and "   " not in by_lemma
    with database_engine.begin() as connection:
        connection.execute(text("ANALYZE aliases"))


def test_probabilities_round_trip_at_the_thresholds(database_engine: Engine) -> None:
    """§6: stored probabilities compare exactly as the fresh answer did."""
    world = _World(
        database_engine,
        auto_merge_enabled=False,
        merge_threshold=0.95000000005,
        different_threshold=0.90000000005,
    )
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    nate = world.entity("Nate")
    world.entity("Nathan")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.9500000001))
    world.script.set("Nate", "Nathan", _answer("different", 0.9000000001))
    first = world.run()
    assert (first.merge_worthy, first.different) == (1, 1)
    with database_engine.connect() as connection:
        stored = {
            str(choice): (float(p_same), float(p_different))
            for choice, p_same, p_different in connection.execute(
                text("SELECT choice, p_same, p_different FROM identity_pair_verdicts")
            )
        }
    assert stored["same"][0] == 0.9500000001
    assert stored["different"][1] == 0.9000000001
    calls = len(world.jev.calls)
    with database_engine.begin() as connection:
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=(caroline, nate),
            interval_s=_HOUR,
        )
    again = world.run()
    assert len(world.jev.calls) == calls  # cached
    assert again.merge_worthy == 1  # the reloaded p_same still qualifies


def test_the_hold_reads_the_stored_facts_layer(database_engine: Engine) -> None:
    """§10: the operations command's hold check reads the same stored
    configuration the ledger claim does."""
    from rememberstack.model import PipelineStage
    from rememberstack.spine import WorkLedger
    from rememberstack.spine import WorkLedgerSettings
    from rememberstack.spine.identity_convergence import identity_convergence_held

    world = _World(database_engine)
    world.entity("Caroline")
    world.publish()
    assert not identity_convergence_held(
        engine=database_engine, deployment_id=_DEPLOYMENT
    )
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO deployment_processing_layers (deployment_id,"
                " claims_enabled, facts_enabled, changed_at)"
                " VALUES (:d, true, false, now())"
            ),
            {"d": _DEPLOYMENT},
        )
    try:
        assert identity_convergence_held(
            engine=database_engine, deployment_id=_DEPLOYMENT
        )
        _claimable_slot(database_engine)
        ledger = WorkLedger(engine=database_engine, settings=WorkLedgerSettings())
        assert (
            ledger.claim_one(
                deployment_id=_DEPLOYMENT,
                stage=PipelineStage.CONVERGE_IDENTITIES,
                lane=None,
            )
            is None
        )
    finally:
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "DELETE FROM deployment_processing_layers WHERE deployment_id = :d"
                ),
                {"d": _DEPLOYMENT},
            )


# --- review round 2: superseded answers, the epoch, forget, attestation ----------


def test_a_delayed_answer_never_replaces_a_verdict_written_since(
    database_engine: Engine,
) -> None:
    """§6: run 1 asks; while it waits for Jev, run 2 asks the same pair and
    writes insufficient; run 1's delayed different then writes nothing: no
    cannot-link, and run 2's verdict stays."""
    world = _World(database_engine, auto_merge_enabled=False)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    calls = {"n": 0}
    inner: list[Any] = []

    def script(state: Mapping[str, Any]) -> ScriptedAnswer:
        del state
        calls["n"] += 1
        if calls["n"] == 1:
            inner.append(world.run())  # run 2, while run 1 waits for Jev
            return _answer("different", 0.97)
        return _answer("insufficient", 0.8)

    world.jev = RecordingSystemOne(script=script)
    outer = world.run()
    assert calls["n"] == 2
    assert inner[0].no_action == 1
    assert outer.different == 0  # the superseded answer reached no outcome
    assert _count(database_engine, "SELECT count(*) FROM resolution_exclusions") == 0
    with database_engine.connect() as connection:
        choice = connection.execute(
            text("SELECT choice FROM identity_pair_verdicts")
        ).scalar_one()
    assert choice == "insufficient"
    assert caroline not in world.requests()  # run 2 completed the check


def _review_merge(
    engine: Engine, *, survivor: UUID, absorbed: UUID, refresher: Any = None
) -> None:
    """A human merge decided through the review queue."""
    review_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO review_queue (review_id, deployment_id, item_kind,"
                " candidate, blast_radius, confidence, expected_impact)"
                " VALUES (:r, :d, 'merge_cluster', CAST(:c AS jsonb), 1, 0.5, 0.5)"
            ),
            {
                "r": review_id,
                "d": _DEPLOYMENT,
                "c": f'{{"survivor_id": "{survivor}", "absorbed_ids": ["{absorbed}"]}}',
            },
        )
    ReviewQueue(
        identity_interval_s=_HOUR,
        engine=engine,
        profile_refresher=refresher or RecordingProfileRefresher(),
    ).decide_merge(
        deployment_id=_DEPLOYMENT, review_id=review_id, verdict="merge", reviewer="t"
    )


class _Pause:
    """Hold one thread's transaction at the first statement containing a marker."""

    def __init__(self, engine: Engine, *, marker: str, after: bool) -> None:
        self.engine = engine
        self.marker = marker
        self.reached = threading.Event()
        self.release = threading.Event()
        self.thread: int | None = None
        self._hook = "after_cursor_execute" if after else "before_cursor_execute"

    def __enter__(self) -> _Pause:
        event.listen(self.engine, self._hook, self._on_statement)
        return self

    def __exit__(self, *_: object) -> None:
        self.release.set()
        event.remove(self.engine, self._hook, self._on_statement)

    def _on_statement(self, conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        del conn, cursor, args
        if (
            threading.get_ident() == self.thread
            and self.marker in statement
            and not self.reached.is_set()
        ):
            self.reached.set()
            assert self.release.wait(60)


def test_a_human_merge_serializes_with_the_batch_write(database_engine: Engine) -> None:
    """§12: the apply statement holds both roots ``FOR SHARE``. A human merge
    attempted after it waits until it commits; a merge that commits before it
    is seen by its root lock, and the pair whose root was absorbed gets no
    verdict and no cannot-link."""
    world = _World(database_engine, auto_merge_enabled=False)
    a = world.entity("Caroline")
    b = world.entity("Carolina")
    d = world.entity("Caroline D")
    c = world.entity("Root Person")
    world.publish()
    job = world.job()

    def write(keys: list[tuple[UUID, UUID]], pause: _Pause) -> frozenset[Any]:
        pause.thread = threading.get_ident()
        roots, verdicts = _verdicts_on_current_state(
            engine=database_engine, job=job, keys=keys, choice="different"
        )
        return _apply_verdicts(
            engine=database_engine, job=job, verdicts=verdicts, roots=roots
        )

    # 1. Paused after its apply statement, the write holds both roots: the
    # merge waits.
    first = canonical_pair(a, b)
    with (
        _Pause(database_engine, marker="FOR SHARE OF root", after=True) as pause,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        written = pool.submit(write, [first], pause)
        assert pause.reached.wait(60)
        merged = pool.submit(_review_merge, database_engine, survivor=c, absorbed=b)
        _wait_for_a_lock_wait(database_engine)
        assert not merged.done()
        assert world.root_of(b) == b  # the merge cannot commit under the write
        pause.release.set()
        assert written.result(timeout=60) == frozenset({first})
        merged.result(timeout=60)
    assert world.root_of(b) == c

    # 2. A merge that commits before the apply statement: no outcome.
    second = canonical_pair(a, d)
    with (
        _Pause(database_engine, marker="FOR SHARE OF root", after=False) as pause,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        written = pool.submit(write, [second], pause)
        assert pause.reached.wait(60)
        _review_merge(database_engine, survivor=c, absorbed=d)
        pause.release.set()
        assert written.result(timeout=60) == frozenset()
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM identity_pair_verdicts"
                    " WHERE entity_id_low = :low AND entity_id_high = :high"
                ),
                {"low": second[0], "high": second[1]},
            ).scalar_one()
            == 0
        )
        excluded = {
            frozenset((UUID(str(low)), UUID(str(high))))
            for low, high in connection.execute(
                text("SELECT entity_id_low, entity_id_high FROM resolution_exclusions")
            )
        }
    assert frozenset(second) not in excluded
    assert frozenset(first) in excluded  # written while b was still a root


def test_forget_scrub_and_cannot_link_upsert_lock_exclusions_in_one_order(
    database_engine: Engine,
) -> None:
    """Two ineffective legacy exclusions (A, B) < (C, D), stored in reverse heap
    order. The cannot-link upsert holds (A, B); the forget scrub then waits for
    it holding nothing, so the upsert's later lock on (C, D) is granted. A plain
    heap-order UPDATE would hold (C, D) first: 40P01."""
    from rememberstack.spine.forget import _SCRUB_EXCLUSION_REASONS

    world = _World(database_engine)
    a, b, c, d = sorted(
        (world.entity(f"Person {index}") for index in range(4)),
        key=lambda value: value.int,
    )
    world.publish()
    job = world.job()
    with database_engine.begin() as connection:
        for low, high in ((c, d), (a, b)):  # heap order: (C, D) first
            connection.execute(
                text(
                    "INSERT INTO resolution_exclusions (deployment_id, entity_id_low,"
                    " entity_id_high, reason, created_by, basis, is_effective)"
                    " VALUES (:d, :l, :h, 'legacy reason', 'auto', 'legacy_binary',"
                    " false)"
                ),
                {"d": _DEPLOYMENT, "l": low, "h": high},
            )

    def upsert(connection: Any, low: UUID, high: UUID) -> int:
        roots, verdicts = _verdicts_on_current_state(
            engine=database_engine, job=job, keys=[(low, high)], choice="different"
        )
        state = _RunState(
            report=IdentityRunReport(), meter=NoopCostMeter(), deadline=0.0
        )
        job._apply(  # pyright: ignore[reportPrivateUsage]
            connection=connection,
            deployment_id=_DEPLOYMENT,
            verdicts=verdicts,
            observed={(low, high): None},
            roots=roots,
            blocked_by={},
            state=state,
        )
        return state.report.cannot_links

    def scrub() -> int:
        with database_engine.begin() as connection:
            return connection.execute(
                _SCRUB_EXCLUSION_REASONS,
                {"deployment_id": _DEPLOYMENT, "resolved_entity_ids": [a, b, c, d]},
            ).rowcount

    with database_engine.connect() as holder:
        holder.execute(text("SET lock_timeout = '20s'"))
        assert upsert(holder, a, b) == 1
        with ThreadPoolExecutor(max_workers=1) as pool:
            scrubbed = pool.submit(scrub)
            _wait_for_a_lock_wait(database_engine)
            assert upsert(holder, c, d) == 1  # granted: the scrub holds nothing
            holder.commit()
            assert scrubbed.result(timeout=60) == 2
    with database_engine.connect() as connection:
        rows = connection.execute(
            text("SELECT basis::text, is_effective, reason FROM resolution_exclusions")
        ).all()
    assert [(basis, effective) for basis, effective, _ in rows] == [
        ("pair_different", True)
    ] * 2


def test_facts_the_published_profile_does_not_attest_are_never_asked(
    database_engine: Engine,
) -> None:
    """§7.1/§4.2: a fact committed before its profile refresh is not shown to
    Jev under the old hash. The stale root is not a source and keeps its
    request, without failure, for its refresh; the pair is left to it, so its
    healthy partner completes."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    _add_observation(database_engine, caroline, "Caroline adopted a dog")
    world.run()
    assert world.jev.calls == []
    requests = world.requests()
    assert set(requests) == {caroline}
    assert requests[caroline]["failed_attempts"] == 0
    world.publish(caroline)  # the refresh publishes the new fact
    world.run()
    (call,) = world.jev.calls
    sides = (call.state["entity_a"], call.state["entity_b"])
    assert any("Caroline adopted a dog" in side["facts"] for side in sides)
    assert world.requests() == {}


def test_a_carried_claim_can_be_the_source(database_engine: Engine) -> None:
    """§7.1 with D153: a current claim of a periodised lineage whose origin
    version is gone but which a live version still carries is eligible, and
    wins the claim_id order over a later live claim."""
    from rememberstack.model import UploadRecord
    from rememberstack.spine.document_catalog import DocumentCatalog

    world = _World(database_engine)
    caroline = world.entity("Caroline", facts=("Caroline attends a support group",))
    other = world.entity("Caroline", key="caroline-2", facts=("Caroline paints",))
    doc_id = uuid5(NAMESPACE_URL, f"d166:{_DEPLOYMENT}:policy/travel")

    def ingest(content: bytes, key: str, start: datetime) -> Any:
        content_hash = hashlib.sha256(content).hexdigest()
        return DocumentCatalog(engine=database_engine).record_upload(
            record=UploadRecord(
                deployment_id=_DEPLOYMENT,
                doc_id=doc_id,
                source_kind="intranet",
                source_ref="policy/travel",
                source_uri="policy/travel",
                title="Travel Policy",
                content_hash=content_hash,
                mime="text/markdown",
                byte_size=len(content),
                raw_uri=f"{doc_id}/{content_hash}/original.md",
                versioning_mode="snapshot",
                version_key=key,
                effective_from=start,
            ),
            convert_component_version="d166-test",
        )

    origin = ingest(b"edition 1", "edition-1", datetime(2024, 1, 1, tzinfo=UTC))
    current = ingest(b"edition 2", "edition-2", datetime(2026, 1, 1, tzinfo=UTC))
    carried, live = sorted((uuid4(), uuid4()), key=lambda value: value.int)
    with database_engine.begin() as connection:
        chunks: dict[UUID, UUID] = {}
        for version in (origin, current):
            representation_id, chunk_id = uuid4(), uuid4()
            chunks[version.version_id] = chunk_id
            connection.execute(
                text(
                    "INSERT INTO document_representations (representation_id,"
                    " deployment_id, version_id, route, status)"
                    " VALUES (:r, :d, :v, 'passthrough', 'ready')"
                ),
                {"r": representation_id, "d": _DEPLOYMENT, "v": version.version_id},
            )
            connection.execute(
                text(
                    "UPDATE document_versions SET status = 'ready',"
                    " current_representation_id = :r WHERE version_id = :v"
                ),
                {"r": representation_id, "v": version.version_id},
            )
            connection.execute(
                text(
                    "INSERT INTO chunks (chunk_id, deployment_id, doc_id, version_id,"
                    " representation_id, ordinal, block_start, block_end,"
                    " chunk_content_hash, extraction_input_hash, char_start,"
                    " char_end, chunker_version) VALUES (:c, :d, :doc, :v, :r, 0, 0,"
                    " 0, 'h', 'h', 0, 8, 'test')"
                ),
                {
                    "c": chunk_id,
                    "d": _DEPLOYMENT,
                    "doc": doc_id,
                    "v": version.version_id,
                    "r": representation_id,
                },
            )
        connection.execute(
            text("UPDATE documents SET current_version_id = :v WHERE doc_id = :doc"),
            {"v": current.version_id, "doc": doc_id},
        )
        connection.execute(
            text(
                "INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id,"
                " claim_text, source_span, char_start, char_end, anchor_ok,"
                " window_membership_ok, extractor_version)"
                " VALUES (:c, :d, :doc, :chunk, :t, :t, 0, 1, true, true, 'd166')"
            ),
            {
                "c": carried,
                "d": _DEPLOYMENT,
                "doc": doc_id,
                "chunk": chunks[origin.version_id],
                "t": "Caroline joined the support group in 2024",
            },
        )
        for chunk_id in chunks.values():  # first read, then carried by reuse
            connection.execute(
                text(
                    "INSERT INTO chunk_claims (deployment_id, chunk_id, claim_id,"
                    " evidence_spans) VALUES (:d, :c, :claim,"
                    ' CAST(\'[{"char_start": 0, "char_end": 4}]\' AS jsonb))'
                ),
                {"d": _DEPLOYMENT, "c": chunk_id, "claim": carried},
            )
        # the origin version goes; the claim stays current, carried by edition 2
        connection.execute(
            text(
                "UPDATE document_versions SET deleted_at = now(), status = 'deleted'"
                " WHERE version_id = :v"
            ),
            {"v": origin.version_id},
        )
        live_doc, live_chunk = uuid4(), uuid4()
        seed_live_document_lineage(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            doc_id=live_doc,
            chunk_ids=(live_chunk,),
            label="d166-live",
            title="conv-26 session (live)",
        )
        connection.execute(
            text(
                "INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id,"
                " claim_text, source_span, char_start, char_end, anchor_ok,"
                " window_membership_ok, extractor_version)"
                " VALUES (:c, :d, :doc, :chunk, :t, :t, 0, 1, true, true, 'd166')"
            ),
            {
                "c": live,
                "d": _DEPLOYMENT,
                "doc": live_doc,
                "chunk": live_chunk,
                "t": "Caroline went to the support group yesterday",
            },
        )
        observation_id = connection.execute(
            text(
                "SELECT observation_id FROM observations WHERE subject_entity_id = :e"
            ),
            {"e": caroline},
        ).scalar_one()
        for claim_id, claim_doc in ((carried, doc_id), (live, live_doc)):
            connection.execute(
                text(
                    "INSERT INTO observation_evidence (deployment_id, observation_id,"
                    " claim_id, stance, normalizer_version, doc_id)"
                    " VALUES (:d, :o, :c, 'supports', 'd166', :doc)"
                ),
                {
                    "d": _DEPLOYMENT,
                    "o": observation_id,
                    "c": claim_id,
                    "doc": claim_doc,
                },
            )
    # the fixture is what it claims (after commit, which refreshes the
    # deferred version-scope projection): carried, not visible
    with database_engine.connect() as connection:
        assert connection.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM v_memory_claim_carried_periodised"
                " WHERE claim_id = :c)"
                " AND NOT EXISTS (SELECT 1 FROM memory_v1.claims_live"
                " WHERE claim_id = :c)"
            ),
            {"c": carried},
        ).scalar_one()
    world.publish(caroline, other)
    world.run()
    sent = [
        side
        for call in world.jev.calls
        for side in (call.state["entity_a"], call.state["entity_b"])
        if side["facts"] and "support group" in side["facts"][0]
    ]
    assert sent
    for side in sent:
        assert (
            side["sources"][0]["claim"] == "Caroline joined the support group in 2024"
        )
        assert side["sources"][0]["document"] == "Travel Policy"


def test_the_second_order_is_never_submitted_after_the_deadline(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§4.2 with both orders and one call in flight: each order is its own
    call, so the reverse order of a pair is not started once the budget is
    spent; the half-asked pair stays queued without failure."""
    from rememberstack.spine import identity_convergence as module

    clock = _Clock()
    monkeypatch.setattr(module, "time", clock)
    world = _World(
        database_engine,
        auto_merge_enabled=False,
        ask_both_orders=True,
        jev_concurrency=1,
        run_budget_s=25.0,
    )
    for n in range(3):
        world.entity(f"Caroline {n}", aliases=("Caroline",))
    world.publish()

    def tick(left: str, right: str) -> None:
        del left, right
        clock.now += 10.0

    world.script.side_effect = tick
    report = world.run()
    assert report.stopped_early is True
    assert len(world.jev.calls) == 3  # ab, ba of the first pair; ab of the second
    assert report.pairs_asked == 2
    assert _count(database_engine, "SELECT count(*) FROM identity_pair_verdicts") == 1
    requests = world.requests()
    assert len(requests) == 3
    assert all(row["failed_attempts"] == 0 for row in requests.values())
    clock.now = 0.0
    world.script.side_effect = None
    world.run()
    assert _count(database_engine, "SELECT count(*) FROM identity_pair_verdicts") == 3
    assert len(world.jev.calls) == 3 + 4


# --- review round 3: pending archives, fenced writes, stale roots, the deadline --


def test_a_fact_awaiting_an_archive_withdrawal_never_reaches_jev(
    database_engine: Engine,
) -> None:
    """§7.1: an observation whose only support is a claim of a document whose
    archive mark is committed, while that claim is still current testimony,
    is in the published profile; no request carrying it (facts, profile or
    sources) reaches Jev. Once the finalizer withdraws the testimony and the
    recount and refresh run, the pair is asked without it."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    secret = "Caroline shared the Marked plan for the bakery"
    observation_id, claim_id, doc_id, chunk_id = uuid4(), uuid4(), uuid4(), uuid4()
    with database_engine.begin() as connection:
        seed_live_document_lineage(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            doc_id=doc_id,
            chunk_ids=(chunk_id,),
            label=f"d166-archived-{doc_id.hex[:8]}",
            title="conv-26 session (being archived)",
        )
        connection.execute(
            text(
                "INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id,"
                " claim_text, source_span, char_start, char_end, anchor_ok,"
                " window_membership_ok, extractor_version)"
                " VALUES (:c, :d, :doc, :chunk, :t, :t, 0, 1, true, true, 'd166')"
            ),
            {
                "c": claim_id,
                "d": _DEPLOYMENT,
                "doc": doc_id,
                "chunk": chunk_id,
                "t": secret,
            },
        )
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:o, :d, :e, :s, 5, 'd166')"
            ),
            {"o": observation_id, "d": _DEPLOYMENT, "e": caroline, "s": secret},
        )
        connection.execute(
            text(
                "INSERT INTO observation_evidence (deployment_id, observation_id,"
                " claim_id, stance, normalizer_version, doc_id)"
                " VALUES (:d, :o, :c, 'supports', 'd166', :doc)"
            ),
            {"d": _DEPLOYMENT, "o": observation_id, "c": claim_id, "doc": doc_id},
        )
    world.publish()
    with database_engine.connect() as connection:
        summary = connection.execute(
            text("SELECT profile_summary FROM entities WHERE entity_id = :e"),
            {"e": caroline},
        ).scalar_one()
    assert secret in summary  # published before the archive
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE documents SET archived_at = now(), archived_by = 'source'"
                " WHERE doc_id = :doc"
            ),
            {"doc": doc_id},
        )
    world.run()
    assert world.jev.calls == []
    requests = world.requests()
    assert caroline in requests
    assert all(row["failed_attempts"] == 0 for row in requests.values())
    # The finalizer withdraws the testimony; the recount drops the fact and the
    # refresh republishes the profile, which re-queues the entity.
    with database_engine.begin() as connection:
        connection.execute(
            text("UPDATE claims SET is_current_testimony = false WHERE claim_id = :c"),
            {"c": claim_id},
        )
        connection.execute(
            text(
                "UPDATE observations SET evidence_count = 0 WHERE observation_id = :o"
            ),
            {"o": observation_id},
        )
    world.publish(caroline)
    world.run()
    assert world.jev.calls
    assert "Marked" not in repr([call.state for call in world.jev.calls])
    assert world.requests() == {}


def test_a_verdict_another_run_committed_is_never_overwritten(
    database_engine: Engine,
) -> None:
    """§6 fenced write: run A holds its different answer and pauses before its
    apply statement; run B asks the same pair and commits insufficient; A
    resumes and writes neither its verdict nor a cannot-link."""
    world = _World(database_engine, auto_merge_enabled=False)
    world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    calls = {"n": 0}

    def script(state: Mapping[str, Any]) -> ScriptedAnswer:
        del state
        calls["n"] += 1
        return _answer("different" if calls["n"] == 1 else "insufficient", 0.97)

    world.jev = RecordingSystemOne(script=script)
    with (
        _Pause(
            database_engine, marker="INSERT INTO identity_pair_verdicts", after=False
        ) as pause,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):

        def run_a() -> Any:
            pause.thread = threading.get_ident()
            return world.run()

        outer = pool.submit(run_a)
        assert pause.reached.wait(60)  # A holds its answer
        inner = world.run()  # run B decides the same pair
        assert inner.no_action == 1
        pause.release.set()
        report_a = outer.result(timeout=60)
    assert calls["n"] == 2
    assert report_a.different == 0
    assert _count(database_engine, "SELECT count(*) FROM resolution_exclusions") == 0
    with database_engine.connect() as connection:
        choice = connection.execute(
            text("SELECT choice FROM identity_pair_verdicts")
        ).scalar_one()
    assert choice == "insufficient"


def test_a_merge_that_renames_a_relation_heals_the_third_root(
    database_engine: Engine,
) -> None:
    """§4.2 step 2: C's profile renders its relation to B by B's root name. A
    human merge of B into a differently named A changes that rendering with no
    ingestion; the job holds C's pairs, refreshes C itself, and completes its
    checks within a bounded number of runs."""
    world = _World(database_engine, auto_merge_enabled=False)
    a = world.entity("Melanie Green")
    b = world.entity("Mel Parks")
    c = world.entity("Caroline")
    world.entity("Carolina")
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id, evidence_count,"
                " normalizer_version) VALUES (:r, :d, :s, 'works_for', :o, 3, 'd166')"
            ),
            {"r": uuid4(), "d": _DEPLOYMENT, "s": c, "o": b},
        )
    world.publish()
    with database_engine.connect() as connection:
        before = connection.execute(
            text(
                "SELECT profile_summary, embedding_text_hash FROM entities WHERE entity_id = :e"
            ),
            {"e": c},
        ).one()
    assert "Mel Parks" in before[0]
    _review_merge(database_engine, survivor=a, absorbed=b, refresher=world.refresher())
    healed = 0
    for _ in range(4):
        healed += world.run().healed
        if not world.requests():
            break
    assert world.requests() == {}
    assert healed >= 1
    with database_engine.connect() as connection:
        after = connection.execute(
            text(
                "SELECT profile_summary, embedding_text_hash FROM entities WHERE entity_id = :e"
            ),
            {"e": c},
        ).one()
    assert "Melanie Green" in after[0] and after[1] != before[1]
    asked = [
        call.state
        for call in world.jev.calls
        if {call.state["entity_a"]["names"][0], call.state["entity_b"]["names"][0]}
        == {"Caroline", "Carolina"}
    ]
    assert asked and all("Mel Parks" not in repr(state) for state in asked)


def test_the_merge_phase_stops_at_the_deadline(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§4.2: no merge starts and no post-merge refresh runs once the run budget
    is spent; untried pairs stay queued, the unrefreshed survivor (queued and
    cleared by its merge) is healed, and later runs finish the work."""
    from rememberstack.spine import identity_convergence as module

    clock = _Clock()
    monkeypatch.setattr(module, "time", clock)
    world = _World(database_engine, run_budget_s=100.0)
    nate = world.entity("Nate")
    nathan = world.entity("Nathan")
    melanie = world.entity("Melanie")
    melania = world.entity("Melania")
    world.publish()
    world.script.set("Nate", "Nathan", _answer("same", 0.99))
    world.script.set("Melanie", "Melania", _answer("same", 0.99))

    def overrun(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        del conn, cursor, args
        if "INSERT INTO merge_events" in statement:
            clock.now = 1000.0  # the first merge transaction outlives the budget

    event.listen(database_engine, "before_cursor_execute", overrun)
    try:
        report = world.run()
    finally:
        event.remove(database_engine, "before_cursor_execute", overrun)
    assert report.merges == 1 and report.stopped_early is True
    ((survivor, absorbed),) = world.merges()
    assert {survivor, absorbed} in ({nate, nathan}, {melanie, melania})
    with database_engine.connect() as connection:
        profiled = connection.execute(
            text(
                "SELECT embedding_text_hash IS NOT NULL FROM entities WHERE entity_id = :e"
            ),
            {"e": survivor},
        ).scalar_one()
    assert profiled is False  # the refresh was not started after the deadline
    untouched = {nate, nathan, melanie, melania} - {survivor, absorbed}
    requests = world.requests()
    assert survivor in requests and untouched <= set(requests)
    clock.now = 0.0
    for _ in range(4):
        world.run()
        if not world.requests():
            break
    assert len(world.merges()) == 2
    assert world.requests() == {}


# --- review round 4: the fenced apply statement ------------------------------


def _run_paused(world: _World, pause: _Pause) -> Any:
    pause.thread = threading.get_ident()
    return world.run()


def _profile_hash(engine: Engine, entity_id: UUID) -> str | None:
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT embedding_text_hash FROM entities WHERE entity_id = :e"),
            {"e": entity_id},
        ).scalar_one()


def test_a_fact_writer_is_never_blocked_by_the_apply_statement(
    database_engine: Engine,
) -> None:
    """§12 (#703): while the apply statement holds both roots ``FOR SHARE``, a
    writer inserting rows that reference them (an observation, an alias and a
    relation between the two) takes ``FOR KEY SHARE`` through their foreign
    keys and commits at once; both transactions finish, without 40P01."""
    world = _World(database_engine, auto_merge_enabled=False)
    caroline = world.entity("Caroline")
    carolina = world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("different", 0.97))
    with (
        ThreadPoolExecutor(max_workers=1) as pool,
        _Pause(database_engine, marker="FOR SHARE OF root", after=True) as pause,
    ):
        outer = pool.submit(_run_paused, world, pause)
        assert pause.reached.wait(60)  # the apply holds its locks, uncommitted
        with database_engine.begin() as connection:
            connection.execute(text("SET LOCAL lock_timeout = '5s'"))
            for entity_id in (caroline, carolina):
                connection.execute(
                    text(
                        "INSERT INTO observations (observation_id, deployment_id,"
                        " subject_entity_id, statement, evidence_count,"
                        " normalizer_version) VALUES (:o, :d, :e, 'new fact', 1,"
                        " 'd166')"
                    ),
                    {"o": uuid4(), "d": _DEPLOYMENT, "e": entity_id},
                )
                connection.execute(
                    text(
                        "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                        " alias_text, normalized_lemma, provenance)"
                        " VALUES (:a, :d, :e, 'Carrie', 'carrie', 'source')"
                    ),
                    {"a": uuid4(), "d": _DEPLOYMENT, "e": entity_id},
                )
            connection.execute(
                text(
                    "INSERT INTO relations (relation_id, deployment_id,"
                    " subject_entity_id, predicate, object_entity_id, evidence_count,"
                    " normalizer_version) VALUES (:r, :d, :s, 'works_for', :o, 1,"
                    " 'd166')"
                ),
                {"r": uuid4(), "d": _DEPLOYMENT, "s": caroline, "o": carolina},
            )
        assert not outer.done()  # the writer committed under the held locks
        pause.release.set()
        report = outer.result(timeout=60)
    assert report.different == 1
    assert _count(database_engine, "SELECT count(*) FROM resolution_exclusions") == 1


def test_a_publication_before_the_apply_drops_the_pair(database_engine: Engine) -> None:
    """§6 (a): the refresher commits a new profile hash after Jev answered and
    before the apply statement locks the roots. The pair is dropped: no
    verdict, no cannot-link, both requests stay, and a later run asks on the
    new hash."""
    world = _World(database_engine, auto_merge_enabled=False)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("different", 0.97))
    with (
        ThreadPoolExecutor(max_workers=1) as pool,
        _Pause(database_engine, marker="FOR SHARE OF root", after=False) as pause,
    ):
        outer = pool.submit(_run_paused, world, pause)
        assert pause.reached.wait(60)  # answered, before the apply statement
        old_hash = _profile_hash(database_engine, caroline)
        _add_observation(database_engine, caroline, "Caroline adopted a dog")
        world.publish(caroline)
        new_hash = _profile_hash(database_engine, caroline)
        assert new_hash != old_hash
        pause.release.set()
        report = outer.result(timeout=60)
    assert report.different == 0
    assert _count(database_engine, "SELECT count(*) FROM identity_pair_verdicts") == 0
    assert _count(database_engine, "SELECT count(*) FROM resolution_exclusions") == 0
    requests = world.requests()
    assert {caroline, world.ids["Carolina"]} <= set(requests)
    assert all(row["failed_attempts"] == 0 for row in requests.values())
    world.run()
    assert len(world.jev.calls) == 2
    sides = (
        world.jev.calls[-1].state["entity_a"],
        world.jev.calls[-1].state["entity_b"],
    )
    assert any("Caroline adopted a dog" in side["facts"] for side in sides)
    with database_engine.connect() as connection:
        stored = connection.execute(
            text(
                "SELECT CASE WHEN entity_id_low = :e THEN low_profile_hash"
                " ELSE high_profile_hash END FROM identity_pair_verdicts"
            ),
            {"e": caroline},
        ).scalar_one()
    assert stored == new_hash


def test_a_publication_during_the_apply_waits_and_requeues(
    database_engine: Engine,
) -> None:
    """§6 (b): while the apply statement holds both roots ``FOR SHARE``, the
    refresher's ``FOR NO KEY UPDATE`` waits for it. The verdict is written on
    the old hash; the publication then commits and re-queues the entity, and a
    later run asks on the new hash."""
    world = _World(database_engine, auto_merge_enabled=False)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    old_hash = _profile_hash(database_engine, caroline)
    world.script.set("Caroline", "Carolina", _answer("insufficient", 0.8))
    with (
        ThreadPoolExecutor(max_workers=2) as pool,
        _Pause(database_engine, marker="FOR SHARE OF root", after=True) as pause,
    ):
        outer = pool.submit(_run_paused, world, pause)
        assert pause.reached.wait(60)  # the apply holds its locks, uncommitted
        _add_observation(database_engine, caroline, "Caroline adopted a dog")
        world.support_facts()
        published = pool.submit(
            world.refresher().refresh_many,
            deployment_id=_DEPLOYMENT,
            entity_ids=(caroline,),
        )
        _wait_for_a_lock_wait(database_engine)
        assert not published.done()
        assert _profile_hash(database_engine, caroline) == old_hash
        pause.release.set()
        report = outer.result(timeout=60)
        published.result(timeout=60)
    assert report.no_action == 1
    new_hash = _profile_hash(database_engine, caroline)
    assert new_hash != old_hash
    with database_engine.connect() as connection:
        stored = connection.execute(
            text(
                "SELECT CASE WHEN entity_id_low = :e THEN low_profile_hash"
                " ELSE high_profile_hash END FROM identity_pair_verdicts"
            ),
            {"e": caroline},
        ).scalar_one()
    assert stored == old_hash
    assert caroline in world.requests()  # re-queued by the publication
    world.run()
    assert len(world.jev.calls) == 2
    with database_engine.connect() as connection:
        stored = connection.execute(
            text(
                "SELECT CASE WHEN entity_id_low = :e THEN low_profile_hash"
                " ELSE high_profile_hash END FROM identity_pair_verdicts"
            ),
            {"e": caroline},
        ).scalar_one()
    assert stored == new_hash


def test_forget_deletes_review_items_in_the_apply_statements_order(
    database_engine: Engine,
) -> None:
    """§12: two review items A < B naming one entity, stored in reverse heap
    order. A holder locks A, as the apply statement's review-id-ordered update
    does first; forget's delete then waits on A holding nothing, so the
    holder's later lock on B is granted and both finish. A plain heap-order
    DELETE would hold B first: 40P01."""
    from rememberstack.spine.forget import _DELETE_REVIEW_ITEMS

    world = _World(database_engine)
    caroline = world.entity("Caroline")
    first, second = sorted((uuid4(), uuid4()), key=lambda value: value.int)
    with database_engine.begin() as connection:
        for review_id in (second, first):  # heap order: B first
            connection.execute(
                text(
                    "INSERT INTO review_queue (review_id, deployment_id, item_kind,"
                    " candidate, blast_radius, confidence, expected_impact)"
                    " VALUES (:r, :d, 'merge_cluster', CAST(:c AS jsonb), 1, 0.5,"
                    " 0.5)"
                ),
                {
                    "r": review_id,
                    "d": _DEPLOYMENT,
                    "c": f'{{"survivor_id": "{caroline}", "absorbed_ids": []}}',
                },
            )

    def delete() -> int:
        with database_engine.begin() as connection:
            return connection.execute(
                _DELETE_REVIEW_ITEMS,
                {
                    "deployment_id": _DEPLOYMENT,
                    "doc_id": uuid4(),
                    "claim_ids": [],
                    "mention_ids": [],
                    "exclusive_fact_ids": [],
                    "exclusive_entity_ids": [caroline],
                },
            ).rowcount

    lock = text("SELECT 1 FROM review_queue WHERE review_id = :r FOR UPDATE")
    pool = ThreadPoolExecutor(max_workers=1)
    with database_engine.connect() as holder:
        try:
            holder.execute(text("SET lock_timeout = '20s'"))
            holder.execute(lock, {"r": first})
            deleted = pool.submit(delete)
            _wait_for_a_lock_wait(database_engine)
            holder.execute(lock, {"r": second})  # granted: forget holds nothing
            holder.commit()
            assert deleted.result(timeout=60) == 2
        finally:
            if holder.in_transaction():
                holder.rollback()
            pool.shutdown(wait=True)


def test_the_stale_root_heal_waits_for_a_run_with_budget(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§4.2: a root whose published hash does not attest its facts is healed
    by a refresh only while the run's budget lasts; past the deadline the run
    stops early, the root stays held and queued, and the next run heals it."""
    from rememberstack.spine import identity_convergence as module

    clock = _Clock()
    monkeypatch.setattr(module, "time", clock)
    world = _World(database_engine, auto_merge_enabled=False, run_budget_s=25.0)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.entity("Melanie")
    world.entity("Melania")
    world.publish()
    _add_observation(database_engine, caroline, "Caroline adopted a dog")
    world.support_facts()  # supported, but not yet in the published profile
    published = _profile_hash(database_engine, caroline)

    def tick(left: str, right: str) -> None:
        del left, right
        clock.now += 100.0  # the one asked pair spends the budget

    world.script.side_effect = tick
    report = world.run()
    assert _pair_calls(world.jev) == [frozenset({"Melanie", "Melania"})]
    assert report.stopped_early is True
    assert _profile_hash(database_engine, caroline) == published  # not healed
    assert caroline in world.requests()
    clock.now = 0.0
    world.script.side_effect = None
    world.run()
    assert _profile_hash(database_engine, caroline) != published  # healed


# --- review round 5 -----------------------------------------------------------


def test_decide_merge_locks_entities_before_its_review_row(
    database_engine: Engine,
) -> None:
    """§12 lock order: ``decide_merge(P)`` locks the entities it merges before
    claiming P. Paused after the claim, it holds A, B and P; the apply
    statement retiring P then waits on A holding nothing, and both finish.
    Claiming P first would let the apply statement take A and B ``FOR SHARE``
    and wait on P while the merge waits on A: 40P01."""
    world = _World(database_engine, auto_merge_enabled=False)
    a = world.entity("Caroline")
    b = world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.97))
    world.run()
    (proposal,) = world.proposals()
    job = world.job()
    key = canonical_pair(a, b)
    roots, verdicts = _verdicts_on_current_state(
        engine=database_engine, job=job, keys=[key], choice="different"
    )
    with database_engine.connect() as connection:
        decided_at = connection.execute(
            text("SELECT decided_at FROM identity_pair_verdicts")
        ).scalar_one()
    review = ReviewQueue(
        identity_interval_s=_HOUR,
        engine=database_engine,
        profile_refresher=RecordingProfileRefresher(),
    )

    def decide(pause: _Pause) -> Any:
        pause.thread = threading.get_ident()
        return review.decide_merge(
            deployment_id=_DEPLOYMENT,
            review_id=proposal["review_id"],
            verdict="merge",
            reviewer="t",
        )

    with (
        ThreadPoolExecutor(max_workers=2) as pool,
        _Pause(database_engine, marker="FOR UPDATE", after=True) as pause,
    ):
        decided = pool.submit(decide, pause)
        assert pause.reached.wait(60)  # the review row is claimed, uncommitted
        applied = pool.submit(
            _apply_verdicts,
            engine=database_engine,
            job=job,
            verdicts=verdicts,
            roots=roots,
            observed={key: decided_at},
        )
        _wait_for_a_lock_wait(database_engine)
        assert not applied.done()
        pause.release.set()
        assert len(decided.result(timeout=60)) == 1
        assert applied.result(timeout=60) == frozenset()  # a root was merged
    assert len(world.merges()) == 1
    (accepted,) = world.proposals(status="accepted")
    assert accepted["review_id"] == proposal["review_id"]


def _stale_candidate(world: _World, *, name: str) -> UUID:
    """Make ``name`` a stale candidate: no request, a fact its profile lacks."""
    entity_id = world.ids[name]
    with world.engine.begin() as connection:
        connection.execute(
            text("DELETE FROM identity_check_requests WHERE entity_id = :e"),
            {"e": entity_id},
        )
    _add_observation(world.engine, entity_id, f"{name} adopted a dog")
    world.support_facts()  # supported, not yet in the published profile
    return entity_id


def _one_batch_per_run(monkeypatch: pytest.MonkeyPatch, batches: int) -> Any:
    """A fake clock that spends the run budget after ``batches`` batches."""
    from rememberstack.spine import identity_convergence as module

    clock = _Clock()
    monkeypatch.setattr(module, "time", clock)
    original = IdentityConvergence._process_batch  # pyright: ignore[reportPrivateUsage]
    seen = {"n": 0}

    def process(self: IdentityConvergence, **kwargs: Any) -> Any:
        stop = original(self, **kwargs)
        seen["n"] += 1
        if seen["n"] % batches == 0:
            clock.now += 10_000.0  # no further batch in this run
        return stop

    monkeypatch.setattr(IdentityConvergence, "_process_batch", process)
    return clock


def test_a_stale_candidate_is_queued_not_healed_and_its_source_completes(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§4.2 step 2: a stale candidate C the run did not take is never refreshed
    by that run, even with a failing embedder: it keeps its published profile
    and gets a request, and the source S completes. A later run takes C,
    heals it, and the run after asks the pair on C's new profile."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    carolina = _stale_candidate(world, name="Carolina")
    published = _profile_hash(database_engine, carolina)
    clock = _one_batch_per_run(monkeypatch, batches=1)
    world.provider.fail_next = True  # any refresh of C would fail
    world.run()  # takes S only
    assert world.provider.fail_next is True  # the refresher never embedded
    assert _profile_hash(database_engine, carolina) == published  # not cleared
    assert world.jev.calls == []
    requests = world.requests()
    assert set(requests) == {carolina}  # S completed; C queued
    assert requests[carolina]["failed_attempts"] == 0
    world.provider.fail_next = False
    clock.now = 0.0
    assert world.run().healed == 1  # takes C and heals it
    assert _profile_hash(database_engine, carolina) != published
    clock.now = 0.0
    world.run()
    (call,) = world.jev.calls
    sides = (call.state["entity_a"], call.state["entity_b"])
    assert any("Carolina adopted a dog" in side["facts"] for side in sides)
    assert caroline not in world.requests()


def test_a_failing_embedder_backs_off_and_parks_the_candidate_only(
    database_engine: Engine,
) -> None:
    """§4.3: with the embedder down, the stale candidate C is queued and its
    own heal fails under its own request, which backs off and parks after
    ``max_attempts``; the source S completes untouched."""
    world = _World(database_engine, max_attempts=2)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    carolina = _stale_candidate(world, name="Carolina")
    world.provider.failing = True
    world.run()
    requests = world.requests()
    assert caroline not in requests  # S completed in the first batch
    assert requests[carolina]["failed_attempts"] == 1
    assert requests[carolina]["retry_after"] > world.db_now()
    world.run(ignore_retry_after=True)
    row = world.requests()[carolina]
    assert row["failed_attempts"] == 2 and row["parked_at"] is not None
    assert caroline not in world.requests()
    assert world.jev.calls == []


def test_two_sources_in_different_batches_queue_one_candidate_request(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§4.2: two sources taken in different batches both wait on one stale
    candidate C; C gets one request, written once and not re-bumped, and
    neither source is held."""
    world = _World(database_engine, batch_entities=1)
    world.entity("Caroline")
    world.entity("Carolyn")
    world.entity("Carolina")
    world.publish()
    carolina = _stale_candidate(world, name="Carolina")
    seqs: list[int | None] = []
    original = IdentityConvergence._process_batch  # pyright: ignore[reportPrivateUsage]

    def process(self: IdentityConvergence, **kwargs: Any) -> Any:
        stop = original(self, **kwargs)
        found = world.requests().get(carolina)
        seqs.append(None if found is None else int(found["request_seq"]))
        return stop

    monkeypatch.setattr(IdentityConvergence, "_process_batch", process)
    _one_batch_per_run(monkeypatch, batches=2)
    world.run()
    assert len(seqs) == 2 and seqs[0] is not None and seqs[0] == seqs[1], seqs
    assert set(world.requests()) == {carolina}  # both sources completed
    assert world.requests()[carolina]["failed_attempts"] == 0


def test_a_raised_merge_threshold_retires_a_cached_same_proposal(
    database_engine: Engine,
) -> None:
    """§6/§8.3: thresholds are not in the key. A cached same proposed at
    p_same 0.96 no longer qualifies once the threshold is 0.98; the next check
    retires its pending proposal without a provider call."""
    world = _World(database_engine, auto_merge_enabled=False)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.96))
    world.run()
    (proposal,) = world.proposals()
    world.settings = world.settings.model_copy(update={"merge_threshold": 0.98})
    with database_engine.begin() as connection:
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=(caroline,),
            interval_s=_HOUR,
        )
    report = world.run()
    assert len(world.jev.calls) == 1  # the cached verdict, no new call
    assert report.no_action == 1
    assert world.proposals() == []
    (retired,) = world.proposals(status="auto_resolved")
    assert retired["review_id"] == proposal["review_id"]
    assert "retired by identity pair verdict same" in retired["verdict_note"]


def test_an_emptied_taken_entity_completes_in_the_same_run(
    database_engine: Engine,
) -> None:
    """§4.2 step 2: a taken root that lost every fact is cleared by the heal,
    which is not counted as healed, and its request completes in this run."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "DELETE FROM observation_evidence WHERE observation_id IN"
                " (SELECT observation_id FROM observations"
                " WHERE subject_entity_id = :e)"
            ),
            {"e": caroline},
        )
        connection.execute(
            text("DELETE FROM observations WHERE subject_entity_id = :e"),
            {"e": caroline},
        )
    report = world.run()
    assert world.jev.calls == []
    assert report.healed == 0
    assert caroline not in world.requests()
    assert _profile_hash(database_engine, caroline) is None


def test_two_heals_of_one_entity_in_one_attempt_are_two_receipts(
    database_engine: Engine,
) -> None:
    """§7.3: each heal of a run has its own call-key ordinal. Batch 1 heals
    an unprofiled Caroline; a fact then arrives without a publication, so
    batch 2 heals her again as a stale candidate. Both embedding calls are
    receipts of the one work attempt."""
    world = _World(database_engine, batch_entities=1)
    caroline = world.entity("Caroline")
    with database_engine.begin() as connection:
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=(caroline,),
            interval_s=_HOUR,
        )
    carolina = world.entity("Carolina")
    world.publish(carolina)
    world.support_facts()
    job = world.job()
    added: list[bool] = []

    class _AddsAFact(EntityProfileRefresher):
        def refresh_many(self, **kwargs: Any) -> Any:  # type: ignore[override]
            results = super().refresh_many(**kwargs)
            if not added:
                added.append(True)
                _add_observation(database_engine, caroline, "Caroline adopted a dog")
            return results

    job._profile_refresher = _AddsAFact(  # pyright: ignore[reportPrivateUsage]
        engine=database_engine,
        model_provider=world.provider,
        embedding_model=_EMBED_MODEL,
        identity_interval_s=_HOUR,
    )
    world.clear_slots()
    _claimable_slot(database_engine)
    result = _worker_run(world, job)
    assert str(result.outcome) == "succeeded", result
    with database_engine.connect() as connection:
        keys = list(
            connection.execute(
                text(
                    "SELECT call_key FROM cost_ledger WHERE processing_id = :p"
                    " AND call_key LIKE 'profile:identity_heal:%'"
                ),
                {"p": result.processing_id},
            ).scalars()
        )
    assert len(keys) == 2 and len(set(keys)) == 2, keys
    assert all(f":batch:{caroline}:" in key for key in keys), keys


def test_overlapping_slots_ask_each_pair_once(database_engine: Engine) -> None:
    """§4.1: two cadence slots run concurrently against one backlog. The
    newer slot sees the older one running and takes no batch, so Jev is
    asked each pair once."""
    world = _World(database_engine)
    world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    world.clear_slots()
    now = world.db_now()
    current = next_slot(now_epoch_s=now.timestamp(), interval_s=_HOUR) - 1
    with database_engine.begin() as connection:
        for slot in (current - 1, current):
            enqueue_identity_slot_on(
                connection=connection,
                deployment_id=_DEPLOYMENT,
                interval_s=_HOUR,
                slot=slot,
            )
    first_asked, newer_done = threading.Event(), threading.Event()

    def script(state: Mapping[str, Any]) -> ScriptedAnswer:
        del state
        if not first_asked.is_set():
            first_asked.set()
            assert newer_done.wait(60)  # the older run waits while the newer runs
        return _answer("insufficient", 0.8)

    world.jev = RecordingSystemOne(script=script)
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        older = pool.submit(_worker_run, world)
        assert first_asked.wait(60)
        newer = _worker_run(world)
        newer_done.set()
        assert str(newer.outcome) == "succeeded", newer
        assert str(older.result(timeout=60).outcome) == "succeeded"
    finally:
        newer_done.set()
        pool.shutdown(wait=True)
    assert len(world.jev.calls) == 1
    assert world.requests() == {}


# --- review round 6 -----------------------------------------------------------


def _add_alias(engine: Engine, entity_id: UUID, spelling: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                " alias_text, normalized_lemma, provenance)"
                " VALUES (:a, :d, :e, :t, lower(:t), 'source')"
            ),
            {"a": uuid4(), "d": _DEPLOYMENT, "e": entity_id, "t": spelling},
        )
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=(entity_id,),
            interval_s=_HOUR,
        )


def test_a_proposal_retired_after_an_alias_reask_is_proposed_again(
    database_engine: Engine,
) -> None:
    """§8.3: the review id includes the decision state. A same is proposed; an
    alias-only change re-asks it as insufficient, which retires the proposal;
    another alias change re-asks it as same, which writes a new pending
    proposal instead of colliding with the retired one."""
    world = _World(database_engine, auto_merge_enabled=False)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.97))
    world.run()
    (first,) = world.proposals()
    world.script.set("Caroline", "Carolina", _answer("insufficient", 0.8))
    _add_alias(database_engine, caroline, "Carrie")
    world.run()
    assert world.proposals() == []
    world.script.set("Caroline", "Carolina", _answer("same", 0.97))
    _add_alias(database_engine, caroline, "Caro")
    world.run()
    assert len(world.jev.calls) == 3
    (second,) = world.proposals()
    assert second["review_id"] != first["review_id"]
    (retired,) = world.proposals(status="auto_resolved")
    assert retired["review_id"] == first["review_id"]


def test_decide_merge_refuses_a_candidate_changed_before_the_claim(
    database_engine: Engine,
) -> None:
    """§8.4: ``decide_merge`` reads the item without a lock, locks the
    entities, then claims the review row. A candidate changed in between is
    refused; nothing is merged and the item stays pending."""
    from rememberstack.model import ReviewDecisionError

    world = _World(database_engine, auto_merge_enabled=False)
    world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.97))
    world.run()
    (proposal,) = world.proposals()
    review = ReviewQueue(
        identity_interval_s=_HOUR,
        engine=database_engine,
        profile_refresher=RecordingProfileRefresher(),
    )

    def decide(pause: _Pause) -> Any:
        pause.thread = threading.get_ident()
        return review.decide_merge(
            deployment_id=_DEPLOYMENT,
            review_id=proposal["review_id"],
            verdict="merge",
            reviewer="t",
        )

    with (
        ThreadPoolExecutor(max_workers=1) as pool,
        _Pause(database_engine, marker="FOR NO KEY UPDATE", after=True) as pause,
    ):
        decided = pool.submit(decide, pause)
        assert pause.reached.wait(60)  # entities locked, review row not yet
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE review_queue SET candidate ="
                    " jsonb_set(candidate, '{p_same}', '0.5'::jsonb)"
                    " WHERE review_id = :r"
                ),
                {"r": proposal["review_id"]},
            )
        pause.release.set()
        with pytest.raises(ReviewDecisionError, match="changed while it was being"):
            decided.result(timeout=60)
    assert world.merges() == []
    (pending,) = world.proposals()
    assert pending["review_id"] == proposal["review_id"]


# --- review round 7: classify every taken root up front -------------------------


def test_a_stale_taken_root_with_cached_or_no_pairs_is_healed_not_completed(
    database_engine: Engine,
) -> None:
    """§4.2 step 2: every taken root is classified before nomination. A
    stale root whose only pair is cached under its stale hash, and one with
    no pair at all, are both healed instead of completing; the cached verdict
    is not acted on, and the next run asks on the new profile."""
    world = _World(database_engine)
    world.entity("Caroline")
    carolina = world.entity("Carolina")
    lonely = world.entity("Zebedee Quist")
    world.publish()
    world.run()
    assert len(world.jev.calls) == 1  # (Caroline, Carolina), now cached
    for entity_id, name in ((carolina, "Carolina"), (lonely, "Zebedee Quist")):
        _add_observation(database_engine, entity_id, f"{name} adopted a dog")
    world.support_facts()
    before = {e: _profile_hash(database_engine, e) for e in (carolina, lonely)}
    with database_engine.begin() as connection:
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=(carolina, lonely),
            interval_s=_HOUR,
        )
    report = world.run()
    assert len(world.jev.calls) == 1  # the cached pair is not acted on
    assert report.healed == 2
    assert {carolina, lonely} <= set(world.requests())  # re-queued, not completed
    assert all(_profile_hash(database_engine, e) != before[e] for e in before)
    world.run()
    assert len(world.jev.calls) == 2
    sides = (
        world.jev.calls[-1].state["entity_a"],
        world.jev.calls[-1].state["entity_b"],
    )
    assert any("Carolina adopted a dog" in side["facts"] for side in sides)


@pytest.mark.parametrize("skip", ["contention", "deadline"])
def test_a_taken_root_found_stale_later_keeps_its_request(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch, skip: str
) -> None:
    """§4.2: Caroline is taken in batch 1, healthy, and her only pair (with
    the other Caroline) is decided; a fact then arrives without a
    publication. Batch 2 finds her stale as Carolina's candidate, a pair she
    never sourced, and her heal is skipped (by contention or at the
    deadline). Her request survives untouched: a taken root found stale
    anywhere in the run never completes in it."""
    from rememberstack.spine import identity_convergence as module

    clock = _Clock()
    monkeypatch.setattr(module, "time", clock)
    world = _World(database_engine, batch_entities=1, name_candidates=1)
    first = world.entity("Caroline", key="caroline-a")
    second = world.entity("Caroline", key="caroline-b")
    caroline, twin = sorted((first, second), key=lambda value: value.int)
    carolina = world.entity("Carolina")
    world.publish()
    with database_engine.begin() as connection:
        connection.execute(text("DELETE FROM identity_check_requests"))
    for entity_id in (caroline, carolina):  # taken in this order; the twin is not
        with database_engine.begin() as connection:
            request_identity_checks_on(
                connection=connection,
                deployment_id=_DEPLOYMENT,
                entity_ids=(entity_id,),
                interval_s=_HOUR,
            )
    published = _profile_hash(database_engine, caroline)
    arrived: list[bool] = []

    def side_effect(left: str, right: str) -> None:
        del left, right
        if not arrived:  # batch 1 asks (Caroline, twin); the fact then arrives
            arrived.append(True)
            _add_observation(database_engine, caroline, "Caroline adopted a dog")
            world.support_facts()

    world.script.side_effect = side_effect
    job = world.job()
    if skip == "contention":

        class _Contended(EntityProfileRefresher):
            def refresh_many(self, **kwargs: Any) -> Any:  # type: ignore[override]
                if str(kwargs.get("call_key", "")).startswith("profile:identity_heal"):
                    raise ProfileRefreshContendedError("evidence lock busy")
                return super().refresh_many(**kwargs)

        job._profile_refresher = _Contended(  # pyright: ignore[reportPrivateUsage]
            engine=database_engine,
            model_provider=world.provider,
            embedding_model=_EMBED_MODEL,
            identity_interval_s=_HOUR,
        )
    else:
        original = IdentityConvergence._decide_pairs  # pyright: ignore[reportPrivateUsage]
        decided: list[bool] = []

        def decide_then_spend(self: IdentityConvergence, **kwargs: Any) -> Any:
            stop = original(self, **kwargs)
            decided.append(True)
            if len(decided) == 2:
                clock.now += 10_000.0  # batch 2 spends the budget before its heal
            return stop

        monkeypatch.setattr(IdentityConvergence, "_decide_pairs", decide_then_spend)
    job.run(deployment_id=_DEPLOYMENT, meter=NoopCostMeter())
    assert arrived
    assert len(world.jev.calls) == 1  # only (Caroline, twin) was asked
    requests = world.requests()
    assert caroline in requests
    assert requests[caroline]["failed_attempts"] == 0
    assert requests[caroline]["parked_at"] is None
    assert _profile_hash(database_engine, caroline) == published  # not healed
    assert carolina not in requests  # her pair is deferred to Caroline


def test_a_failed_call_skipped_in_a_later_batch_backs_off_that_source_too(
    database_engine: Engine,
) -> None:
    """§4.3: a pair whose Jev call failed in batch 1 is not asked again in
    batch 2 of the same run; its source there backs off with the same code."""
    from rememberstack.model import ProviderInvalidResponseError

    world = _World(database_engine, batch_entities=1)
    caroline = world.entity("Caroline")
    carolina = world.entity("Carolina")
    world.publish()
    world.script.set(
        "Caroline", "Carolina", ProviderInvalidResponseError("malformed answer")
    )
    world.run()
    assert len(world.jev.calls) == 1
    requests = world.requests()
    for entity_id in (caroline, carolina):
        assert requests[entity_id]["failed_attempts"] == 1
        assert requests[entity_id]["last_error_code"] == "identity_jev_invalid_response"


def test_queueing_a_parked_candidate_enqueues_no_slot(database_engine: Engine) -> None:
    """§4.2: a stale candidate whose request already exists (here parked) is
    left as it is, and no cadence slot is enqueued for it."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    carolina = _stale_candidate(world, name="Carolina")
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO identity_check_requests (deployment_id, entity_id,"
                " failed_attempts, parked_at) VALUES (:d, :e, 8, now())"
            ),
            {"d": _DEPLOYMENT, "e": carolina},
        )
    world.clear_slots()
    world.run()
    assert caroline not in world.requests()
    assert world.requests()[carolina]["parked_at"] is not None
    assert world.slots() == []


def test_spelling_nomination_filters_before_it_caps(database_engine: Engine) -> None:
    """§5: twelve roots share Caroline's spelling exactly. The ten lowest ids
    are unprofiled or cannot-linked, so they are dropped before the cap of
    ten, and the two eligible roots behind them are still nominated."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    for n in range(12):
        world.entity(f"Person {n}", aliases=("Caroline",))
    by_id = sorted(
        (
            (entity_id, name)
            for name, entity_id in world.ids.items()
            if name != "Caroline"
        ),
        key=lambda item: item[0].int,
    )
    blocked, eligible = by_id[:10], by_id[10:]
    unprofiled = {
        entity_id for index, (entity_id, _) in enumerate(blocked) if index % 2
    }
    world.publish(*(e for e in world.ids.values() if e not in unprofiled))
    with database_engine.begin() as connection:
        for entity_id, _ in blocked:
            if entity_id not in unprofiled:
                low, high = sorted((caroline, entity_id), key=lambda v: v.int)
                connection.execute(
                    text(
                        "INSERT INTO resolution_exclusions (deployment_id,"
                        " entity_id_low, entity_id_high, reason, created_by, basis,"
                        " is_effective) VALUES (:d, :l, :h, 'test', 'human', 'human',"
                        " true)"
                    ),
                    {"d": _DEPLOYMENT, "l": low, "h": high},
                )
        connection.execute(text("DELETE FROM identity_check_requests"))
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=(caroline,),
            interval_s=_HOUR,
        )
    world.run()
    asked = {name for pair in _pair_calls(world.jev) for name in pair}
    assert {name for _, name in eligible} <= asked
    assert not {name for _, name in blocked} & asked


def test_a_forget_sweep_and_the_apply_statement_lock_entities_in_one_order(
    database_engine: Engine,
) -> None:
    """§12: entities A < B. The forgotten document resolved to both; B is
    shared (its profile is cleared) and A exclusive (it is retired later in
    the sweep). Paused after its profile clear, the sweep already holds A and
    B, because it locks every entity it can update ascending first; an apply
    statement on (A, B) waits on A holding nothing, and both finish. Without
    that lock the sweep holds only B, the apply holds A ``FOR SHARE`` and
    waits on B, and the sweep's retirement of A waits on A: 40P01."""
    from rememberstack.spine import ForgetCatalog

    world = _World(database_engine)
    shared = world.entity("Melanie")
    world.publish(shared)
    exclusive = UUID(int=shared.int - 1)  # A < B
    engine = create_engine(
        database_engine.url, connect_args={"options": "-c lock_timeout=10s"}
    )
    catalog = ForgetCatalog(engine=engine)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                    " normalized_name) VALUES (:e, :d, 'Zed Quill', 'zed quill')"
                ),
                {"e": exclusive, "d": _DEPLOYMENT},
            )
            doc_id = seed_live_document_lineage(
                connection=connection, deployment_id=_DEPLOYMENT, label="d166-forgotten"
            ).doc_id
            for entity_id, surface in ((exclusive, "Zed Quill"), (shared, "Mel")):
                mention_id = uuid4()
                connection.execute(
                    text(
                        "INSERT INTO mentions (mention_id, deployment_id,"
                        " surface_form, normalized_lemma, canonical_name_form,"
                        " doc_id) VALUES (:m, :d, :s, lower(:s), :s, :doc)"
                    ),
                    {"m": mention_id, "d": _DEPLOYMENT, "s": surface, "doc": doc_id},
                )
                connection.execute(
                    text(
                        "INSERT INTO resolution_decisions (decision_id,"
                        " deployment_id, mention_id, entity_id, method, confidence,"
                        " resolver_version) VALUES (:i, :d, :m, :e, 'T0', 1.0,"
                        " 'test')"
                    ),
                    {"i": uuid4(), "d": _DEPLOYMENT, "m": mention_id, "e": entity_id},
                )
            forget, _ = catalog.insert_on(
                connection=connection,
                deployment_id=_DEPLOYMENT,
                doc_id=doc_id,
                forget_id=uuid4(),
            )
        job = world.job()
        key = canonical_pair(exclusive, shared)
        roots, verdicts = _verdicts_on_current_state(
            engine=database_engine, job=job, keys=[key], choice="different"
        )
        assert set(roots) == {exclusive, shared}
        with (
            _Pause(
                engine, marker="UPDATE entities SET profile_summary=NULL", after=True
            ) as pause,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):

            def sweep() -> Any:
                pause.thread = threading.get_ident()
                return catalog.sweep_postgres(forget=forget)

            swept = pool.submit(sweep)
            assert pause.reached.wait(60)
            applied = pool.submit(
                _apply_verdicts, engine=engine, job=job, verdicts=verdicts, roots=roots
            )
            _wait_for_a_lock_wait(database_engine)
            pause.release.set()
            # any 40P01 or lock timeout raises here
            assert swept.result(timeout=60).profile_entity_ids == (shared,)
            # A was retired before the apply statement could read it
            assert applied.result(timeout=60) == frozenset()
        with database_engine.connect() as connection:
            rows = {
                UUID(str(entity_id)): status
                for entity_id, status in connection.execute(
                    text(
                        "SELECT entity_id, status::text FROM entities"
                        " WHERE entity_id = ANY(:ids)"
                    ),
                    {"ids": [exclusive, shared]},
                )
            }
        assert rows == {exclusive: "retired", shared: "active"}
    finally:
        engine.dispose()
