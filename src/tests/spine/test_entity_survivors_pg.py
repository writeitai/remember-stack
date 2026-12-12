"""D181: the stored survivor mapping always equals the redirect walk.

The redirect walk ``v_memory_entity_survivor`` read before D181 is the
oracle. Every test changes redirects through a real writer, a direct statement
or a corruption, and then checks the view, the table and the reverse lookups
against it (design §9).
"""

from collections.abc import Callable
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
import logging
from pathlib import Path
from time import monotonic
from time import sleep
from typing import Literal
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from rememberstack.adapters.testing import RecordingProfileRefresher
from rememberstack.model import ClaimedWork
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingTarget
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine.graph_catalog import _replay_graph_catalog
from rememberstack.spine.graph_catalog import graph_catalog_problems
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_merges import apply_merge
from rememberstack.spine.identity_merges import unmerge
from rememberstack.spine.migrations.versions.p9_78_0099_backfill_entity_survivors import (
    BACKFILL_BATCH_SIZE,
)
from rememberstack.spine.operations import OperationalCatalog
from rememberstack.spine.operations import OperationalSettings
from rememberstack.spine.retrieval_eligibility import entity_mentions_ctes
from rememberstack.spine.retrieval_eligibility import SURVIVOR_SCOPE_BODY
from rememberstack.spine.settings import load_database_settings
from rememberstack.spine.stored_values import SEEDED_SLOTS
from rememberstack.spine.stored_values import StoredValueReconciler
from rememberstack.workers.stored_values import ReconcileStoredValuesHandler
from tests.database_reset import reset_database
from tests.database_reset import truncate_data

_ROOT = Path(__file__).resolve().parents[3]
_FIRST = UUID("d1810000-0000-0000-0000-000000000001")

_WALK = """
SELECT seed.entity_id, terminal.entity_id AS survivor_entity_id
FROM entities AS seed
CROSS JOIN LATERAL (
  WITH RECURSIVE chain(entity_id, merged_into) AS (
    SELECT seed.entity_id, seed.merged_into
    UNION
    SELECT target.entity_id, target.merged_into
    FROM (SELECT merged_into FROM chain LIMIT 1) AS hop
    CROSS JOIN LATERAL (
      SELECT next.entity_id, next.merged_into FROM entities AS next
      WHERE next.entity_id = hop.merged_into OFFSET 0
    ) AS target
  )
  SELECT chain.entity_id FROM chain WHERE chain.merged_into IS NULL
) AS terminal
"""
"""The pre-D181 recursive walk: the oracle every check compares with."""

_BASELINE_SCOPE = """
WITH RECURSIVE scoped_entities(entity_id, survivor_entity_id) AS (
    SELECT entity_id, entity_id
    FROM entities
    WHERE entity_id = ANY(CAST(:entity_ids AS uuid[]))
      AND merged_into IS NULL
    UNION ALL
    SELECT redirect.entity_id, scoped.survivor_entity_id
    FROM scoped_entities AS scoped
    JOIN entities AS redirect ON redirect.merged_into = scoped.entity_id
)
SELECT entity_id, survivor_entity_id FROM scoped_entities
"""
"""The pre-D181 terminal-only reverse walk of ``SURVIVOR_SCOPE_BODY``."""


def _database_url() -> str:
    try:
        return load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for D181 proofs")


def _config(*, database_url: str) -> Config:
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Structural head on the isolated integration database."""
    database_url = _database_url()
    config = _config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()
        command.upgrade(config=config, revision="head")


def _bootstrap(*, engine: Engine, deployment_id: UUID, slug: str) -> None:
    """Empty the database and set up one deployment in it."""
    with engine.begin() as connection:
        truncate_data(connection)
    DeploymentBootstrapper(engine=engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=deployment_id,
            slug=slug,
            name="D181 survivor proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


@pytest.fixture(autouse=True)
def deployment(database_engine: Engine) -> None:
    """A fresh deployment per proof."""
    _bootstrap(engine=database_engine, deployment_id=_FIRST, slug="d181-first")


def _entities(*, engine: Engine, count: int) -> list[UUID]:
    """Active entities without redirects, in ascending ID order."""
    ids = sorted(uuid4() for _ in range(count))
    with engine.begin() as connection:
        for index, entity_id in enumerate(ids):
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, canonical_name,"
                    " normalized_name) VALUES (:e, :n, :n)"
                ),
                {"e": entity_id, "n": f"entity {index}"},
            )
    return ids


def _redirect(*, engine: Engine, pairs: dict[UUID, UUID | None]) -> None:
    """Set several redirects in one statement, as a forget sweep does."""
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities AS entity SET merged_into = CAST(change.target AS uuid),"
                " status = CASE WHEN change.target IS NULL THEN 'active'"
                " ELSE 'merged' END::entity_status"
                " FROM unnest(CAST(:members AS uuid[]), CAST(:targets AS text[]))"
                "   AS change(member, target)"
                " WHERE entity.entity_id = change.member"
            ),
            {
                "members": list(pairs),
                "targets": [None if t is None else str(t) for t in pairs.values()],
            },
        )


def _retire(*, connection: Connection, entity_ids: list[UUID]) -> None:
    """Retire entities the way forget's entity statement does (D159)."""
    connection.execute(
        text(
            "UPDATE entities SET status = 'retired', merged_into = NULL"
            " WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
        ),
        {"ids": entity_ids},
    )


