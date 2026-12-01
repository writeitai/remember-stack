"""D159 §5 test 9 with the flag: adding forgotten content back, deliberately.

Real PostgreSQL and the real E0 ingest, hide and sweeps over local object
stores. Without ``allow_forgotten`` forgotten content is refused; with it, it
is refused while the record is ``erasing`` and accepted afterwards under a
fresh ``doc_id``, releasing on the immutable record only what the request
matched. A lineage's other forgotten versions stay guarded, and a later
forget or ``forget-reapply`` erases only its own copy.
"""

from __future__ import annotations

from collections.abc import Iterator
import hashlib
import json
from pathlib import Path
from typing import Any
from typing import cast
from unittest.mock import MagicMock
from uuid import NAMESPACE_URL
from uuid import UUID
from uuid import uuid5

from alembic import command
from alembic.config import Config
from botocore.exceptions import ClientError
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters import OpenRouterSettings
from rememberstack.adapters.selfhost import LocalDirectoryWatcher
from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import DocumentForgottenError
from rememberstack.model import DocumentUpload
from rememberstack.model import Forget
from rememberstack.model import ForgetNotCompleteError
from rememberstack.model import ForgetStatus
from rememberstack.model import IngestedVersion
from rememberstack.model import ObjectKey
from rememberstack.model import ObjectStoreUnavailableError
from rememberstack.model import RunResultOutcome
from rememberstack.model import StoredObjectRefusedError
from rememberstack.profiles import SelfHostProfile
from rememberstack.profiles import SelfHostSettings
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import DocumentCatalog
from rememberstack.spine import ForgetCatalog
from rememberstack.spine import SyncCatalog
from rememberstack.spine.settings import load_database_settings
from rememberstack.workers import DocumentArchiver
from rememberstack.workers import SyncCycleRunner
from rememberstack.workers import SyncSettings
from rememberstack.workers import UploadIngestor
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("59300000-0000-0000-0000-000000000001")
_KIND = "filesystem"
_REF = "notes/plan.md"
_A = b"# Plan\n\nVersion A of the plan.\n"
_B = b"# Plan\n\nVersion B of the plan.\n"


def _hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head and expose the PostgreSQL engine."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for re-ingest proofs")
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()


