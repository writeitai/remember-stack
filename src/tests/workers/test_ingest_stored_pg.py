"""D147: register a raw object a client uploaded directly, as ingest would.

The client writes the file to the raw store itself (multipart, by pre-signed
URL); the engine streams it from that key, hashes and classifies it, and
records the version through the ordinary ingest admission, versioning and
deduplication. The raw object stays at the client's key.
"""

from collections.abc import Iterator
import hashlib
from pathlib import Path
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from botocore.exceptions import ClientError
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.core import ConversionRouter
from rememberstack.core import MarkdownPassthroughConverter
from rememberstack.core.storage_routing import COLD
from rememberstack.model import ContentDetectionError
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import DocumentUpload
from rememberstack.model import ObjectKey
from rememberstack.model import ObjectStoreUnavailableError
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import RawKeyDiscardedError
from rememberstack.model import RunResultOutcome
from rememberstack.model import StoredObjectRefusedError
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import DocumentCatalog
from rememberstack.spine import ForgetCatalog
from rememberstack.spine import WorkLedger
from rememberstack.spine import WorkLedgerSettings
from rememberstack.spine.discards import pending_discards_on
from rememberstack.spine.settings import load_database_settings
from rememberstack.workers import ConvertHandler
from rememberstack.workers import HandlerRegistry
from rememberstack.workers import UploadIngestor
from rememberstack.workers import Worker
from tests.database_reset import reset_database
from tests.discards import discard_items
from tests.discards import run_discards

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("d1470000-0000-0000-0000-0000000000a1")
_BODY = b"# Directly uploaded\n\nThe client wrote these bytes itself.\n"


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Structural head on the configured integration database."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for ingest proofs")
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def deployment(database_engine: Engine) -> None:
    """A fresh deployment per proof."""
    with database_engine.begin() as connection:
        connection.execute(text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="stored-ingest",
            name="Stored ingest proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


def _ingestor(*, engine: Engine, raw: LocalFSObjectStore) -> UploadIngestor:
    return UploadIngestor(
        catalog=DocumentCatalog(engine=engine),
        raw_store=raw,
        admission=ForgetCatalog(engine=engine),
        routable_mimes=frozenset({"text/markdown", "text/plain"}),
    )


def _put(raw: LocalFSObjectStore, key: str, content: bytes) -> ObjectKey:
    """What a client's direct upload leaves behind in the raw store."""
    object_key = ObjectKey(key)
    raw.write_bytes(key=object_key, content=content, storage_class=COLD)
    return object_key


def test_a_stored_object_is_registered_and_converted_where_it_lies(
    database_engine: Engine, tmp_path: Path
) -> None:
    raw = LocalFSObjectStore(root=tmp_path / "raw")
    artifacts = LocalFSObjectStore(root=tmp_path / "artifacts")
    ingestor = _ingestor(engine=database_engine, raw=raw)
    key = _put(raw, "uploads/7f3a0c2b9d4e6f81a2b3c4d5", _BODY)

    version = ingestor.ingest_stored(
        deployment_id=_DEPLOYMENT_ID,
        key=key,
        size=len(_BODY),
        mime="text/markdown",
        filename="notes.md",
    )
    assert version.created is True
    assert version.mime == "text/markdown"
    with database_engine.connect() as connection:
        assert connection.execute(
            text("SELECT raw_uri, byte_size FROM content_objects")
        ).one() == ("uploads/7f3a0c2b9d4e6f81a2b3c4d5", len(_BODY))

    # The same bytes through the ordinary path are the same version (D55).
    again = ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(filename="notes.md", mime="text/markdown", content=_BODY),
    )
    assert (again.doc_id, again.version_id, again.created) == (
        version.doc_id,
        version.version_id,
        False,
    )
    # Registering the same object again is the same no-op.
    assert (
        ingestor.ingest_stored(
            deployment_id=_DEPLOYMENT_ID,
            key=key,
            size=len(_BODY),
            mime="text/markdown",
            filename="notes.md",
        ).created
        is False
    )

    # Conversion reads the raw object from the client's key.
    registry = HandlerRegistry()
    registry.register(
        stage=PipelineStage.CONVERT,
        handler=ConvertHandler(
            catalog=DocumentCatalog(engine=database_engine),
            raw_store=raw,
            artifact_store=artifacts,
            router=ConversionRouter(
                routes={"text/markdown": MarkdownPassthroughConverter()}
            ),
        ),
    )
    worker = Worker(
        ledger=WorkLedger(engine=database_engine, settings=WorkLedgerSettings()),
        registry=registry,
    )
    result = worker.run_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.CONVERT,
        lane=ProcessingLane.STEADY,
    )
    assert result.outcome is RunResultOutcome.SUCCEEDED
    stored = sorted(
        path.read_bytes() for path in (tmp_path / "artifacts").rglob("document.md")
    )
    assert stored == [_BODY]


