"""Acceptance proofs for live PostgreSQL 18 graph queries.

The corpus is authority data only: there is no graph export, rebuild, snapshot,
or cache. One-hop reads exercise the relational one-hop statement; deeper
neighborhoods, shortest-tier entity and directed citation paths exercise the
bounded recursive helpers.
"""

from collections.abc import Iterable
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from datetime import UTC
from pathlib import Path
from time import monotonic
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
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import DBAPIError

from remember.models import Envelope as ClientEnvelope
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import NegativeKind
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine.postgres_graph_sql import HISTORY_NEIGHBORHOOD_GUARD
from rememberstack.spine.postgres_graph_sql import HISTORY_NEIGHBORHOOD_ONE_HOP
from rememberstack.spine.settings import load_database_settings
from rememberstack.surfaces import GraphQueries
import rememberstack.surfaces.graph_queries as graph_queries_module
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("43000000-0000-0000-0000-000000000001")
_OTHER_DEPLOYMENT_ID = UUID("43000000-0000-0000-0000-000000000002")
_JAN_2024 = datetime(2024, 1, 1, tzinfo=UTC)
_JUN_2024 = datetime(2024, 6, 1, tzinfo=UTC)
_JAN_2026 = datetime(2026, 1, 1, tzinfo=UTC)
_JAN_2027 = datetime(2027, 1, 1, tzinfo=UTC)


