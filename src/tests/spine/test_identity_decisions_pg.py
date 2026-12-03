"""PostgreSQL proofs for explicit pair decisions and unmerge (D166 §8.4, §15 11(a)).

Every Jev answer comes from :class:`RecordingSystemOne`; no provider is ever
called. Names follow the LoCoMo style (Caroline, Melanie, Nate) or are
invented neutral examples.
"""

from collections.abc import Iterator
from collections.abc import Mapping
from datetime import datetime
from datetime import UTC
from itertools import count
from pathlib import Path
from typing import Any
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.adapters.testing import identity_answer
from rememberstack.adapters.testing import NoopCostMeter
from rememberstack.adapters.testing import RecordingProfileRefresher
from rememberstack.adapters.testing import RecordingSystemOne
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import IngestPrincipal
from rememberstack.model import IngestPrincipalKind
from rememberstack.model import PairDecisionError
from rememberstack.model import UnmergeError
from rememberstack.ports.profile_refresher import ProfileRefresherPort
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import EntityProfileRefresher
from rememberstack.spine.identity_convergence import canonical_pair
from rememberstack.spine.identity_convergence import IdentityConvergence
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_decisions import decide_pair
from rememberstack.spine.identity_decisions import PairDecision
from rememberstack.spine.identity_decisions import PairDecisionResult
from rememberstack.spine.identity_decisions import record_principal
from rememberstack.spine.identity_merges import apply_merge
from rememberstack.spine.identity_merges import unmerge
from rememberstack.spine.identity_merges import UnmergeResult
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database
from tests.surfaces.lineage_seed import seed_live_document_lineage

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT = UUID("d1660000-0000-0000-0000-0000000000dd")
_EMBED_MODEL = "d166-decisions-embed"
_HOUR = 3600.0
_OFFSETS = count(1)
_RETIRED_AT = datetime(2026, 1, 1, tzinfo=UTC)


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
            "ingest_principals",
        ):
            connection.execute(text(f"TRUNCATE TABLE {table} CASCADE"))
        connection.execute(text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT,
            slug="d166-decisions",
            name="D166 explicit decision proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


# --- helpers ---------------------------------------------------------------


def _entity(engine: Engine, name: str) -> UUID:
    """One active entity with one alias and one fact; created in call order."""
    entity_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                " normalized_name, created_at) VALUES (:e, :d, :n, lower(:n),"
                " now() - make_interval(days => 1000) + make_interval(secs => :o))"
            ),
            {"e": entity_id, "d": _DEPLOYMENT, "n": name, "o": next(_OFFSETS)},
        )
        connection.execute(
            text(
                "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                " alias_text, normalized_lemma, provenance)"
                " VALUES (:a, :d, :e, :t, lower(:t), 'source')"
            ),
            {"a": uuid4(), "d": _DEPLOYMENT, "e": entity_id, "t": name},
        )
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:o, :d, :e, :s, 1, 'd166')"
            ),
            {
                "o": uuid4(),
                "d": _DEPLOYMENT,
                "e": entity_id,
                "s": f"{name} talked about a trip ({entity_id.hex[:6]})",
            },
        )
    return entity_id


def _refresher(engine: Engine) -> EntityProfileRefresher:
    return EntityProfileRefresher(
        engine=engine,
        model_provider=FakeModelProvider(),
        embedding_model=_EMBED_MODEL,
        identity_interval_s=_HOUR,
    )


def _decide(
    engine: Engine,
    entity_a: UUID,
    entity_b: UUID,
    decision: PairDecision,
    *,
    principal_id: UUID | None = None,
    refresher: ProfileRefresherPort | None = None,
) -> PairDecisionResult:
    return decide_pair(
        engine=engine,
        profile_refresher=refresher or _refresher(engine),
        deployment_id=_DEPLOYMENT,
        entity_a=entity_a,
        entity_b=entity_b,
        decision=decision,
        principal_id=principal_id,
        identity_interval_s=_HOUR,
    )


def _unmerge(
    engine: Engine,
    merge_id: UUID,
    *,
    principal_id: UUID | None = None,
    refresher: ProfileRefresherPort | None = None,
) -> UnmergeResult:
    return unmerge(
        engine=engine,
        profile_refresher=refresher or _refresher(engine),
        deployment_id=_DEPLOYMENT,
        merge_id=merge_id,
        principal_id=principal_id,
        identity_interval_s=_HOUR,
    )


def _auto_merge(engine: Engine, survivor: UUID, absorbed: UUID) -> UUID:
    """An automatic merge, as the identity job applies it."""
    with engine.begin() as connection:
        merge_id = apply_merge(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            survivor_id=survivor,
            absorbed_id=absorbed,
            trigger_lemmas=[],
            evidence={"basis": "identity_pair_verdict"},
            blast_radius=1,
            decided_by="auto",
        )
    assert merge_id is not None
    return merge_id


