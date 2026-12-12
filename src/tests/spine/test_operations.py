"""WP-7.4 bounded inspection, explicit DLQ replay, and worker telemetry proofs."""

from collections.abc import Iterator
from datetime import datetime
from datetime import timedelta
from datetime import UTC
from decimal import Decimal
from pathlib import Path
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters.testing import RecordingTaskQueue
from rememberstack.adapters.testing import RecordingTelemetry
from rememberstack.model import CostBudget
from rememberstack.model import DeferReason
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import EnqueueWork
from rememberstack.model import LaneRouteError
from rememberstack.model import NonRetryableHandlerError
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import ProcessingTarget
from rememberstack.model import RecordCall
from rememberstack.model import RunResultOutcome
from rememberstack.model import WorkNotDeadLetterError
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import error_class_from_traceback
from rememberstack.spine import OperationalCatalog
from rememberstack.spine import OperationalSettings
from rememberstack.spine import WorkLedger
from rememberstack.spine import WorkLedgerSettings
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.settings import load_database_settings
from rememberstack.workers import DeadLetterReplayer
from rememberstack.workers import HandlerOutcome
from rememberstack.workers import HandlerRegistry
from rememberstack.workers import Worker
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("74000000-0000-0000-0000-000000000001")


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head to the caller-provided isolated PostgreSQL DB."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip(
            "REMEMBERSTACK_DATABASE_URL is required for real operational proofs"
        )
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def bootstrapped_deployment(database_engine: Engine) -> None:
    """Give every proof fresh deployment-owned state."""
    with database_engine.begin() as connection:
        tables = connection.execute(
            text(
                "SELECT string_agg(format('%I.%I', n.nspname, c.relname), ', ')"
                " FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')"
                " AND NOT c.relispartition AND c.relname <> 'alembic_version'"
                " AND NOT EXISTS (SELECT FROM pg_depend AS d"
                " WHERE d.objid = c.oid AND d.deptype = 'e')"
            )
        ).scalar_one()
        connection.execute(text(f"TRUNCATE TABLE {tables} CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="operations-test",
            name="Operational correctness proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


class _PermanentFailure:
    """Raise a fresh permanent error and retain its identity for telemetry."""

    def __init__(self) -> None:
        self.errors: list[NonRetryableHandlerError] = []

    def handle(self, **_: object) -> HandlerOutcome:
        error = NonRetryableHandlerError("broken payload")
        self.errors.append(error)
        raise error


class _Success:
    """Complete without follow-up work."""

    def handle(self, **_: object) -> HandlerOutcome:
        return HandlerOutcome()


class _RetryableFailure:
    """Raise an ordinary error so the worker schedules another attempt."""

    def handle(self, **_: object) -> HandlerOutcome:
        raise RuntimeError("retry this work")


class _BrokenExporter:
    """Prove telemetry failures are not swallowed after the state commit."""

    def export_event(self, **_: object) -> None:
        raise RuntimeError("export unavailable")

    def export_exception(self, **_: object) -> None:
        raise RuntimeError("export unavailable")


def _work(*, target_id: UUID, component_version: str) -> EnqueueWork:
    return EnqueueWork(
        target_kind=ProcessingTarget.DOCUMENT,
        target_id=target_id,
        stage=PipelineStage.CONVERT,
        component_version=component_version,
        content_hash=f"hash-{component_version}",
        lane=ProcessingLane.STEADY,
        payload={"component": component_version},
    )


def test_bounded_inspection_replay_and_original_exception(
    database_engine: Engine,
) -> None:
    """Totals stay complete while samples cap; replay preserves failure history."""
    ledger = WorkLedger(engine=database_engine, settings=WorkLedgerSettings())
    target_id = uuid4()
    processing_ids = tuple(
        ledger.enqueue(
            work=_work(target_id=target_id, component_version=version)
        ).processing_id
        for version in ("convert-v1", "convert-v2")
    )
    handler = _PermanentFailure()
    registry = HandlerRegistry()
    registry.register(stage=PipelineStage.CONVERT, handler=handler)
    telemetry = RecordingTelemetry()
    worker = Worker(
        ledger=ledger,
        registry=registry,
        deployment_id=_DEPLOYMENT_ID,
        telemetry=telemetry,
    )

    assert (
        worker.run_one(stage=PipelineStage.CONVERT, lane=ProcessingLane.STEADY).outcome
        is RunResultOutcome.DEAD_LETTERED
    )
    assert (
        worker.run_one(stage=PipelineStage.CONVERT, lane=ProcessingLane.STEADY).outcome
        is RunResultOutcome.DEAD_LETTERED
    )
    before_no_work = len(telemetry.exceptions)
    assert (
        worker.run_one(stage=PipelineStage.CONVERT, lane=ProcessingLane.STEADY).outcome
        is RunResultOutcome.NO_WORK
    )
    assert len(telemetry.exceptions) == before_no_work
    assert [exported[1] for exported in telemetry.exceptions] == handler.errors
    assert all(event.name == "worker.run" for event, _ in telemetry.exceptions)

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO projection_snapshots (snapshot_id, "
                "plane, version, gcs_uri, status, is_latest, published_at) "
                "VALUES (:snapshot_id, "
                "CAST(:plane AS projection_plane), :version, :uri, 'published', "
                "true, now())"
            ),
            [
                {
                    "snapshot_id": uuid4(),
                    "plane": plane,
                    "version": f"{plane}-drill",
                    "uri": f"mem://{plane}",
                }
                for plane in ("P3_corpusfs",)
            ],
        )

    report = OperationalCatalog(
        engine=database_engine,
        settings=OperationalSettings(sample_limit=1),
        identity_settings=IdentityConvergenceSettings(),
    ).inspect()
    assert report.dead_letters.total == 2
    assert report.dead_letters.group_total == 2
    assert len(report.dead_letters.groups) == 1
    assert len(report.dead_letters.items) == 1
    assert report.dead_letters.groups[0].error_class.endswith(
        "NonRetryableHandlerError"
    )
    assert report.poison_targets.total == 1
    assert len(report.poison_targets.items) == 1
    assert report.poison_targets.items[0].component_versions == ("convert-v1",)
    assert report.poison_targets.items[0].component_version_total == 2
    assert sum(route.count for route in report.routes) == 2
    assert tuple(snapshot.plane for snapshot in report.latest_projections) == (
        "P3_corpusfs",
    )

    processing_id = processing_ids[0]
    with database_engine.connect() as connection:
        failed = (
            connection.execute(
                text(
                    "SELECT attempts, last_error FROM processing_state "
                    "WHERE processing_id = :processing_id"
                ),
                {"processing_id": processing_id},
            )
            .mappings()
            .one()
        )
    queue = RecordingTaskQueue()
    replayed = DeadLetterReplayer(ledger=ledger, queue=queue).replay(
        processing_id=processing_id, attempt_allowance=1, lane=ProcessingLane.BACKFILL
    )
    assert replayed.attempts == failed["attempts"] == 1
    assert replayed.max_attempts == 2
    assert replayed.route.lane is ProcessingLane.BACKFILL
    assert queue.announcements[0].processing_id == processing_id
    with database_engine.connect() as connection:
        reopened = (
            connection.execute(
                text(
                    "SELECT status::text, attempts, max_attempts, last_error, "
                    "defer_reason, finished_at FROM processing_state "
                    "WHERE processing_id = :processing_id"
                ),
                {"processing_id": processing_id},
            )
            .mappings()
            .one()
        )
    assert reopened == {
        "status": "pending",
        "attempts": 1,
        "max_attempts": 2,
        "last_error": failed["last_error"],
        "defer_reason": None,
        "finished_at": None,
    }
    with pytest.raises(WorkNotDeadLetterError):
        ledger.replay_dead_letter(processing_id=processing_id)

    scheduled_at = datetime.now(UTC) + timedelta(hours=1)
    scheduled = ledger.replay_dead_letter(
        processing_id=processing_ids[1], attempt_allowance=2, not_before=scheduled_at
    )
    assert scheduled.attempts == 1
    assert scheduled.max_attempts == 3
    assert scheduled.not_before == scheduled_at
    with database_engine.connect() as connection:
        defer_reason = connection.execute(
            text(
                "SELECT defer_reason::text FROM processing_state "
                "WHERE processing_id = :processing_id"
            ),
            {"processing_id": processing_ids[1]},
        ).scalar_one()
    assert defer_reason == "scheduled"

    unlaned_id = ledger.enqueue(
        work=EnqueueWork(
            target_kind=ProcessingTarget.ENTITY,
            target_id=uuid4(),
            stage=PipelineStage.REFRESH_PROFILE,
            component_version="profile-broken",
            content_hash="profile-hash",
            lane=None,
        )
    ).processing_id
    unlaned_registry = HandlerRegistry()
    unlaned_registry.register(
        stage=PipelineStage.REFRESH_PROFILE, handler=_PermanentFailure()
    )
    Worker(
        ledger=ledger, registry=unlaned_registry, deployment_id=_DEPLOYMENT_ID
    ).run_one(stage=PipelineStage.REFRESH_PROFILE, lane=None)
    with pytest.raises(LaneRouteError):
        ledger.replay_dead_letter(processing_id=unlaned_id, lane=ProcessingLane.STEADY)
    with pytest.raises(ValueError, match="at least one"):
        ledger.replay_dead_letter(processing_id=unlaned_id, attempt_allowance=0)


def test_inspect_reports_the_identity_check_backlog(database_engine: Engine) -> None:
    """D166 §10: inspect reports the needs-check set, the ``remaining`` object,
    ``error_codes``, ``generation`` and ``current_guard_refusals``; an empty
    set has no age, and a request newer than the inspection's own clock never
    yields a negative age (a writer that began after the inspection committed
    first)."""
    settings = IdentityConvergenceSettings()
    catalog = OperationalCatalog(
        engine=database_engine,
        settings=OperationalSettings(sample_limit=1),
        identity_settings=settings,
    )
    with database_engine.begin() as connection:
        connection.execute(text("DELETE FROM identity_check_requests"))
        connection.execute(text("DELETE FROM identity_convergence_generations"))
    empty = catalog.inspect().identity_convergence
    assert empty.requests == 0
    assert empty.oldest_request_age_s is None
    assert empty.remaining.model_dump() == {"unparked": 0, "parked": 0}
    assert empty.error_codes == {}
    assert empty.current_guard_refusals.model_dump() == {"hub": 0, "closure": 0}
    assert empty.generation.target is None and empty.generation.seeded_at is None
    assert empty.generation.this_process == settings.generation()

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO identity_check_requests"
                " (entity_id, requested_at, retry_after, parked_at)"
                " VALUES (:e, now() + interval '1 hour', now(), NULL)"
            ),
            {"e": uuid4()},
        )
    future_only = catalog.inspect().identity_convergence
    assert future_only.oldest_request_age_s == 0.0

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO identity_check_requests"
                " (entity_id, requested_at, retry_after, parked_at, last_error_code)"
                " VALUES (:due, now() - interval '10 minutes', now(), NULL, NULL),"
                " (:parked, now() - interval '20 minutes', now(), now(),"
                "  'identity_jev_rejected'),"
                " (:waiting, now() - interval '5 minutes',"
                "  now() + interval '1 hour', NULL, 'identity_jev_model_unknown')"
            ),
            {"due": uuid4(), "parked": uuid4(), "waiting": uuid4()},
        )
        connection.execute(
            text(
                "INSERT INTO identity_convergence_generations"
                " (generation, seeded_at) VALUES ('older', now())"
            )
        )
    status = catalog.inspect().identity_convergence
    assert status.requests == 4
    assert status.remaining.model_dump() == {"unparked": 3, "parked": 1}
    assert status.error_codes == {
        "identity_jev_model_unknown": 1,
        "identity_jev_rejected": 1,
    }
    assert status.generation.target == "older"
    assert status.generation.seeded_at is not None
    assert status.generation.this_process == settings.generation()
    assert status.oldest_request_age_s is not None
    assert status.oldest_request_age_s >= 20 * 60


