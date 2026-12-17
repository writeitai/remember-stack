"""D143 processing layers: the configuration a deployment runs with.

A deployment processes three layers — sources, claims and facts. Sources is
always on; claims and facts can be switched off by the profile settings that
``setup`` writes to ``deployment_processing_layers``. A deployment without that
row is *unconfigured*: both layers are on and every code path is the one that
existed before D143.
"""

from typing import Final
from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict

from remember.models import ProcessingLayer
from remember.models import ProcessingLevel
from rememberstack.model.queue import PipelineStage

_STANDARD_PROFILE: Final = "standard"
"""A version processed by all three layers."""

_CLAIMS_PROFILE: Final = "claims"
"""A version processed by sources and claims only."""

_SOURCES_PROFILE: Final = "sources"
"""A version processed by sources only."""


SwitchableLayer = Literal[ProcessingLayer.CLAIMS, ProcessingLayer.FACTS]


class LayerConfiguration(BaseModel):
    """Which layers a deployment processes and serves.

    ``configured`` is true once ``setup`` has written a configuration row; it
    selects the D143 boundary, ordering and guard paths. An unconfigured
    deployment has both layers enabled and takes today's paths everywhere.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    configured: bool
    claims_enabled: bool
    facts_enabled: bool

    def enabled(self, *, layer: ProcessingLayer) -> bool:
        """Whether the deployment processes and serves ``layer``."""
        if layer is ProcessingLayer.CLAIMS:
            return self.claims_enabled
        if layer is ProcessingLayer.FACTS:
            return self.facts_enabled
        return True

    @property
    def served(self) -> frozenset[ProcessingLayer]:
        """The layers retrieval may read: exactly the enabled ones."""
        return frozenset(
            layer for layer in ProcessingLayer if self.enabled(layer=layer)
        )

    def processing_profile_id(self, *, cost_class: str) -> str:
        """The managed-meter profile a version measured now is processed under.

        ``<cost class>-<layers>-v1``: the cost class says what kind of input
        it is, the layers what processing it receives (D143 §4.5).
        """
        if self.facts_enabled:
            layers = _STANDARD_PROFILE
        elif self.claims_enabled:
            layers = _CLAIMS_PROFILE
        else:
            layers = _SOURCES_PROFILE
        return f"{cost_class}-{layers}-v1"

    def allows_processing(self, *, processing: ProcessingLevel) -> bool:
        """Whether this deployment's layer ceiling permits ``processing`` (D185)."""
        if processing == "full":
            return self.claims_enabled and self.facts_enabled
        return True

    def default_processing_level(
        self, *, configured_default: ProcessingLevel | None = None
    ) -> ProcessingLevel:
        """Resolve the default processing level for new uploads (D185)."""
        if configured_default is not None:
            return configured_default
        if self.claims_enabled and self.facts_enabled:
            return "full"
        return "sources"

    def supported_processing_levels(
        self, *, allow_files_only: bool
    ) -> tuple[ProcessingLevel, ...]:
        """Ordered per-file processing levels accepted under this ceiling (D185)."""
        levels: list[ProcessingLevel] = []
        if allow_files_only:
            levels.append("files_only")
        levels.append("sources")
        if self.claims_enabled and self.facts_enabled:
            levels.append("full")
        return tuple(levels)


UNCONFIGURED: Final = LayerConfiguration(
    configured=False, claims_enabled=True, facts_enabled=True
)
"""The configuration of a deployment that has no configuration row."""


def processing_level_layers(
    *, processing: ProcessingLevel
) -> frozenset[ProcessingLayer]:
    """The processing layers authorized by an explicit D185 level."""
    if processing == "files_only":
        return frozenset()
    if processing == "sources":
        return frozenset({ProcessingLayer.SOURCES})
    return frozenset(ProcessingLayer)


def profile_layers(*, processing_profile_id: str) -> frozenset[ProcessingLayer]:
    """The layers a measured processing profile requires (D143 §4.5)."""
    if processing_profile_id.endswith(f"-{_SOURCES_PROFILE}-v1"):
        return frozenset({ProcessingLayer.SOURCES})
    if processing_profile_id.endswith(f"-{_CLAIMS_PROFILE}-v1"):
        return frozenset({ProcessingLayer.SOURCES, ProcessingLayer.CLAIMS})
    return frozenset(ProcessingLayer)