def _principal(engine: Engine, ref: str) -> UUID:
    return record_principal(
        engine=engine,
        deployment_id=_DEPLOYMENT,
        principal=IngestPrincipal(kind=IngestPrincipalKind.USER, external_ref=ref),
    )


def _root(engine: Engine, entity_id: UUID) -> UUID:
    with engine.connect() as connection:
        status, merged_into = connection.execute(
            text("SELECT status::text, merged_into FROM entities WHERE entity_id=:e"),
            {"e": entity_id},
        ).one()
    return entity_id if status == "active" else _root(engine, UUID(str(merged_into)))


def _link(engine: Engine, first: UUID, second: UUID) -> dict[str, Any] | None:
    low, high = canonical_pair(first, second)
    with engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    "SELECT basis::text AS basis, created_by::text AS created_by,"
                    " is_effective, principal_id, reason, retired_at,"
                    " retired_by_decision_id, source_decision_id,"
                    " source_resolver_version, created_at"
                    " FROM resolution_exclusions WHERE deployment_id = :d"
                    " AND entity_id_low = :low AND entity_id_high = :high"
                ),
                {"d": _DEPLOYMENT, "low": low, "high": high},
            )
            .mappings()
            .one_or_none()
        )
    return dict(row) if row is not None else None


def _links(engine: Engine) -> set[frozenset[UUID]]:
    with engine.connect() as connection:
        return {
            frozenset((UUID(str(low)), UUID(str(high))))
            for low, high in connection.execute(
                text(
                    "SELECT entity_id_low, entity_id_high FROM resolution_exclusions"
                    " WHERE deployment_id = :d"
                ),
                {"d": _DEPLOYMENT},
            )
        }


def _event(engine: Engine, merge_id: UUID) -> dict[str, Any]:
    with engine.connect() as connection:
        return dict(
            connection.execute(
                text(
                    "SELECT merge_id, survivor_id, absorbed_id,"
                    " decided_by::text AS decided_by, principal_id, reversed_by,"
                    " evidence, merge_seq FROM merge_events WHERE merge_id = :m"
                ),
                {"m": merge_id},
            )
            .mappings()
            .one()
        )


def _count(engine: Engine, table: str) -> int:
    with engine.connect() as connection:
        return connection.execute(
            text(f"SELECT count(*) FROM {table} WHERE deployment_id = :d"),
            {"d": _DEPLOYMENT},
        ).scalar_one()


def _requests(engine: Engine) -> set[UUID]:
    with engine.connect() as connection:
        return {
            UUID(str(value))
            for value in connection.execute(
                text(
                    "SELECT entity_id FROM identity_check_requests"
                    " WHERE deployment_id = :d"
                ),
                {"d": _DEPLOYMENT},
            ).scalars()
        }


def _clear_requests(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM identity_check_requests WHERE deployment_id = :d"),
            {"d": _DEPLOYMENT},
        )
        connection.execute(
            text("DELETE FROM processing_state WHERE deployment_id = :d"),
            {"d": _DEPLOYMENT},
        )


def _slots(engine: Engine) -> int:
    with engine.connect() as connection:
        return connection.execute(
            text(
                "SELECT count(*) FROM processing_state WHERE deployment_id = :d"
                " AND stage = 'converge_identities'"
            ),
            {"d": _DEPLOYMENT},
        ).scalar_one()


def _profiled(engine: Engine, entity_id: UUID) -> int:
    with engine.connect() as connection:
        return connection.execute(
            text(
                "SELECT num_nonnulls(profile_summary, embedding, embedding_model,"
                " embedding_input_policy_version, embedding_text_hash)"
                " FROM entities WHERE entity_id = :e"
            ),
            {"e": entity_id},
        ).scalar_one()


def _identity_state(
    engine: Engine,
) -> tuple[tuple[tuple[str, str, str], ...], tuple[tuple[str, str], ...]]:
    """Redirects and effective cannot-links: the identity state of a deployment."""
    with engine.connect() as connection:
        redirects = sorted(
            (str(entity_id), status, str(merged_into))
            for entity_id, status, merged_into in connection.execute(
                text(
                    "SELECT entity_id, status::text, merged_into FROM entities"
                    " WHERE deployment_id = :d"
                ),
                {"d": _DEPLOYMENT},
            )
        )
        links = sorted(
            (str(low), str(high))
            for low, high in connection.execute(
                text(
                    "SELECT entity_id_low, entity_id_high FROM resolution_exclusions"
                    " WHERE deployment_id = :d AND is_effective"
                ),
                {"d": _DEPLOYMENT},
            )
        )
    return tuple(redirects), tuple(links)