def test_currency_audit_uses_the_lifecycle_invariant(database_engine: Engine) -> None:
    """A no-event claim must retain the schema's initial current=true state."""
    doc_id, claim_id = uuid4(), uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents (doc_id, source_kind, "
                "source_ref, title) VALUES (:doc, 'test', 'currency', "
                "'Currency')"
            ),
            {"doc": doc_id},
        )
        connection.execute(
            text(
                "INSERT INTO claims (claim_id, doc_id, chunk_id, "
                "claim_text, source_span, char_start, char_end, anchor_ok, "
                "window_membership_ok, extractor_version, is_current_testimony) "
                "VALUES (:claim, :doc, :chunk, 'claim', 'span', 0, 4, "
                "true, true, 'extractor-v1', false)"
            ),
            {"claim": claim_id, "doc": doc_id, "chunk": uuid4()},
        )
    catalog = OperationalCatalog(
        engine=database_engine,
        settings=OperationalSettings(sample_limit=1),
        identity_settings=IdentityConvergenceSettings(),
    )
    audit = catalog.inspect().currency
    assert audit.claims == 1
    assert audit.mismatch_total == 1
    assert audit.mismatches[0].claim_id == claim_id
    assert audit.mismatches[0].ledger_current is True
    with database_engine.begin() as connection:
        connection.execute(
            text("UPDATE claims SET is_current_testimony = true WHERE claim_id = :id"),
            {"id": claim_id},
        )
    assert catalog.inspect().currency.mismatch_total == 0


