"""Offline pytest checks for entity ambiguity, character-span citations, and abstention."""

from __future__ import annotations

from datetime import datetime
from datetime import UTC
import json
from pathlib import Path
from uuid import UUID

import agent
import httpx
from pydantic_settings import BaseSettings
import pytest

import remember
from remember.models import ChunkEvidenceResult
from remember.models import CurrentTemporalScope
from remember.models import EntityCandidate
from remember.models import Envelope
from remember.models import EvidenceResult
from remember.models import EvidenceSpan
from remember.models import EvidenceTotal
from remember.models import FactEvidence
from remember.models import FactResult
from remember.models import Freshness
from remember.models import Grain
from remember.models import Negative
from remember.models import NegativeKind
from remember.models import TemporalMatch
from remember.models import Validity

NOW = datetime(2026, 9, 23, 8, 15, 0, tzinfo=UTC)
DOC_ID = UUID("3f9d1c6a-2b8e-5c47-9a1d-6e0f3b8c2d74")
VERSION_ID = UUID("4a8e2d7b-3c9f-4d58-8b2e-7f1a4c9d3e85")
REPR_ID = UUID("5b9f3e8c-4d0a-4e69-9c3f-8a2b5d0e4f96")
CHUNK_ID = UUID("91c7e4b2-0d5a-4f86-b3e9-7a2c1d8f6e40")
FACT_ID = UUID("7d2e9a14-58c3-4f0b-a6e1-3c9b2d7f8e05")
CLAIM_ID = UUID("e5a8c2d1-6f3b-4a97-8d0e-1b4c7f2a9e36")
DANA_PRODUCT_ID = UUID("11111111-1111-4111-8111-111111111111")
DANA_FINANCE_ID = UUID("22222222-2222-4222-8222-222222222222")
PROJECT_ID = UUID("33333333-3333-4333-8333-333333333333")

CHUNK_PREFIX = "# Stand-up, 17 September 2026\n\n"
SOURCE_SPAN = "The billing migration moves from June to October."
CHUNK_TEXT = CHUNK_PREFIX + SOURCE_SPAN + " Dana Rivera agreed and will tell finance."
CHUNK_CHAR_START = 120
SPAN_START = CHUNK_CHAR_START + len(CHUNK_PREFIX)
SPAN_END = SPAN_START + len(SOURCE_SPAN)


def _scope() -> CurrentTemporalScope:
    return CurrentTemporalScope(evaluated_at=NOW, believed_at=NOW)


def _freshness() -> Freshness:
    return Freshness(pg_live_ts=NOW)


def _envelope_json(envelope: Envelope) -> httpx.Response:
    return httpx.Response(200, json=envelope.model_dump(mode="json"))


def _facts_envelope(
    *,
    source_span: str = SOURCE_SPAN,
    char_start: int = SPAN_START,
    char_end: int = SPAN_END,
    with_evidence: bool = True,
) -> Envelope:
    validity = Validity(
        valid_from=datetime(2026, 9, 17, tzinfo=UTC),
        valid_until=None,
        ingested_at=NOW,
        invalidated_at=None,
    )
    claim = EvidenceResult(
        claim_id=CLAIM_ID,
        doc_id=DOC_ID,
        chunk_id=CHUNK_ID,
        claim_text="The billing migration moves to October.",
        source_span=source_span,
        char_start=char_start,
        char_end=char_end,
        evidence_spans=(EvidenceSpan(char_start=char_start, char_end=char_end),),
        is_attributed=False,
        is_current_testimony=True,
        asserted_at=datetime(2026, 9, 17, 9, 30, tzinfo=UTC),
        document_title="2026-09-17-standup",
        source_kind="meeting-notes",
    )
    return Envelope(
        grain=Grain.FACT,
        temporal_scope=_scope(),
        facts=(
            FactResult(
                fact_id=FACT_ID,
                kind="relation",
                label="billing migration cutover is October",
                evidence_count=1,
                validity=validity,
                temporal_match=TemporalMatch.CONFIRMED,
            ),
        ),
        evidence=(claim,) if with_evidence else (),
        fact_evidence=(
            FactEvidence(
                fact_kind="relation",
                fact_id=FACT_ID,
                claim_id=CLAIM_ID,
                stance="supports",
            ),
        )
        if with_evidence
        else (),
        evidence_totals=(
            EvidenceTotal(
                fact_kind="relation",
                fact_id=FACT_ID,
                stance="supports",
                returned=1 if with_evidence else 0,
                total=1 if with_evidence else 0,
            ),
        ),
        freshness=_freshness(),
    )


def _chunk_envelope(*, chunk_text: str = CHUNK_TEXT) -> Envelope:
    return Envelope(
        grain=Grain.EVIDENCE,
        temporal_scope=_scope(),
        chunks=(
            ChunkEvidenceResult(
                chunk_id=CHUNK_ID,
                doc_id=DOC_ID,
                version_id=VERSION_ID,
                representation_id=REPR_ID,
                chunk_text=chunk_text,
                char_start=CHUNK_CHAR_START,
                char_end=CHUNK_CHAR_START + len(chunk_text),
                section_role="body",
                document_title="2026-09-17-standup",
                source_kind="meeting-notes",
            ),
        ),
        freshness=_freshness(),
    )


