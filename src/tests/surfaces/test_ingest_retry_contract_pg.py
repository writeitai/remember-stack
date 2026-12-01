"""D165 retry proofs through POST /ingest, with PostgreSQL and a faulted raw store."""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Iterator
from concurrent.futures import Future
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial
import hashlib
from io import StringIO
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import cast
from uuid import UUID

from alembic import command
from alembic.config import Config
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
import httpx
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from remember import Client
from remember import MemoryApiError
from remember import VersionKeyConflict
from remember.mcp_bridge import McpBridge
from remember.models import DocumentSearchFilters
from remember.models import IngestedVersion
from remember.models import TagCreate
from rememberstack.adapters import OpenRouterSettings
from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.adapters.selfhost import MinIOObjectStore
from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.core.storage_routing import COLD
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import ForgetStatus
from rememberstack.model import ObjectKey
from rememberstack.model import ObjectStoreUnavailableError
from rememberstack.model import PipelineStage
from rememberstack.model import RunResultOutcome
from rememberstack.profiles import SelfHostProfile
from rememberstack.profiles import SelfHostSettings
from rememberstack.profiles.selfhost import _SelfHostDocumentArchive
from rememberstack.profiles.selfhost_forget import SelfHostForgetRequests
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import DocumentCatalog
from rememberstack.spine import DocumentInventory
from rememberstack.spine import DocumentSearch
from rememberstack.spine import ForgetCatalog
from rememberstack.spine import WorkLedger
from rememberstack.spine import WorkLedgerSettings
from rememberstack.spine.effective_time import EffectiveTimeCatalog
from rememberstack.spine.settings import load_database_settings
from rememberstack.spine.tags import TagCatalog
from rememberstack.surfaces import build_api
from rememberstack.surfaces import OperationMcpServer
from rememberstack.surfaces import QueryEngine
from rememberstack.surfaces.http_api import PipelineReadinessPort
from rememberstack.surfaces.operation_surface import OperationSurface
from rememberstack.workers import HandlerRegistry
from rememberstack.workers import UploadIngestor
from rememberstack.workers import Worker
from tests.database_reset import reset_database

