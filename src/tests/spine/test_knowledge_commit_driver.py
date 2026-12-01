"""WP-6.2 acceptance: one locked K publish and crash-safe PG finalization."""

from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from threading import Lock
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from rememberstack.adapters.selfhost import LocalGitRepository
from rememberstack.adapters.selfhost.git import KRepositoryMovedError
from rememberstack.core import knowledge_content_hash
from rememberstack.core import KnowledgeAuthoredDeclarationError
from rememberstack.core import KnowledgePageValidationError
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import Forget
from rememberstack.model import KnowledgeArtifactCreate
from rememberstack.model import KnowledgeCommitCycleResult
from rememberstack.model import KnowledgeCompilationWrite
from rememberstack.model import KnowledgeLayer
from rememberstack.model import KnowledgeMovePageProposal
from rememberstack.model import KnowledgePageCompileOutput
from rememberstack.model import KnowledgePageCompileRequest
from rememberstack.model import KnowledgePageKind
from rememberstack.model import KnowledgePlanRunKind
from rememberstack.model import KnowledgePlanRunStatus
from rememberstack.model import KnowledgePlanRunWrite
from rememberstack.model import KnowledgePlanTrigger
from rememberstack.model import KRevision
from rememberstack.ports import KGitRemotePort
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import ForgetCatalog
from rememberstack.spine import knowledge as knowledge_module
from rememberstack.spine import KnowledgeCommitBusyError
from rememberstack.spine import KnowledgeCompilationError
from rememberstack.spine import KnowledgeControlPlane
from rememberstack.spine.settings import load_database_settings
from rememberstack.workers import ForgetKnowledgeEraser
from rememberstack.workers import knowledge_driver
from rememberstack.workers import KnowledgeAuthoredSynchronizer
from rememberstack.workers import KnowledgeCommitDriver
from rememberstack.workers import KnowledgeCommitSettings
from rememberstack.workers.knowledge_driver import KnowledgeRedactionSync
from tests.adapters.test_selfhost_git import _commit
from tests.adapters.test_selfhost_git import _git
from tests.adapters.test_selfhost_git import _output
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("62000000-0000-0000-0000-000000000002")


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head and expose the accepted PostgreSQL engine."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for real Plane-K proofs")
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def graph(database_engine: Engine) -> "_CompileGraph":
    """Give each proof one deployment and a stale model/child/parent/root graph."""
    with database_engine.begin() as connection:
        connection.execute(text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="k-commit",
            name="K commit proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
            knowledge_repo_uri="mem://knowledge.git",
        )
    )
    return _CompileGraph(engine=database_engine)


class _CompileGraph:
    """Compact four-page dependency graph with a shared scope model."""

    def __init__(self, *, engine: Engine) -> None:
        """Create stale artifacts while retaining an old consistent live version."""
        self.engine = engine
        self.control = KnowledgeControlPlane(engine=engine)
        self.scope_id = uuid4()
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO scopes (scope_id, deployment_id, slug, name, git_path)"
                    " VALUES (:scope, :deployment, 'work', 'Work', 'work')"
                ),
                {"scope": self.scope_id, "deployment": _DEPLOYMENT_ID},
            )

        self.model = self._page(git_path="work/model.md", kind="model_page")
        self.root = self._page(git_path="_index.md", kind="summary")
        self.parent = self._page(
            git_path="work/parent.md", kind="summary", parent_artifact_id=self.root
        )
        self.child = self._page(
            git_path="work/child.md", kind="profile", parent_artifact_id=self.parent
        )
        self.artifact_ids = (self.model, self.child, self.parent, self.root)
        self.paths_by_id = {
            self.model: "work/model.md",
            self.root: "_index.md",
            self.parent: "work/parent.md",
            self.child: "work/child.md",
        }
        self.old_files = {path: f"# Old {path}\n" for path in self.paths_by_id.values()}
        with engine.begin() as connection:
            for artifact_id, git_path in self.paths_by_id.items():
                old_markdown = self.old_files[git_path]
                connection.execute(
                    text(
                        "UPDATE knowledge_artifacts"
                        " SET status = 'stale', page_summary = :summary,"
                        " content_hash = :content_hash, inputs_hash = :inputs_hash"
                        " WHERE artifact_id = :artifact"
                    ),
                    {
                        "artifact": artifact_id,
                        "summary": f"old:{git_path}",
                        "content_hash": knowledge_content_hash(markdown=old_markdown),
                        "inputs_hash": "f" * 64,
                    },
                )

    def _page(
        self, *, git_path: str, kind: str, parent_artifact_id: UUID | None = None
    ) -> UUID:
        """Register one compiled page in FK-safe parent-before-child order."""
        artifact_id = uuid4()
        self.control.create_artifact(
            artifact=KnowledgeArtifactCreate(
                artifact_id=artifact_id,
                deployment_id=_DEPLOYMENT_ID,
                layer=KnowledgeLayer.K1,
                page_kind=KnowledgePageKind.COMPILED,
                scope_id=self.scope_id,
                parent_artifact_id=parent_artifact_id,
                git_path=git_path,
                curation_path=f"{git_path}.curation.md",
                artifact_kind=kind,
                writer_version="writer-test",
            )
        )
        return artifact_id


