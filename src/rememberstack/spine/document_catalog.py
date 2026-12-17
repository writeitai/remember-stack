"""The E0 document catalog: lineage, representation, and D79 generations.

Spine-owned SQL for the D36 sub-worker chain over the D55 lineage model:
`record_upload` lands content + lineage + version rows and enqueues convert
atomically; `record_representation` lands one immutable conversion output
(D65); immutable section generations carry an explicit current pointer and
skeleton checks append independently under D52.
"""

from collections.abc import Collection
from collections.abc import Sequence
from decimal import Decimal
import json
from typing import cast
from uuid import NAMESPACE_URL
from uuid import UUID
from uuid import uuid4
from uuid import uuid5

from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.engine import RowMapping

from rememberstack.model import ConvertSource
from rememberstack.model import DeferReason
from rememberstack.model import DocumentForgottenError
from rememberstack.model import DocumentVersionNotFoundError
from rememberstack.model import EffectivePeriodConflictError
from rememberstack.model import EffectiveTimeNotSupportedError
from rememberstack.model import EnqueueWork
from rememberstack.model import ForgetNotCompleteError
from rememberstack.model import IngestedVersion
from rememberstack.model import IngestProcessingLevels
from rememberstack.model import OriginalNotWrittenError
from rememberstack.model import PersistedSectionTree
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import ProcessingLevel
from rememberstack.model import ProcessingLevelAdmissionMismatchError
from rememberstack.model import ProcessingLevelConflictError
from rememberstack.model import ProcessingLevelUnavailableError
from rememberstack.model import ProcessingTarget
from rememberstack.model import RawKeyDiscardedError
from rememberstack.model import RepresentationNotFoundError
from rememberstack.model import RepresentationRecord
from rememberstack.model import SectionTreeRecord
from rememberstack.model import SkeletonCheckRecord
from rememberstack.model import SkeletonStats
from rememberstack.model import SnappedSection
from rememberstack.model import StorageOnlyAdmissionRequiredError
from rememberstack.model import StructureRouteTag
from rememberstack.model import StructureSource
from rememberstack.model import SyntheticRootRecord
from rememberstack.model import TagLimitError
from rememberstack.model import UnknownTagError
from rememberstack.model import UploadRecord
from rememberstack.model import VersionKeyConflictError
from rememberstack.model.document_metadata import DocumentMetadata
from rememberstack.model.documents import IngestPrincipal
from rememberstack.model.documents import IngestPrincipalKind
from rememberstack.model.metering import ManagedConversionEvidence
from rememberstack.model.metering import ManagedIngestMeasurementV4
from rememberstack.model.metering import ManagedMeasurementDraft
from rememberstack.spine.discards import clear_discard_key_on
from rememberstack.spine.discards import key_discarded_on
from rememberstack.spine.discards import lock_raw_key_on
from rememberstack.spine.discards import record_discard_on
from rememberstack.spine.document_bindings import rebuild_document_bindings_on
from rememberstack.spine.document_metadata import merge_converter_metadata_on
from rememberstack.spine.document_metadata import observe_names_on
from rememberstack.spine.document_metadata import record_ingest_metadata_on
from rememberstack.spine.document_metadata import refresh_family_on
from rememberstack.spine.effective_time import declare_at_ingest_on
from rememberstack.spine.effective_time import period_holder_on
from rememberstack.spine.effective_time import resolve_version_key_on
from rememberstack.spine.forget import guard_forgotten_on
from rememberstack.spine.forget import release_forgotten_on
from rememberstack.spine.managed_metering import accepted_token_measurement_on
from rememberstack.spine.managed_metering import AcceptedTokenMeasurement
from rememberstack.spine.managed_metering import managed_opaque_identities
from rememberstack.spine.managed_metering import measurement_state_on
from rememberstack.spine.managed_metering import record_managed_measurement_on
from rememberstack.spine.managed_metering import record_v4_conversion_on
from rememberstack.spine.period_adjudication import request_window_review_on
from rememberstack.spine.references import activate_extracted_on
from rememberstack.spine.references import bind_pending_references_on
from rememberstack.spine.references import enqueue_pending_supplied_on
from rememberstack.spine.tags import add_document_tags_on
from rememberstack.spine.tags import check_document_tags_on
from rememberstack.spine.tags import resolve_tags_on
from rememberstack.spine.work_ledger import enqueue_on

_REGISTRATION_REFUSALS = (
    DocumentForgottenError,
    ForgetNotCompleteError,
    UnknownTagError,
    TagLimitError,
    VersionKeyConflictError,
    EffectivePeriodConflictError,
    EffectiveTimeNotSupportedError,
    ProcessingLevelConflictError,
    ProcessingLevelUnavailableError,
    StorageOnlyAdmissionRequiredError,
    ProcessingLevelAdmissionMismatchError,
)
"""Refusals decided inside registration, after the request's object may exist."""