def _run_job_until_quiet(engine: Engine) -> list[frozenset[str]]:
    """Publish every profile and run the job, answering ``same`` to every pair,
    until a run merges nothing. Returns the name pairs Jev was asked."""
    _support_facts(engine)
    _refresher(engine).refresh_many(deployment_id=_DEPLOYMENT, entity_ids=_all(engine))

    def same(state: Mapping[str, Any]) -> dict[str, Any]:
        del state
        return identity_answer(
            choice="same", p_same=0.99, p_different=0.005, p_insufficient=0.005
        )

    jev = RecordingSystemOne(script=same)
    job = IdentityConvergence(
        engine=engine,
        systemone=jev,
        model="jev-1.14",
        wire_model="typesafe/jev-1.14",
        profile_refresher=_refresher(engine),
        embedding_model=_EMBED_MODEL,
        settings=IdentityConvergenceSettings(auto_merge_enabled=True, interval_s=_HOUR),
    )
    with engine.begin() as connection:  # the target a completed setup records (§9)
        connection.execute(
            text(
                "INSERT INTO identity_convergence_generations"
                " (deployment_id, generation, seeded_at) VALUES (:d, :g, now())"
                " ON CONFLICT (deployment_id) DO UPDATE"
                " SET generation = EXCLUDED.generation"
            ),
            {"d": _DEPLOYMENT, "g": job.generation},
        )
    for _ in range(6):
        report = job.run(
            deployment_id=_DEPLOYMENT, meter=NoopCostMeter(), ignore_retry_after=True
        )
        if report.merges == 0:
            break
    return [
        frozenset(
            (call.state["entity_a"]["names"][0], call.state["entity_b"]["names"][0])
        )
        for call in jev.calls
    ]


def _support_facts(engine: Engine) -> None:
    """One live supporting claim for every fact without evidence, as
    extraction gives every fact: only supported facts are shown to Jev."""
    doc_id, chunk_id = uuid4(), uuid4()
    with engine.begin() as connection:
        seed_live_document_lineage(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            doc_id=doc_id,
            chunk_ids=(chunk_id,),
            label=f"d166-decisions-{doc_id.hex[:8]}",
            title="conv-30 session (facts)",
        )
        connection.execute(
            text(
                """
                WITH missing AS MATERIALIZED (
                  SELECT o.observation_id AS fact_id, o.statement AS body,
                         gen_random_uuid() AS claim_id
                  FROM observations o
                  WHERE o.deployment_id = :d
                    AND NOT EXISTS (
                      SELECT 1 FROM observation_evidence e
                      WHERE e.deployment_id = o.deployment_id
                        AND e.observation_id = o.observation_id)
                ), new_claims AS (
                  INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id,
                    claim_text, source_span, char_start, char_end, anchor_ok,
                    window_membership_ok, extractor_version)
                  SELECT claim_id, :d, :doc, :chunk, body, body, 0, 1, true, true,
                         'd166'
                  FROM missing
                )
                INSERT INTO observation_evidence (deployment_id, observation_id,
                  claim_id, stance, normalizer_version, doc_id)
                SELECT :d, fact_id, claim_id, 'supports', 'd166', :doc FROM missing
                """
            ),
            {"d": _DEPLOYMENT, "doc": doc_id, "chunk": chunk_id},
        )


def _all(engine: Engine) -> tuple[UUID, ...]:
    with engine.connect() as connection:
        return tuple(
            UUID(str(value))
            for value in connection.execute(
                text("SELECT entity_id FROM entities WHERE deployment_id = :d"),
                {"d": _DEPLOYMENT},
            ).scalars()
        )


# --- keep_apart on two roots -------------------------------------------------


def test_keep_apart_on_two_roots_links_the_named_ids_and_upgrades_an_automatic_row(
    database_engine: Engine,
) -> None:
    """The explicit link joins the two named ids (not their roots), with the
    principal and the fixed reason; an automatic row for the pair becomes
    explicit with its provenance cleared; both roots and a slot are queued;
    a repeat finds its result in place."""
    root = _entity(database_engine, "Caroline")
    member = _entity(database_engine, "Caroline B.")
    other = _entity(database_engine, "Melanie")
    _auto_merge(database_engine, root, member)
    with database_engine.begin() as connection:
        low, high = canonical_pair(member, other)
        connection.execute(
            text(
                "INSERT INTO resolution_exclusions (deployment_id, entity_id_low,"
                " entity_id_high, reason, created_by, basis, is_effective,"
                " source_decision_id, source_resolver_version) VALUES (:d, :low,"
                " :high, 'pair_different p=0.97', 'auto', 'supported_different',"
                " true, :source, 'resolver-test')"
            ),
            {"d": _DEPLOYMENT, "low": low, "high": high, "source": uuid4()},
        )
    _clear_requests(database_engine)
    principal = _principal(database_engine, "user:keep-apart")

    result = _decide(
        database_engine, member, other, "keep_apart", principal_id=principal
    )

    assert result.roots == (root, other)
    assert result.merge_id is None
    link = _link(database_engine, member, other)
    assert link is not None
    assert (link["basis"], link["created_by"], link["is_effective"]) == (
        "human",
        "human",
        True,
    )
    assert link["principal_id"] == principal
    assert link["reason"] == "explicit:keep_apart"
    assert link["source_decision_id"] is None
    assert link["source_resolver_version"] is None
    assert _link(database_engine, root, other) is None  # not between the roots
    assert _requests(database_engine) == {root, other}
    assert _slots(database_engine) == 1

    _decide(database_engine, member, other, "keep_apart", principal_id=principal)
    assert _link(database_engine, member, other) == link
    assert _count(database_engine, "merge_events") == 1


