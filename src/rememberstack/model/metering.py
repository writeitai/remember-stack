"""Content-free managed-ingest receipts and admission results.

The open-source engine owns classification and native measurement.  A managed
control plane may approve the bounded work, but it never receives source bytes,
text, names, hashes, or source locators through this contract.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator
from pydantic import SecretStr

from remember.models import ProcessingLevel
from rememberstack.model.provider_cost import SupplierTariff

METER_MEASUREMENT_V4 = "rememberstack.ingest_measurement.v4"
METER_UPGRADE_MEASUREMENT_V1 = "rememberstack.layer_upgrade_measurement.v1"
METER_OUTCOME_V4 = "rememberstack.document_version_outcome.v4"
METER_COST_V1 = "rememberstack.processed_input_cost.v1"

MeasurementScope = Literal["ingest", "layer_upgrade"]
"""Whether a measurement authorizes initial ingest or a one-way layer upgrade."""

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]

CostClass = Literal["doc-text", "doc-scan", "image", "audio", "video"]
"""A processed-input cost class: what kind of work one source version needs."""

EvidenceUnit = Literal["normalized_character", "page", "image", "millisecond"]
"""The integer unit a cost class is measured in."""

EVIDENCE_UNIT: dict[str, EvidenceUnit] = {
    "doc-text": "normalized_character",
    "doc-scan": "page",
    "image": "image",
    "audio": "millisecond",
    "video": "millisecond",
}
"""Each cost class has exactly one evidence unit."""


class ManagedIngestMeasurement(BaseModel):
    """The generic v3 receipt for one source version, sent before costly work.

    It names what was measured (``cost_class``, an integer ``native_quantity``
    in ``unit``) and nothing about the content: no bytes, text, name, hash or
    locator. Only primary sources exist: the engine extracts no automatic
    children, so there is no parent link.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    contract_version: Literal["rememberstack.ingest_measurement.v3"] = (
        "rememberstack.ingest_measurement.v3"
    )
    role: Literal["primary"] = "primary"
    measurement_id: UUID
    ingest_attempt_id: str = Field(min_length=1, max_length=128)
    org_id: UUID
    project_id: UUID
    deployment_id: UUID
    opaque_lineage_id: str = Field(min_length=1, max_length=128)
    opaque_source_version_id: str = Field(min_length=1, max_length=128)
    format_family: str = Field(min_length=1, max_length=64)
    cost_class: CostClass
    native_quantity: int = Field(ge=0)
    unit: EvidenceUnit
    canonical_source_bytes: int = Field(ge=0)
    classifier_version: str = Field(min_length=1, max_length=128)
    measurement_algorithm_version: str = Field(min_length=1, max_length=128)
    processing_profile_id: str = Field(min_length=1, max_length=128)
    measured_at: datetime

    @model_validator(mode="after")
    def unit_matches_cost_class(self) -> ManagedIngestMeasurement:
        """Require the class's own unit and real evidence for non-text classes."""
        if EVIDENCE_UNIT[self.cost_class] != self.unit:
            raise ValueError("unit does not match cost_class")
        if self.cost_class != "doc-text" and self.native_quantity < 1:
            raise ValueError("native_quantity must be positive for this cost_class")
        return self


class ManagedDocumentVersionOutcome(BaseModel):
    """The v3 terminal receipt replayed until the control plane acknowledges it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    contract_version: Literal["rememberstack.document_version_outcome.v3"] = (
        "rememberstack.document_version_outcome.v3"
    )
    measurement_id: UUID
    document_version_id: str | None = Field(default=None, max_length=128)
    outcome: Literal["succeeded", "failed"]
    completed_at: datetime
    reason_code: str | None = Field(default=None, max_length=64)
    profile_complete: bool
    version_commit_sequence: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def successful_append_is_complete(self) -> ManagedDocumentVersionOutcome:
        """Require the immutable version evidence that makes success billable."""
        if self.outcome == "succeeded" and (
            not self.document_version_id
            or not self.profile_complete
            or self.version_commit_sequence is None
        ):
            raise ValueError(
                "succeeded outcome requires version, completeness, and sequence"
            )
        return self


class ManagedTokenOperands(BaseModel):
    """Pinned converter and exact or ceiling-based count evidence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    converter_version: str = Field(min_length=1, max_length=256)
    tokenizer_version: str = Field(min_length=1, max_length=128)
    normalizer_version: str = Field(min_length=1, max_length=128)
    encoder_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    measured_tokens: int | None = Field(default=None, ge=0, strict=True)
    source_unit: Literal["page"] | None = None
    source_quantity: int | None = Field(default=None, ge=1, strict=True)
    max_tokens: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def exclusive_operands(self) -> ManagedTokenOperands:
        """Require exact text or a complete PDF source quantity and ceiling."""
        native = (self.source_unit, self.source_quantity, self.max_tokens)
        if self.measured_tokens is None:
            if any(value is None for value in native):
                raise ValueError("a ceiling requires its source unit and quantity")
        elif any(value is not None for value in native):
            raise ValueError("exact tokens and a ceiling are mutually exclusive")
        return self


