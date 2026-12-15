"""HTTP adapter for content-free managed ingest and outcome receipts."""

from __future__ import annotations

import asyncio

import httpx
from pydantic import SecretStr

from rememberstack.core.metering import canonical_cost_attestation
from rememberstack.core.metering import canonical_v4_receipt_bytes
from rememberstack.model.metering import ManagedDocumentVersionOutcome
from rememberstack.model.metering import ManagedDocumentVersionOutcomeV4
from rememberstack.model.metering import ManagedIngestMeasurement
from rememberstack.model.metering import ManagedIngestMeasurementV4
from rememberstack.model.metering import ManagedLayerUpgradeMeasurementV1
from rememberstack.model.metering import MeasurementReceipt
from rememberstack.model.metering import MeterAdmissionResult
from rememberstack.model.metering import MeterReceiptAwaitingCustody
from rememberstack.model.metering import MeterReceiptConflict
from rememberstack.model.metering import MeterReceiptUnauthorized
from rememberstack.model.metering import MeterReceiptUnavailable
from rememberstack.model.metering import OutcomeReceipt
from rememberstack.model.metering import ProviderCostAttestation


class ControlPlaneMeterReceipts:
    """Deliver immutable receipts with a deployment-scoped ``umc_mi_`` bearer."""

    def __init__(
        self,
        *,
        base_url: str,
        token: SecretStr,
        timeout_s: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Bind the meter-ingest root and single-show machine credential."""
        self._base_url = base_url.rstrip("/")
        self._authorization = f"Bearer {token.get_secret_value()}"
        self._timeout_s = timeout_s
        self._admission_transport = transport
        self._client = httpx.Client(timeout=timeout_s, transport=transport)

    def admit_measurement(
        self, *, measurement: MeasurementReceipt
    ) -> MeterAdmissionResult:
        """Post one canonical measurement and validate its stable decision."""
        body = self._post(path="/processed-input/measurements", receipt=measurement)
        try:
            return MeterAdmissionResult.model_validate(body)
        except ValueError as error:
            raise MeterReceiptUnavailable(
                "meter admission returned an invalid decision"
            ) from error

    def acknowledge_outcome(self, *, outcome: OutcomeReceipt) -> None:
        """Post one terminal receipt and require an explicit acknowledgement."""
        body = self._post(path="/processed-input/outcomes", receipt=outcome)
        if body.get("acknowledged") is not True:
            raise MeterReceiptUnavailable("meter outcome returned no acknowledgement")

    def acknowledge_provider_cost(self, *, evidence: ProviderCostAttestation) -> None:
        """Post the canonical cost attestation and require a custody ACK."""
        body = self._post_body(
            path="/processed-input/cost-attestations",
            content=canonical_cost_attestation(evidence=evidence),
        )
        if body.get("acknowledged") is not True:
            raise MeterReceiptUnavailable("meter cost returned no acknowledgement")

    def _post(
        self, *, path: str, receipt: MeasurementReceipt | OutcomeReceipt
    ) -> dict[str, object]:
        """Post an allowlisted receipt shape without logging request material."""
        if isinstance(
            receipt, (ManagedIngestMeasurementV4, ManagedLayerUpgradeMeasurementV1)
        ):
            loop = asyncio.new_event_loop()
            try:
                response = loop.run_until_complete(
                    self._post_admission(
                        content=canonical_v4_receipt_bytes(receipt=receipt)
                    )
                )
            except (TimeoutError, httpx.HTTPError) as error:
                raise MeterReceiptUnavailable("meter admission unavailable") from error
            finally:
                # The canceled request cannot resume on this loop. Close
                # without waiting for the OS resolver's executor to finish.
                loop.close()
            return self._response_json(response=response)
        legacy = isinstance(
            receipt, (ManagedIngestMeasurement, ManagedDocumentVersionOutcome)
        )
        return self._post_body(
            path=path,
            json_body=receipt.model_dump(mode="json") if legacy else None,
            content=None if legacy else canonical_v4_receipt_bytes(receipt=receipt),
            early_terminal=(
                isinstance(receipt, ManagedDocumentVersionOutcomeV4)
                and receipt.reason_code
                in {
                    "source_forgotten",
                    "source_archived",
                    "gap_discharged",
                    "upgrade_cancelled",
                    "pipeline_terminal_failure",
                }
                and receipt.document_version_id is None
            ),
        )

    async def _post_admission(self, *, content: bytes) -> httpx.Response:
        """Bound the entire network exchange while the source lock is held."""
        transport = self._admission_transport
        if transport is not None and not isinstance(
            transport, httpx.AsyncBaseTransport
        ):
            raise TypeError("v4 admission test transport must support async requests")
        async with (
            asyncio.timeout(self._timeout_s),
            httpx.AsyncClient(timeout=self._timeout_s, transport=transport) as client,
        ):
            return await client.post(
                f"{self._base_url}/processed-input/measurements",
                headers={
                    "Authorization": self._authorization,
                    "Content-Type": "application/json",
                    "X-Remember-Meter-Pending-Quote": "1",
                },
                content=content,
            )

    def _post_body(
        self,
        *,
        path: str,
        content: bytes | None,
        json_body: dict[str, object] | None = None,
        early_terminal: bool = False,
    ) -> dict[str, object]:
        try:
            response = self._client.post(
                f"{self._base_url}{path}",
                headers={
                    "Authorization": self._authorization,
                    "Content-Type": "application/json",
                },
                json=json_body,
                content=content,
            )
        except (httpx.TimeoutException, httpx.HTTPError) as error:
            raise MeterReceiptUnavailable("meter ingest unavailable") from error
        return self._response_json(response=response, early_terminal=early_terminal)

    @staticmethod
    def _response_json(
        *, response: httpx.Response, early_terminal: bool = False
    ) -> dict[str, object]:
        if response.status_code in {409, 422}:
            if early_terminal and response.status_code == 409:
                try:
                    detail = response.json().get("detail")
                except (AttributeError, ValueError):
                    detail = None
                if (
                    isinstance(detail, dict)
                    and detail.get("code") == "measurement_unavailable"
                ):
                    raise MeterReceiptAwaitingCustody(
                        "meter cannot accept the terminal outcome before its measurement"
                    )
            raise MeterReceiptConflict("meter receipt rejected")
        if response.status_code in {401, 403}:
            raise MeterReceiptUnauthorized("meter producer credential rejected")
        if response.status_code >= 400:
            raise MeterReceiptUnavailable(
                f"meter ingest returned HTTP {response.status_code}"
            )
        try:
            parsed = response.json()
        except ValueError as error:
            raise MeterReceiptUnavailable("meter ingest returned non-JSON") from error
        if not isinstance(parsed, dict):
            raise MeterReceiptUnavailable("meter ingest returned a non-object")
        return parsed