class _Rig:
    """E0 ingest and the self-host forget over one deployment and local stores."""

    def __init__(self, *, engine: Engine, root: Path) -> None:
        self.engine = engine
        self.raw = LocalFSObjectStore(root=root / "raw")
        stores = cast(Any, self.raw)
        self.profile = SelfHostProfile(
            settings=SelfHostSettings(
                deployment_id=_DEPLOYMENT_ID, forget_quiet_period_s=0
            ),
            engine=engine,
            raw_store=stores,
            artifact_store=cast(Any, LocalFSObjectStore(root=root / "artifacts")),
            corpusfs_store=cast(Any, LocalFSObjectStore(root=root / "corpus")),
            model_provider=FakeModelProvider(),
            model_provider_settings=OpenRouterSettings(api_key="unused"),
        )
        self.catalog = ForgetCatalog(engine=engine)
        self.ingestor = UploadIngestor(
            catalog=DocumentCatalog(engine=engine),
            raw_store=self.raw,
            admission=self.catalog,
            routable_mimes=frozenset({"text/markdown"}),
        )

    def watched(
        self,
        content: bytes,
        *,
        allow: bool = False,
        ref: str = _REF,
        filename: str = "plan.md",
    ) -> IngestedVersion:
        return self.ingestor.ingest_observed(
            deployment_id=_DEPLOYMENT_ID,
            source_kind=_KIND,
            source_ref=ref,
            upload=self._upload(content=content, allow=allow, filename=filename),
            versioning_mode="snapshot",
            source_modified_at=None,
            source_version_ref=None,
            sync_cycle_id=None,
        )

    def upload(
        self, content: bytes, *, allow: bool = False, filename: str = "plan.md"
    ) -> IngestedVersion:
        return self.ingestor.ingest(
            deployment_id=_DEPLOYMENT_ID,
            upload=self._upload(content=content, allow=allow, filename=filename),
        )

    def forget(self, doc_id: UUID) -> UUID:
        forget, created = self.profile.forget().request(
            deployment_id=_DEPLOYMENT_ID, doc_id=doc_id
        )
        assert created
        return forget.forget_id

    def settle(self) -> None:
        """Run due work, sweeps included, until no record is erasing."""
        for _ in range(8):
            for result in self.profile.worker_loop(
                worker_class="llm", concurrency=1
            ).drain_due():
                assert result.outcome in {
                    RunResultOutcome.SUCCEEDED,
                    RunResultOutcome.NO_WORK,
                }
            if all(
                record.status is ForgetStatus.COMPLETE
                for record in self.catalog.records(deployment_id=_DEPLOYMENT_ID)
            ):
                return
        raise AssertionError("a forget never completed")

    def release(self, forget_id: UUID) -> dict[str, Any]:
        with self.engine.connect() as connection:
            return dict(
                connection.execute(
                    text(
                        "SELECT version_ids, content_hashes, source_identity_hash,"
                        " released_hashes, identity_released FROM forgets"
                        " WHERE forget_id = :f"
                    ),
                    {"f": forget_id},
                )
                .mappings()
                .one()
            )

    def rows(self, doc_id: UUID) -> int:
        with self.engine.connect() as connection:
            return connection.execute(
                text(
                    "SELECT (SELECT count(*) FROM documents WHERE doc_id = :d)"
                    " + (SELECT count(*) FROM document_versions WHERE doc_id = :d)"
                ),
                {"d": doc_id},
            ).scalar_one()

    def originals(self, doc_id: UUID) -> list[str]:
        return sorted(key.root for key in self.raw.iter_keys(prefix=f"{doc_id}/"))

    def backup(self, doc_id: UUID) -> dict[str, bytes]:
        """The lineage's stored originals, as a backup would hold them."""
        return {
            key: self.raw.read_bytes(key=ObjectKey(key))
            for key in self.originals(doc_id)
        }

    def restore(self, backup: dict[str, bytes]) -> None:
        """Put originals back, as restoring the object store from a backup does."""
        for key, content in backup.items():
            self.raw.write_bytes(
                key=ObjectKey(key), content=content, storage_class="hot"
            )

    @staticmethod
    def _upload(*, content: bytes, allow: bool, filename: str) -> DocumentUpload:
        return DocumentUpload(
            filename=filename,
            mime="text/markdown",
            content=content,
            allow_forgotten=allow,
        )


@pytest.fixture()
def rig(database_engine: Engine, tmp_path: Path) -> _Rig:
    """A fresh deployment per proof."""
    with database_engine.begin() as connection:
        connection.execute(text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="forget-reingest",
            name="Forget re-ingest proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
            knowledge_repo_uri="mem://knowledge.git",
        )
    )
    return _Rig(engine=database_engine, root=tmp_path)


