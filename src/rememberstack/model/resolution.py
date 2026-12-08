"""ER cascade values (D17/D95/D167): candidates, thresholds and recognition errors.

Block-loose / decide-tight: T0/T1/T2 generate candidates and never accept;
T3 may accept one profiled candidate and one Jev T4 Choice decides the
residue. One global threshold set is golden-set measured and versioned in
`resolver_versions` — never committed as an unmeasured constant.
"""

from datetime import datetime
from typing import Annotated
from typing import Final
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from rememberstack.model.model_provider import ProviderCallError
from rememberstack.model.model_provider import ProviderCallUsage

_NonEmpty = Annotated[str, Field(min_length=1)]
_Unit = Annotated[float, Field(ge=-1.0, le=1.0)]
_Probability = Annotated[float, Field(ge=0.0, le=1.0)]

T4_MATCH_ACCEPT: Final = 0.50
"""The calibrated T4 match bar (§3.4, ``benchmarks/d167.md``).

Measured for Jev ``jev-1.14`` on recognition question
``recognition-t4-2026.12a`` (``spine/recognition_question.py``); a change to
either needs a new calibration record and resolver generation.
"""

T4_RELEASE: Final = "jev-1.14"
"""The route-independent Jev release recognition's T4 is calibrated against.

The same release D166's identity job pins by default; the adapter maps it to
its route's wire id. Changing it is a new resolver generation and a new
calibration (identity design §3.2).
"""


class ResolutionCandidate(BaseModel):
    """One blocked candidate: which tier surfaced it and its scores."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entity_id: UUID
    canonical_name: _NonEmpty
    blocking_tier: _NonEmpty  # T0 | T1 | T2
    aliases: tuple[str, ...] = ()
    trigram_score: float | None = None
    embedding_score: _Unit | None = None
    profile_summary: str | None = None
    salient_facts: tuple[str, ...] = ()

    @property
    def has_profile_evidence(self) -> bool:
        """A non-empty profile description or at least one salient fact (§3.1)."""
        return bool((self.profile_summary or "").strip()) or any(
            fact.strip() for fact in self.salient_facts
        )


class ResolutionThresholds(BaseModel):
    """The global decision bands (starting points to measure, D22/D96/D167).

    T3 cosine >= ``t3_accept`` may match a sole candidate with a current
    profile. T4 commits a match only when Jev chooses a selectable candidate
    with probability >= ``t4_match_accept``. Every other answer mints in the
    ordinary cascade and commits the default when the document already has
    several entities for the name (D171).
    Recognition never rejects on a low cosine: ``t3_reject`` is only the query
    surface's candidate floor. Blocking remains a recall ceiling, never a
    verdict.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    t3_accept: _Unit = 0.88
    t3_reject: _Unit = 0.60
    t4_match_accept: _Probability = T4_MATCH_ACCEPT


class ResolverConfig(BaseModel):
    """The versioned cascade configuration (`resolver_versions` row shape)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    resolver_version: _NonEmpty
    trigram_floor: Annotated[float, Field(ge=0.0, le=1.0)] = 0.3
    blocking_limit: Annotated[int, Field(ge=1)] = 10
    thresholds: ResolutionThresholds = ResolutionThresholds()
    t4_release: _NonEmpty = T4_RELEASE


class RecognitionCoordinate(BaseModel):
    """Where one recognized reference sits in a published normalization (§3.3.4).

    With it the resolver derives a deterministic mention id and returns an
    already-committed decision for the same reference instead of recognizing
    it twice. ``normalized_at`` is the ``created_at`` of the claim's
    ``normalization_outputs`` row, which bounds the lookup's partitions.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    normalizer_version: _NonEmpty
    output_coordinate: _NonEmpty
    normalized_at: datetime


class RecognitionJevUnavailableError(ProviderCallError):
    """Recognition's Jev route is out, or does not serve the pinned release.

    The normalize work item takes dependency backoff and keeps its claim and
    normalization output; ``code`` is D166's ``jev_model_unknown`` or
    ``jev_unavailable`` vocabulary.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str,
        usage: ProviderCallUsage | None,
        status_code: int | None,
    ) -> None:
        """Keep the original call's usage and HTTP status."""
        super().__init__(message, usage=usage, status_code=status_code)
        self.code = code


class RecognitionJevRefusedError(ProviderCallError):
    """Jev refused this recognition request's content (400/413/422).

    Non-retryable: the normalize work item fails visibly to the DLQ and is
    replayable once the cause is fixed. Never turned into a mint.
    """

    code: Final = "recognition_jev_refused"

    def __init__(
        self, message: str, *, usage: ProviderCallUsage | None, status_code: int | None
    ) -> None:
        """Keep the HTTP status, and the call's usage when nothing metered it."""
        super().__init__(message, usage=usage, status_code=status_code)