def _differences(*, connection: Connection) -> list[str]:
    """Every way the view and the table differ from the walk, both directions."""
    checks = {
        "view rows the walk lacks": f"""
            SELECT entity_id, survivor_entity_id FROM v_memory_entity_survivor
            EXCEPT ALL SELECT * FROM ({_WALK}) AS walk""",
        "walk rows the view lacks": f"""
            SELECT * FROM ({_WALK}) AS walk
            EXCEPT ALL
            SELECT entity_id, survivor_entity_id FROM v_memory_entity_survivor""",
        "table rows the walk lacks": f"""
            SELECT member_entity_id, terminal_entity_id FROM entity_survivors
            EXCEPT ALL SELECT * FROM ({_WALK}) AS walk""",
        "walk members the table lacks": f"""
            SELECT * FROM ({_WALK}) AS walk
            EXCEPT ALL
            SELECT member_entity_id, terminal_entity_id FROM entity_survivors""",
    }
    return [
        f"{name}: {rows}"
        for name, sql in checks.items()
        if (rows := connection.execute(text(sql)).all())
    ]


def _assert_exact(*, engine: Engine) -> None:
    with engine.connect() as connection:
        assert _differences(connection=connection) == []


def _survivors(*, engine: Engine) -> dict[UUID, UUID]:
    """The stored rows of merged entities; terminals' own rows are left out."""
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT member_entity_id, terminal_entity_id FROM entity_survivors"
                " WHERE member_entity_id <> terminal_entity_id"
            )
        ).all()
    return {row.member_entity_id: row.terminal_entity_id for row in rows}


def test_direct_redirect_changes_keep_the_table_equal_to_the_walk(
    database_engine: Engine,
) -> None:
    """Chains, interior merges, cuts, multi-row statements, cycles, inserts."""
    a, b, c, d, e, f = _entities(engine=database_engine, count=6)
    _redirect(engine=database_engine, pairs={b: a})
    _redirect(engine=database_engine, pairs={c: b, d: c})  # a chain of depth 3
    _assert_exact(engine=database_engine)
    assert _survivors(engine=database_engine) == {b: a, c: a, d: a}

    _redirect(engine=database_engine, pairs={e: c})  # into an interior member
    _redirect(engine=database_engine, pairs={a: f})  # the terminal is absorbed
    _assert_exact(engine=database_engine)
    assert set(_survivors(engine=database_engine).values()) == {f}

    _redirect(engine=database_engine, pairs={c: None})  # cut an interior link
    _assert_exact(engine=database_engine)
    assert _survivors(engine=database_engine) == {a: f, b: f, d: c, e: c}

    with database_engine.begin() as connection:  # one statement, one chain
        _retire(connection=connection, entity_ids=[c, a])
    _assert_exact(engine=database_engine)
    assert _survivors(engine=database_engine) == {b: a, d: c, e: c}

    _redirect(engine=database_engine, pairs={a: b})  # a cycle: corrupt data
    _redirect(engine=database_engine, pairs={f: a})  # a chain entering it
    _assert_exact(engine=database_engine)
    assert _survivors(engine=database_engine) == {d: c, e: c}
    with database_engine.connect() as connection:
        assert not connection.execute(
            text(
                "SELECT member_entity_id FROM entity_survivors"
                " WHERE member_entity_id IN (:a, :b, :f)"
            ),
            {"a": a, "b": b, "f": f},
        ).all()
    _redirect(engine=database_engine, pairs={a: None, f: None})
    _assert_exact(engine=database_engine)

    inserted = uuid4()
    with database_engine.begin() as connection:  # an entity born redirected
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, canonical_name,"
                " normalized_name, status, merged_into)"
                " VALUES (:e, 'x', 'x', 'merged', :m)"
            ),
            {"e": inserted, "m": e},
        )
    _assert_exact(engine=database_engine)
    assert _survivors(engine=database_engine)[inserted] == c

    with database_engine.connect() as connection:  # a rolled-back change
        connection.execute(
            text(
                "UPDATE entities SET merged_into = :f, status = 'merged'"
                " WHERE entity_id = :c"
            ),
            {"f": f, "c": c},
        )
        connection.rollback()
    _assert_exact(engine=database_engine)
    assert _survivors(engine=database_engine)[inserted] == c


