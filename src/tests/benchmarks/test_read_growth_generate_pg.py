"""The read-growth generator builds the smallest floor-satisfying fixture (§8.2).

One throwaway database, migrated to head, gets the minimum size with a small
vector sample; the generator's own checks (floors, roles, views, engine
parity, the checked-in ``expected/518.json``) run, and the test re-proves the
role values and floors through ``memory_v1`` independently.
"""

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from benchmarks.read_growth import plan
from benchmarks.read_growth.generate import generate
from benchmarks.read_growth.generate import GenerationResult
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.engine import make_url

from rememberstack.spine.settings import load_database_settings

_ROOT = Path(__file__).resolve().parents[3]
_VECTORS = 50


@pytest.fixture(scope="module")
def database_url() -> str:
    """The configured server; the fixture database is created beside it."""
    try:
        return load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for the generator proof")


@pytest.fixture(scope="module")
def fixture_engine(database_url: str) -> Iterator[Engine]:
    """A fresh, migrated database, dropped with its roles afterwards."""
    name = f"rs_read_growth_{uuid4().hex[:12]}"
    admin = create_engine(database_url, isolation_level="AUTOCOMMIT")
    url = (
        make_url(database_url).set(database=name).render_as_string(hide_password=False)
    )
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(url)
    try:
        config = Config(str(_ROOT / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", url)
        command.upgrade(config=config, revision="head")
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            for prefix in ("rememberstack_query_", "rememberstack_graph_"):
                connection.execute(text(f'DROP ROLE IF EXISTS "{prefix}{name}"'))
        admin.dispose()


@pytest.fixture(scope="module")
def generated(fixture_engine: Engine) -> GenerationResult:
    return generate(
        engine=fixture_engine,
        size=plan.minimum_size(),
        vectors_per_target=_VECTORS,
        rewrite_expected=False,
    )


def test_roles_have_their_declared_shapes(generated: GenerationResult) -> None:
    roles = generated.roles

    assert set(roles) == {
        "deployment",
        "heaviest_document",
        "typical_document",
        "hub_entity",
        "hub_entity_name",
        "typical_entity",
        "merged_entity",
        "hub_observation",
        "relation",
        "predicate",
        "tags",
        "claim",
        "chunk",
        "version",
        "section",
        "forget",
        "common_term",
        "today",
    }
    assert roles["predicate"] == plan.ROLE_PREDICATE
    assert roles["today"] == "2026-12-01T00:00:00Z"
    assert roles["hub_entity_name"] == plan.HUB_NAME
    assert roles["common_term"] == plan.COMMON_TERM
    assert roles["section"] == "part-0"
    tags = roles["tags"]
    assert isinstance(tags, list)
    assert [str(UUID(tag)) for tag in tags] == tags
    assert len(set(tags)) == 2
    for name, value in roles.items():
        if name not in {
            "predicate",
            "today",
            "tags",
            "hub_entity_name",
            "section",
            "common_term",
        }:
            assert isinstance(value, str)
            assert str(UUID(value)) == value


def test_roles_resolve_through_memory_v1(
    fixture_engine: Engine, generated: GenerationResult
) -> None:
    roles = generated.roles
    with fixture_engine.connect() as connection:
        heaviest = connection.execute(
            text(
                "SELECT count(*) FROM memory_v1.claims_live "
                "WHERE doc_id = CAST(:doc AS uuid)"
            ),
            {"doc": roles["heaviest_document"]},
        ).scalar_one()
        typical = connection.execute(
            text(
                "SELECT count(*) FROM memory_v1.claims_live "
                "WHERE doc_id = CAST(:doc AS uuid)"
            ),
            {"doc": roles["typical_document"]},
        ).scalar_one()
        hub_documents = connection.execute(
            text(
                "SELECT live_document_count FROM memory_v1.entities_current "
                "WHERE entity_id = CAST(:entity AS uuid)"
            ),
            {"entity": roles["hub_entity"]},
        ).scalar_one()
        survivor = connection.execute(
            text(
                "SELECT survivor_entity_id::text FROM v_memory_entity_survivor "
                "WHERE entity_id = CAST(:entity AS uuid)"
            ),
            {"entity": roles["merged_entity"]},
        ).scalar_one()
        current = connection.execute(
            text(
                "SELECT count(*) FROM memory_v1.facts_current "
                "WHERE fact_id IN (CAST(:relation AS uuid), CAST(:obs AS uuid))"
            ),
            {"relation": roles["relation"], "obs": roles["hub_observation"]},
        ).scalar_one()
        chunk_of_claim = connection.execute(
            text(
                "SELECT chunk_id::text FROM memory_v1.claims_live "
                "WHERE claim_id = CAST(:claim AS uuid)"
            ),
            {"claim": roles["claim"]},
        ).scalar_one()

    assert heaviest == plan.HEAVIEST_CLAIMS
    assert typical == plan.TYPICAL_CLAIMS
    assert hub_documents * 4 >= plan.minimum_size()
    assert survivor == roles["hub_entity"]
    assert current == 2
    assert chunk_of_claim == roles["chunk"]


def test_next_page_floors_hold(
    fixture_engine: Engine, generated: GenerationResult
) -> None:
    roles = generated.roles
    with fixture_engine.connect() as connection:
        archived = connection.execute(
            text(
                "SELECT count(*) FROM memory_v1.documents_live "
                "WHERE archived_at IS NOT NULL"
            )
        ).scalar_one()
        predicate_relations = connection.execute(
            text(
                "SELECT count(*) FROM memory_v1.facts_current "
                "WHERE fact_kind = 'relation' AND predicate = :predicate"
            ),
            {"predicate": roles["predicate"]},
        ).scalar_one()
        hub_relations = connection.execute(
            text(
                "SELECT count(*) FROM memory_v1.facts_current "
                "WHERE fact_kind = 'relation' AND CAST(:hub AS uuid) "
                "IN (subject_entity_id, object_entity_id)"
            ),
            {"hub": roles["hub_entity"]},
        ).scalar_one()
        tagged = connection.execute(
            text(
                "SELECT count(*) FROM ("
                " SELECT doc_id FROM memory_v1.document_tags_live"
                " WHERE tag_id = ANY(CAST(:tags AS uuid[]))"
                " GROUP BY doc_id HAVING count(*) = 2) both_tags"
            ),
            {"tags": roles["tags"]},
        ).scalar_one()

    assert archived >= plan.FLOOR
    assert predicate_relations >= plan.FLOOR
    assert hub_relations >= plan.FLOOR
    assert tagged >= plan.FLOOR


def test_every_target_embeds_the_requested_sample(generated: GenerationResult) -> None:
    assert generated.recorded["embedded"] == {
        "claims": _VECTORS,
        "chunks": _VECTORS,
        "facts": _VECTORS,
        "entities": _VECTORS,
    }
    assert generated.recorded["tables"]["documents"]["rows"] == plan.minimum_size()
