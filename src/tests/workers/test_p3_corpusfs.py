"""D155 activation: actual profile, ledger, readiness and normal deletion, no models."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from datetime import UTC
import json
from pathlib import Path
import posixpath
import traceback
from typing import Any
from unittest.mock import MagicMock
from unittest.mock import Mock
from uuid import UUID
from uuid import uuid4

from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from lxml import html
import pytest
from sqlalchemy import event
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import QueuePool

from rememberstack.adapters import OpenRouterSettings
from rememberstack.adapters.selfhost import JsonLineTelemetry
from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.adapters.selfhost import SelfHostTaskQueue
from rememberstack.adapters.testing.model_provider import FakeModelProvider
from rememberstack.core.corpus_export import CorpusDocument
from rememberstack.core.corpus_export import READER_PAGE
from rememberstack.model import ObjectKey
from rememberstack.model import ObjectStoreUnavailableError
from rememberstack.model import ReadinessRequirements
from rememberstack.model import RunResultOutcome
from rememberstack.model import WorkNotRunningError
from rememberstack.profiles import SelfHostProfile
from rememberstack.profiles import SelfHostSettings
from rememberstack.spine import error_class_from_traceback
from rememberstack.spine import PipelineReadinessCatalog
from rememberstack.spine import WorkLedger
from rememberstack.spine.processing_layers import ProcessingLayerCatalog
from rememberstack.surfaces import build_api
from tests.workers.test_corpus_reader_export_pg import _seed
from tests.workers.test_corpus_reader_export_pg import corpus as corpus
from tests.workers.test_corpus_reader_export_pg import engine as engine

_ARCHIVE_FILENAME_CANARY = "archived-customer-agreement.pdf"


@pytest.fixture
def active(
    engine: Engine, corpus, tmp_path: Path
) -> Iterator[tuple[SelfHostProfile, CorpusDocument, LocalFSObjectStore]]:
    source, artifacts, raw = corpus
    stores = [
        LocalFSObjectStore(root=tmp_path / name)
        for name in ("raw", "artifacts", "corpus")
    ]
    for store, authority in zip(stores, (raw, artifacts), strict=False):
        for key, content in authority.objects.items():
            store.write_bytes(key=ObjectKey(key), content=content, storage_class="hot")
    profile = SelfHostProfile(
        settings=SelfHostSettings(
            deployment_id=source.deployment_id, forget_quiet_period_s=0
        ),
        engine=engine,
        raw_store=stores[0],  # type: ignore[arg-type]
        artifact_store=stores[1],  # type: ignore[arg-type]
        corpusfs_store=stores[2],  # type: ignore[arg-type]
        model_provider=FakeModelProvider(),
        model_provider_settings=OpenRouterSettings(api_key="unused"),
    )
    yield profile, source, stores[2]


def _ready(engine: Engine, source: CorpusDocument, *versions):
    return PipelineReadinessCatalog(engine=engine, expected_components={}).inspect(
        deployment_id=source.deployment_id,
        version_ids=versions or (source.version_id,),
        require=ReadinessRequirements(
            pipeline=False, p1=False, live_graph=False, p3=True
        ),
    )


@pytest.mark.parametrize(
    "corpus",
    [
        {
            "markdown": (
                "## D100 — One Shared Runtime\n\n"
                "[Decision](../decisions.md#d100--one-shared-runtime)\n"
                "[Missing](../analysis/actual-cost-settlement.md)\n"
            ).encode()
        }
    ],
    indirect=True,
)
def test_git_links_publish_and_refresh_as_target_appears_moves_and_leaves(
    active, engine: Engine
) -> None:
    profile, source, store = active
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE documents SET source_kind = 'git', source_ref = 'repo:design/designs/foo.md' "
                "WHERE doc_id = :doc"
            ),
            {"doc": source.doc_id},
        )

    def links() -> dict[str, str | None]:
        page = html.fromstring(
            store.read_bytes(key=ObjectKey(f"{source.path}/{READER_PAGE}"))
        )
        return {link.text_content(): link.get("href") for link in page.xpath("//a")}

    profile.seed_corpus_work()
    results = profile.worker_loop(worker_class="llm", concurrency=1).drain_due()
    assert results and all(row.outcome == RunResultOutcome.SUCCEEDED for row in results)
    published = _ready(engine, source)
    assert published.ready
    assert links() == {"Decision": None, "Missing": None}

    target = replace(
        source,
        doc_id=uuid4(),
        version_id=uuid4(),
        representation_id=uuid4(),
        structure_generation_id=uuid4(),
        source_kind="git",
        source_ref="repo:design/decisions.md",
        title="Decisions",
        placement_path=None,
    )
    _seed(engine, target)
    pool = engine.pool
    assert isinstance(pool, QueuePool)

    def check_checkout(*_: object) -> None:
        assert pool.checkedout() == 1

    event.listen(engine, "checkout", check_checkout)
    try:
        assert profile.run_projection(plane="p3") == {"p3": 2}
    finally:
        event.remove(engine, "checkout", check_checkout)
    fragment = "#d100--one-shared-runtime"
    assert links() == {
        "Decision": posixpath.relpath(f"{target.path}/{READER_PAGE}", source.path)
        + fragment,
        "Missing": None,
    }
    target_reader = html.fromstring(
        store.read_bytes(key=ObjectKey(f"{target.path}/{READER_PAGE}"))
    )
    assert target_reader.xpath("//h2/@id") == [fragment[1:]]
    assert (
        _ready(engine, source).capabilities["p3"].version
        == published.capabilities["p3"].version
    )

    moved = replace(target, title="Moved decisions")
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE document_metadata SET title = :title WHERE version_id = :version"
            ),
            {"title": moved.title, "version": moved.version_id},
        )
    profile.run_projection(plane="p3")
    assert (
        links()["Decision"]
        == posixpath.relpath(f"{moved.path}/{READER_PAGE}", source.path) + fragment
    )
    assert not list(store.iter_keys(prefix=target.path))

    archive = profile.api_deployment().archive
    assert archive is not None
    archive.archive_document(deployment_id=source.deployment_id, doc_id=target.doc_id)
    assert profile.run_projection(plane="p3") == {"p3": 1}
    assert links() == {"Decision": None, "Missing": None}


def test_readiness_matches_only_current_document_digest(active, engine: Engine) -> None:
    profile, source, store = active
    assert (
        _ready(engine, source).capabilities["p3"].reason
        == "corpus_publication_incomplete"
    )
    assert profile.run_projection(plane="p3") == {"p3": 1}
    ready = _ready(engine, source)
    assert ready.ready
    with engine.connect() as connection:
        assert (
            ready.capabilities["p3"].version
            == connection.execute(
                text(
                    "SELECT corpus_published_revision FROM documents WHERE doc_id=:doc"
                ),
                {"doc": source.doc_id},
            ).scalar_one()
        )
    assert ready.capabilities["p3"].built_at is None
    assert ready.capabilities["p3"].published_at is None
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE document_metadata SET title = 'A new title' WHERE version_id=:v"
            ),
            {"v": source.version_id},
        )
    assert not _ready(engine, source).ready
    profile.run_projection(plane="p3")
    assert _ready(engine, source).ready
    assert not list(store.iter_keys(prefix=source.path))


@pytest.mark.parametrize("claims,facts", [(True, True), (True, False), (False, False)])
def test_profile_publication_and_synchronous_archive_in_every_layer(
    active, engine: Engine, claims: bool, facts: bool
) -> None:
    profile, source, store = active
    ProcessingLayerCatalog(engine=engine).reconcile_settings(
        deployment_id=source.deployment_id, claims_enabled=claims, facts_enabled=facts
    )
    profile.seed_corpus_work()
    results = profile.worker_loop(worker_class="llm", concurrency=1).drain_due()
    assert results and all(row.outcome == RunResultOutcome.SUCCEEDED for row in results)
    assert _ready(engine, source).ready
    assert store.read_bytes(key=ObjectKey(source.path + "/original.pdf"))
    result = profile.api_deployment().archive
    assert result is not None
    assert (
        result.archive_document(
            deployment_id=source.deployment_id, doc_id=source.doc_id
        ).doc_id
        == source.doc_id
    )
    assert not list(store.iter_keys(prefix=source.path))
    assert not _ready(engine, source).ready
    assert (
        str(source.doc_id).encode()
        not in store.read_bytes(key=ObjectKey("pdf/finance/annual-reports/_index.md"))
        if list(store.iter_keys(prefix="pdf/finance"))
        else True
    )


def _pending_publication(engine: Engine, doc_id: UUID) -> UUID:
    with engine.connect() as connection:
        return connection.execute(
            text(
                "SELECT processing_id FROM processing_state"
                " WHERE stage='publish_corpus' AND status='pending'"
                " AND payload->>'doc_id' = :doc"
                " ORDER BY enqueued_at DESC LIMIT 1"
            ),
            {"doc": str(doc_id)},
        ).scalar_one()


def _provider_outage(*, operation: str, filename: str) -> ObjectStoreUnavailableError:
    provider_error = ClientError(
        {
            "Error": {"Code": "SlowDown", "Message": f"could not process {filename}"},
            "ResponseMetadata": {"HTTPStatusCode": 503},
        },
        operation,
    )
    error = ObjectStoreUnavailableError(
        operation=operation,
        cause_type="ClientError",
        provider_code="SlowDown",
        provider_status_code=503,
    )
    error.__cause__ = provider_error
    return error


def _assert_safe_archive_outage(
    error: ObjectStoreUnavailableError, *, operation: str, filename: str
) -> None:
    assert str(error) == "object store temporarily unavailable"
    assert error.operation == operation
    assert error.cause_type == "ClientError"
    assert error.provider_code == "SlowDown"
    assert error.provider_status_code == 503
    assert error.__cause__ is None
    assert error.__context__ is None
    assert filename not in "".join(traceback.format_exception(error))


@pytest.mark.parametrize("failure", ["delete", "index", "provider-delete"])
def test_archive_failure_reports_failure_and_retains_durable_retry(
    active,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
) -> None:
    profile, source, store = active
    profile.run_projection(plane="p3")
    filename = _ARCHIVE_FILENAME_CANARY

    def fail(**kwargs: Any) -> None:
        if failure == "provider-delete":
            raise _provider_outage(operation="DeleteObject", filename=filename)
        raise RuntimeError("injected storage failure")

    with monkeypatch.context() as patch:
        patch.setattr(store, "replace_stream" if failure == "index" else "delete", fail)
        archive = profile.api_deployment().archive
        assert archive is not None
        expected = (
            ObjectStoreUnavailableError
            if failure == "provider-delete"
            else RuntimeError
        )
        message = None if failure == "provider-delete" else "Corpus publication failed"
        with pytest.raises(expected, match=message) as raised:
            archive.archive_document(
                deployment_id=source.deployment_id, doc_id=source.doc_id
            )
        processing_id = _pending_publication(engine, source.doc_id)
        with engine.connect() as connection:
            assert connection.execute(
                text(
                    "SELECT archived_at IS NOT NULL AND corpus_published_revision IS NULL FROM documents WHERE doc_id=:doc"
                ),
                {"doc": source.doc_id},
            ).scalar_one()
        if failure == "provider-delete":
            assert isinstance(raised.value, ObjectStoreUnavailableError)
            _assert_safe_archive_outage(
                raised.value, operation="DeleteObject", filename=filename
            )
            capsys.readouterr()
            result = profile.run_task(processing_id=processing_id)
            assert result.outcome is RunResultOutcome.RETRY_SCHEDULED
            output = capsys.readouterr().out
            assert filename not in output
            telemetry = json.loads(output)
            assert "exception" not in telemetry
            attributes = {a["name"]: a["value"] for a in telemetry["attributes"]}
            assert attributes["outcome"] == "retry_scheduled"
            metadata = {
                "exception_type": "ObjectStoreUnavailableError",
                "object_store_error_code": "object_store_unavailable",
                "cause_type": "ClientError",
                "operation": "DeleteObject",
                "provider_code": "SlowDown",
                "provider_status_code": 503,
            }
            assert {name: attributes[name] for name in metadata} == metadata
            with engine.begin() as connection:
                row = connection.execute(
                    text(
                        "SELECT last_error, not_before > now() + interval '55 seconds'"
                        " FROM processing_state WHERE processing_id = :id"
                    ),
                    {"id": processing_id},
                ).one()
                assert filename not in row.last_error
                assert (
                    error_class_from_traceback(row.last_error)
                    == "ObjectStoreUnavailableError"
                )
                exception_type, _, fields = row.last_error.partition(": ")
                assert {
                    "exception_type": exception_type,
                    **json.loads(fields),
                } == metadata
                assert row[1] is True
                connection.execute(
                    text(
                        "UPDATE processing_state SET not_before = now() WHERE processing_id = :id"
                    ),
                    {"id": processing_id},
                )
    assert (
        profile.run_task(processing_id=processing_id).outcome
        is RunResultOutcome.SUCCEEDED
    )
    assert not list(store.iter_keys(prefix=source.path))


@pytest.mark.parametrize(
    "failure_point", ["ledger", "notify", "telemetry", "lease-lost"]
)
@pytest.mark.parametrize("transient", [False, True], ids=["permanent", "transient"])
def test_corpus_delete_failure_stays_out_of_bookkeeping_tracebacks(
    active,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure_point: str,
    transient: bool,
) -> None:
    profile, source, store = active
    profile.run_projection(plane="p3")

    def fail_delete(**_: object) -> None:
        if transient:
            raise _provider_outage(
                operation="DeleteObject", filename=_ARCHIVE_FILENAME_CANARY
            )
        raise ClientError(
            {
                "Error": {
                    "Code": "AccessDenied",
                    "Message": f"could not delete {_ARCHIVE_FILENAME_CANARY}",
                },
                "ResponseMetadata": {"HTTPStatusCode": 403},
            },
            "DeleteObject",
        )

    monkeypatch.setattr(store, "delete", fail_delete)
    archive = profile.api_deployment().archive
    assert archive is not None
    with pytest.raises(ObjectStoreUnavailableError if transient else RuntimeError):
        archive.archive_document(
            deployment_id=source.deployment_id, doc_id=source.doc_id
        )
    processing_id = _pending_publication(engine, source.doc_id)

    if failure_point == "lease-lost":

        def lose_lease(*args: object, **kwargs: object) -> None:
            raise WorkNotRunningError("the reaper took the claim back")

        optional_sink = Mock()
        optional_sink.export_event.side_effect = OSError(
            f"sink failed for {_ARCHIVE_FILENAME_CANARY}"
        )
        monkeypatch.setattr(WorkLedger, "fail", lose_lease)
        monkeypatch.setattr(profile, "_error_telemetry", optional_sink)
        result = profile.run_task(processing_id=processing_id)
        assert result.outcome is RunResultOutcome.LEASE_LOST
        optional_sink.export_event.assert_called_once()
        (warning,) = [
            record
            for record in caplog.records
            if record.message == "optional telemetry event export failed"
        ]
        assert warning.exc_info is None
        assert warning.__dict__["exception_type"] == "OSError"
    else:
        failure = RuntimeError(f"injected {failure_point} failure")

        def fail_bookkeeping(*args: object, **kwargs: object) -> None:
            raise failure

        owner, method = {
            "ledger": (WorkLedger, "fail"),
            "notify": (SelfHostTaskQueue, "announce"),
            "telemetry": (JsonLineTelemetry, "export_event"),
        }[failure_point]
        monkeypatch.setattr(owner, method, fail_bookkeeping)
        with pytest.raises(RuntimeError) as raised:
            profile.run_task(processing_id=processing_id)

        assert raised.value is failure
        assert raised.value.__context__ is None
        captured = traceback.TracebackException.from_exception(
            raised.value, capture_locals=True
        )
        assert _ARCHIVE_FILENAME_CANARY not in "".join(captured.format())
    assert _ARCHIVE_FILENAME_CANARY not in caplog.text


@pytest.mark.parametrize("unlink_fails", [False, True])
@pytest.mark.parametrize("in_process", [False, True], ids=["http", "in-process"])
def test_unarchive_keeps_read_outage_when_corpus_cleanup_fails(
    active,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    unlink_fails: bool,
    in_process: bool,
) -> None:
    profile, source, store = active
    profile.run_projection(plane="p3")
    filename = "source-customer-agreement.pdf"

    def fail_read() -> Iterator[bytes]:
        yield b"partial"
        raise _provider_outage(operation="GetObject", filename=filename)

    read = LocalFSObjectStore.iter_bytes
    broken = MagicMock()
    broken.__iter__.side_effect = fail_read
    broken.close.side_effect = OSError(f"could not close {filename}")
    unlink = Path.unlink

    def unlink_with_failure(path: Path, missing_ok: bool = False) -> None:
        if (
            path.parent.name == ".corpus.metadata"
            and path.name.startswith("tmp")
            and path.is_file()
        ):
            raise PermissionError(f"could not clean up {filename}")
        unlink(path, missing_ok=missing_ok)

    def read_with_outage(
        self: LocalFSObjectStore, *, key: ObjectKey, chunk_size: int
    ) -> Iterator[bytes]:
        if key.root == source.raw_uri:
            return broken
        return read(self, key=key, chunk_size=chunk_size)

    with TestClient(build_api(**vars(profile.api_deployment()))) as client:
        assert client.post(f"/documents/{source.doc_id}/archive").status_code == 200
        monkeypatch.setattr(LocalFSObjectStore, "iter_bytes", read_with_outage)
        if unlink_fails:
            monkeypatch.setattr(Path, "unlink", unlink_with_failure)
        if in_process:
            archive = profile.api_deployment().archive
            assert archive is not None
            with pytest.raises(ObjectStoreUnavailableError) as raised:
                archive.unarchive_document(
                    deployment_id=source.deployment_id, doc_id=source.doc_id
                )
            _assert_safe_archive_outage(
                raised.value, operation="GetObject", filename=filename
            )
        else:
            response = client.post(f"/documents/{source.doc_id}/unarchive")
            assert response.status_code == 503
            assert response.json()["detail"]["code"] == "object_store_unavailable"
            assert response.json()["detail"]["retryable"] is True
            assert filename not in response.text

    processing_id = _pending_publication(engine, source.doc_id)
    result = profile.run_task(processing_id=processing_id)
    assert result.outcome is RunResultOutcome.RETRY_SCHEDULED
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT last_error, not_before > now() + interval '55 seconds'"
                " FROM processing_state WHERE processing_id = :id"
            ),
            {"id": processing_id},
        ).one()
    assert error_class_from_traceback(row.last_error) == "ObjectStoreUnavailableError"
    assert row[1] is True
    with pytest.raises(FileNotFoundError):
        store.read_bytes(key=ObjectKey(f"{source.path}/original.pdf"))
    assert broken.close.call_count == 2
    close_logs = [
        record
        for record in caplog.records
        if record.__dict__.get("error_code") == "corpus_source_close_failed"
    ]
    assert len(close_logs) == 2
    for record in close_logs:
        assert record.__dict__["exception_type"] == "OSError"
        assert record.__dict__["source_store"] == "raw"
        assert record.exc_info is None
    unlink_logs = [
        record
        for record in caplog.records
        if record.__dict__.get("error_code") == "local_object_cleanup_failed"
    ]
    assert len(unlink_logs) == (2 if unlink_fails else 0)
    for record in unlink_logs:
        assert record.__dict__["operation"] == "unlink_temporary_file"
        assert record.__dict__["exception_type"] == "PermissionError"
        assert record.exc_info is None
    assert filename not in row.last_error
    assert filename not in caplog.text


@pytest.mark.parametrize("delivery", ["class", "pushed"])
def test_periodic_verification_repairs_behind_marker_and_schedules_next(
    active, engine: Engine, delivery: str
) -> None:
    profile, source, store = active
    profile.run_projection(plane="p3")
    profile.seed_corpus_work()
    profile.seed_corpus_work()
    profile.worker_loop(worker_class="llm", concurrency=1).drain_due()
    with engine.begin() as connection:
        rows = (
            connection.execute(
                text(
                    "SELECT processing_id, not_before, status FROM processing_state WHERE stage='reconcile_corpus'"
                )
            )
            .mappings()
            .all()
        )
        assert len(rows) == 1 and rows[0]["status"] == "pending"
        assert (rows[0]["not_before"] - datetime.now(tz=UTC)).total_seconds() > 86_300
        event = rows[0]["processing_id"]
        # Place the prior cadence slot in the past without sleeping a day.
        connection.execute(
            text(
                "UPDATE processing_state SET not_before=now(), target_id=:old_slot WHERE processing_id=:p"
            ),
            {"p": event, "old_slot": uuid4()},
        )
    key = ObjectKey(source.path + "/original.pdf")
    original = store.read_bytes(key=key)
    store.replace_stream(
        key=key, chunks=(b"late stale bytes",), storage_class="hot", sha256="f" * 64
    )
    assert _ready(engine, source).ready  # marker certifies publication once
    if delivery == "pushed":
        assert (
            profile.run_task(processing_id=event).outcome == RunResultOutcome.SUCCEEDED
        )
    else:
        assert (
            profile.worker_loop(worker_class="llm", concurrency=1)
            .drain_due()[0]
            .outcome
            == RunResultOutcome.SUCCEEDED
        )
    assert store.read_bytes(key=key) == original
    with engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM processing_state WHERE stage='reconcile_corpus' AND status='pending'"
                )
            ).scalar_one()
            == 1
        )


def test_a_forget_erases_the_corpus_while_publication_keeps_running(
    active, engine: Engine
) -> None:
    """D159: no barrier; the sweep deletes the folder and the navigation listing."""
    from rememberstack.core.corpus_export import corpus_suffix
    from rememberstack.model import ForgetStatus
    from rememberstack.spine import ForgetCatalog

    profile, source, store = active
    assert profile.run_projection(plane="p3") == {"p3": 1}
    assert list(store.iter_keys(prefix=source.path))
    forget, created = profile.forget().request(
        deployment_id=source.deployment_id, doc_id=source.doc_id
    )
    assert created
    # Ordinary publication and repair keep running while the forget erases.
    profile.corpus_publisher().reconcile(deployment_id=source.deployment_id)
    record = forget
    for _ in range(4):
        profile.worker_loop(worker_class="llm", concurrency=1).drain_due()
        record = ForgetCatalog(engine=engine).record(
            deployment_id=source.deployment_id, forget_id=forget.forget_id
        )
        if record.status is ForgetStatus.COMPLETE:
            break
    assert record.status is ForgetStatus.COMPLETE
    suffix = corpus_suffix(source.doc_id).encode()
    assert not [key for key in store.iter_purge_keys() if suffix.decode() in key.root]
    for key in store.iter_keys(prefix=""):
        assert suffix not in store.read_bytes(key=key), key.root


def test_equivalent_configured_cadences_share_one_delayed_verification(
    active, engine: Engine
) -> None:
    from rememberstack.spine.corpus_publication import CorpusPublicationCatalog

    _, source, _ = active
    catalog = CorpusPublicationCatalog(engine=engine)
    first = catalog.schedule_verification(
        deployment_id=source.deployment_id, interval_s=86400
    )
    duplicate = catalog.schedule_verification(
        deployment_id=source.deployment_id, interval_s=86400.0
    )
    assert first.created and not duplicate.created
    assert first.processing_id == duplicate.processing_id
    for invalid in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="positive"):
            catalog.schedule_verification(
                deployment_id=source.deployment_id, interval_s=invalid
            )