def _make_client(handler: httpx.MockTransport | object) -> remember.Client:
    transport = (
        handler
        if isinstance(handler, httpx.MockTransport)
        else httpx.MockTransport(handler)  # type: ignore[arg-type]
    )
    return remember.Client(
        api_key="rmb_test", base_url="http://memory.test", transport=transport
    )


def test_ambiguous_entity_stops_for_disambiguation() -> None:
    """When resolve_entity returns multiple candidates, stop without calling facts_context."""
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if request.url.path == "/operations/resolve_entity":
            return _envelope_json(
                Envelope(
                    grain=Grain.FACT,
                    temporal_scope=_scope(),
                    entities=(
                        EntityCandidate(
                            entity_id=DANA_PRODUCT_ID,
                            canonical_name="Dana Rivera",
                            tier="T0",
                        ),
                        EntityCandidate(
                            entity_id=DANA_FINANCE_ID,
                            canonical_name="Dana Chen",
                            tier="T0",
                        ),
                    ),
                    freshness=_freshness(),
                )
            )
        raise AssertionError(f"Unexpected request path: {request.url.path}")

    model_called = False

    def fail_if_called(question: str, context: str) -> str:
        nonlocal model_called
        model_called = True
        return "unreachable"

    with _make_client(handler) as client:
        result = agent.answer_question(
            client,
            question="What did Dana agree to?",
            focus_name="Dana",
            ask_model=fail_if_called,
        )

    assert result.status == "ambiguous"
    assert len(result.candidates) == 2
    assert "Dana Rivera" in result.text
    assert "Dana Chen" in result.text
    assert seen_paths == ["/operations/resolve_entity"]
    assert not model_called


def test_context_ranked_resolve_proceeds_when_unique() -> None:
    """Passing context_entity_ids calls GET /resolve and proceeds when one match returns."""
    seen_requests: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((request.method, str(request.url)))
        if request.url.path == "/resolve":
            assert request.url.params.get("name") == "Dana"
            assert request.url.params.get_list("context_entity_ids") == [
                str(PROJECT_ID)
            ]
            return _envelope_json(
                Envelope(
                    grain=Grain.FACT,
                    temporal_scope=_scope(),
                    entities=(
                        EntityCandidate(
                            entity_id=DANA_PRODUCT_ID,
                            canonical_name="Dana Rivera",
                            tier="T0",
                            context_hits=3,
                        ),
                    ),
                    freshness=_freshness(),
                )
            )
        if request.url.path == "/operations/facts_context":
            payload = json.loads(request.content)
            assert payload["entity_ids"] == [str(DANA_PRODUCT_ID)]
            return _envelope_json(_facts_envelope())
        if request.url.path == f"/chunks/{CHUNK_ID}/adjacent":
            return _envelope_json(_chunk_envelope())
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    with _make_client(handler) as client:
        result = agent.answer_question(
            client,
            question="What did Dana agree to?",
            focus_name="Dana",
            context_entity_ids=(PROJECT_ID,),
            ask_model=lambda q, ctx: "The migration moves to October [C1].",
        )

    assert result.status == "answered"
    assert result.citation_check is not None
    assert result.citation_check.ok
    assert result.citation_check.used_ids == ("C1",)
    assert len(seen_requests) == 3


def test_citation_span_matches_source_chunk() -> None:
    """Cited character ranges must match the exact substring of the fetched chunk."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/operations/facts_context":
            return _envelope_json(_facts_envelope())
        if request.url.path == f"/chunks/{CHUNK_ID}/adjacent":
            return _envelope_json(_chunk_envelope())
        raise AssertionError(f"Unexpected request path: {request.url.path}")

    with _make_client(handler) as client:
        result = agent.answer_question(
            client,
            question="When does the billing migration go live?",
            ask_model=lambda q, ctx: "The billing migration moves to October [C1].",
        )

    assert result.status == "answered"
    assert result.citation_check is not None
    assert result.citation_check.ok
    assert f"({SPAN_START}:{SPAN_END})" in result.text
    assert SOURCE_SPAN in result.text


def test_citation_rejects_invented_id() -> None:
    """An invented citation ID like [C99] must fail verification."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/operations/facts_context":
            return _envelope_json(_facts_envelope())
        if request.url.path == f"/chunks/{CHUNK_ID}/adjacent":
            return _envelope_json(_chunk_envelope())
        raise AssertionError(f"Unexpected request path: {request.url.path}")

    with _make_client(handler) as client:
        result = agent.answer_question(
            client,
            question="When does the billing migration go live?",
            ask_model=lambda q, ctx: (
                "It ships in October [C1] and finance signed off [C99]."
            ),
        )

    assert result.status == "citation_error"
    assert result.citation_check is not None
    assert not result.citation_check.ok
    assert result.citation_check.invented_ids == ("C99",)


