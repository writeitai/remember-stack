"""Reversible merges: snapshot replay and kept supersessions (D21, D166 §8.4).

The merge and unmerge machinery moved to ``spine/identity_merges.py`` with D166;
these proofs keep it covered.

The spike scenario: two entities are merged; a supersession is adjudicated
under the merged identity across what were originally two different
endpoints; the merge is reversed. The findings these tests lock:
identity-set blocking makes the merged identity's history one person's
history; a cross-identity closure survives un-merge as decided — never
silently reopened — and is recorded on the reversal event
(``evidence.kept_supersessions``), with no review item (D166 §8.4, §13).
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import event
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.adapters.testing import RecordingProfileRefresher
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import MergeApplicationError
from rememberstack.model import UnmergeError
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import EntityProfileRefresher
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.identity_merges import apply_merge
from rememberstack.spine.identity_merges import unmerge
from rememberstack.spine.identity_merges import UnmergeResult
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("b1000000-0000-0000-0000-000000000001")


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head and expose the accepted PostgreSQL integration engine."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip(
            "REMEMBERSTACK_DATABASE_URL is required for real PostgreSQL ripple proofs"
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


@pytest.fixture(autouse=True)
def bootstrapped_deployment(database_engine: Engine) -> None:
    """A fresh deployment per proof."""
    with database_engine.begin() as connection:
        for table in (
            "review_queue",
            "merge_events",
            "relation_adjudications",
            "relation_evidence",
            "relations",
            "claims",
            "aliases",
            "resolution_decisions",
            "mentions",
        ):
            connection.execute(statement=text(f"TRUNCATE TABLE {table} CASCADE"))
        connection.execute(statement=text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="ripple-test",
            name="Un-merge ripple proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


def _entity(*, engine: Engine, name: str) -> UUID:
    """One active Person entity."""
    entity_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id,"
                " canonical_name, normalized_name)"
                " VALUES (:e, :d, :n, lower(:n))"
            ),
            {"e": entity_id, "d": _DEPLOYMENT_ID, "n": name},
        )
    return entity_id


def _relation(
    *, engine: Engine, subject: UUID, object_: UUID, prior: UUID | None = None
) -> UUID:
    """Apply a source-grounded job change through the ordinary fact writer."""
    from tests.fact_application_support import WriterCase

    case = WriterCase(
        engine=engine,
        deployment_id=_DEPLOYMENT_ID,
        subject_id=subject,
        object_id=object_,
    )
    day = 12 if prior else 10
    # The first spell on an entity is decided deterministically (contract §8):
    # no model call, so its window comes only from the normalizer's attribution.
    # Leave it undated so the successor's explicit cap is the first end date.
    claim, app = case.stage(
        day=day, kind="relation", predicate="works_for", uses_claim_window=bool(prior)
    )
    if prior is None:
        case.decide(
            decision={
                "target": {"new_handle": "job"},
                "new_facts": [{"handle": "job", "assertion_application_id": str(app)}],
            }
        )
        return UUID(case.apply(app=app)["fact_id"])
    updates = (
        []
        if prior is None
        else [
            {
                "target": {"fact_id": str(prior)},
                "window": {
                    "window": {
                        "valid_from": "2022-05-10T00:00:00Z",
                        "valid_until": "2022-05-12T00:00:00Z",
                        "valid_precision": "day",
                    },
                    "supporting_claim_ids": [str(claim)],
                },
            }
        ]
    )
    case.decide(
        decision={
            "target": {"new_handle": "job"},
            "new_facts": [{"handle": "job", "assertion_application_id": str(app)}],
            "window": {
                "window": {
                    "valid_from": f"2022-05-{day:02d}T00:00:00Z",
                    "valid_precision": "open",
                },
                "supporting_claim_ids": [str(claim)],
            },
            "updates": updates,
        }
    )
    return UUID(case.apply(app=app)["fact_id"])


def _reversal_evidence(*, engine: Engine, reversal_id: UUID) -> dict[str, Any]:
    """The evidence recorded on one reversal event."""
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT evidence FROM merge_events WHERE merge_id = :m"),
            {"m": reversal_id},
        ).scalar_one()


def _review_rows(*, engine: Engine) -> int:
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT count(*) FROM review_queue")
        ).scalar_one()


def _unmerge(*, engine: Engine, merge_id: UUID) -> UnmergeResult:
    return unmerge(
        engine=engine,
        profile_refresher=RecordingProfileRefresher(),
        deployment_id=_DEPLOYMENT_ID,
        merge_id=merge_id,
        identity_interval_s=60.0,
    )


def test_merged_identity_blocks_across_endpoints_and_unmerge_keeps_the_closure(
    database_engine: Engine,
) -> None:
    """The full spike scenario, end to end."""
    variant = _entity(engine=database_engine, name="R. Klein")
    canonical = _entity(engine=database_engine, name="Robert Klein")
    oldco = _entity(engine=database_engine, name="OldCo")
    newco = _entity(engine=database_engine, name="NewCo")

    # the absorbed identity's employment spell, pre-merge:
    old_spell = _relation(engine=database_engine, subject=variant, object_=oldco)

    # merge variant -> canonical:
    with database_engine.begin() as connection:
        merge_id = apply_merge(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            survivor_id=canonical,
            absorbed_id=variant,
            trigger_lemmas=["klein"],
            evidence={},
            blast_radius=1,
            decided_by="auto",
        )
    assert merge_id is not None

    # under the MERGED identity, a new employer for the survivor supersedes
    # the absorbed endpoint's spell — identity-set blocking finds it:
    new_spell = _relation(
        engine=database_engine, subject=canonical, object_=newco, prior=old_spell
    )
    with database_engine.connect() as connection:
        closed = connection.execute(
            text("SELECT valid_until FROM relations WHERE relation_id = :r"),
            {"r": old_spell},
        ).scalar_one()
    assert closed is not None  # the merged identity closed the old spell

    # the un-merge: the closure crossed what are now two different people —
    # kept as decided and recorded on the reversal, never silently reopened:
    result = _unmerge(engine=database_engine, merge_id=merge_id)
    with database_engine.connect() as connection:
        still_closed = connection.execute(
            text("SELECT valid_until FROM relations WHERE relation_id = :r"),
            {"r": old_spell},
        ).scalar_one()
    assert still_closed is not None  # no silent reopen
    assert result.kept_supersessions == 1
    evidence = _reversal_evidence(
        engine=database_engine, reversal_id=result.reversal_id
    )
    assert evidence["kept_supersessions"] == [
        {
            "closed_relation_id": str(old_spell),
            "superseding_relation_id": str(new_spell),
        }
    ]
    assert evidence["unmerge_of"] == str(merge_id)
    assert _review_rows(engine=database_engine) == 0  # no review item


def test_same_identity_closures_are_not_recorded(database_engine: Engine) -> None:
    """Codex review: a closure whose BOTH endpoints are the survivor survives
    the un-merge of that survivor's pair unrecorded — only closures that
    STRADDLE the split identities are kept supersessions."""
    survivor = _entity(engine=database_engine, name="Alice")
    variant = _entity(engine=database_engine, name="A. Nova")
    a_co = _entity(engine=database_engine, name="ACo")
    b_co = _entity(engine=database_engine, name="BCo")

    # merge FIRST, then a same-endpoint (survivor/survivor) job change:
    with database_engine.begin() as connection:
        merge_id = apply_merge(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            survivor_id=survivor,
            absorbed_id=variant,
            trigger_lemmas=[],
            evidence={},
            blast_radius=1,
            decided_by="auto",
        )
    assert merge_id is not None
    first = _relation(engine=database_engine, subject=survivor, object_=a_co)
    _relation(engine=database_engine, subject=survivor, object_=b_co, prior=first)

    result = _unmerge(engine=database_engine, merge_id=merge_id)

    with database_engine.connect() as connection:
        closure = connection.execute(
            text(
                "SELECT count(*) FROM relations"
                " WHERE valid_until IS NOT NULL AND subject_entity_id = :s"
            ),
            {"s": survivor},
        ).scalar_one()
    assert closure == 1  # the same-endpoint closure survives, untouched
    assert result.kept_supersessions == 0  # and is not recorded
    evidence = _reversal_evidence(
        engine=database_engine, reversal_id=result.reversal_id
    )
    assert evidence["kept_supersessions"] == []
    assert _review_rows(engine=database_engine) == 0


def test_nested_split_members_are_recorded(database_engine: Engine) -> None:
    """Codex review: unmerging B -> A records a closure whose far side sits on
    C (merged into B) — the scan walks the FULL post-split closures."""
    a = _entity(engine=database_engine, name="A Root")
    b = _entity(engine=database_engine, name="B Mid")
    c = _entity(engine=database_engine, name="C Leaf")
    oldco = _entity(engine=database_engine, name="OldCo2")
    newco = _entity(engine=database_engine, name="NewCo2")

    # C's spell exists; C merges into B, then B merges into A:
    c_spell = _relation(engine=database_engine, subject=c, object_=oldco)
    with database_engine.begin() as connection:
        apply_merge(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            survivor_id=b,
            absorbed_id=c,
            trigger_lemmas=[],
            evidence={},
            blast_radius=1,
            decided_by="auto",
        )
        ba_merge = apply_merge(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            survivor_id=a,
            absorbed_id=b,
            trigger_lemmas=[],
            evidence={},
            blast_radius=1,
            decided_by="auto",
        )
    assert ba_merge is not None

    # under the A=B=C identity, A's new employer closes C's spell (the
    # fully-recursive identity block finds the nested member):
    _relation(engine=database_engine, subject=a, object_=newco, prior=c_spell)
    with database_engine.connect() as connection:
        closed = connection.execute(
            text("SELECT valid_until FROM relations WHERE relation_id = :r"),
            {"r": c_spell},
        ).scalar_one()
    assert closed is not None  # the nested member WAS visible to the block

    # unmerging B -> A: the A-side closure straddles into the B-subtree
    # (C included) — recorded even though neither endpoint equals B:
    result = _unmerge(engine=database_engine, merge_id=ba_merge)
    evidence = _reversal_evidence(
        engine=database_engine, reversal_id=result.reversal_id
    )
    assert [
        entry["closed_relation_id"] for entry in evidence["kept_supersessions"]
    ] == [str(c_spell)]
    assert _review_rows(engine=database_engine) == 0


def test_interior_unmerge_records_against_the_live_roots_whole_closure(
    database_engine: Engine,
) -> None:
    """§8.4: unmerging an interior merge (C into B, then B into A; C is split
    off) records a closure whose other side is A — the live root's whole
    closure after detachment, not only the survivor B's own subtree."""
    a = _entity(engine=database_engine, name="A Top")
    b = _entity(engine=database_engine, name="B Middle")
    c = _entity(engine=database_engine, name="C Bottom")
    oldco = _entity(engine=database_engine, name="OldCo3")
    newco = _entity(engine=database_engine, name="NewCo3")
    c_spell = _relation(engine=database_engine, subject=c, object_=oldco)
    with database_engine.begin() as connection:
        cb_merge = apply_merge(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            survivor_id=b,
            absorbed_id=c,
            trigger_lemmas=[],
            evidence={},
            blast_radius=1,
            decided_by="auto",
        )
        apply_merge(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            survivor_id=a,
            absorbed_id=b,
            trigger_lemmas=[],
            evidence={},
            blast_radius=1,
            decided_by="auto",
        )
    assert cb_merge is not None
    a_spell = _relation(engine=database_engine, subject=a, object_=newco, prior=c_spell)

    result = _unmerge(engine=database_engine, merge_id=cb_merge)

    evidence = _reversal_evidence(
        engine=database_engine, reversal_id=result.reversal_id
    )
    assert evidence["kept_supersessions"] == [
        {"closed_relation_id": str(c_spell), "superseding_relation_id": str(a_spell)}
    ]
    with database_engine.connect() as connection:
        states = {
            UUID(str(entity_id)): str(status)
            for entity_id, status in connection.execute(
                text(
                    "SELECT entity_id, status::text FROM entities"
                    " WHERE entity_id = ANY(:ids)"
                ),
                {"ids": [a, b, c]},
            )
        }
    assert states == {a: "active", b: "merged", c: "active"}  # B stays in A


