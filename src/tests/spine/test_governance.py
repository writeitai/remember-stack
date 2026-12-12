"""WP-2.3 acceptance: pack installation, the D18 gate on a hallucination
sample, and the D5 `other:` funnel with promotion ranking."""

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.core import ExtensionPack
from rememberstack.core import PackEntityType
from rememberstack.core import WORK_PACK
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import OtherPredicateGrammarError
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import FactCatalog
from rememberstack.spine import install_pack
from rememberstack.spine import PackAnchorError
from rememberstack.spine import PackConflictError
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database
from tests.database_reset import truncate_data

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("d0000000-0000-0000-0000-000000000001")


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head and expose the accepted PostgreSQL integration engine."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip(
            "REMEMBERSTACK_DATABASE_URL is required for real PostgreSQL registry proofs"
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
    """A fresh deployment (with the universal core) per proof."""
    with database_engine.begin() as connection:
        truncate_data(connection=connection)
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="governance-test",
            name="Governance proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


def test_work_pack_installs_idempotently_with_anchored_rows(
    database_engine: Engine,
) -> None:
    """Enabling the Work pack writes tier=extension rows anchored to core
    parents; enabling twice is a no-op."""
    install_pack(engine=database_engine, pack=WORK_PACK)
    install_pack(engine=database_engine, pack=WORK_PACK)  # idempotent
    with database_engine.connect() as connection:
        types = (
            connection.execute(
                text(
                    "SELECT type, parent_type, tier, pack_id FROM entity_types"
                    " WHERE pack_id = 'work' ORDER BY type"
                )
            )
            .mappings()
            .all()
        )
        predicates = connection.execute(
            text(
                "SELECT count(*) FROM predicates"
                " WHERE pack_id = 'work' AND tier = 'extension'"
            )
        ).scalar_one()
        enabled = connection.execute(
            text(
                "SELECT count(*) FROM deployment_extension_packs WHERE pack_id = 'work'"
            )
        ).scalar_one()
    assert [(row["type"], row["parent_type"]) for row in types] == [
        ("Decision", "Event"),
        ("Goal", "Concept"),
        ("Task", "Event"),
    ]
    assert all(row["tier"] == "extension" for row in types)
    assert predicates == 6
    assert enabled == 1


def test_forking_pack_is_refused_whole(database_engine: Engine) -> None:
    """A pack anchored to an unregistered parent violates extend-never-fork
    and installs NOTHING."""
    forking = ExtensionPack(
        pack_id="forking",
        name="Forking",
        description="a pack that forks instead of extending",
        entity_types=(
            PackEntityType(
                type="Widget",
                parent_type="Gadget",  # not a registered type
                description="a forked thing",
            ),
        ),
    )
    with pytest.raises(PackAnchorError):
        install_pack(engine=database_engine, pack=forking)
    with database_engine.connect() as connection:
        count = connection.execute(
            text("SELECT count(*) FROM entity_types WHERE type = 'Widget'")
        ).scalar_one()
    assert count == 0


def test_other_funnel_registers_counts_and_ranks(database_engine: Engine) -> None:
    """The D5 escape: other:<freetext> lands as tier=other, usage-counted and
    ranked for promotion; the grammar is enforced."""
    from tests.fact_application_support import WriterCase

    case = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    facts = FactCatalog(engine=database_engine)
    for predicate in ("other:sponsors", "other:sponsors", "other:licenses"):
        facts.ensure_other_predicate(predicate=predicate)
    _, app = case.stage(day=10, kind="relation", predicate="other:sponsors")
    case.decide(
        decision={
            "target": {"new_handle": "sponsorship"},
            "new_facts": [
                {"handle": "sponsorship", "assertion_application_id": str(app)}
            ],
        }
    )
    original = case.apply(app=app)
    assert case.apply(app=app) == original
    _, more = case.stage(day=11, kind="relation", predicate="other:sponsors")
    case.decide(decision={"target": {"fact_id": original["fact_id"]}})
    case.apply(app=more)

    candidates = facts.promotion_candidates()
    assert candidates[0] == ("other:sponsors", 1)
    assert ("other:licenses", 0) in candidates

    # the funnel never leaks into the governed prompt vocabulary:
    prompt = facts.predicate_prompt_lines()
    assert "other:sponsors" not in prompt
    assert "works_for" in prompt


def test_pack_local_anchors_are_refused(database_engine: Engine) -> None:
    """Codex review: an anchor must be ALREADY registered — a pack-local
    chain (Child anchored to another type from the same pack) is refused."""
    chained = ExtensionPack(
        pack_id="chained",
        name="Chained",
        description="a pack whose type anchors to a sibling pack type",
        entity_types=(
            PackEntityType(type="Milestone", parent_type="Event", description="fine"),
            PackEntityType(
                type="SubMilestone",
                parent_type="Milestone",  # pack-local: refused
                description="chained",
            ),
        ),
    )
    with pytest.raises(PackAnchorError):
        install_pack(engine=database_engine, pack=chained)


def test_conflicting_existing_row_fails_the_whole_install(
    database_engine: Engine,
) -> None:
    """Codex review: an existing, differently-defined row under a pack name
    fails the WHOLE install — registries never silently blend."""
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entity_types (type, parent_type, description, tier)"
                " VALUES ('Task', 'Concept', 'a pre-existing Task', 'extension')"
            )
        )
    with pytest.raises(PackConflictError):
        install_pack(engine=database_engine, pack=WORK_PACK)
    with database_engine.connect() as connection:
        enabled = connection.execute(
            text("SELECT count(*) FROM deployment_extension_packs")
        ).scalar_one()
        goal = connection.execute(
            text("SELECT count(*) FROM entity_types WHERE type = 'Goal'")
        ).scalar_one()
    assert enabled == 0  # nothing installed, not even the clean rows
    assert goal == 0


def test_other_grammar_is_enforced_at_the_spine(database_engine: Engine) -> None:
    """Codex review: the grammar gate lives in the spine authority — invalid
    values are refused regardless of caller."""
    facts = FactCatalog(engine=database_engine)
    for bad in ("garbage", "other:Bad-Name", "other:", "other:UPPER"):
        with pytest.raises(OtherPredicateGrammarError):
            facts.ensure_other_predicate(predicate=bad)
