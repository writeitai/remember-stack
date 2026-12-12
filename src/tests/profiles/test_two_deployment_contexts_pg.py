"""D147: two deployments' contexts in one process, each over its own database.

A host that serves several deployments builds one profile per deployment
from that deployment's own settings, overrides the API's
``deployment_context`` per request, and runs named tasks with ``run_task``.
This proves the three seams together keep every row in its own database.
Data rows carry no deployment ID (D182), so each context checks that its
databases hold its deployment before it serves or claims anything; the
``ops`` commands check ``--deployment`` against the database the same way.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime
import hashlib
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi import Request
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.engine import make_url

from remember.cli import main as cli_main
from remember.mcp_tools import ADJACENT_CHUNKS_TOOL_NAME
from rememberstack.adapters import OpenRouterSettings
from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.core import MarkdownPassthroughConverter
from rememberstack.model import ConversionResult
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import DeploymentConflictError
from rememberstack.model import EnqueueWork
from rememberstack.model import FileHints
from rememberstack.model import ObjectKey
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import ProcessingTarget
from rememberstack.model import QueueRoute
from rememberstack.model import RunResultOutcome
from rememberstack.profiles import run_task
from rememberstack.profiles import SelfHostProfile
from rememberstack.profiles import SelfHostSettings
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import WorkLedger
from rememberstack.spine import WorkLedgerSettings
from rememberstack.spine.settings import load_database_settings
from rememberstack.surfaces.http_api import ApiDeployment
from rememberstack.surfaces.http_api import deployment_context

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_A = UUID("d1440000-0000-0000-0000-00000000000a")
_DEPLOYMENT_B = UUID("d1440000-0000-0000-0000-00000000000b")
_BODIES = {
    _DEPLOYMENT_A: b"# Alpha\n\nOnly A holds this.\n",
    _DEPLOYMENT_B: b"# Bravo\n\nOnly B holds this.\n",
}


class _RecordingQueue:
    """A push queue: remembers every announcement, delivers nothing."""

    def __init__(self) -> None:
        self.announced: list[tuple[UUID, QueueRoute]] = []

    def announce(
        self,
        *,
        processing_id: UUID,
        route_snapshot: QueueRoute,
        not_before_snapshot: datetime,
    ) -> None:
        del not_before_snapshot
        self.announced.append((processing_id, route_snapshot))


class _PresigningStore(LocalFSObjectStore):
    """A raw store that lends objects by URL and counts direct reads."""

    def __init__(self, *, root: Path) -> None:
        super().__init__(root=root)
        self.reads = 0

    def read_bytes(self, *, key: ObjectKey) -> bytes:
        self.reads += 1
        return super().read_bytes(key=key)

    def presign_get(self, *, key: ObjectKey, ttl_s: int) -> str:
        return f"{self._path_for(key=key).as_uri()}#ttl={ttl_s}"  # noqa: SLF001


class _DelegatingConverter:
    """Stands in for a host's remote conversion call by URL (D147)."""

    accepts_url = True
    url_ttl_s = 600

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.url_calls: list[tuple[int, str, str | None]] = []
        self._inner = MarkdownPassthroughConverter()

    def convert_from_url(
        self, *, url: str, size: int, mime: str, hints: FileHints
    ) -> ConversionResult:
        assert url.endswith("#ttl=600")
        content = Path(url2pathname(urlparse(url).path)).read_bytes()
        assert len(content) == size
        self.url_calls.append((size, mime, hints.file_name))
        return self._inner.convert(content=content, mime=mime)

    @property
    def name(self) -> str:
        return self._inner.name

    @property
    def version(self) -> str:
        return self._inner.version

    def convert(self, *, content: bytes, mime: str) -> ConversionResult:
        self.calls.append(mime)
        return self._inner.convert(content=content, mime=mime)