def test_the_job_never_merges_across_a_keep_apart_also_after_an_unmerge(
    database_engine: Engine,
) -> None:
    """With every pair answered ``same``, the job merges a control pair but
    never nominates the kept-apart closures — also once the named member is
    later unmerged from its root."""
    control_a = _entity(database_engine, "Melanie")
    control_b = _entity(database_engine, "Melanie")
    root = _entity(database_engine, "Caroline")
    member = _entity(database_engine, "Caroline")
    other = _entity(database_engine, "Caroline")
    absorbed_member = _auto_merge(database_engine, root, member)
    _decide(database_engine, member, other, "keep_apart")

    asked = _run_job_until_quiet(database_engine)

    assert _root(database_engine, control_b) == _root(database_engine, control_a)
    assert _root(database_engine, other) != _root(database_engine, member)
    assert frozenset(("Caroline",)) not in asked  # never nominated

    _unmerge(database_engine, absorbed_member)
    _run_job_until_quiet(database_engine)

    # the root may now absorb ``other``; the named member stays apart from it
    assert _root(database_engine, other) != _root(database_engine, member)
    assert _root(database_engine, root) != _root(database_engine, member)
    assert _link(database_engine, member, other)["is_effective"]  # type: ignore[index]


# --- keep_apart inside one closure: refused ---------------------------------


def test_keep_apart_in_one_closure_refuses_naming_the_path_merges(
    database_engine: Engine,
) -> None:
    """Two ids already in one closure: ``keep_apart`` writes nothing and is
    refused with code ``already_merged`` and the unreversed forward merge
    events on the redirect-tree path between them — both sibling edges, every
    edge from a descendant up to its ancestor, never an edge off the path —
    while a path edge with no merge event contributes nothing."""
    anchor = _entity(database_engine, "Nate")
    first = _entity(database_engine, "Nate one")
    second = _entity(database_engine, "Nate two")
    deep = _entity(database_engine, "Nate deep")
    legacy = _entity(database_engine, "Nate legacy")
    to_deep = _auto_merge(database_engine, first, deep)
    to_first = _auto_merge(database_engine, anchor, first)
    to_second = _decide(database_engine, anchor, second, "merge").merge_id
    assert to_second is not None
    with database_engine.begin() as connection:  # a redirect older than events
        connection.execute(
            text(
                "UPDATE entities SET status = 'merged', merged_into = :a"
                " WHERE entity_id = :e"
            ),
            {"a": anchor, "e": legacy},
        )
    _clear_requests(database_engine)
    before = (
        _identity_state(database_engine),
        _count(database_engine, "merge_events"),
        _count(database_engine, "resolution_exclusions"),
    )

    for (a, b), expected in (
        ((first, second), (to_first, to_second)),  # siblings
        ((second, first), (to_second, to_first)),
        ((deep, anchor), (to_deep, to_first)),  # descendant and its ancestor
        ((first, deep), (to_deep,)),
        ((legacy, second), (to_second,)),  # the event-less edge names nothing
        ((legacy, anchor), ()),
    ):
        with pytest.raises(PairDecisionError, match="already merged") as refused:
            _decide(database_engine, a, b, "keep_apart")
        assert refused.value.code == "already_merged"
        assert refused.value.merge_ids == expected
        for merge_id in expected:
            assert str(merge_id) in str(refused.value)

    assert (
        _identity_state(database_engine),
        _count(database_engine, "merge_events"),
        _count(database_engine, "resolution_exclusions"),
    ) == before
    assert _requests(database_engine) == set()
    assert _slots(database_engine) == 0


