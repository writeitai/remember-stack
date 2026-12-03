"""PostgreSQL proofs for the identity agent surface (D166 §10.1, §15 item 19).

The three operations run through the real HTTP API and the Python SDK over a
migrated spine: the merge list pages newest first with reversals and
kept-supersession counts, unmerge and pair decisions are idempotent, and every
refusal keeps its code and changes nothing. No provider is called: profile
refreshes are recorded, not run. Names are invented examples.
"""

from collections.abc import Iterator
from itertools import count
import json
from pathlib import Path
from typing import cast
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from remember.client import MemoryClient
from remember.errors import IdentityRefused
from remember.errors import MemoryApiError
from rememberstack.adapters.testing import RecordingProfileRefresher
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine.identity_merges import apply_merge
from rememberstack.spine.identity_surface import (
    _PAGE,  # pyright: ignore[reportPrivateUsage]
)
from rememberstack.spine.identity_surface import IdentityAgentSurface
from rememberstack.spine.settings import load_database_settings
from rememberstack.surfaces import QueryEngine
from rememberstack.surfaces.http_api import build_api
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT = UUID("d1660000-0000-0000-0000-0000000000a4")
_HOUR = 3600.0
_OFFSETS = count(1)
_NOTE = "free text an older reviewer once wrote"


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
            "merge_events",
            "resolution_exclusions",
            "aliases",
            "resolution_decisions",
            "mentions",
        ):
            connection.execute(text(f"TRUNCATE TABLE {table} CASCADE"))
        connection.execute(text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT,
            slug="d166-agent-surface",
            name="D166 agent surface proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


@pytest.fixture()
def client(database_engine: Engine) -> Iterator[MemoryClient]:
    """The SDK over the real HTTP API over the migrated spine."""
    app = build_api(
        engine=cast("QueryEngine", object()),
        deployment_id=_DEPLOYMENT,
        identity=IdentityAgentSurface(
            engine=database_engine,
            profile_refresher=RecordingProfileRefresher(),
            identity_interval_s=_HOUR,
        ),
    )
    with MemoryClient(client=TestClient(app)) as served:
        yield served


def _entity(engine: Engine, name: str) -> UUID:
    """One active entity, created in call order."""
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
    return entity_id


def _auto_merge(engine: Engine, survivor: UUID, absorbed: UUID) -> UUID:
    """An automatic merge with a guard, as the identity job records it."""
    with engine.begin() as connection:
        merge_id = apply_merge(
            connection=connection,
            deployment_id=_DEPLOYMENT,
            survivor_id=survivor,
            absorbed_id=absorbed,
            trigger_lemmas=[],
            evidence={
                "basis": "identity_pair_verdict",
                "p_same": 0.98,
                "guard": {
                    "kind": "hub",
                    "survivor_value": 31,
                    "absorbed_value": 2,
                    "cap": 25,
                    "bar": 0.97,
                },
                "note": _NOTE,
            },
            blast_radius=1,
            decided_by="auto",
        )
    assert merge_id is not None
    return merge_id


def _state(engine: Engine) -> tuple[object, ...]:
    """Everything an identity refusal must leave unchanged."""
    with engine.connect() as connection:
        return tuple(
            tuple(map(tuple, connection.execute(text(statement)).all()))
            for statement in (
                "SELECT merge_id, survivor_id, absorbed_id, reversed_by"
                " FROM merge_events ORDER BY merge_id",
                "SELECT entity_id, status::text, merged_into FROM entities"
                " ORDER BY entity_id",
                "SELECT entity_id_low, entity_id_high, basis::text, is_effective"
                " FROM resolution_exclusions ORDER BY 1, 2",
            )
        )


def test_merge_list_pages_newest_first_with_reversals(
    database_engine: Engine, client: MemoryClient
) -> None:
    """Forward merges only, newest first by (decided_at, merge_id), each with its
    reversal and kept-supersession count, and no evidence or caller identity."""
    first = _entity(database_engine, "Dana Example")
    second = _entity(database_engine, "D. Example")
    third = _entity(database_engine, "Harbor Cafe")
    fourth = _entity(database_engine, "The Harbor Cafe")
    fifth = _entity(database_engine, "Lake Office")
    sixth = _entity(database_engine, "Lake Office Annex")
    oldest = _auto_merge(database_engine, first, second)
    explicit = client.decide_identity_pair(
        entity_a=third, entity_b=fourth, decision="merge"
    ).merge_id
    assert explicit is not None
    tied = _auto_merge(database_engine, fifth, sixth)
    unmerged = client.unmerge_identity(merge_id=oldest)
    with database_engine.begin() as connection:
        # Two merges in one instant: merge_id breaks the tie, descending.
        connection.execute(
            text(
                "UPDATE merge_events SET decided_at = '2026-11-02T10:00:00Z'"
                " WHERE merge_id = ANY(:ids)"
            ),
            {"ids": [explicit, tied]},
        )
        connection.execute(
            text(
                "UPDATE merge_events SET decided_at = '2026-11-01T10:00:00Z'"
                " WHERE merge_id = :m"
            ),
            {"m": oldest},
        )
        connection.execute(
            text(
                "UPDATE merge_events SET evidence = jsonb_set(evidence,"
                " '{kept_supersessions}', CAST(:kept AS jsonb))"
                " WHERE merge_id = :m"
            ),
            {
                "m": unmerged.reversal_id,
                "kept": json.dumps(
                    [
                        {
                            "closed_relation_id": str(uuid4()),
                            "superseding_relation_id": str(uuid4()),
                        },
                        {
                            "closed_relation_id": str(uuid4()),
                            "superseding_relation_id": str(uuid4()),
                        },
                    ]
                ),
            },
        )

    pages = []
    cursor: str | None = None
    while True:
        page = client.list_identity_merges(limit=1, cursor=cursor)
        pages.append(page)
        cursor = page.next_cursor
        if cursor is None:
            break
    merges = [merge for page in pages for merge in page.merges]
    newer = sorted((explicit, tied), key=lambda value: value.hex, reverse=True)
    assert [merge.merge_id for merge in merges] == [*newer, oldest]
    assert unmerged.reversal_id not in {merge.merge_id for merge in merges}

    by_id = {merge.merge_id: merge for merge in merges}
    automatic = by_id[oldest]
    assert (automatic.survivor_name, automatic.absorbed_name) == (
        "Dana Example",
        "D. Example",
    )
    assert automatic.decided_by == "auto"
    assert automatic.p_same == pytest.approx(0.98)
    assert automatic.guard is not None
    assert (automatic.guard.kind, automatic.guard.survivor_value) == ("hub", 31)
    assert automatic.reversal is not None
    assert automatic.reversal.reversal_id == unmerged.reversal_id
    assert automatic.reversal.kept_supersessions == 2
    decided = by_id[explicit]
    assert decided.decided_by == "human"
    assert (decided.p_same, decided.guard, decided.reversal) == (None, None, None)

    # No source text, no stored evidence and no caller identity leave the API.
    raw = json.dumps([page.model_dump(mode="json") for page in pages])
    assert _NOTE not in raw
    assert "evidence" not in raw and "basis" not in raw
    for forbidden in ("principal", "caller", "created_by", "subject"):
        assert forbidden not in raw

    with pytest.raises(MemoryApiError) as malformed:
        client.list_identity_merges(cursor="not-a-cursor")
    assert malformed.value.status_code == 400


def test_merge_list_reads_through_the_recent_index(database_engine: Engine) -> None:
    """``ix_merge_events_recent`` serves the newest-first page."""
    with database_engine.begin() as connection:
        connection.execute(text("SET LOCAL enable_seqscan = off"))
        connection.execute(text("SET LOCAL enable_sort = off"))
        plan = "\n".join(
            str(row[0])
            for row in connection.execute(
                text(f"EXPLAIN {_PAGE.text}"),
                {
                    "deployment_id": _DEPLOYMENT,
                    "limit": 51,
                    "cursor_at": None,
                    "cursor_id": None,
                },
            )
        )
    assert "ix_merge_events_recent" in plan


def test_unmerge_retries_return_the_existing_reversal(
    database_engine: Engine, client: MemoryClient
) -> None:
    """A retried unmerge is safe; a scrubbed snapshot reports snapshot_erased."""
    survivor = _entity(database_engine, "River Studio")
    absorbed = _entity(database_engine, "River Studios")
    merge_id = _auto_merge(database_engine, survivor, absorbed)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE merge_events SET pre_merge_membership_snapshot = '{}'"
                " WHERE merge_id = :m"
            ),
            {"m": merge_id},
        )
    first = client.unmerge_identity(merge_id=merge_id)
    assert (first.already_reversed, first.snapshot_erased) == (False, True)
    state = _state(database_engine)
    again = client.unmerge_identity(merge_id=str(merge_id))
    assert again.reversal_id == first.reversal_id
    assert (again.already_reversed, again.snapshot_erased) == (True, True)
    assert _state(database_engine) == state


