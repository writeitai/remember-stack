#!/usr/bin/env python3
"""Record every Python memory facade method for executable TypeScript conformance.

Fixtures contain only synthetic identifiers and keys. --check executes the
current Python source and compares committed observations without editing them.
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime
import inspect
import json
from pathlib import Path
import tempfile
from typing import Any
from uuid import UUID

from cloud_client_cases import cloud_account_cases
import httpx
from pydantic import BaseModel
from pydantic import SecretStr
from pydantic import TypeAdapter

from remember import models
from remember.client import AccountApi
from remember.client import Client
from remember.connection import clear_host_cache
from remember.connection import Connection
from remember.connection import resolve_project
from remember.errors import AgentPermissionDisabled
from remember.errors import IdentityRefused
from remember.errors import LayerUnavailable
from remember.errors import MemoryApiError
from remember.errors import RateLimited
from remember.issuer import clear_metadata_cache
from remember.issuer import fetch_issuer_metadata
from remember.issuer import signed_key_claims
from remember.mcp_tools import layer_unavailable
from remember.mcp_tools import map_error
from remember.mcp_tools import McpMemorySettings
from remember.mcp_tools import memory_tools
from remember.mcp_tools import ToolArgumentError
from remember.mcp_tools import validate_arguments
from remember.query_sandbox.errors import SandboxRejection
from remember.query_sandbox.result import QueryResult
from remember.query_sandbox.result import ResultLimits

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "packages/typescript-client/tests/fixtures/python-methods.json"
ID = "10000000-0000-0000-0000-000000000001"
OTHER_ID = "10000000-0000-0000-0000-000000000002"
STAMP = "2026-10-02T12:00:00+00:00"
OFFSET_STAMP = "2026-10-02T14:00:00+02:00"
REQUIRE = {"pipeline": True, "p1": True, "live_graph": True, "p3": False}
OBJECT_STORE_OUTAGE_DETAIL = {
    "code": "object_store_unavailable",
    "message": "object store temporarily unavailable",
    "retryable": True,
}


def scenarios() -> list[dict[str, Any]]:
    """Cover each method's defaults and supplied optional arguments explicitly."""
    pairs = [
        ("list_operations", {}, {}),
        (
            "run_operation",
            {"name": "facts_context"},
            {
                "name": "facts_context",
                "arguments": {"query": "fixture", "entity_ids": [ID]},
                "layers": ["sources", "facts"],
            },
        ),
        (
            "query_sql",
            {"sql": "SELECT 1"},
            {
                "sql": "SELECT $1",
                "parameters": [1, "text", None],
                "max_rows": 0,
                "layers": ["sources", "claims"],
            },
        ),
        (
            "open_query",
            {"sql": "SELECT 1"},
            {"sql": "SELECT $1", "parameters": [1], "max_rows": 7},
        ),
        (
            "explain_sql",
            {"sql": "SELECT 1"},
            {"sql": "SELECT $1", "parameters": [1], "layers": ["sources"]},
        ),
        ("explain_query", {"sql": "SELECT 1"}, {"sql": "SELECT $1", "parameters": [1]}),
        (
            "facts_context",
            {"query": "fixture"},
            {
                "query": "fixture",
                "time": {"mode": "current"},
                "hops": 3,
                "predicate": "works_at",
                "entity_ids": [ID],
                "k": 60,
                "candidate_k": 240,
                "documents": {"tags": {"all": ["project:fixture"]}},
            },
        ),
        (
            "combined_context",
            {"query": "fixture"},
            {
                "query": "fixture",
                "time": {"mode": "current"},
                "k": 50,
                "candidate_k": 200,
                "layers": ["sources", "claims", "facts"],
                "documents": {
                    "family": ["email"],
                    "tags": {"any": ["project:a", "project:b"], "none": ["ci"]},
                },
            },
        ),
        (
            "claims_and_sources_context",
            {"query": "fixture"},
            {
                "query": "other",
                "time": {"mode": "history"},
                "k": 100,
                "candidate_k": 400,
                "layers": ["sources"],
                "documents": {"doc_ids": [ID], "tags": {"none": ["kind:draft"]}},
            },
        ),
        ("resolve_entity", {"name": "fixture"}, {"name": "other"}),
        ("describe_query_space", {}, {"pattern": "memory_*", "include_examples": True}),
        ("search_query_space", {"query": "fixture"}, {"query": "fixture", "k": 25}),
        ("list_saved_queries", {}, {"namespace": "examples", "status": "active"}),
        (
            "describe_saved_query",
            {"namespace": "examples", "name": "safe"},
            {"namespace": "examples", "name": "safe", "version": 2},
        ),
        (
            "run_saved_query",
            {"namespace": "examples", "name": "safe"},
            {
                "namespace": "examples",
                "name": "safe",
                "version": 2,
                "parameters": [1],
                "max_rows": 9,
                "layers": ["claims"],
            },
        ),
        (
            "resolve",
            {"name": "fixture"},
            {"name": "fixture", "context_entity_ids": [ID, OTHER_ID]},
        ),
        (
            "lookup_relations",
            {},
            {
                "subject_entity_id": ID,
                "predicate": "works_at",
                "object_entity_id": OTHER_ID,
                "valid_at": "2026-10-02T12:00:00+02:00",
                "limit": 3,
            },
        ),
        ("transcript_relation", {"relation_id": ID}, {"relation_id": OTHER_ID}),
        (
            "lookup_observations",
            {"entity_id": ID},
            {"entity_id": ID, "property_query": "salary", "k": 3},
        ),
        (
            "search_claims",
            {"query": "fixture"},
            {
                "query": "fixture",
                "k": 3,
                "channel": "bm25",
                "documents": {"language": "en", "authors": ["alice"]},
                "time": {"mode": "at", "at": STAMP},
            },
        ),
        (
            "search_chunks",
            {"query": "fixture"},
            {
                "query": "fixture",
                "k": 3,
                "channel": "bm25",
                "documents": {"family": ["email"], "doc_ids": [ID]},
                "time": {"mode": "history"},
            },
        ),
        ("adjacent_chunks", {"chunk_id": ID}, {"chunk_id": ID, "window": 2}),
        ("hydrate_relation", {"relation_id": ID}, {"relation_id": OTHER_ID}),
        (
            "graph_neighborhood",
            {"entity_id": ID},
            {
                "entity_id": ID,
                "hops": 3,
                "predicates": ["works_at"],
                "valid_at": "2026-10-02T12:00:00+02:00",
                "believed_at": "2026-10-02T12:00:00+02:00",
                "limit": 7,
                "cursor": "fixture-cursor",
                "include_paths": True,
            },
        ),
        (
            "graph_path",
            {"from_entity_id": ID, "to_entity_id": OTHER_ID},
            {
                "from_entity_id": ID,
                "to_entity_id": OTHER_ID,
                "max_hops": 3,
                "predicates": ["works_at"],
                "valid_at": "2026-10-02T12:00:00+02:00",
                "believed_at": "2026-10-02T12:00:00+02:00",
            },
        ),
        (
            "graph_citation_path",
            {"from_doc_id": ID, "to_doc_id": OTHER_ID},
            {"from_doc_id": ID, "to_doc_id": OTHER_ID, "max_hops": 3},
        ),
        ("deployment_build_info", {}, {}),
        ("processing_layers", {}, {}),
        ("ingest_processing_levels", {}, {}),
        (
            "pipeline_readiness",
            {"version_ids": [ID], "require": REQUIRE},
            {"version_ids": [ID, OTHER_ID], "require": {**REQUIRE, "p3": True}},
        ),
        (
            "wait_for_readiness",
            {"version_ids": [ID]},
            {
                "version_ids": [ID],
                "timeout": 1.0,
                "poll_interval": 0.01,
                "require_p3": True,
            },
        ),
        (
            "ingest",
            {"content": {"base64": "bm90ZQ=="}, "filename": "fixture.md"},
            {
                "content": {"base64": "bm90ZQ=="},
                "filename": "fixture.md",
                "mime": "text/plain",
                "title": "fixture title",
                "source_kind": "agent",
                "source_ref": "stable/ref",
                "source_modified_at": "2026-11-20T14:03:11+01:00",
                "versioning_mode": "living",
                "source_version_ref": "etag-2",
                "source_path": "/upstream/fixture.md",
                "allow_forgotten": True,
                "processing": "sources",
            },
        ),
        (
            "list_documents",
            {},
            {
                "limit": 7,
                "cursor": "fixture-cursor",
                "status": "failed",
                "processing": "sources",
                "include_archived": True,
            },
        ),
        (
            "search_documents",
            {},
            {
                "query": "fixture",
                "filters": {
                    "authors": ["alice"],
                    "modified_from": OFFSET_STAMP,
                    "include_archived": True,
                },
                "versions": "all",
                "time": {"mode": "at", "at": OFFSET_STAMP},
                "k": 3,
            },
        ),
        (
            "search_documents_request",
            {"request": {}},
            {
                "request": {
                    "filters": {"language": "en", "authors": ["alice"]},
                    "cursor": "next",
                    "versions": "all",
                    "limit": 3,
                }
            },
        ),
        (
            "section_history",
            {"doc_id": ID, "section_key": "part/4:per-diem"},
            {
                "doc_id": ID,
                "section_key": "part/4:per-diem",
                "time": {
                    "mode": "overlap",
                    "from": "2026-10-02T12:00:00+02:00",
                    "to": STAMP,
                },
                "limit": 3,
                "cursor": "next",
            },
        ),
        (
            "section_history_request",
            {"request": {"doc_id": ID, "section_key": "part/4:per-diem"}},
            {
                "request": {
                    "doc_id": ID,
                    "section_key": "part/4:per-diem",
                    "time": {"mode": "at", "at": STAMP},
                    "limit": 3,
                    "cursor": "next",
                }
            },
        ),
        (
            "set_references",
            {"doc_id": ID, "version_id": OTHER_ID, "references": []},
            {
                "doc_id": ID,
                "version_id": OTHER_ID,
                "references": [
                    {
                        "kind": "amends",
                        "target": {"source_kind": "policy", "source_ref": "expenses"},
                        "change_date_known": True,
                        "change_effective_from": "2026-10-02T05:00:00.123456-07:00",
                        "context": "café",
                    },
                    {
                        "kind": "refers_to",
                        "target": {
                            "source_kind": "policy",
                            "source_ref": "expenses",
                            "version_key": "edition-2",
                            "section_key": "part/4",
                        },
                        "binding": "pinned",
                        "from_section_key": "part/4",
                    },
                ],
            },
        ),
        (
            "reference_generations",
            {"doc_id": ID, "version_id": OTHER_ID},
            {"doc_id": OTHER_ID, "version_id": ID},
        ),
        (
            "document_references",
            {"doc_id": ID},
            {
                "chunk_id": OTHER_ID,
                "direction": "incoming",
                "kinds": ["amends", "refers_to"],
                "time": {"mode": "at", "at": "2026-10-02T12:00:00+02:00"},
                "limit": 3,
                "cursor": "next",
            },
        ),
        (
            "document_references_request",
            {"request": {"doc_id": ID}},
            {
                "request": {
                    "doc_id": ID,
                    "section_key": "part/4",
                    "direction": "outgoing",
                    "kinds": ["cites"],
                    "time": {"mode": "overlap", "from": STAMP, "to": STAMP},
                    "limit": 3,
                    "cursor": "next",
                }
            },
        ),
        (
            "set_effective_periods",
            {"doc_id": ID, "version_id": OTHER_ID, "periods": []},
            {
                "doc_id": ID,
                "version_id": OTHER_ID,
                "periods": [
                    {
                        "effective_from": "2026-01-01T05:30:00+05:30",
                        "effective_until": OFFSET_STAMP,
                    },
                    {"effective_from": "2026-11-01T00:00:00Z"},
                ],
            },
        ),
        ("clear_effective_time", {"doc_id": ID}, {"doc_id": OTHER_ID}),
        ("archive_document", {"doc_id": ID}, {"doc_id": OTHER_ID}),
        ("unarchive_document", {"doc_id": ID}, {"doc_id": OTHER_ID}),
        ("forget_document", {"doc_id": ID}, {"doc_id": OTHER_ID}),
        ("list_forgets", {}, {}),
        ("get_forget", {"forget_id": ID}, {"forget_id": OTHER_ID}),
        ("list_identity_merges", {}, {"limit": 7, "cursor": "fixture-cursor"}),
        ("unmerge_identity", {"merge_id": ID}, {"merge_id": OTHER_ID}),
        (
            "decide_identity_pair",
            {"entity_a": ID, "entity_b": OTHER_ID, "decision": "merge"},
            {"entity_a": OTHER_ID, "entity_b": ID, "decision": "keep_apart"},
        ),
        ("list_tags", {}, {"query": "Fixture"}),
        (
            "create_tag",
            {"name": "project:fixture", "description": ""},
            {"name": "cafe\u0301:menu", "description": "Fixture tag."},
        ),
        (
            "update_tag",
            {"tag": ID, "description": "Renamed."},
            {"tag": "Project:Fixture", "name": "project:renamed", "description": ""},
        ),
        ("delete_tag", {"tag": ID.replace("-", "").upper()}, {"tag": "\u03bf\u03c3"}),
        (
            "update_document_tags",
            {"doc_id": ID},
            {"doc_id": OTHER_ID, "add": ["project:fixture", ID], "remove": ["old"]},
        ),
        ("connectors", {}, {}),
        (
            "add_connector",
            {"connector": {"kind": "custom", "name": "fixture"}},
            {
                "connector": {
                    "kind": "custom",
                    "name": "fixture",
                    "configuration": {"directory": "/sources"},
                    "credential_ref": "operator-secret-reference",
                }
            },
        ),
        ("pause_connector", {"connector_id": ID}, {"connector_id": OTHER_ID}),
        ("connector_status", {"connector_id": ID}, {"connector_id": OTHER_ID}),
    ]
    result = [
        {"method": name, "variant": variant, "options": options}
        for name, omitted, supplied in pairs
        for variant, options in [("defaults", omitted), ("supplied", supplied)]
    ]
    query_args = {
        "query_sql": {"sql": "SELECT 1"},
        "explain_sql": {"sql": "SELECT 1"},
        "describe_query_space": {},
        "search_query_space": {"query": "fixture"},
        "list_saved_queries": {},
        "describe_saved_query": {"namespace": "examples", "name": "safe"},
        "run_saved_query": {"namespace": "examples", "name": "safe"},
    }
    result.extend(
        {
            "method": "call_open_query",
            "variant": name,
            "options": {"name": name, "arguments": arguments},
        }
        for name, arguments in query_args.items()
    )
    result.extend(
        {
            "method": "call_open_query",
            "variant": name + "-layers",
            "options": {
                "name": name,
                "arguments": query_args[name],
                "layers": ["sources", "facts"],
            },
        }
        for name in (
            "query_sql",
            "explain_sql",
            "describe_query_space",
            "run_saved_query",
        )
    )
    result.extend(
        [
            {
                "method": name,
                "variant": "time-only",
                "options": {"query": "fixture", "time": {"mode": "at", "at": STAMP}},
            }
            for name in ("search_claims", "search_chunks")
        ]
    )
    result.extend(
        [
            {
                "method": name,
                "variant": "documents-only",
                "options": {"query": "fixture", "documents": {"language": "en"}},
            }
            for name in ("search_claims", "search_chunks")
        ]
    )
    result.extend(
        [
            {
                "method": "section_history",
                "variant": "time-" + scope["mode"] + str(index),
                "options": {"doc_id": ID, "section_key": "part/4", "time": scope},
            }
            for index, scope in enumerate(
                [
                    {"mode": "current"},
                    {"mode": "history"},
                    {"mode": "at", "at": "2026-01-01T00:00:00.000001Z"},
                    {
                        "mode": "overlap",
                        "from": "2026-01-01T00:00:00Z",
                        "to": "2026-01-01T00:00:00+00:00",
                    },
                ]
            )
        ]
    )
    result.append(
        {
            "method": "ingest",
            "variant": "declared-effective-version",
            "options": {
                "content": {"base64": "bm90ZQ=="},
                "filename": "fixture.md",
                "source_kind": "policy",
                "source_ref": "expenses",
                "version_key": "edition-2",
                "effective_from": "2026-01-01T05:30:00.123456+05:30",
                "effective_until": "2026-10-02T05:00:00.123456-07:00",
            },
        }
    )
    result.extend(
        [
            {
                "method": "search_documents",
                "variant": "tag-filter",
                "options": {
                    "filters": {
                        "tags": {"all": ["project:fixture"], "none": ["kind:draft"]}
                    }
                },
            },
            {
                "method": "update_document_tags",
                "variant": "set-clears",
                "options": {"doc_id": ID, "set": []},
            },
            {
                "method": "update_document_tags",
                "variant": "set-replaces",
                "options": {"doc_id": ID, "set": ["project:fixture"]},
            },
            {
                "method": "ingest",
                "variant": "tags",
                "options": {
                    "content": {"base64": "bm90ZQ=="},
                    "filename": "fixture.md",
                    "tags": ["project:fixture", ID],
                },
            },
            {
                "method": "ingest_file",
                "variant": "tags",
                "options": {"file_path": "$FILE", "tags": ["project:fixture"]},
            },
        ]
    )
    result.extend(
        [
            {
                "method": "section_history_request",
                "variant": "compact-uuid",
                "options": {
                    "request": {
                        "doc_id": ID.replace("-", "").upper(),
                        "section_key": "part/4",
                    }
                },
            },
            {
                "method": "document_references_request",
                "variant": "compact-uuid",
                "options": {"request": {"doc_id": ID.replace("-", "").upper()}},
            },
        ]
    )
    result.extend(
        [
            {
                "method": "ingest",
                "variant": "file-mime-before-display-name",
                "options": {"source": "$FILE", "filename": "display.png"},
            },
            {
                "method": "ingest_file",
                "variant": "file-mime-before-display-name",
                "options": {"file_path": "$FILE", "filename": "display.png"},
            },
        ]
    )
    result.extend(
        [
            {
                "method": method,
                "variant": "scope-" + scope["mode"],
                "options": (
                    {"time": scope}
                    if method == "search_documents"
                    else {"request": {"time": scope}}
                ),
            }
            for method in ("search_documents", "search_documents_request")
            for scope in (
                {"mode": "current"},
                {"mode": "history"},
                {"mode": "at", "at": STAMP},
                {"mode": "overlap", "from": STAMP, "to": STAMP},
            )
        ]
    )
    inventory = json.loads(
        (ROOT / "plan/designs/typescript_client_parity.json").read_text()
    )
    wanted = set(inventory["classes"]["MemoryClient"]) - {"__init__", "close"}
    observed = {case["method"] for case in result}
    assert wanted <= observed, f"missing Python method scenarios: {wanted - observed}"
    assert observed - wanted == {"ingest_file"}
    for case in result:
        case["typescriptMethod"] = camel(value=case["method"])
        case["typescriptOptions"] = {
            camel(value=key): value for key, value in case["options"].items()
        }
        for seconds, milliseconds in [
            ("timeout", "timeoutMs"),
            ("poll_interval", "pollIntervalMs"),
        ]:
            if seconds in case["options"]:
                del case["typescriptOptions"][camel(value=seconds)]
                case["typescriptOptions"][milliseconds] = (
                    case["options"][seconds] * 1000
                )
    return result


