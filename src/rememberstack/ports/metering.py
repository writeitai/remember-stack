"""Provider-neutral port for managed ingest admission and terminal receipts."""

from typing import Protocol

from rememberstack.model.metering import MeasurementReceipt
from rememberstack.model.metering import MeterAdmissionResult
from rememberstack.model.metering import OutcomeReceipt
from rememberstack.model.metering import ProviderCostAttestation


class MeterReceiptPort(Protocol):
    """Deliver content-free receipts to a commercial authority."""

    def admit_measurement(
        self, *, measurement: MeasurementReceipt
    ) -> MeterAdmissionResult:
        """Return the stable two-hold admission decision for a measurement."""
        ...

    def acknowledge_outcome(self, *, outcome: OutcomeReceipt) -> None:
        """Acknowledge a terminal outcome or raise so it remains replayable."""
        ...


class ProviderCostReceiptPort(MeterReceiptPort, Protocol):
    """Meter receipt port with support for closed provider cost evidence."""

    def acknowledge_provider_cost(self, *, evidence: ProviderCostAttestation) -> None:
        """Deliver the immutable proof after the matching outcome was accepted."""
        ...