def test_a_stored_object_meets_the_same_checks_as_an_upload(
    database_engine: Engine, tmp_path: Path
) -> None:
    raw = LocalFSObjectStore(root=tmp_path / "raw")
    ingestor = _ingestor(engine=database_engine, raw=raw)
    key = _put(raw, "uploads/0123456789abcdef", _BODY)

    # Text declared as a PDF is refused, exactly as an upload would be.
    with pytest.raises(StoredObjectRefusedError) as refused:
        ingestor.ingest_stored(
            deployment_id=_DEPLOYMENT_ID,
            key=key,
            size=len(_BODY),
            mime="application/pdf",
            filename="notes.pdf",
        )
    assert isinstance(refused.value.refusal, ContentDetectionError)
    # The refused object is discarded durably; the client uploads again.
    key = _put(raw, "uploads/fedcba9876543210", _BODY)
    with pytest.raises(StoredObjectRefusedError, match="declared"):
        ingestor.ingest_stored(
            deployment_id=_DEPLOYMENT_ID,
            key=key,
            size=len(_BODY) + 1,
            mime="text/markdown",
            filename="notes.md",
        )
    # Only opaque keys in the uploads namespace: hard forget purges a raw
    # key in every store, and file names must not reach forget manifests.
    for bad_key in (
        "forgotten/0123456789abcdef",
        "uploads/notes.md",
        "a/b/original.md",
    ):
        with pytest.raises(ValueError, match="uploads/"):
            ingestor.ingest_stored(
                deployment_id=_DEPLOYMENT_ID,
                key=ObjectKey(bad_key),
                size=len(_BODY),
                mime="text/markdown",
                filename="notes.md",
            )
    with pytest.raises(FileNotFoundError):
        ingestor.ingest_stored(
            deployment_id=_DEPLOYMENT_ID,
            key=ObjectKey("uploads/missingmissing0000"),
            size=1,
            mime="text/markdown",
            filename="missing.md",
        )
    with database_engine.connect() as connection:
        assert connection.execute(
            text("SELECT count(*) FROM content_objects")
        ).one() == (0,)