_DEPLOYMENT = UUID("d1650000-0000-0000-0000-000000000001")
_KIND = "drive"
_A = b"# Policy\n\nEdition A.\n"
_B = b"# Policy\n\nEdition B.\n"
_START = "2026-01-01T00:00:00Z"
_TAG = "project:policy"


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head to the configured PostgreSQL integration database."""
    try:
        url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for PostgreSQL proofs")
    config = Config(str(Path(__file__).resolve().parents[3] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(url)
    try:
        yield engine
    finally:
        engine.dispose()


def _outage(operation: str) -> ObjectStoreUnavailableError:
    return ObjectStoreUnavailableError(
        operation=operation,
        cause_type="ClientError",
        provider_code="ServiceUnavailable",
        provider_status_code=503,
    )


class _RawStore(LocalFSObjectStore):
    """Inject a fault at the write or on either side of the cleanup delete."""

    fail_write = False
    fail_purge: str | None = None
    after_write: Callable[[], None] | None = None

    def write_bytes(
        self, *, key: ObjectKey, content: bytes, storage_class: str
    ) -> None:
        if self.fail_write:
            self.fail_write = False
            raise _outage("PutObject")
        super().write_bytes(key=key, content=content, storage_class=storage_class)
        after_write, self.after_write = self.after_write, None
        if after_write is not None:
            after_write()

    def purge_objects(
        self,
        *,
        keys: tuple[ObjectKey, ...],
        prefixes: tuple[ObjectKey, ...],
        before_write: Callable[[], None] | None = None,
        keep: tuple[ObjectKey, ...] = (),
    ) -> int:
        failure, self.fail_purge = self.fail_purge, None
        if failure == "access-denied":
            raise ClientError(
                error_response={
                    "Error": {"Code": "AccessDenied", "Message": "Access Denied"},
                    "ResponseMetadata": {"HTTPStatusCode": 403},
                },
                operation_name="DeleteObject",
            )
        if failure == "before-delete":
            raise _outage("DeleteObject")
        removed = super().purge_objects(
            keys=keys, prefixes=prefixes, before_write=before_write, keep=keep
        )
        if failure == "after-delete":
            raise _outage("DeleteObject")
        return removed


class _Rig:
    """Real E0, tags and forget over one database and temporary object stores."""

    def __init__(self, *, engine: Engine, root: Path) -> None:
        self.engine = engine
        self.raw = _RawStore(root=root / "raw")
        self.admission = ForgetCatalog(engine=engine)
        self.tags = TagCatalog(engine=engine)
        self.ingestor = UploadIngestor(
            catalog=DocumentCatalog(engine=engine),
            raw_store=self.raw,
            admission=self.admission,
            routable_mimes=frozenset({"text/markdown"}),
        )
        self.profile = SelfHostProfile(
            settings=SelfHostSettings(
                deployment_id=_DEPLOYMENT, forget_quiet_period_s=0
            ),
            engine=engine,
            raw_store=cast(MinIOObjectStore, self.raw),
            artifact_store=cast(
                MinIOObjectStore, LocalFSObjectStore(root=root / "art")
            ),
            corpusfs_store=cast(
                MinIOObjectStore, LocalFSObjectStore(root=root / "corpus")
            ),
            model_provider=FakeModelProvider(),
            model_provider_settings=OpenRouterSettings(api_key="unused"),
        )
        self.http = TestClient(
            build_api(
                engine=cast(QueryEngine, object()),
                deployment_id=_DEPLOYMENT,
                ingest=self.ingestor,
                documents=DocumentInventory(engine=engine),
                document_search=DocumentSearch(engine=engine),
                tags=self.tags,
                effective_time=EffectiveTimeCatalog(engine=engine),
                forget=SelfHostForgetRequests(engine=engine),
            )
        )

    def post(self, ref: str, content: bytes, **params: str) -> httpx.Response:
        return self.http.post(
            "/ingest",
            params={
                "filename": "policy.md",
                "mime": "text/markdown",
                "source_kind": _KIND,
                "source_ref": ref,
                **params,
            },
            content=content,
        )

    def ingest(self, ref: str, content: bytes, **params: str) -> UUID:
        response = self.post(ref, content, **params)
        assert response.status_code == 200, response.text
        assert response.json()["created"] is True
        return UUID(response.json()["version_id"])

    def doc_id(self, ref: str) -> UUID:
        return self.admission.lineage_doc_id(
            deployment_id=_DEPLOYMENT, source_kind=_KIND, source_ref=ref
        )

    def versions(self, doc: UUID) -> list[tuple[UUID, str, str | None]]:
        """Read every version in registration order, including the latest."""
        with self.engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT version_id, content_hash, version_key FROM document_versions"
                    " WHERE doc_id = :doc ORDER BY version_no"
                ),
                {"doc": doc},
            )
            return [(row.version_id, row.content_hash, row.version_key) for row in rows]

    def work_count(self) -> int:
        with self.engine.connect() as connection:
            return connection.execute(
                text("SELECT count(*) FROM processing_state")
            ).scalar_one()

    def objects(self) -> dict[str, bytes]:
        return {
            key.root: self.raw.read_bytes(key=key)
            for key in self.raw.iter_keys(prefix="")
        }

    def tag_ids(self, doc: UUID) -> set[UUID]:
        with self.engine.connect() as connection:
            return set(
                connection.execute(
                    text("SELECT tag_id FROM document_tags WHERE doc_id = :doc"),
                    {"doc": doc},
                ).scalars()
            )

    def live_periods(self, doc: UUID) -> list[datetime]:
        with self.engine.connect() as connection:
            return list(
                connection.execute(
                    text(
                        "SELECT effective_from FROM document_effective_periods"
                        " WHERE doc_id = :doc AND retracted_at IS NULL ORDER BY effective_from"
                    ),
                    {"doc": doc},
                ).scalars()
            )

    def forget(self, doc: UUID) -> None:
        response = self.http.post(f"/documents/{doc}/forget")
        assert response.status_code == 202, response.text
        forget_id = UUID(response.json()["forget_id"])
        registry = HandlerRegistry()
        self.profile.forget().register(registry=registry)
        worker = Worker(
            ledger=WorkLedger(engine=self.engine, settings=WorkLedgerSettings()),
            registry=registry,
        )
        for _ in range(5):
            assert (
                worker.run_one(
                    deployment_id=_DEPLOYMENT, stage=PipelineStage.FORGET, lane=None
                ).outcome
                is RunResultOutcome.SUCCEEDED
            )
            if (
                self.admission.record(
                    deployment_id=_DEPLOYMENT, forget_id=forget_id
                ).status
                is ForgetStatus.COMPLETE
            ):
                return
        pytest.fail("forget sweep did not complete")


@pytest.fixture
def rig(database_engine: Engine, tmp_path: Path) -> Iterator[_Rig]:
    with database_engine.begin() as connection:
        connection.execute(text("TRUNCATE TABLE deployments, tags CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT,
            slug="d165-retries",
            name="D165 retries",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )
    state = _Rig(engine=database_engine, root=tmp_path)
    with state.http:
        yield state


def _hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _key(doc: UUID, content: bytes) -> str:
    return f"{doc}/{_hash(content)}/original.md"


def _assert_outage(response: httpx.Response) -> None:
    assert response.status_code == 503
    assert response.json() == {
        "detail": {
            "code": "object_store_unavailable",
            "message": "object store temporarily unavailable",
            "retryable": True,
        }
    }


def test_keyless_replay_after_post_commit_503_and_b_appends_a(rig: _Rig) -> None:
    """(a) The cleanup failed after A committed. A replay sees B and appends A."""
    rig.ingest("X", _A)
    x, y = rig.doc_id("X"), rig.doc_id("Y")
    rig.raw.fail_purge = "before-delete"
    _assert_outage(rig.post("Y", _A))
    [(first_a, _, _)] = rig.versions(y)
    assert rig.objects() == {_key(x, _A): _A, _key(y, _A): _A}
    assert rig.work_count() == 2

    b = rig.ingest("Y", _B)
    replay_a = rig.ingest("Y", _A)
    assert rig.versions(y) == [
        (first_a, _hash(_A), None),
        (b, _hash(_B), None),
        (replay_a, _hash(_A), None),
    ]
    assert rig.work_count() == 4
    assert rig.objects() == {_key(x, _A): _A, _key(y, _B): _B}


@pytest.mark.parametrize("forget_ref", ["X", "Y"])
def test_refused_period_keeps_copy_until_its_own_lineage_is_forgotten(
    rig: _Rig, forget_ref: str
) -> None:
    """(a2) The refused copy lives under Y even though X owns the registered original."""
    xa = rig.ingest("X", _A)
    yb = rig.ingest("Y", _B, effective_from=_START)
    x, y = rig.doc_id("X"), rig.doc_id("Y")
    work = rig.work_count()

    reply = rig.post("Y", _A, effective_from=_START)
    assert reply.status_code == 409
    assert reply.json()["detail"]["code"] == "effective_period_conflict"
    assert reply.json()["detail"]["version_id"] == str(yb)
    assert rig.versions(y) == [(yb, _hash(_B), None)]
    assert rig.work_count() == work
    assert rig.objects() == {_key(x, _A): _A, _key(y, _B): _B, _key(y, _A): _A}

    rig.forget(x if forget_ref == "X" else y)
    if forget_ref == "X":
        assert rig.versions(x) == []
        assert rig.versions(y) == [(yb, _hash(_B), None)]
        assert rig.objects() == {_key(y, _B): _B, _key(y, _A): _A}
    else:
        assert rig.versions(y) == []
        assert rig.versions(x) == [(xa, _hash(_A), None)]
        assert rig.objects() == {_key(x, _A): _A}


def test_refused_first_ingest_leaves_an_object_under_an_unforgettable_doc_id(
    rig: _Rig,
) -> None:
    """(a2) The tag disappears after preflight. Registration rolls back the new doc_id."""
    sdk = Client(client=rig.http)
    tag = sdk.create_tag(name=_TAG, description="Policy")
    doc = rig.doc_id("Y")

    def delete_tag() -> None:
        rig.tags.delete_tag(deployment_id=_DEPLOYMENT, tag=str(tag.tag_id))

    rig.raw.after_write = delete_tag
    reply = rig.post("Y", _A, tags=_TAG)
    assert reply.status_code == 422
    assert reply.json()["detail"]["code"] == "unknown_tag"
    assert reply.json()["detail"]["tags"] == [_TAG]
    assert rig.versions(doc) == []
    assert rig.work_count() == 0
    assert rig.objects() == {_key(doc, _A): _A}
    forget = rig.http.post(f"/documents/{doc}/forget")
    assert (forget.status_code, forget.json()) == (
        404,
        {"detail": "document_not_found"},
    )
    assert rig.objects() == {_key(doc, _A): _A}


def test_keyed_replay_after_post_commit_delete_and_b_refuses_with_owner(
    rig: _Rig,
) -> None:
    """(b) The replay recreates the removed copy but cannot append a version for the key."""
    x_a = rig.ingest("X", _A)
    x, y = rig.doc_id("X"), rig.doc_id("Y")
    rig.raw.fail_purge = "after-delete"
    _assert_outage(rig.post("Y", _A, version_key="a"))
    [(first_a, _, key)] = rig.versions(y)
    assert key == "a"
    assert rig.work_count() == 2
    assert rig.objects() == {_key(x, _A): _A}

    b = rig.ingest("Y", _B, version_key="b")
    assert rig.work_count() == 3
    reply = rig.post("Y", _A, version_key="a")
    assert reply.status_code == 409
    assert reply.json() == {
        "detail": {
            "code": "version_key_conflict",
            "message": f"version_key 'a' already names version {first_a}",
            "version_id": str(first_a),
            "version_key": "a",
        }
    }
    assert rig.versions(y) == [(first_a, _hash(_A), "a"), (b, _hash(_B), "b")]
    assert rig.work_count() == 3
    assert rig.objects() == {_key(x, _A): _A, _key(y, _B): _B, _key(y, _A): _A}

    with httpx.Client(
        base_url=rig.http.base_url,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(reply.status_code, content=reply.content)
        ),
    ) as http:
        with pytest.raises(VersionKeyConflict) as conflict:
            Client(client=http).ingest(
                content=_A,
                filename="policy.md",
                source_kind=_KIND,
                source_ref="Y",
                version_key="a",
            )
    assert (conflict.value.version_id, conflict.value.version_key) == (first_a, "a")

    rig.forget(y)
    assert rig.versions(y) == []
    assert rig.versions(x) == [(x_a, _hash(_A), None)]
    assert rig.objects() == {_key(x, _A): _A}


def test_keyed_replay_after_pre_commit_503_and_b_creates_a(rig: _Rig) -> None:
    """(c) A's unclaimed key allows its first commit, after B."""
    doc = rig.doc_id("Y")
    rig.raw.fail_write = True
    _assert_outage(rig.post("Y", _A, version_key="a"))
    assert rig.versions(doc) == []
    assert rig.work_count() == 0
    assert rig.objects() == {}

    b = rig.ingest("Y", _B, version_key="b")
    a = rig.ingest("Y", _A, version_key="a")
    assert rig.versions(doc) == [(b, _hash(_B), "b"), (a, _hash(_A), "a")]
    assert rig.work_count() == 2
    assert rig.objects() == {_key(doc, _B): _B, _key(doc, _A): _A}