def processing_stage_layer(
    *, stage: PipelineStage, facts_expected: bool
) -> ProcessingLayer:
    """The processing layer an expected per-version stage belongs to (D143 §2).

    ``reconcile`` belongs to facts when facts are expected (the full
    reconcile) and to claims otherwise (either reconcile satisfies it).
    """
    if stage in _CLAIMS_STAGES:
        return ProcessingLayer.CLAIMS
    if stage is PipelineStage.RECONCILE:
        return ProcessingLayer.FACTS if facts_expected else ProcessingLayer.CLAIMS
    if stage in _FACTS_STAGES:
        return ProcessingLayer.FACTS
    return ProcessingLayer.SOURCES


_CLAIMS_STAGES = frozenset(
    {
        PipelineStage.EXTRACT_CLAIMS,
        PipelineStage.GROUND_CLAIMS,
        PipelineStage.EMBED_CLAIM,
    }
)
_FACTS_STAGES = frozenset(
    {
        PipelineStage.NORMALIZE_RELATIONS,
        PipelineStage.ADJUDICATE_OBSERVATIONS,
        PipelineStage.ADJUDICATE_SUPERSESSION,
        PipelineStage.LABEL_RELATION,
        PipelineStage.REVIEW_FACT_WINDOWS,
    }
)


class LayerAdmission(BaseModel):
    """Which of a read's channels it may consult, and what it must disclose (§7.2).

    ``unconsulted`` holds the read's channels left out because the deployment
    does not serve them or the request excluded them; ``backfilling`` holds
    consulted layers whose backfill has not finished. A read with either set
    non-empty never reports an empty answer as ``known_empty``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    consulted: frozenset[ProcessingLayer]
    unconsulted: frozenset[ProcessingLayer] = frozenset()
    backfilling: frozenset[ProcessingLayer] = frozenset()
    partial: frozenset[ProcessingLayer] = frozenset()

    @property
    def complete(self) -> bool:
        """Every channel was consulted, none is backfilling, and coverage is not partial."""
        return not self.unconsulted and not self.backfilling and not self.partial

    def admits(self, *, layer: ProcessingLayer) -> bool:
        """Whether the read may consult ``layer``."""
        return layer in self.consulted

    def boundary_explanation(self) -> str:
        """Why an empty answer is a boundary rather than ``known_empty``."""
        parts: list[str] = []
        if self.unconsulted:
            names = ", ".join(sorted(layer.value for layer in self.unconsulted))
            parts.append(
                f"the {names} layer(s) were not consulted: this deployment does"
                " not process them, or the request excluded them"
            )
        if self.backfilling:
            names = ", ".join(sorted(layer.value for layer in self.backfilling))
            parts.append(
                f"the {names} layer(s) are still being backfilled, so older"
                " versions may not be covered yet"
            )
        if self.partial:
            names = ", ".join(sorted(layer.value for layer in self.partial))
            parts.append(
                f"only indexed files in the {names} layer(s) were searched;"
                " files saved at a lower processing level are not included"
            )
        return "; ".join(parts)


class LayerConfigurationError(ValueError):
    """A configured layer set the dependency order forbids (facts without claims)."""


class LayerUnavailableError(Exception):
    """A read needs a processing layer the deployment does not serve (HTTP 409)."""

    def __init__(self, *, layer: ProcessingLayer, message: str) -> None:
        """Keep the layer so every surface can name it."""
        super().__init__(message)
        self.layer = layer


class LayerSelectionError(ValueError):
    """A ``layers`` selection the read cannot honour (HTTP 422).

    Raised when the selection excludes every channel of the read, or excludes a
    layer that one of its arguments requires.
    """

    def __init__(self, *, layer: ProcessingLayer | None, message: str) -> None:
        """Keep the excluded layer when one is to blame."""
        super().__init__(message)
        self.layer = layer