def test_a_refusal_commits_a_discard_the_ledger_finishes_through_an_outage(
    database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """D165: the request deletes nothing; its discard item survives an outage."""
    raw = LocalFSObjectStore(root=tmp_path / "raw")
    ingestor = _ingestor(engine=database_engine, raw=raw)
    key = _put(raw, "uploads/0123456789abcdef", _BODY)
    filename = "private-size-refusal.md"
    purge = raw.purge_objects

    def outage(**_: object) -> int:
        provider_error = ClientError(
            {
                "Error": {
                    "Code": "SlowDown",
                    "Message": f"could not delete {key.root} for {filename}",
                }
            },
            "DeleteObject",
        )
        raise ObjectStoreUnavailableError(
            operation="DeleteObject",
            cause_type="ClientError",
            provider_code="SlowDown",
            provider_status_code=503,
        ) from provider_error

    monkeypatch.setattr(raw, "purge_objects", outage)
    with pytest.raises(StoredObjectRefusedError, match="declared") as caught:
        ingestor.ingest_stored(
            deployment_id=_DEPLOYMENT_ID,
            key=key,
            size=len(_BODY) + 1,
            mime="text/markdown",
            filename=filename,
        )

    assert caught.value.raw_object_deleted is True
    assert isinstance(caught.value.refusal, ValueError)
    assert raw.read_bytes(key=key) == _BODY
    content_hash = hashlib.sha256(_BODY).hexdigest()
    assert discard_items(engine=database_engine) == [
        ("pending", content_hash, key.root)
    ]
    # The outage reaches the ledger, which backs the item off; its error text
    # is metadata only.
    assert run_discards(
        engine=database_engine, raw_store=raw, deployment_id=_DEPLOYMENT_ID
    ) == [RunResultOutcome.RETRY_SCHEDULED]
    with database_engine.begin() as connection:
        last_error = connection.execute(
            text(
                "UPDATE processing_state SET not_before = now()"
                " WHERE stage = 'discard_object' RETURNING last_error"
            )
        ).scalar_one()
    assert "ObjectStoreUnavailableError" in last_error
    assert filename not in last_error
    assert key.root not in last_error
    assert filename not in caplog.text
    monkeypatch.setattr(raw, "purge_objects", purge)
    assert run_discards(
        engine=database_engine, raw_store=raw, deployment_id=_DEPLOYMENT_ID
    ) == [RunResultOutcome.SUCCEEDED]
    with pytest.raises(FileNotFoundError):
        raw.read_bytes(key=key)
    assert discard_items(engine=database_engine) == [("succeeded", content_hash, None)]
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM document_versions")
            ).scalar_one()
            == 0
        )


def test_each_content_keeps_exactly_one_raw_object(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Only the kept raw object is purged by hard forget, so no copy may linger."""
    raw = LocalFSObjectStore(root=tmp_path / "raw")
    ingestor = _ingestor(engine=database_engine, raw=raw)
    first = _put(raw, "uploads/aaaaaaaaaaaaaaaa", _BODY)

    def register(key: ObjectKey) -> None:
        ingestor.ingest_stored(
            deployment_id=_DEPLOYMENT_ID,
            key=key,
            size=len(_BODY),
            mime="text/markdown",
            filename="notes.md",
        )

    def stored_keys() -> set[str]:
        root = tmp_path / "raw"
        return {
            path.relative_to(root).as_posix()
            for path in root.rglob("*")
            if path.is_file() and not path.name.endswith(".storage-class")
        }

    register(first)
    register(first)  # a repeated registration keeps its own key
    assert stored_keys() == {first.root}
    second = _put(raw, "uploads/bbbbbbbbbbbbbbbb", _BODY)
    register(second)  # identical bytes under another key: that copy goes
    assert stored_keys() == {first.root, second.root}
    run_discards(engine=database_engine, raw_store=raw, deployment_id=_DEPLOYMENT_ID)
    assert stored_keys() == {first.root}
    # The ordinary entry point writes nothing for content already kept.
    ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(filename="notes.md", mime="text/markdown", content=_BODY),
    )
    assert stored_keys() == {first.root}
    assert [status for status, _, _ in discard_items(engine=database_engine)] == [
        "succeeded"
    ]
    with database_engine.connect() as connection:
        assert connection.execute(
            text("SELECT raw_uri FROM content_objects")
        ).one() == (first.root,)


def test_an_oversized_file_is_carded_without_reading_it(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D147: the convert stage never reads an object it only cards."""
    import dataclasses

    from rememberstack.core import file_card
    from rememberstack.core import format_registry

    original = format_registry.family_for_mime

    def small(*, mime: str):  # noqa: ANN202
        return dataclasses.replace(original(mime=mime), reading_limit_bytes=10)

    monkeypatch.setattr(format_registry, "family_for_mime", small)
    monkeypatch.setattr(file_card, "family_for_mime", small)

    class _CountingStore(LocalFSObjectStore):
        reads = 0

        def read_bytes(self, *, key: ObjectKey) -> bytes:
            type(self).reads += 1
            return super().read_bytes(key=key)

    raw = _CountingStore(root=tmp_path / "raw")
    artifacts = LocalFSObjectStore(root=tmp_path / "artifacts")
    ingestor = _ingestor(engine=database_engine, raw=raw)
    ingestor.ingest_stored(
        deployment_id=_DEPLOYMENT_ID,
        key=_put(raw, "uploads/cccccccccccccccc", _BODY),
        size=len(_BODY),
        mime="text/markdown",
        filename="notes.md",
    )
    registry = HandlerRegistry()
    registry.register(
        stage=PipelineStage.CONVERT,
        handler=ConvertHandler(
            catalog=DocumentCatalog(engine=database_engine),
            raw_store=raw,
            artifact_store=artifacts,
            router=ConversionRouter(
                routes={"text/markdown": MarkdownPassthroughConverter()}
            ),
        ),
    )
    worker = Worker(
        ledger=WorkLedger(engine=database_engine, settings=WorkLedgerSettings()),
        registry=registry,
    )
    result = worker.run_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.CONVERT,
        lane=ProcessingLane.STEADY,
    )
    assert result.outcome is RunResultOutcome.SUCCEEDED
    assert _CountingStore.reads == 0
    (card,) = (tmp_path / "artifacts").rglob("document.md")
    assert "- Not read: the file is larger than the 10-byte reading limit" in (
        card.read_text(encoding="utf-8")
    )