def _walk_plan_nodes(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield every node in one PostgreSQL JSON execution plan."""
    yield node
    for child in node.get("Plans", []):
        yield from _walk_plan_nodes(child)


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head and expose a PostgreSQL 18 engine."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for graph proofs")
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    # JIT compilation costs tens of milliseconds per statement on a loaded CI
    # runner and spends the traversal's clock budget before any edge is read;
    # these proofs are about plans and budgets, not JIT.
    engine = create_engine(database_url, connect_args={"options": "-c jit=off"})
    try:
        yield engine
    finally:
        engine.dispose()


def _served_version(*, connection: Connection, doc_id: UUID, version_no: int) -> UUID:
    """Give a document a new ready version, make it the served one, return it."""
    version_id, representation_id = uuid4(), uuid4()
    content_hash = f"graph-citing-{doc_id}-{version_no}"
    connection.execute(
        text(
            "INSERT INTO content_objects (deployment_id, content_hash, mime,"
            " raw_uri) VALUES (:deployment_id, :content_hash, 'text/plain',"
            " 'raw')"
        ),
        {"deployment_id": _DEPLOYMENT_ID, "content_hash": content_hash},
    )
    connection.execute(
        text(
            "INSERT INTO document_versions (version_id, deployment_id, doc_id,"
            " content_hash, version_no, status) VALUES (:version_id,"
            " :deployment_id, :doc_id, :content_hash, :version_no, 'ready')"
        ),
        {
            "version_id": version_id,
            "deployment_id": _DEPLOYMENT_ID,
            "doc_id": doc_id,
            "content_hash": content_hash,
            "version_no": version_no,
        },
    )
    connection.execute(
        text(
            "INSERT INTO document_representations (representation_id,"
            " deployment_id, version_id, route, status) VALUES"
            " (:representation_id, :deployment_id, :version_id, 'passthrough',"
            " 'ready')"
        ),
        {
            "representation_id": representation_id,
            "deployment_id": _DEPLOYMENT_ID,
            "version_id": version_id,
        },
    )
    connection.execute(
        text(
            "UPDATE document_versions SET current_representation_id ="
            " :representation_id WHERE version_id = :version_id"
        ),
        {"representation_id": representation_id, "version_id": version_id},
    )
    connection.execute(
        text(
            "UPDATE documents SET current_version_id = :version_id"
            " WHERE doc_id = :doc_id"
        ),
        {"version_id": version_id, "doc_id": doc_id},
    )
    return version_id


def _reference_generation(
    *, connection: Connection, doc_id: UUID, version_id: UUID
) -> UUID:
    """Open the active supplied reference generation of one version."""
    generation_id = uuid4()
    connection.execute(
        text(
            "INSERT INTO document_reference_generations (generation_id,"
            " deployment_id, doc_id, version_id, origin, input_hash,"
            " request_seq, artifact_uri, status) VALUES (:generation,"
            " :deployment_id, :doc_id, :version_id, 'supplied', 'h', 1,"
            " 'refs.ndjson', 'active')"
        ),
        {
            "generation": generation_id,
            "deployment_id": _DEPLOYMENT_ID,
            "doc_id": doc_id,
            "version_id": version_id,
        },
    )
    return generation_id


def _add_reference(
    *,
    connection: Connection,
    generation_id: UUID,
    from_doc_id: UUID,
    version_id: UUID,
    to_doc_id: UUID,
    binding: str = "floating",
    version_key: str | None = None,
    label: str | None = None,
) -> UUID:
    """Write one resolved ``cites`` reference of a version's generation."""
    crossref_id = uuid4()
    connection.execute(
        text(
            "INSERT INTO document_crossrefs (crossref_id, deployment_id,"
            " from_doc_id, from_version_id, generation_id, to_doc_id,"
            " kind, origin, resolved, binding, to_version_key,"
            " source_label)"
            " VALUES (:crossref_id, :deployment_id, :from_doc_id,"
            " :version_id, :generation, :to_doc_id, 'cites', 'supplied',"
            " true, CAST(:binding AS crossref_binding), :version_key,"
            " :label)"
        ),
        {
            "crossref_id": crossref_id,
            "deployment_id": _DEPLOYMENT_ID,
            "from_doc_id": from_doc_id,
            "version_id": version_id,
            "generation": generation_id,
            "to_doc_id": to_doc_id,
            "binding": binding,
            "version_key": version_key,
            "label": label,
        },
    )
    return crossref_id


class _GraphCorpus:
    """People, projects, organizations, and a citation chain."""

    def __init__(self, *, engine: Engine) -> None:
        """Insert a compact authority corpus with current and historical edges."""
        entities = (
            "Alice",
            "Bob",
            "Carol",
            "Acme",
            "Beacon",
            "ESB Migration",
            "Vector Databases",
            "Traveler",
            "Prague",
        ) + tuple(f"Hub Leaf {index:02d}" for index in range(20))
        self.ids = {name: uuid4() for name in entities}
        self.docs: dict[str, UUID] = {}
        self.relations: dict[tuple[str, str, str], UUID] = {}
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO predicates (deployment_id, predicate,"
                    " parent_predicate, description, tier) VALUES"
                    " (:deployment_id, 'connected_to', 'related_to',"
                    " 'A bounded graph-fixture connection.', 'extension')"
                ),
                {"deployment_id": _DEPLOYMENT_ID},
            )
            for name in entities:
                connection.execute(
                    text(
                        "INSERT INTO entities (entity_id, deployment_id,"
                        " canonical_name, normalized_name)"
                        " VALUES (:entity_id, :deployment_id, :name, lower(:name))"
                    ),
                    {
                        "entity_id": self.ids[name],
                        "deployment_id": _DEPLOYMENT_ID,
                        "name": name,
                    },
                )
                connection.execute(
                    text(
                        "INSERT INTO documents (doc_id, deployment_id, source_kind,"
                        " source_ref, document_entity_id, title) VALUES"
                        " (:doc_id, :deployment_id, 'upload', :source_ref,"
                        " :entity_id, :title)"
                    ),
                    {
                        "doc_id": uuid4(),
                        "deployment_id": _DEPLOYMENT_ID,
                        "source_ref": f"graph-entity-{self.ids[name]}",
                        "entity_id": self.ids[name],
                        "title": name,
                    },
                )
            connection.execute(
                text(
                    "INSERT INTO predicates (deployment_id, predicate,"
                    " parent_predicate, description, tier)"
                    " VALUES (:deployment_id, 'other:traveled', 'related_to',"
                    " 'Dynamic travel relation for D97 graph coverage', 'other')"
                ),
                {"deployment_id": _DEPLOYMENT_ID},
            )
            evidence_doc, evidence_claim = self._seed_claim(connection=connection)
            self.evidence_doc = evidence_doc
            for subject, predicate, obj in (
                ("Alice", "works_for", "Acme"),
                ("Bob", "works_for", "Acme"),
                ("Alice", "works_on", "Beacon"),
                ("Carol", "works_on", "ESB Migration"),
                ("Beacon", "part_of", "ESB Migration"),
                ("Bob", "knows_about", "Vector Databases"),
                ("Traveler", "other:traveled", "Prague"),
            ):
                relation_id = self._seed_edge(
                    connection=connection,
                    evidence_doc=evidence_doc,
                    evidence_claim=evidence_claim,
                    subject=subject,
                    predicate=predicate,
                    obj=obj,
                )
                self.relations[(subject, predicate, obj)] = relation_id
            for leaf in (name for name in entities if name.startswith("Hub Leaf")):
                self._seed_edge(
                    connection=connection,
                    evidence_doc=evidence_doc,
                    evidence_claim=evidence_claim,
                    subject="Acme",
                    predicate="connected_to",
                    obj=leaf,
                )
            self._seed_edge(
                connection=connection,
                evidence_doc=evidence_doc,
                evidence_claim=evidence_claim,
                subject="Carol",
                predicate="works_for",
                obj="Acme",
                valid_from=_JAN_2024,
                valid_until=_JUN_2024,
            )
            for title in ("Report", "Follow-up", "Original Spec"):
                doc_id = uuid4()
                self.docs[title] = doc_id
                connection.execute(
                    text(
                        "INSERT INTO documents (doc_id, deployment_id, source_kind,"
                        " source_ref, title) VALUES (:doc_id, :deployment_id,"
                        " 'upload', :source_ref, :title)"
                    ),
                    {
                        "doc_id": doc_id,
                        "deployment_id": _DEPLOYMENT_ID,
                        "source_ref": title.lower().replace(" ", "-"),
                        "title": title,
                    },
                )
            # One pinned reference and one floating reference that carries the
            # caller's label, so citation edges prove both qualifiers.
            for citing, cited, binding, version_key, label in (
                ("Report", "Follow-up", "pinned", "follow-up-v1", None),
                ("Follow-up", "Original Spec", "floating", None, "wording-unresolved"),
            ):
                # D140: a reference is made by the citing document's served
                # version, through its active reference generation
                version_id = _served_version(
                    connection=connection, doc_id=self.docs[citing], version_no=1
                )
                _add_reference(
                    connection=connection,
                    generation_id=_reference_generation(
                        connection=connection,
                        doc_id=self.docs[citing],
                        version_id=version_id,
                    ),
                    from_doc_id=self.docs[citing],
                    version_id=version_id,
                    to_doc_id=self.docs[cited],
                    binding=binding,
                    version_key=version_key,
                    label=label,
                )

    def _seed_claim(self, *, connection: Connection) -> tuple[UUID, UUID]:
        """Create one complete live evidence coordinate for all relation facts."""
        doc_id = uuid4()
        version_id = uuid4()
        representation_id = uuid4()
        chunk_id = uuid4()
        claim_id = uuid4()
        content_hash = f"graph-evidence-{doc_id}"
        connection.execute(
            text(
                "INSERT INTO documents (doc_id, deployment_id, source_kind,"
                " source_ref, title) VALUES (:doc_id, :deployment_id, 'upload',"
                " :source_ref, 'Evidence')"
            ),
            {
                "doc_id": doc_id,
                "deployment_id": _DEPLOYMENT_ID,
                "source_ref": content_hash,
            },
        )
        connection.execute(
            text(
                "INSERT INTO content_objects (deployment_id, content_hash, mime,"
                " raw_uri) VALUES (:deployment_id, :content_hash, 'text/plain',"
                " :raw_uri)"
            ),
            {
                "deployment_id": _DEPLOYMENT_ID,
                "content_hash": content_hash,
                "raw_uri": f"mem://{content_hash}",
            },
        )
        connection.execute(
            text(
                "INSERT INTO document_versions (version_id, deployment_id, doc_id,"
                " content_hash, version_no, status) VALUES (:version_id,"
                " :deployment_id, :doc_id, :content_hash, 1, 'ready')"
            ),
            {
                "version_id": version_id,
                "deployment_id": _DEPLOYMENT_ID,
                "doc_id": doc_id,
                "content_hash": content_hash,
            },
        )
        connection.execute(
            text(
                "INSERT INTO document_representations (representation_id,"
                " deployment_id, version_id, route, status) VALUES"
                " (:representation_id, :deployment_id, :version_id,"
                " 'passthrough', 'ready')"
            ),
            {
                "representation_id": representation_id,
                "deployment_id": _DEPLOYMENT_ID,
                "version_id": version_id,
            },
        )
        # a ready version reads its current representation (D65), as the
        # catalog records when the representation becomes ready
        connection.execute(
            text(
                "UPDATE document_versions SET current_representation_id ="
                " :representation_id WHERE version_id = :version_id"
            ),
            {"representation_id": representation_id, "version_id": version_id},
        )
        connection.execute(
            text(
                "INSERT INTO chunks (chunk_id, deployment_id, doc_id, version_id,"
                " representation_id, ordinal, block_start, block_end,"
                " chunk_content_hash, extraction_input_hash, char_start, char_end)"
                " VALUES (:chunk_id, :deployment_id, :doc_id, :version_id,"
                " :representation_id, 0, 0, 0, :content_hash, :content_hash, 0, 8)"
            ),
            {
                "chunk_id": chunk_id,
                "deployment_id": _DEPLOYMENT_ID,
                "doc_id": doc_id,
                "version_id": version_id,
                "representation_id": representation_id,
                "content_hash": content_hash,
            },
        )
        connection.execute(
            text(
                "INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id,"
                " claim_text, source_span, char_start, char_end, anchor_ok,"
                " window_membership_ok, extractor_version) VALUES (:claim_id,"
                " :deployment_id, :doc_id, :chunk_id, 'evidence', 'evidence',"
                " 0, 8, true, true, 'graph-test')"
            ),
            {
                "claim_id": claim_id,
                "deployment_id": _DEPLOYMENT_ID,
                "doc_id": doc_id,
                "chunk_id": chunk_id,
            },
        )
        # the origin occurrence claim_catalog writes with every claim
        connection.execute(
            text(
                "INSERT INTO chunk_claims (deployment_id, chunk_id, claim_id, evidence_spans)"
                " SELECT deployment_id, chunk_id, claim_id, jsonb_build_array("
                "jsonb_build_object('char_start', char_start, 'char_end', char_end))"
                " FROM claims WHERE claim_id = :origin_claim"
            ),
            {"origin_claim": claim_id},
        )
        return doc_id, claim_id

    def _seed_edge(
        self,
        *,
        connection: Connection,
        evidence_doc: UUID,
        evidence_claim: UUID,
        subject: str,
        predicate: str,
        obj: str,
        valid_from: datetime | None = _JAN_2024,
        valid_until: datetime | None = None,
    ) -> UUID:
        """Create one supported relation with optional world-time bounds."""
        relation_id = uuid4()
        connection.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id,"
                " normalizer_version, fact_label, evidence_count, valid_from,"
                " valid_until, valid_precision, window_claim_ids) VALUES (:relation_id, :deployment_id,"
                " :subject_entity_id, :predicate, :object_entity_id, 'toy',"
                " :fact_label, 1, :valid_from, :valid_until, :precision, ARRAY[:claim]::uuid[])"
            ),
            {
                "relation_id": relation_id,
                "deployment_id": _DEPLOYMENT_ID,
                "subject_entity_id": self.ids[subject],
                "predicate": predicate,
                "object_entity_id": self.ids[obj],
                "fact_label": f"{subject} {predicate} {obj}",
                "valid_from": valid_from,
                "valid_until": valid_until,
                "precision": "open" if valid_until is None else "instant",
                "claim": evidence_claim,
            },
        )
        connection.execute(
            text(
                "INSERT INTO relation_evidence (deployment_id, relation_id,"
                " claim_id, doc_id, stance, normalizer_version) VALUES"
                " (:deployment_id, :relation_id, :claim_id, :doc_id,"
                " 'supports', 'toy')"
            ),
            {
                "deployment_id": _DEPLOYMENT_ID,
                "relation_id": relation_id,
                "claim_id": evidence_claim,
                "doc_id": evidence_doc,
            },
        )
        return relation_id