def test_merges_and_unmerges_keep_the_table_equal_to_the_walk(
    database_engine: Engine,
) -> None:
    """The real writers: merges into chains, then newest, interior and sibling un-merges."""
    a, b, c, d = _entities(engine=database_engine, count=4)

    def merge(survivor: UUID, absorbed: UUID) -> UUID:
        with database_engine.begin() as connection:
            merge_id = apply_merge(
                connection=connection,
                survivor_id=survivor,
                absorbed_id=absorbed,
                trigger_lemmas=[],
                evidence={},
                blast_radius=1,
                decided_by="auto",
            )
        assert merge_id is not None
        _assert_exact(engine=database_engine)
        return merge_id

    def undo(merge_id: UUID) -> None:
        unmerge(
            engine=database_engine,
            profile_refresher=RecordingProfileRefresher(),
            deployment_id=_FIRST,
            merge_id=merge_id,
            identity_interval_s=60.0,
        )
        _assert_exact(engine=database_engine)

    c_into_b = merge(b, c)
    b_into_a = merge(a, b)
    d_into_a = merge(a, d)
    assert _survivors(engine=database_engine) == {b: a, c: a, d: a}
    undo(c_into_b)  # interior
    assert _survivors(engine=database_engine) == {b: a, d: a}
    undo(d_into_a)  # sibling
    undo(b_into_a)  # newest remaining
    assert _survivors(engine=database_engine) == {}


def test_reverse_lookups_keep_their_seeds(database_engine: Engine) -> None:
    """The terminal-only seed of SURVIVOR_SCOPE_BODY brings the walk's groups."""
    terminal, member, retired, retired_member, lone = _entities(
        engine=database_engine, count=5
    )
    _redirect(engine=database_engine, pairs={member: terminal})
    _redirect(engine=database_engine, pairs={retired_member: retired})
    with database_engine.begin() as connection:
        connection.execute(
            text("UPDATE entities SET status = 'retired' WHERE entity_id = :r"),
            {"r": retired},
        )
    with database_engine.connect() as connection:
        for requested in ([retired], [member], [terminal], [terminal, retired, lone]):
            parameters = {"entity_ids": requested}
            baseline = connection.execute(text(_BASELINE_SCOPE), parameters).all()
            stored = connection.execute(
                text(
                    "WITH RECURSIVE "
                    + SURVIVOR_SCOPE_BODY
                    + " SELECT entity_id, survivor_entity_id FROM scoped_entities"
                ),
                parameters,
            ).all()
            assert sorted(stored) == sorted(baseline)
        assert (
            connection.execute(
                text("WITH " + SURVIVOR_SCOPE_BODY + " SELECT 1 FROM scoped_entities"),
                {"entity_ids": [member]},
            ).all()
            == []
        )