@pytest.mark.parametrize(
    ("mime", "filename", "body"),
    [
        ("text/markdown", "notes.md", _BODY),
        ("application/pdf", "scan.pdf", b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"),
    ],
)
def test_an_oversized_file_reaches_a_url_route(
    database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mime: str,
    filename: str,
    body: bytes,
) -> None:
    """D147: no size refusal or card when the route fetches the file by URL."""
    import dataclasses

    from rememberstack.core import file_card
    from rememberstack.core import format_registry
    from rememberstack.model import ConversionResult
    from rememberstack.model import FileHints

    original = format_registry.family_for_mime

    def small(*, mime: str):  # noqa: ANN202
        return dataclasses.replace(original(mime=mime), reading_limit_bytes=10)

    monkeypatch.setattr(format_registry, "family_for_mime", small)
    monkeypatch.setattr(file_card, "family_for_mime", small)

    class _PresigningStore(LocalFSObjectStore):
        reads = 0

        def read_bytes(self, *, key: ObjectKey) -> bytes:
            type(self).reads += 1
            return super().read_bytes(key=key)

        def presign_get(self, *, key: ObjectKey, ttl_s: int) -> str:
            return f"memory://{key.root}?ttl={ttl_s}"

    class _UrlRoute:
        accepts_url = True
        url_ttl_s = 60
        calls: list[tuple[int, str]] = []

        @property
        def name(self) -> str:
            return "remote"

        @property
        def version(self) -> str:
            return "remote-1"

        def convert(self, *, content: bytes, mime: str) -> ConversionResult:
            raise AssertionError("the bytes path must not run")

        def convert_from_url(
            self, *, url: str, size: int, mime: str, hints: FileHints
        ) -> ConversionResult:
            type(self).calls.append((size, mime))
            return MarkdownPassthroughConverter().convert(
                content=b"# Remote\n", mime="text/markdown"
            )

    raw = _PresigningStore(root=tmp_path / "raw")
    artifacts = LocalFSObjectStore(root=tmp_path / "artifacts")
    ingestor = UploadIngestor(
        catalog=DocumentCatalog(engine=database_engine),
        raw_store=raw,
        admission=ForgetCatalog(engine=database_engine),
        routable_mimes=frozenset({mime}),
    )
    ingestor.ingest_stored(
        deployment_id=_DEPLOYMENT_ID,
        key=_put(raw, "uploads/dddddddddddddddd", body),
        size=len(body),
        mime=mime,
        filename=filename,
    )
    registry = HandlerRegistry()
    registry.register(
        stage=PipelineStage.CONVERT,
        handler=ConvertHandler(
            catalog=DocumentCatalog(engine=database_engine),
            raw_store=raw,
            artifact_store=artifacts,
            router=ConversionRouter(routes={mime: _UrlRoute()}),
        ),
    )
    worker = Worker(
        ledger=WorkLedger(engine=database_engine, settings=WorkLedgerSettings()),
        registry=registry,
    )
    result = worker.run_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.CONVERT,
        lane=ProcessingLane.STEADY,
    )
    assert result.outcome is RunResultOutcome.SUCCEEDED
    assert _UrlRoute.calls == [(len(body), mime)]
    assert _PresigningStore.reads == 0