def test_the_refusal_and_unmerge_never_take_a_reversal_row(
    database_engine: Engine,
) -> None:
    """A reversal is a row another row's ``reversed_by`` names, even after
    forget cleared its evidence: the refusal lists every unreversed forward
    event of a re-merged edge and never the reversal, and unmerge refuses a
    reversal."""
    a = _entity(database_engine, "Caroline")
    b = _entity(database_engine, "Caroline B")
    # B absorbed A once and was undone: its reversal row has the shape of an
    # A←B forward event.
    with database_engine.begin() as connection:
        first = apply_merge(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            survivor_id=b,
            absorbed_id=a,
            trigger_lemmas=[],
            evidence={},
            blast_radius=1,
            decided_by="auto",
        )
    assert first is not None
    reversal = _unmerge(database_engine, first).reversal_id
    with database_engine.begin() as connection:
        connection.execute(
            text("DELETE FROM resolution_exclusions WHERE deployment_id = :d"),
            {"d": _DEPLOYMENT},
        )
    stale = _auto_merge(database_engine, a, b)
    current = uuid4()
    with database_engine.begin() as connection:
        # forget cleared the reversal's evidence; the stale forward event and
        # the current one are both unreversed (a re-merged edge)
        connection.execute(
            text("UPDATE merge_events SET evidence = NULL WHERE merge_id = :m"),
            {"m": reversal},
        )
        connection.execute(
            text(
                "UPDATE merge_events SET decided_at = decided_at - interval '1 day'"
                " WHERE merge_id = :m"
            ),
            {"m": stale},
        )
        connection.execute(
            text(
                "INSERT INTO merge_events (merge_id, deployment_id, survivor_id,"
                " absorbed_id, pre_merge_membership_snapshot, decided_by)"
                " VALUES (:m, :d, :a, :b, '{}'::jsonb, 'auto')"
            ),
            {"m": current, "d": _DEPLOYMENT, "a": a, "b": b},
        )
    assert _event(database_engine, reversal)["reversed_by"] is None

    with pytest.raises(UnmergeError, match="is a reversal"):
        _unmerge(database_engine, reversal)
    with pytest.raises(PairDecisionError) as refused:
        _decide(database_engine, a, b, "keep_apart")

    assert refused.value.merge_ids == (stale, current)
    assert _event(database_engine, current)["reversed_by"] is None


# --- merge --------------------------------------------------------------------


def test_explicit_merge_into_the_older_root_retires_only_automatic_links(
    database_engine: Engine,
) -> None:
    """The merge ignores guards, a ``different`` verdict and every cannot-link;
    it retires the effective automatic links between the two closures, keeps
    an explicit row effective, an already retired row's retirement and a
    legacy row as they were; it is recorded human with the principal and
    queues the survivor; repeating it changes nothing."""
    older = _entity(database_engine, "Caroline")
    older_member = _entity(database_engine, "Caroline O")
    newer = _entity(database_engine, "Caroline N")
    newer_member = _entity(database_engine, "Caroline M")
    newer_other = _entity(database_engine, "Caroline Q")
    _auto_merge(database_engine, older, older_member)
    _auto_merge(database_engine, newer, newer_member)
    _auto_merge(database_engine, newer, newer_other)
    earlier_decision = uuid4()
    rows = {
        "supported": (older_member, newer_member),
        "pair": (older, newer),
        "explicit": (older_member, newer),
        "retired": (older, newer_member),
        "legacy": (older, newer_other),
    }
    with database_engine.begin() as connection:
        for kind, (first, second) in rows.items():
            low, high = canonical_pair(first, second)
            connection.execute(
                text(
                    "INSERT INTO resolution_exclusions (deployment_id, entity_id_low,"
                    " entity_id_high, reason, created_by, basis, is_effective,"
                    " source_decision_id, source_resolver_version, retired_at,"
                    " retired_by_decision_id) VALUES (:d, :low, :high, :reason,"
                    " CAST(:by AS decision_actor),"
                    " CAST(:basis AS resolution_exclusion_basis), :effective,"
                    " :source, :version, :retired_at, :retired_by)"
                ),
                {
                    "d": _DEPLOYMENT,
                    "low": low,
                    "high": high,
                    "reason": kind,
                    "by": "human" if kind == "explicit" else "auto",
                    "basis": {
                        "supported": "supported_different",
                        "pair": "pair_different",
                        "explicit": "human",
                        "retired": "pair_different",
                        "legacy": "legacy_binary",
                    }[kind],
                    "effective": kind not in ("retired", "legacy"),
                    "source": uuid4() if kind == "supported" else None,
                    "version": "resolver-test" if kind == "supported" else None,
                    "retired_at": _RETIRED_AT if kind == "retired" else None,
                    "retired_by": earlier_decision if kind == "retired" else None,
                },
            )
        connection.execute(
            text(
                "INSERT INTO identity_pair_verdicts (deployment_id, entity_id_low,"
                " entity_id_high, low_profile_hash, high_profile_hash, model,"
                " served_model, question_version, state_fingerprint, state_hash,"
                " choice, p_same, p_different, p_insufficient, confidence,"
                " nominated_by) VALUES (:d, :low, :high, 'l', 'h', 'jev-1.14',"
                " 'jev-1.14', 'q', 'f', 's', 'different', 0.01, 0.98, 0.01, 0.98,"
                " ARRAY['spelling'])"
            ),
            dict(
                zip(("low", "high"), canonical_pair(older, newer), strict=True),
                d=_DEPLOYMENT,
            ),
        )
        # both closures span more documents than the hub cap
        for entity_id in (older, newer):
            for _ in range(5):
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
    _clear_requests(database_engine)
    principal = _principal(database_engine, "operator:merge")

    result = _decide(
        database_engine, newer_member, older_member, "merge", principal_id=principal
    )

    assert result.roots == (older,)
    assert result.merge_id is not None
    event = _event(database_engine, result.merge_id)
    assert (event["survivor_id"], event["absorbed_id"]) == (older, newer)
    assert event["decided_by"] == "human"
    assert event["principal_id"] == principal
    assert event["merge_seq"] is not None
    assert event["evidence"]["decision"] == "merge"
    for kind in ("supported", "pair"):
        link = _link(database_engine, *rows[kind])
        assert link is not None
        assert not link["is_effective"]
        assert link["retired_by_decision_id"] == result.merge_id
    explicit = _link(database_engine, *rows["explicit"])
    assert explicit is not None and explicit["is_effective"]
    assert explicit["retired_at"] is None
    retired = _link(database_engine, *rows["retired"])
    assert retired is not None
    assert retired["retired_by_decision_id"] == earlier_decision
    assert retired["retired_at"] == _RETIRED_AT
    legacy = _link(database_engine, *rows["legacy"])
    assert legacy is not None
    assert (legacy["is_effective"], legacy["retired_at"]) == (False, None)
    assert _requests(database_engine) == {older}
    assert _slots(database_engine) == 1

    events = _count(database_engine, "merge_events")
    again = _decide(database_engine, older_member, newer_member, "merge")
    assert again == PairDecisionResult(decision="merge", roots=(older,), merge_id=None)
    assert _count(database_engine, "merge_events") == events