class _NoModels:
    """Converting Markdown calls no model; any call is a test failure."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"unexpected model-provider call {name}")


@pytest.fixture(scope="module")
def database_url() -> str:
    """The configured server; the scratch databases are created beside it."""
    try:
        return load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for the context proof")


@contextmanager
def _scratch_database(database_url: str, *, prefix: str) -> Iterator[Engine]:
    """A fresh database at head beside the configured one, dropped afterwards."""
    # the identifier is generated here, never caller input
    name = f"{prefix}_{uuid4().hex[:8]}"
    admin = create_engine(database_url, isolation_level="AUTOCOMMIT")
    engine: Engine | None = None
    try:
        with admin.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        url = (
            make_url(database_url)
            .set(database=name)
            .render_as_string(hide_password=False)
        )
        config = Config(str(_ROOT / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", url)
        command.upgrade(config=config, revision="head")
        engine = create_engine(url)
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            # Per-database roles are cluster-global; remove this run's.
            for role in ("rememberstack_query_", "rememberstack_graph_"):
                connection.execute(text(f'DROP ROLE IF EXISTS "{role}{name}"'))
        admin.dispose()


@pytest.fixture(scope="module")
def engines(database_url: str) -> Iterator[dict[UUID, Engine]]:
    """Two fresh databases at head, one per deployment, dropped afterwards."""
    with ExitStack() as stack:
        created: dict[UUID, Engine] = {}
        for deployment_id, prefix in (
            (_DEPLOYMENT_A, "rs_ctx_a"),
            (_DEPLOYMENT_B, "rs_ctx_b"),
        ):
            engine = stack.enter_context(_scratch_database(database_url, prefix=prefix))
            slug = str(engine.url.database)
            DeploymentBootstrapper(engine=engine).bootstrap_deployment(
                deployment_input=DeploymentBootstrapInput(
                    deployment_id=deployment_id,
                    slug=slug,
                    name=slug,
                    default_language="en",
                    raw_bucket="mem://raw",
                    artifacts_bucket="mem://artifacts",
                    corpusfs_bucket="mem://corpusfs",
                )
            )
            created[deployment_id] = engine
        yield created


@pytest.fixture(scope="module")
def empty_engine(database_url: str) -> Iterator[Engine]:
    """A database at head in which no deployment was ever set up."""
    with _scratch_database(database_url, prefix="rs_ctx_empty") as engine:
        yield engine


@pytest.fixture
def queues() -> dict[UUID, _RecordingQueue]:
    """Each deployment's push queue."""
    return {_DEPLOYMENT_A: _RecordingQueue(), _DEPLOYMENT_B: _RecordingQueue()}


@pytest.fixture
def converter() -> _DelegatingConverter:
    """B's replaced Markdown route; A keeps the in-process default."""
    return _DelegatingConverter()


@pytest.fixture
def raw_stores() -> dict[UUID, _PresigningStore]:
    """The presigning raw stores the profiles use, by deployment."""
    return {}


@pytest.fixture
def profiles(
    engines: dict[UUID, Engine],
    tmp_path: Path,
    queues: dict[UUID, _RecordingQueue],
    converter: _DelegatingConverter,
    raw_stores: dict[UUID, _PresigningStore],
) -> Iterator[dict[UUID, SelfHostProfile]]:
    """One context per deployment, each with its own database and stores."""
    built: dict[UUID, SelfHostProfile] = {}
    for deployment_id, engine in engines.items():
        root = tmp_path / str(deployment_id)
        root.mkdir(parents=True)
        built[deployment_id] = SelfHostProfile(
            settings=SelfHostSettings(
                deployment_id=deployment_id,
                retrieval_database_budget_s=75
                if deployment_id == _DEPLOYMENT_A
                else 240,
            ),
            engine=engine,
            raw_store=(  # type: ignore[arg-type]
                raw_stores.setdefault(
                    deployment_id, _PresigningStore(root=root / "raw")
                )
                if deployment_id == _DEPLOYMENT_B
                else LocalFSObjectStore(root=root / "raw")
            ),
            artifact_store=LocalFSObjectStore(root=root / "artifacts"),  # type: ignore[arg-type]
            corpusfs_store=LocalFSObjectStore(root=root / "corpusfs"),  # type: ignore[arg-type]
            model_provider=_NoModels(),  # type: ignore[arg-type]
            # Each deployment's own provider account; nothing from the env.
            model_provider_settings=OpenRouterSettings(api_key=f"key-{deployment_id}"),
            task_queue=queues[deployment_id],
            conversion_routes=(
                {"text/markdown": converter} if deployment_id == _DEPLOYMENT_B else None
            ),
        )
    yield built
    # The engines belong to the module fixture and outlive these profiles.


def _rows(engine: Engine, sql: str) -> list[tuple[object, ...]]:
    with engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(sql))]