def test_merge_is_reversible_by_snapshot_replay(database_engine: Engine) -> None:
    """Un-merge (D21): the redirect is removed, the snapshot replayed, the
    reversal event appended and linked; a second call returns the existing
    reversal (``already_reversed``) and a reversal's own id is refused."""
    robert = _entity(engine=database_engine, name="Robert Klein")
    variant = _entity(engine=database_engine, name="R. Klein")
    doc_id = uuid4()
    mention_by_entity = {robert: uuid4(), variant: uuid4()}
    decision_by_entity = {robert: uuid4(), variant: uuid4()}
    surface_by_entity = {robert: "Robert Klein", variant: "R. Klein"}
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents (doc_id, deployment_id, source_kind,"
                " source_ref) VALUES (:doc, :deployment, 'upload', :source)"
            ),
            {"doc": doc_id, "deployment": _DEPLOYMENT_ID, "source": f"u-{doc_id}"},
        )
        for entity_id, mention_id in mention_by_entity.items():
            surface = surface_by_entity[entity_id]
            connection.execute(
                text(
                    "INSERT INTO mentions (mention_id, deployment_id, surface_form,"
                    " normalized_lemma, canonical_name_form, doc_id)"
                    " VALUES (:mention, :deployment, :surface, :lemma,"
                    " :surface, :doc)"
                ),
                {
                    "mention": mention_id,
                    "deployment": _DEPLOYMENT_ID,
                    "surface": surface,
                    "lemma": normalized_lemma(surface=surface),
                    "doc": doc_id,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO resolution_decisions (decision_id, deployment_id,"
                    " mention_id, entity_id, method, confidence, resolver_version)"
                    " VALUES (:decision, :deployment, :mention, :entity,"
                    " 'T0', 1.0, 'test')"
                ),
                {
                    "decision": decision_by_entity[entity_id],
                    "deployment": _DEPLOYMENT_ID,
                    "mention": mention_id,
                    "entity": entity_id,
                },
            )
        merge_id = apply_merge(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            survivor_id=robert,
            absorbed_id=variant,
            trigger_lemmas=[],
            evidence={},
            blast_radius=1,
            decided_by="auto",
        )
    assert merge_id is not None
    # Post-merge, a newer decision re-points the absorbed mention at the survivor.
    absorbed_mention = mention_by_entity[variant]
    supersessor = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO resolution_decisions (decision_id, deployment_id,"
                " mention_id, entity_id, method, confidence, resolver_version)"
                " VALUES (:i, :d, :m, :e, 'T0', 1.0, 'test')"
            ),
            {"i": supersessor, "d": _DEPLOYMENT_ID, "m": absorbed_mention, "e": robert},
        )
        connection.execute(
            text(
                "UPDATE resolution_decisions SET superseded_by = :s"
                " WHERE decision_id = :i"
            ),
            {"s": supersessor, "i": decision_by_entity[variant]},
        )
    refresher = RecordingProfileRefresher()
    result = unmerge(
        engine=database_engine,
        profile_refresher=refresher,
        deployment_id=_DEPLOYMENT_ID,
        merge_id=merge_id,
        identity_interval_s=60.0,
    )
    reversal = result.reversal_id
    assert not result.already_reversed
    assert not result.snapshot_erased
    with database_engine.connect() as connection:
        active = connection.execute(
            text(
                "SELECT count(*) FROM entities WHERE status = 'active'"
                " AND deployment_id = :d AND entity_id = ANY(:ids)"
            ),
            {"d": _DEPLOYMENT_ID, "ids": [robert, variant]},
        ).scalar_one()
        reversed_by = connection.execute(
            text("SELECT reversed_by FROM merge_events WHERE merge_id = :m"),
            {"m": merge_id},
        ).scalar_one()
        live_entity = connection.execute(
            text(
                "SELECT entity_id FROM resolution_decisions"
                " WHERE mention_id = :m AND superseded_by IS NULL"
            ),
            {"m": absorbed_mention},
        ).scalar_one()
        binding_entity = connection.execute(
            text(
                "SELECT entity_id FROM document_entity_bindings"
                " WHERE deployment_id = :deployment AND doc_id = :doc"
                " AND canonical_lemma = :lemma"
            ),
            {
                "deployment": _DEPLOYMENT_ID,
                "doc": doc_id,
                "lemma": normalized_lemma(surface="R. Klein"),
            },
        ).scalar_one()
    assert active == 2  # both Kleins active again
    assert reversed_by == reversal
    assert live_entity == variant  # snapshot replay restored the mention
    assert binding_entity == live_entity
    assert set(refresher.entity_ids) >= {robert, variant}
    again = _unmerge(engine=database_engine, merge_id=merge_id)
    assert again.already_reversed
    assert again.reversal_id == reversal
    with pytest.raises(UnmergeError, match="is a reversal") as refused:
        _unmerge(engine=database_engine, merge_id=reversal)
    assert refused.value.code == "is_reversal"
    with database_engine.connect() as connection:
        events = connection.execute(
            text("SELECT count(*) FROM merge_events")
        ).scalar_one()
    assert events == 2  # the retry and the refusal wrote nothing