def camel(*, value: str) -> str:
    """Translate only top-level method/options names; nested wire keys stay snake_case."""
    head, *tail = value.split("_")
    return head + "".join(part.title() for part in tail)


def responses() -> dict[str, Any]:
    """Build source-validated complete responses, including recursive default values."""
    now = datetime.fromisoformat(STAMP)
    evidence = models.Envelope(
        grain=models.Grain.EVIDENCE,
        temporal_scope=models.CurrentTemporalScope(evaluated_at=now, believed_at=now),
        freshness=models.Freshness(pg_live_ts=now),
    )
    fact = evidence.model_copy(update={"grain": models.Grain.FACT})
    validity = models.Validity(
        valid_from=now, valid_until=None, ingested_at=now, invalidated_at=None
    )

    def facts_read(*, marks: bool) -> models.Envelope:
        """A fact read whose D156 filter disclosures are absent, or False/0."""
        mark: dict[str, Any] = {"in_documents_filter": False} if marks else {}
        return fact.model_copy(
            update={
                "facts": (
                    models.FactResult(
                        fact_id=UUID(ID),
                        kind="relation",
                        label="fixture holds",
                        evidence_count=1,
                        validity=validity,
                        contradiction_group=UUID(OTHER_ID),
                        contradiction=models.Contradiction(
                            group_id=UUID(OTHER_ID),
                            co_members=(
                                models.CoMember(
                                    fact_id=UUID(OTHER_ID),
                                    label="fixture differs",
                                    evidence_count=1,
                                    validity=validity,
                                    **mark,
                                ),
                            ),
                            returned=1,
                            total=1,
                        ),
                    ),
                ),
                "fact_evidence": (
                    models.FactEvidence(
                        fact_kind="relation",
                        fact_id=UUID(ID),
                        claim_id=UUID(OTHER_ID),
                        stance="contradicts",
                        **mark,
                    ),
                ),
                "evidence_totals": (
                    models.EvidenceTotal(
                        fact_kind="relation",
                        fact_id=UUID(ID),
                        stance="contradicts",
                        returned=1,
                        total=1,
                        **({"in_documents_filter_total": 0} if marks else {}),
                    ),
                ),
            }
        )

    generation = models.ReferenceGeneration(
        generation_id=UUID(ID),
        doc_id=UUID(ID),
        version_id=UUID(OTHER_ID),
        origin="supplied",
        status="pending",
        input_hash="fixture",
        item_count=2,
        created_at=now,
    )
    forget = models.Forget(
        forget_id=UUID(OTHER_ID),
        doc_id=UUID(ID),
        status="waiting_for_redaction",
        requested_at=now,
        blocking_k_paths=("pages/fixture.md",),
    )
    tag = models.Tag(
        tag_id=UUID(ID),
        name="project:fixture",
        description="Fixture tag.",
        created_at=now,
        updated_at=now,
    )
    identity_merge = models.IdentityMerge(
        merge_id=UUID(ID),
        survivor_id=UUID(ID),
        survivor_name="Dana Example",
        absorbed_id=UUID(OTHER_ID),
        absorbed_name="D. Example",
        decided_by="auto",
        decided_at=now,
        p_same=0.97,
        guard=models.IdentityMergeGuard(
            kind="hub", survivor_value=40, absorbed_value=3, cap=25, bar=0.99
        ),
        reversal=models.IdentityMergeReversal(
            reversal_id=UUID(OTHER_ID), reversed_at=now
        ),
    )
    return {
        "identity_merges": models.IdentityMergePage(
            merges=(identity_merge,), next_cursor="fixture-cursor"
        ).model_dump(mode="json"),
        "identity_unmerge": models.IdentityUnmerge(
            reversal_id=UUID(OTHER_ID), already_reversed=False, snapshot_erased=False
        ).model_dump(mode="json"),
        "identity_decision": models.IdentityPairDecision(
            decision="merge", roots=(UUID(ID),), merge_id=UUID(OTHER_ID)
        ).model_dump(mode="json"),
        "section_history": models.SectionHistoryPage(
            doc_id=UUID(ID),
            section_key="part/4:per-diem",
            periodised=True,
            rows=(
                models.SectionHistoryRow(
                    version_id=UUID(OTHER_ID),
                    version_no=2,
                    status="absent",
                    effective=(models.EffectiveInterval(from_=now),),
                ),
            ),
            evaluated_at=now,
            believed_at=now,
        ).model_dump(mode="json"),
        "references_set": models.ReferencesSet(
            doc_id=UUID(ID),
            version_id=UUID(OTHER_ID),
            outcome="created",
            generation=generation,
        ).model_dump(mode="json"),
        "reference_generations": models.ReferenceGenerations(
            doc_id=UUID(ID), version_id=UUID(OTHER_ID), generations=(generation,)
        ).model_dump(mode="json"),
        "document_references": models.DocumentReferencesPage(
            rows=(), evaluated_at=now, believed_at=now
        ).model_dump(mode="json"),
        "effective_periods": models.EffectivePeriodsSet(
            doc_id=UUID(ID),
            version_id=UUID(OTHER_ID),
            periods=(
                models.DeclaredEffectivePeriod(
                    period_id=UUID(ID),
                    effective_from=now,
                    effective_until=None,
                    declared_at=now,
                ),
            ),
            declared=1,
            retracted=0,
        ).model_dump(mode="json"),
        "effective_cleared": models.EffectiveTimeCleared(
            doc_id=UUID(ID), retracted=1, cleared_at=now
        ).model_dump(mode="json"),
        "envelope": evidence.model_dump(mode="json"),
        "fact": facts_read(marks=False).model_dump(mode="json"),
        "filtered_fact": facts_read(marks=True).model_dump(mode="json"),
        "bundle": models.ContextBundleV2(
            claims_and_sources=evidence, facts=fact
        ).model_dump(mode="json"),
        "query": QueryResult(
            request_id=UUID(ID),
            deployment_id=UUID(ID),
            surface_manifest_hash="fixture",
            query_hash="fixture",
            limits=ResultLimits(
                row_cap=10,
                byte_cap=1000,
                statement_timeout_ms=100,
                analytical_tier=False,
            ),
            execution_started_at=now,
            elapsed_ms=0,
        ).model_dump(mode="json"),
        "readiness": models.PipelineReadinessReport(
            ready=True, versions=(), capabilities={}
        ).model_dump(mode="json"),
        "ingest": models.IngestedVersion(
            deployment_id=UUID(ID),
            doc_id=UUID(ID),
            version_id=UUID(OTHER_ID),
            content_hash="fixture",
            created=False,
        ).model_dump(mode="json"),
        "document_page": models.DocumentPage(documents=()).model_dump(mode="json"),
        "search_page": models.DocumentSearchPage(documents=(), as_of=now).model_dump(
            mode="json"
        ),
        "archive": models.DocumentArchive(
            doc_id=UUID(ID),
            archived_at=now,
            claims_retired=0,
            relations_closed=0,
            observations_closed=0,
        ).model_dump(mode="json"),
        "unarchive": models.DocumentUnarchive(
            doc_id=UUID(ID), claims_restored=0, facts_reopened=0
        ).model_dump(mode="json"),
        "forget": forget.model_dump(mode="json"),
        "forget_list": models.ForgetList(forgets=(forget,)).model_dump(mode="json"),
        "deployment": models.DeploymentBuildInfo().model_dump(mode="json"),
        "processing_layers": models.ProcessingLayerStates(
            claims="backfilling", facts="disabled"
        ).model_dump(mode="json"),
        "ingest_processing_levels": models.IngestProcessingLevels(
            levels=("files_only", "sources", "full"), default="full"
        ).model_dump(mode="json"),
        "connector": models.ConnectorDescriptor(
            connector_id=UUID(ID), kind="custom", name="fixture", status="active"
        ).model_dump(mode="json"),
        "tag": tag.model_dump(mode="json"),
        "tag_list": models.TagList(tags=(tag,)).model_dump(mode="json"),
        # The engine's exact-name match (GET /tags?name=) answers with the one
        # matching tag. "\u039f\u03a3" is matched by "\u03bf\u03c3" in
        # PostgreSQL but not by a client-side lower(), so the SDKs must not
        # compare names themselves.
        "tag_by_name": models.TagList(
            tags=(
                tag.model_copy(
                    update={"tag_id": UUID(OTHER_ID), "name": "\u039f\u03a3"}
                ),
            )
        ).model_dump(mode="json"),
        "document_tags": models.DocumentTags(
            doc_id=UUID(ID), tags=("project:fixture",)
        ).model_dump(mode="json"),
    }