def _pause_after_write(rig: _Rig) -> tuple[Event, Event]:
    started, release = Event(), Event()

    def pause() -> None:
        started.set()
        assert release.wait(30), "ingest was never unblocked"

    rig.raw.after_write = pause
    return started, release


def test_keyless_first_attempt_can_commit_after_its_retry_and_b(rig: _Rig) -> None:
    """(d) Registration order follows arrival at the catalog, including the delayed A1."""
    doc = rig.doc_id("Y")
    started, release = _pause_after_write(rig)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(rig.post, "Y", _A)
        try:
            assert started.wait(30), "first attempt did not reach raw storage"
            assert rig.versions(doc) == []
            assert rig.work_count() == 0
            assert rig.objects() == {_key(doc, _A): _A}
            replay = rig.ingest("Y", _A)
            b = rig.ingest("Y", _B)
            assert rig.versions(doc)[-1] == (b, _hash(_B), None)
        finally:
            release.set()
        reply = first.result(timeout=30)
    assert reply.status_code == 200
    assert reply.json()["created"] is True
    first_a = UUID(reply.json()["version_id"])
    assert rig.versions(doc) == [
        (replay, _hash(_A), None),
        (b, _hash(_B), None),
        (first_a, _hash(_A), None),
    ]
    assert rig.work_count() == 3
    assert rig.objects() == {_key(doc, _A): _A, _key(doc, _B): _B}