def test_unmerge_locks_its_entities_in_one_ascending_pass(
    database_engine: Engine,
) -> None:
    """§8.4, §12: an interior unmerge (C into B, then B into A; C is split
    off) locks the survivor B, the absorbed C and the live root A in exactly
    one ascending-id ``FOR NO KEY UPDATE`` pass, before any entity update."""
    a = _entity(engine=database_engine, name="A Top")
    b = _entity(engine=database_engine, name="B Middle")
    c = _entity(engine=database_engine, name="C Bottom")
    with database_engine.begin() as connection:
        cb_merge = _merge(connection=connection, survivor=b, absorbed=c)
        _merge(connection=connection, survivor=a, absorbed=b)
    assert cb_merge is not None
    executed: list[tuple[str, Any]] = []

    def capture(
        conn: Any, cursor: Any, statement: str, parameters: Any, *args: Any
    ) -> None:
        del conn, cursor, args
        executed.append((" ".join(statement.split()), parameters))

    event.listen(database_engine, "before_cursor_execute", capture)
    try:
        _unmerge(engine=database_engine, merge_id=cb_merge)
    finally:
        event.remove(database_engine, "before_cursor_execute", capture)
    locks = [
        (index, statement, parameters)
        for index, (statement, parameters) in enumerate(executed)
        if "FOR NO KEY UPDATE" in statement and "FROM entities" in statement
    ]
    assert len(locks) == 1, [statement for _, statement, _ in locks]
    ((index, statement, parameters),) = locks
    assert "ORDER BY entity_id FOR NO KEY UPDATE" in statement
    assert {UUID(str(value)) for value in parameters["entity_ids"]} == {a, b, c}
    first_update = next(
        position
        for position, (sql, _) in enumerate(executed)
        if sql.startswith("UPDATE entities")
    )
    assert index < first_update