class _GitRemote:
    """In-memory remote whose checkout boundary uses real filesystem files."""

    def __init__(self, *, files: dict[str, str]) -> None:
        self.files = dict(files)
        self.head = "head-0"
        self.publish_calls = 0
        self.fail_publish = False

    def checkout(self, *, destination: Path) -> KRevision:
        """Materialize the current remote revision into the disposable checkout."""
        for git_path, body in self.files.items():
            target = destination.joinpath(*git_path.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
        return KRevision(self.head)

    def publish(self, *, worktree: Path, compiled: Mapping[str, UUID]) -> KRevision:
        """Capture all Markdown files as one new revision or fail before mutation."""
        del compiled
        self.publish_calls += 1
        if self.fail_publish:
            raise RuntimeError("simulated git push failure")
        self.files = {
            path.relative_to(worktree).as_posix(): path.read_text(encoding="utf-8")
            for path in worktree.rglob("*.md")
        }
        self.head = f"head-{self.publish_calls}"
        return KRevision(self.head)


class _Compiler:
    """Predictable one-page seam used to observe dependency context."""

    def __init__(
        self,
        *,
        broken_artifact_id: UUID | None = None,
        unchanged_summary_ids: frozenset[UUID] = frozenset(),
    ) -> None:
        self.broken_artifact_id = broken_artifact_id
        self.unchanged_summary_ids = unchanged_summary_ids
        self.requests: list[KnowledgePageCompileRequest] = []

    def compile_page(
        self, *, request: KnowledgePageCompileRequest
    ) -> KnowledgePageCompileOutput:
        """Return a valid result, optionally with one intentionally broken link."""
        self.requests.append(request)
        artifact = request.artifact
        markdown = f"# New {artifact.git_path}\n"
        if artifact.artifact_id == self.broken_artifact_id:
            markdown += "\n[Missing](missing.md)\n"
        summary = (
            artifact.page_summary
            if artifact.artifact_id in self.unchanged_summary_ids
            else f"new:{artifact.git_path}"
        )
        assert summary is not None
        return KnowledgePageCompileOutput(
            compilation=KnowledgeCompilationWrite(
                compilation_id=uuid4(),
                deployment_id=artifact.deployment_id,
                artifact_id=artifact.artifact_id,
                inputs_hash=knowledge_content_hash(
                    markdown=f"inputs:{artifact.artifact_id}"
                ),
                candidate_count=0,
                uncited_count=0,
                citations=(),
                writer_version="writer-test",
                page_summary=summary,
                content_hash=knowledge_content_hash(markdown=markdown),
            ),
            markdown=markdown,
        )


class _ConcurrentCompiler(_Compiler):
    """Barrier-backed compiler proving siblings overlap in one dependency wave."""

    def __init__(self, *, concurrent_artifact_ids: frozenset[UUID]) -> None:
        super().__init__()
        self.concurrent_artifact_ids = concurrent_artifact_ids
        self.barrier = Barrier(len(concurrent_artifact_ids))
        self.lock = Lock()
        self.active = 0
        self.peak_active = 0

    def compile_page(
        self, *, request: KnowledgePageCompileRequest
    ) -> KnowledgePageCompileOutput:
        """Hold only the selected sibling calls until each is concurrently active."""
        if request.artifact.artifact_id not in self.concurrent_artifact_ids:
            return super().compile_page(request=request)
        with self.lock:
            self.active += 1
            self.peak_active = max(self.peak_active, self.active)
        try:
            self.barrier.wait(timeout=10)
            return super().compile_page(request=request)
        finally:
            with self.lock:
                self.active -= 1


class _FailFirstFinalizeControlPlane(KnowledgeControlPlane):
    """Simulate process death after publish and before PG finalization."""

    def __init__(self, *, engine: Engine) -> None:
        super().__init__(engine=engine)
        self.fail_next_finalize = True

    def commit_compilations(
        self, *, compilations: Sequence[KnowledgeCompilationWrite], git_commit: str
    ) -> None:
        """Fail exactly once, then expose the real idempotent recovery method."""
        if self.fail_next_finalize:
            self.fail_next_finalize = False
            raise RuntimeError("simulated post-publish process crash")
        super().commit_compilations(compilations=compilations, git_commit=git_commit)


class _NoRedactions:
    """No forget waits in these proofs; the real check has its own tests."""

    def sync_redactions(self, *, deployment_id: UUID, worktree: Path) -> None:
        del deployment_id, worktree


def _run(
    *,
    graph: _CompileGraph,
    remote: KGitRemotePort,
    compiler: _Compiler,
    control: KnowledgeControlPlane | None = None,
    redactions: KnowledgeRedactionSync | None = None,
) -> KnowledgeCommitCycleResult:
    """Run one cycle with no future curation exclusions."""
    return KnowledgeCommitDriver(
        control_plane=control or graph.control,
        git_remote=remote,
        compiler=compiler,
        settings=KnowledgeCommitSettings(max_parallel_pages=4),
        redactions=redactions or _NoRedactions(),
    ).run_cycle(deployment_id=_DEPLOYMENT_ID, exclusions_by_artifact={})


def test_cycle_compiles_dependencies_and_publishes_once(graph: _CompileGraph) -> None:
    """Fresh summaries flow model→pages and child→parent inside one git commit."""
    remote = _GitRemote(files=graph.old_files)
    compiler = _Compiler()

    result = _run(graph=graph, remote=remote, compiler=compiler)

    assert result.published_revision == "head-1"
    assert result.compiled_artifact_ids == graph.artifact_ids
    assert remote.publish_calls == 1
    assert [request.artifact.artifact_id for request in compiler.requests] == list(
        graph.artifact_ids
    )


@pytest.mark.parametrize("cycle_fails", [False, True])
def test_checkout_cleanup_keeps_any_cycle_error(
    graph: _CompileGraph,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    cycle_fails: bool,
) -> None:
    remote = _GitRemote(files=graph.old_files)
    remote.fail_publish = cycle_fails
    cleanup_error = PermissionError("could not unlink private-checkout-canary.md")

    class FailingCheckoutCleanup(TemporaryDirectory):
        def cleanup(self) -> None:
            super().cleanup()
            raise cleanup_error

    monkeypatch.setattr(knowledge_driver, "TemporaryDirectory", FailingCheckoutCleanup)

    if not cycle_fails:
        with pytest.raises(PermissionError) as raised:
            _run(graph=graph, remote=remote, compiler=_Compiler())
        assert raised.value is cleanup_error
        return

    with pytest.raises(RuntimeError, match="simulated git push failure") as raised:
        _run(graph=graph, remote=remote, compiler=_Compiler())

    assert raised.value.__context__ is None
    (record,) = [
        record
        for record in caplog.records
        if record.__dict__.get("error_code")
        == "knowledge_cycle_checkout_cleanup_failed"
    ]
    assert record.__dict__["exception_type"] == "PermissionError"
    assert record.__dict__["deployment_id"] == str(_DEPLOYMENT_ID)
    assert record.exc_info is None
    assert "private-checkout-canary.md" not in caplog.text


def test_disjoint_sibling_writers_run_in_one_bounded_parallel_wave(
    graph: _CompileGraph,
) -> None:
    """Independent children overlap, while their parent still consumes both summaries."""
    sibling = graph._page(
        git_path="work/sibling.md", kind="profile", parent_artifact_id=graph.parent
    )
    sibling_body = "# Old work/sibling.md\n"
    with graph.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE knowledge_artifacts"
                " SET status = 'stale', page_summary = 'old:work/sibling.md',"
                " content_hash = :content_hash, inputs_hash = :inputs_hash"
                " WHERE artifact_id = :artifact"
            ),
            {
                "artifact": sibling,
                "content_hash": knowledge_content_hash(markdown=sibling_body),
                "inputs_hash": "e" * 64,
            },
        )
    remote = _GitRemote(files={**graph.old_files, "work/sibling.md": sibling_body})
    compiler = _ConcurrentCompiler(
        concurrent_artifact_ids=frozenset((graph.child, sibling))
    )

    result = _run(graph=graph, remote=remote, compiler=compiler)

    assert compiler.peak_active == 2
    assert result.published_revision == "head-1"
    parent_request = next(
        request
        for request in compiler.requests
        if request.artifact.artifact_id == graph.parent
    )
    assert set(parent_request.child_summaries) == {graph.child, sibling}
    requests = {request.artifact.artifact_id: request for request in compiler.requests}
    assert requests[graph.model].shared_model_summary is None
    assert requests[graph.child].shared_model_summary == "new:work/model.md"
    assert requests[graph.parent].child_summaries == {
        graph.child: "new:work/child.md",
        sibling: "new:work/sibling.md",
    }
    assert requests[graph.root].child_summaries == {graph.parent: "new:work/parent.md"}

    with graph.engine.connect() as connection:
        artifacts = connection.execute(
            text(
                "SELECT artifact_id, status::text AS status, page_summary"
                " FROM knowledge_artifacts WHERE deployment_id = :deployment"
            ),
            {"deployment": _DEPLOYMENT_ID},
        ).mappings()
        transcripts = connection.execute(
            text(
                "SELECT cycle_id, git_commit FROM knowledge_compilations"
                " WHERE deployment_id = :deployment"
            ),
            {"deployment": _DEPLOYMENT_ID},
        ).mappings()
        artifact_rows = {row["artifact_id"]: row for row in artifacts}
        transcript_rows = list(transcripts)
    assert all(row["status"] == "active" for row in artifact_rows.values())
    assert all(row["page_summary"].startswith("new:") for row in artifact_rows.values())
    assert len(transcript_rows) == 5
    assert len({row["cycle_id"] for row in transcript_rows}) == 1
    assert {row["git_commit"] for row in transcript_rows} == {"head-1"}