class DocumentCatalog:
    """E0 row writes and stage loads over an explicitly composed engine."""

    def processing_profile_id(
        self, *, cost_class: str, processing: ProcessingLevel | None = None
    ) -> str:
        """The managed-meter processing profile for a version or deployment (D143/D185)."""
        from rememberstack.spine.processing_layers import layer_configuration_on

        with self._engine.connect() as connection:
            configuration = layer_configuration_on(connection=connection)
        if processing == "files_only":
            raise ProcessingLevelUnavailableError(
                processing="files_only",
                message="files_only version cannot be measured for AI processing",
            )
        if processing == "sources":
            return f"{cost_class}-sources-v1"
        if processing == "full":
            if not configuration.allows_processing(processing="full"):
                raise ProcessingLevelUnavailableError(processing="full")
            return f"{cost_class}-standard-v1"
        return configuration.processing_profile_id(cost_class=cost_class)

    def processing_levels(
        self,
        *,
        default_processing: ProcessingLevel | None = None,
        allow_files_only: bool = True,
    ) -> IngestProcessingLevels:
        """Supported per-file processing levels and default under the current ceiling (D185)."""
        from rememberstack.spine.processing_layers import layer_configuration_on

        with self._engine.connect() as connection:
            configuration = layer_configuration_on(connection=connection)
        return IngestProcessingLevels(
            levels=configuration.supported_processing_levels(
                allow_files_only=allow_files_only
            ),
            default=configuration.default_processing_level(
                configured_default=default_processing
            ),
        )

    def __init__(self, *, engine: Engine) -> None:
        """Bind the catalog to the spine database."""
        self._engine = engine

    def measurement_state(self, *, version_id: UUID) -> str | None:
        """The version's managed-meter delivery state; None before measurement."""
        with self._engine.connect() as connection:
            return measurement_state_on(connection=connection, version_id=version_id)

    def accepted_token_measurement(
        self, *, version_id: UUID
    ) -> AcceptedTokenMeasurement | None:
        """The version's immutable v4 approval, or None for a legacy version."""
        with self._engine.connect() as connection:
            return accepted_token_measurement_on(
                connection=connection, version_id=version_id
            )

    def has_v4_conversion(
        self, *, measurement: ManagedIngestMeasurementV4, version_id: UUID
    ) -> bool:
        """Check committed token/page completeness before re-chaining a reading."""
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text("""
                    SELECT v4_final_tokens, v4_completed_pages
                    FROM managed_ingest_measurements
                    WHERE measurement_id = :measurement_id AND version_id = :version_id
                      AND delivery_state = 'accepted'
                """),
                    {
                        "measurement_id": measurement.measurement_id,
                        "version_id": version_id,
                    },
                )
                .mappings()
                .one_or_none()
            )
        return row is not None and measurement.matches_conversion(
            final_tokens=row["v4_final_tokens"],
            completed_pages=row["v4_completed_pages"],
        )

    def record_measurement(
        self,
        *,
        draft: ManagedMeasurementDraft,
        deployment_id: UUID,
        doc_id: UUID,
        version_id: UUID,
        convert_component_version: str,
        lane: str,
    ) -> None:
        """Record the version's one managed-meter measurement (idempotent).

        ``deployment_id`` only derives the measurement's opaque lineage and
        source-version identities; the row does not store it.
        """
        with self._engine.begin() as connection:
            record_managed_measurement_on(
                connection=connection,
                draft=draft,
                deployment_id=deployment_id,
                doc_id=doc_id,
                version_id=version_id,
                convert_component_version=convert_component_version,
                lane=lane,
            )

    def record_upload(
        self,
        *,
        deployment_id: UUID,
        record: UploadRecord,
        convert_component_version: str,
        lane: ProcessingLane = ProcessingLane.STEADY,
        metered: bool = False,
        routable_mimes: Collection[str] | None = None,
        original_written: bool = True,
        default_processing: ProcessingLevel | None = None,
        allow_storage_only: bool = False,
        storage_only_admitted: bool = False,
        meter_identity_key: SecretStr | None = None,
    ) -> IngestedVersion:
        """Land one upload's rows and enqueue its convert work in one transaction.

        D165: ``original_written`` says whether an object exists at
        ``record.raw_uri`` for this request (a byte ingest skips the write
        when its content already keeps an object). When another key is kept
        for the content, a written object is redundant and the same
        transaction records its discard item. A refusal rolls the catalog
        changes back, commits a discard item for a written object, and is
        then raised, as are :class:`RawKeyDiscardedError` (the key has a
        discard item and cannot become the kept object) and
        :class:`OriginalNotWrittenError` (the content must keep this key but
        nothing was written). No object call follows the commit.

        Bytes identical to the lineage's LATEST version are the D55
        content-hash no-op: that version is returned with ``created=False``,
        no new work is created (the idempotent enqueue still runs, healing a
        crash that committed rows without their work row), and the version's
        source cursor advances to the newly observed revision — revision
        churn without byte changes must not refetch forever. Semantic snapshot
        metadata, including ``source_modified_at``, remains immutable because it
        already fed extraction. Bytes matching only an OLDER version (content
        reverted A→B→A) are a new observation and become a new version: the
        lineage moves forward, never silently back to a stale current pointer.

        D140: a ``version_key`` new to the lineage always creates a version,
        even for bytes identical to the latest; an existing key is accepted
        only as an idempotent retry of the latest version with the same bytes
        (``VersionKeyConflictError`` otherwise). A declared effective period
        is recorded on the new or no-op version in this same transaction.

        The lineage's ``title`` and ``versioning_mode`` and the content's MIME
        are first-write-wins; the receipt reports the values that apply, so a
        caller sending different ones sees they were not taken. One exception:
        bytes whose recorded MIME has no route take a newly declared routable
        MIME, and their parked conversions are released (D117) — otherwise a
        file first sent as ``application/octet-stream`` could never be fixed
        by re-sending it with its real type.

        ``deployment_id`` is this deployment's own identity (from its
        settings), never a row value: it derives the forget source-identity
        hash and the discard item target, names the D140 belief guard a
        declared period is stamped under, and is reported on the receipt.
        """
        refusal: Exception | None = None
        ingested: IngestedVersion | None = None
        with self._engine.begin() as connection:
            attempt = connection.begin_nested()
            try:
                ingested = self._record_upload_on(
                    connection=connection,
                    deployment_id=deployment_id,
                    record=record,
                    convert_component_version=convert_component_version,
                    lane=lane,
                    metered=metered,
                    routable_mimes=routable_mimes,
                    original_written=original_written,
                    default_processing=default_processing,
                    allow_storage_only=allow_storage_only,
                    storage_only_admitted=storage_only_admitted,
                    meter_identity_key=meter_identity_key,
                )
            except (*_REGISTRATION_REFUSALS, RawKeyDiscardedError) as refused:
                attempt.rollback()
                if original_written:
                    # The refused object exists, so it gets a discard item
                    # (unless a content keeps the key), committed below.
                    record_discard_on(
                        connection=connection,
                        deployment_id=deployment_id,
                        key=record.raw_uri,
                        content_hash=record.content_hash,
                    )
                refusal = refused
            else:
                attempt.commit()
        if refusal is not None:
            raise refusal
        assert ingested is not None
        return ingested

    def _record_upload_on(
        self,
        *,
        connection: Connection,
        deployment_id: UUID,
        record: UploadRecord,
        convert_component_version: str,
        lane: ProcessingLane,
        metered: bool,
        routable_mimes: Collection[str] | None,
        original_written: bool,
        default_processing: ProcessingLevel | None = None,
        allow_storage_only: bool = False,
        storage_only_admitted: bool = False,
        meter_identity_key: SecretStr | None = None,
    ) -> IngestedVersion:
        """One registration inside the caller's transaction (see :meth:`record_upload`)."""
        from rememberstack.spine.processing_layers import take_layer_fence_on

        take_layer_fence_on(connection=connection)
        lineage = _lineage_locked(
            connection=connection, deployment_id=deployment_id, record=record
        )
        # D159 §3.6: the re-ingest guard again, under the lineage row lock,
        # so a forget that committed while the bytes were written wins. A
        # deliberate re-add releases what it matched in this transaction.
        released = guard_forgotten_on(
            connection=connection,
            deployment_id=deployment_id,
            source_kind=record.source_kind,
            source_ref=record.source_ref,
            content_hash=record.content_hash,
            allow_forgotten=record.allow_forgotten,
        )
        release_forgotten_on(
            connection=connection,
            deployment_id=deployment_id,
            forget_ids=released,
            source_kind=record.source_kind,
            source_ref=record.source_ref,
            content_hash=record.content_hash,
        )
        doc_id: UUID = lineage["doc_id"]
        # D165: a key with a discard item never becomes a kept object; the
        # key lock orders this check against recording a discard. With
        # nothing written the key is never kept (see below), so no check.
        discarded = False
        if original_written:
            lock_raw_key_on(connection=connection, key=record.raw_uri)
            discarded = key_discarded_on(
                connection=connection, deployment_id=deployment_id, key=record.raw_uri
            )
        took_key = (
            connection.execute(
                _INSERT_CONTENT_OBJECT,
                {
                    "content_hash": record.content_hash,
                    "mime": record.mime,
                    "byte_size": record.byte_size,
                    "raw_uri": record.raw_uri,
                },
            ).first()
            is not None
        )
        if took_key and not original_written:
            raise OriginalNotWrittenError
        if took_key and discarded:
            raise RawKeyDiscardedError(key=record.raw_uri)
        if original_written and not took_key:
            # Another key, or this one, is kept: a redundant copy gets a
            # discard item in this transaction (none if this key is kept).
            record_discard_on(
                connection=connection,
                deployment_id=deployment_id,
                key=record.raw_uri,
                content_hash=record.content_hash,
            )
        latest = (
            connection.execute(_SELECT_LATEST_VERSION, {"doc_id": doc_id})
            .mappings()
            .one_or_none()
        )
        live_latest = (
            latest
            if latest is not None and latest["deleted_at"] is None
            else (
                connection.execute(_SELECT_LATEST_LIVE_VERSION, {"doc_id": doc_id})
                .mappings()
                .one_or_none()
            )
        )
        # A removed latest version is never the no-op target: bytes
        # returning after a removal are a new observation and must be
        # processed again, or the document would come back live while
        # contributing nothing.
        if record.version_key is not None:
            # D140: a key new to the lineage always creates a version; an
            # existing one is only an idempotent retry of the latest
            created = resolve_version_key_on(
                connection=connection,
                doc_id=doc_id,
                version_key=record.version_key,
                content_hash=record.content_hash,
                latest=latest,
            )
        else:
            created = (
                latest is None
                or latest["content_hash"] != record.content_hash
                or latest["deleted_at"] is not None
            )
        effective_processing = _resolve_processing_on(
            connection=connection,
            doc_id=doc_id,
            record=record,
            live_latest=live_latest,
            created=created,
            metered=metered,
            default_processing=default_processing,
            allow_storage_only=allow_storage_only,
            storage_only_admitted=storage_only_admitted,
        )
        if (
            effective_processing != "files_only"
            and routable_mimes is not None
            and record.mime in routable_mimes
            and connection.execute(
                _ADOPT_ROUTABLE_MIME,
                {
                    "content_hash": record.content_hash,
                    "mime": record.mime,
                    "routable_mimes": list(routable_mimes),
                },
            ).rowcount
            == 1
        ):
            refresh_family_on(
                connection=connection,
                content_hash=record.content_hash,
                mime=record.mime,
            )
            # The wake is a NOTIFY, delivered only when this commits.
            connection.execute(
                _RELEASE_PARKED_CONVERSIONS, {"content_hash": record.content_hash}
            )
        # Otherwise content identity is first-write-wins. A later
        # declaration must not schedule against a different MIME than
        # convert_source uses.
        effective_mime = connection.execute(
            _SELECT_CONTENT_MIME, {"content_hash": record.content_hash}
        ).scalar_one()
        convert_defer_reason = (
            DeferReason.NO_ROUTE
            if routable_mimes is not None and effective_mime not in routable_mimes
            else None
        )
        version_id = uuid4() if created or latest is None else latest["version_id"]
        if created and lineage["archived_at"] is not None:
            # D159 §2.3: a changed version of an archived document is
            # ordinary ingest — the lineage is live again, and D56 reuse
            # may draw on its archived versions. Identical bytes (the no-op
            # above) leave it archived.
            connection.execute(_UNARCHIVE_LINEAGE, {"doc_id": doc_id})
            # D167 §3.1.2: the archive cleared the bindings; the retained
            # versions' testimony restores them, conflicts included, before
            # any new mention could anchor and replay past them.
            rebuild_document_bindings_on(connection=connection, doc_id=doc_id)
        principal_id: UUID | None = None
        if created and record.ingested_by is not None:
            # Attribution is creation-scoped: only a NEW version records a
            # principal. Under D55 identical bytes return the existing
            # version, and re-submission by a different actor must not
            # rewrite immutable attribution.
            principal_id = connection.execute(
                _UPSERT_PRINCIPAL,
                {
                    "principal_id": uuid4(),
                    "kind": record.ingested_by.kind.value,
                    "external_ref": record.ingested_by.external_ref,
                },
            ).scalar_one()
        if created:
            connection.execute(
                _INSERT_VERSION,
                {
                    "version_id": version_id,
                    "doc_id": doc_id,
                    "content_hash": record.content_hash,
                    "source_modified_at": record.source_modified_at,
                    "source_version_ref": record.source_version_ref,
                    "sync_cycle_id": record.sync_cycle_id,
                    "ingested_by_principal_id": principal_id,
                    "status": (
                        "ready"
                        if effective_processing == "files_only"
                        else "converting"
                    ),
                    "version_key": record.version_key,
                    "processing": effective_processing,
                    "storage_registration_id": record.storage_registration_id
                    if storage_only_admitted
                    else None,
                },
            )
            record_ingest_metadata_on(
                connection=connection,
                record=record,
                doc_id=doc_id,
                version_id=version_id,
                mime=effective_mime,
            )
            if effective_processing == "files_only":
                from rememberstack.spine.corpus_publication import corpus_changed_on

                connection.execute(
                    _MARK_LINEAGE_CURRENT, {"doc_id": doc_id, "version_id": version_id}
                )
                connection.execute(
                    _SUPERSEDE_PRIOR_VERSIONS,
                    {"doc_id": doc_id, "version_id": version_id},
                )
                corpus_changed_on(connection=connection, doc_id=doc_id)
        else:
            # Lock order (D134): the document_versions row, then its
            # document_metadata row — the order conversion takes them in
            # (version status update, then the metadata merge). The
            # cursor update comes first; observe_names_on locks the
            # version row itself when there is no cursor to advance.
            if record.source_version_ref is not None:
                connection.execute(
                    _ADVANCE_VERSION_CURSOR,
                    {
                        "version_id": version_id,
                        "source_version_ref": record.source_version_ref,
                    },
                )
            # D134 metadata observation: identical bytes under a new
            # file name, title or path create no version but are a name
            # the document must be findable by.
            observe_names_on(
                connection=connection,
                version_id=version_id,
                file_name=record.file_name,
                title=record.declared_title,
                source_path=record.source_path,
            )
        if record.effective_from is not None:
            # D140: a period is neither snapshot metadata nor extraction
            # input, so declaring it on a D55 no-op version rewrites
            # nothing derived text depends on
            declared = declare_at_ingest_on(
                connection=connection,
                deployment_id=deployment_id,
                doc_id=doc_id,
                version_id=version_id,
                versioning_mode=lineage["versioning_mode"],
                effective_from=record.effective_from,
                effective_until=record.effective_until,
            )
            if declared and not created:
                # D140 §8.2: a period declared or corrected on an existing
                # (D55 no-op) version changes facts' periods with no
                # processing to follow, so review now. A new version is
                # reviewed when its processing completes (reconcile): its
                # claims' occurrences do not exist yet.
                request_window_review_on(
                    connection=connection,
                    doc_id=doc_id,
                    reason="ingest_period_declared",
                )
        if record.tags:
            # D156: tags are added to the lineage and never decide whether
            # a version is created; they enter no processing input.
            add_document_tags_on(
                connection=connection,
                doc_id=doc_id,
                tag_ids=tuple(
                    resolve_tags_on(connection=connection, tags=record.tags).values()
                ),
            )
        opaque_lineage_id: str | None = None
        opaque_source_version_id: str | None = None
        if meter_identity_key is not None:
            opaque_lineage_id, opaque_source_version_id = managed_opaque_identities(
                identity_key=meter_identity_key,
                deployment_id=deployment_id,
                doc_id=doc_id,
                version_id=version_id,
            )
        if effective_processing == "files_only":
            # Use the stored values even when the response is a duplicate.
            registration_id, registered_at = connection.execute(
                text(
                    "SELECT storage_registration_id, ingested_at FROM document_versions WHERE version_id = :version_id"
                ),
                {"version_id": version_id},
            ).one()
            return IngestedVersion(
                storage_registration_id=registration_id,
                registered_at=registered_at,
                deployment_id=deployment_id,
                doc_id=doc_id,
                version_id=version_id,
                content_hash=record.content_hash,
                created=created,
                mime=effective_mime,
                title=lineage["title"],
                versioning_mode=lineage["versioning_mode"],
                parked=None,
                processing="files_only",
                processing_admission="not_required",
                version_key=(
                    record.version_key
                    if created or latest is None
                    else latest["version_key"]
                ),
                byte_size=record.byte_size,
                opaque_lineage_id=opaque_lineage_id,
                opaque_source_version_id=opaque_source_version_id,
            )
        convert = enqueue_on(
            connection=connection,
            work=EnqueueWork(
                # the idempotency key names the VERSION (D12/D55): a
                # lineage's second version must never collide with the
                # first version's completed work row
                target_kind=ProcessingTarget.DOCUMENT_VERSION,
                target_id=version_id,
                stage=PipelineStage.CONVERT,
                component_version=convert_component_version,
                content_hash=record.content_hash,
                lane=lane,
                payload={"version_id": str(version_id)},
                defer_reason=convert_defer_reason,
            ),
        )
        # Read the work row, not today's route table: an identical
        # re-ingest must report what its existing convert row does.
        parked = connection.execute(
            _CONVERT_PARKED_NO_ROUTE, {"processing_id": convert.processing_id}
        ).scalar_one()
        return IngestedVersion(
            deployment_id=deployment_id,
            doc_id=doc_id,
            version_id=version_id,
            content_hash=record.content_hash,
            created=created,
            mime=effective_mime,
            title=lineage["title"],
            versioning_mode=lineage["versioning_mode"],
            parked="no_route" if parked else None,
            processing=effective_processing,
            processing_admission="pending" if metered else "not_required",
            version_key=(
                record.version_key
                if created or latest is None
                else latest["version_key"]
            ),
            byte_size=record.byte_size,
            opaque_lineage_id=opaque_lineage_id,
            opaque_source_version_id=opaque_source_version_id,
        )

    def check_registration(
        self,
        *,
        record: UploadRecord,
        metered: bool = False,
        default_processing: ProcessingLevel | None = None,
        allow_storage_only: bool = False,
        storage_only_admitted: bool = False,
    ) -> None:
        """Refuse before any write what registration would refuse (D165 §6.2, D185).

        Reads only: the D140 version-key ownership, declared effective period,
        and D185 processing level conflict/ceiling/admission checks. A request
        refused here writes nothing, so resending it writes nothing either;
        registration checks again under the lineage lock.
        """
        with self._engine.connect() as connection:
            lineage = (
                connection.execute(
                    _SELECT_DOCUMENT,
                    {
                        "source_kind": record.source_kind,
                        "source_ref": record.source_ref,
                    },
                )
                .mappings()
                .one_or_none()
            )
            # A new lineage takes the request's mode (first write wins).
            mode = (
                record.versioning_mode
                if lineage is None
                else lineage["versioning_mode"]
            )
            if record.effective_from is not None and mode != "snapshot":
                raise EffectiveTimeNotSupportedError(
                    "effective periods require a snapshot lineage;"
                    f" {record.doc_id if lineage is None else lineage['doc_id']}"
                    f" is {mode}"
                )
            if lineage is None:
                _resolve_processing_on(
                    connection=connection,
                    doc_id=record.doc_id,
                    record=record,
                    live_latest=None,
                    created=True,
                    metered=metered,
                    default_processing=default_processing,
                    allow_storage_only=allow_storage_only,
                    storage_only_admitted=storage_only_admitted,
                )
                return
            latest = (
                connection.execute(
                    _SELECT_LATEST_VERSION, {"doc_id": lineage["doc_id"]}
                )
                .mappings()
                .one_or_none()
            )
            live_latest = (
                latest
                if latest is not None and latest["deleted_at"] is None
                else (
                    connection.execute(
                        _SELECT_LATEST_LIVE_VERSION, {"doc_id": lineage["doc_id"]}
                    )
                    .mappings()
                    .one_or_none()
                )
            )
            if record.version_key is not None:
                created = resolve_version_key_on(
                    connection=connection,
                    doc_id=lineage["doc_id"],
                    version_key=record.version_key,
                    content_hash=record.content_hash,
                    latest=latest,
                )
            else:
                created = (
                    latest is None
                    or latest["content_hash"] != record.content_hash
                    or latest["deleted_at"] is not None
                )
            _resolve_processing_on(
                connection=connection,
                doc_id=lineage["doc_id"],
                record=record,
                live_latest=live_latest,
                created=created,
                metered=metered,
                default_processing=default_processing,
                allow_storage_only=allow_storage_only,
                storage_only_admitted=storage_only_admitted,
            )
            if record.effective_from is not None:
                holder = period_holder_on(
                    connection=connection,
                    doc_id=lineage["doc_id"],
                    effective_from=record.effective_from,
                )
                # Only the version this request lands on may hold the start.
                if holder is not None and (
                    created or latest is None or holder != latest["version_id"]
                ):
                    raise EffectivePeriodConflictError(
                        effective_from=record.effective_from, version_id=holder
                    )

    def check_tags(self, *, doc_id: UUID, tags: Sequence[str]) -> None:
        """Refuse an ingest's tags before it stores anything (D156).

        Raises ``UnknownTagError`` naming every unregistered tag, and
        ``TagLimitError`` when the lineage would carry more tags than the
        limit. The upload's own transaction checks both again, so a change in
        between is still refused there.
        """
        with self._engine.connect() as connection:
            check_document_tags_on(
                connection=connection,
                doc_id=doc_id,
                tag_ids=tuple(
                    resolve_tags_on(connection=connection, tags=tags).values()
                ),
            )

    def version_principal(self, *, version_id: UUID) -> IngestPrincipal | None:
        """Return who created this version, or None when unattributed.

        Unattributed is the honest answer for versions ingested without a
        principal (including every row predating attribution) and for a
        principal that has since been erased — the FK nulls rather than
        cascading, so erasing a person never destroys the document.
        """
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    _SELECT_VERSION_PRINCIPAL, {"version_id": version_id}
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            return None
        return IngestPrincipal(
            kind=IngestPrincipalKind(row["kind"]), external_ref=row["external_ref"]
        )

    def raw_object_key(self, *, content_hash: str) -> str | None:
        """The raw object one content keeps, or None when none is kept.

        Each content is stored once; this is the key a forget purges for it.
        A content a forget retired keeps none.
        """
        with self._engine.connect() as connection:
            return connection.execute(
                text(
                    "SELECT raw_uri FROM content_objects"
                    " WHERE content_hash = :content_hash AND purged_at IS NULL"
                ),
                {"content_hash": content_hash},
            ).scalar_one_or_none()

    def discarded_keys(
        self, *, deployment_id: UUID, keys: Sequence[str]
    ) -> frozenset[str]:
        """Those of ``keys`` that have a D165 discard item, in any status.

        ``deployment_id`` only derives each key's discard item target.
        """
        with self._engine.connect() as connection:
            return frozenset(
                key
                for key in keys
                if key_discarded_on(
                    connection=connection, deployment_id=deployment_id, key=key
                )
            )

    def clear_discard_key(self, *, processing_id: UUID) -> None:
        """Drop the key from a finished D165 discard item (no file extension stays)."""
        with self._engine.begin() as connection:
            clear_discard_key_on(connection=connection, processing_id=processing_id)

    def record_discard(
        self, *, deployment_id: UUID, key: str, content_hash: str
    ) -> bool:
        """Commit a D165 discard item for ``key`` unless a content keeps it.

        ``deployment_id`` only derives the item's target.
        """
        with self._engine.begin() as connection:
            return record_discard_on(
                connection=connection,
                deployment_id=deployment_id,
                key=key,
                content_hash=content_hash,
            )

    def raw_object_registered(self, *, key: str) -> bool:
        """Whether any content keeps ``key`` as its raw object."""
        with self._engine.connect() as connection:
            return bool(
                connection.execute(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM content_objects"
                        " WHERE raw_uri = :key)"
                    ),
                    {"key": key},
                ).scalar_one()
            )

    def convert_source(self, *, version_id: UUID) -> ConvertSource:
        """Load what the convert stage needs about one document version."""
        with self._engine.connect() as connection:
            row = (
                connection.execute(_SELECT_CONVERT_SOURCE, {"version_id": version_id})
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise DocumentVersionNotFoundError(
                f"document version {version_id} does not exist"
            )
        return ConvertSource.model_validate(dict(row))

    def existing_representation(
        self,
        *,
        version_id: UUID,
        route: str,
        converter_version: str,
        blockizer_version: str,
        compatible_blockizer_versions: tuple[str, ...] = (),
    ) -> UUID | None:
        """Find the first committed conversion for these replay-compatible grids.

        A retried convert attempt replays the stored representation instead of
        re-calling the converter and minting a second immutable reading.
        """
        with self._engine.connect() as connection:
            return connection.execute(
                _SELECT_EXISTING_REPRESENTATION,
                {
                    "version_id": version_id,
                    "route": route,
                    "converter_version": converter_version,
                    "blockizer_versions": [
                        blockizer_version,
                        *compatible_blockizer_versions,
                    ],
                },
            ).scalar_one_or_none()

    def mark_version_failed(self, *, version_id: UUID, error: str) -> None:
        """Record a permanent conversion failure on the version's own status.

        A dead-lettered convert must not leave the document looking in-flight
        forever; a version that already reached ``ready`` is never demoted,
        and the first recorded cause is never overwritten by a later, more
        generic finalizer message.
        """
        with self._engine.begin() as connection:
            connection.execute(
                _MARK_VERSION_FAILED, {"version_id": version_id, "error": error}
            )

    def record_representation(
        self,
        *,
        record: RepresentationRecord,
        metadata: DocumentMetadata | None = None,
        metering_evidence: ManagedConversionEvidence | None = None,
    ) -> None:
        """Insert one immutable conversion output and advance the version (D65).

        The representation lands in ``structuring`` status; the structure stage
        completes it. The version's live-reading pointer is NOT set here — it
        swaps only on chain completion (`record_synthetic_root`), the D54 rule.
        Metadata the converter read from the file is merged into the version's
        D134 row in the same transaction, recorded under the converter's
        identity as its mapping version.
        """
        with self._engine.begin() as connection:
            if metering_evidence is not None:
                record_v4_conversion_on(
                    connection=connection,
                    version_id=record.version_id,
                    evidence=metering_evidence,
                )
            connection.execute(_INSERT_REPRESENTATION, record.model_dump(mode="json"))
            connection.execute(
                _MARK_VERSION_STRUCTURING, {"version_id": record.version_id}
            )
            if metadata is not None:
                merge_converter_metadata_on(
                    connection=connection,
                    version_id=record.version_id,
                    metadata=metadata,
                    mapping_version=(
                        f"{record.converter_name}@{record.converter_version}"
                    ),
                )

    def structure_source(self, *, representation_id: UUID) -> StructureSource:
        """Load what the structure stage needs about one representation."""
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    _SELECT_STRUCTURE_SOURCE, {"representation_id": representation_id}
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise RepresentationNotFoundError(
                f"document representation {representation_id} does not exist"
            )
        return StructureSource.model_validate(dict(row))

    def current_section_tree(
        self, *, representation_id: UUID
    ) -> PersistedSectionTree | None:
        """Load the representation's current immutable structure generation."""
        with self._engine.connect() as connection:
            generation = (
                connection.execute(
                    _SELECT_CURRENT_STRUCTURE_GENERATION,
                    {"representation_id": representation_id},
                )
                .mappings()
                .one_or_none()
            )
            if generation is None:
                return None
            persisted = (
                connection.execute(
                    _SELECT_SECTION_TREE,
                    {"structure_generation_id": generation["structure_generation_id"]},
                )
                .mappings()
                .all()
            )
        if not persisted:
            raise RuntimeError("current structure generation has no root section")
        return _persisted_tree(generation=generation, sections=persisted)

    def summary_cache_sidecars(self, *, doc_id: UUID) -> tuple[str, ...]:
        """All prior sidecars that may contain keyed summary cache entries."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                _SELECT_SUMMARY_CACHE_SIDECARS, {"doc_id": doc_id}
            ).scalars()
            return tuple(str(uri) for uri in rows)

    def record_synthetic_root(self, *, record: SyntheticRootRecord) -> None:
        """Compatibility helper for callers that explicitly request a root.

        The D79 worker uses ``record_section_tree`` directly. This helper wraps
        older internal callers in one deterministic legacy generation.
        """
        generation_id = uuid5(
            NAMESPACE_URL,
            "rememberstack:legacy-synthetic:"
            f"{record.representation_id}:{record.structurer_version}",
        )
        stats = SkeletonStats(
            stats_version="legacy-synthetic",
            section_count=0,
            duplicate_title_ratio=None,
            max_title_multiplicity=None,
            sibling_duplicate_ratio=None,
            level_jump_count=None,
            numbering_coverage=None,
            numbering_inversions=None,
            numbering_scheme_switches=None,
            tiny_section_ratio=None,
            zero_direct_body_ratio=None,
            oversized_leaf_ratio=None,
            heading_density=None,
            title_length_p50=None,
            title_length_p95=None,
            long_title_ratio=None,
            low_letter_ratio=None,
            empty_title_ratio=None,
            max_sibling_fanout=None,
        )
        digest = str(generation_id).replace("-", "")
        self.record_section_tree(
            record=SectionTreeRecord(
                doc_id=record.doc_id,
                version_id=record.version_id,
                representation_id=record.representation_id,
                structure_generation_id=generation_id,
                sections=(
                    SnappedSection(
                        node_path="0",
                        parent_path=None,
                        title=record.title or "",
                        role="body",
                        block_start=0,
                        block_end=record.block_count - 1,
                        char_start=0,
                        char_end=record.markdown_chars,
                        summary="",
                        ordinal=0,
                        normalized_title=(record.title or "").casefold(),
                    ),
                ),
                placement_path=None,
                structurer_name="synthetic_root",
                structurer_version=record.structurer_version,
                skeleton_version=record.structurer_version,
                skeleton_hash=digest,
                skeleton_producer_family="N/A",
                skeleton_check_version=None,
                roles_version=record.structurer_version,
                selecting_check_id=None,
                route_tag=StructureRouteTag.LEGACY,
                candidate_skeleton_hash=digest,
                stats_version=stats.stats_version,
                stats=stats,
                pageindex_uri=f"legacy://pageindex/{generation_id}.json",
            )
        )

    def record_skeleton_check(self, *, record: SkeletonCheckRecord) -> None:
        """Append one checker record without ever storing completion text."""
        payload = record.model_dump(mode="json")
        payload["stats"] = json.dumps(
            payload["stats"], ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        failure = payload["provider_failure"]
        payload["provider_failure"] = (
            json.dumps(
                failure, ensure_ascii=False, separators=(",", ":"), sort_keys=True
            )
            if failure is not None
            else None
        )
        with self._engine.begin() as connection:
            connection.execute(_INSERT_SKELETON_CHECK, payload)

    def skeleton_checks(
        self, *, representation_id: UUID
    ) -> tuple[SkeletonCheckRecord, ...]:
        """Read a representation's append-only checks in insertion order."""
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    _SELECT_SKELETON_CHECKS, {"representation_id": representation_id}
                )
                .mappings()
                .all()
            )
        return tuple(
            SkeletonCheckRecord.model_validate(
                {
                    **dict(row),
                    "stats": dict(row["stats"]),
                    "cost_usd": (
                        Decimal(row["cost_usd"])
                        if row["cost_usd"] is not None
                        else None
                    ),
                }
            )
            for row in rows
        )

    def record_section_tree(self, *, record: SectionTreeRecord) -> PersistedSectionTree:
        """Complete the E0 chain for one representation in one transaction (D39/D54).

        Inserts one immutable generation and its rows (root first, parents
        resolved by path), marks the representation ready, swaps the version's live-reading
        pointer, and moves the lineage's current-version pointer — so
        currency flips only when the chain is whole. The walking skeleton's
        chain ends at structure; when the E1/E2 stages land, this flip moves
        with the chain's end (D54's rule is "after conversion→E1→E2
        completes"). Every statement is idempotent for a retried attempt
        (a generation-id conflict skips the entire proposed tree and keeps the
        first-written generation), the pointer swap never overwrites a different
        live representation, and the currency pointer only moves FORWARD by
        version number — a delayed older version completing after a newer
        one must not drag the lineage back to stale content.

        Returns what is actually PERSISTED — on a retry that lost to an
        earlier attempt, that is the earlier attempt's tree, and derived
        artifacts (the sidecar) must be built from it, not from the input.
        """
        from rememberstack.core.corpus_export import desired_export_revision
        from rememberstack.spine.corpus_publication import corpus_changed_on
        from rememberstack.spine.corpus_publication import document_on

        with self._engine.begin() as connection:
            previous = document_on(connection=connection, doc_id=record.doc_id)
            generation_payload = record.model_dump(mode="json")
            generation_payload["stats"] = json.dumps(
                generation_payload["stats"],
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            inserted_generation = connection.execute(
                _INSERT_STRUCTURE_GENERATION, generation_payload
            ).scalar_one_or_none()
            ids_by_path: dict[str, UUID] = {}
            if inserted_generation is not None:
                for section in record.sections:
                    parent_id = (
                        ids_by_path[section.parent_path]
                        if section.parent_path is not None
                        else None
                    )
                    section_id = connection.execute(
                        _INSERT_SECTION,
                        {
                            "section_id": uuid4(),
                            "doc_id": record.doc_id,
                            "version_id": record.version_id,
                            "representation_id": record.representation_id,
                            "structure_generation_id": record.structure_generation_id,
                            "parent_section_id": parent_id,
                            "node_path": section.node_path,
                            "block_start": section.block_start,
                            "block_end": section.block_end,
                            "title": section.title or None,
                            "role": section.role,
                            "char_start": section.char_start,
                            "char_end": section.char_end,
                            "ordinal": section.ordinal,
                            "heading_level": section.heading_level,
                            "normalized_title": section.normalized_title,
                            "summary": section.summary or None,
                            "placement_path": (
                                record.placement_path
                                if section.parent_path is None
                                else None
                            ),
                            "structurer_version": record.structurer_version,
                            "section_key": section.section_key,
                            "own_content_hash": section.own_content_hash,
                            "subtree_content_hash": section.subtree_content_hash,
                        },
                    ).scalar_one()
                    ids_by_path[section.node_path] = section_id
            persisted = (
                connection.execute(
                    _SELECT_SECTION_TREE,
                    {"structure_generation_id": record.structure_generation_id},
                )
                .mappings()
                .all()
            )
            if not persisted:
                raise RuntimeError(
                    "structure generation exists without its root section"
                )
            generation = (
                connection.execute(
                    _SELECT_STRUCTURE_GENERATION,
                    {"structure_generation_id": record.structure_generation_id},
                )
                .mappings()
                .one()
            )
            if record.make_current:
                connection.execute(
                    _MARK_REPRESENTATION_READY,
                    {
                        "representation_id": record.representation_id,
                        "structure_generation_id": record.structure_generation_id,
                        "pageindex_uri": generation["pageindex_uri"],
                        "structurer_name": generation["route_tag"],
                        "structurer_version": persisted[0]["structurer_version"],
                    },
                )
                connection.execute(
                    _MARK_VERSION_READY,
                    {
                        "version_id": record.version_id,
                        "representation_id": record.representation_id,
                    },
                )
                connection.execute(
                    _MARK_LINEAGE_CURRENT,
                    {"doc_id": record.doc_id, "version_id": record.version_id},
                )
                connection.execute(  # the lineage pointer moved: older versions
                    _SUPERSEDE_PRIOR_VERSIONS,  # are superseded as of now (D55)
                    {"doc_id": record.doc_id, "version_id": record.version_id},
                )
                # D140: the D65 swap activates the representation's extracted
                # references, and supplied sets PUT while the version was
                # processing are validated now that its structure exists
                activate_extracted_on(
                    connection=connection,
                    version_id=record.version_id,
                    representation_id=record.representation_id,
                )
                enqueue_pending_supplied_on(
                    connection=connection, version_id=record.version_id
                )
            current = document_on(connection=connection, doc_id=record.doc_id)
            if (desired_export_revision(previous) if previous else None) != (
                desired_export_revision(current) if current else None
            ):
                corpus_changed_on(connection=connection, doc_id=record.doc_id)
        return _persisted_tree(generation=generation, sections=persisted)


def _lineage_locked(
    *, connection: Connection, deployment_id: UUID, record: UploadRecord
) -> RowMapping:
    """Create or lock the upload's lineage row.

    Returns its ``doc_id`` and the ``title`` and ``versioning_mode`` in force.

    The insert-or-lock serializes concurrent ingests of one lineage so the
    version-number assignment below it is race-free. An ingest is an
    observation that the source EXISTS, so a tombstoned lineage re-observed
    (delete-and-recreate, D55's self-healing case) is resurrected here —
    otherwise the recreated file would attach versions to a dead lineage
    that never resurfaces and gets refetched on every poll.
    """
    inserted = (
        connection.execute(
            _INSERT_DOCUMENT,
            {
                "doc_id": record.doc_id,
                "source_kind": record.source_kind,
                "source_ref": record.source_ref,
                "source_uri": record.source_uri,
                "title": record.title,
                "versioning_mode": record.versioning_mode,
            },
        )
        .mappings()
        .one_or_none()
    )
    if inserted is not None:
        # D140 late binding: references that named this identity before it
        # existed now point at it (one indexed update, first creation only)
        bind_pending_references_on(
            connection=connection,
            doc_id=inserted["doc_id"],
            source_kind=record.source_kind,
            source_ref=record.source_ref,
        )
        return inserted
    lineage = (
        connection.execute(
            _SELECT_DOCUMENT_LOCKED,
            {"source_kind": record.source_kind, "source_ref": record.source_ref},
        )
        .mappings()
        .one_or_none()
    )
    if lineage is None:
        # The row existed at the insert and is gone now: a forget's sweep
        # erased it in between. Its record refuses this ingest (D159 §3.6).
        guard_forgotten_on(
            connection=connection,
            deployment_id=deployment_id,
            source_kind=record.source_kind,
            source_ref=record.source_ref,
            content_hash=record.content_hash,
            allow_forgotten=record.allow_forgotten,
        )
        raise RuntimeError("the lineage row disappeared during registration")
    connection.execute(_RESURRECT_LINEAGE, {"doc_id": lineage["doc_id"]})
    return lineage


_INSERT_DOCUMENT = text(
    """
    INSERT INTO documents (
        doc_id, source_kind, source_ref, source_uri, title, versioning_mode
    ) VALUES (
        :doc_id, :source_kind, :source_ref, :source_uri, :title,
        CAST(:versioning_mode AS versioning_mode)
    )
    ON CONFLICT (source_kind, source_ref) DO NOTHING
    RETURNING doc_id, title, versioning_mode::text AS versioning_mode, archived_at
    """
)

_SELECT_DOCUMENT = text(
    """
    SELECT doc_id, versioning_mode::text AS versioning_mode
    FROM documents
    WHERE source_kind = :source_kind AND source_ref = :source_ref
    """
)

_SELECT_DOCUMENT_LOCKED = text(
    """
    SELECT doc_id, title, versioning_mode::text AS versioning_mode, archived_at
    FROM documents
    WHERE source_kind = :source_kind AND source_ref = :source_ref
    FOR UPDATE
    """
)

_INSERT_CONTENT_OBJECT = text(
    """
    INSERT INTO content_objects (
        content_hash, mime, byte_size, raw_uri
    ) VALUES (
        :content_hash, :mime, :byte_size, :raw_uri
    )
    -- D159: attaching locks an existing row (DO UPDATE locks it even when its
    -- condition is false), so a forget's sweep either saw this version or
    -- retired the row first; a retired row takes this ingest's own original.
    ON CONFLICT (content_hash) DO UPDATE
    SET mime = EXCLUDED.mime, byte_size = EXCLUDED.byte_size,
        raw_uri = EXCLUDED.raw_uri, purged_at = NULL
    WHERE content_objects.purged_at IS NOT NULL
    RETURNING raw_uri
    """
)

_ADOPT_ROUTABLE_MIME = text(
    """
    UPDATE content_objects SET mime = :mime
    WHERE content_hash = :content_hash
      AND purged_at IS NULL
      AND mime <> ALL(CAST(:routable_mimes AS text[]))
    """
)

# Mirrors the work ledger's resume_no_route, narrowed to one content object.
_RELEASE_PARKED_CONVERSIONS = text(
    """
    WITH released AS (
        UPDATE processing_state p
        SET defer_reason = NULL, not_before = now()
        FROM document_versions v, documents d
        WHERE p.status = 'pending' AND p.stage = 'convert'
          AND p.target_kind = 'document_version'
          AND p.defer_reason::text = 'no_route'
          AND v.version_id = p.target_id
          AND v.content_hash = :content_hash AND v.deleted_at IS NULL
          AND d.doc_id = v.doc_id
          AND d.deleted_at IS NULL
        RETURNING p.processing_id
    )
    SELECT pg_notify('queue_wake', CAST(processing_id AS text)) FROM released
    """
)

_SELECT_CONTENT_MIME = text(
    """
    SELECT mime FROM content_objects WHERE content_hash = :content_hash
    """
)

_CONVERT_PARKED_NO_ROUTE = text(
    """
    SELECT status = 'pending'
       AND defer_reason IS NOT NULL
       AND defer_reason::text = 'no_route'
    FROM processing_state
    WHERE processing_id = :processing_id
    """
)

_SELECT_LATEST_VERSION = text(
    """
    SELECT version_id, content_hash, deleted_at, version_key, processing
    FROM document_versions
    WHERE doc_id = :doc_id
    ORDER BY version_no DESC
    LIMIT 1
    """
)

_SELECT_LATEST_LIVE_VERSION = text(
    """
    SELECT version_id, content_hash, deleted_at, version_key, processing
    FROM document_versions
    WHERE doc_id = :doc_id
      AND deleted_at IS NULL
    ORDER BY version_no DESC
    LIMIT 1
    """
)

_SELECT_LEGACY_VERSION_PROFILE = text(
    """
    SELECT ingest.processing_profile_id AS ingest_profile,
           upgrade_outcome.outcome AS upgrade_outcome,
           EXISTS (
             SELECT 1 FROM processing_layer_gaps g
             WHERE g.version_id = :version_id
               AND g.layer = 'claims'
               AND g.entered_at IS NULL
               AND g.discharged_at IS NULL
           ) AS open_claims_gap
    FROM document_versions v
    LEFT JOIN managed_ingest_measurements ingest
      ON ingest.version_id = v.version_id
     AND ingest.measurement_scope = 'ingest'
    LEFT JOIN managed_ingest_measurements upgrade
      ON upgrade.upgrade_version_id = v.version_id
     AND upgrade.measurement_scope = 'layer_upgrade'
    LEFT JOIN managed_ingest_outcomes upgrade_outcome
      ON upgrade_outcome.measurement_id = upgrade.measurement_id
    WHERE v.version_id = :version_id
    """
)

_ADVANCE_VERSION_CURSOR = text(
    """
    UPDATE document_versions
    SET source_version_ref = :source_version_ref
    WHERE version_id = :version_id
    """
)

_RESURRECT_LINEAGE = text(
    """
    UPDATE documents
    SET deleted_at = NULL
    WHERE doc_id = :doc_id AND deleted_at IS NOT NULL
    """
)

_UNARCHIVE_LINEAGE = text(
    "UPDATE documents SET archived_at = NULL, archived_by = NULL WHERE doc_id = :doc_id"
)

_INSERT_VERSION = text(
    """
    INSERT INTO document_versions (
        version_id, doc_id, content_hash, version_no, status,
        source_modified_at, source_version_ref, sync_cycle_id,
        ingested_by_principal_id, version_key, processing, storage_registration_id, ingested_at
    ) VALUES (
        :version_id, :doc_id, :content_hash,
        (SELECT coalesce(max(version_no), 0) + 1 FROM document_versions
         WHERE doc_id = :doc_id),
        CAST(:status AS document_status),
        :source_modified_at, :source_version_ref, :sync_cycle_id,
        :ingested_by_principal_id, :version_key, :processing, :storage_registration_id,
        -- the clock under the lineage lock, so a version that arrives after
        -- an archive is stamped after the archive's retirements (D159)
        clock_timestamp()
    )
    """
)

_UPSERT_PRINCIPAL = text(
    """
    INSERT INTO ingest_principals (
        principal_id, kind, external_ref
    ) VALUES (
        :principal_id, CAST(:kind AS ingest_principal_kind), :external_ref
    )
    ON CONFLICT (kind, external_ref) DO UPDATE
        SET last_seen_at = now()
    RETURNING principal_id
    """
)

_SELECT_VERSION_PRINCIPAL = text(
    """
    SELECT p.principal_id, p.kind::text AS kind, p.external_ref
    FROM document_versions AS v
    JOIN ingest_principals AS p ON p.principal_id = v.ingested_by_principal_id
    WHERE v.version_id = :version_id
    """
)

_SELECT_CONVERT_SOURCE = text(
    """
    SELECT v.doc_id, v.version_id, v.content_hash, v.processing,
           c.mime, c.byte_size, c.raw_uri, d.title, m.file_name, m.source_path
    FROM document_versions v
    JOIN content_objects c ON c.content_hash = v.content_hash
    JOIN documents d ON d.doc_id = v.doc_id
    LEFT JOIN document_metadata m ON m.version_id = v.version_id
    WHERE v.version_id = :version_id
    """
)

_INSERT_REPRESENTATION = text(
    """
    INSERT INTO document_representations (
        representation_id, version_id, route,
        converter_name, converter_version, blockizer_version,
        markdown_uri, blocks_uri, conversion_uri, meta_uri,
        markdown_hash, manifest_hash, status
    ) VALUES (
        :representation_id, :version_id, :route,
        :converter_name, :converter_version, :blockizer_version,
        :markdown_uri, :blocks_uri, :conversion_uri, :meta_uri,
        :markdown_hash, :manifest_hash, 'structuring'
    )
    """
)

_MARK_VERSION_STRUCTURING = text(
    """
    UPDATE document_versions SET status = 'structuring'
    WHERE version_id = :version_id
    """
)

_SELECT_STRUCTURE_SOURCE = text(
    """
    SELECT v.doc_id, r.version_id, r.representation_id,
           r.blocks_uri, r.markdown_uri, r.conversion_uri, d.title, d.source_kind
    FROM document_representations r
    JOIN document_versions v ON v.version_id = r.version_id
    JOIN documents d ON d.doc_id = v.doc_id
    WHERE r.representation_id = :representation_id
    """
)

_INSERT_SKELETON_CHECK = text(
    """
    INSERT INTO document_skeleton_checks (
        check_id, processing_id, doc_id, version_id,
        representation_id, candidate_skeleton_hash, stats_version, stats,
        sampled_input_hash, check_outcome, checker_component_version,
        checker_model, checker_model_hash, checker_prompt_hash,
        checker_schema_hash, provider_failure, tokens_in, tokens_out,
        cost_usd, latency_ms
    ) VALUES (
        :check_id, :processing_id, :doc_id, :version_id,
        :representation_id, :candidate_skeleton_hash, :stats_version,
        CAST(:stats AS jsonb), :sampled_input_hash,
        CAST(:check_outcome AS skeleton_check_outcome),
        :checker_component_version, :checker_model, :checker_model_hash,
        :checker_prompt_hash, :checker_schema_hash,
        CAST(:provider_failure AS jsonb), :tokens_in, :tokens_out,
        :cost_usd, :latency_ms
    )
    """
)

_SELECT_SKELETON_CHECKS = text(
    """
    SELECT check_id, processing_id, doc_id, version_id,
           representation_id, candidate_skeleton_hash, stats_version, stats,
           sampled_input_hash, check_outcome::text AS check_outcome,
           checker_component_version, checker_model, checker_model_hash,
           checker_prompt_hash, checker_schema_hash, provider_failure,
           tokens_in, tokens_out, cost_usd, latency_ms
    FROM document_skeleton_checks
    WHERE representation_id = :representation_id
    ORDER BY checked_at, check_id
    """
)

_INSERT_STRUCTURE_GENERATION = text(
    """
    INSERT INTO document_structure_generations (
        structure_generation_id, doc_id, version_id,
        representation_id, skeleton_version, skeleton_hash,
        skeleton_producer_family, skeleton_check_version, roles_version,
        summary_version, placement_version, selecting_check_id, route_tag,
        candidate_skeleton_hash, stats_version, stats, pageindex_uri
    ) VALUES (
        :structure_generation_id, :doc_id, :version_id,
        :representation_id, :skeleton_version, :skeleton_hash,
        :skeleton_producer_family, :skeleton_check_version, :roles_version,
        :summary_version, :placement_version, :selecting_check_id,
        CAST(:route_tag AS structure_route_tag), :candidate_skeleton_hash,
        :stats_version, CAST(:stats AS jsonb), :pageindex_uri
    )
    ON CONFLICT (structure_generation_id) DO NOTHING
    RETURNING structure_generation_id
    """
)

_INSERT_SECTION = text(
    """
    INSERT INTO document_sections (
        section_id, doc_id, version_id, representation_id,
        structure_generation_id, parent_section_id, node_path, block_start, block_end,
        title, role, char_start, char_end, ordinal,
        heading_level, normalized_title, summary, placement_path, structurer_version,
        section_key, own_content_hash, subtree_content_hash
    ) VALUES (
        :section_id, :doc_id, :version_id, :representation_id,
        :structure_generation_id, :parent_section_id, :node_path, :block_start, :block_end,
        :title, CAST(:role AS section_role), :char_start, :char_end, :ordinal,
        :heading_level, :normalized_title, :summary, :placement_path, :structurer_version,
        :section_key, :own_content_hash, :subtree_content_hash
    )
    ON CONFLICT (structure_generation_id, node_path) DO NOTHING
    RETURNING section_id
    """
)

_SELECT_STRUCTURE_GENERATION = text(
    """
    SELECT structure_generation_id, skeleton_version, skeleton_hash,
           skeleton_producer_family, skeleton_check_version, roles_version,
           summary_version, placement_version, selecting_check_id,
           route_tag::text AS route_tag, candidate_skeleton_hash,
           stats_version, stats, pageindex_uri
    FROM document_structure_generations
    WHERE structure_generation_id = :structure_generation_id
    """
)

_SELECT_CURRENT_STRUCTURE_GENERATION = text(
    """
    SELECT g.structure_generation_id, g.skeleton_version, g.skeleton_hash,
           g.skeleton_producer_family, g.skeleton_check_version, g.roles_version,
           g.summary_version, g.placement_version, g.selecting_check_id,
           g.route_tag::text AS route_tag, g.candidate_skeleton_hash,
           g.stats_version, g.stats, g.pageindex_uri
    FROM document_representations r
    JOIN document_structure_generations g
      ON g.representation_id = r.representation_id
     AND g.structure_generation_id = r.current_structure_generation_id
    WHERE r.representation_id = :representation_id
    """
)

_SELECT_SUMMARY_CACHE_SIDECARS = text(
    """
    SELECT pageindex_uri
    FROM document_structure_generations
    WHERE doc_id = :doc_id
      AND pageindex_uri IS NOT NULL
    ORDER BY created_at DESC, structure_generation_id
    """
)

_SELECT_SECTION_TREE = text(
    """
    SELECT node_path, title, role::text AS role, block_start, block_end,
           char_start, char_end, summary, ordinal, placement_path,
           structurer_version, heading_level, normalized_title,
           section_key, own_content_hash, subtree_content_hash
    FROM document_sections
    WHERE structure_generation_id = :structure_generation_id
    ORDER BY ordinal
    """
)


def _persisted_tree(
    *, generation: RowMapping, sections: Sequence[RowMapping]
) -> PersistedSectionTree:
    """Materialize one immutable generation from SQL mapping rows."""
    generation_row = generation
    section_rows = sections
    return PersistedSectionTree(
        sections=tuple(
            SnappedSection(
                node_path=row["node_path"],
                parent_path=(
                    row["node_path"].rsplit(".", 1)[0]
                    if "." in row["node_path"]
                    else None
                ),
                title=row["title"] or "",
                role=row["role"],
                block_start=row["block_start"],
                block_end=row["block_end"],
                char_start=row["char_start"],
                char_end=row["char_end"],
                summary=row["summary"],
                ordinal=row["ordinal"],
                heading_level=row["heading_level"],
                normalized_title=row["normalized_title"],
                section_key=row["section_key"],
                own_content_hash=row["own_content_hash"],
                subtree_content_hash=row["subtree_content_hash"],
            )
            for row in section_rows
        ),
        placement_path=section_rows[0]["placement_path"],
        structurer_version=section_rows[0]["structurer_version"] or "",
        structure_generation_id=generation_row["structure_generation_id"],
        pageindex_uri=generation_row["pageindex_uri"] or "",
        skeleton_version=generation_row["skeleton_version"],
        skeleton_hash=generation_row["skeleton_hash"],
        skeleton_producer_family=generation_row["skeleton_producer_family"],
        skeleton_check_version=generation_row["skeleton_check_version"],
        roles_version=generation_row["roles_version"],
        summary_version=generation_row["summary_version"],
        placement_version=generation_row["placement_version"],
        selecting_check_id=generation_row["selecting_check_id"],
        route_tag=generation_row["route_tag"],
        candidate_skeleton_hash=generation_row["candidate_skeleton_hash"],
        stats_version=generation_row["stats_version"],
        stats=SkeletonStats.model_validate(generation_row["stats"]),
    )


_MARK_REPRESENTATION_READY = text(
    """
    UPDATE document_representations
    SET structurer_name = :structurer_name,
        structurer_version = :structurer_version,
        section_index_version = :structurer_version,
        current_structure_generation_id = :structure_generation_id,
        pageindex_uri = :pageindex_uri,
        status = 'ready'
    WHERE representation_id = :representation_id
      AND status IN ('structuring', 'ready')
    """
)

_MARK_VERSION_READY = text(
    """
    UPDATE document_versions
    SET current_representation_id = :representation_id, status = 'ready'
    WHERE version_id = :version_id
      AND (current_representation_id IS NULL
           OR current_representation_id = :representation_id)
    """
)

_MARK_VERSION_FAILED = text(
    """
    UPDATE document_versions
    SET status = 'failed', error = COALESCE(error, :error)
    WHERE version_id = :version_id AND status <> 'ready'
    """
)

_SELECT_EXISTING_REPRESENTATION = text(
    """
    SELECT representation_id FROM document_representations
    WHERE version_id = :version_id
      AND route = :route
      AND converter_version = :converter_version
      AND blockizer_version = ANY(:blockizer_versions)
      AND status IN ('structuring', 'ready')
    ORDER BY created_at, representation_id
    LIMIT 1
    """
)

_MARK_LINEAGE_CURRENT = text(
    """
    UPDATE documents d
    SET current_version_id = :version_id, last_observed_at = now()
    WHERE d.doc_id = :doc_id
      AND (d.current_version_id IS NULL
           OR (SELECT version_no FROM document_versions
               WHERE version_id = d.current_version_id)
              < (SELECT version_no FROM document_versions
                 WHERE version_id = :version_id))
    """
)

_SUPERSEDE_PRIOR_VERSIONS = text(
    """
    UPDATE document_versions SET superseded_at = now()
    WHERE doc_id = :doc_id
      AND version_id <> :version_id
      AND superseded_at IS NULL
      AND version_no < (SELECT version_no FROM document_versions
                        WHERE version_id = :version_id)
    """
)


def _infer_existing_processing_on(
    *, connection: Connection, version_id: UUID, stored_processing: str | None
) -> ProcessingLevel | None:
    """Resolve the effective processing level of an existing version (D185).

    New D185 rows carry an exact ``document_versions.processing`` value. Legacy
    rows (``NULL``) infer an explicit policy only from recorded ``-sources-v1``
    or ``-standard-v1`` managed receipts (or a succeeded upgrade); ``-claims-v1``
    and unmetered legacy rows return ``None`` so D143 deployment-ceiling
    semantics (including claims-only deployments and automatic backfill) stay
    intact.
    """
    if stored_processing in {"files_only", "sources", "full"}:
        return cast(ProcessingLevel, stored_processing)
    row = (
        connection.execute(_SELECT_LEGACY_VERSION_PROFILE, {"version_id": version_id})
        .mappings()
        .one_or_none()
    )
    if row is not None:
        if row["upgrade_outcome"] == "succeeded":
            return "full"
        ingest_profile = row["ingest_profile"]
        if ingest_profile is not None:
            profile_str = str(ingest_profile)
            if profile_str.endswith("-sources-v1"):
                return "sources"
            if profile_str.endswith("-claims-v1"):
                return None
            return "full"
    return None


def _resolve_processing_on(
    *,
    connection: Connection,
    doc_id: UUID,
    record: UploadRecord,
    live_latest: RowMapping | None,
    created: bool,
    metered: bool,
    default_processing: ProcessingLevel | None,
    allow_storage_only: bool,
    storage_only_admitted: bool,
) -> ProcessingLevel | None:
    """Resolve and validate D185 per-file processing level and admission bounds.

    Returns ``None`` when neither the caller nor the deployment specified an
    explicit D185 level and the lineage holds no explicit policy, preserving
    legacy D143 deployment-ceiling semantics (including claims-only deployments
    and automatic self-hosted backfill).
    """
    from rememberstack.spine.processing_layers import layer_configuration_on

    configuration = layer_configuration_on(connection=connection)
    ceiling_fallback: ProcessingLevel = (
        "full"
        if (configuration.claims_enabled and configuration.facts_enabled)
        else "sources"
    )
    if live_latest is not None:
        # A legacy receipt describes that version, not a policy for future
        # revisions. In deployment-wide mode a new revision follows the
        # current layer configuration, including a D184 upgrade in progress.
        existing = None
        if (
            not created
            or live_latest["processing"] is not None
            or default_processing is not None
            or record.processing is not None
        ):
            existing = _infer_existing_processing_on(
                connection=connection,
                version_id=live_latest["version_id"],
                stored_processing=live_latest["processing"],
            )
        if record.processing is not None:
            if existing is not None and record.processing != existing:
                raise ProcessingLevelConflictError(
                    existing_processing=existing,
                    requested_processing=record.processing,
                    doc_id=doc_id,
                    version_id=live_latest["version_id"],
                )
            if existing is None and not created:
                inferred_dup: ProcessingLevel | None = (
                    "full"
                    if (configuration.claims_enabled and configuration.facts_enabled)
                    else ("sources" if not configuration.claims_enabled else None)
                )
                if inferred_dup != record.processing:
                    raise ProcessingLevelConflictError(
                        existing_processing=inferred_dup,
                        requested_processing=record.processing,
                        doc_id=doc_id,
                        version_id=live_latest["version_id"],
                    )
            effective: ProcessingLevel | None = record.processing
        else:
            effective = existing

        if metered:
            if effective == "files_only":
                if not allow_storage_only:
                    raise ProcessingLevelUnavailableError(
                        processing="files_only",
                        code="storage_only_not_supported",
                        message="storage-only uploads are not enabled for this deployment",
                    )
                if not storage_only_admitted:
                    raise ProcessingLevelAdmissionMismatchError(
                        existing_processing="files_only",
                        storage_only_admitted=False,
                        doc_id=doc_id,
                        version_id=live_latest["version_id"],
                    )
            elif storage_only_admitted:
                raise ProcessingLevelAdmissionMismatchError(
                    existing_processing=effective or ceiling_fallback,
                    storage_only_admitted=True,
                    doc_id=doc_id,
                    version_id=live_latest["version_id"],
                )
        if (
            created
            and effective == "full"
            and not configuration.allows_processing(processing="full")
        ):
            raise ProcessingLevelUnavailableError(
                processing="full",
                message="this deployment's layer ceiling does not permit full processing",
            )
        return effective

    if record.processing is not None:
        effective = record.processing
    elif default_processing is not None:
        effective = default_processing
    else:
        effective = None

    if effective == "full" and not configuration.allows_processing(processing="full"):
        raise ProcessingLevelUnavailableError(
            processing="full",
            message="this deployment's layer ceiling does not permit full processing",
        )
    if metered:
        if effective == "files_only":
            if not allow_storage_only:
                raise ProcessingLevelUnavailableError(
                    processing="files_only",
                    code="storage_only_not_supported",
                    message="storage-only uploads are not enabled for this deployment",
                )
            if not storage_only_admitted:
                raise StorageOnlyAdmissionRequiredError()
        elif storage_only_admitted:
            raise ProcessingLevelAdmissionMismatchError(
                existing_processing=effective or ceiling_fallback,
                storage_only_admitted=True,
                doc_id=doc_id,
            )
    return effective