def test_a_forgotten_lineage_comes_back_only_deliberately_and_only_once_erased(
    rig: _Rig,
) -> None:
    """Refused, refused while erasing, then re-added under a fresh doc_id."""
    first_a = rig.watched(_A)
    first_b = rig.watched(_B)
    old = first_a.doc_id
    assert first_b.doc_id == old and first_b.created
    old_backup = rig.backup(old)
    assert len(old_backup) == 2
    first = rig.forget(old)

    with pytest.raises(DocumentForgottenError):
        rig.watched(_A)
    with pytest.raises(ForgetNotCompleteError) as erasing:
        rig.watched(_A, allow=True)
    assert erasing.value.forget_id == first
    rig.settle()
    with pytest.raises(DocumentForgottenError):
        rig.watched(_A)

    readded = rig.watched(_A, allow=True)
    assert readded.created and readded.doc_id != old
    released = rig.release(first)
    assert released["released_hashes"] == [_hash(_A)]
    assert released["identity_released"] is True
    # The sweep keys never change.
    assert set(released["content_hashes"]) == {_hash(_A), _hash(_B)}
    assert set(released["version_ids"]) == {first_a.version_id, first_b.version_id}

    # Adding back A leaves B guarded, on this identity and on any other.
    with pytest.raises(DocumentForgottenError):
        rig.watched(_B)
    with pytest.raises(DocumentForgottenError):
        rig.upload(_B)
    # A is ordinary content again: identical bytes are the D55 no-op.
    again = rig.watched(_A)
    assert (again.doc_id, again.created) == (readded.doc_id, False)

    # After a restore of the object store, a reapply of the first record
    # while the replacement is live erases only the forgotten lineage's copy.
    kept = rig.originals(readded.doc_id)
    assert kept and rig.rows(readded.doc_id) == 2
    assert rig.originals(old) == []
    rig.restore(old_backup)
    assert rig.originals(old) == sorted(old_backup)
    assert rig.profile.forget()._service.reapply(  # noqa: SLF001
        deployment_id=_DEPLOYMENT_ID
    ) == (first,)
    rig.settle()
    assert rig.originals(readded.doc_id) == kept
    assert rig.rows(readded.doc_id) == 2
    assert rig.rows(old) == 0 and rig.originals(old) == []

    # A second forget of the re-added lineage erases it and guards it anew;
    # the third copy gets yet another doc_id.
    readded_backup = rig.backup(readded.doc_id)
    second = rig.forget(readded.doc_id)
    rig.settle()
    assert rig.rows(readded.doc_id) == 0 and rig.originals(readded.doc_id) == []
    with pytest.raises(DocumentForgottenError) as refused:
        rig.watched(_A)
    assert refused.value.forget_id == second
    third = rig.watched(_A, allow=True)
    assert third.doc_id not in {old, readded.doc_id}
    assert rig.release(second)["released_hashes"] == [_hash(_A)]

    # After another restore, reapplying both records erases each restored
    # copy and keeps the third, live one.
    kept = rig.originals(third.doc_id)
    rig.restore(old_backup)
    rig.restore(readded_backup)
    rig.profile.forget()._service.reapply(deployment_id=_DEPLOYMENT_ID)  # noqa: SLF001
    rig.settle()
    assert rig.originals(old) == [] and rig.originals(readded.doc_id) == []
    assert rig.originals(third.doc_id) == kept and rig.rows(third.doc_id) == 2


def test_a_forgotten_upload_comes_back_under_a_fresh_doc_id(rig: _Rig) -> None:
    """One-shot uploads are guarded by their bytes; the re-add is a new lineage."""
    base = uuid5(NAMESPACE_URL, f"rememberstack:upload:{_DEPLOYMENT_ID}:{_hash(_A)}")
    uploaded = rig.upload(_A)
    assert uploaded.doc_id == base
    forget_id = rig.forget(base)
    rig.settle()

    with pytest.raises(DocumentForgottenError):
        rig.upload(_A)
    readded = rig.upload(_A, allow=True)
    assert readded.created and readded.doc_id != base
    released = rig.release(forget_id)
    assert released["released_hashes"] == [_hash(_A)]
    # A one-shot upload's identity (its bytes) is guarded and released too.
    assert released["source_identity_hash"] is not None
    assert released["identity_released"] is True
    assert rig.upload(_A).doc_id == readded.doc_id


def test_a_caller_named_upload_identity_is_guarded_too(rig: _Rig) -> None:
    """`source_kind=upload` with a ref of the caller's own cannot come back early."""
    named = rig.ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="upload",
        source_ref="plan.md",
        upload=DocumentUpload(filename="plan.md", mime="text/markdown", content=_A),
        versioning_mode="snapshot",
        source_modified_at=None,
        source_version_ref=None,
        sync_cycle_id=None,
    )
    forget_id = rig.forget(named.doc_id)
    for allow, refusal in (
        (False, DocumentForgottenError),
        (True, ForgetNotCompleteError),
    ):
        with pytest.raises(refusal):
            rig.ingestor.ingest_observed(
                deployment_id=_DEPLOYMENT_ID,
                source_kind="upload",
                source_ref="plan.md",
                upload=DocumentUpload(
                    filename="plan.md",
                    mime="text/markdown",
                    content=_B,
                    allow_forgotten=allow,
                ),
                versioning_mode="snapshot",
                source_modified_at=None,
                source_version_ref=None,
                sync_cycle_id=None,
            )
    rig.settle()
    assert rig.rows(named.doc_id) == 0
    assert rig.release(forget_id)["identity_released"] is False