def test_citation_rejects_mismatched_character_span() -> None:
    """If the chunk text at [char_start:char_end] differs from source_span, fail verification."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/operations/facts_context":
            return _envelope_json(
                _facts_envelope(
                    source_span="The billing migration moves from June to November."
                )
            )
        if request.url.path == f"/chunks/{CHUNK_ID}/adjacent":
            return _envelope_json(_chunk_envelope())
        raise AssertionError(f"Unexpected request path: {request.url.path}")

    with _make_client(handler) as client:
        result = agent.answer_question(
            client,
            question="When does the billing migration go live?",
            ask_model=lambda q, ctx: "It ships in November [C1].",
        )

    assert result.status == "citation_error"
    assert result.citation_check is not None
    assert not result.citation_check.ok
    assert len(result.citation_check.span_mismatches) == 1


@pytest.mark.parametrize(
    ("negative_kind", "explanation", "workaround", "expected_fragment"),
    [
        (
            NegativeKind.UNKNOWN_ENTITY,
            "No entity named 'Project Apollo' exists.",
            None,
            "does not recognize",
        ),
        (
            NegativeKind.KNOWN_EMPTY,
            "No facts recorded about refund policy.",
            None,
            "Nothing is recorded",
        ),
        (
            NegativeKind.BOUNDARY,
            "The live graph budget expired.",
            "Retry with hops=1.",
            "Workaround: Retry with hops=1.",
        ),
    ],
)
def test_abstains_on_typed_negatives_without_calling_model(
    negative_kind: NegativeKind,
    explanation: str,
    workaround: str | None,
    expected_fragment: str,
) -> None:
    """Typed negatives cause explicit abstention without invoking the answer model."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/operations/facts_context":
            return _envelope_json(
                Envelope(
                    grain=Grain.FACT,
                    temporal_scope=_scope(),
                    freshness=_freshness(),
                    negative=Negative(
                        kind=negative_kind,
                        explanation=explanation,
                        workaround=workaround,
                    ),
                )
            )
        raise AssertionError(f"Unexpected request path: {request.url.path}")

    model_called = False

    def fail_if_called(question: str, context: str) -> str:
        nonlocal model_called
        model_called = True
        return "unreachable"

    with _make_client(handler) as client:
        result = agent.answer_question(
            client, question="Who approved the refund policy?", ask_model=fail_if_called
        )

    assert result.status == "abstain"
    assert result.negative is not None
    assert result.negative.kind is negative_kind
    assert expected_fragment in result.text
    assert not model_called


def test_abstains_when_facts_have_no_supporting_evidence() -> None:
    """Facts returned without supporting evidence passages must not reach the model."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/operations/facts_context":
            return _envelope_json(_facts_envelope(with_evidence=False))
        raise AssertionError(f"Unexpected request path: {request.url.path}")

    with _make_client(handler) as client:
        result = agent.answer_question(
            client,
            question="When does the billing migration go live?",
            ask_model=lambda q, ctx: pytest.fail("ask_model must not be called"),
        )

    assert result.status == "abstain"
    assert "without supporting source passages" in result.text


class _LiveTestSettings(BaseSettings):
    remember_test_live: bool = False


@pytest.mark.skipif(
    not _LiveTestSettings().remember_test_live,
    reason="Set REMEMBER_TEST_LIVE=1 with a running RememberStack deployment.",
)
def test_live_stack_entity_span_and_abstention() -> None:
    """Ingest tiny notes into a live deployment and run all three checks."""
    notes_dir = Path(__file__).resolve().parent / "notes"
    note_dates = {
        "2026-06-02-kickoff.md": datetime(2026, 6, 2, 9, 0, tzinfo=UTC),
        "2026-09-17-standup.md": datetime(2026, 9, 17, 9, 30, tzinfo=UTC),
    }
    with remember.Client.from_env() as client:
        pending: list[UUID] = []
        for path in sorted(notes_dir.glob("*.md")):
            ingested = client.ingest(
                path,
                source_kind="test-agent-memory",
                source_ref=path.name,
                source_modified_at=note_dates[path.name],
            )
            if ingested.created:
                pending.append(ingested.version_id)
        if pending:
            client.wait_for_readiness(pending, timeout=600)

        resolved = agent.resolve_focus_entity(client, name="Dana Rivera")
        print("LIVE_RESOLVE:", resolved.status, resolved.entity)
        assert resolved.status in {"resolved", "ambiguous"}

        answered = agent.answer_question(
            client,
            question="When does the billing migration go live?",
            ask_model=lambda q, ctx: "The billing migration moves to October [C1].",
        )
        print("LIVE_ANSWER:", answered.status, answered.citation_check)
        print(answered.text)
        assert answered.status == "answered"
        assert answered.citation_check is not None
        assert answered.citation_check.ok

        abstained = agent.answer_question(
            client,
            question="Who approved Project Apollo?",
            focus_name="Project Apollo Nonexistent 9f8a",
            ask_model=lambda q, ctx: pytest.fail("ask_model must not be called"),
        )
        print("LIVE_ABSTAIN:", abstained.status, abstained.text)
        assert abstained.status == "abstain"