def select_response(*, request: httpx.Request, fixtures: dict[str, Any]) -> Any:
    """Select a valid response by the actual request, not by the method under test."""
    path = request.url.path
    if path == "/operations":
        return []
    if path == "/operations/combined_context":
        return fixtures["bundle"]
    if path == "/operations/facts_context":
        filtered = "documents" in json.loads(request.content or b"{}")
        return fixtures["filtered_fact" if filtered else "fact"]
    if path.startswith("/query/"):
        if path in {"/query/space/search", "/query/saved"}:
            return []
        if path in {"/query/space", "/query/saved/examples/safe"}:
            return {}
        return fixtures["query"]
    if "/sections/" in path and path.endswith("/history"):
        return fixtures["section_history"]
    if path.endswith("/references") and "/versions/" in path:
        return fixtures[
            "references_set" if request.method == "PUT" else "reference_generations"
        ]
    if path == "/documents/references":
        return fixtures["document_references"]
    if path == "/tags" and request.method == "GET":
        if "name" in request.url.params:
            return fixtures["tag_by_name"]
        return fixtures["tag_list"]
    if path.startswith("/tags"):
        return fixtures["tag"]
    if path.startswith("/documents/") and path.endswith("/tags"):
        return fixtures["document_tags"]
    if path.endswith("/effective-periods"):
        return fixtures[
            "effective_periods" if request.method == "PUT" else "effective_cleared"
        ]
    if path == "/ingest/with-processing":
        return {
            **fixtures["ingest"],
            "processing": request.url.params.get("processing"),
        }
    mapping = {
        "/readiness": "readiness",
        "/ingest": "ingest",
        "/ingest/processing-levels": "ingest_processing_levels",
        "/deployment": "deployment",
        "/processing-layers": "processing_layers",
        "/documents": "document_page",
        "/documents/search": "search_page",
    }
    if path in mapping:
        return fixtures[mapping[path]]
    if path.startswith("/documents/") and path.endswith("/archive"):
        return fixtures["archive"]
    if path.startswith("/documents/") and path.endswith("/unarchive"):
        return fixtures["unarchive"]
    if path.startswith("/documents/") and path.endswith("/forget"):
        return fixtures["forget"]
    if path == "/forgets":
        return fixtures["forget_list"]
    if path.startswith("/forgets/"):
        return fixtures["forget"]
    if path == "/identity/merges":
        return fixtures["identity_merges"]
    if path.startswith("/identity/merges/"):
        return fixtures["identity_unmerge"]
    if path == "/identity/pairs/decision":
        return fixtures["identity_decision"]
    if path == "/connectors" and request.method == "GET":
        return []
    if path.startswith("/connectors"):
        return fixtures["connector"]
    return fixtures["envelope"]


