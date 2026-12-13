"""Database-free proofs for the query-space canonicalizer and its artifacts.

These run everywhere, including where no PostgreSQL is configured, because a
manifest hash that only reproduces on one machine is not a contract. That is
the point of the source-derived manifest: the hash below is recomputed here
from the repository alone — the authored DDL parsed by PostgreSQL's own parser
plus the declared contract — with no server involved. The database-backed half
of §9.1, that the *deployed* schema equals what this manifest publishes, lives
in `test_query_space_batch_a.py`.
"""

import json

import pytest

from rememberstack.spine import CANONICAL_OPERATIONS
from rememberstack.spine.migrations.versions.p9_80_0101_drop_deployment_id import (
    D182_VIEW_DDL,
)
from rememberstack.spine.migrations.versions.p9_84_0105_fact_claim_counts import (
    FACT_CLAIM_COUNTS_DDL,
)
from rememberstack.spine.query_space import AUTHORED_AUTHORIZATION_HELPERS
from rememberstack.spine.query_space import AUTHORED_VIEWS
from rememberstack.spine.query_space import build_manifest
from rememberstack.spine.query_space import build_matrix
from rememberstack.spine.query_space import canonical_json
from rememberstack.spine.query_space import declared_views
from rememberstack.spine.query_space import DELETION_TARGETS
from rememberstack.spine.query_space import EXECUTED_TARGETS
from rememberstack.spine.query_space import GOLDEN_VECTORS_PATH
from rememberstack.spine.query_space import load_manifest
from rememberstack.spine.query_space import load_matrix
from rememberstack.spine.query_space import MANIFEST_PATH
from rememberstack.spine.query_space import MATRIX_SURFACES
from rememberstack.spine.query_space import render_manifest
from rememberstack.spine.query_space import render_matrix
from rememberstack.spine.query_space import serialize_definition
from rememberstack.spine.query_space import SERIALIZER_VERSION
from rememberstack.spine.query_space import surface_manifest_hash
from rememberstack.spine.query_space import VIEW_CONTRACTS
from rememberstack.spine.query_space.canonical import CanonicalizationError
from rememberstack.spine.query_space.deletion_matrix import MATRIX_PATH
from rememberstack.spine.query_space.source_definitions import _statements
from rememberstack.spine.query_space.source_definitions import _view_name
from rememberstack.surfaces.operation_surface import operation_descriptors
from rememberstack.surfaces.query_sandbox.grammar import validate_sql