def test_two_contexts_keep_requests_and_tasks_in_their_own_database(
    engines: dict[UUID, Engine],
    profiles: dict[UUID, SelfHostProfile],
    queues: dict[UUID, _RecordingQueue],
    converter: _DelegatingConverter,
    raw_stores: dict[UUID, _PresigningStore],
) -> None:
    """Requests and tasks for A and B, interleaved, never touch the other's rows."""
    contexts: dict[str, ApiDeployment] = {
        str(deployment_id): profile.api_deployment()
        for deployment_id, profile in profiles.items()
    }

    assert contexts[str(_DEPLOYMENT_A)].engine.database_budget_seconds == 75
    assert contexts[str(_DEPLOYMENT_B)].engine.database_budget_seconds == 240

    def per_request(request: Request) -> ApiDeployment:
        return contexts[request.headers["x-deployment"]]

    # One app for both deployments: composed from A, resolved per request.
    app = profiles[_DEPLOYMENT_A].api()
    app.dependency_overrides[deployment_context] = per_request
    client = TestClient(app)

    for deployment_id in (_DEPLOYMENT_B, _DEPLOYMENT_A):
        response = client.post(
            "/ingest",
            params={"filename": "note.md", "mime": "text/markdown"},
            content=_BODIES[deployment_id],
            headers={
                "x-deployment": str(deployment_id),
                "content-type": "application/octet-stream",
            },
        )
        assert response.status_code == 200, response.text

    for deployment_id, engine in engines.items():
        # Each database holds its own deployment and only its own upload.
        assert _rows(engine, "SELECT deployment_id FROM deployments") == [
            (deployment_id,)
        ]
        assert _rows(engine, "SELECT content_hash FROM document_versions") == [
            (hashlib.sha256(_BODIES[deployment_id]).hexdigest(),)
        ]
        listed = client.get("/documents", headers={"x-deployment": str(deployment_id)})
        assert listed.status_code == 200, listed.text
        assert len(listed.json()["documents"]) == 1

    # A request's deployment without a capability neither serves nor
    # advertises it, even though the composing deployment has it.
    contexts["read-only"] = replace(contexts[str(_DEPLOYMENT_A)], ingest=None)
    described = client.get("/deployment", headers={"x-deployment": "read-only"})
    assert described.status_code == 200, described.text
    assert "ingest" not in described.json()["tools"]
    # Adjacent chunks needs only the engine, so it stays advertised.
    no_operations = "no-operations"
    contexts[no_operations] = replace(contexts[str(_DEPLOYMENT_A)], surface=None)
    tools = client.get("/deployment", headers={"x-deployment": no_operations}).json()[
        "tools"
    ]
    assert ADJACENT_CHUNKS_TOOL_NAME in tools
    assert "facts_context" not in tools
    assert (
        "ingest"
        in client.get(
            "/deployment", headers={"x-deployment": str(_DEPLOYMENT_A)}
        ).json()["tools"]
    )
    refused = client.post(
        "/ingest",
        params={"filename": "note.md", "mime": "text/markdown"},
        content=b"# Refused\n",
        headers={
            "x-deployment": "read-only",
            "content-type": "application/octet-stream",
        },
    )
    assert refused.status_code == 404

    pending = {
        deployment_id: _rows(
            engine,
            "SELECT processing_id FROM processing_state"
            f" WHERE stage = '{PipelineStage.CONVERT.value}'",
        )
        for deployment_id, engine in engines.items()
    }
    task_a = pending[_DEPLOYMENT_A][0][0]
    task_b = pending[_DEPLOYMENT_B][0][0]
    assert isinstance(task_a, UUID)
    assert isinstance(task_b, UUID)
    # Each upload's new work was announced through its own deployment's queue,
    # routed by the deployment its database holds (D182).
    for deployment_id, task in ((_DEPLOYMENT_A, task_a), (_DEPLOYMENT_B, task_b)):
        assert [
            (processing_id, route.deployment_id, route.stage)
            for processing_id, route in queues[deployment_id].announced
        ] == [(task, deployment_id, PipelineStage.CONVERT)]

    # A context cannot see, let alone run, another database's task.
    missing = run_task(profiles[_DEPLOYMENT_A], task_b)
    assert missing.outcome is RunResultOutcome.NO_WORK

    # Interleaved: B's task, then A's, each through its own context.
    for deployment_id, task in ((_DEPLOYMENT_B, task_b), (_DEPLOYMENT_A, task_a)):
        result = run_task(profiles[deployment_id], task)
        assert result.processing_id == task
        assert result.outcome is RunResultOutcome.SUCCEEDED
    # B converted through its replaced route, by URL: the worker never read
    # B's raw bytes. A converted through the in-process bytes route.
    assert converter.url_calls == [
        (len(_BODIES[_DEPLOYMENT_B]), "text/markdown", "note.md")
    ]
    assert converter.calls == []
    assert raw_stores[_DEPLOYMENT_B].reads == 0
    # Each task's successor was announced through its own deployment's queue.
    for deployment_id, engine in engines.items():
        structure = _rows(
            engine,
            "SELECT processing_id FROM processing_state"
            f" WHERE stage = '{PipelineStage.STRUCTURE.value}'",
        )
        announced = queues[deployment_id].announced
        assert announced[-1][0] == structure[0][0]
        assert announced[-1][1].stage is PipelineStage.STRUCTURE
        assert len(announced) == 2
    # Running a finished task again finds nothing due.
    assert run_task(profiles[_DEPLOYMENT_A], task_a).outcome is (
        RunResultOutcome.NO_WORK
    )

    for engine in engines.values():
        assert _rows(
            engine,
            "SELECT status::text FROM processing_state"
            f" WHERE stage = '{PipelineStage.CONVERT.value}'",
        ) == [("succeeded",)]
        # The chain continued inside the same database.
        assert _rows(
            engine,
            "SELECT count(*) FROM processing_state"
            f" WHERE stage = '{PipelineStage.STRUCTURE.value}'",
        ) == [(1,)]