def test_cycle_reads_prior_page_and_curation_sidecar_from_checkout(
    graph: _CompileGraph,
) -> None:
    """Compiler context is bound to the exact repository revision held by the driver."""
    curation_path = f"{graph.paths_by_id[graph.child]}.curation.md"
    curation = "Keep the employment timeline concise.\n"
    remote = _GitRemote(files={**graph.old_files, curation_path: curation})
    compiler = _Compiler()

    _run(graph=graph, remote=remote, compiler=compiler)

    requests = {request.artifact.artifact_id: request for request in compiler.requests}
    child_request = requests[graph.child]
    assert child_request.previous_markdown == graph.old_files["work/child.md"]
    assert child_request.curation_markdown == curation
    assert child_request.curation_hash == knowledge_content_hash(markdown=curation)
    assert requests[graph.parent].curation_markdown is None
    assert requests[graph.parent].curation_hash is None


def test_rejected_quarantine_edit_is_not_reused_as_previous_machine_prose(
    graph: _CompileGraph,
) -> None:
    """Rejecting a direct edit regenerates from evidence without absorbing that edit."""
    with graph.engine.begin() as connection:
        connection.execute(text("UPDATE knowledge_artifacts SET status = 'active'"))
    edited = "# Direct human edit\n\nDo not absorb this body.\n"
    remote = _GitRemote(files={**graph.old_files, "work/child.md": edited})

    first = _run(graph=graph, remote=remote, compiler=_Compiler())

    assert first.quarantined_artifact_ids == (graph.child,)
    assert first.published_revision is None
    with graph.engine.connect() as connection:
        quarantine_id = connection.execute(
            text(
                "SELECT quarantine_id FROM knowledge_quarantines"
                " WHERE artifact_id = :artifact AND status = 'proposed'"
            ),
            {"artifact": graph.child},
        ).scalar_one()
    graph.control.reject_quarantined_edit(
        quarantine_id=quarantine_id, reviewed_by="test-reviewer"
    )
    compiler = _Compiler()

    second = _run(graph=graph, remote=remote, compiler=compiler)

    child_request = next(
        request
        for request in compiler.requests
        if request.artifact.artifact_id == graph.child
    )
    assert child_request.previous_markdown is None
    assert second.published_revision == "head-1"
    assert remote.files["work/child.md"] == "# New work/child.md\n"