@pytest.fixture()
def graph(database_engine: Engine) -> Iterator[GraphQueries]:
    """Expose authority rows directly through the live graph facade."""
    with database_engine.begin() as connection:
        connection.execute(text("TRUNCATE TABLE deployments CASCADE"))
    for deployment_id, slug in (
        (_DEPLOYMENT_ID, "graph-query-test"),
        (_OTHER_DEPLOYMENT_ID, "graph-query-other"),
    ):
        DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
            deployment_input=DeploymentBootstrapInput(
                deployment_id=deployment_id,
                slug=slug,
                name=slug,
                default_language="en",
                raw_bucket="mem://raw",
                artifacts_bucket="mem://artifacts",
                corpusfs_bucket="mem://corpusfs",
            )
        )
    corpus = _GraphCorpus(engine=database_engine)
    queries = GraphQueries(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    queries.ids = corpus.ids  # type: ignore[attr-defined]
    queries.docs = corpus.docs  # type: ignore[attr-defined]
    queries.evidence_doc = corpus.evidence_doc  # type: ignore[attr-defined]
    queries.relations = corpus.relations  # type: ignore[attr-defined]
    yield queries


def _names(envelope: object) -> set[str]:
    """Return the names carried by an envelope's nodes."""
    return {node.name for node in envelope.nodes}  # type: ignore[attr-defined]


def _path_rows(rows: Iterable[RowMapping]) -> list[tuple[object, object, object]]:
    """Return comparable path tuples from mapped graph rows."""
    return [
        (row["hops"], tuple(row["relation_ids"]), tuple(row["node_ids"]))
        for row in rows
        if row["row_kind"] == "data"
    ]


def test_one_hop_neighborhood_is_live_and_paginates(graph: GraphQueries) -> None:
    """A one-hop read sees authority immediately and discloses paging."""
    ids = graph.ids  # type: ignore[attr-defined]
    full = graph.neighborhood(entity_id=ids["Acme"], hops=1)
    assert {"Alice", "Bob"} <= _names(full)
    assert full.freshness.pg_live_ts is not None
    assert full.truncation is not None and full.truncation.truncated is False
    first = graph.neighborhood(entity_id=ids["Acme"], hops=1, limit=1)
    assert first.next_cursor is not None
    assert first.truncation is not None
    assert first.truncation.truncated is True
    assert first.truncation.reason == "result_budget"
    second = graph.neighborhood(
        entity_id=ids["Acme"], hops=1, limit=1, cursor=first.next_cursor
    )
    assert _names(first).isdisjoint(_names(second))
    # A cursor belongs to one (entity, hops, predicates) listing.
    wrong_entity = graph.neighborhood(
        entity_id=ids["Alice"], hops=1, limit=1, cursor=first.next_cursor
    )
    assert (
        wrong_entity.negative is not None
        and wrong_entity.negative.kind is NegativeKind.BOUNDARY
    )
    wrong_hops = graph.neighborhood(
        entity_id=ids["Acme"], hops=2, limit=1, cursor=first.next_cursor
    )
    assert (
        wrong_hops.negative is not None
        and wrong_hops.negative.kind is NegativeKind.BOUNDARY
    )
    foreign = GraphQueries(engine=graph._engine, deployment_id=_OTHER_DEPLOYMENT_ID)
    wrong_project = foreign.neighborhood(
        entity_id=ids["Acme"], hops=1, cursor=first.next_cursor
    )
    assert wrong_project.negative is not None
    assert wrong_project.negative.kind is NegativeKind.BOUNDARY


@pytest.mark.parametrize("hops", [1, 2])
def test_neighborhood_cursor_keeps_survivors_after_edge_deletion(
    graph: GraphQueries, database_engine: Engine, hops: int
) -> None:
    """Deleting a returned edge must not shift an untouched neighbor past us."""
    anchor = graph.ids["Acme"]  # type: ignore[attr-defined]
    full = graph.neighborhood(entity_id=anchor, hops=hops, include_paths=True)
    first = graph.neighborhood(entity_id=anchor, hops=hops, limit=1, include_paths=True)
    assert first.next_cursor is not None
    returned_edge = first.paths[0].edges[0].relation_id
    # Leaves attached directly to Acme survive removal of another direct edge.
    untouched = {
        path.nodes[-1].entity_id
        for path in full.paths
        if returned_edge not in {edge.relation_id for edge in path.edges}
    }
    with database_engine.begin() as connection:
        connection.execute(
            text("DELETE FROM relation_evidence WHERE relation_id = :edge"),
            {"edge": returned_edge},
        )
        connection.execute(
            text("DELETE FROM relations WHERE relation_id = :edge"),
            {"edge": returned_edge},
        )
    seen = {node.entity_id for node in first.nodes}
    cursor = first.next_cursor
    while cursor is not None:
        page = graph.neighborhood(entity_id=anchor, hops=hops, limit=3, cursor=cursor)
        identifiers = {node.entity_id for node in page.nodes}
        assert seen.isdisjoint(identifiers)
        seen.update(identifiers)
        cursor = page.next_cursor
    assert untouched <= seen


def test_shared_graph_scope_restores_outer_transaction_settings(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """Graph-only settings end while the caller-owned snapshot stays usable."""
    ids = graph.ids  # type: ignore[attr-defined]
    setting_names = (
        "statement_timeout",
        "transaction_timeout",
        "lock_timeout",
        "idle_in_transaction_session_timeout",
        "temp_file_limit",
        "max_parallel_workers_per_gather",
        "enable_seqscan",
        "work_mem",
    )
    with database_engine.connect().execution_options(
        isolation_level="REPEATABLE READ"
    ) as connection:
        connection.exec_driver_sql("SET TRANSACTION READ ONLY")
        connection.exec_driver_sql("SET LOCAL statement_timeout = '17s'")
        connection.exec_driver_sql("SET LOCAL transaction_timeout = '19s'")
        connection.exec_driver_sql("SET LOCAL enable_seqscan = on")
        before = {
            name: connection.exec_driver_sql(f"SHOW {name}").scalar_one()
            for name in setting_names
        }

        answer = graph.neighborhood(
            entity_id=ids["Acme"],
            hops=1,
            _deadline=monotonic() + 5.0,
            _connection=connection,
        )

        after = {
            name: connection.exec_driver_sql(f"SHOW {name}").scalar_one()
            for name in setting_names
        }
        assert {"Alice", "Bob"} <= _names(answer)
        assert after == before
        assert connection.exec_driver_sql("SELECT 1").scalar_one() == 1
        assert (
            connection.exec_driver_sql("SHOW transaction_read_only").scalar_one()
            == "on"
        )


def test_tombstoned_relation_evidence_disappears_and_restores_live(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """A relation never outlives its last live evidence document."""
    evidence_doc = graph.evidence_doc  # type: ignore[attr-defined]
    relation_id = graph.relations[("Alice", "works_for", "Acme")]  # type: ignore[attr-defined]
    with database_engine.begin() as connection:
        before = connection.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM "
                "rememberstack_graph_internal.relations_history "
                "WHERE deployment_id = :deployment_id "
                "AND relation_id = :relation_id)"
            ),
            {"deployment_id": _DEPLOYMENT_ID, "relation_id": relation_id},
        ).scalar_one()
        assert before is True
        connection.execute(
            text(
                "UPDATE documents SET deleted_at = now() "
                "WHERE deployment_id = :deployment_id AND doc_id = :doc_id"
            ),
            {"deployment_id": _DEPLOYMENT_ID, "doc_id": evidence_doc},
        )
    with database_engine.connect() as connection:
        private_present = connection.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM "
                "rememberstack_graph_internal.relations_history "
                "WHERE deployment_id = :deployment_id "
                "AND relation_id = :relation_id)"
            ),
            {"deployment_id": _DEPLOYMENT_ID, "relation_id": relation_id},
        ).scalar_one()
        public_present = connection.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM memory_v1.graph_edges_visible_history "
                "WHERE deployment_id = :deployment_id "
                "AND relation_id = :relation_id)"
            ),
            {"deployment_id": _DEPLOYMENT_ID, "relation_id": relation_id},
        ).scalar_one()
    assert private_present is public_present is False
    absent = graph.neighborhood(entity_id=graph.ids["Acme"], hops=1)  # type: ignore[attr-defined]
    assert absent.negative is not None
    assert absent.negative.kind is NegativeKind.KNOWN_EMPTY

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE documents SET deleted_at = NULL "
                "WHERE deployment_id = :deployment_id AND doc_id = :doc_id"
            ),
            {"deployment_id": _DEPLOYMENT_ID, "doc_id": evidence_doc},
        )
    restored = graph.neighborhood(entity_id=graph.ids["Acme"], hops=1)  # type: ignore[attr-defined]
    assert "Alice" in _names(restored)