@pytest.mark.parametrize("fail_purge", ["before-delete", "after-delete"])
def test_stored_ingest_post_commit_cleanup_can_remove_the_retry_key(
    rig: _Rig, fail_purge: str
) -> None:
    """(e0) Registration already committed on either side of the cleanup delete."""
    rig.ingest("X", _A)
    kept = _key(rig.doc_id("X"), _A)
    staged = ObjectKey("uploads/0123456789abcdef")
    rig.raw.write_bytes(key=staged, content=_A, storage_class=COLD)
    register = partial(
        rig.ingestor.ingest_stored,
        deployment_id=_DEPLOYMENT,
        key=staged,
        size=len(_A),
        mime="text/markdown",
        filename="policy.md",
    )
    doc = rig.admission.lineage_doc_id(
        deployment_id=_DEPLOYMENT, source_kind="upload", source_ref=_hash(_A)
    )
    rig.raw.fail_purge = fail_purge
    with pytest.raises(ObjectStoreUnavailableError):
        register()
    [(committed, digest, key)] = rig.versions(doc)
    assert (digest, key) == (_hash(_A), None)
    assert rig.work_count() == 2

    if fail_purge == "before-delete":
        assert rig.objects() == {kept: _A, staged.root: _A}
        replay = register()
        assert (replay.version_id, replay.created) == (committed, False)
    else:
        assert rig.objects() == {kept: _A}
        with pytest.raises(FileNotFoundError):
            register()
    assert rig.versions(doc) == [(committed, _hash(_A), None)]
    assert rig.work_count() == 2
    assert rig.objects() == {kept: _A}


