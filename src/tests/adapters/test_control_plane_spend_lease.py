"""D46 control-plane spend lease: metadata only, fail-closed when required."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from datetime import UTC
from decimal import Decimal
import json
from pathlib import Path
import re
import threading
from uuid import UUID
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from pydantic import BaseModel
from pydantic import SecretStr
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine

from rememberstack.adapters.openrouter import OpenRouterInvalidResponseError
from rememberstack.adapters.openrouter import OpenRouterModelProvider
from rememberstack.adapters.openrouter import OpenRouterProviderError
from rememberstack.adapters.openrouter import OpenRouterSettings
from rememberstack.adapters.selfhost.control_plane_spend_lease import (
    ControlPlaneSpendLease,
)
from rememberstack.adapters.selfhost.hashed_bearer_auth import digest_bearer_secret
from rememberstack.adapters.selfhost.hashed_bearer_auth import HashedBearerAuth
from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.model import DocumentPage
from rememberstack.model import EmbeddingRequest
from rememberstack.model import EmbeddingResponse
from rememberstack.model import IngestedVersion
from rememberstack.model import ModelRequest
from rememberstack.model import ProviderCallUsage
from rememberstack.model import ReadEmbeddingCost
from rememberstack.model import record_embedding_usage
from rememberstack.model import SpendLeaseRefused
from rememberstack.model import SpendLeaseUnavailable
from rememberstack.model import track_read_embedding_cost
from rememberstack.profiles.selfhost import resolve_selfhost_spend_lease
from rememberstack.profiles.selfhost import SelfHostSettings
from rememberstack.surfaces.http_api import _spend_gated_route
from rememberstack.surfaces.http_api import build_api
from rememberstack.surfaces.query_engine import QueryEngine
from rememberstack.surfaces.query_sandbox.result import QueryResult
from rememberstack.surfaces.query_sandbox.result import ResultLimits

_DEPLOYMENT = UUID("54000000-0000-0000-0000-00000000000a")
_SECRET = "umc_dp_test-secret-not-for-production"
_METER_TOKEN = "umc_mi_read-fixture"
_METER_HEADER = "X-Remember-Meter-Authorization"


class _CountingIngest:
    """Record ingest calls."""

    def __init__(self) -> None:
        self.calls = 0

    def ingest(
        self, *, deployment_id: UUID, upload: object, ingested_by: object | None = None
    ) -> IngestedVersion:
        """Count one ingest, attributed or not."""
        _ = ingested_by
        self.calls += 1
        return IngestedVersion(
            deployment_id=deployment_id,
            doc_id=uuid4(),
            version_id=uuid4(),
            content_hash="a" * 64,
            created=True,
            mime="text/markdown",
            title=None,
            versioning_mode="snapshot",
        )

    def ingest_observed(self, **kwargs: object) -> IngestedVersion:
        """Count one observed ingest."""
        return self.ingest(
            deployment_id=kwargs["deployment_id"],  # type: ignore[arg-type]
            upload=kwargs["upload"],
        )


class _FakeLease:
    """In-process lease double."""

    def __init__(self) -> None:
        self.reserves: list[dict[str, object]] = []
        self.commits: list[UUID] = []
        self.read_costs: list[ReadEmbeddingCost | None] = []
        self.releases: list[UUID] = []
        self.reserve_error: Exception | None = None
        self.commit_error: Exception | None = None
        self._id = uuid4()

    def reserve(self, **kwargs: object) -> UUID:
        """Record metadata; raise if configured."""
        self.reserves.append(kwargs)
        if self.reserve_error is not None:
            raise self.reserve_error
        return self._id

    def commit(
        self,
        *,
        authorization: str,
        reservation_id: UUID,
        read_cost: ReadEmbeddingCost | None,
    ) -> None:
        """Record a commit and the read cost it reported."""
        if self.commit_error is not None:
            raise self.commit_error
        self.commits.append(reservation_id)
        self.read_costs.append(read_cost)

    def release(self, *, authorization: str, reservation_id: UUID) -> None:
        """Record a release."""
        self.releases.append(reservation_id)


class _NullSearch:
    """Unused P1 stub."""

    def search_claims(self, **_: object) -> tuple[str, ...]:
        return ()

    def search_claims_lexical(self, **_: object) -> tuple[str, ...]:
        return ()

    def search_chunks(self, **_: object) -> tuple[str, ...]:
        return ()

    def search_chunks_lexical(self, **_: object) -> tuple[str, ...]:
        return ()

    def chunk_texts(self, **_: object) -> dict[str, object]:
        return {}

    def search_facts(self, **_: object) -> tuple[str, ...]:
        return ()


def test_managed_billing_without_lease_url_refuses_to_start() -> None:
    """A billed deployment must not boot unpaid writes."""
    settings = SelfHostSettings(
        deployment_id=_DEPLOYMENT,
        meter_ingest_url="https://control.example.com/meter",
        meter_ingest_token=SecretStr("umc_mi_test-token"),
        meter_identity_key=SecretStr("umc_mik_" + "k" * 40),
        meter_org_id=uuid4(),
        meter_project_id=uuid4(),
    )
    with pytest.raises(RuntimeError, match="SPEND_LEASE_URL is missing"):
        resolve_selfhost_spend_lease(settings=settings)


def test_required_auth_without_billing_needs_no_lease() -> None:
    """A self-hoster behind a bearer token is not billed by anyone."""
    settings = SelfHostSettings(
        deployment_id=_DEPLOYMENT,
        require_api_auth=True,
        api_bearer_token=SecretStr(_SECRET),
    )
    assert resolve_selfhost_spend_lease(settings=settings) is None


def test_empty_spend_lease_url_is_unset() -> None:
    """Compose interpolates empty SPEND_LEASE_URL as omitted."""
    settings = SelfHostSettings.model_validate(
        {"deployment_id": str(_DEPLOYMENT), "spend_lease_url": ""}
    )
    assert settings.spend_lease_url is None
    assert resolve_selfhost_spend_lease(settings=settings) is None


def test_open_quickstart_omits_lease() -> None:
    """OSS quickstart without REQUIRE stays unpaid-open."""
    settings = SelfHostSettings(deployment_id=_DEPLOYMENT)
    assert resolve_selfhost_spend_lease(settings=settings) is None


def test_malformed_lease_url_refuses_to_start() -> None:
    """A relative path is not a lease endpoint."""
    settings = SelfHostSettings(deployment_id=_DEPLOYMENT, spend_lease_url="not-a-url")
    with pytest.raises(RuntimeError, match="absolute http"):
        resolve_selfhost_spend_lease(settings=settings)


class _FakeOpenQuery:
    """Double for OpenQueryFacade."""

    def __init__(self, deployment_id: UUID = _DEPLOYMENT) -> None:
        self.deployment_id = deployment_id
        self.sql_calls = 0

    def query_sql(self, **kwargs: object) -> QueryResult:
        self.sql_calls += 1
        now = datetime.now(tz=UTC)
        return QueryResult(
            request_id=uuid4(),
            deployment_id=_DEPLOYMENT,
            surface_manifest_hash="0" * 64,
            query_hash="1" * 64,
            limits=ResultLimits(
                row_cap=100,
                byte_cap=1_000_000,
                statement_timeout_ms=5000,
                analytical_tier=False,
            ),
            execution_started_at=now,
            elapsed_ms=1.0,
            termination_reason="completed",
        )

    def explain_sql(self, **kwargs: object) -> QueryResult:
        return self.query_sql(**kwargs)

    def describe_query_space(self, **kwargs: object) -> object:
        from rememberstack.surfaces.query_sandbox.discovery import describe_query_space

        return describe_query_space()

    def search_query_space(self, **kwargs: object) -> list[object]:
        return []

    def list_saved_queries(self, **kwargs: object) -> list[object]:
        return []

    def describe_saved_query(self, **kwargs: object) -> dict[str, object]:
        return {}

    def run_saved_query(self, **kwargs: object) -> QueryResult:
        return self.query_sql(**kwargs)


def _guarded_app(
    *,
    lease: _FakeLease | ControlPlaneSpendLease,
    ingest: _CountingIngest,
    open_query: object | None = None,
) -> TestClient:
    from sqlalchemy import create_engine

    auth = HashedBearerAuth(
        issued_deployment_id=_DEPLOYMENT, digest=digest_bearer_secret(secret=_SECRET)
    )
    app = build_api(
        engine=QueryEngine(
            engine=create_engine("sqlite://"),
            search_index=_NullSearch(),  # type: ignore[arg-type]
            model_provider=FakeModelProvider(generate_payloads={}),
            embedding_model="toy",
        ),
        deployment_id=_DEPLOYMENT,
        auth=auth,
        spend_lease=lease,
        ingest=ingest,
        open_query=open_query,  # type: ignore[arg-type]
    )

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/operations")
    def list_operations() -> list[object]:
        return []

    return TestClient(app)


def test_lease_403_blocks_ingest() -> None:
    """CP refuse means no engine work."""
    lease = _FakeLease()
    lease.reserve_error = SpendLeaseRefused(
        status_code=403, detail="dispatch_refused:x"
    )
    ingest = _CountingIngest()
    client = _guarded_app(lease=lease, ingest=ingest)
    response = client.post(
        "/ingest",
        params={"filename": "n.txt", "mime": "text/plain"},
        content=b"hello",
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 403
    assert ingest.calls == 0
    assert lease.commits == []


def test_lease_200_ingests_and_commits() -> None:
    """A hold plus 2xx work commits the reservation."""
    lease = _FakeLease()
    ingest = _CountingIngest()
    client = _guarded_app(lease=lease, ingest=ingest)
    response = client.post(
        "/ingest",
        params={"filename": "n.txt", "mime": "text/plain"},
        content=b"hello",
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200
    assert ingest.calls == 1
    assert lease.commits == [lease._id]
    assert lease.releases == []
    reserved = lease.reserves[0]
    assert reserved["path_id"] == "ingest"
    assert "content" not in reserved
    assert "filename" not in reserved
    assert "query" not in reserved
    assert "arguments" not in reserved
    assert reserved["mime"] == "text/plain"


def test_lease_timeout_fail_closed(caplog: pytest.LogCaptureFixture) -> None:
    """Timeout never reaches ingest, and the operator sees a coded error."""
    lease = _FakeLease()
    lease.reserve_error = SpendLeaseUnavailable("spend lease timed out")
    ingest = _CountingIngest()
    client = _guarded_app(lease=lease, ingest=ingest)
    response = client.post(
        "/ingest",
        params={"filename": "n.txt", "mime": "text/plain"},
        content=b"hello",
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 503
    assert response.json() == {"detail": "spend_lease_unavailable"}
    assert ingest.calls == 0
    (record,) = caplog.records
    assert record.levelname == "ERROR"
    assert vars(record)["error_code"] == "spend_lease_unavailable"


def test_lease_commit_failure_keeps_the_successful_response(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed commit is visible once after work that already succeeded."""
    lease = _FakeLease()
    lease.commit_error = SpendLeaseUnavailable("commit timed out")
    ingest = _CountingIngest()
    response = _guarded_app(lease=lease, ingest=ingest).post(
        "/ingest",
        params={"filename": "n.txt", "mime": "text/plain"},
        content=b"hello",
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200
    assert ingest.calls == 1
    (record,) = caplog.records
    assert record.levelname == "ERROR"
    assert vars(record)["error_code"] == "spend_lease_commit_failed"
    assert record.exc_info is None


def test_healthz_and_operations_list_skip_lease() -> None:
    """Liveness and GET /operations do not reserve."""
    lease = _FakeLease()
    ingest = _CountingIngest()
    client = _guarded_app(lease=lease, ingest=ingest)
    assert client.get("/healthz").status_code == 200
    listed = client.get("/operations", headers={"Authorization": f"Bearer {_SECRET}"})
    assert listed.status_code == 200
    assert lease.reserves == []


def test_adapter_json_is_metadata_only() -> None:
    """HTTP adapter posts path/size keys, never memory fields."""
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["json"] = httpx.Response(200).json if False else request
        import json

        captured["body"] = json.loads(request.content.decode("utf-8"))
        captured["authorization"] = request.headers["authorization"]
        return httpx.Response(
            200, json={"reservation_id": str(uuid4()), "state": "held"}
        )

    lease = ControlPlaneSpendLease(
        base_url="https://remember.dev/app/api/v1/spend",
        transport=httpx.MockTransport(handler),
    )
    lease.reserve(
        authorization="Bearer secret",
        path_id="search",
        content_length=None,
        mime=None,
        operation_name=None,
    )
    body = captured["body"]
    assert isinstance(body, dict)
    assert body == {"path_id": "search"}
    assert captured["authorization"] == "Bearer secret"


def test_adapter_maps_403() -> None:
    """CP 403 becomes SpendLeaseRefused."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"detail": "dispatch_refused:x"})

    lease = ControlPlaneSpendLease(
        base_url="https://example.test/v1/spend", transport=httpx.MockTransport(handler)
    )
    with pytest.raises(SpendLeaseRefused) as error:
        lease.reserve(authorization="Bearer x", path_id="ingest")
    assert error.value.status_code == 403
    assert error.value.detail == "dispatch_refused:x"


def test_adapter_passes_an_oversize_refusal_through() -> None:
    """CP 413 becomes SpendLeaseRefused, so the caller sees 413, not 503."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(413, json={"detail": "hold_too_large"})

    lease = ControlPlaneSpendLease(
        base_url="https://example.test/v1/spend", transport=httpx.MockTransport(handler)
    )
    with pytest.raises(SpendLeaseRefused) as error:
        lease.reserve(
            authorization="Bearer x", path_id="ingest", content_length=1 << 40
        )
    assert error.value.status_code == 413
    assert error.value.detail == "hold_too_large"


def test_lease_200_open_query_sql_commits() -> None:
    """D109: POST /query/sql reserves under path_id='search' and commits on 200."""
    lease = _FakeLease()
    open_query = _FakeOpenQuery()
    client = _guarded_app(lease=lease, ingest=_CountingIngest(), open_query=open_query)
    response = client.post(
        "/query/sql",
        json={"sql": "SELECT 1 AS n", "parameters": []},
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200
    assert open_query.sql_calls == 1
    assert lease.commits == [lease._id]
    assert lease.releases == []
    reserved = lease.reserves[0]
    assert reserved["path_id"] == "search"


def test_lease_403_blocks_open_query_sql() -> None:
    """D109: Spend refusal on POST /query/sql blocks execution without touching engine."""
    lease = _FakeLease()
    lease.reserve_error = SpendLeaseRefused(
        status_code=403, detail="dispatch_refused:quota"
    )
    open_query = _FakeOpenQuery()
    client = _guarded_app(lease=lease, ingest=_CountingIngest(), open_query=open_query)
    response = client.post(
        "/query/sql",
        json={"sql": "SELECT 1 AS n", "parameters": []},
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 403
    assert open_query.sql_calls == 0
    assert lease.commits == []


def test_lease_non_2xx_releases_open_query_sql() -> None:
    """D109: Non-2xx response on /query/sql releases the spend reservation."""
    lease = _FakeLease()
    open_query = _FakeOpenQuery()
    client = _guarded_app(lease=lease, ingest=_CountingIngest(), open_query=open_query)
    # Malformed body yields 422 Unprocessable Entity
    response = client.post(
        "/query/sql",
        json={"parameters": []},  # missing required 'sql' field
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 422
    assert open_query.sql_calls == 0
    assert lease.commits == []
    assert lease.releases == [lease._id]


def test_lease_200_open_query_space_commits() -> None:
    """D109: GET /query/space reserves under path_id='search' and commits on 200."""
    lease = _FakeLease()
    open_query = _FakeOpenQuery()
    client = _guarded_app(lease=lease, ingest=_CountingIngest(), open_query=open_query)
    response = client.get(
        "/query/space", headers={"Authorization": f"Bearer {_SECRET}"}
    )
    assert response.status_code == 200
    assert lease.commits == [lease._id]
    assert lease.releases == []
    reserved = lease.reserves[0]
    assert reserved["path_id"] == "search"


def test_lease_200_open_query_sql_explain_commits() -> None:
    """D109: POST /query/sql/explain reserves under path_id='search' and commits on 200."""
    lease = _FakeLease()
    open_query = _FakeOpenQuery()
    client = _guarded_app(lease=lease, ingest=_CountingIngest(), open_query=open_query)
    response = client.post(
        "/query/sql/explain",
        json={"sql": "SELECT 1 AS n", "parameters": []},
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200
    assert lease.commits == [lease._id]
    assert lease.releases == []
    reserved = lease.reserves[0]
    assert reserved["path_id"] == "search"


def test_lease_200_open_query_space_search_commits() -> None:
    """D109: GET /query/space/search reserves under path_id='search' and commits on 200."""
    lease = _FakeLease()
    open_query = _FakeOpenQuery()
    client = _guarded_app(lease=lease, ingest=_CountingIngest(), open_query=open_query)
    response = client.get(
        "/query/space/search?query=fact&k=5",
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200
    assert lease.commits == [lease._id]
    assert lease.releases == []
    reserved = lease.reserves[0]
    assert reserved["path_id"] == "search"


def test_lease_200_run_saved_query_commits() -> None:
    """D109: POST /query/saved/{namespace}/{name}/run reserves under path_id='search' and commits on 200."""
    lease = _FakeLease()
    open_query = _FakeOpenQuery()
    client = _guarded_app(lease=lease, ingest=_CountingIngest(), open_query=open_query)
    response = client.post(
        "/query/saved/examples/active_facts/run",
        json={"parameters": []},
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200
    assert lease.commits == [lease._id]
    assert lease.releases == []
    reserved = lease.reserves[0]
    assert reserved["path_id"] == "search"


def test_lease_non_2xx_releases_open_query_sql_explain() -> None:
    """D109: Non-2xx on /query/sql/explain releases the spend reservation."""
    lease = _FakeLease()
    open_query = _FakeOpenQuery()
    client = _guarded_app(lease=lease, ingest=_CountingIngest(), open_query=open_query)
    response = client.post(
        "/query/sql/explain",
        json={"parameters": []},  # missing 'sql'
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 422
    assert lease.commits == []
    assert lease.releases == [lease._id]


# D91 (cloud): a read's commit reports the embedding cost it incurred.


class _CostedProvider(FakeModelProvider):
    """Fake embeddings that report a provider cost, like the OpenRouter adapter."""

    def __init__(self, *, cost_usd: str) -> None:
        super().__init__(generate_payloads={})
        self._cost_usd = Decimal(cost_usd)

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        response = super().embed(request=request)
        usage = response.usage.model_copy(update={"cost_usd": self._cost_usd})
        record_embedding_usage(usage=usage)
        return EmbeddingResponse(vectors=response.vectors, usage=usage)


class _EmptyInventory:
    """Document inventory with nothing in it."""

    def __init__(self) -> None:
        self.calls = 0

    def list_documents(self, **_: object) -> DocumentPage:
        self.calls += 1
        return DocumentPage(documents=(), next_cursor=None)


def _embedding_probe(*, lease: _FakeLease, provider: FakeModelProvider) -> TestClient:
    """A guarded app with a gated operation that embeds ``n`` texts one by one."""
    client = _guarded_app(lease=lease, ingest=_CountingIngest())
    app = client.app
    assert isinstance(app, FastAPI)

    @app.post("/operations/embed_each")
    def embed_each(texts: list[str]) -> dict[str, int]:
        for text in texts:
            provider.embed(request=EmbeddingRequest(model="toy", texts=(text,)))
        return {"embedded": len(texts)}

    return client


def test_read_commit_sums_every_embedding_call() -> None:
    """Three embedding calls in one operation commit their summed cost."""
    lease = _FakeLease()
    client = _embedding_probe(lease=lease, provider=_CostedProvider(cost_usd="0.00002"))
    response = client.post(
        "/operations/embed_each",
        json=["alpha", "beta gamma", "delta"],
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200
    assert lease.reserves[0]["path_id"] == "recipe"
    (cost,) = lease.read_costs
    assert cost is not None
    assert cost.cost_usd == Decimal("0.00006")
    assert cost.tokens == 4


def test_search_commit_reports_query_embedding_cost() -> None:
    """A semantic search reports what its query embedding cost."""
    lease = _FakeLease()
    auth = HashedBearerAuth(
        issued_deployment_id=_DEPLOYMENT, digest=digest_bearer_secret(secret=_SECRET)
    )
    app = build_api(
        engine=QueryEngine(
            engine=create_engine("sqlite://"),
            search_index=_NullSearch(),  # type: ignore[arg-type]
            model_provider=_CostedProvider(cost_usd="0.0000013"),
            embedding_model="toy",
        ),
        deployment_id=_DEPLOYMENT,
        auth=auth,
        spend_lease=lease,
    )
    response = TestClient(app).get(
        "/search/chunks",
        params={"query": "who owns billing"},
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200, response.text
    (cost,) = lease.read_costs
    assert cost is not None
    assert cost.cost_usd == Decimal("0.0000013")


def test_concurrent_reads_do_not_mix_costs() -> None:
    """Two overlapping requests each commit only their own embedding cost."""
    lease = _FakeLease()
    provider = _CostedProvider(cost_usd="0.001")
    client = _guarded_app(lease=lease, ingest=_CountingIngest())
    app = client.app
    assert isinstance(app, FastAPI)
    barrier = threading.Barrier(2, timeout=10)

    @app.post("/operations/interleaved")
    def interleaved(count: int) -> dict[str, int]:
        # Both requests are inside their handlers before either finishes.
        provider.embed(request=EmbeddingRequest(model="toy", texts=("a",)))
        barrier.wait()
        for _ in range(count - 1):
            provider.embed(request=EmbeddingRequest(model="toy", texts=("a",)))
        barrier.wait()
        return {"count": count}

    async def both() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://engine"
        ) as http:
            headers = {"Authorization": f"Bearer {_SECRET}"}
            responses = await asyncio.gather(
                http.post("/operations/interleaved?count=1", headers=headers),
                http.post("/operations/interleaved?count=3", headers=headers),
            )
        assert [r.status_code for r in responses] == [200, 200]

    asyncio.run(both())
    assert len(lease.read_costs) == 2
    costs = {cost.cost_usd for cost in lease.read_costs if cost is not None}
    assert costs == {Decimal("0.001"), Decimal("0.003")}


def test_sql_read_commits_zero_cost() -> None:
    """A SQL read makes no embedding call and reports 0."""
    lease = _FakeLease()
    client = _guarded_app(
        lease=lease, ingest=_CountingIngest(), open_query=_FakeOpenQuery()
    )
    response = client.post(
        "/query/sql",
        json={"sql": "SELECT 1 AS n", "parameters": []},
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200
    (cost,) = lease.read_costs
    assert cost is not None
    assert (cost.cost_usd, cost.tokens) == (Decimal(0), 0)


def test_ingest_commit_reports_no_read_cost() -> None:
    """Ingest is charged elsewhere; its commit carries no read fields."""
    lease = _FakeLease()
    client = _guarded_app(lease=lease, ingest=_CountingIngest())
    response = client.post(
        "/ingest",
        params={"filename": "n.txt", "mime": "text/plain"},
        content=b"hello",
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200
    assert lease.read_costs == [None]


def test_failed_read_releases_without_commit() -> None:
    """A read that fails releases its hold; no cost is committed."""
    lease = _FakeLease()
    client = _embedding_probe(lease=lease, provider=_CostedProvider(cost_usd="0.01"))
    response = client.post(
        "/operations/embed_each",
        json="not a list",
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 422
    assert lease.commits == []
    assert lease.releases == [lease._id]


def _documents_app(
    *, lease: _FakeLease | ControlPlaneSpendLease, inventory: _EmptyInventory
) -> TestClient:
    auth = HashedBearerAuth(
        issued_deployment_id=_DEPLOYMENT, digest=digest_bearer_secret(secret=_SECRET)
    )
    return TestClient(
        build_api(
            engine=QueryEngine(
                engine=create_engine("sqlite://"),
                search_index=_NullSearch(),  # type: ignore[arg-type]
                model_provider=FakeModelProvider(generate_payloads={}),
                embedding_model="toy",
            ),
            deployment_id=_DEPLOYMENT,
            auth=auth,
            spend_lease=lease,
            documents=inventory,  # type: ignore[arg-type]
        )
    )


def test_document_list_is_a_zero_cost_read() -> None:
    """GET /documents takes a search lease and commits 0."""
    lease = _FakeLease()
    inventory = _EmptyInventory()
    response = _documents_app(lease=lease, inventory=inventory).get(
        "/documents", headers={"Authorization": f"Bearer {_SECRET}"}
    )
    assert response.status_code == 200
    assert lease.reserves[0]["path_id"] == "search"
    (cost,) = lease.read_costs
    assert cost is not None
    assert cost.cost_usd == Decimal(0)


def test_parked_deployment_refuses_the_document_list() -> None:
    """A parked project gets the CP refusal, not its document list."""
    lease = _FakeLease()
    lease.reserve_error = SpendLeaseRefused(
        status_code=423, detail="dispatch_parked:INSUFFICIENT_BALANCE"
    )
    inventory = _EmptyInventory()
    response = _documents_app(lease=lease, inventory=inventory).get(
        "/documents", headers={"Authorization": f"Bearer {_SECRET}"}
    )
    assert response.status_code == 423
    assert inventory.calls == 0


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("GET", "/documents", ("search", None)),
        ("GET", "/resolve", ("search", None)),
        ("GET", "/lookup/relations", ("search", None)),
        ("GET", "/lookup/observations", ("search", None)),
        ("GET", f"/hydrate/relation/{_DEPLOYMENT}", ("search", None)),
        ("GET", f"/transcript/relation/{_DEPLOYMENT}", ("search", None)),
        ("POST", "/graph/neighborhood", ("search", None)),
        ("POST", "/graph/path", ("search", None)),
        ("POST", "/graph/citation-path", ("search", None)),
        ("GET", "/query/saved", ("search", None)),
        ("GET", "/query/saved/examples/active_facts", ("search", None)),
        ("POST", "/query/saved/examples/active_facts/run", ("search", None)),
        ("GET", "/chunks/abc/adjacent", ("search", None)),
        ("POST", "/operations/claims_about", ("recipe", "claims_about")),
        ("POST", "/ingest", ("ingest", None)),
        ("POST", "/readiness", None),
        ("GET", "/deployment", None),
        ("GET", "/healthz", None),
        ("GET", "/operations", None),
        ("POST", f"/documents/{_DEPLOYMENT}/archive", None),
        ("POST", f"/documents/{_DEPLOYMENT}/unarchive", None),
        ("DELETE", f"/documents/{_DEPLOYMENT}/effective-periods", None),
        (
            "PUT",
            f"/documents/{_DEPLOYMENT}/versions/{_DEPLOYMENT}/effective-periods",
            None,
        ),
        ("PUT", f"/documents/{_DEPLOYMENT}/versions/{_DEPLOYMENT}/references", None),
        ("GET", "/connectors", None),
        ("GET", "/query/saved//x", None),
        # A section key is a path parameter: empty segments still route.
        ("GET", "/documents/x/sections/a//b/history", ("search", None)),
        ("GET", "/documents/x/sections//history", ("search", None)),
        ("GET", "/documents/x/sections/a//history/", ("search", None)),
    ],
)
def test_memory_reads_are_spend_gated(
    method: str, path: str, expected: tuple[str, str | None] | None
) -> None:
    """Every memory read takes a lease; service status and management do not."""
    assert _spend_gated_route(method=method, path=path) == expected


def test_adapter_commit_sends_read_cost_as_plain_decimal() -> None:
    """The commit body carries the cost as a non-exponent string and the tokens."""
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={})

    lease = ControlPlaneSpendLease(
        base_url="https://example.test/v1/spend", transport=httpx.MockTransport(handler)
    )
    reservation = uuid4()
    read = ReadEmbeddingCost()
    read.add(
        usage=ProviderCallUsage(
            model_name="m",
            tokens_in=7,
            tokens_out=0,
            cost_usd=Decimal("1E-7"),
            latency_ms=1,
        )
    )
    lease.commit(authorization="Bearer x", reservation_id=reservation, read_cost=read)
    lease.commit(authorization="Bearer x", reservation_id=reservation, read_cost=None)
    assert bodies == [
        {
            "reservation_id": str(reservation),
            "embedding_cost_usd": "0.0000001",
            "embedding_tokens": 7,
        },
        {"reservation_id": str(reservation)},
    ]


def test_legacy_embedding_operand_keeps_its_original_decimal_range() -> None:
    lease, requests, _ = _read_wire(meter_token=None)
    read = ReadEmbeddingCost()
    read.add(
        usage=ProviderCallUsage(
            model_name="embed",
            tokens_in=1,
            tokens_out=0,
            cost_usd=Decimal("1e-63"),
            latency_ms=1,
        )
    )
    lease.commit(
        authorization=f"Bearer {_SECRET}", reservation_id=uuid4(), read_cost=read
    )
    _assert_read_wire(
        requests[0], embedding="0." + "0" * 62 + "1", tokens=1, aggregate=None
    )


def test_read_commit_refuses_embedding_tokens_above_receiver_limit() -> None:
    lease, requests, _ = _read_wire()
    read = ReadEmbeddingCost()
    read.add(
        usage=ProviderCallUsage(
            model_name="embed",
            tokens_in=100_000_001,
            tokens_out=0,
            cost_usd=Decimal("0.001"),
            latency_ms=1,
        )
    )
    with pytest.raises(SpendLeaseUnavailable, match="invalid read embedding tokens"):
        lease.commit(
            authorization=f"Bearer {_SECRET}", reservation_id=uuid4(), read_cost=read
        )
    assert requests == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("-0e-200", "0"),
        ("1000.000", "1000"),
        ("1e-62", "0." + "0" * 61 + "1"),
        ("1e-63", None),
        ("1000.00001", None),
        ("-0.01", None),
        ("NaN", None),
        ("Infinity", None),
    ],
)
def test_aggregate_cost_is_bounded_plain_exact_decimal(
    raw: str, expected: str | None
) -> None:
    read = ReadEmbeddingCost()
    read.issue_provider_call().record(cost_usd=Decimal(raw))
    assert read.provider_cost_usd == expected


def test_exact_read_sum_is_independent_of_attempt_order() -> None:
    amounts = (Decimal("1"), Decimal("1e-128"), Decimal("0." + "9" * 128))
    for order in (amounts, tuple(reversed(amounts))):
        read = ReadEmbeddingCost()
        for amount in order:
            read.issue_provider_call().record(cost_usd=amount)
        assert read.provider_cost_usd == "2"


def test_read_meter_credential_requires_tls_and_valid_header_value() -> None:
    with pytest.raises(ValueError, match="requires an HTTPS spend lease URL"):
        ControlPlaneSpendLease(
            base_url="http://control.test/spend",
            read_meter_token=SecretStr(_METER_TOKEN),
        )
    with pytest.raises(ValueError, match="invalid read meter credential format"):
        ControlPlaneSpendLease(
            base_url="https://control.test/spend",
            read_meter_token=SecretStr("umc_mi_invalid\nvalue"),
        )


class _Answer(BaseModel):
    answer: str


def _read_wire(
    *, meter_token: str | None = _METER_TOKEN, lose_first_ack: bool = False
) -> tuple[ControlPlaneSpendLease, list[httpx.Request], dict[str, bytes]]:
    """Lease transport with reservation replay semantics and no provider charges."""
    requests: list[httpx.Request] = []
    committed: dict[str, bytes] = {}

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/reserve"):
            return httpx.Response(200, json={"reservation_id": str(uuid4())})
        if request.url.path.endswith("/commit"):
            reservation = json.loads(request.content)["reservation_id"]
            if reservation not in committed:
                committed[reservation] = request.content
                if lose_first_ack:
                    raise httpx.RemoteProtocolError("fixture lost the commit response")
            elif committed[reservation] != request.content:
                return httpx.Response(409)
        return httpx.Response(200, json={})

    return (
        ControlPlaneSpendLease(
            base_url=f"https://control.test/v1/deployments/{_DEPLOYMENT}/spend",
            read_meter_token=SecretStr(meter_token)
            if meter_token is not None
            else None,
            transport=httpx.MockTransport(handle),
        ),
        requests,
        committed,
    )


def _provider_response(
    *, path: str, cost: str, model: str, dimensions: int = 2
) -> httpx.Response:
    usage: dict[str, object] = {"prompt_tokens": 7, "cost": "fixture_cost"}
    body: dict[str, object] = {"model": model, "usage": usage}
    if path == "/embeddings":
        body["data"] = [{"index": 0, "embedding": [0.1] * dimensions}]
    else:
        usage["completion_tokens"] = 2
        body["choices"] = [{"message": {"content": '{"answer":"ok"}'}}]
        body["id"] = f"gen-{model}"
    return httpx.Response(200, content=json.dumps(body).replace('"fixture_cost"', cost))


def _read_openrouter(
    handler: Callable[[httpx.Request], httpx.Response],
) -> OpenRouterModelProvider:
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="fixture"))
    provider._client.close()
    provider._client = httpx.Client(
        base_url="https://provider.test", transport=httpx.MockTransport(handler)
    )
    return provider


def _assert_read_wire(
    request: httpx.Request, *, embedding: str, tokens: int, aggregate: str | None
) -> None:
    body = json.loads(request.content)
    UUID(body.pop("reservation_id"))
    expected: dict[str, str | int] = {
        "embedding_cost_usd": embedding,
        "embedding_tokens": tokens,
    }
    if aggregate is not None:
        expected["provider_cost_usd"] = aggregate
    assert body == expected
    assert request.headers["Authorization"] == f"Bearer {_SECRET}"
    assert request.headers.get(_METER_HEADER) == (
        f"Bearer {_METER_TOKEN}" if aggregate is not None else None
    )


def test_document_list_read_wire_emits_zero_only_when_enabled() -> None:
    for token, expected in ((None, None), (_METER_TOKEN, "0")):
        lease, requests, _ = _read_wire(meter_token=token)
        response = _documents_app(lease=lease, inventory=_EmptyInventory()).get(
            "/documents",
            headers={
                "Authorization": f"Bearer {_SECRET}",
                _METER_HEADER: "Bearer client-supplied",
            },
        )
        assert response.status_code == 200
        reserve, commit = requests
        assert _METER_HEADER not in reserve.headers
        assert json.loads(reserve.content) == {"path_id": "search"}
        _assert_read_wire(commit, embedding="0", tokens=0, aggregate=expected)


def test_selfhost_read_cost_gate_requires_the_existing_meter_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REMEMBERSTACK_SELFHOST_READ_PROVIDER_COST_ENABLED", "true")
    with pytest.raises(ValidationError, match="requires the spend lease URL"):
        SelfHostSettings(deployment_id=_DEPLOYMENT)

    settings = SelfHostSettings(
        deployment_id=_DEPLOYMENT,
        spend_lease_url=f"https://control.test/v1/deployments/{_DEPLOYMENT}/spend",
        meter_ingest_url="https://meter.test/v1/meter",
        meter_ingest_token=SecretStr(_METER_TOKEN),
        meter_identity_key=SecretStr("umc_mik_" + "k" * 40),
        meter_org_id=uuid4(),
        meter_project_id=uuid4(),
    )
    lease = resolve_selfhost_spend_lease(settings=settings)
    assert lease is not None
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    lease._client.close()
    lease._client = httpx.Client(transport=httpx.MockTransport(handle))
    lease.commit(
        authorization=f"Bearer {_SECRET}",
        reservation_id=uuid4(),
        read_cost=ReadEmbeddingCost(),
    )
    _assert_read_wire(sent[0], embedding="0", tokens=0, aggregate="0")


def test_embedding_only_wire_preserves_raw_decimal_and_replays_lost_commit() -> None:
    cost = "0.000123456789012345678901234567891"
    provider = _read_openrouter(
        lambda req: _provider_response(
            path=req.url.path,
            cost=cost,
            model="embed",
            dimensions=json.loads(req.content)["dimensions"],
        )
    )
    lease, requests, committed = _read_wire(lose_first_ack=True)
    app = build_api(
        engine=QueryEngine(
            engine=create_engine("sqlite://"),
            search_index=_NullSearch(),  # type: ignore[arg-type]
            model_provider=provider,
            embedding_model="embed",
        ),
        deployment_id=_DEPLOYMENT,
        auth=HashedBearerAuth(
            issued_deployment_id=_DEPLOYMENT,
            digest=digest_bearer_secret(secret=_SECRET),
        ),
        spend_lease=lease,
    )
    response = TestClient(app).get(
        "/search/chunks",
        params={"query": "private text"},
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200
    reserve, first, second = requests
    assert reserve.url.path.endswith("/reserve")
    assert first.url.path.endswith("/commit")
    _assert_read_wire(first, embedding=cost, tokens=7, aggregate=cost)
    assert (second.content, second.headers) == (first.content, first.headers)
    assert len(committed) == 1


@pytest.mark.parametrize("meter_token", [None, _METER_TOKEN])
@pytest.mark.parametrize(
    "field", ["coordinate", "overwritten_index", "overwritten_data"]
)
@pytest.mark.parametrize(
    "number",
    ["9" * 5000, "1e999999999999999999999999", "-1e999999999999999999999999", "NaN"],
    ids=["oversized-integer", "overflow", "negative-overflow", "not-a-number"],
)
def test_search_releases_an_embedding_with_an_unreadable_vector_number(
    meter_token: str | None, field: str, number: str
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        body = _provider_response(
            path=request.url.path,
            cost="0.001",
            model="embed",
            dimensions=json.loads(request.content)["dimensions"],
        ).text
        replacements = {
            "coordinate": ("0.1", number),
            "overwritten_index": ('"index": 0', f'"index": {number}, "index": 0'),
            "overwritten_data": ('"data": [', f'"data": {number}, "data": ['),
        }
        source, replacement = replacements[field]
        return httpx.Response(200, content=body.replace(source, replacement, 1))

    lease, requests, _ = _read_wire(meter_token=meter_token)
    app = build_api(
        engine=QueryEngine(
            engine=create_engine("sqlite://"),
            search_index=_NullSearch(),  # type: ignore[arg-type]
            model_provider=_read_openrouter(handle),
            embedding_model="embed",
        ),
        deployment_id=_DEPLOYMENT,
        auth=HashedBearerAuth(
            issued_deployment_id=_DEPLOYMENT,
            digest=digest_bearer_secret(secret=_SECRET),
        ),
        spend_lease=lease,
    )
    response = TestClient(app).get(
        "/search/chunks",
        params={"query": "fixture"},
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 503
    assert response.json() == {"detail": "model provider unavailable"}
    assert [request.url.path.rsplit("/", 1)[-1] for request in requests] == [
        "reserve",
        "release",
    ]


@pytest.mark.parametrize("meter_token", [None, _METER_TOKEN])
@pytest.mark.parametrize(
    "duplicate_field",
    [
        "ignored",
        "nested_id",
        "id",
        "model",
        "output_tokens",
        "fractional_output_tokens",
        "tiny_output_tokens",
        "cost",
    ],
)
def test_read_commit_applies_duplicate_checks_to_billing_fields(
    meter_token: str | None, duplicate_field: str
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        body = _provider_response(
            path=request.url.path,
            cost="0.001",
            model="embed",
            dimensions=json.loads(request.content)["dimensions"],
        ).text
        if duplicate_field == "cost":
            body = body.replace('"cost": 0.001', '"cost": 0.001, "cost": 0.002')
        elif duplicate_field == "model":
            body = body.replace('"model": "embed"', '"model": "a", "model": "embed"')
        elif duplicate_field == "output_tokens":
            body = body.replace(
                '"prompt_tokens": 7',
                '"prompt_tokens": 7, "completion_tokens": 1, "completion_tokens": 2',
            )
        elif duplicate_field == "fractional_output_tokens":
            body = body.replace(
                '"prompt_tokens": 7',
                '"prompt_tokens": 7, "completion_tokens": 2, "completion_tokens": 1.00000000000000001',
            )
        elif duplicate_field == "tiny_output_tokens":
            body = body.replace(
                '"prompt_tokens": 7',
                '"prompt_tokens": 7, "completion_tokens": 1e-1000000000',
            )
        else:
            fragment = {
                "ignored": '"ignored": 1, "ignored": 2',
                "nested_id": '"ignored": {"id": "a", "id": "b"}',
                "id": '"id": "a", "id": "b"',
            }[duplicate_field]
            body = body[:-1] + f", {fragment}" + "}"
        return httpx.Response(200, content=body)

    lease, requests, _ = _read_wire(meter_token=meter_token)
    app = build_api(
        engine=QueryEngine(
            engine=create_engine("sqlite://"),
            search_index=_NullSearch(),  # type: ignore[arg-type]
            model_provider=_read_openrouter(respond),
            embedding_model="embed",
        ),
        deployment_id=_DEPLOYMENT,
        auth=HashedBearerAuth(
            issued_deployment_id=_DEPLOYMENT,
            digest=digest_bearer_secret(secret=_SECRET),
        ),
        spend_lease=lease,
    )
    response = TestClient(app).get(
        "/search/chunks",
        params={"query": "fixture"},
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200
    assert requests[0].url.path.endswith("/reserve")
    if duplicate_field == "cost":
        assert len(requests) == 1
    else:
        _, commit = requests
        _assert_read_wire(
            commit,
            embedding="0.001",
            tokens=7,
            aggregate=(
                "0.001"
                if meter_token and duplicate_field in ("ignored", "nested_id")
                else None
            ),
        )


def test_read_commit_replays_after_the_middleware_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reservation = uuid4()
    requested: list[httpx.Request] = []
    allow_timeout = threading.Event()
    replayed = threading.Event()
    monkeypatch.setattr("rememberstack.surfaces.http_api._SPEND_CALL_TIMEOUT_S", 0.25)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/reserve"):
            return httpx.Response(200, json={"reservation_id": str(reservation)})
        requested.append(request)
        if len(requested) == 1:
            assert allow_timeout.wait(timeout=5)
            raise httpx.ReadTimeout("fixture lost acknowledgement", request=request)
        replayed.set()
        return httpx.Response(200, json={})

    lease = ControlPlaneSpendLease(
        base_url="https://control.test/spend",
        read_meter_token=SecretStr(_METER_TOKEN),
        transport=httpx.MockTransport(handle),
    )
    client = _documents_app(lease=lease, inventory=_EmptyInventory())
    try:
        response = client.get(
            "/documents", headers={"Authorization": f"Bearer {_SECRET}"}
        )
    finally:
        allow_timeout.set()
    assert response.status_code == 200
    assert replayed.wait(timeout=5)
    first, replay = requested
    assert first.extensions["timeout"]["read"] == 2.5
    assert replay.extensions["timeout"]["read"] == 2.5
    assert (first.headers, first.content) == (replay.headers, replay.content)


def test_multi_model_reads_keep_exact_and_separate_request_totals() -> None:
    lease, _, committed = _read_wire()
    barrier = threading.Barrier(2, timeout=10)

    def handle(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        return _provider_response(
            path=request.url.path,
            cost={
                "embed": "0.000000000000000000000000000003",
                "first": "0.010000000000000000000000000001",
                "second": "0.020000000000000000000000000005",
            }[model],
            model=model,
        )

    provider = _read_openrouter(handle)
    app = _guarded_app(lease=lease, ingest=_CountingIngest()).app
    assert isinstance(app, FastAPI)

    @app.post("/operations/model_read")
    def model_read(model: str) -> dict[str, str]:
        provider.embed(request=EmbeddingRequest(model="embed", texts=("private",)))
        barrier.wait()
        answer = provider.generate(
            request=ModelRequest(model=model, prompt="private"), response_type=_Answer
        )
        return {"answer": answer.output.answer}

    async def both() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://engine"
        ) as client:
            responses = await asyncio.gather(
                *(
                    client.post(
                        "/operations/model_read",
                        params={"model": model},
                        headers={"Authorization": f"Bearer {_SECRET}"},
                    )
                    for model in ("first", "second")
                )
            )
        assert [response.status_code for response in responses] == [200, 200]

    asyncio.run(both())
    costs = sorted(json.loads(body)["provider_cost_usd"] for body in committed.values())
    assert costs == [
        "0.010000000000000000000000000004",
        "0.020000000000000000000000000008",
    ]


@pytest.mark.parametrize(
    ("metadata", "unbilled"),
    [
        ('{"error_type":"provider_unavailable"}', True),
        ("{}", False),
        ('{"error_type":"ambiguous","error_type":"provider_unavailable"}', False),
        ('{"ignored":{"code":1,"code":2},"error_type":"provider_unavailable"}', True),
    ],
)
def test_retry_requires_resolved_evidence_for_every_attempt(
    metadata: str,
    unbilled: bool,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("rememberstack.adapters.openrouter.time.sleep", lambda _: None)
    attempts = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                503, content='{"error":{"code":503,"metadata":' + metadata + "}}"
            )
        return _provider_response(path=request.url.path, cost="0.001", model="embed")

    lease, requests, _ = _read_wire()
    provider = _read_openrouter(handle)
    app = _guarded_app(lease=lease, ingest=_CountingIngest()).app
    assert isinstance(app, FastAPI)

    @app.post("/operations/retried_read")
    def retried_read() -> dict[str, bool]:
        provider.embed(request=EmbeddingRequest(model="embed", texts=("private",)))
        return {"ok": True}

    response = TestClient(app).post(
        "/operations/retried_read", headers={"Authorization": f"Bearer {_SECRET}"}
    )
    assert response.status_code == 200
    assert attempts == 2
    _assert_read_wire(
        requests[-1],
        embedding="0.001",
        tokens=7,
        aggregate="0.001" if unbilled else None,
    )
    codes = {getattr(record, "error_code", None) for record in caplog.records}
    assert ("read_provider_cost_unavailable" in codes) is not unbilled
    assert _METER_TOKEN not in caplog.text


def test_failed_read_and_successful_ingest_send_no_cost_or_meter_bearer() -> None:
    lease, requests, committed = _read_wire()
    client = _guarded_app(lease=lease, ingest=_CountingIngest())
    provider = _read_openrouter(
        lambda req: httpx.Response(
            200, json={"model": "embed", "usage": {"prompt_tokens": 1, "cost": "0.001"}}
        )
    )
    app = client.app
    assert isinstance(app, FastAPI)

    @app.post("/operations/failed_read")
    def failed_read() -> dict[str, bool]:
        provider.embed(request=EmbeddingRequest(model="embed", texts=("private",)))
        return {"ok": True}

    headers = {"Authorization": f"Bearer {_SECRET}"}
    assert (
        client.post("/operations/failed_read", headers=headers, json={}).status_code
        == 503
    )
    assert (
        client.post(
            "/ingest?filename=n.txt&mime=text/plain",
            headers=headers,
            content=b"private",
        ).status_code
        == 200
    )
    assert [request.url.path.rsplit("/", 1)[-1] for request in requests] == [
        "reserve",
        "release",
        "reserve",
        "commit",
    ]
    assert all(_METER_HEADER not in request.headers for request in requests)
    assert all(
        set(json.loads(request.content)) == {"reservation_id"}
        for request in (requests[1], requests[3])
    )
    assert len(committed) == 1


def test_read_totals_include_a_billed_attempt_with_unusable_output() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        if model == "first":
            return httpx.Response(
                200,
                json={"model": model, "usage": {"prompt_tokens": 2, "cost": "0.01"}},
            )
        return _provider_response(path=request.url.path, cost="0.02", model=model)

    lease, requests, _ = _read_wire()
    provider = _read_openrouter(handle)
    app = _guarded_app(lease=lease, ingest=_CountingIngest()).app
    assert isinstance(app, FastAPI)

    @app.post("/operations/recovered_read")
    def recovered_read() -> dict[str, bool]:
        try:
            provider.embed(request=EmbeddingRequest(model="first", texts=("private",)))
        except OpenRouterInvalidResponseError:
            provider.embed(request=EmbeddingRequest(model="backup", texts=("private",)))
        return {"ok": True}

    response = TestClient(app).post(
        "/operations/recovered_read", headers={"Authorization": f"Bearer {_SECRET}"}
    )
    assert response.status_code == 200
    _assert_read_wire(requests[-1], embedding="0.03", tokens=9, aggregate="0.03")


@pytest.mark.parametrize("status", [402, 503])
@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize(
    "usage_location",
    [
        "inline",
        "wrapped",
        "conflicting",
        "nested_duplicate",
        "nested_duplicate_inline",
        "encoded_metadata",
        "encoded_metadata_inline",
        "array_metadata",
        "array_metadata_inline",
        "root_metadata",
        "root_metadata_inline",
        "root_total_cost",
        "root_total_cost_inline",
        "usage_total_cost_inline",
    ],
)
def test_billed_embedding_error_with_large_unused_integer_is_never_retried(
    status: int, fallback: bool, usage_location: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("rememberstack.adapters.openrouter.time.sleep", lambda _: None)
    models: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        models.append(model)
        if len(models) == 1:
            usage = {"prompt_tokens": 5, "cost": "0.001"}
            metadata: dict[str, object] = {
                "reason": "in_flight_budget_exhausted",
                "error_type": "provider_unavailable",
            }
            envelope: dict[str, object] = {
                "model": model,
                "error": {"code": status, "metadata": metadata},
            }
            if usage_location != "inline":
                metadata["raw"] = {"error": {"usage": usage}}
            if usage_location.startswith("nested_duplicate"):
                metadata["raw"] = (
                    '{"error":{"metadata":{"usage":{"cost":"0.001"}},"metadata":{}}}'
                )
            if usage_location.startswith("encoded_metadata"):
                metadata["raw"] = {"error": {"metadata": json.dumps({"usage": usage})}}
            if usage_location.startswith("array_metadata"):
                metadata["raw"] = {"error": {"metadata": [{"usage": usage}]}}
            if usage_location.startswith("root_metadata"):
                metadata.pop("raw")
                envelope["metadata"] = {"raw": {"usage": usage}}
            if usage_location.startswith("root_total_cost"):
                metadata.pop("raw")
                envelope["total_cost"] = "0.001"
            if usage_location == "inline":
                envelope["usage"] = usage
            if usage_location == "conflicting" or usage_location.endswith("_inline"):
                envelope["usage"] = {"prompt_tokens": 5, "cost": "0"}
            if usage_location == "usage_total_cost_inline":
                metadata.pop("raw")
                envelope["usage"] = {
                    "prompt_tokens": 5,
                    "cost": "0",
                    "total_cost": "0.001",
                }
            body = json.dumps(envelope).encode()
            return httpx.Response(
                status, content=body[:-1] + b', "ignored": ' + b"9" * 5000 + b"}"
            )
        return _provider_response(path=request.url.path, cost="0.002", model=model)

    lease, requests, _ = _read_wire()
    provider = _read_openrouter(handle)
    app = _guarded_app(lease=lease, ingest=_CountingIngest()).app
    assert isinstance(app, FastAPI)

    @app.post("/operations/billed_embedding_error")
    def billed_embedding_error() -> dict[str, bool]:
        try:
            provider.embed(request=EmbeddingRequest(model="first", texts=("private",)))
        except OpenRouterProviderError:
            if not fallback:
                raise
            provider.embed(request=EmbeddingRequest(model="backup", texts=("private",)))
        return {"ok": True}

    response = TestClient(app).post(
        "/operations/billed_embedding_error",
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    if fallback:
        assert response.status_code == 200
        assert models == ["first", "backup"]
        _assert_read_wire(
            requests[-1],
            embedding="0.003" if usage_location == "inline" else "0.002",
            tokens=(
                12
                if usage_location in ("inline", "conflicting")
                or usage_location.endswith("_inline")
                else 7
            ),
            aggregate="0.003" if usage_location == "inline" else None,
        )
    else:
        assert response.status_code == 503
        assert models == ["first"]
        assert requests[-1].url.path.endswith("/release")
        assert _METER_HEADER not in requests[-1].headers


@pytest.mark.parametrize("unused", [b"1e" + b"9" * 24, b"9" * 5000])
def test_extreme_unused_json_number_does_not_hide_exact_accounting(
    unused: bytes,
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        response = _provider_response(
            path=request.url.path, cost="0.001", model="embed"
        )
        # The provider's unused field exceeds Decimal's or int's input range.
        extension = b', "ignored": ' + unused + b"}"
        return httpx.Response(200, content=response.content[:-1] + extension)

    lease, requests, _ = _read_wire()
    provider = _read_openrouter(handle)
    app = _guarded_app(lease=lease, ingest=_CountingIngest()).app
    assert isinstance(app, FastAPI)

    @app.post("/operations/read_ignores_extension")
    def read_ignores_extension() -> dict[str, bool]:
        provider.embed(request=EmbeddingRequest(model="embed", texts=("private",)))
        return {"ok": True}

    response = TestClient(app).post(
        "/operations/read_ignores_extension",
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200
    _assert_read_wire(requests[-1], embedding="0.001", tokens=7, aggregate="0.001")


@pytest.mark.parametrize(
    ("unused", "raw_cost", "expected"),
    [
        (b"1e" + b"9" * 24, b"0.01", "0.01"),
        (b"9" * 4301, b"0.01", "0.01"),
        (b"0", b"0e-" + b"9" * 24, "0"),
        (b"0", b'"0e-' + b"9" * 24 + b'"', "0"),
    ],
)
def test_read_completion_lookup_keeps_exact_usage_with_extreme_numbers(
    unused: bytes, raw_cost: bytes, expected: str
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/chat/completions":
            return httpx.Response(
                200,
                json={
                    "id": "gen-read",
                    "model": "chat",
                    "choices": [{"message": {"content": '{"answer":"ok"}'}}],
                },
            )
        assert request.url.params["id"] == "gen-read"
        data = {
            "id": "gen-read",
            "model": "chat",
            "tokens_prompt": 3,
            "tokens_completion": 1,
            "total_cost": "fixture_cost",
        }
        content = (
            json.dumps({"data": data}).encode().replace(b'"fixture_cost"', raw_cost)
        )
        content = content[:-1] + b', "ignored": ' + unused + b"}"
        return httpx.Response(200, content=content)

    provider = _read_openrouter(handle)
    with track_read_embedding_cost() as read:
        result = provider.generate(
            request=ModelRequest(model="chat", prompt="private"), response_type=_Answer
        )
    assert result.output.answer == "ok"
    assert read.provider_cost_usd == expected


@pytest.mark.parametrize(
    ("raw_inline_usage", "metadata_cost", "expected"),
    [
        ("null", "0.012", "0.012"),
        ('{"prompt_tokens":3,"cost":null}', "0.012", "0.012"),
        ('{"prompt_tokens":3,"cost":"0.012"}', "0.012", "0.012"),
        ('{"prompt_tokens":3,"cost":"0.012"}', "0", None),
        ('{"prompt_tokens":3,"cost":1e-999999999999999999999999}', "0", None),
        ('{"prompt_tokens":3,"cost":' + "9" * 5000 + "}", "0", None),
        ("9" * 5000, "0", None),
        (json.dumps('{"cost":"0.01"}'), "0", None),
        ('[{"cost":"0.01"}]', "0", None),
    ],
)
def test_recovered_completion_cost_must_agree_with_inline_price(
    raw_inline_usage: str, metadata_cost: str, expected: str | None
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/chat/completions":
            body = json.dumps(
                {
                    "id": "gen-read",
                    "model": "chat",
                    "choices": [{"message": {"content": '{"answer":"ok"}'}}],
                    "usage": "fixture_usage",
                }
            )
            return httpx.Response(
                200, content=body.replace('"fixture_usage"', raw_inline_usage)
            )
        assert request.url.params["id"] == "gen-read"
        return httpx.Response(
            200,
            json={
                "data": {
                    "id": "gen-read",
                    "model": "chat",
                    "tokens_prompt": 3,
                    "tokens_completion": 1,
                    "total_cost": metadata_cost,
                }
            },
        )

    lease, requests, _ = _read_wire()
    provider = _read_openrouter(handle)
    app = _guarded_app(lease=lease, ingest=_CountingIngest()).app
    assert isinstance(app, FastAPI)

    @app.post("/operations/recovered_completion")
    def recovered_completion() -> dict[str, str]:
        result = provider.generate(
            request=ModelRequest(model="chat", prompt="private"), response_type=_Answer
        )
        return {"answer": result.output.answer}

    response = TestClient(app).post(
        "/operations/recovered_completion",
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 200 and response.json() == {"answer": "ok"}
    _, commit = requests
    _assert_read_wire(commit, embedding="0", tokens=0, aggregate=expected)


@pytest.mark.parametrize(
    ("raw", "embedding"),
    [
        ("0e-1000000", "0"),
        ("0e-999999999999999999999999", "0"),
        ("1e-16383", "1e-16383"),
        ("1e-16384", None),
        ("1e-1000127", None),
        ("1e-999999999999999999999999", None),
        ("1e1000000", None),
    ],
)
@pytest.mark.parametrize("enabled", [False, True])
def test_extreme_embedding_exponents_do_not_expand_legacy_commits(
    raw: str, embedding: str | None, enabled: bool, caplog: pytest.LogCaptureFixture
) -> None:
    lease, requests, _ = _read_wire(meter_token=_METER_TOKEN if enabled else None)
    provider = _read_openrouter(
        lambda req: _provider_response(path=req.url.path, cost=raw, model="embed")
    )
    app = _guarded_app(lease=lease, ingest=_CountingIngest()).app
    assert isinstance(app, FastAPI)

    @app.post("/operations/embedding_read")
    def embedding_read() -> dict[str, bool]:
        provider.embed(request=EmbeddingRequest(model="embed", texts=("private",)))
        return {"ok": True}

    response = TestClient(app).post(
        "/operations/embedding_read", headers={"Authorization": f"Bearer {_SECRET}"}
    )
    assert response.status_code == 200
    if embedding is None:
        assert len(requests) == 1
        assert any(
            getattr(record, "error_code", None) == "spend_lease_commit_failed"
            for record in caplog.records
        )
    else:
        reserve, commit = requests
        assert reserve.url.path.endswith("/reserve")
        aggregate = "0" if enabled and embedding == "0" else None
        _assert_read_wire(commit, embedding=embedding, tokens=7, aggregate=aggregate)
        assert len(commit.content) < 200


def test_openrouter_embed_records_billed_cost_in_the_current_read() -> None:
    """The adapter adds each call's reported cost, even when the body is unusable."""

    def handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        usage = {"prompt_tokens": 3, "cost": 0.0000025}
        if texts == ["bad"]:
            return httpx.Response(200, json={"model": "e", "usage": usage})
        return httpx.Response(
            200,
            json={
                "model": "e",
                "usage": usage,
                "data": [{"index": 0, "embedding": [0.1, 0.2]}],
            },
        )

    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="k"))
    provider._client = httpx.Client(
        base_url="https://openrouter.test", transport=httpx.MockTransport(handler)
    )
    request = EmbeddingRequest(model="e", texts=("ok",))
    provider.embed(request=request)  # outside a read: recorded nowhere
    with track_read_embedding_cost() as read:
        provider.embed(request=request)
        with pytest.raises(OpenRouterInvalidResponseError):
            provider.embed(request=EmbeddingRequest(model="e", texts=("bad",)))
    assert (read.cost_usd, read.tokens) == (Decimal("0.000005"), 6)


def test_every_published_route_is_gated_or_named_ungated() -> None:
    """A new route in the API schema must take a lease or be listed here."""
    ungated = {
        ("GET", "/deployment"),
        ("POST", "/readiness"),
        ("GET", "/operations"),
        # D143: reading the layer states is a metadata read like /deployment.
        ("GET", "/processing-layers"),
        # D185: reading supported ingest processing levels is a metadata read.
        ("GET", "/ingest/processing-levels"),
        ("POST", "/documents/{doc_id}/archive"),
        ("POST", "/documents/{doc_id}/unarchive"),
        ("DELETE", "/documents/{doc_id}/effective-periods"),
        ("PUT", "/documents/{doc_id}/versions/{version_id}/effective-periods"),
        # D140 supplied references are written by a deterministic E0 worker:
        # recording the set spends nothing, like the period routes above.
        ("PUT", "/documents/{doc_id}/versions/{version_id}/references"),
        # D156: the tag registry and tag writes are metadata, like the period
        # routes; they read no memory and cause no processing.
        ("GET", "/tags"),
        ("POST", "/tags"),
        ("PATCH", "/tags/{tag_id}"),
        ("DELETE", "/tags/{tag_id}"),
        ("POST", "/documents/{doc_id}/tags"),
        # D159: forget is not spend-gated; its sweeps are metered as ordinary
        # work, and the records are metadata reads.
        ("POST", "/documents/{doc_id}/forget"),
        ("GET", "/forgets"),
        ("GET", "/forgets/{forget_id}"),
        # D166: the merge list is an administrative read and unmerge and pair
        # decisions are administrative writes, like archive; their profile
        # refreshes are recorded on the surface cost ledger.
        ("GET", "/identity/merges"),
        ("POST", "/identity/merges/{merge_id}/unmerge"),
        ("POST", "/identity/pairs/decision"),
    }
    schema = json.loads(
        (Path(__file__).parents[3] / "openapi.json").read_text(encoding="utf-8")
    )
    for path, methods in schema["paths"].items():
        concrete = re.sub(r"\{[^}]+\}", "x", path)
        for method in methods:
            route = (method.upper(), path)
            gated = _spend_gated_route(method=route[0], path=concrete)
            assert (gated is None) == (route in ungated), route


def test_a_mounted_api_still_gates_its_reads() -> None:
    """Under a mount (``root_path``) a refused lease still stops the read."""
    from fastapi import FastAPI

    lease = _FakeLease()
    lease.reserve_error = SpendLeaseRefused(
        status_code=423, detail="dispatch_parked:INSUFFICIENT_BALANCE"
    )
    inventory = _EmptyInventory()
    parent = FastAPI()
    parent.mount("/api", _documents_app(lease=lease, inventory=inventory).app)
    response = TestClient(parent).get(
        "/api/documents", headers={"Authorization": f"Bearer {_SECRET}"}
    )
    assert response.status_code == 423
    assert inventory.calls == 0


@pytest.mark.parametrize("namespace", ["a%3Fb", "a%23b"])
def test_an_encoded_delimiter_in_a_saved_query_name_is_still_gated(
    namespace: str,
) -> None:
    """An encoded ``?`` or ``#`` routes as part of the name; the lease sees it too."""
    lease = _FakeLease()
    lease.reserve_error = SpendLeaseRefused(
        status_code=423, detail="dispatch_parked:INSUFFICIENT_BALANCE"
    )
    open_query = _FakeOpenQuery()
    client = _guarded_app(lease=lease, ingest=_CountingIngest(), open_query=open_query)
    response = client.post(
        f"/query/saved/{namespace}/x/run",
        json={"parameters": []},
        headers={"Authorization": f"Bearer {_SECRET}"},
    )
    assert response.status_code == 423


@pytest.mark.parametrize("suffix", ["%0A", "%0D", "%00"])
def test_a_control_character_in_the_path_is_refused_before_any_read(
    suffix: str,
) -> None:
    """``/documents%0A`` would route like ``/documents``; it is refused instead."""
    lease = _FakeLease()
    inventory = _EmptyInventory()
    response = _documents_app(lease=lease, inventory=inventory).get(
        f"/documents{suffix}", headers={"Authorization": f"Bearer {_SECRET}"}
    )
    assert response.status_code == 400
    assert inventory.calls == 0
    assert lease.reserves == []
