"""One explicit self-host composition for D159 forget: hide, sweep, reapply."""

from typing import Self
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine

from remember.models import Forget as ForgetAnswer
from remember.models import ForgetList
from rememberstack.adapters.selfhost import SelfHostProjectionPurger
from rememberstack.model import Forget
from rememberstack.model import KnowledgeErasure
from rememberstack.model import PipelineStage
from rememberstack.ports.model_provider import ModelProviderPort
from rememberstack.ports.purge import CorpusCachePurgePort
from rememberstack.ports.purge import KGitPurgePort
from rememberstack.ports.purge import ObjectPurgePort
from rememberstack.spine import EntityProfileRefresher
from rememberstack.spine import ForgetCatalog
from rememberstack.spine import KnowledgeControlPlane
from rememberstack.workers import ForgetHandler
from rememberstack.workers import ForgetService
from rememberstack.workers import HandlerRegistry
from rememberstack.workers.corpus_publication import CorpusPublisher
from rememberstack.workers.forget import DEFAULT_QUIET_PERIOD_S
from rememberstack.workers.forget import ForgetKnowledge
from rememberstack.workers.forget import ForgetKnowledgeEraser


class SelfHostForget:
    """The internal request entry point and the sweep worker over selected stores."""

    def __init__(self, *, service: ForgetService, handler: ForgetHandler) -> None:
        """Retain one shared forget graph for every self-host surface."""
        self._service = service
        self._handler = handler

    @classmethod
    def from_stores(
        cls,
        *,
        engine: Engine,
        deployment_id: UUID,
        model_provider: ModelProviderPort,
        embedding_model: str,
        object_purgers: tuple[ObjectPurgePort, ...],
        identity_interval_s: float,
        corpus_store: ObjectPurgePort,
        publisher: CorpusPublisher,
        k_git: KGitPurgePort | None = None,
        caches: CorpusCachePurgePort | None = None,
        quiet_period_s: float = DEFAULT_QUIET_PERIOD_S,
    ) -> Self:
        """D147: compose the hide and the sweep over the deployment's actual stores.

        The stock API profile has no K store. If K pages exist, the host must
        supply the K repository; its absence never silently skips them.
        ``deployment_id`` comes from the deployment's settings: the sweep's
        profile refresh derives identity-check slots from it, and it names the
        K commit lease.
        """
        catalog = ForgetCatalog(engine=engine)
        service = ForgetService(engine=engine, catalog=catalog)
        knowledge: ForgetKnowledge = (
            _NoKnowledgeStore(engine=engine)
            if k_git is None
            else ForgetKnowledgeEraser(
                catalog=catalog,
                control_plane=KnowledgeControlPlane(engine=engine),
                repository=k_git,
                deployment_id=deployment_id,
            )
        )
        handler = ForgetHandler(
            service=service,
            catalog=catalog,
            profile_refresher=EntityProfileRefresher(
                engine=engine,
                model_provider=model_provider,
                embedding_model=embedding_model,
                identity_interval_s=identity_interval_s,
            ),
            object_purgers=object_purgers,
            projection_purger=SelfHostProjectionPurger(
                publisher=publisher, object_purger=corpus_store, caches=caches
            ),
            knowledge=knowledge,
            deployment_id=deployment_id,
            quiet_period_s=quiet_period_s,
        )
        return cls(
            service=ForgetService(engine=engine, catalog=catalog), handler=handler
        )

    @property
    def handler(self) -> ForgetHandler:
        """The sweep worker for the ``forget`` stage."""
        return self._handler

    def register(self, *, registry: HandlerRegistry) -> None:
        """Install the one unlaned forget worker handler."""
        registry.register(stage=PipelineStage.FORGET, handler=self._handler)

    def request(
        self, *, deployment_id: UUID, doc_id: UUID, forget_id: UUID | None = None
    ) -> tuple[Forget, bool]:
        """Hide one lineage and start its sweeps; a repeat returns the record."""
        return self._service.request(
            deployment_id=deployment_id, doc_id=doc_id, forget_id=forget_id
        )


class SelfHostForgetRequests:
    """Serve forget and its records on the public surfaces (D159 §3.10).

    Only the hide runs in the request, so this needs the spine alone; the
    worker's ``forget`` handler sweeps the stores.
    """

    def __init__(self, *, engine: Engine) -> None:
        """Bind the hide and the record catalog to the spine database."""
        self._catalog = ForgetCatalog(engine=engine)
        self._service = ForgetService(engine=engine, catalog=self._catalog)

    def forget_document(
        self, *, deployment_id: UUID, doc_id: UUID
    ) -> tuple[ForgetAnswer, bool]:
        """Hide one lineage and start its sweeps; a repeat returns the record."""
        forget, created = self._service.request(
            deployment_id=deployment_id, doc_id=doc_id
        )
        return _answer(forget), created

    def list_forgets(self) -> ForgetList:
        """Every record of the deployment, oldest first."""
        return ForgetList(
            forgets=tuple(_answer(forget) for forget in self._catalog.records())
        )

    def get_forget(self, *, forget_id: UUID) -> ForgetAnswer:
        """One record, or ``ForgetNotFoundError``."""
        return _answer(self._catalog.record(forget_id=forget_id))


def _answer(forget: Forget) -> ForgetAnswer:
    """The public view of a record: its identity and progress."""
    return ForgetAnswer(
        forget_id=forget.forget_id,
        doc_id=forget.doc_id,
        status=forget.status.value,
        requested_at=forget.requested_at,
        completed_at=forget.completed_at,
        blocking_k_paths=forget.blocking_k_paths,
        last_error=forget.last_error,
    )


class _NoKnowledgeStore:
    """The source/claims/facts profile has no Plane-K repository to erase."""

    def __init__(self, *, engine: Engine) -> None:
        self._engine = engine

    def erase(
        self, *, forget: Forget, drop_artifact_ids: tuple[UUID, ...], first: bool
    ) -> KnowledgeErasure:
        del forget, first
        if drop_artifact_ids:
            with self._engine.connect() as connection:
                present = connection.execute(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM knowledge_artifacts"
                        " WHERE artifact_id = ANY(CAST(:ids AS uuid[])))"
                    ),
                    {"ids": list(drop_artifact_ids)},
                ).scalar_one()
            if present:
                raise RuntimeError("K pages require a composed K repository")
        return KnowledgeErasure(removed=False)

    def flag(self, *, forget: Forget, paths: tuple[str, ...]) -> None:
        del forget, paths