def test_changed_child_summary_propagates_through_active_ancestors(
    graph: _CompileGraph,
) -> None:
    """A child can stale its parent and root during, rather than after, the cycle."""
    with graph.engine.begin() as connection:
        connection.execute(text("UPDATE knowledge_artifacts SET status = 'active'"))
        connection.execute(
            text(
                "UPDATE knowledge_artifacts SET status = 'stale'"
                " WHERE artifact_id = :artifact"
            ),
            {"artifact": graph.child},
        )
    remote = _GitRemote(files=graph.old_files)
    compiler = _Compiler()

    result = _run(graph=graph, remote=remote, compiler=compiler)

    assert result.compiled_artifact_ids == (graph.child, graph.parent, graph.root)
    assert [request.artifact.artifact_id for request in compiler.requests] == [
        graph.child,
        graph.parent,
        graph.root,
    ]
    assert remote.publish_calls == 1


def test_unchanged_child_summary_does_not_overcompile_active_ancestors(
    graph: _CompileGraph,
) -> None:
    """Potential ancestors are skipped when their hash-visible child input is stable."""
    with graph.engine.begin() as connection:
        connection.execute(text("UPDATE knowledge_artifacts SET status = 'active'"))
        connection.execute(
            text(
                "UPDATE knowledge_artifacts SET status = 'stale'"
                " WHERE artifact_id = :artifact"
            ),
            {"artifact": graph.child},
        )
    remote = _GitRemote(files=graph.old_files)
    compiler = _Compiler(unchanged_summary_ids=frozenset({graph.child}))

    result = _run(graph=graph, remote=remote, compiler=compiler)

    assert result.compiled_artifact_ids == (graph.child,)
    assert [request.artifact.artifact_id for request in compiler.requests] == [
        graph.child
    ]
    assert remote.publish_calls == 1


def test_validation_failure_never_writes_or_publishes(graph: _CompileGraph) -> None:
    """One invalid page aborts the batch while the old remote and live state remain."""
    remote = _GitRemote(files=graph.old_files)
    compiler = _Compiler(broken_artifact_id=graph.child)

    with pytest.raises(KnowledgePageValidationError, match="unresolved internal"):
        _run(graph=graph, remote=remote, compiler=compiler)

    assert remote.publish_calls == 0
    assert remote.files == graph.old_files
    with graph.engine.connect() as connection:
        failures = list(
            connection.execute(
                text(
                    "SELECT artifact_id, cycle_id, git_commit, failed_at, failure"
                    " FROM knowledge_compilations"
                )
            ).mappings()
        )
        statuses = set(
            connection.execute(
                text("SELECT status::text FROM knowledge_artifacts")
            ).scalars()
        )
    assert len(failures) == 1
    assert failures[0]["artifact_id"] == graph.child
    assert failures[0]["cycle_id"] is None
    assert failures[0]["git_commit"] is None
    assert failures[0]["failed_at"] is not None
    assert "KnowledgePageValidationError" in failures[0]["failure"]
    assert statuses == {"stale"}