def _context(
    *,
    deployment_id: UUID,
    engine: Engine,
    root: Path,
    graph_engine: Engine | None = None,
    retrieval_engine: Engine | None = None,
) -> SelfHostProfile:
    """One deployment's context over the given engines, as a host would build it."""
    return SelfHostProfile(
        settings=SelfHostSettings(deployment_id=deployment_id),
        engine=engine,
        graph_engine=graph_engine,
        retrieval_engine=retrieval_engine,
        raw_store=LocalFSObjectStore(root=root / "raw"),  # type: ignore[arg-type]
        artifact_store=LocalFSObjectStore(root=root / "artifacts"),  # type: ignore[arg-type]
        corpusfs_store=LocalFSObjectStore(root=root / "corpusfs"),  # type: ignore[arg-type]
        model_provider=_NoModels(),  # type: ignore[arg-type]
        model_provider_settings=OpenRouterSettings(api_key=f"key-{deployment_id}"),
        task_queue=_RecordingQueue(),
    )


def _due_task(engine: Engine) -> UUID:
    """One claimable task in ``engine``'s database."""
    return (
        WorkLedger(engine=engine, settings=WorkLedgerSettings())
        .enqueue(
            work=EnqueueWork(
                target_kind=ProcessingTarget.CHUNK,
                target_id=uuid4(),
                stage=PipelineStage.EMBED_CHUNK,
                component_version="d182-context-check",
                content_hash="sha256:d182",
                lane=ProcessingLane.STEADY,
            )
        )
        .processing_id
    )


def _orphan_task(engine: Engine) -> UUID:
    """A due work row in a database whose ``deployments`` row is missing."""
    task = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO processing_state (processing_id, target_kind, target_id,"
                " stage, component_version, content_hash, lane)"
                " VALUES (:task, 'chunk', :target, 'embed_chunk',"
                " 'd182-context-check', 'sha256:d182', 'steady')"
            ),
            {"task": task, "target": uuid4()},
        )
    return task


def _state(engine: Engine, task: UUID) -> list[tuple[object, ...]]:
    return _rows(
        engine,
        "SELECT status::text, attempts, lease_until FROM processing_state"
        f" WHERE processing_id = '{task}'",
    )


def test_a_context_refuses_another_deployments_database(
    engines: dict[UUID, Engine], tmp_path: Path
) -> None:
    """D182: A's context over B's database neither serves nor claims B's work."""
    engine_b = engines[_DEPLOYMENT_B]
    task = _due_task(engine_b)
    due = _state(engine_b, task)
    wrong = _context(deployment_id=_DEPLOYMENT_A, engine=engine_b, root=tmp_path)
    try:
        for serve in (wrong.api_deployment, wrong.api, wrong.check_deployment):
            with pytest.raises(DeploymentConflictError) as refused:
                serve()
            assert str(_DEPLOYMENT_B) in str(refused.value)
            assert str(_DEPLOYMENT_A) in str(refused.value)
        with pytest.raises(DeploymentConflictError):
            run_task(wrong, task)
        # Refused before the claim: B's task is untouched and still due.
        assert _state(engine_b, task) == due
        assert due[0][0] == "pending"
    finally:
        wrong.close()
        with engine_b.begin() as connection:
            connection.execute(
                text("DELETE FROM processing_state WHERE processing_id = :task"),
                {"task": task},
            )