def test_an_upload_named_by_its_first_bytes_hash_is_guarded(rig: _Rig) -> None:
    """A lineage whose source_ref is version A's hash keeps its identity guard."""

    def named(content: bytes, *, allow: bool = False) -> IngestedVersion:
        return rig.ingestor.ingest_observed(
            deployment_id=_DEPLOYMENT_ID,
            source_kind="upload",
            source_ref=_hash(_A),
            upload=DocumentUpload(
                filename="plan.md",
                mime="text/markdown",
                content=content,
                allow_forgotten=allow,
            ),
            versioning_mode="snapshot",
            source_modified_at=None,
            source_version_ref=None,
            sync_cycle_id=None,
        )

    first = named(_A)
    assert named(_B).doc_id == first.doc_id
    rig.forget(first.doc_id)
    with pytest.raises(ForgetNotCompleteError):
        named(b"# Plan\n\nVersion C of the plan.\n", allow=True)
    rig.settle()
    assert rig.rows(first.doc_id) == 0


def test_a_re_add_releases_only_its_own_lineage_and_ids_never_collide(
    rig: _Rig,
) -> None:
    """Another forgotten document with the same bytes keeps its guard."""
    watched = rig.watched(_A)
    uploaded = rig.upload(_A)
    assert uploaded.doc_id != watched.doc_id
    watched_forget = rig.forget(watched.doc_id)
    upload_forget = rig.forget(uploaded.doc_id)
    # A shared-byte match that is still erasing refuses the flagged re-add.
    with pytest.raises(ForgetNotCompleteError):
        rig.watched(_A, allow=True)
    rig.settle()

    readded = rig.watched(_A, allow=True)
    assert rig.release(watched_forget)["released_hashes"] == [_hash(_A)]
    assert rig.release(upload_forget)["released_hashes"] == []
    with pytest.raises(DocumentForgottenError) as refused:
        rig.upload(_A)
    assert refused.value.forget_id == upload_forget

    # A replacement ID never equals another identity's ID, whatever its ref.
    neighbour = rig.watched(_B, ref=f"{_REF}:forgotten:1")
    assert neighbour.created
    assert neighbour.doc_id != readded.doc_id
    assert rig.rows(neighbour.doc_id) == 2 and rig.rows(readded.doc_id) == 2


def test_a_stored_object_waits_out_the_erasure_and_then_comes_back(rig: _Rig) -> None:
    """`ingest_stored`: refused while erasing, kept, then added back by retry."""
    uploaded = rig.upload(_A)
    forget_id = rig.forget(uploaded.doc_id)
    key = ObjectKey("uploads/stored-plan-0000000001")
    rig.raw.write_bytes(key=key, content=_A, storage_class="hot")

    def stored(*, allow: bool) -> IngestedVersion:
        return rig.ingestor.ingest_stored(
            deployment_id=_DEPLOYMENT_ID,
            key=key,
            size=len(_A),
            mime="text/markdown",
            filename="plan.md",
            allow_forgotten=allow,
        )

    with pytest.raises(ForgetNotCompleteError):
        stored(allow=True)
    # Staged forgotten bytes are not left behind for no record to erase.
    assert list(rig.raw.iter_keys(prefix="uploads/")) == []
    rig.settle()
    rig.raw.write_bytes(key=key, content=_A, storage_class="hot")
    readded = stored(allow=True)
    assert readded.created and readded.doc_id != uploaded.doc_id
    assert rig.release(forget_id)["released_hashes"] == [_hash(_A)]
    assert rig.raw.read_bytes(key=key) == _A

    other = ObjectKey("uploads/stored-plan-0000000002")
    rig.raw.write_bytes(key=other, content=_B, storage_class="hot")
    rig.forget(rig.upload(_B).doc_id)
    rig.settle()
    with pytest.raises(StoredObjectRefusedError) as refused:
        rig.ingestor.ingest_stored(
            deployment_id=_DEPLOYMENT_ID,
            key=other,
            size=len(_B),
            mime="text/markdown",
            filename="plan.md",
        )
    assert isinstance(refused.value.refusal, DocumentForgottenError)