def test_validation_and_failure_ledger_errors_remain_visible_together(
    graph: _CompileGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ledger outage cannot mask the page-validation error that aborted publish."""
    remote = _GitRemote(files=graph.old_files)

    def fail_ledger(*, failure: object) -> None:
        raise RuntimeError("failure ledger unavailable")

    monkeypatch.setattr(graph.control, "record_failed_compilation", fail_ledger)

    with pytest.raises(ExceptionGroup) as captured:
        _run(
            graph=graph,
            remote=remote,
            compiler=_Compiler(broken_artifact_id=graph.child),
        )

    assert any(
        isinstance(error, KnowledgePageValidationError)
        for error in captured.value.exceptions
    )
    assert any(isinstance(error, RuntimeError) for error in captured.value.exceptions)
    assert remote.publish_calls == 0


def test_push_failure_keeps_old_live_page_and_durable_pending_cycle(
    graph: _CompileGraph,
) -> None:
    """Pending transcript data never becomes live until git publish succeeds."""
    remote = _GitRemote(files=graph.old_files)
    remote.fail_publish = True

    with pytest.raises(RuntimeError, match="git push failure"):
        _run(graph=graph, remote=remote, compiler=_Compiler())

    assert remote.files == graph.old_files
    with graph.engine.connect() as connection:
        artifacts = list(
            connection.execute(
                text(
                    "SELECT status::text AS status, page_summary"
                    " FROM knowledge_artifacts"
                )
            ).mappings()
        )
        pending = list(
            connection.execute(
                text(
                    "SELECT cycle_id, git_commit, page_summary, content_hash, citations"
                    " FROM knowledge_compilations"
                )
            ).mappings()
        )
    assert all(row["status"] == "stale" for row in artifacts)
    assert all(row["page_summary"].startswith("old:") for row in artifacts)
    assert len(pending) == 4
    assert len({row["cycle_id"] for row in pending}) == 1
    assert all(row["git_commit"] is None for row in pending)
    assert all(row["page_summary"] and row["content_hash"] for row in pending)
    assert all(row["citations"] == [] for row in pending)


def test_startup_recovers_published_cycle_without_second_publish(
    graph: _CompileGraph,
) -> None:
    """Remote content hashes prove a post-publish cycle and finalize it exactly once."""
    remote = _GitRemote(files=graph.old_files)
    compiler = _Compiler()
    control = _FailFirstFinalizeControlPlane(engine=graph.engine)

    with pytest.raises(RuntimeError, match="post-publish process crash"):
        _run(graph=graph, remote=remote, compiler=compiler, control=control)

    assert remote.publish_calls == 1
    with graph.engine.connect() as connection:
        pending_cycle = connection.execute(
            text("SELECT DISTINCT cycle_id FROM knowledge_compilations")
        ).scalar_one()
        assert set(
            connection.execute(
                text("SELECT status::text FROM knowledge_artifacts")
            ).scalars()
        ) == {"stale"}

    result = _run(graph=graph, remote=remote, compiler=compiler, control=control)

    assert result.published_revision is None
    assert result.recovered_cycle_ids == (pending_cycle,)
    assert remote.publish_calls == 1
    assert len(compiler.requests) == 4
    with graph.engine.connect() as connection:
        assert set(
            connection.execute(
                text("SELECT status::text FROM knowledge_artifacts")
            ).scalars()
        ) == {"active"}
        assert set(
            connection.execute(
                text("SELECT git_commit FROM knowledge_compilations")
            ).scalars()
        ) == {"head-1"}


def test_finalize_rejects_partial_cycle_without_partial_live_state(
    graph: _CompileGraph,
) -> None:
    """The control plane cannot finalize a subset of one recorded publish batch."""
    compiler = _Compiler()
    artifacts = {
        artifact.artifact_id: artifact
        for artifact in graph.control.compile_artifacts(deployment_id=_DEPLOYMENT_ID)
    }
    compilations = tuple(
        compiler.compile_page(
            request=KnowledgePageCompileRequest(artifact=artifacts[artifact_id])
        ).compilation
        for artifact_id in (graph.child, graph.parent)
    )
    cycle_id = uuid4()
    graph.control.record_pending_compilations(
        cycle_id=cycle_id, compilations=compilations
    )

    with pytest.raises(KnowledgeCompilationError, match="complete pending cycle"):
        graph.control.commit_compilation(
            compilation=compilations[0], git_commit="head-partial"
        )

    with graph.engine.connect() as connection:
        assert set(
            connection.execute(
                text(
                    "SELECT git_commit FROM knowledge_compilations"
                    " WHERE cycle_id = :cycle"
                ),
                {"cycle": cycle_id},
            ).scalars()
        ) == {None}
        assert set(
            connection.execute(
                text(
                    "SELECT status::text FROM knowledge_artifacts"
                    " WHERE artifact_id IN (:child, :parent)"
                ),
                {"child": graph.child, "parent": graph.parent},
            ).scalars()
        ) == {"stale"}


def test_second_driver_cannot_enter_deployment_commit_cycle(
    graph: _CompileGraph,
) -> None:
    """The session advisory lock enforces one automated committer per deployment."""
    competing = KnowledgeControlPlane(engine=graph.engine)

    with graph.control.commit_lease(deployment_id=_DEPLOYMENT_ID):
        with pytest.raises(KnowledgeCommitBusyError):
            with competing.commit_lease(deployment_id=_DEPLOYMENT_ID):
                pytest.fail("competing driver unexpectedly acquired the commit lease")


def test_a_lost_commit_lease_does_not_replace_the_cycle_error(
    graph: _CompileGraph,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A release that finds the lease lost is logged; the cycle error propagates."""
    cycle_error = RuntimeError("simulated cycle failure")
    # Release the lock, but report it as already lost (NOT is never constant-folded).
    monkeypatch.setattr(
        knowledge_module,
        "_RELEASE_COMMIT_LEASE",
        text(
            "SELECT NOT pg_advisory_unlock(hashtextextended('k-commit:'"
            " || CAST(:deployment_id AS text), 0))"
        ),
    )

    with (
        pytest.raises(RuntimeError) as raised,
        graph.control.commit_lease(deployment_id=_DEPLOYMENT_ID),
    ):
        raise cycle_error

    assert raised.value is cycle_error
    (record,) = [
        record
        for record in caplog.records
        if record.__dict__.get("error_code") == "k_commit_lease_release_failed"
    ]
    assert record.__dict__["exception_type"] == "KnowledgeCompilationError"
    assert record.__dict__["deployment_id"] == str(_DEPLOYMENT_ID)
    assert record.exc_info is None
    with pytest.raises(KnowledgeCompilationError, match="lease was lost"):
        with graph.control.commit_lease(deployment_id=_DEPLOYMENT_ID):
            pass


@pytest.mark.parametrize("cycle_fails", [False, True])
def test_a_failed_lease_release_never_leaves_the_lock_held(
    graph: _CompileGraph, monkeypatch: pytest.MonkeyPatch, cycle_fails: bool
) -> None:
    """A release that errors before unlocking drops its session, lock included."""
    with monkeypatch.context() as patch:
        patch.setattr(knowledge_module, "_RELEASE_COMMIT_LEASE", text("SELECT 1/0"))
        with pytest.raises(RuntimeError if cycle_fails else DBAPIError):
            with graph.control.commit_lease(deployment_id=_DEPLOYMENT_ID):
                if cycle_fails:
                    raise RuntimeError("simulated cycle failure")
    # Without the invalidation the pooled session would still hold the lock,
    # which only another session can see (advisory locks are re-entrant).
    other = create_engine(graph.engine.url, poolclass=NullPool)
    try:
        with other.connect() as connection:
            assert connection.execute(
                text(
                    "SELECT pg_try_advisory_lock(hashtextextended('k-commit:'"
                    " || CAST(:d AS text), 0))"
                ),
                {"d": _DEPLOYMENT_ID},
            ).scalar_one()
    finally:
        other.dispose()


def test_driver_quarantines_direct_body_drift_before_compilation(
    graph: _CompileGraph,
) -> None:
    """A checkout edit remains intact and its compiled owner leaves the schedule."""
    remote = _GitRemote(files=graph.old_files)
    direct_edit = "# Direct human edit\n\nDo not overwrite this.\n"
    remote.files[graph.paths_by_id[graph.child]] = direct_edit
    compiler = _Compiler()

    result = _run(graph=graph, remote=remote, compiler=compiler)

    assert result.quarantined_artifact_ids == (graph.child,)
    assert graph.child not in {
        request.artifact.artifact_id for request in compiler.requests
    }
    assert remote.files[graph.paths_by_id[graph.child]] == direct_edit
    with graph.engine.connect() as connection:
        artifact_status = connection.execute(
            text(
                "SELECT status::text FROM knowledge_artifacts"
                " WHERE artifact_id = :artifact"
            ),
            {"artifact": graph.child},
        ).scalar_one()
        quarantine = (
            connection.execute(
                text(
                    "SELECT proposed_sidecar_entry, status"
                    " FROM knowledge_quarantines WHERE artifact_id = :artifact"
                ),
                {"artifact": graph.child},
            )
            .mappings()
            .one()
        )
    assert artifact_status == "quarantined"
    assert quarantine == {"proposed_sidecar_entry": direct_edit, "status": "proposed"}


def test_driver_registers_and_resyncs_authored_checkout_files(
    graph: _CompileGraph,
) -> None:
    """Committed Markdown enters through the authored door and is never rewritten."""
    authored_path = "decisions/ordering.md"
    authored_markdown = (
        "---\nwatch:\n  - page:work/child\n---\n"
        "# Ordering decision\n\nKeep this human-owned body.\n"
    )
    remote = _GitRemote(files={**graph.old_files, authored_path: authored_markdown})

    first = _run(graph=graph, remote=remote, compiler=_Compiler())

    assert len(first.registered_authored_artifact_ids) == 1
    authored_id = first.registered_authored_artifact_ids[0]
    assert remote.files[authored_path] == authored_markdown
    with graph.engine.connect() as connection:
        artifact = connection.execute(
            text(
                "SELECT page_kind::text, content_hash FROM knowledge_artifacts"
                " WHERE artifact_id = :artifact_id"
            ),
            {"artifact_id": authored_id},
        ).one()
        watched_id = connection.execute(
            text(
                "SELECT watched_artifact_id FROM knowledge_page_watches"
                " WHERE watcher_artifact_id = :artifact_id"
            ),
            {"artifact_id": authored_id},
        ).scalar_one()
    assert artifact == ("authored", knowledge_content_hash(markdown=authored_markdown))
    assert watched_id == graph.child

    second = _run(graph=graph, remote=remote, compiler=_Compiler())

    assert second.registered_authored_artifact_ids == ()
    assert second.synced_authored_artifact_ids == (authored_id,)
    assert second.published_revision is None
    assert remote.files[authored_path] == authored_markdown


def test_malformed_authored_frontmatter_aborts_before_publish(
    graph: _CompileGraph,
) -> None:
    """A visible declaration error cannot partially register or publish the cycle."""
    invalid_path = "decisions/invalid.md"
    remote = _GitRemote(
        files={**graph.old_files, invalid_path: '---\nwatch: ["entity:oops"]\n'}
    )

    with pytest.raises(KnowledgeAuthoredDeclarationError, match="closing delimiter"):
        _run(graph=graph, remote=remote, compiler=_Compiler())

    assert remote.publish_calls == 0
    with graph.engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM knowledge_artifacts"
                    " WHERE git_path = :git_path"
                ),
                {"git_path": invalid_path},
            ).scalar_one()
            == 0
        )