def test_entity_mentions_ctes_bring_only_visible_survivors_groups(
    database_engine: Engine,
) -> None:
    """The production scope SQL over current content, per kind of request (§9)."""
    from tests.spine.test_query_space_batch_a import _Corpus
    from tests.spine.test_query_space_batch_a import _DEPLOYMENT_ID as corpus_deployment

    _bootstrap(
        engine=database_engine, deployment_id=corpus_deployment, slug="d181-corpus"
    )
    corpus = _Corpus(engine=database_engine)
    entity = corpus.entity
    # alice_dup is merged into alice by the corpus. globex, with a current
    # mention, now joins initech, which is then retired.
    _redirect(engine=database_engine, pairs={entity["globex"]: entity["initech"]})
    with database_engine.begin() as connection:
        connection.execute(
            text("UPDATE entities SET status = 'retired' WHERE entity_id = :e"),
            {"e": entity["initech"]},
        )
    grains: tuple[Literal["claim", "chunk"], ...] = ("claim", "chunk")
    for grain in grains:
        item = corpus.claim["a"] if grain == "claim" else corpus.chunk["primary.v2"]
        expected = {
            "alice": {(item, entity["alice"], corpus.mention["alice"])},
            "acme": {(item, entity["acme"], corpus.mention["acme"])},
        }
        statement = text(
            "WITH RECURSIVE "
            + entity_mentions_ctes(grain=grain)
            + " SELECT item_id, survivor_entity_id, mention_id FROM scope_mentions"
        )
        requests: dict[str, set[tuple[UUID, UUID, UUID]]] = {
            # a visible terminal whose merged member holds the mention
            "alice": expected["alice"],
            "acme": expected["acme"],  # a visible terminal without members
            "alice_dup": set(),  # merged away
            "globex": set(),  # merged away, with a current mention
            "initech": set(),  # retired, with a member's current mention
            "ghost": set(),  # hidden: its only lineage was erased
        }
        with database_engine.connect() as connection:
            for key, rows in requests.items():
                found = connection.execute(
                    statement, {"entity_ids": [str(entity[key])]}
                ).all()
                assert {tuple(row) for row in found} == rows, (key, grain)
            together = connection.execute(
                statement, {"entity_ids": [str(entity[key]) for key in requests]}
            ).all()
            assert {tuple(row) for row in together} == expected["alice"] | expected[
                "acme"
            ]


def test_a_redirect_written_at_repeatable_read_is_refused(
    database_engine: Engine,
) -> None:
    """Only READ COMMITTED statements see other writers' commits (§5.1)."""
    a, b = _entities(engine=database_engine, count=2)
    with database_engine.connect().execution_options(
        isolation_level="REPEATABLE READ"
    ) as connection:
        with pytest.raises(DBAPIError) as refused:
            connection.execute(
                text(
                    "UPDATE entities SET merged_into = :a, status = 'merged'"
                    " WHERE entity_id = :b"
                ),
                {"a": a, "b": b},
            )
        assert getattr(refused.value.orig, "sqlstate", None) == "55000"
        connection.rollback()
        # A new entity without a redirect only writes its own row, which no
        # other transaction can see yet, so any level may create it; the row
        # commits or rolls back with the entity.
        for outcome in ("rollback", "commit"):
            created = uuid4()
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, canonical_name,"
                    " normalized_name) VALUES (:e, 'new', 'new')"
                ),
                {"e": created},
            )
            assert (
                connection.execute(
                    text(
                        "SELECT terminal_entity_id FROM entity_survivors"
                        " WHERE member_entity_id = :e"
                    ),
                    {"e": created},
                ).scalar_one()
                == created
            )
            getattr(connection, outcome)()
            _assert_exact(engine=database_engine)
            with database_engine.connect() as reader:
                stored = reader.execute(
                    text(
                        "SELECT terminal_entity_id FROM entity_survivors"
                        " WHERE member_entity_id = :e"
                    ),
                    {"e": created},
                ).scalar_one_or_none()
            assert stored == (created if outcome == "commit" else None)


def test_deleting_entities_takes_their_rows_with_them(database_engine: Engine) -> None:
    """The engine never deletes entities; cleanup that does stays exact."""
    a, b, c = _entities(engine=database_engine, count=3)
    _redirect(engine=database_engine, pairs={b: a})
    with database_engine.begin() as connection:
        connection.execute(
            text("DELETE FROM entities WHERE entity_id IN (:b, :c)"), {"b": b, "c": c}
        )
    _assert_exact(engine=database_engine)
    with database_engine.begin() as connection:
        connection.execute(text("DELETE FROM entities WHERE entity_id = :a"), {"a": a})
    _assert_exact(engine=database_engine)
    # One statement removes a terminal before its members: the rows that
    # name it go with it, whichever of its members is removed first.
    terminal, first, second = _entities(engine=database_engine, count=3)
    _redirect(engine=database_engine, pairs={first: terminal, second: first})
    with database_engine.begin() as connection:
        # RETURNING lists the rows in the order the DELETE processed them.
        order = (
            connection.execute(
                text(
                    "DELETE FROM entities WHERE entity_id IN (:t, :f, :s)"
                    " RETURNING entity_id"
                ),
                {"t": terminal, "f": first, "s": second},
            )
            .scalars()
            .all()
        )
        assert order[0] == terminal
    _assert_exact(engine=database_engine)