@pytest.mark.parametrize("entry_point", ["ingest", "ingest_observed"])
@pytest.mark.parametrize("allow_forgotten", [False, True])
@pytest.mark.parametrize("cleanup_timing", ["erasing", "complete", "shared"])
def test_byte_ingest_keeps_the_forget_refusal_and_sweeps_after_purge_fails(
    rig: _Rig,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    entry_point: str,
    allow_forgotten: bool,
    cleanup_timing: str,
) -> None:
    if entry_point == "ingest":
        seed, ingest = rig.watched, rig.upload
    else:
        seed, ingest = rig.upload, rig.watched
    shared = ingest(_A) if cleanup_timing == "shared" else None
    uploaded = seed(_A)
    write = rig.raw.write_bytes
    purge = rig.raw.purge_objects
    written_key: ObjectKey | None = None
    forget_id: UUID | None = None
    filename = "refused-plan.privateextension"

    def write_then_forget(
        *, key: ObjectKey, content: bytes, storage_class: str
    ) -> None:
        nonlocal written_key, forget_id
        write(key=key, content=content, storage_class=storage_class)
        written_key = key
        forget_id = rig.forget(uploaded.doc_id)

    def fail_purge(
        *, keys: tuple[ObjectKey, ...], prefixes: tuple[ObjectKey, ...]
    ) -> int:
        assert keys == (written_key,) and not prefixes
        if cleanup_timing == "complete":
            # The queued sweeps can finish while this request is in its
            # immediate cleanup, before it records the refused object.
            with monkeypatch.context() as during_sweep:
                during_sweep.setattr(rig.raw, "purge_objects", purge)
                rig.settle()
        raise ObjectStoreUnavailableError(
            operation="DeleteObject",
            cause_type="ClientError",
            provider_code="SlowDown",
            provider_status_code=503,
        ) from ClientError(
            {
                "Error": {
                    "Code": "SlowDown",
                    "Message": f"could not delete {filename}",
                },
                "ResponseMetadata": {"HTTPStatusCode": 503},
            },
            "DeleteObject",
        )

    monkeypatch.setattr(rig.raw, "write_bytes", write_then_forget)
    monkeypatch.setattr(rig.raw, "purge_objects", fail_purge)
    refusal = ForgetNotCompleteError if allow_forgotten else DocumentForgottenError
    with pytest.raises(refusal) as caught:
        ingest(_A, allow=allow_forgotten, filename=filename)

    assert written_key is not None
    assert forget_id is not None and caught.value.forget_id == forget_id
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert rig.raw.read_bytes(key=written_key) == _A
    assert not DocumentCatalog(engine=rig.engine).raw_object_registered(
        deployment_id=_DEPLOYMENT_ID, key=written_key.root
    )
    (record,) = [
        r
        for r in caplog.records
        if r.__dict__.get("error_code") == "stored_upload_cleanup_failed"
    ]
    assert record.__dict__["operation"] == "DeleteObject"
    assert record.__dict__["provider_code"] == "SlowDown"
    assert record.exc_info is None
    assert filename not in caplog.text
    with rig.engine.connect() as connection:
        collected = connection.execute(
            text("SELECT collected FROM forgets WHERE forget_id = :f"), {"f": forget_id}
        ).scalar_one()
    assert written_key.root.endswith("/original.privateextension")
    assert collected["object_keys"] == [written_key.root.rsplit("/", 1)[0] + "/"]
    assert rig.catalog.record(
        deployment_id=_DEPLOYMENT_ID, forget_id=forget_id
    ).status is (ForgetStatus.ERASING)

    monkeypatch.setattr(rig.raw, "purge_objects", purge)
    rig.settle()
    with pytest.raises(FileNotFoundError):
        rig.raw.read_bytes(key=written_key)
    if shared is not None:
        assert rig.backup(shared.doc_id) == {
            f"{shared.doc_id}/{_hash(_A)}/original.md": _A
        }