def python_options(
    *, options: dict[str, Any], file_path: Path, method: str | None = None
) -> dict[str, Any]:
    """Construct the same typed model/datetime/bytes inputs used by Python callers."""
    result = dict(options)
    for key in ("source", "file_path"):
        if result.get(key) == "$FILE":
            result[key] = file_path
    if isinstance(result.get("content"), dict):
        result["content"] = base64.b64decode(result["content"]["base64"])
    for key in (
        "valid_at",
        "believed_at",
        "source_modified_at",
        "effective_from",
        "effective_until",
    ):
        if key in result:
            result[key] = datetime.fromisoformat(result[key])
    for key, model in {
        "documents": models.DocumentSearchFilters,
        "filters": models.DocumentSearchFilters,
        "request": {
            "section_history_request": models.SectionHistoryRequest,
            "document_references_request": models.DocumentReferencesRequest,
        }.get(method or "", models.DocumentSearchRequest),
        "require": models.ReadinessRequirements,
        "connector": models.ConnectorCreate,
    }.items():
        if key in result:
            result[key] = model.model_validate(result[key])
    if result.get("time") is not None and method in {
        "search_claims",
        "search_chunks",
        "search_documents",
        "section_history",
        "document_references",
    }:
        result["time"] = TypeAdapter(models.ReadTime).validate_python(result["time"])
    for key, model in {
        "references": models.ReferenceInput,
        "periods": models.EffectivePeriodInput,
    }.items():
        if key in result:
            result[key] = tuple(model.model_validate(item) for item in result[key])
    for key in ("version_ids", "context_entity_ids"):
        if key in result:
            result[key] = tuple(UUID(value) for value in result[key])
    return result


def json_result(*, value: Any) -> Any:
    """Render Python model, tuple and dictionary responses into canonical JSON."""
    if isinstance(value, bytes):
        return {"base64": base64.b64encode(value).decode()}
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, BaseModel):
        result = value.model_dump(mode="json")
        # Python model attributes exist even for serialization-excluded fields.
        # The JS public result is the full typed object, not Pydantic JSON output.
        for name, field in type(value).model_fields.items():
            if field.exclude:
                result[field.alias or name] = json_result(value=getattr(value, name))
        return result
    if isinstance(value, (tuple, list)):
        return [json_result(value=item) for item in value]
    if isinstance(value, dict):
        return {key: json_result(value=item) for key, item in value.items()}
    return value


def record() -> dict[str, Any]:
    """Execute the current Python facade against a recording transport."""
    fixtures = responses()
    cases = scenarios()
    with tempfile.TemporaryDirectory(prefix="remember-ts-parity-") as directory:
        path = Path(directory) / "fixture.md"
        path.write_bytes(b"note")
        for case in cases:
            wire: list[dict[str, Any]] = []
            replies: list[Any] = []

            def answer(
                request: httpx.Request,
                *,
                wire: list[dict[str, Any]] = wire,
                replies: list[Any] = replies,
            ) -> httpx.Response:
                """Record one request and return an independently source-validated response."""
                content_type = request.headers.get("content-type")
                body = request.content
                wire.append(
                    {
                        "method": request.method,
                        "path": request.url.raw_path.decode("ascii").split("?", 1)[0],
                        "query": list(request.url.params.multi_items()),
                        "contentType": content_type,
                        "body": json.loads(body)
                        if content_type == "application/json"
                        else None,
                        "contentBase64": base64.b64encode(body).decode()
                        if content_type is not None
                        and content_type != "application/json"
                        else None,
                    }
                )
                if request.method == "POST" and request.url.path == "/documents/search":
                    # The same request model used by the real HTTP route must accept
                    # the bytes; matching two clients is insufficient on its own.
                    models.DocumentSearchRequest.model_validate_json(body)
                response = select_response(request=request, fixtures=fixtures)
                replies.append(response)
                return httpx.Response(200, json=response)

            with Client(
                client=httpx.Client(
                    transport=httpx.MockTransport(answer),
                    base_url="http://fixture.test",
                )
            ) as client:
                method = getattr(client, case["method"])
                inspect.signature(method).bind(
                    **python_options(
                        options=case["options"], file_path=path, method=case["method"]
                    )
                )
                result = method(
                    **python_options(
                        options=case["options"], file_path=path, method=case["method"]
                    )
                )
            case["wire"] = wire
            case["responses"] = replies
            case["result"] = json_result(value=result)
    return {
        "responses": fixtures,
        "cases": cases,
        "lifecycleDispositions": {
            "MemoryClient.__init__": "constructor/injection tests",
            "MemoryClient.close": "close/disposal tests",
            "Client.from_env": "constructor precedence tests",
            "Client.account": "issuer/account loopback HTTP tests",
            "AccountApi.__init__": "issuer/account loopback HTTP tests",
            "AccountApi.get": "issuer/account loopback HTTP tests",
            "AccountApi.whoami": "issuer/account loopback HTTP tests",
        },
    }


