"""D67 queue-route snapshots and the binding Postgres stage/lane vocabulary."""

from datetime import datetime
from datetime import timedelta
from enum import StrEnum
from typing import Annotated
from typing import TypeAlias
from uuid import UUID

from pydantic import AfterValidator
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field


class PipelineStage(StrEnum):
    """Exact values of the binding Postgres ``pipeline_stage`` enum."""

    INGEST = "ingest"
    CONVERT = "convert"
    STRUCTURE = "structure"
    CROSSREF = "crossref"
    CHUNK = "chunk"
    EMBED_CHUNK = "embed_chunk"
    EXTRACT_CLAIMS = "extract_claims"
    EMBED_CLAIM = "embed_claim"
    GROUND_CLAIMS = "ground_claims"
    RESOLVE_ENTITIES = "resolve_entities"
    NORMALIZE_RELATIONS = "normalize_relations"
    ADJUDICATE_SUPERSESSION = "adjudicate_supersession"
    ADJUDICATE_OBSERVATIONS = "adjudicate_observations"
    EMBED_RELATION = "embed_relation"
    LABEL_RELATION = "label_relation"
    EMBED_OBSERVATION = "embed_observation"
    LABEL_OBSERVATION = "label_observation"
    REFRESH_PROFILE = "refresh_profile"
    COMPILE_KNOWLEDGE = "compile_knowledge"
    REFLECT_KNOWLEDGE = "reflect_knowledge"
    LINT_KNOWLEDGE = "lint_knowledge"
    RECONCILE = "reconcile"
    DISPATCH_KNOWLEDGE = "dispatch_knowledge"  # appended by WP-6.6
    FORGET = "forget"
    REVIEW_FACT_WINDOWS = "review_fact_windows"  # appended by D140 WP-ET.7
    PUBLISH_CORPUS = "publish_corpus"
    RECONCILE_CORPUS = "reconcile_corpus"
    CONVERGE_IDENTITIES = "converge_identities"  # appended by D166
    DISCARD_OBJECT = "discard_object"  # D165 durable discard
    RECONCILE_STORED_VALUES = "reconcile_stored_values"  # D181 / D180 §5.2.3


class ProcessingLane(StrEnum):
    """The two and only two lane values used by Plane-E work."""

    STEADY = "steady"
    BACKFILL = "backfill"


def _require_utc(value: datetime) -> datetime:
    """Require an aware datetime whose UTC offset is exactly zero."""
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("datetime must be timezone-aware UTC")
    return value


UTCDateTime: TypeAlias = Annotated[
    datetime, Field(strict=True), AfterValidator(_require_utc)
]


class QueueRoute(BaseModel):
    """Non-authoritative D67 physical-delivery route snapshot.

    The work row stores only ``stage`` and ``lane``; ``deployment_id`` is the
    database's own deployment (D182), so one adapter can route the
    announcements of several deployment contexts.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    deployment_id: UUID
    stage: PipelineStage
    lane: ProcessingLane | None