@pytest.mark.parametrize("version_key", [None, "edition-a"], ids=["keyless", "keyed"])
@pytest.mark.parametrize("committed", [False, True], ids=["uncommitted", "committed"])
def test_serialized_ingest_retry_uses_the_same_version_selection(
    rig: _Rig, version_key: str | None, committed: bool
) -> None:
    """§8.2: shared bytes in another lineage tell us nothing about this write."""
    rig.ingest("X", _A)
    y = rig.doc_id("Y")
    params = {} if version_key is None else {"version_key": version_key}
    if committed:
        rig.raw.fail_purge = "after-delete"
    else:
        rig.raw.fail_write = True
    _assert_outage(rig.post("Y", _A, **params))
    before = rig.versions(y)
    assert len(before) == int(committed)
    retry = rig.post("Y", _A, **params)
    assert retry.status_code == 200
    assert retry.json()["created"] is not committed
    version_id = UUID(retry.json()["version_id"])
    assert rig.versions(y) == [(version_id, _hash(_A), version_key)]
    if before:
        assert rig.versions(y) == before
    assert rig.work_count() == 2
    assert rig.objects() == {_key(rig.doc_id("X"), _A): _A}


def test_unused_key_creates_a_version_even_when_the_bytes_match(rig: _Rig) -> None:
    doc = rig.doc_id("Y")
    previous = rig.ingest("Y", _A)
    rig.raw.fail_write = True
    _assert_outage(rig.post("Y", _A, version_key="edition-a"))
    assert rig.versions(doc) == [(previous, _hash(_A), None)]
    assert rig.work_count() == 1
    replay = rig.ingest("Y", _A, version_key="edition-a")
    assert rig.versions(doc) == [
        (previous, _hash(_A), None),
        (replay, _hash(_A), "edition-a"),
    ]
    assert rig.work_count() == 2
    assert rig.objects() == {_key(doc, _A): _A}


@pytest.mark.parametrize("selector", ["name", "id", "id-reused-as-name"])
def test_sdk_keyed_replay_resolves_tag_selectors_again(
    rig: _Rig, selector: str
) -> None:
    """Tag IDs survive renames, but a deleted ID can fall back to a tag name."""
    sdk = Client(client=rig.http)
    old = sdk.create_tag(name=_TAG, description="Old tag")
    old_id = str(old.tag_id)

    def send() -> IngestedVersion:
        return sdk.ingest(
            content=_A,
            filename="policy.md",
            source_kind=_KIND,
            source_ref="Y",
            version_key="edition-a",
            tags=[_TAG if selector == "name" else old_id],
        )

    first = send()
    assert rig.tag_ids(first.doc_id) == {old.tag_id}
    sdk.update_document_tags(doc_id=first.doc_id, remove=[old_id])
    if selector == "id-reused-as-name":
        sdk.delete_tag(tag=old.tag_id)
        replacement = sdk.create_tag(name=old_id, description="Reused selector")
    else:
        sdk.update_tag(tag=old.tag_id, name="project:renamed")
        replacement = sdk.create_tag(name=_TAG, description="New tag")
    assert rig.tag_ids(first.doc_id) == set()

    replay = send()
    assert (replay.version_id, replay.created) == (first.version_id, False)
    assert rig.tag_ids(first.doc_id) == {
        old.tag_id if selector == "id" else replacement.tag_id
    }
    assert rig.work_count() == 1


def test_ingest_can_resolve_a_replacement_tag_after_preflight(rig: _Rig) -> None:
    old = rig.tags.create_tag(
        deployment_id=_DEPLOYMENT, request=TagCreate(name=_TAG, description="Old")
    )

    def replace_tag() -> None:
        rig.tags.delete_tag(deployment_id=_DEPLOYMENT, tag=str(old.tag_id))
        rig.tags.create_tag(
            deployment_id=_DEPLOYMENT,
            request=TagCreate(name=_TAG, description="Replacement"),
        )

    rig.raw.after_write = replace_tag
    version_id = rig.ingest("Y", _A, tags=_TAG)
    [replacement] = rig.tags.list_tags(deployment_id=_DEPLOYMENT, name=_TAG).tags
    assert replacement.tag_id != old.tag_id
    doc = rig.doc_id("Y")
    assert rig.tag_ids(doc) == {replacement.tag_id}
    assert rig.versions(doc) == [(version_id, _hash(_A), None)]
    assert rig.work_count() == 1