def test_apply_merge_clears_both_profiles_in_the_merge(database_engine: Engine) -> None:
    """§8.2 step 5, §13: the survivor's and the absorbed row's profile
    columns are cleared in the merge transaction."""
    survivor = _entity(database_engine, "Melanie")
    absorbed = _entity(database_engine, "Melanie S")
    _refresher(database_engine).refresh_many(
        deployment_id=_DEPLOYMENT, entity_ids=(survivor, absorbed)
    )
    assert _profiled(database_engine, survivor) == 5
    assert _profiled(database_engine, absorbed) == 5

    _auto_merge(database_engine, survivor, absorbed)

    assert _profiled(database_engine, survivor) == 0
    assert _profiled(database_engine, absorbed) == 0


@pytest.mark.parametrize("kind", ["identical", "unknown", "retired", "unrooted"])
def test_decide_pair_refuses_without_writing(
    database_engine: Engine, kind: str
) -> None:
    """Identical, unknown, retired and unrooted ids are refused, nothing written."""
    a = _entity(database_engine, "Nate")
    b = _entity(database_engine, "Nate B")
    if kind == "retired":
        with database_engine.begin() as connection:
            connection.execute(
                text("UPDATE entities SET status = 'retired' WHERE entity_id = :e"),
                {"e": b},
            )
    if kind == "unrooted":
        gone = _entity(database_engine, "Nate gone")
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE entities SET status = 'merged', merged_into = :g"
                    " WHERE entity_id = :e"
                ),
                {"g": gone, "e": b},
            )
            connection.execute(
                text("UPDATE entities SET status = 'retired' WHERE entity_id = :g"),
                {"g": gone},
            )
    other = {"identical": a, "unknown": uuid4()}.get(kind, b)
    before = _identity_state(database_engine)

    for decision in ("merge", "keep_apart"):
        with pytest.raises(PairDecisionError):
            _decide(database_engine, a, other, decision)  # type: ignore[arg-type]

    assert _identity_state(database_engine) == before
    assert _count(database_engine, "merge_events") == 0
    assert _count(database_engine, "resolution_exclusions") == 0


# --- explicit links bind again ----------------------------------------------