class ManagedIngestMeasurementV4(ManagedTokenOperands):
    """Content-free v4 measurement for a single primary source version."""

    contract_version: Literal["rememberstack.ingest_measurement.v4"] = (
        METER_MEASUREMENT_V4
    )
    role: Literal["primary"] = "primary"
    measurement_id: UUID
    ingest_attempt_id: str = Field(min_length=1, max_length=128)
    org_id: UUID
    project_id: UUID
    deployment_id: UUID
    opaque_lineage_id: str = Field(min_length=1, max_length=128)
    opaque_source_version_id: str = Field(min_length=1, max_length=128)
    format_family: str = Field(min_length=1, max_length=64)
    cost_class: Literal["doc-text", "doc-scan"]
    canonical_source_bytes: int = Field(ge=0, strict=True)
    classifier_version: str = Field(min_length=1, max_length=128)
    measurement_algorithm_version: str = Field(min_length=1, max_length=128)
    processing_profile_id: str = Field(min_length=1, max_length=128)
    measured_at: AwareDatetime

    @model_validator(mode="after")
    def operands_match_class(self) -> ManagedIngestMeasurementV4:
        """Only a locally read text source can offer exact tokens at admission."""
        if (self.cost_class == "doc-text") != (self.measured_tokens is not None):
            raise ValueError("token operands do not match cost_class")
        return self

    def matches_conversion(
        self, *, final_tokens: int | None, completed_pages: int | None
    ) -> bool:
        """Check the complete conversion count against both frozen operands."""
        if final_tokens is None or final_tokens < 0:
            return False
        if self.measured_tokens is not None:
            return final_tokens == self.measured_tokens and completed_pages is None
        assert self.max_tokens is not None
        return (
            completed_pages == self.source_quantity and final_tokens <= self.max_tokens
        )