def test_timed_out_keyed_sdk_attempt_can_add_a_tag_after_successful_replay(
    rig: _Rig,
) -> None:
    sdk = Client(client=rig.http)
    tag = sdk.create_tag(name=_TAG, description="Policy")
    started, release = _pause_after_write(rig)
    with ThreadPoolExecutor(max_workers=1) as pool:
        requests = []

        def lose_reply(request: httpx.Request) -> httpx.Response:
            requests.append(pool.submit(rig.http.send, request))
            assert started.wait(30), "first attempt did not reach raw storage"
            raise httpx.ReadTimeout("no reply", request=request)

        def send(client: Client) -> IngestedVersion:
            return client.ingest(
                content=_A,
                filename="policy.md",
                source_kind=_KIND,
                source_ref="Y",
                version_key="edition-a",
                tags=[str(tag.tag_id)],
            )

        try:
            with httpx.Client(
                base_url=rig.http.base_url, transport=httpx.MockTransport(lose_reply)
            ) as transport:
                with pytest.raises(MemoryApiError) as lost:
                    send(Client(client=transport))
            assert lost.value.status_code == 0
            assert len(requests) == 1
            assert rig.versions(rig.doc_id("Y")) == []
            replay = send(sdk)
            assert replay.created is True
            assert rig.tag_ids(replay.doc_id) == {tag.tag_id}
            sdk.update_document_tags(doc_id=replay.doc_id, remove=[str(tag.tag_id)])
            assert rig.tag_ids(replay.doc_id) == set()
        finally:
            release.set()
        reply = requests[0].result(timeout=30)
    assert reply.status_code == 200
    assert reply.json()["version_id"] == str(replay.version_id)
    assert reply.json()["created"] is False
    assert rig.versions(replay.doc_id) == [(replay.version_id, _hash(_A), "edition-a")]
    assert rig.work_count() == 1
    assert rig.tag_ids(replay.doc_id) == {tag.tag_id}


def _call_tool(
    rig: _Rig,
    mode: str,
    name: str,
    arguments: dict[str, object],
    *,
    archive: _SelfHostDocumentArchive | None = None,
    gateway: Callable[[httpx.Request, Callable[[], httpx.Response]], httpx.Response]
    | None = None,
) -> dict[str, object]:
    """Call the composed MCP server directly or through the real stdio bridge."""
    server = OperationMcpServer(
        surface=cast(OperationSurface, SimpleNamespace(deployment_id=_DEPLOYMENT)),
        ingest=rig.ingestor,
        pipeline_readiness=cast(PipelineReadinessPort, object()),
        archive=archive,
    )
    if mode == "in-process":
        result = server.call_tool(name=name, arguments=arguments)
    else:
        calls = []

        def remote(request: httpx.Request) -> httpx.Response:
            message = json.loads(request.content)
            calls.append(message)

            def origin() -> httpx.Response:
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": message["id"],
                        "result": server.call_tool(**message["params"]),
                    },
                )

            return origin() if gateway is None else gateway(request, origin)

        output = StringIO()
        bridge = McpBridge(
            url="https://engine.test/mcp",
            key="fixture",
            http=httpx.Client(transport=httpx.MockTransport(remote)),
            output_stream=output,
        )
        call = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        assert bridge.run(StringIO(json.dumps(call))) == 0
        result = json.loads(output.getvalue())["result"]
        assert calls == [call]
    assert result["isError"] is True
    content = cast(list[dict[str, str]], result["content"])
    return json.loads(content[0]["text"])["error"]


@pytest.mark.parametrize("status", [504, None], ids=["gateway-504", "read-timeout"])
def test_bridge_reports_unknown_ingest_while_origin_can_still_commit(
    rig: _Rig, status: int | None
) -> None:
    doc = rig.doc_id("Y")
    started, release = _pause_after_write(rig)
    sent: list[Future[httpx.Response]] = []
    with ThreadPoolExecutor(max_workers=1) as pool:

        def gateway(
            request: httpx.Request, origin: Callable[[], httpx.Response]
        ) -> httpx.Response:
            sent.append(pool.submit(origin))
            assert started.wait(30), "origin did not reach raw storage"
            if status is None:
                raise httpx.ReadTimeout("no reply", request=request)
            return httpx.Response(status)

        try:
            error = _call_tool(
                rig,
                "bridge",
                "ingest",
                {
                    "text": _A.decode(),
                    "filename": "policy.md",
                    "source_kind": _KIND,
                    "source_ref": "Y",
                    "version_key": "edition-a",
                },
                gateway=gateway,
            )
            assert error["status_code"] == (status or 0)
            assert error["code"] == (
                "engine_unavailable" if status else "transport_error"
            )
            assert error["retryable"] is True
            action = str(error["agent_action"])
            assert (
                "outcome is unknown" in action
                and "Do not resend automatically" in action
            )
            assert "until earlier attempts can no longer commit" in action
            assert "re-resolves tag selectors" in action and "back-off" not in action
            assert len(sent) == 1 and not sent[0].done()
            assert rig.versions(doc) == []
            assert rig.work_count() == 0
            assert rig.objects() == {_key(doc, _A): _A}
        finally:
            release.set()
        reply = sent[0].result(timeout=30)

    assert reply.status_code == 200
    result = reply.json()["result"]
    assert result["isError"] is False
    receipt = json.loads(result["content"][0]["text"])
    assert receipt["deployment_id"] == str(_DEPLOYMENT)
    assert receipt["doc_id"] == str(doc)
    assert receipt["created"] is True
    assert receipt["content_hash"] == _hash(_A)
    version_id = UUID(receipt["version_id"])
    assert rig.versions(doc) == [(version_id, _hash(_A), "edition-a")]
    with rig.engine.connect() as connection:
        work = connection.execute(
            text(
                "SELECT target_id, stage, status FROM processing_state"
                " WHERE deployment_id = :deployment_id"
            ),
            {"deployment_id": _DEPLOYMENT},
        ).one()
    assert tuple(work) == (version_id, "convert", "pending")
    assert rig.objects() == {_key(doc, _A): _A}