def test_repeated_pair_decisions_return_the_state_they_produced(
    database_engine: Engine, client: MemoryClient
) -> None:
    """A repeated merge returns the one root; a repeated keep_apart its two roots."""
    older = _entity(database_engine, "North Depot")
    newer = _entity(database_engine, "North Depot Ltd")
    merged = client.decide_identity_pair(
        entity_a=newer, entity_b=older, decision="merge"
    )
    assert merged.roots == (older,) and merged.merge_id is not None
    state = _state(database_engine)
    repeat = client.decide_identity_pair(
        entity_a=newer, entity_b=older, decision="merge"
    )
    assert repeat.roots == (older,) and repeat.merge_id is None
    assert _state(database_engine) == state

    left = _entity(database_engine, "Maple Street")
    right = _entity(database_engine, "Maple Avenue")
    apart = client.decide_identity_pair(
        entity_a=left, entity_b=right, decision="keep_apart"
    )
    assert set(apart.roots) == {left, right} and apart.merge_id is None
    state = _state(database_engine)
    assert (
        client.decide_identity_pair(
            entity_a=left, entity_b=right, decision="keep_apart"
        )
        == apart
    )
    assert _state(database_engine) == state


def test_every_refusal_keeps_its_code_and_changes_nothing(
    database_engine: Engine, client: MemoryClient
) -> None:
    """Unmerge and decision refusals reach the SDK with their codes; nothing moves."""
    survivor = _entity(database_engine, "Cedar Hall")
    absorbed = _entity(database_engine, "Cedar Hall East")
    merge_id = _auto_merge(database_engine, survivor, absorbed)
    reversed_merge = _auto_merge(
        database_engine,
        _entity(database_engine, "Pine Room"),
        _entity(database_engine, "Pine Rooms"),
    )
    reversal = client.unmerge_identity(merge_id=reversed_merge).reversal_id
    retired = _entity(database_engine, "Old Annex")
    with database_engine.begin() as connection:
        connection.execute(
            text("UPDATE entities SET status = 'retired' WHERE entity_id = :e"),
            {"e": retired},
        )
    state = _state(database_engine)

    cases = [
        (lambda: client.unmerge_identity(merge_id=uuid4()), 404, "unknown_merge"),
        (lambda: client.unmerge_identity(merge_id=reversal), 409, "is_reversal"),
        (
            lambda: client.decide_identity_pair(
                entity_a=survivor, entity_b=survivor, decision="merge"
            ),
            422,
            "same_entity",
        ),
        (
            lambda: client.decide_identity_pair(
                entity_a=survivor, entity_b=uuid4(), decision="merge"
            ),
            404,
            "unknown_entity",
        ),
        (
            lambda: client.decide_identity_pair(
                entity_a=survivor, entity_b=retired, decision="keep_apart"
            ),
            409,
            "retired_entity",
        ),
    ]
    for call, status, code in cases:
        with pytest.raises(IdentityRefused) as refused:
            call()
        assert (refused.value.status_code, refused.value.code) == (status, code)
        assert _state(database_engine) == state

    with pytest.raises(IdentityRefused) as already:
        client.decide_identity_pair(
            entity_a=absorbed, entity_b=survivor, decision="keep_apart"
        )
    assert (already.value.status_code, already.value.code) == (409, "already_merged")
    assert already.value.merge_ids == (merge_id,)
    assert _state(database_engine) == state

    # The survivor was merged away elsewhere; its redirect is stale now.
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities SET status = 'merged', merged_into = :r"
                " WHERE entity_id = :e"
            ),
            {"e": absorbed, "r": retired},
        )
    state = _state(database_engine)
    with pytest.raises(IdentityRefused) as stale:
        client.unmerge_identity(merge_id=merge_id)
    assert (stale.value.status_code, stale.value.code) == (
        409,
        "absorbed_not_merged_into_survivor",
    )
    assert _state(database_engine) == state