class ManagedDocumentVersionOutcomeV4(BaseModel):
    """Terminal result tied to the immutable v4 measurement, including completeness."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    contract_version: Literal["rememberstack.document_version_outcome.v4"] = (
        METER_OUTCOME_V4
    )
    measurement_id: UUID
    measurement_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    document_version_id: str | None = Field(default=None, max_length=128)
    outcome: Literal["succeeded", "failed"]
    completed_at: AwareDatetime
    reason_code: str | None = Field(default=None, max_length=64)
    profile_complete: bool
    version_commit_sequence: int | None = Field(default=None, ge=0, strict=True)
    final_tokens: int | None = Field(default=None, ge=0, strict=True)
    completed_pages: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def outcome_matches_evidence(self) -> ManagedDocumentVersionOutcomeV4:
        """Require complete committed success or a bounded failure reason."""
        if self.outcome == "succeeded":
            if (
                not self.document_version_id
                or not self.profile_complete
                or self.version_commit_sequence is None
                or self.final_tokens is None
                or self.reason_code is not None
            ):
                raise ValueError(
                    "v4 success requires version, completeness, and tokens"
                )
        elif (
            not self.reason_code
            or self.profile_complete
            or self.version_commit_sequence is not None
            or self.final_tokens is not None
            or self.completed_pages is not None
        ):
            raise ValueError("v4 failure requires a reason and no success evidence")
        return self


class ManagedLayerUpgradeMeasurementV1(ManagedTokenOperands):
    """Content-free measurement authorizing a one-way sources-to-full upgrade (D184)."""

    contract_version: Literal["rememberstack.layer_upgrade_measurement.v1"] = (
        METER_UPGRADE_MEASUREMENT_V1
    )
    role: Literal["layer_upgrade"] = "layer_upgrade"
    measurement_id: UUID
    upgrade_request_id: UUID
    parent_measurement_id: UUID
    parent_measurement_digest: Digest
    parent_outcome_digest: Digest
    ingest_attempt_id: str = Field(min_length=1, max_length=128)
    org_id: UUID
    project_id: UUID
    deployment_id: UUID
    opaque_lineage_id: str = Field(min_length=1, max_length=128)
    opaque_source_version_id: str = Field(min_length=1, max_length=128)
    format_family: str = Field(min_length=1, max_length=64)
    cost_class: Literal["doc-text", "doc-scan"]
    canonical_source_bytes: int = Field(ge=0, strict=True)
    classifier_version: str = Field(min_length=1, max_length=128)
    measurement_algorithm_version: str = Field(min_length=1, max_length=128)
    processing_profile_id: str = Field(min_length=1, max_length=256)
    from_layers: tuple[Literal["sources"], ...] = ("sources",)
    target_layers: tuple[Literal["claims", "facts"], ...] = ("claims", "facts")
    measured_at: AwareDatetime

    @model_validator(mode="after")
    def validate_upgrade_contract(self) -> ManagedLayerUpgradeMeasurementV1:
        """Bind one-way sources-to-full scope and operands to the closed parent."""
        if (self.cost_class == "doc-text") != (self.measured_tokens is not None):
            raise ValueError("token operands do not match cost_class")
        if self.measurement_id == self.parent_measurement_id:
            raise ValueError("upgrade measurement_id must differ from parent")
        if self.from_layers != ("sources",):
            raise ValueError("layer upgrade must start from sources")
        if self.target_layers != ("claims", "facts"):
            raise ValueError("layer upgrade must target claims and facts")
        if not self.processing_profile_id.endswith(f":{self.cost_class}-standard-v1"):
            raise ValueError(
                "layer upgrade profile must target the cost_class standard profile"
            )
        return self

    def matches_conversion(
        self, *, final_tokens: int | None, completed_pages: int | None
    ) -> bool:
        """Verify the inherited conversion proof against frozen token operands."""
        if final_tokens is None or final_tokens < 0:
            return False
        if self.measured_tokens is not None:
            return final_tokens == self.measured_tokens and completed_pages is None
        assert self.max_tokens is not None
        return (
            completed_pages == self.source_quantity and final_tokens <= self.max_tokens
        )


TokenMeasurementReceipt = ManagedIngestMeasurementV4 | ManagedLayerUpgradeMeasurementV1
MeasurementReceipt = (
    ManagedIngestMeasurement
    | ManagedIngestMeasurementV4
    | ManagedLayerUpgradeMeasurementV1
)
OutcomeReceipt = ManagedDocumentVersionOutcome | ManagedDocumentVersionOutcomeV4


def parse_token_measurement(*, raw: object) -> TokenMeasurementReceipt:
    """Parse either a v4 ingest measurement or a v1 layer-upgrade measurement."""
    if isinstance(raw, (ManagedIngestMeasurementV4, ManagedLayerUpgradeMeasurementV1)):
        return raw
    if isinstance(raw, (bytes, str)):
        import json

        parsed = json.loads(raw)
    else:
        parsed = raw
    if isinstance(parsed, dict) and parsed.get("contract_version") == (
        METER_UPGRADE_MEASUREMENT_V1
    ):
        return ManagedLayerUpgradeMeasurementV1.model_validate(parsed)
    return ManagedIngestMeasurementV4.model_validate(parsed)


class ProviderCostAttestation(BaseModel):
    """Content-free proof of the closed provider ledger for a v4 success."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    contract_version: Literal["rememberstack.processed_input_cost.v1"] = METER_COST_V1
    org_id: UUID
    project_id: UUID
    deployment_id: UUID
    measurement_id: UUID
    measurement_digest: Digest
    ingest_attempt_id: str = Field(min_length=1, max_length=128)
    quote_id: UUID
    quote_digest: Digest
    document_version_id: str = Field(min_length=1, max_length=128)
    outcome_digest: Digest
    call_count: int = Field(ge=0, le=2**31 - 1, strict=True)
    provider_cost_usd: str = Field(
        pattern=r"^(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{0,17}[1-9])?$", max_length=31
    )
    supplier_tariff_digests: tuple[Digest, ...] = Field(max_length=32)
    ledger_digest: Digest

    @model_validator(mode="after")
    def validate_closed_cost(self) -> ProviderCostAttestation:
        """Check the closed-cost invariants shared with the receiver."""
        if self.call_count == 0 and (
            self.provider_cost_usd != "0" or self.supplier_tariff_digests
        ):
            raise ValueError("a zero-call attestation has zero cost and no tariff")
        if (
            tuple(sorted(set(self.supplier_tariff_digests)))
            != self.supplier_tariff_digests
        ):
            raise ValueError("tariff digests must be sorted and distinct")
        return self