def _golden() -> dict[str, object]:
    """Read the checked-in serializer golden vectors."""
    loaded = json.loads(GOLDEN_VECTORS_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_canonical_json_matches_the_canonicalization_scheme_expectations() -> None:
    """Member order, escaping, and separators follow the canonicalization scheme."""
    assert canonical_json({"b": 1, "a": 2}) == '{"a":2,"b":1}'
    assert canonical_json({"ä": 1, "a": 2, "Z": 3}) == '{"Z":3,"a":2,"ä":1}'
    assert canonical_json([1, "two", True, False, None]) == '[1,"two",true,false,null]'
    assert canonical_json('quote" back\\ tab\t bell\x07') == (
        '"quote\\" back\\\\ tab\\t bell\\u0007"'
    )
    assert canonical_json({}) == "{}"
    assert canonical_json([]) == "[]"


def test_canonical_json_sorts_member_names_by_utf16_code_unit() -> None:
    """A supplementary-plane name sorts by code unit, not by code point.

    U+FFFD sorts after U+10000 in UTF-16 code-unit order (the latter is encoded
    as a surrogate pair beginning with U+D800) and before it in code-point
    order, so this is exactly where a naive `sort_keys=True` would disagree.
    """
    assert canonical_json({"\U00010000": 1, "�": 2}) == '{"\U00010000":1,"�":2}'


def test_canonical_json_refuses_values_outside_the_admitted_subset() -> None:
    """A float or a non-string member name fails rather than being approximated."""
    with pytest.raises(CanonicalizationError):
        canonical_json(1.5)  # pyright: ignore[reportArgumentType]
    with pytest.raises(CanonicalizationError):
        canonical_json({1: "a"})  # pyright: ignore[reportArgumentType]


def test_surface_manifest_hash_is_stable_and_order_independent() -> None:
    """Two spellings of the same member document hash identically."""
    first = surface_manifest_hash({"a": {"x": 1, "y": [1, 2]}, "b": "text"})
    second = surface_manifest_hash({"b": "text", "a": {"y": [1, 2], "x": 1}})
    assert first == second
    assert len(first) == 64 and first == first.lower()
    assert surface_manifest_hash({"a": {"x": 2}, "b": "text"}) != first


def test_ast_serializer_reproduces_every_checked_in_golden_vector() -> None:
    """The pinned serializer still produces byte-identical output.

    This is also the tripwire for a parser upgrade: `pglast` embeds
    PostgreSQL's own grammar, so a new major could shape a node differently and
    silently move every hash. It would fail here first.
    """
    golden = _golden()
    assert golden["serializer"] == SERIALIZER_VERSION
    vectors = golden["vectors"]
    assert isinstance(vectors, list) and vectors
    for vector in vectors:
        assert isinstance(vector, dict)
        produced = serialize_definition(authored_definition=str(vector["definition"]))
        assert produced == vector["ast"], vector["name"]


def test_ast_serializer_ignores_formatting_and_notices_semantics() -> None:
    """Layout and comments cannot move the hash; a semantic change must."""
    golden = _golden()
    equivalences = golden["equivalences"]
    distinctions = golden["distinctions"]
    assert isinstance(equivalences, list) and isinstance(distinctions, list)
    for case in equivalences:
        assert isinstance(case, dict)
        assert serialize_definition(
            authored_definition=str(case["left"])
        ) == serialize_definition(authored_definition=str(case["right"])), case["name"]
    for case in distinctions:
        assert isinstance(case, dict)
        assert serialize_definition(
            authored_definition=str(case["left"])
        ) != serialize_definition(authored_definition=str(case["right"])), case["name"]


def test_the_manifest_hash_recomputes_from_source_without_a_database() -> None:
    """The published hash is reproducible from the repository alone.

    No connection, no server version, no deparser: the authored DDL and the
    declared contract are the only inputs, which is what makes the hash
    independent of the PostgreSQL minor version a deployment happens to run.
    """
    manifest = load_manifest()
    generated = build_manifest()
    assert generated["hash_members"] == manifest["hash_members"]
    assert generated["surface_manifest_hash"] == manifest["surface_manifest_hash"]
    assert MANIFEST_PATH.read_text(encoding="utf-8") == render_manifest(generated)

    members = manifest["hash_members"]
    assert isinstance(members, dict)
    assert sorted(members) == [
        "core_operation_descriptors",
        "function_signatures",
        "limits",
        "views_schema",
    ]
    assert manifest["surface_manifest_hash"] == surface_manifest_hash(members)


def test_two_independent_builds_of_the_manifest_agree_byte_for_byte() -> None:
    """The hash is a property of the source, not of when it was generated."""
    first = build_manifest()
    second = build_manifest()
    assert first["surface_manifest_hash"] == second["surface_manifest_hash"]
    assert render_manifest(first) == render_manifest(second)


def test_checked_in_manifest_binds_the_later_members_structurally() -> None:
    """The published members carry their complete bound shape."""
    manifest = load_manifest()
    members = manifest["hash_members"]
    assert isinstance(members, dict)
    signatures = members["function_signatures"]
    assert isinstance(signatures, dict)
    assert signatures["contract"] == "memory_v1.functions/1"
    published = signatures["functions"]
    assert isinstance(published, list)
    # Every function the bridge resolves publishes its arity, its filter
    # vocabulary, and the columns it answers with, so a caller can read the
    # contract without executing anything.
    assert {entry["name"] for entry in published} == {  # type: ignore[index]
        "canonical_bounds",
        "effective_intervals",
        "fact_in_scope_support",
        "facts_as_of",
        "fetch_chunk_bodies",
        "graph_citation_path",
        "graph_neighborhood",
        "graph_path",
        "lexical_chunks",
        "lexical_claims",
        "semantic_chunks",
        "semantic_claims",
        "semantic_entities",
        "semantic_facts",
        "versions_in_scope",
    }
    for entry in published:
        assert isinstance(entry, dict)
        assert entry["arguments_min"] >= 1
        assert entry["columns"]
    graph_functions = {
        entry["name"]: entry
        for entry in published
        if str(entry["name"]).startswith("graph_")
    }
    assert set(graph_functions) == {
        "graph_citation_path",
        "graph_neighborhood",
        "graph_path",
    }
    assert all(entry["comment"] for entry in graph_functions.values())
    assert all(entry["example"] for entry in graph_functions.values())
    assert all(entry["channel"] == "postgresql" for entry in graph_functions.values())
    assert all(validate_sql(entry["example"]) for entry in graph_functions.values())
    # the D140 time-scope functions publish their contract and a valid example
    time_scope = {
        entry["name"]: entry
        for entry in published
        if entry.get("channel") == "time_scope"  # type: ignore[union-attr]
    }
    assert set(time_scope) == {
        "effective_intervals",
        "fact_in_scope_support",
        "versions_in_scope",
    }
    assert all(entry["comment"] for entry in time_scope.values())
    assert all(validate_sql(entry["example"]) for entry in time_scope.values())
    core = members["core_operation_descriptors"]
    assert isinstance(core, dict)
    assert core["contract"] == "memory_v1.core_operations/1"
    operations = core["operations"]
    assert isinstance(operations, list)
    assert [operation["name"] for operation in operations] == [  # type: ignore[index]
        "claims_and_sources_context",
        "combined_context",
        "facts_context",
        "resolve_entity",
    ]
    public = {
        descriptor.name: descriptor
        for descriptor in operation_descriptors(operations=CANONICAL_OPERATIONS)
    }
    for operation in operations:
        assert isinstance(operation, dict)
        descriptor = public[str(operation["name"])]
        assert operation["description"] == descriptor.description
        assert operation["input_schema"] == descriptor.input_schema
        assert operation["grain"] == descriptor.output_grain
        assert operation["intent"] == descriptor.answer_intent
        assert operation["version"] == descriptor.version
    question = next(
        operation
        for operation in operations
        if isinstance(operation, dict)
        and operation["name"] == "claims_and_sources_context"
    )
    assert question["version"] == 6  # D159 documents.include_archived
    schema = question["input_schema"]
    assert isinstance(schema, dict)
    properties = schema["properties"]
    assert isinstance(properties, dict)
    assert "time" in properties  # D140 §3.1
    assert "include_facts" not in properties
    assert "include_entities" not in properties
    assert properties["entity_ids"]["minItems"] == 1  # type: ignore[index]
    assert properties["entity_ids"]["maxItems"] == 20  # type: ignore[index]
    limits = members["limits"]
    assert isinstance(limits, dict)
    assert sorted(limits) == ["contract", "resource_limits", "sql_grammar"]
    grammar = limits["sql_grammar"]
    assert isinstance(grammar, dict)
    assert grammar["public_functions"] == [
        "canonical_bounds",
        "effective_intervals",
        "facts_as_of",
        "fetch_chunk_bodies",
        "graph_citation_path",
        "graph_neighborhood",
        "graph_path",
        "lexical_chunks",
        "lexical_claims",
        "semantic_chunks",
        "semantic_claims",
        "semantic_entities",
        "semantic_facts",
        "versions_in_scope",
    ]
    assert grammar["srf_categories"]["graph_neighborhood"] == "graph"
    assert grammar["srf_categories"]["versions_in_scope"] == "time_scope"
    assert "fact_in_scope_support" in grammar["functions"]


def test_manifest_definitions_are_parse_trees_and_never_sql_text() -> None:
    """A definition reaches the hash only as PostgreSQL's own parse tree."""
    manifest = load_manifest()
    views_schema = manifest["hash_members"]["views_schema"]
    assert isinstance(views_schema, dict)
    assert views_schema["definition_ast_serializer"] == SERIALIZER_VERSION
    helpers = views_schema["authorization_helpers"]
    assert isinstance(helpers, list)
    assert [helper["qualified_name"] for helper in helpers] == [
        helper.qualified_name for helper in AUTHORED_AUTHORIZATION_HELPERS.values()
    ]
    for helper in helpers:
        assert isinstance(helper, dict)
        assert helper["definition_ast"]["@"] == "ViewStmt"
    views = views_schema["views"]
    assert isinstance(views, list)
    for view in views:
        assert isinstance(view, dict)
        definition = view["definition_ast"]
        assert isinstance(definition, dict), view["name"]
        # a parse tree, tagged with the node types PostgreSQL's grammar builds
        assert definition["@"] == "ViewStmt"
        rendered = canonical_json(definition)
        assert " SELECT " not in rendered and " FROM " not in rendered
        # positions into the input text are not semantics and are stripped
        assert '"location"' not in rendered


def test_every_published_column_is_authored_declared_and_documented() -> None:
    """The DDL, the declared contract, and the manifest describe one column set."""
    views = declared_views()
    assert {view.name for view in views} == {
        contract.name for contract in VIEW_CONTRACTS
    }
    for view in views:
        authored = AUTHORED_VIEWS[view.name]
        assert [column.name for column in view.columns] == list(authored.column_names)
        for column in view.columns:
            assert column.type
            assert column.comment.endswith(".")
        assert view.comment.endswith(".")


def test_manifest_covers_exactly_the_declared_relations() -> None:
    """The checked-in manifest and the declared contract enumerate one set."""
    manifest = load_manifest()
    views_schema = manifest["hash_members"]["views_schema"]
    assert isinstance(views_schema, dict)
    views = views_schema["views"]
    assert isinstance(views, list)
    names = [str(view["name"]) for view in views if isinstance(view, dict)]
    assert names == sorted(names)
    assert set(names) == {contract.name for contract in VIEW_CONTRACTS}
    assert len(names) == len(VIEW_CONTRACTS)


def test_deletion_matrix_artifact_matches_its_generator() -> None:
    """The checked-in coverage artifact is the generated enumeration, verbatim."""
    generated = build_matrix()
    assert load_matrix() == generated
    assert MATRIX_PATH.read_text(encoding="utf-8") == render_matrix(generated)
    assert generated["cell_count"] == len(DELETION_TARGETS) * len(MATRIX_SURFACES)
    cells = generated["cells"]
    assert isinstance(cells, list)
    coordinates = {
        (str(cell["target_id"]), str(cell["surface"]))
        for cell in cells
        if isinstance(cell, dict)
    }
    assert len(coordinates) == len(cells)


def test_every_matrix_cell_states_a_status_and_a_reason() -> None:
    """No cell is silent: each carries its status, its basis, and one line of why."""
    matrix = build_matrix()
    cells = matrix["cells"]
    assert isinstance(cells, list)
    seen = {"applicable": 0, "not_applicable": 0, "deferred": 0}
    for cell in cells:
        assert isinstance(cell, dict)
        status = str(cell["status"])
        seen[status] += 1
        expectation = str(cell["expectation"])
        assert expectation.endswith(".") and len(expectation) > 60
        if status == "not_applicable":
            assert cell["basis"] in {
                "no_identifier_of_this_class",
                "not_caller_reachable",
            }
        else:
            assert cell["basis"] is None
    assert seen == matrix["status_counts"]
    assert seen["applicable"] > 0 and seen["deferred"] > 0


def test_the_matrix_covers_every_surface_and_names_its_deferrals() -> None:
    """Every public relation and the private helper appear, and so does the rest."""
    matrix = build_matrix()
    surfaces = matrix["surfaces"]
    assert isinstance(surfaces, list)
    names = {str(surface["name"]) for surface in surfaces if isinstance(surface, dict)}
    # Every authorization helper is a surface: the mention, fact, and citation
    # helpers compile deletion rules, while the two survivor views are private
    # merge machinery.
    assert names == {f"memory_v1.{contract.name}" for contract in VIEW_CONTRACTS} | {
        "public.v_graph_survivor",
        "public.v_memory_entity_survivor",
        "public.v_memory_evidence_lineage_live",
        "public.v_memory_fact_claim_live",
        "public.v_memory_fact_visible",
        "public.v_memory_fact_source_qualified",
        "public.v_memory_claim_carried_periodised",
        "public.v_memory_claim_history_by_id",
        "public.v_memory_mention_current_content",
        "public.v_memory_page_citation_visible",
    }
    private = [
        surface
        for surface in surfaces
        if isinstance(surface, dict) and not surface["caller_reachable"]
    ]
    # All ten helpers are unreachable to a caller; eight of them additionally
    # compile a deletion rule, so their cells execute rather than resting on
    # non-reachability alone.
    assert len(private) == 10
    assert sum(1 for surface in private if surface["compiles_deletion"]) == 8

    deferred = [target for target in DELETION_TARGETS if target.deferred]
    assert {target.target_id for target in deferred} == {"p1_candidate", "corpus_body"}
    assert len(EXECUTED_TARGETS) + len(deferred) == len(DELETION_TARGETS)
    for target in deferred:
        assert target.executed_in in {"C", "D"}


def _d182_view(name: str) -> str:
    """The `CREATE VIEW` statement D182, the latest migration to rewrite it, applies."""
    (statement,) = (
        statement
        for statement in _statements(sql=D182_VIEW_DDL)
        if _view_name(statement=statement) == name
    )
    return statement


def test_latest_entity_view_definition_is_part_of_the_surface_identity() -> None:
    """A migration's actual view definition must match the published fingerprint."""
    assert AUTHORED_VIEWS["entities_current"].definition_ast == serialize_definition(
        authored_definition=_d182_view("memory_v1.entities_current")
    )


def test_stored_survivor_definition_is_part_of_the_surface_identity() -> None:
    """Publish the D181 survivor helper that reads the stored mapping."""
    assert AUTHORED_AUTHORIZATION_HELPERS[
        "v_memory_entity_survivor"
    ].definition_ast == serialize_definition(
        authored_definition=_d182_view("v_memory_entity_survivor")
    )


def test_latest_mention_survivor_definition_is_part_of_the_surface_identity() -> None:
    """Publish the private mention helper applied by the latest migration."""
    assert AUTHORED_AUTHORIZATION_HELPERS[
        "v_memory_mention_current_content"
    ].definition_ast == serialize_definition(
        authored_definition=_d182_view("v_memory_mention_current_content")
    )


def test_latest_fact_view_definition_is_part_of_the_surface_identity() -> None:
    """Publish the exact fact view definition applied by the latest migration."""
    (latest,) = (
        statement
        for statement in _statements(sql=FACT_CLAIM_COUNTS_DDL)
        if _view_name(statement=statement) == "memory_v1.facts_visible_history"
    )
    assert AUTHORED_VIEWS[
        "facts_visible_history"
    ].definition_ast == serialize_definition(authored_definition=latest)
    assert AUTHORED_VIEWS["facts_visible_history"].column_names[-2:] == (
        "claim_count_current",
        "last_linked_at_current",
    )
