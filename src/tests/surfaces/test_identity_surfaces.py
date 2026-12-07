"""The D166 identity agent surface over HTTP, the SDK and the CLI (§10.1, §15 item 19).

A recording identity port stands in for the spine (the PostgreSQL proofs are in
``tests/spine/test_identity_surface_pg.py``): these tests pin the route scopes,
the request schema, the refusal envelope with its stable codes and the merge
ids of ``already_merged``, and the SDK and CLI mappings of each.
"""

from __future__ import annotations

from contextlib import redirect_stderr
from contextlib import redirect_stdout
from datetime import datetime
from datetime import UTC
from io import StringIO
import json
from typing import cast
from unittest.mock import patch
from uuid import UUID

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from remember import cli
from remember.client import MemoryClient
from remember.errors import IdentityRefused
from remember.errors import MemoryApiError
from remember.mcp_engine import EngineMcpServer
from remember.models import IdentityMerge
from remember.models import IdentityMergePage
from remember.models import IdentityPairDecision
from remember.models import IdentityPairDecisionRequest
from remember.models import IdentityUnmerge
from rememberstack.model import PairDecisionError
from rememberstack.model import UnmergeError
from rememberstack.model.auth import PerimeterScope
from rememberstack.spine.identity_surface import (
    _merge,  # pyright: ignore[reportPrivateUsage]
)
from rememberstack.surfaces import build_api
from rememberstack.surfaces import QueryEngine
from rememberstack.surfaces.route_scope import required_scope

_DEPLOYMENT = UUID("d1660000-0000-0000-0000-0000000000b4")
_A = UUID("10000000-0000-0000-0000-00000000000a")
_B = UUID("10000000-0000-0000-0000-00000000000b")
_MERGE = UUID("10000000-0000-0000-0000-0000000000c1")
_OTHER_MERGE = UUID("10000000-0000-0000-0000-0000000000c2")
_NOW = datetime(2026, 11, 2, 10, 0, tzinfo=UTC)