@pytest.mark.parametrize("mode", ["in-process", "bridge"])
def test_mcp_ingest_reports_unknown_outcome_after_internal_cleanup_failure(
    rig: _Rig, mode: str
) -> None:
    rig.ingest("X", _A)
    x, y = rig.doc_id("X"), rig.doc_id("Y")
    rig.raw.fail_purge = "access-denied"
    error = _call_tool(
        rig,
        mode,
        "ingest",
        {
            "text": _A.decode(),
            "filename": "policy.md",
            "source_kind": _KIND,
            "source_ref": "Y",
            "version_key": "edition-a",
        },
    )

    action = str(error.pop("agent_action"))
    assert error == {
        "code": "internal_error",
        "status_code": None,
        "detail": "Unexpected internal failure; the server logged the details.",
        "retryable": False,
    }
    assert "ingest outcome is unknown" in action
    assert "Do not resend automatically" in action
    assert "until earlier attempts can no longer commit" in action
    [(_, content_hash, version_key)] = rig.versions(y)
    assert (content_hash, version_key) == (_hash(_A), "edition-a")
    assert rig.work_count() == 2
    assert rig.objects() == {_key(x, _A): _A, _key(y, _A): _A}


@pytest.mark.parametrize("mode", ["in-process", "bridge"])
@pytest.mark.parametrize("allow_forgotten", [False, True], ids=["keyless", "re-add"])
def test_mcp_ingest_reports_unknown_outcome_without_replaying_over_b(
    mode: str, allow_forgotten: bool, rig: _Rig
) -> None:
    rig.ingest("X", _A)
    rig.raw.fail_purge = "after-delete"
    result = _call_tool(
        rig,
        mode,
        "ingest",
        {
            "text": _A.decode(),
            "filename": "policy.md",
            "source_kind": _KIND,
            "source_ref": "Y",
            **(
                {"allow_forgotten": True, "version_key": "edition-a"}
                if allow_forgotten
                else {}
            ),
        },
    )
    doc = rig.doc_id("Y")
    [(a, _, key)] = rig.versions(doc)
    b = rig.ingest("Y", _B)
    action = str(result["agent_action"])
    assert result["code"] == "object_store_unavailable"
    assert result["status_code"] == 503
    assert result["retryable"] is True
    assert "outcome is unknown" in action and "Do not resend automatically" in action
    assert "back-off" not in action
    if allow_forgotten:
        assert "allow_forgotten=true" in action and "decide again" in action
        assert "cannot create a second version" not in action
    else:
        assert "Do not add a version_key" in action
        assert "An earlier attempt may still commit" in action
    assert rig.versions(doc) == [(a, _hash(_A), key), (b, _hash(_B), None)]
    assert rig.work_count() == 3