class ManagedMeasurementDraft(BaseModel):
    """One source version's measurement before the spine assigns opaque IDs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    measurement_id: UUID
    ingest_attempt_id: str = Field(min_length=1, max_length=128)
    org_id: UUID
    project_id: UUID
    format_family: str = Field(min_length=1, max_length=64)
    cost_class: CostClass
    native_quantity: int = Field(ge=0)
    canonical_source_bytes: int = Field(ge=0)
    classifier_version: str = Field(min_length=1, max_length=128)
    measurement_algorithm_version: str = Field(min_length=1, max_length=128)
    processing_profile_id: str = Field(min_length=1, max_length=128)
    measured_at: datetime
    identity_key: SecretStr = Field(exclude=True)
    token_operands: ManagedTokenOperands | None = None
    provider_cost_tariffs: tuple[SupplierTariff, ...] | None = None
    provider_dispatch_profile: Digest | None = None


class ManagedPdfMeterProfile(BaseModel):
    """Fleet-selected finite source and output ceilings for a D123 PDF profile."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    max_source_bytes: int = Field(ge=1, le=2**31 - 1)
    max_pages: int = Field(ge=1, le=10_000)
    max_tokens_per_page: int = Field(ge=1, le=200_000)
    max_ocr_response_bytes: int = Field(ge=1, le=100_000_000)


class ManagedMeterScope(BaseModel):
    """Commercial scope configured by the managed fleet, never by a caller."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    org_id: UUID
    project_id: UUID
    identity_key: SecretStr
    pdf_token_profile: ManagedPdfMeterProfile | None = None
    provider_cost_tariffs: tuple[SupplierTariff, ...] | None = None
    provider_dispatch_profile: Digest | None = None
    default_processing: ProcessingLevel | None = None
    allow_storage_only: bool = False


class ManagedDispatchAuthorization(BaseModel):
    """UMC's authenticated approval for the continued quote and exact measurement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    quote_id: UUID
    quote_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    measurement_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    dispatch_expires_at: AwareDatetime


class ManagedPendingProcessingQuote(BaseModel):
    """An uncontinued quote issued against one exact canonical v4 receipt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    quote_id: UUID
    quote_digest: Digest
    measurement_digest: Digest
    quote_sequence: int = Field(strict=True, gt=0, le=2**63 - 1)
    expires_at: AwareDatetime


class ManagedRetiredProcessingQuote(BaseModel):
    """A continued quote that can no longer be offered for this receipt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    quote_id: UUID
    measurement_digest: Digest
    quote_sequence: int = Field(strict=True, gt=0, le=2**63 - 1)


class ManagedConversionEvidence(BaseModel):
    """Numbers from complete canonical conversion, committed with its representation."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    measurement_id: UUID
    final_tokens: int = Field(ge=0)
    completed_pages: int | None = Field(default=None, ge=1)


class MeterAdmissionResult(BaseModel):
    """A stable control-plane decision for one measurement receipt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: Literal["approved", "parked"]
    reason_code: str | None = Field(default=None, max_length=64)
    processing_hold_id: UUID | None = None
    storage_growth_hold_id: UUID | None = None
    dispatch_authorization: ManagedDispatchAuthorization | None = None
    pending_processing_quote: ManagedPendingProcessingQuote | None = None
    retired_processing_quote: ManagedRetiredProcessingQuote | None = None

    @model_validator(mode="after")
    def decision_has_exact_hold_shape(self) -> MeterAdmissionResult:
        """Require two holds only for approval and forbid them otherwise."""
        if self.decision == "approved" and (
            self.processing_hold_id is None or self.storage_growth_hold_id is None
        ):
            raise ValueError("approved admission requires both holds")
        if self.decision != "approved" and (
            self.processing_hold_id is not None
            or self.storage_growth_hold_id is not None
            or self.dispatch_authorization is not None
        ):
            raise ValueError("non-approved admission must not carry holds")
        if self.pending_processing_quote is not None and (
            self.decision != "parked" or self.reason_code != "quote_acceptance_required"
        ):
            raise ValueError("a pending quote requires a parked continuation decision")
        if self.retired_processing_quote is not None and (
            self.decision != "parked"
            or self.reason_code == "quote_acceptance_required"
            or self.pending_processing_quote is not None
        ):
            raise ValueError("a retired quote requires a parked refusal")
        return self


class MeterReceiptError(RuntimeError):
    """Base class for content-free managed receipt delivery failures."""


class MeterReceiptUnavailable(MeterReceiptError):
    """The control plane could not return an authoritative decision."""


class MeterReceiptUnauthorized(MeterReceiptUnavailable):
    """The producer credential was rejected and requires fleet reconciliation."""


class MeterReceiptAwaitingCustody(MeterReceiptUnavailable):
    """The receiver needs the measurement before it can accept this outcome."""


class MeterReceiptConflict(MeterReceiptError):
    """The control plane rejected a changed or contradictory stable identity."""