def _merge(*, connection: Any, survivor: UUID, absorbed: UUID) -> UUID | None:
    """One automatic merge through ``apply_merge``."""
    return apply_merge(
        connection=connection,
        deployment_id=_DEPLOYMENT_ID,
        survivor_id=survivor,
        absorbed_id=absorbed,
        trigger_lemmas=[],
        evidence={},
        blast_radius=1,
        decided_by="auto",
    )


def _observation(*, engine: Engine, entity: UUID, statement: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:o, :d, :e, :s, 1, 'merge-test')"
            ),
            {"o": uuid4(), "d": _DEPLOYMENT_ID, "e": entity, "s": statement},
        )


def _refresher(*, engine: Engine) -> EntityProfileRefresher:
    return EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=engine,
        model_provider=FakeModelProvider(),
        embedding_model="merge-profile-test",
    )


def test_merge_rebuilds_the_survivor_from_the_full_redirect_closure(
    database_engine: Engine,
) -> None:
    """Ported from the removed ``decide_merge`` suite: after a merge the
    survivor's profile aggregates its whole closure, and the merged row
    keeps no profile (D166 §13)."""
    survivor = _entity(engine=database_engine, name="Robert Klein")
    absorbed = _entity(engine=database_engine, name="R. Klein")
    _observation(
        engine=database_engine, entity=survivor, statement="Robert lives in Prague"
    )
    _observation(
        engine=database_engine, entity=absorbed, statement="R. Klein works at Acme"
    )
    refresher = _refresher(engine=database_engine)
    refresher.refresh_many(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(survivor, absorbed)
    )
    with database_engine.begin() as connection:
        merge_id = _merge(connection=connection, survivor=survivor, absorbed=absorbed)
    assert merge_id is not None
    refresher.refresh_many(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(survivor, absorbed)
    )
    with database_engine.connect() as connection:
        profiles = {
            UUID(str(entity_id)): (status, summary, cached)
            for entity_id, status, summary, cached in connection.execute(
                text(
                    "SELECT entity_id, status::text, profile_summary,"
                    " num_nonnulls(profile_summary, embedding, embedding_model,"
                    " embedding_input_policy_version, embedding_text_hash)"
                    " FROM entities WHERE entity_id = ANY(:entity_ids)"
                ),
                {"entity_ids": [survivor, absorbed]},
            )
        }
    status, summary, cached = profiles[survivor]
    assert (status, cached) == ("active", 5)
    assert isinstance(summary, str)
    assert set(summary.split("; ")) == {
        "R. Klein works at Acme",
        "Robert lives in Prague",
    }
    assert profiles[absorbed] == ("merged", None, 0)