def test_success_state_commits_before_exporter_failure(database_engine: Engine) -> None:
    """Telemetry is strict, but its failure cannot roll back completed work."""
    ledger = WorkLedger(engine=database_engine, settings=WorkLedgerSettings())
    processing_id = ledger.enqueue(
        work=_work(target_id=uuid4(), component_version="convert-success")
    ).processing_id
    registry = HandlerRegistry()
    registry.register(stage=PipelineStage.CONVERT, handler=_Success())
    worker = Worker(
        ledger=ledger,
        registry=registry,
        deployment_id=_DEPLOYMENT_ID,
        telemetry=_BrokenExporter(),
    )
    with pytest.raises(RuntimeError, match="export unavailable"):
        worker.run_one(stage=PipelineStage.CONVERT, lane=ProcessingLane.STEADY)
    with database_engine.connect() as connection:
        status = connection.execute(
            text(
                "SELECT status::text FROM processing_state "
                "WHERE processing_id = :processing_id"
            ),
            {"processing_id": processing_id},
        ).scalar_one()
    assert status == "succeeded"


def test_retry_is_announced_before_exporter_failure(database_engine: Engine) -> None:
    """Strict telemetry failure cannot suppress an already-committed retry wake."""
    ledger = WorkLedger(
        engine=database_engine,
        settings=WorkLedgerSettings(retry_backoff_base_s=0.0, retry_backoff_max_s=0.0),
    )
    processing_id = ledger.enqueue(
        work=_work(target_id=uuid4(), component_version="convert-retry")
    ).processing_id
    registry = HandlerRegistry()
    registry.register(stage=PipelineStage.CONVERT, handler=_RetryableFailure())
    queue = RecordingTaskQueue()
    worker = Worker(
        ledger=ledger,
        registry=registry,
        deployment_id=_DEPLOYMENT_ID,
        queue=queue,
        telemetry=_BrokenExporter(),
    )

    with pytest.raises(RuntimeError, match="export unavailable"):
        worker.run_one(stage=PipelineStage.CONVERT, lane=ProcessingLane.STEADY)

    assert queue.announcements[0].processing_id == processing_id
    with database_engine.connect() as connection:
        status = connection.execute(
            text(
                "SELECT status::text FROM processing_state "
                "WHERE processing_id = :processing_id"
            ),
            {"processing_id": processing_id},
        ).scalar_one()
    assert status == "failed"