def test_authored_sync_rejects_markdown_symlink_escape(
    graph: _CompileGraph, tmp_path: Path
) -> None:
    """A committed symlink cannot register content read from outside the checkout."""
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside checkout\n", encoding="utf-8")
    (worktree / "evil.md").symlink_to(outside)

    with pytest.raises(KnowledgeCompilationError, match="escapes worktree"):
        KnowledgeAuthoredSynchronizer(control_plane=graph.control).sync_checkout(
            deployment_id=_DEPLOYMENT_ID,
            worktree=worktree,
            git_revision="symlink-revision",
        )

    with graph.engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM knowledge_artifacts"
                    " WHERE deployment_id = :deployment_id AND git_path = 'evil.md'"
                ),
                {"deployment_id": _DEPLOYMENT_ID},
            ).scalar_one()
            == 0
        )


def test_driver_reconciles_move_and_stamps_its_single_git_revision(
    graph: _CompileGraph,
) -> None:
    """An accepted move changes DB and files through the one-committer cycle."""
    run_id = uuid4()
    result = graph.control.record_plan_proposals(
        run=KnowledgePlanRunWrite(
            run_id=run_id,
            deployment_id=_DEPLOYMENT_ID,
            scope_id=graph.scope_id,
            run_kind=KnowledgePlanRunKind.PLANNER,
            trigger=KnowledgePlanTrigger.HUMAN,
            component_version="planner-test",
            input_hash=f"snapshot-{run_id}",
            session_transcript_uri=f"mem://planner/{run_id}.json",
            status=KnowledgePlanRunStatus.SUCCEEDED,
        ),
        proposals=(
            KnowledgeMovePageProposal(
                artifact_id=graph.child,
                old_git_path="work/child.md",
                new_git_path="work/moved-child.md",
                old_curation_path="work/child.md.curation.md",
                new_curation_path="work/moved-child.md.curation.md",
                old_parent_artifact_id=graph.parent,
                new_parent_artifact_id=graph.parent,
                rationale="The profile belongs at its stable navigation path.",
                confidence=Decimal("1"),
            ),
        ),
        auto_apply_max_expected_impact=Decimal("0"),
    )[0]
    remote = _GitRemote(files=graph.old_files)

    cycle = _run(graph=graph, remote=remote, compiler=_Compiler())

    assert cycle.published_revision == "head-1"
    assert cycle.stamped_plan_decision_ids == (result.decision_id,)
    assert "work/child.md" not in remote.files
    assert "work/moved-child.md" in remote.files
    with graph.engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT a.git_path, a.curation_path, d.application_commit"
                " FROM knowledge_artifacts a"
                " JOIN knowledge_plan_decisions d ON d.decision_id = :decision"
                " WHERE a.artifact_id = :artifact"
            ),
            {"artifact": graph.child, "decision": result.decision_id},
        ).one()
    assert row == ("work/moved-child.md", "work/moved-child.md.curation.md", "head-1")


def _truth(*, root: Path, files: dict[str, str]) -> Path:
    """A real truth repository whose branch holds ``files``, as before D159."""
    repository = root / "truth"
    _git("init", "--quiet", "-b", "main", str(repository))
    _git("-C", str(repository), "config", "user.name", "Fixture")
    _git("-C", str(repository), "config", "user.email", "fixture@example.test")
    for path, content in files.items():
        target = repository / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _commit(repository=repository, message="pre-D159 knowledge")
    return repository