def test_refused_upload_recorded_at_finish_requires_another_sweep(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    forget_id = rig.forget(rig.watched(_A).doc_id)
    other = rig.catalog.lineage_doc_id(
        deployment_id=_DEPLOYMENT_ID, source_kind="upload", source_ref=_hash(_A)
    )
    key = ObjectKey(f"{other}/{_hash(_A)}/original.txt")
    finish = rig.catalog.finish
    recorded = False

    def finish_after_refused_put(
        self: ForgetCatalog,
        *,
        forget: Forget,
        blocking_k_paths: tuple[str, ...],
        series: str,
        refused_upload_revision: str,
    ) -> ForgetStatus | None:
        nonlocal recorded
        late_upload = not recorded
        if late_upload:
            recorded = True
            rig.raw.write_bytes(key=key, content=_A, storage_class="hot")
            self.record_refused_upload(
                deployment_id=_DEPLOYMENT_ID, forget_id=forget_id, key=key
            )
        status = finish(
            forget=forget,
            blocking_k_paths=blocking_k_paths,
            series=series,
            refused_upload_revision=refused_upload_revision,
        )
        if late_upload:
            assert status is None
        return status

    monkeypatch.setattr(ForgetCatalog, "finish", finish_after_refused_put)
    rig.settle()
    assert recorded
    with pytest.raises(FileNotFoundError):
        rig.raw.read_bytes(key=key)


@pytest.mark.parametrize("forget_at_registration", [False, True])
@pytest.mark.parametrize("removed_before_error", [False, True])
def test_staged_upload_forget_refusal_survives_cleanup_failure(
    rig: _Rig,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    forget_at_registration: bool,
    removed_before_error: bool,
) -> None:
    uploaded = rig.upload(_A)
    forget_id: UUID | None = None
    if forget_at_registration:
        record_upload = DocumentCatalog.record_upload

        def forget_then_register(
            catalog: DocumentCatalog, **kwargs: Any
        ) -> IngestedVersion:
            nonlocal forget_id
            forget_id = rig.forget(uploaded.doc_id)
            return record_upload(catalog, **kwargs)

        monkeypatch.setattr(DocumentCatalog, "record_upload", forget_then_register)
    else:
        forget_id = rig.forget(uploaded.doc_id)
    key = ObjectKey("uploads/refused-plan-00000001")
    rig.raw.write_bytes(key=key, content=_A, storage_class="hot")
    purge = rig.raw.purge_objects

    def fail_purge(
        *, keys: tuple[ObjectKey, ...], prefixes: tuple[ObjectKey, ...]
    ) -> int:
        if removed_before_error:
            assert purge(keys=keys, prefixes=prefixes) == 1
        raise ObjectStoreUnavailableError(
            operation="ListMultipartUploads", cause_type="EndpointConnectionError"
        )

    monkeypatch.setattr(rig.raw, "purge_objects", fail_purge)
    with pytest.raises(ForgetNotCompleteError) as caught:
        rig.ingestor.ingest_stored(
            deployment_id=_DEPLOYMENT_ID,
            key=key,
            size=len(_A),
            mime="text/markdown",
            filename="plan.md",
            allow_forgotten=True,
        )

    assert forget_id is not None
    assert caught.value.forget_id == forget_id
    assert rig.release(forget_id)["released_hashes"] == []
    if removed_before_error:
        with pytest.raises(FileNotFoundError):
            rig.raw.read_bytes(key=key)
    else:
        assert rig.raw.read_bytes(key=key) == _A
    assert not DocumentCatalog(engine=rig.engine).raw_object_registered(
        deployment_id=_DEPLOYMENT_ID, key=key.root
    )
    (record,) = [
        r
        for r in caplog.records
        if r.__dict__.get("error_code") == "stored_upload_cleanup_failed"
    ]
    assert record.__dict__["operation"] == "ListMultipartUploads"
    assert record.exc_info is None
    monkeypatch.setattr(rig.raw, "purge_objects", purge)
    rig.settle()
    with pytest.raises(FileNotFoundError):
        rig.raw.read_bytes(key=key)


@pytest.mark.parametrize("transient", [False, True], ids=["permanent", "transient"])
def test_failed_forget_error_record_does_not_export_purge_chain(
    rig: _Rig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    transient: bool,
) -> None:
    uploaded = rig.upload(_A)
    forget_id = rig.forget(uploaded.doc_id)
    filename = "forgotten-customer-agreement.pdf"
    code = "SlowDown" if transient else "AccessDenied"
    status = 503 if transient else 403

    def fail_purge(**kwargs: Any) -> int:
        provider_error = ClientError(
            {
                "Error": {"Code": code, "Message": f"could not delete {filename}"},
                "ResponseMetadata": {"HTTPStatusCode": status},
            },
            "DeleteObject",
        )
        if transient:
            raise ObjectStoreUnavailableError(
                operation="DeleteObject",
                cause_type="ClientError",
                provider_code=code,
                provider_status_code=status,
            ) from provider_error
        raise provider_error

    def fail_record_error(catalog: ForgetCatalog, **kwargs: Any) -> None:
        raise RuntimeError("could not update the forget record")

    monkeypatch.setattr(rig.raw, "purge_objects", fail_purge)
    monkeypatch.setattr(ForgetCatalog, "record_error", fail_record_error)
    with rig.engine.connect() as connection:
        processing_id = connection.execute(
            text(
                "SELECT processing_id FROM processing_state WHERE stage='forget' AND target_id=:id"
            ),
            {"id": forget_id},
        ).scalar_one()
    capsys.readouterr()
    assert (
        rig.profile.run_task(processing_id=processing_id).outcome
        is RunResultOutcome.RETRY_SCHEDULED
    )
    with rig.engine.connect() as connection:
        last_error = connection.execute(
            text("SELECT last_error FROM processing_state WHERE processing_id=:id"),
            {"id": processing_id},
        ).scalar_one()
    output = capsys.readouterr().out
    assert filename not in last_error
    assert filename not in output
    assert filename not in caplog.text
    telemetry = json.loads(output)
    assert "exception" not in telemetry
    assert last_error == "RuntimeError"
    (sweep_failure,) = [
        record
        for record in caplog.records
        if record.__dict__.get("error_code") == "forget_sweep_failed"
    ]
    assert sweep_failure.exc_info is None
    assert sweep_failure.__dict__["exception_type"] == (
        "ObjectStoreUnavailableError" if transient else "ClientError"
    )
    if transient:
        assert sweep_failure.__dict__["operation"] == "DeleteObject"
        assert sweep_failure.__dict__["provider_code"] == "SlowDown"
    attributes = {a["name"]: a["value"] for a in telemetry["attributes"]}
    assert attributes["outcome"] == "retry_scheduled"
    assert attributes["exception_type"] == "RuntimeError"
    assert "cause_type" not in attributes
    assert "object_store_error_code" not in attributes


def test_a_connector_resync_skips_the_forgotten_file(rig: _Rig, tmp_path: Path) -> None:
    """The watched file still exists; the next cycle neither adds nor fails it."""
    folder = tmp_path / "watched"
    folder.mkdir()
    (folder / "plan.md").write_bytes(_A)
    runner = SyncCycleRunner(
        catalog=SyncCatalog(engine=rig.engine),
        ingestor=rig.ingestor,
        archiver=DocumentArchiver(engine=rig.engine, profile_refresher=MagicMock()),
        settings=SyncSettings(debounce_quiet_seconds=0.0),
    )

    def cycle() -> Any:
        return runner.run_cycle(
            deployment_id=_DEPLOYMENT_ID,
            source_kind="watched_directory",
            source=LocalDirectoryWatcher(root=folder),
        )

    first = cycle()
    assert len(first.ingested) == 1
    with rig.engine.connect() as connection:
        doc_id = connection.execute(
            text("SELECT doc_id FROM documents WHERE source_kind = 'watched_directory'")
        ).scalar_one()
    rig.forget(doc_id)
    rig.settle()

    again = cycle()
    assert (again.ingested, again.failed) == ((), 0)
    with rig.engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM documents"
                    " WHERE source_kind = 'watched_directory'"
                )
            ).scalar_one()
            == 0
        )