def test_empty_predicates_include_dynamic_other_edges(graph: GraphQueries) -> None:
    """D97: an empty live-graph filter includes dynamic `other:*` relations."""
    ids = graph.ids  # type: ignore[attr-defined]

    unfiltered = graph.neighborhood(entity_id=ids["Traveler"], hops=1)
    dynamic = graph.neighborhood(
        entity_id=ids["Traveler"], hops=1, predicates=("other:traveled",)
    )
    unrelated = graph.neighborhood(
        entity_id=ids["Traveler"], hops=1, predicates=("works_for",)
    )

    assert _names(unfiltered) == {"Prague"}
    assert _names(dynamic) == {"Prague"}
    assert _names(unrelated) == set()


def test_tombstoned_crossref_endpoint_disappears_and_restores_live(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """Citation traversal uses no stale edge after either endpoint tombstones."""
    docs = graph.docs  # type: ignore[attr-defined]
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE documents SET deleted_at = now() "
                "WHERE deployment_id = :deployment_id AND doc_id = :doc_id"
            ),
            {"deployment_id": _DEPLOYMENT_ID, "doc_id": docs["Follow-up"]},
        )
    missing = graph.citation_path(
        from_doc_id=docs["Report"], to_doc_id=docs["Original Spec"]
    )
    assert missing.negative is not None
    assert missing.negative.kind is NegativeKind.KNOWN_EMPTY
    with database_engine.connect() as connection:
        assert connection.execute(
            text(
                "SELECT count(*) = 0 FROM "
                "rememberstack_graph_internal.crossrefs_live "
                "WHERE deployment_id = :deployment_id"
            ),
            {"deployment_id": _DEPLOYMENT_ID},
        ).scalar_one()

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE documents SET deleted_at = NULL "
                "WHERE deployment_id = :deployment_id AND doc_id = :doc_id"
            ),
            {"deployment_id": _DEPLOYMENT_ID, "doc_id": docs["Follow-up"]},
        )
    restored = graph.citation_path(
        from_doc_id=docs["Report"], to_doc_id=docs["Original Spec"]
    )
    assert restored.negative is None and restored.paths[0].length == 2