def _corrupt(
    *, engine: Engine, statements: list[tuple[str, dict[str, object]]]
) -> None:
    with engine.begin() as connection:
        for statement, values in statements:
            connection.execute(text(statement), values)


def test_reconciliation_repairs_and_reports_each_batch(
    database_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Wrong, missing, extra and terminal rows are repaired and reported (§8)."""
    import rememberstack.spine.stored_values as stored_values

    ids = _entities(engine=database_engine, count=10)
    a, b, c, d, e, f, g, h, i, j = ids
    # i and j form a cycle, written directly as corrupt data would be.
    _redirect(engine=database_engine, pairs={b: a, c: b, e: d, g: f, i: j, j: i})
    monkeypatch.setattr(stored_values, "SURVIVOR_BATCH_SIZE", 4)
    _corrupt(
        engine=database_engine,
        statements=[
            (  # a wrong terminal, in the first batch
                "UPDATE entity_survivors SET terminal_entity_id = :d"
                " WHERE member_entity_id = :c",
                {"c": c, "d": d},
            ),
            (  # a missing row, in the second batch
                "DELETE FROM entity_survivors WHERE member_entity_id = :g",
                {"g": g},
            ),
            (  # a terminal naming another entity, in the second batch
                "UPDATE entity_survivors SET terminal_entity_id = :a"
                " WHERE member_entity_id = :h",
                {"a": a, "h": h},
            ),
            (  # a terminal without its own row, in the first batch
                "DELETE FROM entity_survivors WHERE member_entity_id = :a",
                {"a": a},
            ),
            (  # an extra row for an entity in a cycle, in the third batch
                "INSERT INTO entity_survivors (member_entity_id,"
                " terminal_entity_id) VALUES (:i, :a)",
                {"i": i, "a": a},
            ),
        ],
    )
    with database_engine.connect() as connection:
        assert _differences(connection=connection)
    reconciler = StoredValueReconciler(engine=database_engine, deployment_id=_FIRST)
    with caplog.at_level(logging.ERROR, logger=stored_values.__name__):
        # First batch: c's terminal rewritten, a's row written; second batch:
        # g's row written, h's terminal rewritten; third batch: i's row deleted.
        assert reconciler.reconcile() == 5
    drift = [r for r in caplog.records if getattr(r, "error_code", None)]
    assert [r.error_code for r in drift] == ["stored_value_drift"] * 3  # type: ignore[attr-defined]
    assert [r.repaired for r in drift] == [2, 2, 1]  # type: ignore[attr-defined]
    assert {r.stored_value for r in drift} == {"entity_survivors"}  # type: ignore[attr-defined]
    for record in drift:
        assert str(c) not in record.getMessage()
    _assert_exact(engine=database_engine)

    caplog.clear()
    with caplog.at_level(logging.ERROR, logger=stored_values.__name__):
        assert reconciler.reconcile() == 0
    assert caplog.records == []


@pytest.mark.parametrize("depth", [200])
def test_a_backfill_batch_on_a_deep_chain_holds_the_epoch_briefly(
    database_engine: Engine, record_property: Callable[[str, object], None], depth: int
) -> None:
    """A batch's work is its entities' chains; measure the hold on a deep one (§9)."""
    chain = _entities(engine=database_engine, count=depth + 1)
    _redirect(
        engine=database_engine,
        pairs={member: target for target, member in pairwise(chain)},
    )
    with database_engine.begin() as connection:  # as before the backfill
        connection.execute(text("DELETE FROM entity_survivors"))
    with database_engine.connect() as connection:
        started = monotonic()
        with connection.begin():
            repaired = connection.execute(
                text(
                    "SELECT repaired FROM reconcile_entity_survivors("
                    "NULL, CAST(:limit AS integer))"
                ),
                {"limit": BACKFILL_BATCH_SIZE},
            ).scalar_one()
        held = monotonic() - started
    assert repaired == depth + 1
    record_property("d181_deep_chain_depth", depth)
    record_property("d181_deep_chain_batch_seconds", round(held, 3))
    # Well inside D161's three-second lock budget for whoever waits.
    assert held < 1.0, f"a batch on a {depth}-deep chain held the epoch {held:.2f}s"
    _assert_exact(engine=database_engine)


def test_a_report_that_never_commits_is_repaired_and_reported_again(
    database_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The ERROR comes before the commit; a crash between them loses nothing."""
    import rememberstack.spine.stored_values as stored_values

    a, b = _entities(engine=database_engine, count=2)
    _redirect(engine=database_engine, pairs={b: a})
    _corrupt(
        engine=database_engine,
        statements=[
            ("DELETE FROM entity_survivors WHERE member_entity_id = :b", {"b": b})
        ],
    )
    reported = []

    def crash(*args: object, **kwargs: object) -> None:
        reported.append(args)
        raise RuntimeError("worker died after logging")

    monkeypatch.setattr(stored_values._logger, "error", crash)
    with pytest.raises(RuntimeError):
        StoredValueReconciler(engine=database_engine, deployment_id=_FIRST).reconcile()
    assert len(reported) == 1
    assert _survivors(engine=database_engine) == {}  # rolled back with the crash
    monkeypatch.undo()
    with caplog.at_level(logging.ERROR, logger=stored_values.__name__):
        StoredValueReconciler(engine=database_engine, deployment_id=_FIRST).reconcile()
    assert [r.error_code for r in caplog.records] == ["stored_value_drift"]  # type: ignore[attr-defined]
    _assert_exact(engine=database_engine)


def _slots(*, engine: Engine) -> list[tuple[str, object]]:
    with engine.connect() as connection:
        return [
            (row.status, row.not_before)
            for row in connection.execute(
                text(
                    "SELECT status, not_before FROM processing_state"
                    " WHERE stage = 'reconcile_stored_values'"
                    " ORDER BY not_before"
                )
            )
        ]


def test_a_run_seeds_the_week_after_it_before_it_reconciles(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seeding is idempotent and survives a run that fails afterwards (§8)."""
    reconciler = StoredValueReconciler(engine=database_engine, deployment_id=_FIRST)
    reconciler.schedule()
    reconciler.schedule()
    assert len(_slots(engine=database_engine)) == SEEDED_SLOTS
    assert {status for status, _ in _slots(engine=database_engine)} == {"pending"}

    def fail() -> int:
        raise RuntimeError("reconciliation failed")

    monkeypatch.setattr(reconciler, "reconcile", fail)
    work = ClaimedWork(
        processing_id=uuid4(),
        target_kind=ProcessingTarget.STORED_VALUES,
        target_id=uuid4(),
        stage=PipelineStage.RECONCILE_STORED_VALUES,
        component_version="rememberstack.stored_values/v1",
        content_hash="rememberstack.stored_values/v1",
        lane=None,
        attempt=1,
        payload=None,
    )
    # The farthest slot is missing, as it is until a later day's run seeds
    # it; a run that fails after seeding still leaves it in place.
    far_end = _slots(engine=database_engine)[-1]
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "DELETE FROM processing_state"
                " WHERE stage = 'reconcile_stored_values' AND not_before = :t"
            ),
            {"t": far_end[1]},
        )
    assert len(_slots(engine=database_engine)) == SEEDED_SLOTS - 1
    with pytest.raises(RuntimeError):
        ReconcileStoredValuesHandler(reconciler=reconciler).handle(
            work=work,
            meter=None,  # type: ignore[arg-type]
        )
    assert len(_slots(engine=database_engine)) == SEEDED_SLOTS
    assert _slots(engine=database_engine)[-1] == far_end

    catalog = OperationalCatalog(
        engine=database_engine,
        settings=OperationalSettings(),
        identity_settings=IdentityConvergenceSettings.model_validate({}),
    )
    routes = catalog.inspect().routes
    assert any(
        route.stage is PipelineStage.RECONCILE_STORED_VALUES and route.count == 7
        for route in routes
    )


def test_graph_repair_restores_the_stored_node_view(database_engine: Engine) -> None:
    """A previous release's node view is reported and replayed (§7.2)."""
    with database_engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE OR REPLACE VIEW rememberstack_graph_internal.entities_live AS"
            " SELECT entity_id, canonical_name, profile_summary FROM entities"
        )
        problems = graph_catalog_problems(connection=connection)
        assert "graph node view does not read the stored survivor mapping" in problems
        _replay_graph_catalog(connection=connection)
        assert (
            "graph node view does not read the stored survivor mapping"
            not in graph_catalog_problems(connection=connection)
        )


def test_the_drain_waits_for_a_hidden_query_login_snapshot(
    database_engine: Engine,
) -> None:
    """A non-superuser migrator cannot see the query login's activity (§10.1).

    The drain reads PostgreSQL's vacuum horizon, which every session holds
    back whether or not the migrating role can see it.
    """
    from rememberstack.spine.migrations.versions.p9_02_0023_query_space_roles import (
        query_role_name,
    )
    from rememberstack.spine.migrations.versions.p9_79_0100_stored_survivor_reads import (
        drain_older_snapshots,
    )

    url = database_engine.url
    database = str(url.database)
    query_role = query_role_name(database)
    migrator = f"d181_migrator_{uuid4().hex[:8]}"
    password = uuid4().hex
    with database_engine.begin() as admin:
        admin.execute(text(f"ALTER ROLE \"{query_role}\" LOGIN PASSWORD '{password}'"))
        admin.execute(
            text(f"CREATE ROLE \"{migrator}\" LOGIN NOSUPERUSER PASSWORD '{password}'")
        )
        admin.execute(text(f'GRANT CONNECT ON DATABASE "{database}" TO "{migrator}"'))
        admin.execute(text(f'GRANT USAGE ON SCHEMA public TO "{migrator}"'))
    query_engine = create_engine(url.set(username=query_role, password=password))
    migrator_engine = create_engine(
        url.set(username=migrator, password=password), isolation_level="AUTOCOMMIT"
    )
    try:
        with migrator_engine.connect() as connection:
            with pytest.raises(RuntimeError, match="needs MAINTAIN"):
                drain_older_snapshots(connection=connection)
        with database_engine.begin() as admin:
            admin.execute(
                text(f'GRANT MAINTAIN ON public.alembic_version TO "{migrator}"')
            )
        with query_engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as sandbox:
            sandbox.execute(text("SELECT 1"))
            # A commit after the sandbox's snapshot, as the backfill's batches are.
            _entities(engine=database_engine, count=1)
            with migrator_engine.connect() as connection:
                hidden = connection.execute(
                    text(
                        "SELECT backend_type IS NULL FROM pg_stat_activity"
                        " WHERE usename = :role"
                    ),
                    {"role": query_role},
                ).scalar_one()
                assert hidden, "the query login's activity should be hidden"
                connection.execute(text("SET lock_timeout = '200ms'"))
                with pytest.raises(DBAPIError) as waited:
                    drain_older_snapshots(connection=connection)
                assert getattr(waited.value.orig, "sqlstate", None) == "55P03"
                sandbox.rollback()
                drain_older_snapshots(connection=connection)
    finally:
        query_engine.dispose()
        migrator_engine.dispose()
        with database_engine.begin() as admin:
            admin.execute(text(f'ALTER ROLE "{query_role}" PASSWORD NULL'))
            admin.execute(
                text(f'REVOKE MAINTAIN ON public.alembic_version FROM "{migrator}"')
            )
            admin.execute(text(f'REVOKE USAGE ON SCHEMA public FROM "{migrator}"'))
            admin.execute(
                text(f'REVOKE CONNECT ON DATABASE "{database}" FROM "{migrator}"')
            )
            admin.execute(text(f'DROP ROLE "{migrator}"'))


def test_the_drain_waits_for_a_snapshot_imported_while_it_waits(
    database_engine: Engine,
) -> None:
    """A session that imports an older snapshot outlives its exporter (§10.1)."""
    from rememberstack.spine.migrations.versions.p9_79_0100_stored_survivor_reads import (
        drain_older_snapshots,
    )

    def drain() -> None:
        with database_engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            connection.execute(text("SET lock_timeout = '30s'"))
            drain_older_snapshots(connection=connection)

    with (
        database_engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as exporter,
        database_engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as importer,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        snapshot = exporter.execute(text("SELECT pg_export_snapshot()")).scalar_one()
        # A commit after the exported snapshot, as the backfill's batches are.
        _entities(engine=database_engine, count=1)
        waiting = executor.submit(drain)
        sleep(0.5)
        assert not waiting.done(), "the drain did not wait for the exporter"
        importer.execute(text(f"SET TRANSACTION SNAPSHOT '{snapshot}'"))
        importer.execute(text("SELECT 1"))
        exporter.rollback()
        sleep(0.5)
        assert not waiting.done(), "the drain ended while an imported snapshot was open"
        importer.rollback()
        waiting.result(timeout=10)