def test_merge_resolves_a_stale_survivor_to_its_live_terminal_root(
    database_engine: Engine,
) -> None:
    """Ported from the removed ``decide_merge`` suite: a named survivor that
    was itself merged since resolves to its live root, so the merge cannot
    create a cycle; the absorbed entity redirects to that root."""
    named_survivor = _entity(engine=database_engine, name="Named Survivor")
    absorbed = _entity(engine=database_engine, name="Named Target")
    live_root = _entity(engine=database_engine, name="Live Root")
    with database_engine.begin() as connection:
        assert (
            _merge(connection=connection, survivor=live_root, absorbed=named_survivor)
            is not None
        )
    with database_engine.begin() as connection:
        merge_id = _merge(
            connection=connection, survivor=named_survivor, absorbed=absorbed
        )
    assert merge_id is not None
    with database_engine.connect() as connection:
        event_row = connection.execute(
            text(
                "SELECT survivor_id, absorbed_id FROM merge_events WHERE merge_id = :m"
            ),
            {"m": merge_id},
        ).one()
        redirects = {
            UUID(str(entity_id)): (status, merged_into)
            for entity_id, status, merged_into in connection.execute(
                text(
                    "SELECT entity_id, status::text, merged_into FROM entities"
                    " WHERE entity_id = ANY(:ids)"
                ),
                {"ids": [named_survivor, absorbed, live_root]},
            )
        }
    assert tuple(event_row) == (live_root, absorbed)
    assert redirects == {
        named_survivor: ("merged", live_root),
        absorbed: ("merged", live_root),
        live_root: ("active", None),
    }