def test_a_refused_object_is_deleted_unless_a_content_keeps_it(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Refused uploads do not linger; a registered key's object is never deleted."""
    raw = LocalFSObjectStore(root=tmp_path / "raw")
    ingestor = _ingestor(engine=database_engine, raw=raw)

    refused = _put(raw, "uploads/rrrrrrrrrrrrrrrr", _BODY)
    with pytest.raises(StoredObjectRefusedError) as failure:
        ingestor.ingest_stored(
            deployment_id=_DEPLOYMENT_ID,
            key=refused,
            size=len(_BODY),
            mime="application/pdf",
            filename="notes.pdf",
        )
    assert isinstance(failure.value.refusal, ContentDetectionError)
    assert failure.value.raw_object_deleted is True
    run_discards(engine=database_engine, raw_store=raw, deployment_id=_DEPLOYMENT_ID)
    with pytest.raises(FileNotFoundError):
        raw.read_bytes(key=refused)
    # A discarded key is never kept: bytes landing there again are refused
    # and discarded again, even though the first item already finished.
    _put(raw, refused.root, _BODY)
    with pytest.raises(StoredObjectRefusedError) as again:
        ingestor.ingest_stored(
            deployment_id=_DEPLOYMENT_ID,
            key=refused,
            size=len(_BODY),
            mime="text/markdown",
            filename="notes.md",
        )
    assert isinstance(again.value.refusal, RawKeyDiscardedError)
    assert again.value.raw_object_deleted is True
    run_discards(engine=database_engine, raw_store=raw, deployment_id=_DEPLOYMENT_ID)
    with pytest.raises(FileNotFoundError):
        raw.read_bytes(key=refused)

    kept = _put(raw, "uploads/kkkkkkkkkkkkkkkk", _BODY)
    ingestor.ingest_stored(
        deployment_id=_DEPLOYMENT_ID,
        key=kept,
        size=len(_BODY),
        mime="text/markdown",
        filename="notes.md",
    )
    # A refused replay of a registered key keeps its object.
    with pytest.raises(StoredObjectRefusedError) as replay:
        ingestor.ingest_stored(
            deployment_id=_DEPLOYMENT_ID,
            key=kept,
            size=len(_BODY) + 1,
            mime="text/markdown",
            filename="notes.md",
        )
    assert replay.value.raw_object_deleted is False
    assert raw.read_bytes(key=kept) == _BODY
    with database_engine.connect() as connection:
        assert connection.execute(
            text("SELECT raw_uri FROM content_objects")
        ).one() == (kept.root,)

    # The sweeper's entry point applies the same rule to abandoned uploads.
    abandoned = _put(raw, "uploads/aaaaaaaaaaaaaaaa", b"never registered\n")
    for _ in range(2):  # a sweeper repeating itself leaves one item waiting
        assert (
            ingestor.discard_unregistered(deployment_id=_DEPLOYMENT_ID, key=abandoned)
            is True
        )
    assert [
        key
        for status, _, key in discard_items(engine=database_engine)
        if status == "pending"
    ] == [abandoned.root]
    run_discards(engine=database_engine, raw_store=raw, deployment_id=_DEPLOYMENT_ID)
    with pytest.raises(FileNotFoundError):
        raw.read_bytes(key=abandoned)
    assert (
        ingestor.discard_unregistered(deployment_id=_DEPLOYMENT_ID, key=abandoned)
        is True
    )
    assert (
        ingestor.discard_unregistered(deployment_id=_DEPLOYMENT_ID, key=kept) is False
    )
    assert raw.read_bytes(key=kept) == _BODY
    with pytest.raises(ValueError, match="uploads/"):
        ingestor.discard_unregistered(
            deployment_id=_DEPLOYMENT_ID, key=ObjectKey("a/b/original.md")
        )


def test_a_forget_cannot_finish_a_discard_recorded_after_it_read_the_items(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Forget reads, purges, then finishes by ID; a re-recording in between wins."""
    raw = LocalFSObjectStore(root=tmp_path / "raw")
    catalog = DocumentCatalog(engine=database_engine)
    key = _put(raw, "uploads/relanded000000001", _BODY)
    assert catalog.record_discard(
        deployment_id=_DEPLOYMENT_ID, key=key.root, content_hash=""
    )
    with database_engine.connect() as connection:
        read = pending_discards_on(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            content_hashes=(),
            doc_id=uuid4(),
        )
    assert [item_key for _, item_key in read] == [key.root]
    raw.purge_objects(keys=(key,), prefixes=())  # the forget's purge
    _put(raw, key.root, b"landed again\n")  # the client puts the key again
    assert catalog.record_discard(
        deployment_id=_DEPLOYMENT_ID,
        key=key.root,
        content_hash=hashlib.sha256(b"landed again\n").hexdigest(),
    )
    ForgetCatalog(engine=database_engine).finish_discards(
        processing_ids=tuple(item for item, _ in read)
    )
    # The new item still names the key, with the new bytes' hash.
    assert [
        (status, key_held)
        for status, _, key_held in discard_items(engine=database_engine)
        if status != "succeeded"
    ] == [("pending", key.root)]
    run_discards(engine=database_engine, raw_store=raw, deployment_id=_DEPLOYMENT_ID)
    with pytest.raises(FileNotFoundError):
        raw.read_bytes(key=key)


def test_a_re_recorded_key_keeps_every_forget_and_the_outage_backoff(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Superseding an item for other bytes leaves an unknown hash and its backoff."""
    raw = LocalFSObjectStore(root=tmp_path / "raw")
    catalog = DocumentCatalog(engine=database_engine)
    key = _put(raw, "uploads/overwritten0000001", _BODY)
    first = hashlib.sha256(_BODY).hexdigest()
    assert catalog.record_discard(
        deployment_id=_DEPLOYMENT_ID, key=key.root, content_hash=first
    )
    with database_engine.begin() as connection:
        backoff = connection.execute(
            text(
                "UPDATE processing_state SET status = 'failed',"
                " defer_reason = 'retry_backoff',"
                " not_before = now() + interval '20 minutes'"
                " WHERE stage = 'discard_object' RETURNING not_before"
            )
        ).scalar_one()
    second = hashlib.sha256(b"other bytes").hexdigest()
    assert catalog.record_discard(
        deployment_id=_DEPLOYMENT_ID, key=key.root, content_hash=second
    )
    with database_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT status::text, content_hash, not_before FROM processing_state"
                " WHERE stage = 'discard_object' AND status <> 'succeeded'"
            )
        ).all()
    assert [(status, content_hash) for status, content_hash, _ in rows] == [
        ("pending", "")
    ]
    assert rows[0][2] == backoff
    for forgotten in (first, second):
        with database_engine.connect() as connection:
            assert [
                item_key
                for _, item_key in pending_discards_on(
                    connection=connection,
                    deployment_id=_DEPLOYMENT_ID,
                    content_hashes=(forgotten,),
                    doc_id=uuid4(),
                )
            ] == [key.root]