class _Identity:
    """Record calls; refuse with a configured spine error when one is set."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.refusal: Exception | None = None

    def list_merges(
        self, *, deployment_id: UUID, limit: int, cursor: str | None
    ) -> IdentityMergePage:
        self.calls.append(("list", {"limit": limit, "cursor": cursor}))
        if cursor == "bad":
            raise ValueError("cursor is malformed")
        return IdentityMergePage(
            merges=(
                IdentityMerge(
                    merge_id=_MERGE,
                    survivor_id=_A,
                    survivor_name="Dana Example",
                    absorbed_id=_B,
                    absorbed_name="D. Example",
                    decided_by="human",
                    decided_at=_NOW,
                ),
            ),
            next_cursor="next",
        )

    def unmerge(self, *, deployment_id: UUID, merge_id: UUID) -> IdentityUnmerge:
        self.calls.append(("unmerge", {"merge_id": merge_id}))
        if self.refusal is not None:
            raise self.refusal
        return IdentityUnmerge(
            reversal_id=_OTHER_MERGE, already_reversed=True, snapshot_erased=False
        )

    def decide_pair(
        self, *, deployment_id: UUID, request: IdentityPairDecisionRequest
    ) -> IdentityPairDecision:
        self.calls.append(("decide", request.model_dump()))
        if self.refusal is not None:
            raise self.refusal
        return IdentityPairDecision(
            decision=request.decision, roots=(_A,), merge_id=_MERGE
        )


@pytest.fixture()
def identity() -> _Identity:
    return _Identity()


def _http(identity: _Identity) -> TestClient:
    return TestClient(
        build_api(
            engine=cast("QueryEngine", object()),
            deployment_id=_DEPLOYMENT,
            identity=identity,
        )
    )


@pytest.fixture()
def http(identity: _Identity) -> TestClient:
    return _http(identity)


@pytest.fixture()
def client(http: TestClient) -> MemoryClient:
    return MemoryClient(client=http)


def test_the_list_is_a_read_and_unmerge_and_decide_are_writes() -> None:
    assert required_scope(method="GET", path="/identity/merges") is PerimeterScope.READ
    assert (
        required_scope(method="POST", path=f"/identity/merges/{_MERGE}/unmerge")
        is PerimeterScope.WRITE
    )
    assert (
        required_scope(method="POST", path="/identity/pairs/decision")
        is PerimeterScope.WRITE
    )


@pytest.mark.parametrize(
    "body",
    [
        {"entity_a": str(_A), "entity_b": str(_B), "decision": "merge", "reason": "x"},
        {"entity_a": str(_A), "entity_b": str(_B), "decision": "merge", "note": ""},
        {"entity_a": str(_A), "entity_b": str(_B), "decision": "maybe"},
        {"entity_a": str(_A), "decision": "merge"},
    ],
)
def test_a_decision_with_free_text_or_an_unknown_kind_is_refused_by_the_schema(
    http: TestClient, identity: _Identity, body: dict[str, object]
) -> None:
    response = http.post("/identity/pairs/decision", json=body)
    assert response.status_code == 422
    assert identity.calls == []


def test_the_list_pages_with_an_explicit_limit_and_an_opaque_cursor(
    http: TestClient, client: MemoryClient, identity: _Identity
) -> None:
    page = client.list_identity_merges(limit=7, cursor="opaque")
    assert identity.calls == [("list", {"limit": 7, "cursor": "opaque"})]
    assert page.next_cursor == "next" and page.merges[0].merge_id == _MERGE
    assert http.get("/identity/merges", params={"limit": 0}).status_code == 422
    assert http.get("/identity/merges", params={"limit": 201}).status_code == 422
    bad = http.get("/identity/merges", params={"cursor": "bad"})
    assert bad.status_code == 400


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (UnmergeError("no such merge", code="unknown_merge"), 404),
        (UnmergeError("a reversal", code="is_reversal"), 409),
        (UnmergeError("moved", code="absorbed_not_merged_into_survivor"), 409),
        (UnmergeError("no root", code="survivor_unrooted"), 409),
    ],
)
def test_unmerge_refusals_keep_their_code_on_http_and_the_sdk(
    http: TestClient,
    client: MemoryClient,
    identity: _Identity,
    error: UnmergeError,
    status: int,
) -> None:
    identity.refusal = error
    response = http.post(f"/identity/merges/{_MERGE}/unmerge")
    assert response.status_code == status
    assert response.json() == {"detail": {"code": error.code, "message": str(error)}}
    with pytest.raises(IdentityRefused) as refused:
        client.unmerge_identity(merge_id=_MERGE)
    assert (refused.value.status_code, refused.value.code) == (status, error.code)
    assert refused.value.merge_ids == ()


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("unknown_decision", 422),
        ("same_entity", 422),
        ("unknown_entity", 404),
        ("retired_entity", 409),
        ("unrooted_entity", 409),
        ("merge_failed", 409),
    ],
)
def test_decision_refusals_keep_their_code(
    client: MemoryClient, identity: _Identity, code: str, status: int
) -> None:
    identity.refusal = PairDecisionError("refused", code=code)
    with pytest.raises(IdentityRefused) as refused:
        client.decide_identity_pair(entity_a=_A, entity_b=_B, decision="merge")
    assert (refused.value.status_code, refused.value.code) == (status, code)


def test_already_merged_carries_its_merge_ids_on_http_the_sdk_and_the_cli(
    http: TestClient, client: MemoryClient, identity: _Identity
) -> None:
    identity.refusal = PairDecisionError(
        f"already merged; unmerge one of {_MERGE}, {_OTHER_MERGE}",
        code="already_merged",
        merge_ids=(_MERGE, _OTHER_MERGE),
    )
    body = {"entity_a": str(_A), "entity_b": str(_B), "decision": "keep_apart"}
    response = http.post("/identity/pairs/decision", json=body)
    assert response.status_code == 409
    assert response.json()["detail"]["merge_ids"] == [str(_MERGE), str(_OTHER_MERGE)]

    with pytest.raises(IdentityRefused) as refused:
        client.decide_identity_pair(entity_a=_A, entity_b=_B, decision="keep_apart")
    assert refused.value.code == "already_merged"
    assert refused.value.merge_ids == (_MERGE, _OTHER_MERGE)

    code, stdout, stderr = _cli(
        identity, "identity", "decide", str(_A), str(_B), "--keep-apart"
    )
    assert code == 1 and not stdout
    error = json.loads(stderr)["error"]
    assert error["code"] == "already_merged" and error["status_code"] == 409
    assert str(_MERGE) in error["detail"] and str(_OTHER_MERGE) in error["detail"]


def test_cli_commands_call_the_three_operations(
    client: MemoryClient, identity: _Identity
) -> None:
    code, stdout, stderr = _cli(identity, "identity", "merges", "--limit", "3")
    assert code == 0 and json.loads(stdout)["next_cursor"] == "next"
    assert stderr == "# next_cursor=next\n"
    code, stdout, _ = _cli(identity, "identity", "unmerge", str(_MERGE))
    assert code == 0 and json.loads(stdout)["already_reversed"] is True
    code, stdout, _ = _cli(identity, "identity", "decide", str(_A), str(_B), "--merge")
    assert code == 0 and json.loads(stdout)["merge_id"] == str(_MERGE)
    assert identity.calls == [
        ("list", {"limit": 3, "cursor": None}),
        ("unmerge", {"merge_id": _MERGE}),
        ("decide", {"entity_a": _A, "entity_b": _B, "decision": "merge"}),
    ]


def test_mcp_tools_reach_the_three_operations_and_keep_refusal_codes(
    identity: _Identity,
) -> None:
    server = EngineMcpServer(
        client=MemoryClient(client=_http(identity)), path_ingest=False
    )
    listed = server.call_tool(
        name="list_identity_merges", arguments={"limit": 3, "cursor": "c"}
    )
    assert listed["isError"] is False
    unmerged = server.call_tool(
        name="unmerge_identity", arguments={"merge_id": str(_MERGE)}
    )
    assert unmerged["isError"] is False
    decided = server.call_tool(
        name="decide_identity_pair",
        arguments={"entity_a": str(_A), "entity_b": str(_B), "decision": "merge"},
    )
    assert decided["isError"] is False
    assert identity.calls == [
        ("list", {"limit": 3, "cursor": "c"}),
        ("unmerge", {"merge_id": _MERGE}),
        ("decide", {"entity_a": _A, "entity_b": _B, "decision": "merge"}),
    ]

    free_text = server.call_tool(
        name="decide_identity_pair",
        arguments={
            "entity_a": str(_A),
            "entity_b": str(_B),
            "decision": "keep_apart",
            "reason": "they differ",
        },
    )
    assert _tool_error(free_text)["code"] == "invalid_arguments"
    assert len(identity.calls) == 3

    identity.refusal = PairDecisionError(
        f"already merged; unmerge one of {_MERGE}",
        code="already_merged",
        merge_ids=(_MERGE,),
    )
    refused = _tool_error(
        server.call_tool(
            name="decide_identity_pair",
            arguments={
                "entity_a": str(_A),
                "entity_b": str(_B),
                "decision": "keep_apart",
            },
        )
    )
    assert (refused["code"], refused["status_code"]) == ("already_merged", 409)
    assert str(_MERGE) in str(refused["detail"])
    identity.refusal = UnmergeError("no such merge", code="unknown_merge")
    missing = _tool_error(
        server.call_tool(name="unmerge_identity", arguments={"merge_id": str(_MERGE)})
    )
    assert (missing["code"], missing["status_code"]) == ("unknown_merge", 404)

    read_only = EngineMcpServer(
        client=MemoryClient(client=_http(identity)), read_only=True, path_ingest=False
    )
    for name in ("unmerge_identity", "decide_identity_pair"):
        assert _tool_error(read_only.call_tool(name=name, arguments={}))["code"] == (
            "read_only"
        )


def _tool_error(result: dict[str, object]) -> dict[str, object]:
    assert result["isError"] is True
    content = cast("list[dict[str, str]]", result["content"])
    return cast("dict[str, object]", json.loads(content[0]["text"])["error"])


@pytest.mark.parametrize("merge_ids", ["not-a-list", None, ["not-a-uuid"]])
def test_a_malformed_already_merged_refusal_is_not_trusted(
    client: MemoryClient, identity: _Identity, merge_ids: object
) -> None:
    """A refusal whose merge_ids is not a list of UUIDs is a malformed answer."""
    with patch(
        "rememberstack.surfaces.http_api._identity_refusal",
        lambda error: HTTPException(
            status_code=409,
            detail={
                "code": "already_merged",
                "message": "already merged",
                "merge_ids": merge_ids,
            },
        ),
    ):
        identity.refusal = PairDecisionError("refused", code="already_merged")
        with pytest.raises(MemoryApiError) as refused:
            client.decide_identity_pair(entity_a=_A, entity_b=_B, decision="keep_apart")
    assert not isinstance(refused.value, IdentityRefused)
    assert "malformed identity refusal" in str(refused.value)


def test_cli_decide_needs_exactly_one_decision(identity: _Identity) -> None:
    for flags in ((), ("--merge", "--keep-apart")):
        code, stdout, _ = _cli(identity, "identity", "decide", str(_A), str(_B), *flags)
        assert code == 2 and not stdout


def test_merge_rows_return_only_well_formed_probabilities_and_guards() -> None:
    """Older evidence may hold free text: only p_same and the guard leave it."""
    row = {
        "merge_id": _MERGE,
        "survivor_id": _A,
        "survivor_name": "Dana Example",
        "absorbed_id": _B,
        "absorbed_name": "D. Example",
        "decided_by": "auto",
        "decided_at": _NOW,
        "evidence": {
            "p_same": 0.96,
            "guard": {
                "kind": "closure",
                "survivor_value": 9,
                "absorbed_value": 4,
                "cap": 8,
                "bar": None,
            },
            "note": "a reviewer's free text",
        },
        "reversal_id": None,
        "reversed_at": None,
    }
    merge = _merge(row=row)
    assert merge.p_same == pytest.approx(0.96)
    assert merge.guard is not None and merge.guard.kind == "closure"
    assert "free text" not in merge.model_dump_json()
    for evidence in (
        {},
        {"p_same": "high", "guard": {"kind": "hub"}},
        {"p_same": True, "guard": {"kind": "other", "survivor_value": 1}},
        {"p_same": 1.5, "guard": "hub"},
    ):
        bare = _merge(row={**row, "evidence": evidence})
        assert (bare.p_same, bare.guard) == (None, None)
    scrubbed = _merge(
        row={**row, "evidence": None, "reversal_id": _OTHER_MERGE, "reversed_at": _NOW}
    )
    assert scrubbed.reversal is not None
    assert scrubbed.reversal.reversal_id == _OTHER_MERGE


def _cli(identity: _Identity, *argv: str) -> tuple[int, str, str]:
    """Run the real CLI parser and handler against a fresh in-process API."""
    client = MemoryClient(client=_http(identity))
    stdout, stderr = StringIO(), StringIO()
    with (
        patch.object(cli, "_cli_memory_client", return_value=client),
        patch.object(cli, "_settle_journal"),
        patch("remember.credentials.load_credentials", return_value=None),
        redirect_stdout(stdout),
        redirect_stderr(stderr),
    ):
        code = cli.main([*argv, "--json"])
    return code, stdout.getvalue(), stderr.getvalue()