def failure_fixtures() -> list[dict[str, Any]]:
    """Record malformed bodies and exact public error/code/status diagnostics."""
    cases: list[dict[str, Any]] = []
    malformed = [
        ("list_operations", {}, {}),
        ("query_sql", {"sql": "SELECT 1"}, {"contract": "QueryResult/v1", "rows": []}),
        (
            "search_query_space",
            {"query": "fixture"},
            [
                {
                    "kind": "view",
                    "name": "fixture",
                    "score": 1,
                    "purpose": "fixture",
                    "tags": [],
                },
                {"kind": "view"},
            ],
        ),
        ("list_saved_queries", {}, [{"name": "partial"}]),
        ("graph_path", {"from_entity_id": ID, "to_entity_id": OTHER_ID}, {}),
        (
            "pipeline_readiness",
            {"version_ids": [ID], "require": REQUIRE},
            {"ready": True},
        ),
        (
            "ingest",
            {"content": {"base64": "bm90ZQ=="}, "filename": "fixture.md"},
            {"created": False},
        ),
        ("list_documents", {}, {}),
        ("search_documents", {}, {}),
        ("section_history", {"doc_id": ID, "section_key": "part/4"}, {}),
        (
            "section_history_request",
            {"request": {"doc_id": ID, "section_key": "part/4"}},
            {},
        ),
        (
            "set_references",
            {"doc_id": ID, "version_id": OTHER_ID, "references": []},
            {},
        ),
        ("reference_generations", {"doc_id": ID, "version_id": OTHER_ID}, {}),
        ("document_references", {"doc_id": ID}, {}),
        ("document_references_request", {"request": {"doc_id": ID}}, {}),
        (
            "set_effective_periods",
            {"doc_id": ID, "version_id": OTHER_ID, "periods": []},
            {},
        ),
        ("clear_effective_time", {"doc_id": ID}, {}),
        ("archive_document", {"doc_id": ID}, {}),
        ("unarchive_document", {"doc_id": ID}, {}),
        ("forget_document", {"doc_id": ID}, {}),
        ("list_forgets", {}, {}),
        ("get_forget", {"forget_id": ID}, {}),
        ("list_identity_merges", {}, {}),
        ("unmerge_identity", {"merge_id": ID}, {}),
        (
            "decide_identity_pair",
            {"entity_a": ID, "entity_b": OTHER_ID, "decision": "merge"},
            {},
        ),
        ("connectors", {}, [{}]),
        ("list_tags", {}, {}),
        ("create_tag", {"name": "project:fixture", "description": ""}, {}),
        ("delete_tag", {"tag": ID}, {}),
        ("update_document_tags", {"doc_id": ID}, {}),
        ("describe_query_space", {}, []),
        ("processing_layers", {}, {"claims": "enabled", "facts": "paused"}),
    ]
    for method, options, body in malformed:
        cases.append(
            {
                "method": method,
                "options": options,
                "status": 200,
                "body": body,
                "variant": "malformed-response",
            }
        )
    for status, detail in [
        (503, {"code": "pg_unavailable", "message": "offline"}),
        (
            503,
            {
                "code": "pg_unavailable",
                "message": "offline",
                "retryable": True,
                "request_id": "fixture-request",
            },
        ),
        (503, {"code": "pg_unavailable", "message": "offline", "retryable": "yes"}),
        (422, {"code": "pg_unavailable", "message": "wrong-status"}),
        (422, {"code": "unknown", "message": "unknown-code"}),
        (422, {"code": "invalid_parameter", "message": ""}),
        (404, "not found"),
    ]:
        cases.append(
            {
                "method": "query_sql",
                "options": {"sql": "SELECT 1"},
                "status": status,
                "body": {"detail": detail},
                "variant": "error-envelope",
            }
        )
    unavailable = {
        "code": "layer_unavailable",
        "layer": "facts",
        "status": "disabled",
        "message": "this deployment does not process the facts layer",
    }
    for method, options, status, detail in [
        ("run_operation", {"name": "facts_context"}, 409, unavailable),
        ("facts_context", {"query": "fixture"}, 409, unavailable),
        (
            "combined_context",
            {"query": "fixture", "layers": ["facts"]},
            409,
            {**unavailable, "message": ""},
        ),
        (
            "graph_path",
            {"from_entity_id": ID, "to_entity_id": OTHER_ID},
            409,
            {"code": "layer_unavailable", "layer": "facts"},
        ),
        ("query_sql", {"sql": "SELECT 1", "layers": ["facts"]}, 409, unavailable),
    ]:
        cases.append(
            {
                "method": method,
                "options": options,
                "status": status,
                "body": {"detail": detail},
                "variant": "layer-unavailable",
            }
        )
    # D156: unknown tags raise UnknownTag; duplicate names and limits keep their code.
    for method, options, status, detail in [
        (
            "update_document_tags",
            {"doc_id": ID, "add": ["typo", "oops"]},
            422,
            {
                "code": "unknown_tag",
                "message": "unknown tags: typo, oops",
                "tags": ["typo", "oops"],
            },
        ),
        (
            "ingest",
            {
                "content": {"base64": "bm90ZQ=="},
                "filename": "fixture.md",
                "tags": ["typo"],
            },
            422,
            {"code": "unknown_tag", "message": "unknown tags: typo", "tags": ["typo"]},
        ),
        (
            "delete_tag",
            {"tag": ID},
            404,
            {"code": "unknown_tag", "message": "unknown tags: x", "tags": [ID]},
        ),
        (
            "create_tag",
            {"name": "project:fixture", "description": ""},
            409,
            {
                "code": "conflict",
                "message": "a tag named 'project:fixture' is already registered",
            },
        ),
        (
            "update_document_tags",
            {"doc_id": ID, "add": ["project:fixture"]},
            409,
            {
                "code": "tag_limit_exceeded",
                "message": "a document carries at most 64 tags",
            },
        ),
        (
            "update_document_tags",
            {"doc_id": ID, "add": ["project:fixture"]},
            422,
            {"code": "unknown_tag", "message": "no tag list"},
        ),
    ]:
        cases.append(
            {
                "method": method,
                "options": options,
                "status": status,
                "body": {"detail": detail},
                "variant": "tag-refusal",
            }
        )
    # D166: every identity refusal keeps its code; already_merged its merges.
    for method, options, status, detail in [
        (
            "unmerge_identity",
            {"merge_id": ID},
            404,
            {"code": "unknown_merge", "message": f"merge event {ID} does not exist"},
        ),
        (
            "unmerge_identity",
            {"merge_id": ID},
            409,
            {"code": "survivor_unrooted", "message": "survivor does not end in a root"},
        ),
        (
            "decide_identity_pair",
            {"entity_a": ID, "entity_b": OTHER_ID, "decision": "keep_apart"},
            409,
            {
                "code": "already_merged",
                "message": "already merged",
                "merge_ids": [ID, OTHER_ID],
            },
        ),
        (
            "decide_identity_pair",
            {"entity_a": ID, "entity_b": OTHER_ID, "decision": "keep_apart"},
            409,
            {"code": "already_merged", "message": "malformed", "merge_ids": ["x"]},
        ),
        (
            "decide_identity_pair",
            {"entity_a": ID, "entity_b": OTHER_ID, "decision": "keep_apart"},
            409,
            {"code": "already_merged", "message": "malformed", "merge_ids": ID},
        ),
        (
            "decide_identity_pair",
            {"entity_a": ID, "entity_b": OTHER_ID, "decision": "keep_apart"},
            409,
            {"code": "already_merged", "message": "malformed", "merge_ids": None},
        ),
        (
            "decide_identity_pair",
            {"entity_a": ID, "entity_b": ID, "decision": "merge"},
            422,
            {"code": "same_entity", "message": "two different entities needed"},
        ),
    ]:
        cases.append(
            {
                "method": method,
                "options": options,
                "status": status,
                "body": {"detail": detail},
                "variant": "identity-refusal",
            }
        )
    # D159: an ingest a forget record refuses keeps its code.
    for detail in [
        {"code": "document_forgotten", "forget_id": ID, "forgotten_at": STAMP},
        {"code": "forget_not_complete", "forget_id": ID},
    ]:
        cases.append(
            {
                "method": "ingest",
                "options": {
                    "content": {"base64": "bm90ZQ=="},
                    "filename": "fixture.md",
                    "allow_forgotten": detail["code"] == "forget_not_complete",
                },
                "status": 409,
                "body": {"detail": detail},
                "variant": "forget-refusal",
            }
        )
    # D165: validate the reserved code even on success, query, readiness and 429.
    outage = OBJECT_STORE_OUTAGE_DETAIL
    outage_options = {
        "ingest": {"content": {"base64": "bm90ZQ=="}, "filename": "fixture.md"},
        "query_sql": {"sql": "SELECT 1"},
        "pipeline_readiness": {"version_ids": [ID], "require": REQUIRE},
    }
    for method, status, detail in [
        ("ingest", 503, outage),
        ("query_sql", 503, outage),
        ("pipeline_readiness", 503, outage),
        ("pipeline_readiness", 503, {**outage, "request_id": "fixture-request"}),
        ("pipeline_readiness", 503, {**outage, "request_id": 42}),
        ("ingest", 429, outage),
        ("query_sql", 400, outage),
        ("query_sql", 421, outage),
        ("pipeline_readiness", 200, outage),
        ("pipeline_readiness", 429, outage),
        ("pipeline_readiness", 500, outage),
        ("ingest", 503, {**outage, "retryable": False}),
        ("query_sql", 503, {**outage, "retryable": False}),
        ("pipeline_readiness", 503, {**outage, "retryable": False}),
        ("pipeline_readiness", 503, {**outage, "retryable": "true"}),
        ("pipeline_readiness", 503, {**outage, "retryable": 2**53}),
        ("pipeline_readiness", 503, {**outage, "message": ""}),
        ("pipeline_readiness", 503, {"code": outage["code"], "retryable": True}),
        ("pipeline_readiness", 503, {"code": outage["code"], "message": "offline"}),
    ]:
        cases.append(
            {
                "method": method,
                "options": outage_options[method],
                "status": status,
                "body": {"detail": detail},
                "variant": "object-store-unavailable",
            }
        )
    cases.append(
        {
            "method": "pipeline_readiness",
            "options": outage_options["pipeline_readiness"],
            "status": 503,
            "bodyText": (
                json.dumps({"detail": {**outage, "retryable": "$integer"}}).replace(
                    '"$integer"', "9" * 4301
                )
            ),
            "variant": "object-store-unavailable",
        }
    )
    cases.append(
        {
            "method": "list_operations",
            "options": {},
            "status": 429,
            "body": {"detail": {"code": "concurrency_limited", "message": "limited"}},
            "headers": {"retry-after": "7"},
            "variant": "admission",
        }
    )
    for detail in [
        {},
        {"code": "concurrency_limited"},
        {"code": "x", "message": ""},
        {"message": 42},
        {"message": True},
        {"code": "x", "message": []},
    ]:
        cases.append(
            {
                "method": "list_operations",
                "options": {},
                "status": 429,
                "body": {"detail": detail},
                "variant": "admission-message-fallback",
            }
        )
    with tempfile.TemporaryDirectory(prefix="remember-ts-bad-response-") as directory:
        for case in cases:

            def answer(
                request: httpx.Request, *, case: dict[str, Any] = case
            ) -> httpx.Response:
                """Return the selected synthetic malformed response, never perform network I/O."""
                body = (
                    {"content": case["bodyText"]}
                    if "bodyText" in case
                    else {"json": case["body"]}
                )
                return httpx.Response(
                    case["status"], headers=case.get("headers", {}), **body
                )

            with Client(
                client=httpx.Client(
                    transport=httpx.MockTransport(answer),
                    base_url="http://fixture.test",
                )
            ) as client:
                try:
                    getattr(client, case["method"])(
                        **python_options(
                            options=case["options"],
                            file_path=Path(directory) / "fixture.md",
                            method=case["method"],
                        )
                    )
                except MemoryApiError as error:
                    case["error"] = {
                        "class": type(error).__name__,
                        "statusCode": error.status_code,
                        "detail": error.detail,
                        "code": error.code,
                        "retryable": error.retryable,
                        "requestId": error.request_id,
                    }
                    if isinstance(error, RateLimited):
                        case["error"]["retryAfter"] = error.retry_after
                    if isinstance(error, LayerUnavailable):
                        case["error"]["layer"] = error.layer
                    if isinstance(error, IdentityRefused):
                        case["error"]["mergeIds"] = [
                            str(merge_id) for merge_id in error.merge_ids
                        ]
                else:
                    raise AssertionError(
                        f"malformed fixture unexpectedly succeeded: {case}"
                    )
            case["typescriptMethod"] = camel(value=case["method"])
            case["typescriptOptions"] = {
                camel(value=key): value for key, value in case["options"].items()
            }
    return cases