def _local(repository: Path) -> LocalGitRepository:
    return LocalGitRepository(
        repository=repository,
        author_name="Fixture",
        author_email="fixture@example.test",
    )


def _redactions(graph: _CompileGraph, repository: Path) -> ForgetKnowledgeEraser:
    return ForgetKnowledgeEraser(
        catalog=ForgetCatalog(engine=graph.engine),
        control_plane=graph.control,
        repository=_local(repository),
    )


def test_compiled_pages_publish_as_a_snapshot_without_history(
    graph: _CompileGraph, tmp_path: Path
) -> None:
    """D159: compiled pages leave the branch and its history; authored pages keep it."""
    authored = "notes/decision.md"
    repository = _truth(
        root=tmp_path,
        files={**graph.old_files, authored: "# Decision\n\nHuman words.\n"},
    )
    compiled_paths = tuple(graph.paths_by_id.values())

    for _ in range(2):
        _run(
            graph=graph,
            remote=_local(repository),
            compiler=_Compiler(),
            redactions=_redactions(graph, repository),
        )
        with graph.engine.begin() as connection:
            connection.execute(text("UPDATE knowledge_artifacts SET status = 'stale'"))

    # The legacy history of compiled pages is gone from every branch commit.
    assert (
        _output(
            "-C",
            str(repository),
            "log",
            "--branches",
            "--tags",
            "--format=%H",
            "--",
            *compiled_paths,
        )
        == ""
    )
    tracked = _output("-C", str(repository), "ls-tree", "-r", "--name-only", "HEAD")
    assert tracked.splitlines() == [authored]
    assert (
        len(
            _output(
                "-C", str(repository), "log", "--format=%H", "--", authored
            ).splitlines()
        )
        == 1
    )
    # The snapshot is one parentless commit holding the current compiled pages.
    snapshot = "refs/rememberstack/compiled"
    assert _output("-C", str(repository), "rev-list", "--count", snapshot) == "1"
    assert sorted(
        _output(
            "-C", str(repository), "ls-tree", "-r", "--name-only", snapshot
        ).splitlines()
    ) == sorted(compiled_paths)
    assert _output("-C", str(repository), "show", f"{snapshot}:work/child.md") == (
        "# New work/child.md"
    )
    # A checkout sees both again, as one tree.
    checkout = tmp_path / "reader"
    _local(repository).checkout(destination=checkout)
    assert (checkout / "work/child.md").read_text(
        encoding="utf-8"
    ) == "# New work/child.md\n"
    assert (checkout / authored).is_file()


class _LeaseProbe(_Compiler):
    """While a writer runs, another K writer can take the lease and publish."""

    def __init__(self, *, control: KnowledgeControlPlane, repository: Path) -> None:
        super().__init__()
        self.control = control
        self.repository = repository
        self.acquired = False

    def compile_page(
        self, *, request: KnowledgePageCompileRequest
    ) -> KnowledgePageCompileOutput:
        if not self.acquired:
            with self.control.commit_lease(deployment_id=_DEPLOYMENT_ID):
                self.acquired = True
            (self.repository / "notes").mkdir(exist_ok=True)
            (self.repository / "notes/late.md").write_text("# Late\n", encoding="utf-8")
            _commit(repository=self.repository, message="a human commit meanwhile")
        return super().compile_page(request=request)


def test_writers_run_outside_the_lease_and_a_moved_repository_refuses_publish(
    graph: _CompileGraph, tmp_path: Path
) -> None:
    """D159: the K lease is held only to publish; publication is compare-and-swap."""
    repository = _truth(root=tmp_path, files=graph.old_files)
    compiler = _LeaseProbe(
        control=KnowledgeControlPlane(engine=graph.engine), repository=repository
    )

    with pytest.raises(KRepositoryMovedError):
        _run(
            graph=graph,
            remote=_local(repository),
            compiler=compiler,
            redactions=_redactions(graph, repository),
        )

    assert compiler.acquired
    assert _output("-C", str(repository), "log", "-1", "--format=%s") == (
        "a human commit meanwhile"
    )
    assert _output("-C", str(repository), "status", "--porcelain") == ""

    # The next cycle starts from the moved repository and publishes.
    result = _run(
        graph=graph,
        remote=_local(repository),
        compiler=_Compiler(),
        redactions=_redactions(graph, repository),
    )
    assert result.compiled_artifact_ids == graph.artifact_ids
    assert (repository / "notes/late.md").is_file()


def _waiting_forget(
    *, graph: _CompileGraph, doc_id: UUID, fact_id: UUID, path: str
) -> UUID:
    """A forget the sweep finished as waiting for one authored page."""
    forget_id = uuid4()
    with graph.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO forgets (forget_id, deployment_id, doc_id, version_ids,"
                " content_hashes, collected, blocking_k_paths, status)"
                " VALUES (:f, :d, :doc, '{}', '{}', CAST(:collected AS jsonb),"
                " ARRAY[CAST(:path AS text)], 'waiting_for_redaction')"
            ),
            {
                "f": forget_id,
                "d": _DEPLOYMENT_ID,
                "doc": doc_id,
                "collected": f'{{"fact_ids": ["{fact_id}"]}}',
                "path": path,
            },
        )
    return forget_id


def _forget_state(*, graph: _CompileGraph, forget_id: UUID) -> tuple[str, list[str]]:
    with graph.engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT status::text, blocking_k_paths FROM forgets"
                " WHERE forget_id = :f"
            ),
            {"f": forget_id},
        ).one()
    return row[0], list(row[1])