def test_budget_park_emits_one_worker_event_without_running_handler(
    database_engine: Engine,
) -> None:
    """A preflight park is visible and consumes no handler attempt."""
    ledger = WorkLedger(
        engine=database_engine,
        settings=WorkLedgerSettings(
            budgets=(
                CostBudget(
                    stage=PipelineStage.CONVERT,
                    lane=ProcessingLane.STEADY,
                    window_seconds=3_600,
                    ceiling_usd=Decimal("1.00"),
                ),
            )
        ),
    )
    charged = ledger.enqueue(
        work=_work(target_id=uuid4(), component_version="convert-charged")
    ).processing_id
    claimed = ledger.claim_one(stage=PipelineStage.CONVERT, lane=ProcessingLane.STEADY)
    assert claimed is not None
    ledger.record_call(
        call=RecordCall(
            processing_id=charged,
            attempt=1,
            call_key="provider-call",
            model_name="fixture-model",
            cost_usd=Decimal("1.00"),
        )
    )
    ledger.complete(processing_id=charged, attempt=1)
    parked_id = ledger.enqueue(
        work=_work(target_id=uuid4(), component_version="convert-parked")
    ).processing_id
    registry = HandlerRegistry()
    registry.register(stage=PipelineStage.CONVERT, handler=_Success())
    telemetry = RecordingTelemetry()

    result = Worker(
        ledger=ledger,
        registry=registry,
        deployment_id=_DEPLOYMENT_ID,
        telemetry=telemetry,
    ).run_one(stage=PipelineStage.CONVERT, lane=ProcessingLane.STEADY)

    assert result.processing_id == parked_id
    assert result.outcome is RunResultOutcome.BUDGET_PARKED
    assert len(telemetry.events) == 1
    attributes = {item.name: item.value for item in telemetry.events[0].attributes}
    assert attributes["outcome"] == "budget_parked"
    assert attributes["attempt"] is None
    with database_engine.connect() as connection:
        state = (
            connection.execute(
                text(
                    "SELECT status::text, defer_reason::text, attempts "
                    "FROM processing_state WHERE processing_id = :processing_id"
                ),
                {"processing_id": parked_id},
            )
            .mappings()
            .one()
        )
    assert state == {"status": "pending", "defer_reason": "budget", "attempts": 0}
    report = OperationalCatalog(
        engine=database_engine,
        settings=OperationalSettings(),
        identity_settings=IdentityConvergenceSettings(),
    ).inspect()
    parked = [
        (route.status, route.count)
        for route in report.routes
        if route.stage is PipelineStage.CONVERT
        and route.defer_reason is DeferReason.BUDGET
    ]
    assert parked == [("pending", 1)]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("Traceback\nValueError: bad", "ValueError"),
        ("Traceback\npackage.CustomError", "package.CustomError"),
        ("not an exception line", "unknown"),
        (None, "unknown"),
    ],
)
def test_error_class_derivation_is_pure_and_total(
    error: str | None, expected: str
) -> None:
    assert error_class_from_traceback(error) == expected
