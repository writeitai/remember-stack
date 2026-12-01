"""D165 ``discard_object`` work: delete a raw object no content keeps.

An item is recorded in the transaction that found the object redundant or
refused it. Its key is never made a kept object afterwards (see
:mod:`rememberstack.spine.discards`), so deleting it here cannot overtake a
registration. An object-store outage raises ``ObjectStoreUnavailableError``,
which the worker retries with dependency backoff; the item has no practical
attempt cap, so a long outage only delays the delete.
"""

import logging

from rememberstack.model import ClaimedWork
from rememberstack.model import NonRetryableHandlerError
from rememberstack.model import ObjectKey
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.ports.purge import ObjectPurgePort
from rememberstack.spine.document_catalog import DocumentCatalog
from rememberstack.workers.base import HandlerOutcome

_logger = logging.getLogger(__name__)


class DiscardObjectHandler:
    """Purge one discarded key from the raw store, then drop it from the item."""

    def __init__(self, *, catalog: DocumentCatalog, raw_store: ObjectPurgePort) -> None:
        """Bind the catalog that records keys and the deployment's raw store."""
        self._catalog = catalog
        self._raw_store = raw_store

    def handle(self, *, work: ClaimedWork, meter: CostMeterPort) -> HandlerOutcome:
        """Delete the key (absence succeeds) unless a content keeps it."""
        del meter
        payload = work.payload or {}
        key = payload.get("key")
        if key is None:
            # A finished attempt already cleared the key before it could
            # record its success.
            return HandlerOutcome()
        if not isinstance(key, str) or not key:
            raise NonRetryableHandlerError(
                f"discard work {work.processing_id} has an invalid payload"
            )
        if self._catalog.raw_object_registered(
            deployment_id=work.deployment_id, key=key
        ):
            # A discarded key is never kept by this release; a previous
            # release during a rolling upgrade (D160) could have kept it.
            _logger.error(
                "A discarded raw key is kept; it was not deleted.",
                extra={
                    "error_code": "discard_object_key_kept",
                    "processing_id": str(work.processing_id),
                    "deployment_id": str(work.deployment_id),
                },
            )
        else:
            # Retained versions and unfinished uploads of the key go too.
            self._raw_store.purge_objects(keys=(ObjectKey(key),), prefixes=())
        self._catalog.clear_discard_key(processing_id=work.processing_id)
        return HandlerOutcome()
