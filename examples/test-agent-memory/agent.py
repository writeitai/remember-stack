"""Memory-backed assistant helpers with explicit entity, span, and abstention checks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
from typing import Literal
from uuid import UUID

import remember
from remember.models import EntityCandidate
from remember.models import Envelope
from remember.models import EvidenceResult
from remember.models import Negative
from remember.models import NegativeKind

AskModel = Callable[[str, str], str]

SYSTEM_PROMPT = """\
You answer only from the memory context provided in the user message.
Do not fill gaps from general knowledge.

- Cite every factual statement with bracketed IDs from the context, such as [C1].
- If the memory says nothing is known, say so instead of guessing.
- If two facts contradict each other, state both sides with their citations.
"""


@dataclass(frozen=True)
class EntityResolution:
    """Outcome of resolving an optional focus entity before querying facts."""

    status: Literal["resolved", "ambiguous", "abstain"]
    message: str = ""
    entity: EntityCandidate | None = None
    candidates: tuple[EntityCandidate, ...] = ()
    negative: Negative | None = None


@dataclass(frozen=True)
class CitationCheck:
    """Verification result for cited IDs and character spans against source chunks."""

    ok: bool
    used_ids: tuple[str, ...]
    invented_ids: tuple[str, ...]
    span_mismatches: tuple[str, ...]


@dataclass(frozen=True)
class AgentReply:
    """Structured response returned by the memory-backed agent."""

    status: Literal["answered", "ambiguous", "abstain", "citation_error"]
    text: str
    candidates: tuple[EntityCandidate, ...] = ()
    negative: Negative | None = None
    citation_check: CitationCheck | None = None


def resolve_focus_entity(
    client: remember.Client, *, name: str, context_entity_ids: tuple[UUID, ...] = ()
) -> EntityResolution:
    """Resolve one entity name and stop if zero or multiple candidates match."""
    envelope = (
        client.resolve(name=name, context_entity_ids=context_entity_ids)
        if context_entity_ids
        else client.resolve_entity(name)
    )
    if envelope.negative is not None:
        return EntityResolution(
            status="abstain",
            message=_format_negative(envelope.negative, subject=name),
            negative=envelope.negative,
        )
    if not envelope.entities:
        return EntityResolution(
            status="abstain", message=f'No entity found matching "{name}".'
        )
    if len(envelope.entities) == 1:
        return EntityResolution(status="resolved", entity=envelope.entities[0])
    lines = [f'More than one entity matches "{name}". Choose one:']
    for candidate in envelope.entities:
        lines.append(
            f"  - {candidate.canonical_name} ({candidate.tier}, id={candidate.entity_id})"
        )
    return EntityResolution(
        status="ambiguous", message="\n".join(lines), candidates=envelope.entities
    )


def build_context(envelope: Envelope) -> tuple[str, dict[str, EvidenceResult]]:
    """Render facts and supporting claims with short citation keys (`C1`, `C2`, ...)."""
    citations: dict[str, EvidenceResult] = {}

    def register_claim(claim: EvidenceResult) -> str:
        for existing_key, existing_claim in citations.items():
            if existing_claim.claim_id == claim.claim_id:
                return existing_key
        key = f"C{len(citations) + 1}"
        citations[key] = claim
        return key

    claims_by_id = {claim.claim_id: claim for claim in envelope.evidence}
    lines = ["## Facts"]
    for fact in envelope.facts:
        refs = [
            register_claim(claims_by_id[link.claim_id])
            for link in envelope.fact_evidence
            if link.fact_id == fact.fact_id and link.claim_id in claims_by_id
        ]
        if not refs:
            continue
        notes: list[str] = []
        if fact.contradiction is not None:
            rivals = "; ".join(m.label for m in fact.contradiction.co_members)
            notes.append(f"contradicted by: {rivals}")
        if fact.support == "withdrawn":
            notes.append("support withdrawn")
        extra = f" ({'; '.join(notes)})" if notes else ""
        lines.append(f"- {fact.label}{extra} [{', '.join(refs)}]")

    if envelope.truncation is not None and envelope.truncation.truncated:
        lines.append("(Results truncated; the answer may be incomplete.)")

    lines.append("")
    lines.append("## Sources")
    for key, claim in citations.items():
        title = claim.document_title or str(claim.doc_id)
        lines.append(f'- [{key}] {title}: "{claim.source_span}"')

    return "\n".join(lines), citations


def verify_citations(
    client: remember.Client, *, reply: str, citations: dict[str, EvidenceResult]
) -> CitationCheck:
    """Verify every bracketed citation ID exists and its character span matches chunk text."""
    seen: set[str] = set()
    used_ids: list[str] = []
    for match in re.findall(r"\[(C\d+)\]", reply):
        if match not in seen:
            seen.add(match)
            used_ids.append(match)
    used_ids.sort(key=lambda key: int(key[1:]))

    invented = [cid for cid in used_ids if cid not in citations]
    mismatches: list[str] = []
    chunk_cache: dict[UUID, Envelope] = {}

    for cid in used_ids:
        claim = citations.get(cid)
        if claim is None:
            continue
        if claim.chunk_id not in chunk_cache:
            chunk_cache[claim.chunk_id] = client.adjacent_chunks(
                chunk_id=claim.chunk_id, window=1
            )
        around = chunk_cache[claim.chunk_id]
        chunks_by_id = {chunk.chunk_id: chunk for chunk in around.chunks}
        target_chunk = chunks_by_id.get(claim.chunk_id)
        if target_chunk is None:
            mismatches.append(f"{cid}: missing chunk {claim.chunk_id}")
            continue
        if not (
            target_chunk.char_start
            <= claim.char_start
            < claim.char_end
            <= target_chunk.char_end
        ):
            mismatches.append(
                f"{cid}: span [{claim.char_start}:{claim.char_end}] outside chunk"
                f" [{target_chunk.char_start}:{target_chunk.char_end}]"
            )
            continue
        rel_start = claim.char_start - target_chunk.char_start
        rel_end = claim.char_end - target_chunk.char_start
        actual_text = target_chunk.chunk_text[rel_start:rel_end]
        if actual_text != claim.source_span:
            mismatches.append(
                f"{cid}: chunk slice {actual_text!r} != source_span {claim.source_span!r}"
            )

    return CitationCheck(
        ok=not invented and not mismatches and bool(used_ids),
        used_ids=tuple(used_ids),
        invented_ids=tuple(invented),
        span_mismatches=tuple(mismatches),
    )


def answer_question(
    client: remember.Client,
    *,
    question: str,
    ask_model: AskModel,
    focus_name: str | None = None,
    context_entity_ids: tuple[UUID, ...] = (),
) -> AgentReply:
    """Resolve optional focus entity, query facts, abstain on empty evidence, and verify spans."""
    entity_ids: tuple[UUID, ...] | None = None
    if focus_name is not None:
        resolution = resolve_focus_entity(
            client, name=focus_name, context_entity_ids=context_entity_ids
        )
        if resolution.status != "resolved" or resolution.entity is None:
            reply_status: Literal["ambiguous", "abstain"] = (
                "ambiguous" if resolution.status == "ambiguous" else "abstain"
            )
            return AgentReply(
                status=reply_status,
                text=resolution.message,
                candidates=resolution.candidates,
                negative=resolution.negative,
            )
        entity_ids = (resolution.entity.entity_id,)

    envelope = client.facts_context(question, entity_ids=entity_ids)
    if envelope.negative is not None:
        return AgentReply(
            status="abstain",
            text=_format_negative(envelope.negative, subject=question),
            negative=envelope.negative,
        )
    if not envelope.facts:
        return AgentReply(
            status="abstain", text="Memory holds no facts matching this question."
        )

    context, citations = build_context(envelope)
    if not citations:
        return AgentReply(
            status="abstain",
            text="Facts were returned without supporting source passages; abstaining.",
        )

    reply = ask_model(question, context)
    check = verify_citations(client, reply=reply, citations=citations)
    if not check.ok:
        return AgentReply(status="citation_error", text=reply, citation_check=check)

    source_lines = ["", "Sources:"]
    for cid in check.used_ids:
        claim = citations[cid]
        title = claim.document_title or str(claim.doc_id)
        source_lines.append(
            f'  [{cid}] {title} ({claim.char_start}:{claim.char_end}): "{claim.source_span}"'
        )
    return AgentReply(
        status="answered", text=reply + "\n".join(source_lines), citation_check=check
    )


def _format_negative(negative: Negative, *, subject: str) -> str:
    """Format a typed negative signal into an explicit abstention message."""
    if negative.kind is NegativeKind.UNKNOWN_ENTITY:
        return f'Memory does not recognize "{subject}": {negative.explanation}'
    if negative.kind is NegativeKind.KNOWN_EMPTY:
        return f'Nothing is recorded for "{subject}": {negative.explanation}'
    hint = f" Workaround: {negative.workaround}" if negative.workaround else ""
    return f"Could not complete the memory lookup: {negative.explanation}.{hint}"