def test_a_context_refuses_a_database_without_its_deployment(
    empty_engine: Engine, tmp_path: Path
) -> None:
    """D182: a database no deployment was set up in is served by nobody."""
    task = _orphan_task(empty_engine)
    due = _state(empty_engine, task)
    context = _context(deployment_id=_DEPLOYMENT_A, engine=empty_engine, root=tmp_path)
    try:
        with pytest.raises(DeploymentConflictError, match="holds no deployment"):
            context.api_deployment()
        with pytest.raises(DeploymentConflictError, match="holds no deployment"):
            run_task(context, task)
        assert _state(empty_engine, task) == due
    finally:
        context.close()


@pytest.mark.parametrize("role", ("graph", "retrieval"))
def test_a_context_refuses_a_read_engine_on_another_database(
    engines: dict[UUID, Engine], empty_engine: Engine, tmp_path: Path, role: str
) -> None:
    """D182: the graph and retrieval engines must reach the deployment's database."""

    def context(read_engine: Engine, root: Path) -> SelfHostProfile:
        """A's context whose ``role`` engine is ``read_engine``."""
        return _context(
            deployment_id=_DEPLOYMENT_A,
            engine=engines[_DEPLOYMENT_A],
            root=root,
            graph_engine=read_engine if role == "graph" else None,
            retrieval_engine=read_engine if role == "retrieval" else None,
        )

    for index, (other, message) in enumerate(
        (
            (engines[_DEPLOYMENT_B], str(_DEPLOYMENT_B)),
            (empty_engine, "holds no deployment"),
        )
    ):
        refused = context(other, tmp_path / str(index))
        try:
            with pytest.raises(DeploymentConflictError, match=message):
                refused.api_deployment()
            with pytest.raises(DeploymentConflictError, match=message):
                run_task(refused, uuid4())
        finally:
            refused.close()
    # The same context with every engine on A's database serves.
    served = context(engines[_DEPLOYMENT_A], tmp_path / "served")
    try:
        served.check_deployment()
        assert served.api_deployment().deployment_id == _DEPLOYMENT_A
        assert run_task(served, uuid4()).outcome is RunResultOutcome.NO_WORK
    finally:
        served.close()


_OPS_COMMANDS = (
    ("inspect",),
    ("resume-no-route",),
    ("forget-reapply",),
    ("converge-identities",),
    ("replay", "d1440000-0000-0000-0000-0000000000ff"),
)


@pytest.mark.parametrize("ops", _OPS_COMMANDS, ids=lambda ops: ops[0])
def test_ops_refuse_a_deployment_the_database_does_not_hold(
    engines: dict[UUID, Engine],
    empty_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    ops: tuple[str, ...],
) -> None:
    """D182: `remember ops ... --deployment X` refuses unless the database holds X."""
    monkeypatch.setenv("REMEMBERSTACK_INTERNAL_OPS", "1")
    for engine, deployment_id, message in (
        (
            engines[_DEPLOYMENT_A],
            _DEPLOYMENT_B,
            "--deployment does not match the spine deployment.",
        ),
        (empty_engine, _DEPLOYMENT_A, "must hold one deployment, found 0"),
    ):
        monkeypatch.setenv(
            "REMEMBERSTACK_DATABASE_URL",
            engine.url.render_as_string(hide_password=False),
        )
        before = _rows(
            engine, "SELECT processing_id, status::text FROM processing_state"
        )
        assert cli_main(["ops", *ops, "--deployment", str(deployment_id)]) == 2
        captured = capsys.readouterr()
        assert message in captured.err
        assert captured.out == ""
        assert (
            _rows(engine, "SELECT processing_id, status::text FROM processing_state")
            == before
        )


def test_ops_inspect_serves_the_database_deployment(
    engines: dict[UUID, Engine],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The check lets the deployment the database holds through."""
    monkeypatch.setenv("REMEMBERSTACK_INTERNAL_OPS", "1")
    monkeypatch.setenv(
        "REMEMBERSTACK_DATABASE_URL",
        engines[_DEPLOYMENT_A].url.render_as_string(hide_password=False),
    )
    assert cli_main(["ops", "inspect", "--deployment", str(_DEPLOYMENT_A)]) == 0
    assert capsys.readouterr().out.strip().startswith("{")