@pytest.mark.parametrize(
    "separations",
    [
        ("unmerge_m",),
        ("unmerge_x",),
        ("unmerge_m", "unmerge_x"),
        ("unmerge_x", "unmerge_m"),
    ],
)
def test_explicit_links_bind_again_after_explicit_reversals(
    database_engine: Engine, separations: tuple[str, ...]
) -> None:
    """keep_apart(X, Y), then an explicit merge M of their roots: the link
    stays effective and unconsulted. Any explicit reversal that separates X
    and Y — unmerging M, unmerging the merge that brought X into its side, or
    both in either order — leaves the job unable to nominate or merge them,
    with no write to the row."""
    p = _entity(database_engine, "Nate")
    x = _entity(database_engine, "Nate")
    y = _entity(database_engine, "Nate")
    brought_x = _auto_merge(database_engine, p, x)
    principal = _principal(database_engine, "user:bind-again")
    _decide(database_engine, x, y, "keep_apart", principal_id=principal)
    link = _link(database_engine, x, y)
    merged = _decide(database_engine, x, y, "merge")
    assert merged.roots == (p,) and merged.merge_id is not None
    assert _link(database_engine, x, y) == link  # effective, untouched

    for separation in separations:
        if separation == "unmerge_m":
            _unmerge(database_engine, merged.merge_id)
        else:
            _unmerge(database_engine, brought_x)

    assert _root(database_engine, x) != _root(database_engine, y)
    assert _link(database_engine, x, y) == link  # never written again
    # Only the old explicit row may keep X and Y apart now: drop the links
    # the reversals wrote, then let the job answer ``same`` to every pair.
    low, high = canonical_pair(x, y)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "DELETE FROM resolution_exclusions WHERE deployment_id = :d"
                " AND (entity_id_low, entity_id_high) <> (:low, :high)"
            ),
            {"d": _DEPLOYMENT, "low": low, "high": high},
        )
    _run_job_until_quiet(database_engine)
    assert _root(database_engine, x) != _root(database_engine, y)
    assert _link(database_engine, x, y) == link


# --- unmerge -------------------------------------------------------------------


def test_unmerge_links_stamps_clears_and_queues(database_engine: Engine) -> None:
    """A sibling unmerge (the anchor absorbed B, then C; B is split off):
    the reversal row and the ``(survivor, absorbed)`` explicit link carry the
    principal, the live root's and the restored entity's profiles are cleared
    in the transaction, the live roots are queued, no review row is written,
    and the job does not re-merge the pair."""
    anchor = _entity(database_engine, "Melanie")
    b = _entity(database_engine, "Melanie")
    c = _entity(database_engine, "Melanie C")
    sibling = _auto_merge(database_engine, anchor, b)
    _auto_merge(database_engine, anchor, c)
    _refresher(database_engine).refresh_many(
        deployment_id=_DEPLOYMENT, entity_ids=(anchor,)
    )
    with database_engine.begin() as connection:  # a stale member-local profile
        connection.execute(
            text("UPDATE entities SET profile_summary = 'stale' WHERE entity_id = :e"),
            {"e": b},
        )
    _clear_requests(database_engine)
    principal = _principal(database_engine, "agent:unmerge")

    result = _unmerge(
        database_engine,
        sibling,
        principal_id=principal,
        refresher=RecordingProfileRefresher(),
    )

    assert not result.already_reversed and not result.snapshot_erased
    assert (result.restored, result.kept, result.erased, result.pending) == (0, 0, 0, 0)
    reversal = _event(database_engine, result.reversal_id)
    assert reversal["principal_id"] == principal
    assert (reversal["survivor_id"], reversal["absorbed_id"]) == (b, anchor)
    link = _link(database_engine, anchor, b)
    assert link is not None
    assert (link["basis"], link["is_effective"], link["principal_id"]) == (
        "human",
        True,
        principal,
    )
    assert link["reason"] == f"explicit:unmerge:{sibling}"
    assert _profiled(database_engine, anchor) == 0
    assert _profiled(database_engine, b) == 0
    assert _requests(database_engine) == {anchor, b}
    assert _root(database_engine, c) == anchor
    assert _count(database_engine, "review_queue") == 0

    _run_job_until_quiet(database_engine)
    assert _root(database_engine, b) == b  # not re-merged


def test_unmerge_check_order_and_refusals(database_engine: Engine) -> None:
    """Unknown id and a reversal's id are refused; an already reversed merge
    returns its reversal before any redirect check; an unreversed merge
    whose absorbed entity was retired or moved, or whose survivor no longer
    ends in an active root, is refused writing nothing."""
    with pytest.raises(UnmergeError, match="does not exist"):
        _unmerge(database_engine, uuid4())

    survivor = _entity(database_engine, "Caroline")
    absorbed = _entity(database_engine, "Caroline A")
    merge_id = _auto_merge(database_engine, survivor, absorbed)
    reversal = _unmerge(database_engine, merge_id).reversal_id
    with database_engine.begin() as connection:  # forgotten afterwards
        connection.execute(
            text("UPDATE entities SET status = 'retired' WHERE entity_id = :e"),
            {"e": absorbed},
        )
    again = _unmerge(database_engine, merge_id)
    assert again.already_reversed and again.reversal_id == reversal

    cases = {}
    for case in ("absorbed_retired", "stale_redirect", "survivor_retired"):
        s = _entity(database_engine, f"Nate {case}")
        x = _entity(database_engine, f"Nate {case} x")
        cases[case] = (s, x, _auto_merge(database_engine, s, x))
    elsewhere = _entity(database_engine, "Nate elsewhere")
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities SET status = 'retired', merged_into = NULL"
                " WHERE entity_id = :e"
            ),
            {"e": cases["absorbed_retired"][1]},
        )
        connection.execute(
            text("UPDATE entities SET merged_into = :o WHERE entity_id = :e"),
            {"o": elsewhere, "e": cases["stale_redirect"][1]},
        )
        connection.execute(
            text("UPDATE entities SET status = 'retired' WHERE entity_id = :e"),
            {"e": cases["survivor_retired"][0]},
        )
    before = (_identity_state(database_engine), _count(database_engine, "merge_events"))
    for case, (_, _, case_merge) in cases.items():
        with pytest.raises(UnmergeError):
            _unmerge(database_engine, case_merge)
        assert _event(database_engine, case_merge)["reversed_by"] is None, case
    assert (
        _identity_state(database_engine),
        _count(database_engine, "merge_events"),
    ) == before