@pytest.mark.parametrize("mode", ["in-process", "bridge"])
@pytest.mark.parametrize("declaration", ["period", "tag"])
def test_keyed_mcp_ingest_reports_that_replay_can_undo_metadata_changes(
    rig: _Rig, mode: str, declaration: str
) -> None:
    rig.ingest("X", _A)
    sdk = Client(client=rig.http)
    tag = sdk.create_tag(name=_TAG, description="Policy")
    args = (
        {"tags": [str(tag.tag_id)]}
        if declaration == "tag"
        else {"effective_from": _START}
    )
    rig.raw.fail_purge = "after-delete"
    error = _call_tool(
        rig,
        mode,
        "ingest",
        {
            "source_kind": _KIND,
            "source_ref": "Y",
            "filename": "policy.md",
            "version_key": "edition-a",
            "text": _A.decode(),
            **args,
        },
    )
    assert error["code"] == "object_store_unavailable"
    assert error["retryable"] is True
    doc = rig.doc_id("Y")
    [(a, _, _)] = rig.versions(doc)
    if declaration == "tag":
        assert rig.tag_ids(doc) == {tag.tag_id}
        sdk.update_document_tags(doc_id=doc, remove=[str(tag.tag_id)])
        assert not rig.tag_ids(doc)
    else:
        assert rig.live_periods(doc) == [datetime.fromisoformat(_START)]
        sdk.set_effective_periods(doc_id=doc, version_id=a, periods=[])
        assert not rig.live_periods(doc)
    action = str(error["agent_action"])
    assert "Do not resend automatically" in action
    assert "same doc_id has been retained" in action
    assert "re-resolves tag selectors at registration" in action
    assert "re-applies tags, names and effective periods" in action
    assert "stable through registration" in action
    assert "serialize every write" in action
    assert (
        "version_key_conflict" in action
        and "Read the current version separately" in action
    )

    # A user deciding to resend really can undo those metadata changes.
    replay = sdk.ingest(
        content=_A,
        filename="policy.md",
        source_kind=_KIND,
        source_ref="Y",
        version_key="edition-a",
        tags=[str(tag.tag_id)] if declaration == "tag" else None,
        effective_from=datetime.fromisoformat(_START)
        if declaration == "period"
        else None,
    )
    assert (replay.version_id, replay.created) == (a, False)
    if declaration == "tag":
        assert rig.tag_ids(doc) == {tag.tag_id}
    else:
        assert rig.live_periods(doc) == [datetime.fromisoformat(_START)]


@pytest.mark.parametrize("mode", ["in-process", "bridge"])
def test_mcp_archive_unknown_outcome_with_intervening_unarchive(
    rig: _Rig, mode: str
) -> None:
    rig.ingest("Y", _A, effective_from="2099-01-01T00:00:00Z")
    doc = rig.doc_id("Y")
    publisher = rig.profile.corpus_publisher()

    def lose_archive_reply(**_: object) -> bool:
        raise _outage("DeleteObject")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(publisher, "publish_corpus", lose_archive_reply)
        port = _SelfHostDocumentArchive(
            engine=rig.engine,
            model_provider=FakeModelProvider(),
            embedding_model="unused",
            publisher=publisher,
        )
        error = _call_tool(
            rig, mode, "archive_document", {"doc_id": str(doc)}, archive=port
        )
    sdk = Client(client=rig.http)
    assert not sdk.list_documents().documents
    [archived] = sdk.list_documents(include_archived=True).documents
    assert archived.doc_id == doc and archived.archived_at is not None
    assert not sdk.search_documents(
        filters=DocumentSearchFilters(doc_ids=(doc,), include_archived=True)
    ).documents
    port.unarchive_document(deployment_id=_DEPLOYMENT, doc_id=doc)
    [unarchived] = sdk.list_documents(include_archived=True).documents
    assert unarchived.doc_id == doc and unarchived.archived_at is None
    action = str(error["agent_action"])
    assert error["code"] == "object_store_unavailable"
    assert "unknown outcome" in action and "Do not resend" in action
    assert "GET /documents?include_archived=true" in action
    assert "doc_id in doc_ids and include_archived=true" in action
    assert "report that the current archive state is unknown" in action


@pytest.mark.parametrize("name", ["archive_document", "unarchive_document"])
@pytest.mark.parametrize("publication_raises", [False, True], ids=["race", "exception"])
def test_in_process_mcp_archive_reports_post_commit_publication_failure(
    rig: _Rig,
    name: str,
    publication_raises: bool,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rig.ingest("Y", _A)
    doc = rig.doc_id("Y")
    publisher = rig.profile.corpus_publisher()
    port = _SelfHostDocumentArchive(
        engine=rig.engine,
        model_provider=FakeModelProvider(),
        embedding_model="unused",
        publisher=publisher,
    )
    if name == "unarchive_document":
        port.archive_document(deployment_id=_DEPLOYMENT, doc_id=doc)

    canary = "confidential-agreement.pdf"

    def fail_publication(**_: object) -> bool:
        if publication_raises:
            raise RuntimeError(canary)
        return False

    monkeypatch.setattr(publisher, "publish_corpus", fail_publication)
    error = _call_tool(rig, "in-process", name, {"doc_id": str(doc)}, archive=port)

    with rig.engine.connect() as connection:
        archived_at = connection.execute(
            text("SELECT archived_at FROM documents WHERE doc_id = :doc"), {"doc": doc}
        ).scalar_one()
    assert (archived_at is not None) is (name == "archive_document")
    assert (error["code"], error["status_code"]) == ("archive_publication_failed", 500)
    action = str(error["agent_action"])
    assert "unknown outcome" in action and "Do not resend" in action
    assert "include_archived=true" in action
    assert "report that the current archive state is unknown" in action
    assert canary not in str(error) and canary not in caplog.text
    records = [
        record
        for record in caplog.records
        if getattr(record, "error_code", None) == "archive_publication_failed"
    ]
    assert len(records) == 1