def input_validation_fixtures() -> list[dict[str, Any]]:
    """Record new API validation refusals and prove no HTTP call was made."""
    pairs: list[tuple[str, dict[str, Any]]] = [
        ("section_history", {"doc_id": ID, "section_key": key})
        for key in ("", "bad%key", "bad!key", "ž", "x" * 201)
    ]
    pairs.extend(
        [
            ("section_history", {"doc_id": ID, "section_key": "key", "limit": 0}),
            (
                "section_history",
                {"doc_id": ID, "section_key": "key", "time": {"at": STAMP}},
            ),
            (
                "section_history",
                {
                    "doc_id": ID,
                    "section_key": "key",
                    "time": {"mode": "at", "at": "2026-01-01T00:00:00"},
                },
            ),
            (
                "section_history",
                {
                    "doc_id": ID,
                    "section_key": "key",
                    "time": {
                        "mode": "overlap",
                        "from": "2026-01-01T00:00:00.000002Z",
                        "to": "2026-01-01T00:00:00.000001Z",
                    },
                },
            ),
            ("document_references", {}),
            ("document_references", {"doc_id": ID, "chunk_id": ID}),
            ("document_references", {"chunk_id": ID, "section_key": "key"}),
            ("document_references", {"doc_id": ID, "kinds": []}),
            (
                "document_references_request",
                {"request": {"doc_id": ID, "unknown": True}},
            ),
            (
                "set_references",
                {
                    "doc_id": ID,
                    "version_id": OTHER_ID,
                    "references": [
                        {
                            "kind": "cites",
                            "binding": "pinned",
                            "target": {
                                "source_kind": "policy",
                                "source_ref": "expenses",
                            },
                        }
                    ],
                },
            ),
        ]
    )
    pairs.extend(
        [
            (
                "set_references",
                {
                    "doc_id": ID,
                    "version_id": OTHER_ID,
                    "references": [
                        {
                            "kind": "amends",
                            "target": {
                                "source_kind": "policy",
                                "source_ref": "expenses",
                            },
                            **changes,
                        }
                    ],
                },
            )
            for changes in (
                {},
                {"change_date_known": True},
                {"change_date_known": False, "change_effective_from": STAMP},
                {
                    "change_date_known": True,
                    "change_effective_from": "2026-01-01T00:00:00",
                },
            )
        ]
    )
    pairs.append(
        (
            "set_references",
            {
                "doc_id": ID,
                "version_id": OTHER_ID,
                "references": [
                    {
                        "kind": "cites",
                        "target": {"source_kind": "policy", "source_ref": "expenses"},
                        "context": "\ud800",
                    }
                ],
            },
        )
    )
    pairs.append(
        (
            "set_references",
            {
                "doc_id": ID,
                "version_id": OTHER_ID,
                "references": [
                    {
                        "kind": "cites",
                        "target": {"source_kind": "policy", "source_ref": "expenses"},
                        "change_date_known": False,
                    }
                ],
            },
        )
    )
    pairs.extend(
        [
            (
                "set_effective_periods",
                {"doc_id": ID, "version_id": OTHER_ID, "periods": periods},
            )
            for periods in (
                [{"effective_from": STAMP, "effective_until": STAMP}],
                [{"effective_from": "2026-01-01T00:00:00"}],
                [
                    {
                        "effective_from": "2026-01-01T00:00:00.000002Z",
                        "effective_until": "2026-01-01T00:00:00.000001Z",
                    }
                ],
                [
                    {"effective_from": "2026-01-01T00:00:00Z"},
                    {"effective_from": "2025-12-31T19:00:00-05:00"},
                ],
            )
        ]
    )
    pairs.extend(
        [
            (
                "ingest",
                {"content": {"base64": "bm90ZQ=="}, "filename": "note.md", **options},
            )
            for options in (
                {"version_key": "edition"},
                {
                    "source_kind": "policy",
                    "source_ref": "expenses",
                    "effective_until": STAMP,
                },
                {
                    "source_kind": "policy",
                    "source_ref": "expenses",
                    "effective_from": STAMP,
                    "versioning_mode": "living",
                },
                {
                    "source_kind": "policy",
                    "source_ref": "expenses",
                    "effective_from": "2026-01-01T00:00:00",
                },
                {
                    "source_kind": "policy",
                    "source_ref": "expenses",
                    "effective_from": OFFSET_STAMP,
                    "effective_until": STAMP,
                },
                # D159: a string is not the per-request flag; nothing is sent.
                {"allow_forgotten": "false"},
            )
        ]
    )
    pairs.extend(
        [
            ("create_tag", {"name": "two words", "description": ""}),
            ("create_tag", {"name": "", "description": ""}),
            ("create_tag", {"name": "bell\u0007", "description": ""}),
            ("create_tag", {"name": "x" * 129, "description": ""}),
            ("create_tag", {"name": "ok", "description": "d" * 2001}),
            ("update_tag", {"tag": ID}),
            ("update_tag", {"tag": ID, "name": "two words"}),
            ("update_document_tags", {"doc_id": "../operations", "add": ["a"]}),
            ("update_document_tags", {"doc_id": ID, "set": ["a"], "add": ["b"]}),
            ("update_document_tags", {"doc_id": ID, "add": "project:fixture"}),
            ("search_documents", {"filters": {"tags": {}}}),
            ("search_documents", {"filters": {"tags": {"any": ["a", "A"]}}}),
            ("search_documents", {"filters": {"tags": {"all": "project:a"}}}),
            ("search_documents", {"filters": {"tags": {"all": [123]}}}),
            ("search_documents", {"filters": {"tags": {"none": None}}}),
            ("search_documents", {"filters": {"tags": {"all": [""]}}}),
            ("search_documents", {"filters": {"tags": {"any": ["t" * 129]}}}),
            ("search_documents", {"filters": {"tags": {"none": ["t" * 513]}}}),
            (
                "search_claims",
                {"query": "x", "documents": {"tags": {"all": ["t" * 129]}}},
            ),
            (
                "ingest",
                {
                    "content": {"base64": "bm90ZQ=="},
                    "filename": "note.md",
                    "tags": "project:fixture",
                },
            ),
        ]
    )
    cases = []
    with tempfile.TemporaryDirectory(prefix="remember-ts-refusals-") as directory:
        for method, options in pairs:
            calls: list[httpx.Request] = []

            def answer(
                request: httpx.Request, *, calls: list[httpx.Request] = calls
            ) -> httpx.Response:
                """Detect an invalid argument unexpectedly reaching a backend."""
                calls.append(request)
                return httpx.Response(500)

            with Client(
                client=httpx.Client(
                    base_url="http://fixture.test",
                    transport=httpx.MockTransport(answer),
                )
            ) as client:
                try:
                    getattr(client, method)(
                        **python_options(
                            options=options,
                            file_path=Path(directory) / "note.md",
                            method=method,
                        )
                    )
                except (ValueError, TypeError):
                    assert not calls, f"invalid {method} reached HTTP"
                else:
                    raise AssertionError(f"invalid {method} succeeded")
            cases.append(
                {
                    "method": method,
                    "typescriptMethod": camel(value=method),
                    "typescriptOptions": {
                        camel(value=key): value for key, value in options.items()
                    },
                }
            )
    return cases


