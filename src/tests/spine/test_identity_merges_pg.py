"""Reversible merges: snapshot replay and the un-merge ripple (D21, registries §11.3).

The merge and unmerge machinery moved to ``spine/identity_merges.py`` with D166;
these proofs keep it covered.

The spike scenario: two entities are merged; a supersession is adjudicated
under the merged identity across what were originally two different
endpoints; the merge is reversed. The findings these tests lock:
identity-set blocking makes the merged identity's history one person's
history; a cross-identity closure survives un-merge UNCLOSED-BY-MAGIC but
flagged for review — never silently reopened, never silently kept.
"""

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters.testing import RecordingProfileRefresher
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import UnmergeError
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.identity_merges import apply_merge
from rememberstack.spine.identity_merges import unmerge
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


def test_merged_identity_blocks_across_endpoints_and_unmerge_flags_the_ripple(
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
    # flagged for review, NEVER silently reopened or silently kept:
    unmerge(
        engine=database_engine,
        profile_refresher=RecordingProfileRefresher(),
        deployment_id=_DEPLOYMENT_ID,
        merge_id=merge_id,
    )
    with database_engine.connect() as connection:
        still_closed = connection.execute(
            text("SELECT valid_until FROM relations WHERE relation_id = :r"),
            {"r": old_spell},
        ).scalar_one()
        flagged = (
            connection.execute(
                text("SELECT item_kind::text AS item_kind, candidate FROM review_queue")
            )
            .mappings()
            .all()
        )
    assert still_closed is not None  # no silent reopen
    (item,) = flagged
    assert item["item_kind"] == "split_cluster"
    assert item["candidate"]["reason"] == "unmerge_supersession_ripple"
    assert item["candidate"]["closed_relation_id"] == str(old_spell)
    assert item["candidate"]["superseding_relation_id"] == str(new_spell)
    assert "unmerge_event_id" in item["candidate"]  # full provenance card


def test_same_identity_closures_do_not_ripple(database_engine: Engine) -> None:
    """Codex review: a closure whose BOTH endpoints are the survivor survives
    the un-merge of that survivor's pair without a flag — only closures that
    STRADDLE the split identities ripple."""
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

    unmerge(
        engine=database_engine,
        profile_refresher=RecordingProfileRefresher(),
        deployment_id=_DEPLOYMENT_ID,
        merge_id=merge_id,
    )

    with database_engine.connect() as connection:
        flags = connection.execute(
            text("SELECT count(*) FROM review_queue")
        ).scalar_one()
        closure = connection.execute(
            text(
                "SELECT count(*) FROM relations"
                " WHERE valid_until IS NOT NULL AND subject_entity_id = :s"
            ),
            {"s": survivor},
        ).scalar_one()
    assert closure == 1  # the same-endpoint closure survives, untouched
    assert flags == 0  # and never ripples


def test_nested_split_members_are_flagged(database_engine: Engine) -> None:
    """Codex review: unmerging B -> A flags a closure whose far side sits on
    C (merged into B) — the ripple scan walks the FULL post-split closures."""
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
    # (C included) — flagged even though neither endpoint equals B:
    unmerge(
        engine=database_engine,
        profile_refresher=RecordingProfileRefresher(),
        deployment_id=_DEPLOYMENT_ID,
        merge_id=ba_merge,
    )
    with database_engine.connect() as connection:
        flagged = connection.execute(
            text(
                "SELECT candidate->>'closed_relation_id' FROM review_queue"
                " WHERE item_kind = 'split_cluster'"
            )
        ).scalar_one()
    assert flagged == str(c_spell)


def test_merge_is_reversible_by_snapshot_replay(database_engine: Engine) -> None:
    """Un-merge (D21): the redirect is removed, the snapshot replayed, the
    reversal event appended and linked, and a second reversal refused."""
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
    reversal = unmerge(
        engine=database_engine,
        profile_refresher=refresher,
        deployment_id=_DEPLOYMENT_ID,
        merge_id=merge_id,
    )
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
    with pytest.raises(UnmergeError):
        unmerge(
            engine=database_engine,
            profile_refresher=refresher,
            deployment_id=_DEPLOYMENT_ID,
            merge_id=merge_id,
        )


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