def test_unmerge_reports_an_erased_snapshot(database_engine: Engine) -> None:
    """A merge whose snapshot forget scrubbed is still reversed, reporting
    ``snapshot_erased``."""
    survivor = _entity(database_engine, "Melanie")
    absorbed = _entity(database_engine, "Melanie x")
    merge_id = _auto_merge(database_engine, survivor, absorbed)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE merge_events SET pre_merge_membership_snapshot ="
                " '{}'::jsonb, evidence = NULL WHERE merge_id = :m"
            ),
            {"m": merge_id},
        )

    result = _unmerge(database_engine, merge_id)

    assert result.snapshot_erased
    assert _root(database_engine, absorbed) == absorbed


@pytest.mark.parametrize("order", ["inner_first", "outer_first"])
def test_reversals_of_one_component_commute(
    database_engine: Engine, order: str
) -> None:
    """Reversing C-into-B and B-into-A in either order ends in the same
    identity state (redirects and cannot-links)."""
    a = UUID("00000000-0000-4000-8000-00000000000a")
    b = UUID("00000000-0000-4000-8000-00000000000b")
    c = UUID("00000000-0000-4000-8000-00000000000c")
    with database_engine.begin() as connection:
        for entity_id, name in ((a, "Nate A"), (b, "Nate B"), (c, "Nate C")):
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                    " normalized_name) VALUES (:e, :d, :n, lower(:n))"
                ),
                {"e": entity_id, "d": _DEPLOYMENT, "n": name},
            )
    inner = _auto_merge(database_engine, b, c)
    outer = _auto_merge(database_engine, a, b)

    for merge_id in (inner, outer) if order == "inner_first" else (outer, inner):
        _unmerge(database_engine, merge_id)

    redirects, links = _identity_state(database_engine)
    assert {status for _, status, _ in redirects} == {"active"}
    assert set(links) == {
        tuple(str(value) for value in canonical_pair(b, c)),
        tuple(str(value) for value in canonical_pair(a, b)),
    }


# --- principals ----------------------------------------------------------------


def test_only_explicit_rows_carry_a_principal_and_deleting_it_nulls_them(
    database_engine: Engine,
) -> None:
    """The checks refuse a principal on an automatic merge event or
    cannot-link; deleting the principal nulls ``principal_id`` and keeps the
    decisions."""
    a = _entity(database_engine, "Caroline")
    b = _entity(database_engine, "Caroline B")
    c = _entity(database_engine, "Caroline C")
    principal = _principal(database_engine, "user:to-delete")
    assert _principal(database_engine, "user:to-delete") == principal  # upsert
    _decide(database_engine, a, b, "keep_apart", principal_id=principal)
    merged = _decide(database_engine, a, c, "merge", principal_id=principal)
    assert merged.merge_id is not None

    low, high = canonical_pair(b, c)
    with pytest.raises(IntegrityError, match="ck_resolution_exclusions_principal"):
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO resolution_exclusions (deployment_id, entity_id_low,"
                    " entity_id_high, created_by, basis, is_effective, principal_id)"
                    " VALUES (:d, :low, :high, 'auto', 'pair_different', true, :p)"
                ),
                {"d": _DEPLOYMENT, "low": low, "high": high, "p": principal},
            )
    with pytest.raises(IntegrityError, match="ck_merge_events_principal"):
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO merge_events (merge_id, deployment_id, survivor_id,"
                    " absorbed_id, pre_merge_membership_snapshot, decided_by,"
                    " principal_id) VALUES (:m, :d, :s, :x, '{}'::jsonb, 'auto', :p)"
                ),
                {"m": uuid4(), "d": _DEPLOYMENT, "s": b, "x": c, "p": principal},
            )

    with database_engine.begin() as connection:
        connection.execute(
            text("DELETE FROM ingest_principals WHERE principal_id = :p"),
            {"p": principal},
        )

    link = _link(database_engine, a, b)
    assert link is not None and link["principal_id"] is None and link["is_effective"]
    event = _event(database_engine, merged.merge_id)
    assert event["principal_id"] is None and event["decided_by"] == "human"