def tool_fixtures() -> list[dict[str, Any]]:
    """Run every catalogue validator on shared positive and negative arguments."""
    valid = {
        "ingest": {"text": "fixture", "filename": "fixture.md"},
        "pipeline_readiness": {"version_ids": [ID], "require": REQUIRE},
        "archive_document": {"doc_id": ID},
        "unarchive_document": {"doc_id": ID},
        "forget_document": {"doc_id": ID, "confirm": True},
        "search_documents": {
            "language": "en",
            "authors": ["alice"],
            "include_archived": True,
        },
        "adjacent_chunks": {"chunk_id": ID},
        "section_history": {
            "doc_id": ID,
            "section_key": "part/4",
            "time": {"mode": "history"},
        },
        "document_references": {"doc_id": ID, "time": {"mode": "at", "at": STAMP}},
        "list_tags": {"query": "fixture"},
        "create_tag": {"name": "cafe\u0301:menu", "description": "Fixture."},
        "update_tag": {"tag": "project:fixture", "description": "Renamed."},
        "delete_tag": {"tag": ID},
        "update_document_tags": {"doc_id": ID.upper(), "add": ["a"], "remove": ["b"]},
        "list_identity_merges": {"limit": 7, "cursor": "fixture-cursor"},
        "unmerge_identity": {"merge_id": ID.upper()},
        "decide_identity_pair": {
            "entity_a": ID,
            "entity_b": OTHER_ID,
            "decision": "keep_apart",
        },
        "resolve_entity": {"name": "fixture"},
        "claims_and_sources_context": {"query": "fixture"},
        "facts_context": {"query": "fixture"},
        "combined_context": {"query": "fixture"},
        "query_sql": {"sql": "SELECT 1"},
        "explain_sql": {"sql": "SELECT 1"},
        "describe_query_space": {},
        "search_query_space": {"query": "fixture"},
        "list_saved_queries": {},
        "describe_saved_query": {"namespace": "examples", "name": "safe"},
        "run_saved_query": {"namespace": "examples", "name": "safe"},
    }
    assert set(valid) == {definition.name for definition in memory_tools()}
    cases = []
    for name, arguments in valid.items():
        cases.extend(
            [
                {"name": name, "arguments": arguments, "variant": "valid"},
                {
                    "name": name,
                    "arguments": {**arguments, "unknown": True},
                    "variant": "unknown-key",
                },
            ]
        )
    cases.extend(
        [
            {"name": "ingest", "arguments": arguments, "variant": "invalid-body"}
            for arguments in [
                {"path": "/host/file", "text": "fixture", "filename": "fixture.md"},
                {"text": "fixture", "filename": "fixture.md", "source_kind": "agent"},
                {"content_base64": "AA", "filename": "fixture.bin"},
                {"text": "", "filename": "fixture.md"},
            ]
        ]
    )
    cases.extend(
        [
            {
                "name": "search_documents",
                "variant": "browse-limit-cursor",
                "arguments": {"limit": 1, "cursor": "opaque-position"},
            },
            {
                "name": "ingest",
                "variant": "effective-period",
                "arguments": {
                    "text": "note",
                    "filename": "note.md",
                    "source_kind": "policy",
                    "source_ref": "expenses",
                    "version_key": "edition-2",
                    "source_modified_at": "2026-11-20T14:03:11+01:00",
                    "effective_from": OFFSET_STAMP,
                },
            },
            {
                "name": "ingest",
                "variant": "effective-lineage-refusal",
                "arguments": {
                    "text": "note",
                    "filename": "note.md",
                    "version_key": "edition-2",
                },
            },
            {
                "name": "ingest",
                "variant": "allow-forgotten",
                "arguments": {
                    "text": "note",
                    "filename": "note.md",
                    "allow_forgotten": True,
                },
            },
            {
                "name": "ingest",
                "variant": "allow-forgotten-not-boolean",
                "arguments": {
                    "text": "note",
                    "filename": "note.md",
                    "allow_forgotten": "yes",
                },
            },
            {
                "name": "ingest",
                "variant": "processing-files-only",
                "arguments": {
                    "text": "note",
                    "filename": "note.md",
                    "processing": "files_only",
                },
            },
            {
                "name": "ingest",
                "variant": "processing-invalid",
                "arguments": {
                    "text": "note",
                    "filename": "note.md",
                    "processing": "invalid",
                },
            },
            {
                "name": "ingest",
                "variant": "processing-null",
                "arguments": {
                    "text": "note",
                    "filename": "note.md",
                    "processing": None,
                },
            },
            {
                "name": "forget_document",
                "variant": "unconfirmed",
                "arguments": {"doc_id": ID},
            },
            {
                "name": "forget_document",
                "variant": "confirm-false",
                "arguments": {"doc_id": ID, "confirm": False},
            },
            {
                "name": "section_history",
                "variant": "invalid-key",
                "arguments": {"doc_id": ID, "section_key": "bad%key"},
            },
            {
                "name": "section_history",
                "variant": "invalid-time",
                "arguments": {
                    "doc_id": ID,
                    "section_key": "key",
                    "time": {
                        "mode": "overlap",
                        "from": STAMP,
                        "to": "2026-01-01T00:00:00Z",
                    },
                },
            },
            {
                "name": "document_references",
                "variant": "two-sources",
                "arguments": {"doc_id": ID, "chunk_id": ID},
            },
            {
                "name": "ingest",
                "variant": "tags",
                "arguments": {"text": "note", "filename": "note.md", "tags": ["a", ID]},
            },
            *(
                {
                    "name": "ingest",
                    "variant": "invalid-tags",
                    "arguments": {"text": "note", "filename": "note.md", "tags": tags},
                }
                for tags in ("a", ["a", "a"], [""], ["x" * 129], ["t"] * 65)
            ),
            {"name": "list_tags", "variant": "defaults", "arguments": {}},
            {"name": "list_tags", "variant": "empty-query", "arguments": {"query": ""}},
            *(
                {"name": "create_tag", "variant": "invalid", "arguments": arguments}
                for arguments in (
                    {"name": "two words", "description": ""},
                    {"name": "ok"},
                    {"name": "ok", "description": "d" * 2001},
                )
            ),
            {"name": "update_tag", "variant": "nothing", "arguments": {"tag": "a"}},
            {
                "name": "update_tag",
                "variant": "rename",
                "arguments": {"tag": "a", "name": "Project:B"},
            },
            {"name": "delete_tag", "variant": "missing", "arguments": {}},
            *(
                {
                    "name": "update_document_tags",
                    "variant": "invalid",
                    "arguments": arguments,
                }
                for arguments in (
                    {"doc_id": "nope"},
                    {"doc_id": ID, "set": [], "add": ["a"]},
                    {"doc_id": ID, "add": ["a", "a"]},
                )
            ),
            {
                "name": "update_document_tags",
                "variant": "set-clears",
                "arguments": {"doc_id": ID, "set": []},
            },
            {"name": "list_identity_merges", "variant": "defaults", "arguments": {}},
            *(
                {"name": "list_identity_merges", "variant": "invalid", "arguments": a}
                for a in ({"limit": 0}, {"limit": 201}, {"limit": True}, {"cursor": 7})
            ),
            *(
                {"name": "unmerge_identity", "variant": "invalid", "arguments": a}
                for a in ({}, {"merge_id": "nope"}, {"merge_id": 7})
            ),
            *(
                {"name": "decide_identity_pair", "variant": "invalid", "arguments": a}
                for a in (
                    {"entity_a": ID, "entity_b": OTHER_ID, "decision": "maybe"},
                    {"entity_a": ID, "entity_b": "nope", "decision": "merge"},
                    {"entity_a": ID, "decision": "merge"},
                )
            ),
        ]
    )
    cases.extend(
        {
            "name": name,
            "variant": f"max-rows-{max_rows}",
            "arguments": {**valid[name], "max_rows": max_rows},
        }
        for name in ("query_sql", "run_saved_query")
        for max_rows in (1000, 1001)
    )
    for case in cases:
        try:
            result = validate_arguments(
                case["name"], case["arguments"], settings=McpMemorySettings()
            )
        except ToolArgumentError as error:
            case["mapped"] = map_error(error).as_dict()
            case["error"] = {
                "class": "ToolArgumentError",
                "code": error.error.code,
                "statusCode": error.error.status_code,
                "retryable": error.error.retryable,
            }
        except SandboxRejection as error:
            case["mapped"] = map_error(error).as_dict()
            case["error"] = {"class": "InputValidationError", "code": error.code.value}
        else:
            case["result"] = json_result(value=result)
    return cases


def error_mapping_fixtures() -> list[dict[str, Any]]:
    """Pin all public HTTP/tool mapping branches to executed Python source."""
    cases = []
    for status, detail, code in [
        (0, "network failed", None),
        (429, "limited", "concurrency_limited"),
        (413, "too large", None),
        (400, "empty_body:fixture", None),
        (409, "spend_cap:fixture", None),
        (409, "dispatch_refused:fixture", None),
        (409, "dispatch_parked:fixture", None),
        (401, "", None),
        (403, "", None),
        (500, "failed", None),
        (404, "missing", None),
        (409, "revalidate", "saved_query_revalidation_pending"),
        (422, "query defect", "invalid_parameter"),
    ]:
        options = {
            "statusCode": status,
            "detail": detail,
            "code": code,
            "requestId": "fixture-request",
        }
        error = (
            MemoryApiError(
                status_code=status,
                detail=detail,
                code=code,
                request_id="fixture-request",
            )
            if status != 429
            else RateLimited(detail=detail, code=code, retry_after=7)
        )
        if status == 429:
            options["retryAfter"] = 7
            options["requestId"] = None
        cases.append(
            {
                "options": options,
                "class": type(error).__name__,
                "result": map_error(error).as_dict(),
            }
        )
    unavailable = LayerUnavailable(
        detail="this deployment does not process the facts layer", layer="facts"
    )
    cases.append(
        {
            "options": {"detail": unavailable.detail, "layer": unavailable.layer},
            "class": "LayerUnavailable",
            "result": map_error(unavailable).as_dict(),
        }
    )
    cases.append(
        {
            "options": {"detail": unavailable.detail, "layer": "claims"},
            "class": "layer_unavailable",
            "result": layer_unavailable(
                layer="claims", detail=unavailable.detail
            ).as_dict(),
        }
    )
    timeout = TimeoutError("timed out waiting for pipeline readiness")
    cases.append(
        {
            "options": {"detail": str(timeout)},
            "class": "TimeoutError",
            "result": map_error(timeout).as_dict(),
        }
    )
    return cases


def account_method_fixtures() -> list[dict[str, Any]]:
    """Record the named account calls through synthetic issuer discovery."""
    issuer = "https://account-methods.invalid"
    endpoint = issuer + "/app/api"
    claims = base64.urlsafe_b64encode(json.dumps({"iss": issuer, "org": ID}).encode())
    key = "rmb_eyJhbGciOiJFUzI1NiJ9." + claims.rstrip(b"=").decode() + ".fixture"
    project = {
        "id": OTHER_ID,
        "org_id": ID,
        "kind": "STANDARD",
        "slug": "research",
        "name": "Research",
        "created_at": "2026-10-02T12:00:00Z",
        "monthly_subcap_credits": "25.00",
    }
    created = {"project": project}
    requested = {"deployment_id": OTHER_ID, "request_id": ID}
    key_info = {"id": "key-fixture", "name": "Memory", "state": "active"}
    scenarios = [
        ("list_projects", {}, {"projects": [project], "is_owner": True}),
        ("get_project", {"project_id": OTHER_ID}, project),
        (
            "create_project",
            {"name": "Research"},
            {"project": {**project, "monthly_subcap_credits": None}},
        ),
        (
            "create_project",
            {
                "name": "Research",
                "monthly_subcap_credits": "25.00",
                "idempotency_key": "attempt",
            },
            created,
        ),
        (
            "set_project_spend_cap",
            {"project_id": OTHER_ID, "monthly_subcap_credits": "25.00"},
            project,
        ),
        (
            "set_project_spend_cap",
            {"project_id": OTHER_ID, "monthly_subcap_credits": None},
            {**project, "monthly_subcap_credits": None},
        ),
        ("request_project_provisioning", {"project_id": OTHER_ID}, requested),
        (
            "request_project_provisioning",
            {"project_id": OTHER_ID, "idempotency_key": "attempt"},
            requested,
        ),
        ("list_keys", {}, [key_info]),
        (
            "create_key",
            {"name": "Memory", "projects": "org:*"},
            {**key_info, "key": "rmb_fixture"},
        ),
        (
            "create_key",
            {
                "name": "Memory",
                "projects": [OTHER_ID],
                "permissions": ["memory:read"],
                "default_project_id": OTHER_ID,
                "lifetime_days": 30,
            },
            {**key_info, "key": "rmb_fixture"},
        ),
        ("revoke_key", {"key_id": key_info["id"]}, {**key_info, "state": "revoked"}),
    ]
    cases = []
    write_status = {"create_key": 201, "request_project_provisioning": 202}
    legacy = [
        (method, options, reply, write_status.get(method, 200), "")
        for method, options, reply in scenarios
    ]
    for method, options, reply, status, command in [*legacy, *cloud_account_cases()]:
        wire: list[dict[str, Any]] = []

        def answer(
            request: httpx.Request,
            *,
            wire: list[dict[str, Any]] = wire,
            options: dict[str, Any] = options,
            reply: Any = reply,
            status: int = status,
        ) -> httpx.Response:
            """Keep exact JSON bodies and headers while normalizing fresh UUIDs."""
            if request.url.path.startswith("/.well-known/"):
                assert "authorization" not in request.headers
                return httpx.Response(
                    200, json={"issuer": issuer, "remember_account_endpoint": endpoint}
                )
            assert request.headers["authorization"] == f"Bearer {key}"
            attempt = request.headers.get("idempotency-key")
            if attempt is not None and "idempotency_key" not in options:
                assert UUID(attempt).version == 4
                attempt = "<uuid4>"
            wire.append(
                {
                    "method": request.method,
                    "url": str(request.url),
                    "contentType": request.headers.get("content-type"),
                    "idempotencyKey": attempt,
                    "body": json.loads(request.content) if request.content else None,
                }
            )
            return (
                httpx.Response(status)
                if status == 204
                else httpx.Response(status, json=reply)
            )

        with Client(
            api_key=key,
            base_url="https://engine-fixture.invalid",
            transport=httpx.MockTransport(answer),
        ) as client:
            result = getattr(client.account, method)(**options)
        (request,) = wire
        cases.append(
            {
                **({"argv": command.split()} if command else {}),
                "method": method,
                "typescriptMethod": camel(value=method),
                "typescriptOptions": {
                    camel(value=name): value for name, value in options.items()
                },
                "issuer": issuer,
                "key": key,
                "status": status,
                "wire": request,
                "reply": reply,
                "result": result,
            }
        )
    return cases