def test_merge_refuses_a_target_absorbed_by_another_root(
    database_engine: Engine,
) -> None:
    """Ported from the removed ``decide_merge`` suite: a target another root
    absorbed meanwhile is refused (``MergeApplicationError``) and nothing is
    written."""
    survivor = _entity(engine=database_engine, name="Proposed Survivor")
    absorbed = _entity(engine=database_engine, name="Proposed Target")
    competing_root = _entity(engine=database_engine, name="Competing Root")
    with database_engine.begin() as connection:
        assert (
            _merge(connection=connection, survivor=competing_root, absorbed=absorbed)
            is not None
        )
    with pytest.raises(MergeApplicationError, match="no longer active"):
        with database_engine.begin() as connection:
            _merge(connection=connection, survivor=survivor, absorbed=absorbed)
    with database_engine.connect() as connection:
        state = connection.execute(
            text(
                "SELECT (SELECT count(*) FROM merge_events),"
                " (SELECT merged_into FROM entities WHERE entity_id = :a),"
                " (SELECT status::text FROM entities WHERE entity_id = :s)"
            ),
            {"a": absorbed, "s": survivor},
        ).one()
    assert tuple(state) == (1, competing_root, "active")


def test_merge_refuses_a_retired_survivor(database_engine: Engine) -> None:
    """Ported from the removed ``decide_merge`` suite: a survivor retired
    meanwhile has no valid terminal redirect; the merge is refused and the
    target stays active."""
    survivor = _entity(engine=database_engine, name="Retired Survivor")
    absorbed = _entity(engine=database_engine, name="Still Active Target")
    with database_engine.begin() as connection:
        connection.execute(
            text("UPDATE entities SET status = 'retired' WHERE entity_id = :entity"),
            {"entity": survivor},
        )
    with pytest.raises(MergeApplicationError, match="no valid terminal redirect"):
        with database_engine.begin() as connection:
            _merge(connection=connection, survivor=survivor, absorbed=absorbed)
    with database_engine.connect() as connection:
        state = connection.execute(
            text(
                "SELECT (SELECT count(*) FROM merge_events),"
                " (SELECT status::text FROM entities WHERE entity_id = :a)"
            ),
            {"a": absorbed},
        ).one()
    assert tuple(state) == (0, "active")


def test_merge_redirect_walks_are_anchored() -> None:
    """Ported from the removed clustering suite: the merge path's redirect
    walks start from the given entity and never materialize the
    deployment-wide survivor view."""
    from rememberstack.spine import identity_merges

    for statement in (
        identity_merges._SELECT_SURVIVOR_ROOT,  # pyright: ignore[reportPrivateUsage]
        identity_merges._SELECT_ENTITY_ROOT_AND_STATUS,  # pyright: ignore[reportPrivateUsage]
    ):
        sql = str(statement)
        assert "WITH RECURSIVE" in sql
        assert "entity.entity_id = :entity_id" in sql  # anchored at one entity
        assert "v_memory_entity_survivor" not in sql
    gather = str(identity_merges.GATHER_NEIGHBORHOOD_MANY)
    assert "WITH RECURSIVE" in gather and "v_memory_entity_survivor" not in gather