def test_graph_view_keys_are_unique(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """Every graph node and edge view is unique on its key columns."""
    del graph
    key_contracts = (
        ("rememberstack_graph_internal.entities_live", "deployment_id, entity_id"),
        ("rememberstack_graph_internal.documents_live", "deployment_id, doc_id"),
        (
            "rememberstack_graph_internal.relations_current",
            "deployment_id, relation_id",
        ),
        (
            "rememberstack_graph_internal.relations_history",
            "deployment_id, relation_id",
        ),
        ("rememberstack_graph_internal.crossrefs_live", "deployment_id, crossref_id"),
        ("memory_v1.entity_document_mentions", "deployment_id, entity_id, doc_id"),
    )
    with database_engine.connect() as connection:
        for relation, keys in key_contracts:
            duplicates = connection.exec_driver_sql(
                f"SELECT count(*) FROM (SELECT {keys}, count(*) "
                f"FROM {relation} GROUP BY {keys} HAVING count(*) > 1) AS d"
            ).scalar_one()
            assert duplicates == 0, relation


def test_view_owner_cannot_bypass_invoker_source_acl(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """Revoking one edge-view grant makes the one-hop read fail for the graph role."""
    del graph
    parameters = {
        "deployment_id": _DEPLOYMENT_ID,
        "anchor_id": uuid4(),
        "max_depth": 1,
        "predicates": None,
        "valid_at": _JAN_2027,
        "believed_at": _JAN_2027,
        "max_results": 1,
        "expansion_budget": 8,
        "after": None,
        "guard_examined_edges": 0,
    }
    with database_engine.connect() as connection:
        transaction = connection.begin()
        role = connection.execute(
            text("SELECT quote_ident('rememberstack_graph_' || current_database())")
        ).scalar_one()
        try:
            connection.exec_driver_sql(
                f"REVOKE SELECT ON rememberstack_graph_internal.relations_history "
                f"FROM {role}"
            )
            connection.exec_driver_sql(f"SET LOCAL ROLE {role}")
            with pytest.raises(DBAPIError):
                connection.execute(text(HISTORY_NEIGHBORHOOD_ONE_HOP), parameters).all()
        finally:
            transaction.rollback()


def test_one_hop_read_matches_canonical_helper_under_budget(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """The one-hop read and the canonical frontier return identical paths."""
    anchor_id = graph.ids["Acme"]  # type: ignore[attr-defined]
    with database_engine.connect().execution_options(
        isolation_level="REPEATABLE READ"
    ) as connection:
        connection.exec_driver_sql("SET TRANSACTION READ ONLY")
        operation_at = connection.execute(
            text("SELECT statement_timestamp()")
        ).scalar_one()
        parameters = {
            "deployment_id": _DEPLOYMENT_ID,
            "anchor_id": anchor_id,
            "max_depth": 1,
            "predicates": None,
            "valid_at": operation_at,
            "believed_at": operation_at,
            "max_results": 500,
            "expansion_budget": 2000,
            "frontier_budget": 1000,
            "time_budget_ms": 10000,  # the clock never decides this comparison
            "after": None,
        }
        one_hop = graph_queries_module._shallow_neighborhood_rows(  # noqa: SLF001
            connection=connection, parameters=parameters
        )
        helper = (
            connection.execute(
                text(
                    "SELECT * FROM memory_v1.graph_neighborhood("
                    ":deployment_id, :anchor_id, :max_depth, :predicates, "
                    ":valid_at, :believed_at, :max_results, :expansion_budget, "
                    ":frontier_budget, :time_budget_ms)"
                ),
                parameters,
            )
            .mappings()
            .all()
        )
        connection.rollback()
    assert _path_rows(one_hop) == _path_rows(helper)
    one_hop_status = next(row for row in one_hop if row["row_kind"] == "status")
    helper_status = next(row for row in helper if row["row_kind"] == "status")
    assert one_hop_status["examined_edges"] == helper_status["examined_edges"]
    assert one_hop_status["truncated"] == helper_status["truncated"] is False


def test_recursive_helper_null_depth_uses_default_and_truthful_data_status(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """Explicit NULL depth stays valid and every broad-projection row agrees."""
    anchor_id = graph.ids["Acme"]  # type: ignore[attr-defined]
    with database_engine.connect() as connection:
        operation_at = connection.execute(
            text("SELECT statement_timestamp()")
        ).scalar_one()
        rows = (
            connection.execute(
                text(
                    "SELECT * FROM memory_v1.graph_neighborhood("
                    ":deployment_id, :anchor_id, NULL, NULL, :operation_at, "
                    # a clock budget no loaded runner reaches on this corpus
                    ":operation_at, 100, 2000, 1000, 10000)"
                ),
                {
                    "deployment_id": _DEPLOYMENT_ID,
                    "anchor_id": anchor_id,
                    "operation_at": operation_at,
                },
            )
            .mappings()
            .all()
        )
    status = next(row for row in rows if row["row_kind"] == "status")
    data = [row for row in rows if row["row_kind"] == "data"]
    assert data
    assert status["effective_depth"] == 2
    assert status["truncated"] is False, status["truncation_reason"]
    assert status["truncation_reason"] is None
    assert all(row["truncated"] == status["truncated"] for row in data)
    assert all(row["truncation_reason"] == status["truncation_reason"] for row in data)


def test_dense_hub_refuses_one_hop_over_budget_and_helper_returns_whole_prefix(
    graph: GraphQueries, database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One-hop returns zero data after guard refusal; helper keeps a whole-path prefix."""
    anchor_id = graph.ids["Acme"]  # type: ignore[attr-defined]
    with database_engine.connect() as connection:
        operation_at = connection.execute(
            text("SELECT statement_timestamp()")
        ).scalar_one()
        parameters = {
            "deployment_id": _DEPLOYMENT_ID,
            "anchor_id": anchor_id,
            "max_depth": 1,
            "predicates": None,
            "valid_at": operation_at,
            "believed_at": operation_at,
            "max_results": 500,
            "expansion_budget": 1,
            "frontier_budget": 1000,
            # the expansion budget must be what stops it, never the clock
            "time_budget_ms": 10000,
            "after": None,
        }
        guard = (
            connection.execute(text(HISTORY_NEIGHBORHOOD_GUARD), parameters)
            .mappings()
            .one()
        )
        assert guard["admitted"] is False
        helper_statement = text(
            "SELECT * FROM memory_v1.graph_neighborhood("
            ":deployment_id, :anchor_id, :max_depth, :predicates, "
            ":valid_at, :believed_at, :max_results, :expansion_budget, "
            ":frontier_budget, :time_budget_ms)"
        )
        helper = connection.execute(helper_statement, parameters).mappings().all()
        repeated_helper = (
            connection.execute(helper_statement, parameters).mappings().all()
        )
    monkeypatch.setattr(graph_queries_module, "DEFAULT_EXPANSION_BUDGET", 1)
    refused = graph.neighborhood(entity_id=anchor_id, hops=1)
    assert refused.nodes == ()
    assert refused.negative is None
    assert refused.truncation is not None
    assert refused.truncation.truncated is True
    assert refused.truncation.reason == "expansion_budget"
    assert [row for row in helper if row["row_kind"] == "data"]
    assert _path_rows(helper) == _path_rows(repeated_helper)
    assert guard["truncated"] is True
    assert guard["truncation_reason"] == "expansion_budget"
    assert guard["examined_edges"] <= parameters["expansion_budget"]
    helper_status = next(row for row in helper if row["row_kind"] == "status")
    assert helper_status["truncated"] is True
    assert helper_status["truncation_reason"] == "expansion_budget"
    assert helper_status["examined_edges"] <= parameters["expansion_budget"]
    helper_data = [row for row in helper if row["row_kind"] == "data"]
    assert all(row["truncated"] is True for row in helper_data)
    assert all(row["truncation_reason"] == "expansion_budget" for row in helper_data)


def test_shallow_guard_plan_is_endpoint_anchored(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """The guard stays tenant-indexed through survivor-resolved endpoints."""
    parameters = {
        "deployment_id": _DEPLOYMENT_ID,
        "anchor_id": graph.ids["Acme"],  # type: ignore[attr-defined]
        "max_depth": 2,
        "predicates": None,
        "valid_at": _JAN_2027,
        "believed_at": _JAN_2027,
        "expansion_budget": 2000,
        "frontier_budget": 1000,
    }
    with database_engine.connect() as connection:
        # Current statistics, as the other plan tests here take them: the
        # shared suite database's autovacuum timing must not pick the plan.
        for table in ("relations", "relation_evidence", "entities", "documents"):
            connection.exec_driver_sql(f"ANALYZE {table}")
        connection.exec_driver_sql("SET LOCAL enable_seqscan = off")
        plan = connection.execute(
            text(
                "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + HISTORY_NEIGHBORHOOD_GUARD
            ),
            parameters,
        ).scalar_one()

    plan_text = str(plan)
    assert "ix_relations_block_subj" in plan_text, plan_text
    assert "ix_relations_block_obj" in plan_text, plan_text
    assert not (
        "'Node Type': 'Seq Scan'" in plan_text
        and "'Relation Name': 'relations'" in plan_text
    )


def test_one_hop_plan_gates_only_anchored_edges(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """The evidence gate runs once, above the fenced edge scan.

    Pushed into the edge view, the planner may evaluate it on every relation
    of the deployment before the anchor filter applies.
    """
    parameters = {
        "deployment_id": _DEPLOYMENT_ID,
        "anchor_id": graph.ids["Acme"],  # type: ignore[attr-defined]
        "predicates": None,
        "valid_at": _JAN_2027,
        "believed_at": _JAN_2027,
    }
    with database_engine.connect() as connection:
        connection.exec_driver_sql("SET LOCAL enable_seqscan = off")
        plan = connection.execute(
            text("EXPLAIN (FORMAT JSON) " + HISTORY_NEIGHBORHOOD_ONE_HOP), parameters
        ).scalar_one()

    root = plan[0]["Plan"]
    plan_text = str(plan)
    assert root["Node Type"] == "Subquery Scan"
    assert "relation_evidence_in_scope" in root["Filter"]
    assert plan_text.count("relation_evidence_in_scope") == 1


def test_entity_vertex_plan_does_not_scan_an_unrelated_deployment(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """Materialized survivor/provenance inputs stay inside the requested tenant."""
    del graph
    with database_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO entities (
                  entity_id, deployment_id, canonical_name, normalized_name
                )
                SELECT md5('unrelated-entity-' || ordinal::text)::uuid,
                       :deployment_id,
                       'Unrelated Entity ' || ordinal::text,
                       'unrelated entity ' || ordinal::text
                FROM generate_series(1, 10000) AS ordinal
                """
            ),
            {"deployment_id": _OTHER_DEPLOYMENT_ID},
        )
        connection.execute(
            text(
                """
                INSERT INTO documents (
                  doc_id, deployment_id, source_kind, source_ref,
                  document_entity_id, title
                )
                SELECT md5('unrelated-document-' || ordinal::text)::uuid,
                       :deployment_id,
                       'upload',
                       'unrelated-document-' || ordinal::text,
                       md5('unrelated-entity-' || ordinal::text)::uuid,
                       'Unrelated Document ' || ordinal::text
                FROM generate_series(1, 10000) AS ordinal
                """
            ),
            {"deployment_id": _OTHER_DEPLOYMENT_ID},
        )
        connection.exec_driver_sql("ANALYZE entities")
        connection.exec_driver_sql("ANALYZE documents")
    with database_engine.connect() as connection:
        connection.exec_driver_sql("SET LOCAL enable_seqscan = off")
        plan = connection.execute(
            text(
                """
                EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
                SELECT entity_id
                FROM rememberstack_graph_internal.entities_live
                WHERE deployment_id = :deployment_id
                """
            ),
            {"deployment_id": _DEPLOYMENT_ID},
        ).scalar_one()

    plan_text = str(plan)
    assert "deployments_pkey" in plan_text
    # D181: the survivor map is the deployment's stored rows, read by index.
    assert "'Relation Name': 'entity_survivors'" in plan_text
    authority_prefixes = (
        "entity_survivors",
        "entities",
        "merge_events",
        "resolution_decisions",
        "mentions",
        "chunks",
        "document_versions",
        "documents",
    )
    authority_nodes = [
        node
        for node in _walk_plan_nodes(plan[0]["Plan"])
        if any(
            str(node.get("Relation Name", "")) == relation
            or str(node.get("Relation Name", "")).startswith(f"{relation}_p")
            or str(node.get("Relation Name", "")).startswith(f"{relation}_default")
            for relation in authority_prefixes
        )
    ]
    assert authority_nodes
    assert all(node.get("Node Type") != "Seq Scan" for node in authority_nodes), (
        plan_text
    )
    examined_rows = [
        (
            float(node.get("Actual Rows", 0))
            + float(node.get("Rows Removed by Filter", 0))
        )
        * float(node.get("Actual Loops", 0))
        for node in authority_nodes
    ]
    assert max(examined_rows) < 100, plan_text


def test_bounded_graph_read_transaction_does_not_starve_authority_write(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """A concurrent authority update commits while a graph snapshot stays open."""
    identifier = graph.ids["Alice"]  # type: ignore[attr-defined]

    def write_authority() -> int:
        with database_engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL statement_timeout = '2s'")
            return connection.execute(
                text(
                    "UPDATE entities SET profile_summary = profile_summary "
                    "WHERE deployment_id = :deployment_id AND entity_id = :entity_id"
                ),
                {"deployment_id": _DEPLOYMENT_ID, "entity_id": identifier},
            ).rowcount

    with graph._transaction() as graph_connection:  # noqa: SLF001
        assert graph_connection.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM memory_v1.entities_current "
                "WHERE deployment_id = :deployment_id AND entity_id = :entity_id)"
            ),
            {"deployment_id": _DEPLOYMENT_ID, "entity_id": identifier},
        ).scalar_one()
        with ThreadPoolExecutor(max_workers=1) as executor:
            assert executor.submit(write_authority).result(timeout=3) == 1


def test_recursive_shortest_tier_path_hydrates_stored_direction(
    graph: GraphQueries,
) -> None:
    """Deep helper returns a shortest tier while keeping factual edge direction."""
    ids = graph.ids  # type: ignore[attr-defined]
    connected = graph.path(
        from_entity_id=ids["Alice"], to_entity_id=ids["ESB Migration"]
    )
    assert connected.negative is None
    assert [node.name for node in connected.paths[0].nodes] == [
        "Alice",
        "Beacon",
        "ESB Migration",
    ]
    reverse = graph.path(
        from_entity_id=ids["Acme"], to_entity_id=ids["Alice"], max_hops=1
    )
    edge = reverse.paths[0].edges[0]
    assert edge.subject_id == ids["Alice"] and edge.object_id == ids["Acme"]


def test_predicates_and_paired_bitemporal_clocks_apply_during_expansion(
    graph: GraphQueries,
) -> None:
    """The traversal filters eligible edges before reachability is decided."""
    ids = graph.ids  # type: ignore[attr-defined]
    filtered = graph.neighborhood(
        entity_id=ids["ESB Migration"], hops=2, predicates=("works_on", "part_of")
    )
    assert {"Beacon", "Alice", "Carol"} <= _names(filtered)
    assert "Vector Databases" not in _names(filtered)
    historical = graph.neighborhood(
        entity_id=ids["Acme"],
        hops=1,
        valid_at=datetime(2024, 3, 1, tzinfo=UTC),
        believed_at=_JAN_2027,
    )
    current = graph.neighborhood(
        entity_id=ids["Acme"], hops=1, valid_at=_JAN_2026, believed_at=_JAN_2027
    )
    assert "Carol" in _names(historical) and "Carol" not in _names(current)
    assert historical.temporal_scope.believed_at == _JAN_2027
    with pytest.raises(ValueError, match="both clocks"):
        graph.neighborhood(entity_id=ids["Acme"], valid_at=_JAN_2026)


def test_recursive_citation_path_is_directed(graph: GraphQueries) -> None:
    """Document traversal follows stored citation direction over live rows."""
    docs = graph.docs  # type: ignore[attr-defined]
    chain = graph.citation_path(
        from_doc_id=docs["Report"], to_doc_id=docs["Original Spec"]
    )
    assert chain.negative is None and chain.paths[0].length == 2
    reverse = graph.citation_path(
        from_doc_id=docs["Original Spec"], to_doc_id=docs["Report"]
    )
    assert (
        reverse.negative is not None
        and reverse.negative.kind is NegativeKind.KNOWN_EMPTY
    )


def test_citation_edges_carry_reference_binding_and_label(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """Each citation edge returns its reference's binding and source label.

    The pinned reference and the floating one with a caller label both
    round-trip, through the path's edges and the envelope's distinct edges,
    without changing the stored direction or the reference's identity.
    """
    docs = graph.docs  # type: ignore[attr-defined]
    chain = graph.citation_path(
        from_doc_id=docs["Report"], to_doc_id=docs["Original Spec"]
    )
    assert chain.negative is None and len(chain.paths) == 1
    pinned, floating = chain.paths[0].edges
    assert (pinned.subject_id, pinned.object_id) == (docs["Report"], docs["Follow-up"])
    assert pinned.bindings == ("pinned",) and pinned.source_labels == ()
    assert (floating.subject_id, floating.object_id) == (
        docs["Follow-up"],
        docs["Original Spec"],
    )
    assert floating.bindings == ("floating",)
    assert floating.source_labels == ("wording-unresolved",)
    assert chain.edges == chain.paths[0].edges
    with database_engine.connect() as connection:
        stored = {
            row.crossref_id: (row.binding, row.source_label)
            for row in connection.execute(
                text(
                    "SELECT crossref_id, binding::text AS binding, source_label"
                    " FROM document_crossrefs WHERE deployment_id = :deployment_id"
                ),
                {"deployment_id": _DEPLOYMENT_ID},
            )
        }
    assert stored[pinned.relation_id] == ("pinned", None)
    assert stored[floating.relation_id] == ("floating", "wording-unresolved")
    wire = ClientEnvelope.model_validate_json(chain.model_dump_json())
    assert [
        (edge.relation_id, edge.bindings, edge.source_labels)
        for edge in wire.paths[0].edges
    ] == [
        (pinned.relation_id, ("pinned",), ()),
        (floating.relation_id, ("floating",), ("wording-unresolved",)),
    ]


def _live_references(
    *, connection: Connection, from_doc_id: UUID, to_doc_id: UUID
) -> list[UUID]:
    """The public per-reference rows between two documents, in id order."""
    return list(
        connection.execute(
            text(
                "SELECT crossref_id FROM memory_v1.document_crossrefs_live"
                " WHERE deployment_id = :deployment_id"
                " AND from_doc_id = :from_doc_id AND to_doc_id = :to_doc_id"
                " ORDER BY crossref_id"
            ),
            {
                "deployment_id": _DEPLOYMENT_ID,
                "from_doc_id": from_doc_id,
                "to_doc_id": to_doc_id,
            },
        ).scalars()
    )


def test_parallel_references_merge_into_one_edge_with_every_qualifier(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """Three references from one document to another are one edge, not three paths.

    The edge is the smallest contributing reference and carries the binding and
    label of every reference it merges, so neither the pinned citation nor the
    flagged ones is hidden behind the others.
    """
    docs = graph.docs  # type: ignore[attr-defined]
    with database_engine.begin() as connection:
        version_id, generation_id = connection.execute(
            text(
                "SELECT x.from_version_id, x.generation_id"
                " FROM document_crossrefs AS x"
                " WHERE x.deployment_id = :deployment_id"
                " AND x.from_doc_id = :from_doc_id"
            ),
            {"deployment_id": _DEPLOYMENT_ID, "from_doc_id": docs["Report"]},
        ).one()
        for label in ("wording-unresolved", "cz:static"):
            _add_reference(
                connection=connection,
                generation_id=generation_id,
                from_doc_id=docs["Report"],
                version_id=version_id,
                to_doc_id=docs["Follow-up"],
                label=label,
            )
        references = _live_references(
            connection=connection,
            from_doc_id=docs["Report"],
            to_doc_id=docs["Follow-up"],
        )
    assert len(references) == 3

    chain = graph.citation_path(
        from_doc_id=docs["Report"], to_doc_id=docs["Original Spec"]
    )

    assert chain.negative is None and len(chain.paths) == 1
    merged, onward = chain.paths[0].edges
    assert merged.relation_id == references[0]
    assert merged.bindings == ("floating", "pinned")
    assert merged.source_labels == ("cz:static", "wording-unresolved")
    assert onward.bindings == ("floating",)
    assert onward.source_labels == ("wording-unresolved",)
    assert chain.edges == chain.paths[0].edges


def test_reference_made_only_by_a_superseded_version_is_not_traversed(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """A citation the current wording no longer makes is not a citation path.

    The superseded version's reference stays readable as version history in
    ``document_crossrefs_live``; traversal reads only the versions in force now.
    """
    docs = graph.docs  # type: ignore[attr-defined]
    with database_engine.begin() as connection:
        _served_version(connection=connection, doc_id=docs["Report"], version_no=2)
    with database_engine.connect() as connection:
        history = _live_references(
            connection=connection,
            from_doc_id=docs["Report"],
            to_doc_id=docs["Follow-up"],
        )
    assert len(history) == 1

    gone = graph.citation_path(
        from_doc_id=docs["Report"], to_doc_id=docs["Original Spec"]
    )
    assert gone.negative is not None
    assert gone.negative.kind is NegativeKind.KNOWN_EMPTY
    still = graph.citation_path(
        from_doc_id=docs["Follow-up"], to_doc_id=docs["Original Spec"]
    )
    assert still.negative is None and still.paths[0].length == 1


_UNRELATED_CITERS = 500


def _add_unrelated_citers(*, connection: Connection, target: UUID) -> None:
    """Give the deployment many other served lineages that all cite ``target``."""
    lineage = " FROM generate_series(1, :citers) AS ordinal"
    parameters = {
        "deployment_id": _DEPLOYMENT_ID,
        "citers": _UNRELATED_CITERS,
        "target": target,
    }
    for statement in (
        "INSERT INTO documents (doc_id, deployment_id, source_kind, source_ref,"
        " title) SELECT md5('citer-doc-' || ordinal)::uuid, :deployment_id,"
        " 'upload', 'citer-' || ordinal, 'Citer ' || ordinal" + lineage,
        "INSERT INTO content_objects (deployment_id, content_hash, mime, raw_uri)"
        " SELECT :deployment_id, 'citer-' || ordinal, 'text/plain', 'raw'" + lineage,
        "INSERT INTO document_versions (version_id, deployment_id, doc_id,"
        " content_hash, version_no, status) SELECT"
        " md5('citer-version-' || ordinal)::uuid, :deployment_id,"
        " md5('citer-doc-' || ordinal)::uuid, 'citer-' || ordinal, 1, 'ready'"
        + lineage,
        "INSERT INTO document_representations (representation_id, deployment_id,"
        " version_id, route, status) SELECT"
        " md5('citer-representation-' || ordinal)::uuid, :deployment_id,"
        " md5('citer-version-' || ordinal)::uuid, 'passthrough', 'ready'" + lineage,
        "UPDATE document_versions AS v SET current_representation_id ="
        " md5('citer-representation-' || ordinal)::uuid"
        " FROM generate_series(1, :citers) AS ordinal"
        " WHERE v.version_id = md5('citer-version-' || ordinal)::uuid",
        "UPDATE documents AS d SET current_version_id ="
        " md5('citer-version-' || ordinal)::uuid"
        " FROM generate_series(1, :citers) AS ordinal"
        " WHERE d.doc_id = md5('citer-doc-' || ordinal)::uuid",
        "INSERT INTO document_reference_generations (generation_id,"
        " deployment_id, doc_id, version_id, origin, input_hash, request_seq,"
        " artifact_uri, status) SELECT md5('citer-generation-' || ordinal)::uuid,"
        " :deployment_id, md5('citer-doc-' || ordinal)::uuid,"
        " md5('citer-version-' || ordinal)::uuid, 'supplied', 'h', 1,"
        " 'refs.ndjson', 'active'" + lineage,
        "INSERT INTO document_crossrefs (crossref_id, deployment_id, from_doc_id,"
        " from_version_id, generation_id, to_doc_id, kind, origin, resolved)"
        " SELECT md5('citer-reference-' || ordinal)::uuid, :deployment_id,"
        " md5('citer-doc-' || ordinal)::uuid,"
        " md5('citer-version-' || ordinal)::uuid,"
        " md5('citer-generation-' || ordinal)::uuid, :target, 'cites',"
        " 'supplied', true" + lineage,
    ):
        connection.execute(text(statement), parameters)


def test_citation_edge_hydration_reads_only_the_returned_groups(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """Hydrating one edge reads that edge's references, not the deployment's.

    Many other lineages cite the same target, the worst case for a probe on
    the target. The projection lookup must still be bounded by the edge's own
    source, target and kind, under the graph role and its executor settings.
    """
    docs = graph.docs  # type: ignore[attr-defined]
    with database_engine.begin() as connection:
        _add_unrelated_citers(connection=connection, target=docs["Original Spec"])
        for table in (
            "documents",
            "document_versions",
            "document_version_scope",
            "document_reference_generations",
            "document_crossrefs",
        ):
            connection.exec_driver_sql(f"ANALYZE {table}")
    parameters = {
        "deployment_id": _DEPLOYMENT_ID,
        "from_doc_id": docs["Follow-up"],
        "to_doc_id": docs["Original Spec"],
        "max_depth": 6,
        "max_paths": 10,
        "expansion_budget": 2000,
        "frontier_budget": 1000,
        "time_budget_ms": 1000,
    }
    with graph._transaction() as connection:  # noqa: SLF001
        plan = connection.execute(
            text(
                "EXPLAIN (ANALYZE, FORMAT JSON) " + graph_queries_module._CITATION_PATHS  # noqa: SLF001
            ),
            parameters,
        ).scalar_one()
    reference_nodes = [
        node
        for node in _walk_plan_nodes(plan[0]["Plan"])
        if node.get("Relation Name") == "document_crossrefs"
    ]
    assert reference_nodes, plan
    read = sum(
        (
            int(node["Actual Rows"])
            + int(node.get("Rows Removed by Filter", 0))
            + int(node.get("Rows Removed by Index Recheck", 0))
        )
        * int(node["Actual Loops"])
        for node in reference_nodes
    )
    assert read <= 10, [
        {key: node.get(key) for key in ("Index Name", "Index Cond", "Actual Loops")}
        for node in reference_nodes
    ]

    answer = graph.citation_path(
        from_doc_id=docs["Follow-up"], to_doc_id=docs["Original Spec"]
    )
    assert answer.negative is None and len(answer.paths) == 1
    assert answer.paths[0].edges[0].source_labels == ("wording-unresolved",)


def test_citation_traversal_and_its_edges_are_one_statement(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """Traversal and edge hydration read the projection at one instant.

    The projection is "the versions in force at statement_timestamp()", which
    a repeatable-read snapshot does not freeze; a second statement could cross
    an effective-period boundary. So exactly one statement reads it, and the
    answer reports that statement's instant.
    """
    docs = graph.docs  # type: ignore[attr-defined]
    statements: list[str] = []

    def record(*arguments: object) -> None:
        statements.append(str(arguments[2]))

    event.listen(database_engine, "before_cursor_execute", record)
    try:
        answer = graph.citation_path(
            from_doc_id=docs["Report"], to_doc_id=docs["Original Spec"]
        )
    finally:
        event.remove(database_engine, "before_cursor_execute", record)

    readers = [
        statement
        for statement in statements
        if "crossrefs_live" in statement or "graph_citation_path" in statement
    ]
    assert len(readers) == 1
    assert "rememberstack_graph_internal.crossrefs_live" in readers[0]
    assert "memory_v1.graph_citation_path" in readers[0]
    assert answer.negative is None and answer.paths[0].length == 2
    assert answer.temporal_scope.evaluated_at == answer.freshness.pg_live_ts


def test_typed_absence_boundaries_and_hard_depth_limits(graph: GraphQueries) -> None:
    """Unknown, known-empty, foreign cursor, and invalid bounds stay distinct."""
    ids = graph.ids  # type: ignore[attr-defined]
    unknown = graph.neighborhood(entity_id=uuid4())
    assert (
        unknown.negative is not None
        and unknown.negative.kind is NegativeKind.UNKNOWN_ENTITY
    )
    empty = graph.neighborhood(
        entity_id=ids["Vector Databases"], hops=1, predicates=("works_for",)
    )
    assert (
        empty.negative is not None and empty.negative.kind is NegativeKind.KNOWN_EMPTY
    )
    foreign = graph.neighborhood(entity_id=ids["Acme"], cursor="snapshot-v1:1")
    assert (
        foreign.negative is not None and foreign.negative.kind is NegativeKind.BOUNDARY
    )
    with pytest.raises(ValueError, match="between 1 and 4"):
        graph.neighborhood(entity_id=ids["Acme"], hops=5)
    with pytest.raises(ValueError, match="between 1 and 6"):
        graph.path(
            from_entity_id=ids["Alice"], to_entity_id=ids["ESB Migration"], max_hops=7
        )


def test_graph_facade_never_crosses_deployments(
    graph: GraphQueries, database_engine: Engine
) -> None:
    """An existing entity owned by another deployment is unknown here."""
    foreign_id = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                " normalized_name) VALUES"
                " (:entity_id, :deployment_id, 'Foreign', 'foreign')"
            ),
            {"entity_id": foreign_id, "deployment_id": _OTHER_DEPLOYMENT_ID},
        )
    result = graph.neighborhood(entity_id=foreign_id)
    assert (
        result.negative is not None
        and result.negative.kind is NegativeKind.UNKNOWN_ENTITY
    )
