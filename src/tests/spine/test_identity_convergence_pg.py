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
from decimal import Decimal
import hashlib
from pathlib import Path
import random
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
from rememberstack.spine.identity_convergence import _SET_HNSW_STRICT_ORDER
from rememberstack.spine.identity_convergence import _VECTOR_NEIGHBOURS
from rememberstack.spine.identity_convergence import enqueue_identity_slot_on
from rememberstack.spine.identity_convergence import IdentityConvergence
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_convergence import next_slot
from rememberstack.spine.identity_convergence import request_identity_checks_on
from rememberstack.spine.identity_merges import GATHER_NEIGHBORHOOD_MANY
from rememberstack.spine.identity_merges import SET_SIMILARITY_THRESHOLD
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
        self.embedded = 0

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        if self.fail_next:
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
            model="jev-latest",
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
    ) -> UUID:
        """Insert one active entity with facts, aliases and document bindings."""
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
                        " normalizer_version) VALUES (:o, :d, :e, :s, 1, 'd166')"
                    ),
                    {"o": uuid4(), "d": _DEPLOYMENT, "e": entity_id, "s": statement},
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
        """Publish profiles through the refresher (which queues the requests)."""
        self.refresher().refresh_many(
            deployment_id=_DEPLOYMENT, entity_ids=entity_ids or tuple(self.ids.values())
        )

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
        for n in range(5):
            connection.execute(
                text(
                    "INSERT INTO relations (relation_id, deployment_id,"
                    " subject_entity_id, predicate, object_entity_id, evidence_count,"
                    " normalizer_version) VALUES (:r, :d, :s, 'works_for', :o, :c,"
                    " 'd166')"
                ),
                {"r": uuid4(), "d": _DEPLOYMENT, "s": first, "o": second, "c": n + 1},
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
    claim_id. Archived testimony and a forgotten (hidden) document never reach
    Jev, even when their claim ids sort first."""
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
        (UUID(int=2), "Forgotten: Caroline said it in a forgotten chat", "forgotten"),
        (UUID(int=3), "Caroline went to the support group yesterday", "live"),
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
        engine=database_engine, profile_refresher=RecordingProfileRefresher()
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
        engine=database_engine, profile_refresher=RecordingProfileRefresher()
    ).decide_merge(
        deployment_id=_DEPLOYMENT, review_id=review_id, verdict="merge", reviewer="t"
    )
    assert world.root_of(nathan) == root
    assert set(world.requests()) == {root}


def test_final_check_rearms_for_an_in_flight_writer_and_nothing_when_idle(
    database_engine: Engine,
) -> None:
    """Lost-wake-up race: an uncommitted writer re-arms the next slot, no wait."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    world.publish()
    world.run()
    world.clear_slots()
    # Idle and nothing due: the final check enqueues nothing.
    assert world.job().final_check(deployment_id=_DEPLOYMENT) is None
    assert world.slots() == []

    # A writer attached to the slot being run, still uncommitted.
    now = world.db_now()
    current_slot = next_slot(now_epoch_s=now.timestamp(), interval_s=_HOUR) - 1
    with database_engine.begin() as writer:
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
            slot=current_slot,
        )
        report = world.run()
        assert report.checks == 0  # the run cannot see the uncommitted request
        expected = datetime.fromtimestamp((current_slot + 1) * _HOUR, tz=now.tzinfo)
        assert world.slots() == [expected]
    # Once the writer committed, a later run processes the request.
    report = world.run()
    assert report.checks == 1 and report.completed == 1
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
    """Overlapping seeding pages, completions and backoffs lock rows in one order."""
    world = _World(database_engine)
    ids = [world.entity(f"Person {index:02d}") for index in range(40)]
    rng = random.Random(166)

    def writer(round_no: int) -> None:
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
                codes=["identity_jev_unavailable"] * len(picked),
                interval_s=60.0,
                max_backoff_s=3600.0,
                max_attempts=8,
            )
        with database_engine.begin() as connection:
            connection.execute(statement, params)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(writer, range(60)))  # any 40P01 would raise here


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
    """Both nominators surface candidates; closure, profile-less and cannot-linked drop."""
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
    world.publish(nate, world.ids["Mr Jones"], carolina, melanie, caro_root)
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
    """Equal key: zero calls; changed hash, model, question or state config: one."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    world.run()
    assert len(world.jev.calls) == 1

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


def test_cached_same_with_a_changed_state_is_reasked_before_merging(
    database_engine: Engine,
) -> None:
    """A new linking relation changes the state, not the hashes: ask again."""
    world = _World(database_engine, auto_merge_enabled=False)
    caroline = world.entity("Caroline")
    carolina = world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.97))
    world.run()
    assert len(world.jev.calls) == 1
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id, evidence_count,"
                " normalizer_version) VALUES (:r, :d, :s, 'works_for', :o, 1, 'd166')"
            ),
            {"r": uuid4(), "d": _DEPLOYMENT, "s": caroline, "o": carolina},
        )
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=(caroline,),
            interval_s=_HOUR,
        )
    world.script.set("Caroline", "Carolina", _answer("different", 0.95))
    world.run()
    assert len(world.jev.calls) == 2
    assert world.jev.calls[-1].state["facts_linking_a_and_b"]
    with database_engine.connect() as connection:
        basis = connection.execute(
            text("SELECT basis::text FROM resolution_exclusions")
        ).scalar_one()
    assert basis == "pair_different"


# --- 5. cannot-links ----------------------------------------------------------


def test_different_writes_pair_different_and_never_overwrites_human(
    database_engine: Engine,
) -> None:
    """A confident different is permanent; an automatic write keeps a human row."""
    world = _World(database_engine)
    caroline = world.entity("Caroline")
    world.entity("Carolina")
    world.entity("Caroline Smith")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("different", 0.95))
    world.script.set("Caroline", "Caroline Smith", _answer("different", 0.95))
    smith = world.ids["Caroline Smith"]
    low, high = sorted((caroline, smith), key=lambda value: value.int)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO resolution_exclusions (deployment_id, entity_id_low,"
                " entity_id_high, reason, created_by, basis, is_effective)"
                " VALUES (:d, :l, :h, 'reviewer', 'human', 'human', true)"
            ),
            {"d": _DEPLOYMENT, "l": low, "h": high},
        )
    world.run()
    with database_engine.connect() as connection:
        rows = {
            frozenset((UUID(str(row[0])), UUID(str(row[1])))): (str(row[2]), row[3])
            for row in connection.execute(
                text(
                    "SELECT entity_id_low, entity_id_high, basis::text, is_effective"
                    " FROM resolution_exclusions"
                )
            )
        }
    assert rows[frozenset((caroline, world.ids["Carolina"]))] == (
        "pair_different",
        True,
    )
    assert rows[frozenset((caroline, smith))] == ("human", True)
    calls = len(world.jev.calls)
    with database_engine.begin() as connection:
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=tuple(world.ids.values()),
            interval_s=_HOUR,
        )
    world.run()
    assert len(world.jev.calls) == calls  # cannot-linked pairs are never nominated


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
    database_engine: Engine,
) -> None:
    """The merge transaction re-reads both hashes; a changed one skips the pair."""
    world = _World(database_engine)
    a = world.entity("Caroline")
    world.entity("Carolina")
    world.publish()
    world.script.set("Caroline", "Carolina", _answer("same", 0.99))

    def drift(left: str, right: str) -> None:
        del left, right
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE entities SET embedding_text_hash = 'drifted' WHERE entity_id = :e"
                ),
                {"e": a},
            )

    world.script.side_effect = drift
    world.run()
    assert world.merges() == []
    assert a in world.requests()  # not completed: re-checked later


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
    world = _World(database_engine, max_attempts=2)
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
    world.run(ignore_retry_after=True)
    requests = world.requests()
    assert requests[caroline]["failed_attempts"] == 1
    assert requests[caroline]["retry_after"] > world.db_now()
    assert requests[caroline]["last_error_code"] == "identity_jev_invalid_response"
    assert world.root_of(world.ids["Nathan"]) == nate  # healthy work proceeded
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM resolution_exclusions")
            ).scalar_one()
            == 0
        )
    world.run(ignore_retry_after=True)
    assert world.requests()[caroline]["parked_at"] is not None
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
        if calls["n"] == 1:  # batch 1 answers; then B's profile changes
            with database_engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE entities SET embedding_text_hash = 'changed'"
                        " WHERE entity_id = :e"
                    ),
                    {"e": b},
                )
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


# --- 13. stages no longer converge inline ----------------------------------------


def test_profile_refresh_issues_no_gather_attestation_or_cluster_statement(
    database_engine: Engine,
) -> None:
    """Stage refreshes publish profiles and queue requests, nothing else."""
    world = _World(database_engine)
    world.entity("Caroline")
    world.entity("Carolina")
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        del conn, cursor, args
        statements.append(statement)

    event.listen(database_engine, "before_cursor_execute", record)
    try:
        world.publish()
    finally:
        event.remove(database_engine, "before_cursor_execute", record)
    joined = "\n".join(statements)
    assert "daitch_mokotoff" not in joined
    assert "similarity(" not in joined
    assert ":cluster" not in joined
    assert "pg_try_advisory" not in joined
    assert "INSERT INTO identity_check_requests" in joined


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


def _seed_measured_shape(engine: Engine) -> tuple[list[UUID], list[UUID]]:
    """1,364 active / 1,133 profiled entities, 4,128 lemmas, small neighbourhoods."""
    rng = random.Random(1664)
    active = [uuid5(NAMESPACE_URL, f"d166-load-{index}") for index in range(1364)]
    profiled = active[:1133]
    syllables = ("ka", "ro", "li", "ne", "ma", "ta", "si", "do", "vu", "pe", "zo", "gi")
    with engine.begin() as connection:
        for index, entity_id in enumerate(active):
            family = index // 8
            base = "".join(syllables[(family * 7 + k * 5) % 12] for k in range(4))
            name = f"{base}{family:03d} {syllables[index % 12]}"
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                    " normalized_name) VALUES (:e, :d, :n, lower(:n))"
                ),
                {"e": entity_id, "d": _DEPLOYMENT, "n": name},
            )
            spellings = {name.lower(), f"{base}{family:03d}", f"{name.lower()}s"}
            while len(spellings) < (4 if index % 3 else 2):
                spellings.add(f"{base}{family:03d}{rng.randint(0, 99)}")
            for spelling in sorted(spellings):
                connection.execute(
                    text(
                        "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                        " alias_text, normalized_lemma, provenance)"
                        " VALUES (:a, :d, :e, :t, :t, 'source')"
                    ),
                    {"a": uuid4(), "d": _DEPLOYMENT, "e": entity_id, "t": spelling},
                )
            if index < 1133:
                connection.execute(
                    text(
                        "INSERT INTO observations (observation_id, deployment_id,"
                        " subject_entity_id, statement, evidence_count,"
                        " normalizer_version) VALUES (:o, :d, :e, :s, 1, 'd166')"
                    ),
                    {
                        "o": uuid4(),
                        "d": _DEPLOYMENT,
                        "e": entity_id,
                        "s": f"{name} appears in session {index % 19}",
                    },
                )
        connection.execute(text("ANALYZE entities"))
        connection.execute(text("ANALYZE aliases"))
    return active, profiled


def test_measured_shape_load(database_engine: Engine) -> None:
    """(a) an unchanged document makes no identity work; (b) constant SQL per batch."""
    active, profiled = _seed_measured_shape(database_engine)
    world = _World(database_engine)
    world.publish(*profiled)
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

    # (b) every profile changed: constant statements per batch, <= 15 pairs per root.
    with database_engine.begin() as connection:
        request_identity_checks_on(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            entity_ids=profiled,
            interval_s=_HOUR,
        )
    statements.clear()
    event.listen(database_engine, "before_cursor_execute", record)
    try:
        report = world.run()
    finally:
        event.remove(database_engine, "before_cursor_execute", record)
    assert report.checks == len(profiled)
    assert report.pairs_asked <= 15 * len(profiled)
    batches: list[int] = []
    for statement in statements:
        if (
            "FROM identity_check_requests" in statement
            and "ORDER BY requested_at" in statement
        ):
            batches.append(0)
        elif batches:
            batches[-1] += 1
    full_batches = batches[:-1]  # the last take finds nothing
    assert len(full_batches) == -(-len(profiled) // 256)
    assert max(full_batches) <= 20, full_batches
    assert len(set(active)) == 1364


def test_nomination_plans_use_the_indexes(database_engine: Engine) -> None:
    """EXPLAIN: GIN and HNSW indexes, no sequential scan on aliases or entities."""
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
                    " WHERE entity_id = ANY(:ids) ORDER BY 1 LIMIT 3"
                ),
                {"ids": sources},
            )
        ]
        connection.execute(SET_SIMILARITY_THRESHOLD)
        gather_plan = connection.execute(
            text("EXPLAIN (FORMAT JSON) " + str(GATHER_NEIGHBORHOOD_MANY)),
            {"deployment_id": _DEPLOYMENT, "lemmas": lemmas},
        ).scalar_one()
        connection.execute(_SET_HNSW_STRICT_ORDER)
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