@pytest.mark.parametrize("facts_enabled", [True, False])
def test_k_sync_finishes_the_authored_wait_after_the_owner_edits(
    graph: _CompileGraph, tmp_path: Path, facts_enabled: bool
) -> None:
    """D159 §5 test 8: the owner's edit completes the forget, facts on or off."""
    doc_id, fact_id = uuid4(), uuid4()
    page = "notes/decision.md"
    repository = _truth(
        root=tmp_path,
        files={
            **graph.old_files,
            # The compact spelling a citation may use.
            page: f"# Decision\n\nSee relation {fact_id.hex.upper()}.\n",
            "notes/other.md": f"cites doc {doc_id} only in this old revision\n",
        },
    )
    (repository / "notes/other.md").write_text("clean now\n", encoding="utf-8")
    _commit(repository=repository, message="other page redacted earlier")
    if not facts_enabled:
        with graph.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployment_processing_layers (deployment_id,"
                    " claims_enabled, facts_enabled, changed_at)"
                    " VALUES (:d, true, false, now())"
                ),
                {"d": _DEPLOYMENT_ID},
            )
    forget_id = _waiting_forget(graph=graph, doc_id=doc_id, fact_id=fact_id, path=page)

    def cycle() -> KnowledgeCommitCycleResult:
        return _run(
            graph=graph,
            remote=_local(repository),
            compiler=_Compiler(),
            redactions=_redactions(graph, repository),
        )

    cycle()
    assert _forget_state(graph=graph, forget_id=forget_id) == (
        "waiting_for_redaction",
        [page],
    )
    # The K sync keeps the listed page's redaction flag raised.
    with graph.engine.connect() as connection:
        page_id = connection.execute(
            text("SELECT artifact_id FROM knowledge_artifacts WHERE git_path = :p"),
            {"p": page},
        ).scalar_one()
    assert graph.control.authored_review_state(artifact_id=page_id).redaction_required

    (repository / page).write_text("# Decision\n\nRedacted.\n", encoding="utf-8")
    _commit(repository=repository, message="owner redacts")
    cycle()

    assert _forget_state(graph=graph, forget_id=forget_id) == ("complete", [])
    for needle in (str(doc_id), fact_id.hex.upper()):
        assert (
            _output("-C", str(repository), "log", "--all", "-S", needle, "--format=%H")
            == ""
        )
    assert (repository / page).read_text(
        encoding="utf-8"
    ) == "# Decision\n\nRedacted.\n"
    assert _output("-C", str(repository), "status", "--porcelain") == ""


def test_a_waiting_page_holds_up_neither_redaction_nor_compilation(
    graph: _CompileGraph, tmp_path: Path
) -> None:
    """§5 test 5 and 8: a page still citing the forgotten document waits with
    its flag; another page's redaction completes and unrelated pages publish."""
    doc_id, fact_id = uuid4(), uuid4()
    first, second = "notes/first.md", "notes/second.md"
    cites = f'---\ncites: ["doc:{doc_id}"]\n---\n# Page\n'
    repository = _truth(
        root=tmp_path, files={**graph.old_files, first: cites, second: cites}
    )
    forget_id = _waiting_forget(graph=graph, doc_id=doc_id, fact_id=fact_id, path=first)
    with graph.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE forgets SET blocking_k_paths = CAST(:paths AS text[])"
                " WHERE forget_id = :f"
            ),
            {"f": forget_id, "paths": [first, second]},
        )
    (repository / first).write_text("# Page\n\nRedacted.\n", encoding="utf-8")
    _commit(repository=repository, message="owner redacts one page")

    result = _run(
        graph=graph,
        remote=_local(repository),
        compiler=_Compiler(),
        redactions=_redactions(graph, repository),
    )

    assert result.compiled_artifact_ids == graph.artifact_ids
    assert _forget_state(graph=graph, forget_id=forget_id) == (
        "waiting_for_redaction",
        [second],
    )
    assert _log_count(repository, first) == 1
    with graph.engine.connect() as connection:
        second_id = connection.execute(
            text("SELECT artifact_id FROM knowledge_artifacts WHERE git_path = :p"),
            {"p": second},
        ).scalar_one()
    assert graph.control.authored_review_state(artifact_id=second_id).redaction_required


def test_redaction_bookkeeping_failure_keeps_the_authored_cycle_error(
    graph: _CompileGraph,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    authored = "private-agreement-canary.md"
    repository = _truth(root=tmp_path, files=graph.old_files)
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside checkout\n", encoding="utf-8")
    (repository / authored).symlink_to(outside)
    _commit(repository=repository, message="invalid authored path")
    forget_id = _waiting_forget(
        graph=graph, doc_id=uuid4(), fact_id=uuid4(), path=authored
    )
    redactions = _redactions(graph, repository)
    record_error = RuntimeError("could not update the forget record")

    def fail_erase(**_: object) -> None:
        raise OSError(f"history rewrite failed for {authored}")

    def fail_record(self: ForgetCatalog, *, forget: Forget, code: str) -> None:
        assert forget.forget_id == forget_id
        assert code == "OSError"
        raise record_error

    monkeypatch.setattr(redactions, "erase", fail_erase)
    monkeypatch.setattr(ForgetCatalog, "record_error", fail_record)
    with pytest.raises(KnowledgeCompilationError, match=authored) as primary:
        _run(
            graph=graph,
            remote=_local(repository),
            compiler=_Compiler(),
            redactions=redactions,
        )

    assert primary.value.__context__ is None
    assert _forget_state(graph=graph, forget_id=forget_id) == (
        "waiting_for_redaction",
        [authored],
    )
    (secondary,) = [
        record
        for record in caplog.records
        if record.__dict__.get("error_code") == "forget_redaction_bookkeeping_failed"
    ]
    assert secondary.__dict__["exception_type"] == "RuntimeError"
    assert secondary.__dict__["forget_id"] == str(forget_id)
    assert secondary.exc_info is None
    assert authored not in caplog.text


def _log_count(repository: Path, path: str) -> int:
    return len(
        _output(
            "-C", str(repository), "log", "--all", "--format=%H", "--", path
        ).splitlines()
    )