def account_error_fixtures() -> list[dict[str, Any]]:
    """Execute the issuer account decoder separately from the deployment decoder."""
    issuer = "https://account-fixture.invalid"
    payload = (
        base64.urlsafe_b64encode(
            json.dumps({"iss": issuer, "projects": ["fixture"]}).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    key = "eyJhbGciOiJFUzI1NiJ9." + payload + ".fixture"
    cases = []
    for path, status, body in [
        (
            "/v1/keys/self",
            403,
            {"detail": {"code": "forbidden", "message": "Key revoked"}},
        ),
        ("/v1/keys/self", 403, {"detail": "x", "extra": 1}),
        (
            "/v1/orgs/o1/projects",
            403,
            {"detail": {"code": "owner_only", "message": "Owner required"}},
        ),
        (
            "/v1/orgs/o1/projects",
            403,
            {
                "detail": {
                    "code": "agent_permission_disabled",
                    "message": "Project creation is disabled",
                    "action": "Ask an owner to enable project creation",
                    "settings_url": issuer + "/settings/agent-permissions",
                }
            },
        ),
        (
            "/v1/orgs/o1/projects",
            422,
            {"detail": [{"loc": ["body", "name"], "msg": "Field required"}]},
        ),
        (
            "/query/foo",
            400,
            {"detail": {"code": "bad_argument", "message": "Fix argument"}},
        ),
        ("/v1/keys/self", 429, {"detail": {"code": "concurrency_limited"}}),
        ("/v1/keys/self", 429, {"detail": {"code": "x", "message": ""}}),
        ("/v1/keys/self", 429, {"detail": {"message": 42}}),
        ("/v1/keys/self", 429, {"detail": OBJECT_STORE_OUTAGE_DETAIL}),
        (
            "/v1/keys/self",
            503,
            {
                "detail": {
                    **OBJECT_STORE_OUTAGE_DETAIL,
                    "message": f"Unavailable for {key}",
                }
            },
        ),
        (
            "/v1/keys/self",
            503,
            {"detail": {**OBJECT_STORE_OUTAGE_DETAIL, "retryable": False}},
        ),
        ("/v1/keys/self", 403, {"detail": None}),
    ]:

        def answer(
            request: httpx.Request, *, status: int = status, body: dict[str, Any] = body
        ) -> httpx.Response:
            """Serve synthetic issuer discovery and the selected account refusal."""
            if request.url.path.startswith("/.well-known"):
                return httpx.Response(
                    200,
                    json={
                        "issuer": issuer,
                        "remember_account_endpoint": issuer + "/account",
                    },
                )
            return httpx.Response(status, json=body)

        with Client(
            api_key=key,
            base_url="https://engine-fixture.invalid",
            transport=httpx.MockTransport(answer),
        ) as client:
            try:
                client.account.get(path)
            except MemoryApiError as error:
                owner_settings = (
                    {"action": error.action, "settingsUrl": error.settings_url}
                    if isinstance(error, AgentPermissionDisabled)
                    else {}
                )
                cases.append(
                    {
                        "issuer": issuer,
                        "key": key,
                        "path": path,
                        "status": status,
                        "body": body,
                        "error": {
                            "class": type(error).__name__,
                            "detail": error.detail,
                            "statusCode": error.status_code,
                            "code": error.code,
                            **owner_settings,
                        },
                    }
                )
            else:
                raise AssertionError("account error fixture unexpectedly succeeded")
    return cases


def issuer_redirect_fixtures() -> list[dict[str, Any]]:
    """Record redirects and metadata HTTP failures through all issuer call paths."""
    cases: list[dict[str, Any]] = []
    for stage in ("account", "metadata", "project"):
        for status, location, metadata_failure in [
            (300, None, False),
            (302, None, False),
            (304, None, False),
            (307, None, False),
            (300, "/final", False),
            *[(status, None, True) for status in (201, 204, 401, 404, 500)],
        ]:
            clear_metadata_cache()
            clear_host_cache()
            issuer = "https://redirect-fixture.invalid"
            payload = (
                base64.urlsafe_b64encode(
                    json.dumps({"iss": issuer, "projects": ["fixture"]}).encode()
                )
                .rstrip(b"=")
                .decode()
            )
            key = "eyJhbGciOiJFUzI1NiJ9." + payload + ".fixture"
            claims = signed_key_claims(key)
            assert claims is not None
            metadata = {
                "issuer": issuer,
                "remember_account_endpoint": issuer + "/account",
                "remember_project_endpoint": issuer + "/project",
            }
            project = {
                "project": "fixture",
                "name": "fixture",
                "api_url": "https://engine-fixture.invalid",
            }
            wire: list[dict[str, str]] = []
            replies: list[dict[str, Any]] = []

            def answer(
                request: httpx.Request,
                *,
                stage: str = stage,
                status: int = status,
                location: str | None = location,
                metadata_failure: bool = metadata_failure,
                metadata: dict[str, Any] = metadata,
                project: dict[str, str] = project,
                wire: list[dict[str, str]] = wire,
                replies: list[dict[str, Any]] = replies,
            ) -> httpx.Response:
                """Record actual Python hops and return the selected synthetic redirect."""
                wire.append({"method": request.method, "url": str(request.url)})
                target = (
                    request.url.path.startswith("/.well-known")
                    if metadata_failure
                    else (
                        (
                            stage == "metadata"
                            and request.url.path.startswith("/.well-known")
                        )
                        or (
                            stage == "account"
                            and request.url.path == "/account/v1/keys/self"
                        )
                        or (stage == "project" and request.url.path == "/project")
                    )
                )
                if target:
                    headers = {"location": location} if location else {}
                    replies.append({"status": status, "headers": headers, "body": None})
                    return httpx.Response(status, headers=headers)
                body = (
                    metadata
                    if request.url.path.startswith("/.well-known")
                    or stage == "metadata"
                    else project
                    if stage == "project"
                    else {"ok": True}
                )
                replies.append({"status": 200, "headers": {}, "body": body})
                return httpx.Response(200, json=body)

            case: dict[str, Any] = {
                "stage": stage,
                "status": status,
                "location": location,
                "issuer": issuer,
                "key": key,
                "wire": wire,
                "responses": replies,
            }
            if metadata_failure:
                case["metadataFailure"] = True
            with httpx.Client(transport=httpx.MockTransport(answer)) as http:
                try:
                    if stage == "account":
                        connection = Connection(
                            key=SecretStr(key),
                            key_source="explicit",
                            api_url=None,
                            api_url_source=None,
                            project=None,
                            issuer=issuer,
                            mcp_url=None,
                            stored=None,
                            claims=claims,
                        )
                        result = AccountApi(connection=connection, http=http).get(
                            "/v1/keys/self"
                        )
                    elif stage == "metadata":
                        result = fetch_issuer_metadata(issuer, http=http)
                    else:
                        result = resolve_project(
                            key=key, claims=claims, project=None, http=http
                        )
                except MemoryApiError as error:
                    case["error"] = {
                        "class": type(error).__name__,
                        "statusCode": error.status_code,
                        "code": error.code,
                    }
                else:
                    case["result"] = json_result(value=result)
            cases.append(case)
    clear_metadata_cache()
    clear_host_cache()
    return cases


def main() -> int:
    """Write or check source-executed fixtures; generation never runs in check mode."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    arguments = parser.parse_args()
    result = record()
    result["failures"] = failure_fixtures()
    result["inputValidation"] = input_validation_fixtures()
    result["tools"] = tool_fixtures()
    result["errorMappings"] = error_mapping_fixtures()
    result["accountCases"] = account_method_fixtures()
    result["accountErrors"] = account_error_fixtures()
    result["issuerRedirects"] = issuer_redirect_fixtures()
    content = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if arguments.check:
        if not TARGET.exists() or TARGET.read_text() != content:
            raise SystemExit(
                "Python method conformance fixture drift; regenerate and review"
            )
    else:
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        TARGET.write_text(content)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
