"""Executable self-host composition for the WP-0.4c Compose quickstart."""

from __future__ import annotations

import argparse
from collections.abc import AsyncIterator
from collections.abc import Collection
from collections.abc import Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from decimal import Decimal
from functools import partial
import hashlib
import json
import logging
from pathlib import Path
import sys
import time
from typing import Annotated
from typing import Any
from typing import Literal
from typing import Self
from typing import TYPE_CHECKING
from urllib.parse import urlparse
from uuid import UUID

from alembic import command
from alembic.config import Config
import psycopg
from psycopg import sql as pg_sql
from pydantic import Field
from pydantic import field_validator
from pydantic import model_validator
from pydantic import SecretStr
from pydantic_settings import BaseSettings
from pydantic_settings import NoDecode
from pydantic_settings import SettingsConfigDict
import sqlalchemy
from sqlalchemy import text
from sqlalchemy.engine import Engine

from remember.retrieval import DEFAULT_RETRIEVAL_DATABASE_BUDGET_SECONDS
from remember.retrieval import MAX_RETRIEVAL_DATABASE_BUDGET_SECONDS
from rememberstack.adapters import BoundedPostgresReadPool
from rememberstack.adapters import OpenRouterModelProvider
from rememberstack.adapters import OpenRouterSettings
from rememberstack.adapters.openai_decisions import OpenAIDecisionsSettings
from rememberstack.adapters.selfhost import HashedBearerAuth
from rememberstack.adapters.selfhost import MinIOObjectStore
from rememberstack.adapters.selfhost import MinIOSettings
from rememberstack.adapters.systemone import build_systemone_provider
from rememberstack.adapters.systemone import validate_systemone_routing
from rememberstack.adapters.typesafe import ConfigurationError
from rememberstack.adapters.typesafe import jev_wire_model_id
from rememberstack.adapters.typesafe import TypeSafeSettings
from rememberstack.core import STOCK_CONVERSION_ROUTE_NAMES
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import DeploymentBuildInfo
from rememberstack.model import DeploymentConflictError
from rememberstack.model import DocumentArchive
from rememberstack.model import DocumentUnarchive
from rememberstack.model import EmbeddingRequest
from rememberstack.model import ObjectStoreUnavailableError
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLevel
from rememberstack.model.metering import ManagedPdfMeterProfile
from rememberstack.model.provider_cost import SupplierTariff
from rememberstack.ports.auth import AuthPerimeterPort
from rememberstack.ports.model_provider import ModelProviderPort
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS
from rememberstack.ports.systemone import SystemOnePort
from rememberstack.spine import AssuredOperationRegistry
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import seed_canonical_operations
from rememberstack.spine.effective_time import EffectiveTimeCatalog
from rememberstack.spine.fact_adjudication import active_flush_version
from rememberstack.spine.fact_adjudication import FactAdjudicationSettings
from rememberstack.spine.fact_adjudication import FactAdjudicator
from rememberstack.spine.settings import DatabaseSettings
from rememberstack.spine.settings import load_database_settings
from rememberstack.spine.surface_cost import open_surface_scope
from rememberstack.spine.surface_cost import SqlSurfaceCostRecorder
from rememberstack.spine.surface_cost import SurfaceCallSite
from rememberstack.spine.surface_cost import SurfaceCostKind
from rememberstack.spine.surface_cost import SurfaceCostMeter
from rememberstack.spine.tags import TagCatalog
from rememberstack.spine.work_ledger import WorkLedgerSettings
from rememberstack.surfaces.query_sandbox.errors import QueryErrorCode
from rememberstack.surfaces.query_sandbox.errors import SandboxRejection

# A fixed name: this module runs as ``python -m`` (``__main__``), and its
# records must still reach handlers attached to ``rememberstack`` (D158).
_logger = logging.getLogger("rememberstack.profiles.selfhost")

if TYPE_CHECKING:
    from fastapi import FastAPI
    import httpx

    from rememberstack.adapters.managed.perimeter_trust import PerimeterStateStore
    from rememberstack.adapters.managed.perimeter_trust import PerimeterTrust
    from rememberstack.adapters.selfhost import SelfHostWorkerLoop
    from rememberstack.adapters.selfhost.control_plane_spend_lease import (
        ControlPlaneSpendLease,
    )
    from rememberstack.core import Converter
    from rememberstack.ports.purge import CorpusCachePurgePort
    from rememberstack.ports.purge import KGitPurgePort
    from rememberstack.ports.queue import TaskQueuePort
    from rememberstack.ports.telemetry import TelemetryPort
    from rememberstack.spine import WorkLedger
    from rememberstack.spine.identity_convergence import IdentityConvergence
    from rememberstack.surfaces.http_api import ApiDeployment
    from rememberstack.workers import RunResult
    from rememberstack.workers import StageHandler
    from rememberstack.workers import Worker
    from rememberstack.workers.corpus_publication import CorpusPublisher

_SUPPORTED_WORKER_STAGES = (
    PipelineStage.CONVERT,
    PipelineStage.STRUCTURE,
    PipelineStage.CROSSREF,
    PipelineStage.CHUNK,
    PipelineStage.EMBED_CHUNK,
    PipelineStage.EXTRACT_CLAIMS,
    PipelineStage.GROUND_CLAIMS,
    PipelineStage.NORMALIZE_RELATIONS,
    PipelineStage.ADJUDICATE_OBSERVATIONS,
    PipelineStage.ADJUDICATE_SUPERSESSION,
    PipelineStage.EMBED_CLAIM,
    PipelineStage.RECONCILE,
    PipelineStage.LABEL_RELATION,
    PipelineStage.REVIEW_FACT_WINDOWS,
    PipelineStage.PUBLISH_CORPUS,
    PipelineStage.RECONCILE_CORPUS,
    PipelineStage.FORGET,
    PipelineStage.CONVERGE_IDENTITIES,
    PipelineStage.DISCARD_OBJECT,
    PipelineStage.RECONCILE_STORED_VALUES,
)

#: The worker classes (D146). ``convert`` is the one input-size-dependent,
#: CPU- and memory-heavy stage; ``llm`` is every other stage, which mostly
#: waits on model and embedding calls or the database. Each class lists its
#: stages downstream first: that is the order a worker drains them in.
WORKER_CLASSES: dict[str, tuple[PipelineStage, ...]] = {
    "convert": (PipelineStage.CONVERT,),
    "llm": tuple(
        stage
        for stage in reversed(_SUPPORTED_WORKER_STAGES)
        if stage is not PipelineStage.CONVERT
    ),
}
#: Tasks in flight per worker process when ``--concurrency`` is not given.
#: Starting points to be measured: one conversion at a time bounds memory by
#: the largest allowed input; LLM-bound tasks spend most of their time waiting.
DEFAULT_WORKER_CONCURRENCY: dict[str, int] = {"convert": 1, "llm": 20}


class BuildProvenanceSettings(BaseSettings):
    """The source revision stamped into this image when it was built.

    A filesystem checkout proves nothing about what the containers run: Compose
    resolves a published image unless told to build, so a benchmark can record a
    commit that never produced its numbers. This value travels inside the image
    itself, which is why it can be trusted to answer "what code is serving".
    """

    model_config = SettingsConfigDict(env_prefix="REMEMBERSTACK_", extra="ignore")

    build_revision: str = ""


class SelfHostSettings(BaseSettings):
    """One fresh self-host deployment's profile and process settings."""

    model_config = SettingsConfigDict(
        env_prefix="REMEMBERSTACK_SELFHOST_", extra="ignore"
    )

    deployment_id: UUID
    #: D143: process and serve the claims layer (claim extraction, claim
    #: embeddings, testimony currency). ``REMEMBERSTACK_SELFHOST_CLAIMS_LAYER``.
    claims_layer: bool = True
    #: D143: process and serve the facts layer (normalisation, entity
    #: resolution, fact adjudication, labels, profiles, graph). Requires the
    #: claims layer. ``REMEMBERSTACK_SELFHOST_FACTS_LAYER``.
    facts_layer: bool = True
    #: D185: optional default per-file processing level for new uploads
    #: (``files_only``, ``sources``, or ``full``). Unset derives from the
    #: deployment layer ceiling. ``REMEMBERSTACK_SELFHOST_DEFAULT_PROCESSING``.
    default_processing: ProcessingLevel | None = None
    #: Lineages advanced per seeding batch when ``setup`` starts a layer backfill.
    layer_seed_batch_size: int = Field(default=500, gt=0)
    deployment_slug: str = Field(default="local", min_length=1)
    deployment_name: str = Field(default="Local memory", min_length=1)
    default_language: str = Field(default="en", min_length=1)
    ingest_body_max_bytes: int | None = Field(default=None, gt=0)
    """Optional `POST /ingest` byte ceiling. None (the default) imposes no
    limit — caps are deployment policy, never an engine default (D61); a
    managed host sets its published bound here so it is enforced where the
    body is actually received."""
    trusted_principal_source: bool = False
    """Whether `X-Ingest-Principal-*` on `POST /ingest` is believed (D101).

    Env: `REMEMBERSTACK_SELFHOST_TRUSTED_PRINCIPAL_SOURCE` (this settings
    class carries the `REMEMBERSTACK_SELFHOST_` prefix).

    Off by default. Enable only where the deployment is reachable through a
    network perimeter that authenticates the asserted actor, such as a managed
    data plane behind a private transit gateway for privileged callers. When
    API auth is configured, only full ``write`` authority may supply
    attribution: the unscoped shared secret is unrestricted and qualifies,
    while a narrow signed credential's attribution headers are ignored even
    when this flag is on; the upload itself still succeeds. Without API auth,
    this setting trusts the network perimeter by itself. Enabling it on an
    ordinarily reachable deployment makes attribution meaningless, not merely
    permissive."""
    #: Browser origins allowed to call this deployment (D59).
    #:
    #: Empty by default, which is the self-host answer: nothing is advertised
    #: and no origin is granted anything. A managed deployment is told the one
    #: origin its product app is served from, because a browser refuses a
    #: cross-origin request before it ever presents its credential — so
    #: without this a perfectly valid credential still cannot reach anything.
    #:
    #: Comma-separated in the environment; each must be an exact https origin.
    browser_origins: str = ""
    conversion_routes: Annotated[dict[str, str], NoDecode] = Field(
        default_factory=lambda: dict(STOCK_CONVERSION_ROUTE_NAMES)
    )
    """The effective D38 MIME → converter-adapter-name table (D138 §3).

    The engine's stock table, overlaid by the environment's JSON object: an
    entry there adds a MIME type or overrides the stock converter for it; it
    never removes the rest of the table. Decoding is explicit (NoDecode) so
    Compose's empty-string interpolation of an unset variable means "no
    overlay" instead of failing JSON parsing inside the settings source."""
    raw_bucket_name: str = Field(default="remember-raw", min_length=1)
    artifacts_bucket_name: str = Field(default="remember-artifacts", min_length=1)
    corpusfs_bucket_name: str = Field(default="remember-corpusfs", min_length=1)
    #: D155 digest verification through existing delayed work (default: daily).
    corpus_verify_interval_s: float = Field(default=86_400, gt=0, allow_inf_nan=False)
    #: D159: how long a forget waits between sweeps; longer than a work lease
    #: plus the bounded object request time (starting value, to be measured).
    forget_quiet_period_s: float = Field(default=900, ge=0, allow_inf_nan=False)
    #: Where customer SQL connects as the deployment's query role. Unset, the
    #: host and port of the database URL are used; set them when that URL
    #: points at a pooler the query role must bypass.
    query_role_host: str | None = Field(default=None, min_length=1)
    query_role_port: int | None = Field(default=None, ge=1, le=65_535)
    #: libpq ``sslmode`` and ``sslrootcert`` (a CA file) for that connection,
    #: for example ``verify-full`` with the server's CA. Unset: libpq defaults.
    query_role_sslmode: (
        Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"]
        | None
    ) = None
    query_role_sslrootcert: Path | None = None
    migration_config: Path = Path("alembic.ini")
    api_host: str = "0.0.0.0"
    api_port: int = Field(default=8000, ge=1, le=65_535)
    worker_rate_per_s: float = Field(default=20.0, gt=0)
    worker_burst: float = Field(default=20.0, ge=1)
    worker_fallback_poll_s: float = Field(default=5.0, gt=0)
    worker_session_s: float = Field(default=3_600.0, gt=0)
    api_bearer_bind: str | None = None
    #: Signed keys (D136 §7.1). Setting the issuer enables them; the tenant id
    #: and both URLs are then required. Absent for a self-host deployment that
    #: has no issuer to trust.
    api_key_issuer: str | None = None
    #: The issuer tenant this deployment belongs to (remember.dev: the
    #: organisation id); keys carry ``aud = org:<this>`` and ``org = <this>``.
    api_key_tenant_id: str | None = None
    #: The issuer's project id for this deployment; default: the deployment id.
    api_key_project_id: str | None = None
    #: Where the issuer's JWKS (Ed25519 public keys) is fetched.
    api_signing_keys_url: str | None = None
    #: Where the issuer's signed revocation document for this deployment is fetched.
    api_revocation_url: str | None = None
    #: R: how often both are fetched (starting value).
    api_key_refresh_s: float = Field(default=60.0, gt=0)
    #: S: the maximum age of an accepted revocation document (starting value).
    api_revocation_max_age_s: float = Field(default=3_600.0, gt=0)
    api_bearer_token: SecretStr | None = None
    require_api_auth: bool = False
    #: Optional direct-path admission limits (D136 §7.6), counted in this API
    #: process. Each is off unless set to a positive number (``0``, the
    #: default, means no limit). Per credential (a signed token's ``jti``) and
    #: for the whole deployment; the shared secret is bounded by the deployment
    #: limits only. With N API replicas the effective ceilings are N times
    #: these numbers.
    api_admission_key_per_minute: int = Field(default=0, ge=0)
    api_admission_key_in_flight: int = Field(default=0, ge=0)
    api_admission_deployment_per_minute: int = Field(default=0, ge=0)
    api_admission_deployment_in_flight: int = Field(default=0, ge=0)
    spend_lease_url: str | None = None
    read_provider_cost_enabled: bool = False
    meter_ingest_url: str | None = None
    meter_ingest_token: SecretStr | None = None
    meter_identity_key: SecretStr | None = None
    meter_org_id: UUID | None = None
    meter_project_id: UUID | None = None
    require_metering: bool = False
    meter_receipt_version: Literal["v3", "v4"] = "v3"
    meter_pdf_token_profile: Annotated[ManagedPdfMeterProfile | None, NoDecode] = None
    meter_supplier_tariffs: Annotated[tuple[SupplierTariff, ...] | None, NoDecode] = (
        None
    )
    meter_receipt_timeout_s: float = Field(default=10.0, gt=0, le=60)
    meter_receipt_poll_s: float = Field(default=2.0, gt=0, le=300)
    #: D185: whether the managed host wrapper enforces synchronous storage-only
    #: admission for ``files_only`` uploads. Off by default (fail closed).
    meter_storage_only_enabled: bool = False
    graph_pool_size: int = Field(default=4, ge=1, le=32)
    graph_pool_timeout_s: float = Field(default=1.0, gt=0, le=30)
    graph_max_concurrency: int = Field(default=2, ge=1, le=32)
    graph_work_mem_kib: int = Field(default=16_384, ge=64, le=65_536)
    retrieval_pool_size: int = Field(default=4, ge=1, le=32)
    retrieval_pool_timeout_s: float = Field(default=1.0, gt=0, le=30)
    retrieval_max_concurrency: int = Field(default=4, ge=1, le=32)
    retrieval_database_budget_s: float = Field(
        default=DEFAULT_RETRIEVAL_DATABASE_BUDGET_SECONDS,
        gt=0,
        le=MAX_RETRIEVAL_DATABASE_BUDGET_SECONDS,
        allow_inf_nan=False,
    )

    @model_validator(mode="after")
    def graph_concurrency_fits_pool(self) -> Self:
        """Keep expansion concurrency within the dedicated graph pool."""
        if self.graph_max_concurrency > self.graph_pool_size:
            raise ValueError("graph_max_concurrency must not exceed graph_pool_size")
        return self

    @model_validator(mode="after")
    def retrieval_concurrency_fits_pool(self) -> Self:
        """Keep interactive retrieval admission within its dedicated pool."""
        if self.retrieval_max_concurrency > self.retrieval_pool_size:
            raise ValueError(
                "retrieval_max_concurrency must not exceed retrieval_pool_size"
            )
        return self

    @model_validator(mode="after")
    def managed_metering_is_complete(self) -> Self:
        """Make the managed four-field scope/token contract all-or-nothing."""
        token = (
            None
            if self.meter_ingest_token is None
            else self.meter_ingest_token.get_secret_value().strip() or None
        )
        identity_key = (
            None
            if self.meter_identity_key is None
            else self.meter_identity_key.get_secret_value().strip() or None
        )
        values = (
            self.meter_ingest_url,
            token,
            identity_key,
            self.meter_org_id,
            self.meter_project_id,
        )
        if any(value is not None for value in values) and not all(
            value is not None for value in values
        ):
            raise ValueError(
                "managed metering requires URL, token, identity key, org_id, "
                "and project_id"
            )
        if self.read_provider_cost_enabled and not (self.spend_lease_url and token):
            raise ValueError(
                "read_provider_cost_enabled requires the spend lease URL and"
                " deployment meter credentials"
            )
        if self.require_metering and not all(value is not None for value in values):
            raise ValueError(
                "require_metering is set but managed metering is incomplete"
            )
        if self.meter_receipt_version == "v4" and (
            not all(value is not None for value in values)
            or self.meter_pdf_token_profile is None
        ):
            raise ValueError(
                "v4 metering requires managed scope and a bounded PDF profile"
            )
        if (
            self.meter_receipt_version == "v3"
            and self.meter_pdf_token_profile is not None
        ):
            raise ValueError(
                "meter_pdf_token_profile requires meter_receipt_version v4"
            )
        tariffs = self.meter_supplier_tariffs
        if tariffs is not None and (
            self.meter_receipt_version != "v4"
            or len(tariffs) > 32
            or len({(tariff.provider, tariff.model, tariff.unit) for tariff in tariffs})
            != len(tariffs)
        ):
            raise ValueError(
                "meter_supplier_tariffs requires v4 and at most 32 distinct bindings"
            )
        if token is not None and not token.startswith("umc_mi_"):
            raise ValueError("meter_ingest_token must use the umc_mi_ prefix")
        if identity_key is not None and (
            not identity_key.startswith("umc_mik_") or len(identity_key) < 40
        ):
            raise ValueError("meter_identity_key must be a high-entropy umc_mik_ key")
        return self

    @field_validator(
        "api_key_issuer",
        "api_key_tenant_id",
        "api_key_project_id",
        "api_signing_keys_url",
        "api_revocation_url",
        mode="before",
    )
    @classmethod
    def _blank_signed_key_setting_is_unset(cls, value: object) -> object:
        """Treat an empty Compose interpolation as an unset signed-key setting."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def signed_keys_are_complete(self) -> Self:
        """An issuer needs its tenant and both URLs; the others need an issuer."""
        if self.api_key_issuer is None:
            if any(
                value is not None
                for value in (
                    self.api_key_tenant_id,
                    self.api_key_project_id,
                    self.api_signing_keys_url,
                    self.api_revocation_url,
                )
            ):
                raise ValueError(
                    "signed-key settings are set but REMEMBERSTACK_SELFHOST_API_KEY_ISSUER is not"
                )
            return self
        if self.api_key_tenant_id is None:
            raise ValueError("REMEMBERSTACK_SELFHOST_API_KEY_TENANT_ID is required")
        for name, url in (
            ("API_SIGNING_KEYS_URL", self.api_signing_keys_url),
            ("API_REVOCATION_URL", self.api_revocation_url),
        ):
            if url is None:
                raise ValueError(f"REMEMBERSTACK_SELFHOST_{name} is required")
            parsed = urlparse(url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError(
                    f"REMEMBERSTACK_SELFHOST_{name} must be an absolute http(s) URL"
                )
        return self

    @field_validator("ingest_body_max_bytes", mode="before")
    @classmethod
    def _blank_body_max_is_unset(cls, value: object) -> object:
        """Treat empty INGEST_BODY_MAX_BYTES env as omitted (no cap)."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("conversion_routes", mode="before")
    @classmethod
    def _parse_routes(cls, value: object) -> object:
        """Decode the routes env: blank means no overlay, else a JSON object."""
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return {}
        return json.loads(text)

    @field_validator("conversion_routes", mode="after")
    @classmethod
    def _overlay_stock_routes(cls, value: dict[str, str]) -> dict[str, str]:
        """Lay the configured routes over the stock table (D138 §3)."""
        return {**STOCK_CONVERSION_ROUTE_NAMES, **value}

    @field_validator("api_bearer_bind", mode="before")
    @classmethod
    def _blank_bind_is_unset(cls, value: object) -> object:
        """Treat empty BIND env as omitted."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("require_api_auth", mode="before")
    @classmethod
    def _blank_require_is_false(cls, value: object) -> object:
        """Compose interpolates unset REQUIRE as empty string; that is false."""
        if isinstance(value, str) and not value.strip():
            return False
        return value

    @field_validator("spend_lease_url", mode="before")
    @classmethod
    def _blank_spend_lease_is_unset(cls, value: object) -> object:
        """Treat empty SPEND_LEASE_URL env as omitted."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("meter_ingest_url", mode="before")
    @classmethod
    def _blank_meter_ingest_is_unset(cls, value: object) -> object:
        """Treat an empty Compose interpolation as no managed meter endpoint."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("meter_receipt_version", mode="before")
    @classmethod
    def _blank_meter_version_is_legacy(cls, value: object) -> object:
        """Treat an empty Compose interpolation as the default v3."""
        return "v3" if isinstance(value, str) and not value.strip() else value

    @field_validator("meter_pdf_token_profile", "meter_supplier_tariffs", mode="before")
    @classmethod
    def _parse_meter_pdf_token_profile(cls, value: object) -> object:
        """Decode only a supplied operator profile, including Compose env values."""
        if isinstance(value, str):
            return json.loads(value, parse_float=Decimal) if value.strip() else None
        return value

    @field_validator("meter_org_id", "meter_project_id", mode="before")
    @classmethod
    def _blank_meter_scope_uuid_is_unset(cls, value: object) -> object:
        """Treat empty Compose interpolation as no managed UUID scope."""
        if isinstance(value, str) and not value.strip():
            return None
        return value


def _browser_origins(configured: str) -> tuple[str, ...]:
    """Split the configured origins without quietly dropping a broken one.

    An empty setting means no origins, which is the default and the whole
    self-host answer. Anything else is a list the operator wrote deliberately,
    so an empty segment — `https://a.example,,https://b.example`, or a
    trailing comma — is a typo in that list rather than something to skip. It
    is passed through as an empty string so validation refuses it and the
    deployment says so at startup, which is the same atomicity every other
    malformed entry gets.
    """
    if not configured.strip():
        return ()
    return tuple(origin.strip() for origin in configured.split(","))


def resolve_selfhost_perimeter_trust(
    *, settings: SelfHostSettings, store: PerimeterStateStore
) -> PerimeterTrust | None:
    """The signed-key trust source (D136 §7.5), or None without an issuer."""
    if settings.api_key_issuer is None:
        return None
    from rememberstack.adapters.managed.perimeter_trust import PerimeterTrust

    assert settings.api_signing_keys_url is not None
    assert settings.api_revocation_url is not None
    return PerimeterTrust(
        issuer=settings.api_key_issuer,
        deployment_id=settings.deployment_id,
        signing_keys_url=settings.api_signing_keys_url,
        revocation_url=settings.api_revocation_url,
        refresh_s=settings.api_key_refresh_s,
        max_age_s=settings.api_revocation_max_age_s,
        store=store,
    )


def resolve_selfhost_api_auth(
    *, settings: SelfHostSettings, trust: PerimeterTrust | None = None
) -> AuthPerimeterPort | None:
    """Return the perimeter adapter, or None for the open quickstart.

    A deployment may be reached by a shared secret, by signed keys, or by
    both; when both are configured they are composed rather than chosen
    between, because they serve different callers on the same routes. Signed
    keys need ``trust`` (from :func:`resolve_selfhost_perimeter_trust`).

    ``require_api_auth`` refuses to start when **no** adapter is configured, so
    a managed host cannot silently serve memory routes open.
    """
    from rememberstack.adapters.selfhost.hashed_bearer_auth import digest_bearer_secret
    from rememberstack.adapters.selfhost.hashed_bearer_auth import parse_bearer_bind

    bind_text = settings.api_bearer_bind
    token_value = None
    if settings.api_bearer_token is not None:
        raw = settings.api_bearer_token.get_secret_value().strip()
        token_value = raw or None

    signed = _resolve_signed_auth(settings=settings, trust=trust)

    if (
        settings.require_api_auth
        and bind_text is None
        and token_value is None
        and signed is None
    ):
        raise RuntimeError(
            "REMEMBERSTACK_SELFHOST_REQUIRE_API_AUTH is set but none of "
            "REMEMBERSTACK_SELFHOST_API_BEARER_TOKEN, "
            "REMEMBERSTACK_SELFHOST_API_BEARER_BIND or "
            "REMEMBERSTACK_SELFHOST_API_KEY_ISSUER is set"
        )
    if bind_text is None and token_value is None:
        return signed

    bind_auth: HashedBearerAuth | None = None
    if bind_text is not None:
        issued_id, digest = parse_bearer_bind(bind=bind_text)
        bind_auth = HashedBearerAuth(issued_deployment_id=issued_id, digest=digest)

    if token_value is not None:
        token_auth = HashedBearerAuth(
            issued_deployment_id=settings.deployment_id,
            digest=digest_bearer_secret(secret=token_value),
        )
        if bind_auth is None:
            return _compose(digest=token_auth, signed=signed)
        if not token_auth.same_binding(other=bind_auth):
            raise RuntimeError(
                "REMEMBERSTACK_SELFHOST_API_BEARER_TOKEN does not match "
                "REMEMBERSTACK_SELFHOST_API_BEARER_BIND"
            )
        return _compose(digest=bind_auth, signed=signed)
    return _compose(digest=bind_auth, signed=signed)


def _resolve_signed_auth(
    *, settings: SelfHostSettings, trust: PerimeterTrust | None
) -> AuthPerimeterPort | None:
    """Build the signed-key verifier when an issuer is configured."""
    if settings.api_key_issuer is None:
        return None
    if trust is None:
        raise RuntimeError(
            "REMEMBERSTACK_SELFHOST_API_KEY_ISSUER is set but no perimeter trust "
            "source was composed"
        )
    from rememberstack.adapters.managed.signed_token_auth import SignedTokenAuth

    assert settings.api_key_tenant_id is not None
    return SignedTokenAuth(
        deployment_id=settings.deployment_id,
        issuer=settings.api_key_issuer,
        tenant_id=settings.api_key_tenant_id,
        project_id=settings.api_key_project_id or str(settings.deployment_id),
        trust=trust,
    )


def attach_perimeter_trust_refresh(*, app: FastAPI, trust: PerimeterTrust) -> None:
    """Load the persisted document and refresh every R for the app's lifetime.

    The persisted document is loaded when the app starts, then a daemon thread
    refreshes immediately and every R until shutdown. Nothing signed is
    accepted until a fresh document is.
    """
    import threading

    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(host: FastAPI) -> AsyncIterator[None]:
        trust.load()
        stop = threading.Event()
        thread = threading.Thread(
            target=trust.run,
            kwargs={"stop": stop},
            name="rememberstack-perimeter-trust",
            daemon=True,
        )
        thread.start()
        try:
            async with original(host):
                yield
        finally:
            stop.set()
            thread.join(timeout=5.0)

    app.router.lifespan_context = lifespan


def _compose(
    *, digest: HashedBearerAuth | None, signed: AuthPerimeterPort | None
) -> AuthPerimeterPort | None:
    """One adapter, or both behind a composite. Cheapest check first."""
    from rememberstack.adapters.managed.composite_auth import CompositeAuth

    if digest is not None and signed is not None:
        return CompositeAuth(adapters=(digest, signed))
    return digest or signed


def resolve_selfhost_spend_lease(
    *, settings: SelfHostSettings
) -> ControlPlaneSpendLease | None:
    """Return the D46 lease adapter, or None when this deployment is not billed.

    Managed billing (the metering settings) without a lease URL refuses to
    start, so a billed deployment cannot serve unpaid writes. Authentication
    alone does not need a lease: a self-hosted API behind a bearer token is
    not billed by anyone.
    """

    from rememberstack.adapters.selfhost.control_plane_spend_lease import (
        ControlPlaneSpendLease,
    )

    url = settings.spend_lease_url
    if settings.meter_ingest_url is not None and not url:
        raise RuntimeError(
            "managed billing (REMEMBERSTACK_SELFHOST_METER_*) is set but "
            "REMEMBERSTACK_SELFHOST_SPEND_LEASE_URL is missing"
        )
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RuntimeError(
            "REMEMBERSTACK_SELFHOST_SPEND_LEASE_URL must be an absolute http(s) URL"
        )
    return ControlPlaneSpendLease(
        base_url=url,
        read_meter_token=(
            settings.meter_ingest_token if settings.read_provider_cost_enabled else None
        ),
    )


class SentrySettings(BaseSettings):
    """Strictly opt-in self-host error-tracking settings."""

    model_config = SettingsConfigDict(
        env_prefix="REMEMBERSTACK_SENTRY_", env_ignore_empty=True, extra="ignore"
    )

    dsn: SecretStr | None = None
    environment: str | None = None
    sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)

    def configured_dsn(self) -> str | None:
        """Return a non-empty DSN only when error tracking is explicitly enabled."""
        if self.dsn is None:
            return None
        value = self.dsn.get_secret_value().strip()
        return value or None


class _SelfHostSavedQueryReads:
    """Per-call registry reads over a short-lived spine connection.

    Saved-query metadata lives outside the query role's grants. Each method
    opens an app connection, delegates to `SavedQueryRegistry`, and closes —
    so the open-query facade never holds a long-lived registry session.
    """

    def __init__(
        self, *, engine: Engine, deployment_id: UUID, manifest_hash: str
    ) -> None:
        self._engine = engine
        self._deployment_id = deployment_id
        self._manifest_hash = manifest_hash

    @property
    def deployment_id(self) -> UUID:
        """The one deployment this read proxy serves."""
        return self._deployment_id

    def list_saved_queries(
        self, *, namespace: str | None = None, status: str | None = None
    ):
        """Delegate list discovery to a short-lived registry instance."""
        return self._with_registry(
            lambda registry: registry.list_saved_queries(
                namespace=namespace, status=status
            )
        )

    def describe_saved_query(
        self, *, namespace: str, name: str, version: int | None = None
    ):
        """Delegate describe to a short-lived registry instance."""
        return self._with_registry(
            lambda registry: registry.describe_saved_query(
                namespace=namespace, name=name, version=version
            )
        )

    def resolve(self, *, namespace: str, name: str, version: int | None = None):
        """Delegate active-version resolve to a short-lived registry instance."""
        return self._with_registry(
            lambda registry: registry.resolve(
                namespace=namespace, name=name, version=version
            )
        )

    def _with_registry(self, action):  # noqa: ANN001, ANN202
        """Open one short-lived registry, run ``action``, and close."""
        from rememberstack.surfaces.query_sandbox.saved_queries import (  # noqa: PLC0415
            PLATFORM_SEED_ACTOR,
        )
        from rememberstack.surfaces.query_sandbox.saved_queries import (  # noqa: PLC0415
            SavedQueryRegistry,
        )

        with self._engine.connect() as sa_connection:
            raw = sa_connection.connection.dbapi_connection
            assert isinstance(raw, psycopg.Connection)
            registry = SavedQueryRegistry(
                connection=raw,
                deployment_id=self._deployment_id,
                manifest_hash=self._manifest_hash,
                actor=PLATFORM_SEED_ACTOR,
            )
            return action(registry)


def _migration_config(*, path: Path, database_url: str) -> Config:
    """Alembic's configuration with the database URL stored verbatim.

    Alembic keeps options in a ``ConfigParser``, which treats ``%`` as an
    interpolation marker; a URL-encoded password (``p%40ss``) would fail to
    parse, and the parser's error quotes the raw value, password included.
    Doubling every ``%`` stores the URL exactly and reads it back unchanged.
    """
    config = Config(str(path))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def _query_role_connect_factory(
    *,
    engine: Engine,
    host: str | None = None,
    port: int | None = None,
    sslmode: str | None = None,
    sslrootcert: Path | None = None,
):
    """Bind a query-role connection factory to one profile engine URL.

    Uses psycopg keyword arguments so passwords containing ``@``, ``:``, or
    ``/`` cannot corrupt a reconstructed DSN. Derives database/password, and
    host/port unless given, from the injected profile engine rather than
    reloading settings. ``sslmode`` and ``sslrootcert`` reach libpq only when
    set, so unset keeps libpq's defaults.
    """
    from rememberstack.spine.migrations.versions.p9_02_0023_query_space_roles import (  # noqa: PLC0415
        query_role_name,
    )

    url = engine.url
    database = url.database or ""
    role = query_role_name(database)
    password = url.password or ""
    host = host or url.host or "localhost"
    port = port or int(url.port or 5432)
    tls: dict[str, Any] = {}
    if sslmode is not None:
        tls["sslmode"] = sslmode
    if sslrootcert is not None:
        tls["sslrootcert"] = str(sslrootcert)
    expected: list[tuple[object, ...]] = []

    def connect() -> psycopg.Connection:
        """Open as the deployment query role on the main engine's database."""
        connection = psycopg.connect(
            host=host, port=port, dbname=database, user=role, password=password, **tls
        )
        try:
            if not expected:
                expected.append(_database_identity_of(engine=engine))
            _require_same_database(connection=connection, expected=expected[0])
        except BaseException:
            connection.close()
            raise
        return connection

    return connect


#: The cluster's system identifier and the database's OID: equal only when two
#: connections reach the same database of the same cluster (or a physical
#: replica of it). Readable by any role, so the query role needs no new grant.
_DATABASE_IDENTITY = (
    "SELECT (SELECT system_identifier FROM pg_control_system()),"
    " (SELECT oid FROM pg_database WHERE datname = current_database())"
)


def _database_identity_of(*, engine: Engine) -> tuple[object, ...]:
    """The main engine's cluster and database identity."""
    with engine.connect() as connection:
        return tuple(connection.exec_driver_sql(_DATABASE_IDENTITY).one())


def _require_same_database(
    *, connection: psycopg.Connection, expected: tuple[object, ...]
) -> None:
    """Refuse a query-role connection that reached another database (D182).

    The ``memory_v1`` views carry no deployment ID, so a query-role route that
    reached a same-named database on another cluster would serve another
    deployment's rows. Every sandbox connection is checked before it runs SQL.
    """
    with connection.cursor() as cursor:
        cursor.execute(_DATABASE_IDENTITY)
        actual = cursor.fetchone()
    connection.rollback()
    if actual is None or tuple(actual) != expected:
        raise DeploymentConflictError(
            "the SQL sandbox's query-role connection reached another database or"
            " cluster than the deployment's; check REMEMBERSTACK_SELFHOST_QUERY_ROLE_HOST"
            " and _PORT"
        )


def selfhost_embed_query(
    *,
    model_provider: ModelProviderPort,
    embedding_model: str,
    query: str,
    embedder_generation: str | None = None,
    surface_cost: SqlSurfaceCostRecorder | None = None,
) -> tuple[float, ...]:
    """Embed one query text with the same model the E1 path stamps.

    The configured E1 embedding model is the only generation this host can
    produce. A supplied generation that differs fails closed with
    ``generation_unavailable`` (D80); unpinned or current-model calls keep
    normal embed behavior.
    """
    if embedder_generation is not None and embedder_generation != embedding_model:
        raise SandboxRejection(
            code=QueryErrorCode.GENERATION_UNAVAILABLE,
            message="requested embedder_generation is not available on this host",
        )
    from rememberstack.model import ProviderCallError
    from rememberstack.spine.surface_cost import SurfaceCallSite
    from rememberstack.spine.surface_cost import SurfaceCostOutcome

    try:
        response = model_provider.embed(
            request=EmbeddingRequest(
                model=embedding_model, texts=(query,), dimensions=P1_VECTOR_DIMENSIONS
            )
        )
    except ProviderCallError as error:
        if error.usage is not None and surface_cost is not None:
            surface_cost.record(
                usage=error.usage,
                outcome=SurfaceCostOutcome.PROVIDER_ERROR,
                call_site=SurfaceCallSite.OPEN_QUERY_SQL,
            )
        raise
    if surface_cost is not None:
        surface_cost.record(
            usage=response.usage,
            outcome=SurfaceCostOutcome.OK,
            call_site=SurfaceCallSite.OPEN_QUERY_SQL,
        )
    return tuple(response.vectors[0])


def _provision_query_role_password(
    *, connection: psycopg.Connection, engine: Engine
) -> None:
    """Deploy-time provisioning: set the query-role password from the engine URL.

    Runs only from ``SelfHostProfile.setup()``, never during API request or
    startup composition. Migrations create a LOGIN NOINHERIT role without a
    password; self-host reuses the spine password so the sandbox can open as
    that role after ``DISCARD ALL`` (SET ROLE is not viable). No PostgreSQL RLS.
    """
    from rememberstack.spine.migrations.versions.p9_02_0023_query_space_roles import (  # noqa: PLC0415
        query_role_name,
    )

    url = engine.url
    database = url.database or ""
    role = query_role_name(database)
    password = url.password or ""
    # Identifiers cannot be parameterized; the role name is derived from the
    # database name the deployment already owns.
    connection.execute(
        pg_sql.SQL("ALTER ROLE {} PASSWORD {}").format(
            pg_sql.Identifier(role), pg_sql.Literal(password)
        )
    )


@dataclass(frozen=True, kw_only=True)
class EngineSettings:
    """Every value that differs between two deployments' engines (D147).

    The deployment's identity and buckets, its database, its object store
    (one credential, optionally overridden per bucket), its model-provider
    account, and its work-ledger settings (retry backoff and spend budgets).
    :meth:`from_env` is the default way to make one; a host that serves
    several deployments from one process makes one per deployment and builds
    each engine from it, so no deployment's values live in process globals.
    Model policy (which models each stage calls) and the accounts of the
    optional converter providers (OCR, image description) still come from the
    environment and are the same for every deployment a process serves. So
    does System One's account on its direct ``typesafe`` route; on the
    ``openrouter`` route (``REMEMBERSTACK_TYPESAFE_ROUTE``) System One uses
    this deployment's ``model_provider`` key, base URL and ZDR flag.
    """

    deployment: SelfHostSettings
    database: DatabaseSettings
    object_store: MinIOSettings
    model_provider: OpenRouterSettings
    work_ledger: WorkLedgerSettings
    #: Credentials for one bucket, by bucket name, where a store issues a key
    #: per bucket; every other bucket uses ``object_store``.
    object_store_by_bucket: Mapping[str, MinIOSettings] = field(default_factory=dict)

    def object_store_for(self, *, bucket: str) -> MinIOObjectStore:
        """The object store for one of this deployment's buckets."""
        return MinIOObjectStore(
            bucket=bucket,
            settings=self.object_store_by_bucket.get(bucket, self.object_store),
        )

    @classmethod
    def from_env(cls) -> Self:
        """Read one deployment's settings from the process environment."""
        return cls(
            deployment=SelfHostSettings.model_validate({}),
            database=load_database_settings(),
            object_store=MinIOSettings.model_validate({}),
            model_provider=OpenRouterSettings.model_validate({}),
            work_ledger=WorkLedgerSettings(),
        )


class SelfHostProfile:
    """Compose the continuous E/P1 pipeline and live P3 corpus.

    One profile is one deployment's context: its settings, database engines,
    stores and model provider. Nothing it composes reads another deployment's
    values, so a host may hold several profiles in one process (D147).
    """

    def __init__(
        self,
        *,
        settings: SelfHostSettings,
        engine: Engine,
        graph_engine: Engine | None = None,
        retrieval_engine: Engine | None = None,
        raw_store: MinIOObjectStore,
        artifact_store: MinIOObjectStore,
        corpusfs_store: MinIOObjectStore,
        model_provider: ModelProviderPort,
        error_telemetry: TelemetryPort | None = None,
        task_queue: TaskQueuePort | None = None,
        model_provider_settings: OpenRouterSettings | None = None,
        work_ledger_settings: WorkLedgerSettings | None = None,
        conversion_routes: Mapping[str, Converter] | None = None,
        corpus_caches: CorpusCachePurgePort | None = None,
        k_git: KGitPurgePort | None = None,
        recognition_transport: "httpx.BaseTransport | None" = None,
    ) -> None:
        """Retain one dependency graph for an API, setup, or worker process.

        ``task_queue`` announces retries and budget parks; without one the
        LISTEN/NOTIFY default (``pg_notify`` on this database) is used.
        ``model_provider_settings`` are the settings ``model_provider`` was
        built from, reported (without secrets) as model bindings; without
        them the bindings are read from the environment.
        ``work_ledger_settings`` (retry backoff, spend budgets) default to the
        environment's. ``conversion_routes`` (MIME type to converter) replace
        the routes named by ``settings.conversion_routes``, for a host that
        runs conversion elsewhere. ``recognition_transport`` carries the
        HTTP requests of the primary Jev client recognition's T4 asks (D167
        §3.2), for tests that answer them; the client itself, its checked
        route, key, ZDR preferences, wire id and metering stay the profile's.

        Fact adjudication, recognition and identity convergence share the
        profile's checked primary System One settings. The deployment's
        OpenRouter settings determine its retention policy. The primary
        route must honor that policy and have a key, and the pinned Jev
        releases must map to wire IDs. If enabled, the fact adjudication
        backup's endpoint, pricing and native key are checked here too.
        Readiness and handlers reuse the settings checked at construction.
        """
        self._settings = settings
        self._engine = engine
        self._deployment_checked = False
        self._identity_interval_s: float | None = None
        self._graph_engine = graph_engine or engine
        self._retrieval_engine = retrieval_engine or engine
        self._raw_store = raw_store
        self._artifact_store = artifact_store
        self._corpusfs_store = corpusfs_store
        self._model_provider = model_provider
        self._error_telemetry = error_telemetry
        self._task_queue = task_queue
        # Readiness keeps its historical source: explicit settings, else env.
        self._model_provider_settings = model_provider_settings
        self._work_ledger_settings = work_ledger_settings or WorkLedgerSettings()
        self._conversion_routes = conversion_routes
        if settings.meter_supplier_tariffs is not None:
            if not isinstance(model_provider, OpenRouterModelProvider):
                raise ConfigurationError(
                    "provider cost evidence requires an instrumented model binding"
                )
            uncustodied = _uncustodied_routes(routes=conversion_routes or {})
            if uncustodied:
                raise ConfigurationError(
                    "provider cost evidence requires every injected conversion"
                    " route to prove its reads and carry provider-call custody"
                    f" (D170); uncustodied: {', '.join(uncustodied)}"
                )
        self._corpus_caches = corpus_caches
        self._k_git = k_git
        self._recognition_transport = recognition_transport
        self._fact_settings = FactAdjudicationSettings.model_validate({})
        openrouter = _jev_openrouter_settings(
            model_provider=model_provider,
            model_provider_settings=model_provider_settings,
        )
        systemone_settings = TypeSafeSettings.model_validate({})
        if (
            settings.meter_supplier_tariffs is not None
            and systemone_settings.backup != "none"
        ):
            raise ConfigurationError(
                "provider cost evidence requires an instrumented Jev route"
            )
        self._systemone_backup_settings = validate_systemone_routing(
            settings=systemone_settings, openrouter=openrouter
        )
        _check_identity_systemone(settings=systemone_settings, openrouter=openrouter)
        self._systemone_settings = systemone_settings
        self._systemone_openrouter = openrouter

    def _jev_systemone_provider(self) -> SystemOnePort:
        """Build the fact adjudication client from the checked routing settings."""
        return build_systemone_provider(
            settings=self._systemone_settings,
            openrouter=self._systemone_openrouter,
            backup_settings=self._systemone_backup_settings,
        )

    def check_deployment(self) -> None:
        """Refuse to serve a database that does not hold this deployment (D182).

        Data rows carry no deployment ID, so nothing else would stop a context
        handed another deployment's database from reading and writing that
        deployment's data. The context therefore reads the ``deployments`` row
        through each engine it holds (main, graph, retrieval) once, before it
        serves its first API request or claims its first task, and raises
        :class:`DeploymentConflictError` when the row is missing or names
        another deployment. The SQL sandbox connects by name to the main
        engine's database as that database's query role, and checks every
        connection's cluster and database (:func:`_require_same_database`).
        Success is remembered for the profile's life.
        """
        if self._deployment_checked:
            return
        expected = self._settings.deployment_id
        engines = {
            id(engine): engine
            for engine in (self._engine, self._graph_engine, self._retrieval_engine)
        }
        for engine in engines.values():
            with engine.connect() as connection:
                stored = (
                    connection.execute(text("SELECT deployment_id FROM deployments"))
                    .scalars()
                    .all()
                )
            if not stored:
                raise DeploymentConflictError(
                    f"this database holds no deployment; run setup for deployment"
                    f" {expected} before serving it"
                )
            if list(stored) != [expected]:
                raise DeploymentConflictError(
                    f"this database holds deployment {stored[0]}, not {expected};"
                    " the context is connected to another deployment's database"
                )
        self._deployment_checked = True

    def identity_convergence(self) -> "IdentityConvergence":
        """The D166 identity job over the primary Jev client only (§7.3).

        The optional availability backup is never composed here: its
        probabilities are not calibrated against the identity thresholds and
        would be cached under the pinned release's key. The job asks
        ``jev_release`` through the route's wire id and stores the release
        name in the verdict key (§6); ``REMEMBERSTACK_TYPESAFE_MODEL`` stays
        fact adjudication's. A Jev outage leaves requests queued under backoff
        until Jev returns.
        """
        from rememberstack.adapters.typesafe import TypeSafeSystemOneClient
        from rememberstack.spine import EntityProfileRefresher
        from rememberstack.spine.identity_convergence import IdentityConvergence
        from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
        from rememberstack.workers import P1Settings

        embedding_model = P1Settings.model_validate({}).embedding_model
        settings = IdentityConvergenceSettings.model_validate({})
        self._identity_interval_s = settings.interval_s
        systemone = TypeSafeSystemOneClient(
            settings=self._systemone_settings, openrouter=self._systemone_openrouter
        )
        return IdentityConvergence(
            engine=self._engine,
            systemone=systemone,
            wire_model=systemone.wire_model_id(settings.jev_release),
            profile_refresher=EntityProfileRefresher(
                engine=self._engine,
                model_provider=self._model_provider,
                embedding_model=embedding_model,
                identity_interval_s=settings.interval_s,
            ),
            embedding_model=embedding_model,
            settings=settings,
        )

    def _identity_interval(self) -> float:
        """The identity cadence interval, read from the environment once.

        Every profile refresher this profile composes queues identity checks
        on this interval (D166 §3.2); reading it once keeps an invalid
        ``REMEMBERSTACK_IDENTITY_*`` value from being parsed per refresher.
        """
        if self._identity_interval_s is None:
            from rememberstack.spine.identity_convergence import (
                IdentityConvergenceSettings,
            )

            self._identity_interval_s = IdentityConvergenceSettings.model_validate(
                {}
            ).interval_s
        return self._identity_interval_s

    @classmethod
    def from_settings(
        cls,
        settings: EngineSettings,
        *,
        error_telemetry: TelemetryPort | None = None,
        task_queue: TaskQueuePort | None = None,
        engine_options: Mapping[str, Any] | None = None,
        conversion_routes: Mapping[str, Converter] | None = None,
        corpus_caches: CorpusCachePurgePort | None = None,
        k_git: KGitPurgePort | None = None,
    ) -> Self:
        """Build one deployment's engine from its explicit settings (D147).

        ``engine_options`` are extra ``sqlalchemy.create_engine`` keywords for
        the main engine, which setup, workers and API writes use (for example
        ``{"poolclass": NullPool}`` or ``{"pool_size": 8}``). The graph and
        retrieval engines keep their bounded pools; they open nothing until
        an API read uses them.
        """
        profile_settings = settings.deployment
        database_url = settings.database.sqlalchemy_url()
        return cls(
            settings=profile_settings,
            engine=sqlalchemy.create_engine(
                database_url, pool_pre_ping=True, **(engine_options or {})
            ),
            graph_engine=sqlalchemy.create_engine(
                database_url,
                pool_pre_ping=True,
                pool_size=profile_settings.graph_pool_size,
                max_overflow=0,
                pool_timeout=profile_settings.graph_pool_timeout_s,
            ),
            retrieval_engine=sqlalchemy.create_engine(
                database_url,
                pool_pre_ping=True,
                pool_size=profile_settings.retrieval_pool_size,
                max_overflow=0,
                pool_timeout=profile_settings.retrieval_pool_timeout_s,
            ),
            raw_store=settings.object_store_for(
                bucket=profile_settings.raw_bucket_name
            ),
            artifact_store=settings.object_store_for(
                bucket=profile_settings.artifacts_bucket_name
            ),
            corpusfs_store=settings.object_store_for(
                bucket=profile_settings.corpusfs_bucket_name
            ),
            model_provider=OpenRouterModelProvider(settings=settings.model_provider),
            error_telemetry=error_telemetry,
            task_queue=task_queue,
            model_provider_settings=settings.model_provider,
            work_ledger_settings=settings.work_ledger,
            conversion_routes=conversion_routes,
            corpus_caches=corpus_caches,
            k_git=k_git,
        )

    def close(self) -> None:
        """Dispose this process's explicitly owned database pool."""
        if self._graph_engine is not self._engine:
            self._graph_engine.dispose()
        if self._retrieval_engine is not self._engine:
            self._retrieval_engine.dispose()
        self._engine.dispose()

    def _reconcile_processing_layers(self) -> None:
        """D143 §3.4: write the configured layers, then seed any backfill.

        Seeding runs on every setup, so an interrupted backfill seed resumes
        on the next start; it is idempotent. P3 is sources-only and a layer
        setting alone does not rebuild it.
        """
        from rememberstack.spine.processing_layers import (  # noqa: PLC0415
            ProcessingLayerCatalog,
        )

        catalog = ProcessingLayerCatalog(engine=self._engine)
        changes = catalog.reconcile_settings(
            claims_enabled=self._settings.claims_layer,
            facts_enabled=self._settings.facts_layer,
            preserve_legacy_sources=(
                self._managed_meter_scope() is not None
                or self._settings.default_processing is not None
            ),
        )
        gaps = catalog.gap_counts()
        for change in changes:
            _logger.info(
                "processing_layers.changed layer=%s enabled=%s gaps=%s",
                change.layer.value,
                change.enabled,
                json.dumps(dict(gaps), sort_keys=True),
            )
        catalog.seed(batch_size=self._settings.layer_seed_batch_size)

    def _bring_document_bindings_current(self) -> None:
        """Bring the bindings to ``document-t0-v2`` or fail setup (D167 §3.1.2).

        Workers start only after setup succeeds. Without the current
        generation replay is off, so each repeat of a new name with no profile
        evidence would mint another entity; a failed cutover must therefore
        stop the upgrade, not degrade it. The next setup resumes the pass.
        """
        from rememberstack.spine.document_bindings import (  # noqa: PLC0415
            DocumentBindingRebuilder,
        )
        from rememberstack.spine.document_bindings import (  # noqa: PLC0415
            DocumentBindingRebuildError,
        )

        try:
            DocumentBindingRebuilder(engine=self._engine).rebuild_if_needed()
        except DocumentBindingRebuildError:
            _logger.exception(
                "document binding rebuild failed; setup stops before any worker starts",
                extra={"error_code": "document_binding_rebuild_failed"},
            )
            raise

    def setup(self) -> None:
        """Apply migrations, provision stores, bootstrap, and seed operations."""
        migration = _migration_config(
            path=self._settings.migration_config,
            database_url=self._engine.url.render_as_string(hide_password=False),
        )
        command.upgrade(config=migration, revision="head")
        self._raw_store.ensure_bucket()
        self._artifact_store.ensure_bucket()
        self._corpusfs_store.ensure_bucket()
        DeploymentBootstrapper(engine=self._engine).bootstrap_deployment(
            deployment_input=DeploymentBootstrapInput(
                deployment_id=self._settings.deployment_id,
                slug=self._settings.deployment_slug,
                name=self._settings.deployment_name,
                default_language=self._settings.default_language,
                raw_bucket=f"s3://{self._settings.raw_bucket_name}",
                artifacts_bucket=f"s3://{self._settings.artifacts_bucket_name}",
                corpusfs_bucket=f"s3://{self._settings.corpusfs_bucket_name}",
            )
        )
        self._reconcile_processing_layers()
        self._bring_document_bindings_current()
        from rememberstack.spine.section_index_backfill import (  # noqa: PLC0415
            SectionIndexBackfill,
        )

        # D140 §4.2: sections that predate section keys get their key and
        # content hashes from the stored block grids. Idempotent and model-free;
        # until it finishes, section_history reports those versions not_indexed.
        try:
            SectionIndexBackfill(
                engine=self._engine, artifact_store=self._artifact_store
            ).run()
        except Exception:  # noqa: BLE001 — setup completes; readers see not_indexed
            _logger.exception(
                "section index backfill failed; rerun setup to resume",
                extra={"error_code": "section_index_backfill_failed"},
            )
        from rememberstack.adapters.postgres_p1 import PostgresP1Index  # noqa: PLC0415
        from rememberstack.spine import EntityProfileRefresher  # noqa: PLC0415
        from rememberstack.workers import P1Settings  # noqa: PLC0415

        p1_settings = P1Settings.model_validate({})
        seed_canonical_operations(
            registry=AssuredOperationRegistry(engine=self._engine)
        )
        # Install the nineteen examples.* saved-query identities (idempotent).
        # Not an Alembic migration: deployment seed DML lives in setup/bootstrap.
        from rememberstack.spine.query_space.canonical import (  # noqa: PLC0415
            surface_manifest_hash,
        )
        from rememberstack.spine.query_space.manifest import (  # noqa: PLC0415
            build_hash_members,
        )
        from rememberstack.surfaces.query_sandbox.saved_queries import (  # noqa: PLC0415
            publish_surface_hash,
        )
        from rememberstack.surfaces.query_sandbox.saved_queries import (  # noqa: PLC0415
            seed_shipped_examples,
        )

        manifest_hash = surface_manifest_hash(build_hash_members())
        with self._engine.connect() as sa_connection:
            raw = sa_connection.connection.dbapi_connection
            assert isinstance(raw, psycopg.Connection)
            publish_surface_hash(
                connection=raw, manifest_hash=manifest_hash, actor="selfhost-setup"
            )
            seed_shipped_examples(
                connection=raw,
                deployment_id=self._settings.deployment_id,
                manifest_hash=manifest_hash,
            )
            # Deploy-time only: provision the query-role password so setup-time
            # composition can open as that role later. Never run from api().
            _provision_query_role_password(connection=raw, engine=self._engine)
            # The bootstrap work above uses the raw psycopg connection, so its
            # transaction must be committed through that same connection.
            raw.commit()
        p1_index = PostgresP1Index(
            engine=self._engine, embedding_model=p1_settings.embedding_model
        )
        p1_index.require_stored_embedding_model()
        profile_meter = SurfaceCostMeter(
            recorder=SqlSurfaceCostRecorder(engine=self._engine),
            call_site=SurfaceCallSite.PROFILE_BACKFILL,
        )
        # Publish unaffected channels first. The entity semantic channel stays
        # fail-closed until its policy-cut backfill completes successfully.
        p1_index.configure_channels(include_entity=False)
        if p1_index.entity_profile_backfill_required():
            with open_surface_scope(surface=SurfaceCostKind.OPERATION):
                EntityProfileRefresher(
                    engine=self._engine,
                    model_provider=self._model_provider,
                    embedding_model=p1_settings.embedding_model,
                    identity_interval_s=self._identity_interval(),
                ).backfill(
                    deployment_id=self._settings.deployment_id, meter=profile_meter
                )
        p1_index.configure_channels(include_entity=True)
        from rememberstack.spine.identity_convergence import (  # noqa: PLC0415
            IdentityConvergenceSettings,
        )
        from rememberstack.spine.identity_convergence import (  # noqa: PLC0415
            prepare_identity_convergence,
        )

        # D166 §9: retire the queue's identity items, re-arm stranded work and
        # seed a changed generation, after the profiles above are published.
        prepare_identity_convergence(
            engine=self._engine,
            deployment_id=self._settings.deployment_id,
            settings=IdentityConvergenceSettings.model_validate({}),
        )
        self.seed_corpus_work()
        self.seed_stored_value_reconciliation()

    def api(self, *, ingest_scope_routes: Collection[tuple[str, str]] = ()) -> FastAPI:
        """Build the existing HTTP surface over this self-host dependency graph.

        Every route reads this profile's :meth:`api_deployment` through the
        overridable ``deployment_context`` dependency (D147).
        ``ingest_scope_routes`` are a host's own routes, mounted in the
        returned app, that an ingest-scoped credential may call (see
        ``build_api``).
        """
        from rememberstack.spine.perimeter_state import PerimeterStateCatalog
        from rememberstack.surfaces import build_api
        from rememberstack.surfaces.direct_admission import AdmissionLimits
        from rememberstack.surfaces.direct_admission import DirectPathAdmission

        if self._settings.read_provider_cost_enabled and not isinstance(
            self._model_provider, OpenRouterModelProvider
        ):
            raise ConfigurationError(
                "read provider cost requires an instrumented OpenRouter binding"
            )
        trust = resolve_selfhost_perimeter_trust(
            settings=self._settings, store=PerimeterStateCatalog(engine=self._engine)
        )
        admission_limits = AdmissionLimits(
            key_per_minute=self._settings.api_admission_key_per_minute,
            key_in_flight=self._settings.api_admission_key_in_flight,
            deployment_per_minute=self._settings.api_admission_deployment_per_minute,
            deployment_in_flight=self._settings.api_admission_deployment_in_flight,
        )
        deployment = replace(
            self.api_deployment(),
            auth=resolve_selfhost_api_auth(settings=self._settings, trust=trust),
            direct_admission=(
                DirectPathAdmission(limits=admission_limits)
                if admission_limits.enabled
                else None
            ),
            spend_lease=resolve_selfhost_spend_lease(settings=self._settings),
        )
        app = build_api(
            **vars(deployment),
            ingest_body_max_bytes=self._settings.ingest_body_max_bytes,
            trusted_principal_source=self._settings.trusted_principal_source,
            browser_origins=_browser_origins(self._settings.browser_origins),
            ingest_scope_routes=ingest_scope_routes,
        )

        if trust is not None:
            attach_perimeter_trust_refresh(app=app, trust=trust)

        @app.get("/healthz", tags=["liveness"], include_in_schema=False)
        def healthz() -> dict[str, str]:
            """Prove the process can reach its authoritative PostgreSQL spine."""
            with self._engine.connect() as connection:
                connection.execute(text("SELECT 1")).scalar_one()
            return {"status": "ok"}

        from rememberstack.spine.cost_export import CostExportSettings
        from rememberstack.surfaces.cost_export_api import attach_cost_export_listener

        attach_cost_export_listener(
            app=app,
            engine=self._engine,
            deployment_id=self._settings.deployment_id,
            settings=CostExportSettings.model_validate({}),
        )
        return app

    def api_deployment(self) -> ApiDeployment:
        """This deployment's HTTP capabilities, as one request's context (D147).

        A host serving several deployments returns one of these per request
        from its override of ``deployment_context``. Its perimeter (``auth``,
        ``direct_admission``, ``spend_lease``) is empty; :meth:`api` fills it
        from settings, and a host sets its own, for example with
        ``dataclasses.replace(profile.api_deployment(), auth=...)``.
        The first call checks that the context's database holds this
        deployment (:meth:`check_deployment`), so no request is served from
        another deployment's database.
        """
        from rememberstack.adapters.postgres_p1 import PostgresP1Index
        from rememberstack.profiles.selfhost_forget import SelfHostForgetRequests
        from rememberstack.spine import DocumentCatalog
        from rememberstack.spine import DocumentInventory
        from rememberstack.spine import DocumentReferences
        from rememberstack.spine import DocumentSearch
        from rememberstack.spine import EntityProfileRefresher
        from rememberstack.spine import ForgetCatalog
        from rememberstack.spine import PipelineReadinessCatalog
        from rememberstack.spine import ReferenceCatalog
        from rememberstack.spine import SectionHistory
        from rememberstack.spine.identity_surface import IdentityAgentSurface
        from rememberstack.spine.query_space.canonical import surface_manifest_hash
        from rememberstack.spine.query_space.manifest import build_hash_members
        from rememberstack.surfaces import GraphQueries
        from rememberstack.surfaces import OperationExecutor
        from rememberstack.surfaces import OperationSurface
        from rememberstack.surfaces import QueryEngine
        from rememberstack.surfaces.http_api import ApiDeployment
        from rememberstack.surfaces.query_sandbox.audit import AuditTrail
        from rememberstack.surfaces.query_sandbox.audit import KillSwitches
        from rememberstack.surfaces.query_sandbox.executor import QuerySandboxExecutor
        from rememberstack.surfaces.query_sandbox.open_query import OpenQueryFacade
        from rememberstack.workers import P1Settings
        from rememberstack.workers.e0 import UploadIngestor

        self.check_deployment()
        # D94 has one active vector space across every P1 target.
        p1_settings = P1Settings.model_validate({})
        embedding_model = p1_settings.embedding_model
        retrieval_reads = BoundedPostgresReadPool(
            engine=self._retrieval_engine,
            max_concurrency=self._settings.retrieval_max_concurrency,
            pool_wait_seconds=self._settings.retrieval_pool_timeout_s,
        )
        search_index = PostgresP1Index(
            engine=self._engine,
            embedding_model=embedding_model,
            read_pool=retrieval_reads,
        )
        # One admission + audit authority for open SQL.
        kill_switches = KillSwitches()
        audit_trail = AuditTrail()
        query_role_connect = _query_role_connect_factory(
            engine=self._engine,
            host=self._settings.query_role_host,
            port=self._settings.query_role_port,
            sslmode=self._settings.query_role_sslmode,
            sslrootcert=self._settings.query_role_sslrootcert,
        )
        surface_cost = SqlSurfaceCostRecorder(engine=self._engine)
        embed_query = partial(
            selfhost_embed_query,
            model_provider=self._model_provider,
            embedding_model=embedding_model,
            surface_cost=surface_cost,
        )

        query_engine = QueryEngine(
            engine=self._engine,
            search_index=search_index,
            model_provider=self._model_provider,
            embedding_model=embedding_model,
            fact_read_pool=retrieval_reads,
            database_budget_seconds=self._settings.retrieval_database_budget_s,
            surface_cost=surface_cost,
        )
        from rememberstack.spine.processing_layers import (  # noqa: PLC0415
            ProcessingLayerCatalog,
        )

        sql_executor = QuerySandboxExecutor(
            deployment_id=self._settings.deployment_id,
            connect=query_role_connect,
            search=search_index,
            embed=embed_query,
            kill_switches=kill_switches,
            audit=audit_trail,
            layers=ProcessingLayerCatalog(engine=self._engine),
        )
        manifest_hash = surface_manifest_hash(build_hash_members())
        open_query = OpenQueryFacade(
            deployment_id=self._settings.deployment_id,
            sql=sql_executor,
            saved_queries=_SelfHostSavedQueryReads(
                engine=self._engine,
                deployment_id=self._settings.deployment_id,
                manifest_hash=manifest_hash,
            ),
        )
        graph_queries = GraphQueries(
            engine=self._graph_engine,
            deployment_id=self._settings.deployment_id,
            work_mem_kib=self._settings.graph_work_mem_kib,
            max_concurrency=self._settings.graph_max_concurrency,
            pool_wait_seconds=self._settings.graph_pool_timeout_s,
        )
        return ApiDeployment(
            engine=query_engine,
            deployment_id=self._settings.deployment_id,
            processing_layers=ProcessingLayerCatalog(engine=self._engine),
            surface=OperationSurface(
                registry=AssuredOperationRegistry(engine=self._engine),
                executor=OperationExecutor(
                    query_engine=query_engine, graph_queries=graph_queries
                ),
                deployment_id=self._settings.deployment_id,
            ),
            open_query=open_query,
            ingest=UploadIngestor(
                catalog=DocumentCatalog(engine=self._engine),
                raw_store=self._raw_store,
                admission=ForgetCatalog(engine=self._engine),
                meter_scope=self._managed_meter_scope(),
                # The OCR provider is optional; only composed routes are routable.
                routable_mimes=frozenset(self._conversion_route_table()),
                default_processing=self._settings.default_processing,
            ),
            pipeline_readiness=PipelineReadinessCatalog(
                engine=self._engine,
                expected_components=_expected_components(),
                model_bindings=self._model_bindings(),
                build_revision=_build_revision(),
            ),
            documents=DocumentInventory(engine=self._engine),
            document_search=DocumentSearch(engine=self._engine),
            section_history=SectionHistory(engine=self._engine),
            references=ReferenceCatalog(
                engine=self._engine, artifact_store=self._artifact_store
            ),
            document_references=DocumentReferences(engine=self._engine),
            archive=_SelfHostDocumentArchive(
                engine=self._engine,
                model_provider=self._model_provider,
                embedding_model=embedding_model,
                identity_interval_s=self._identity_interval(),
                publisher=self.corpus_publisher(),
            ),
            forget=SelfHostForgetRequests(engine=self._engine),
            effective_time=EffectiveTimeCatalog(engine=self._engine),
            tags=TagCatalog(engine=self._engine),
            identity=IdentityAgentSurface(
                engine=self._engine,
                profile_refresher=EntityProfileRefresher(
                    engine=self._engine,
                    model_provider=self._model_provider,
                    embedding_model=embedding_model,
                    identity_interval_s=self._identity_interval(),
                ),
                identity_interval_s=self._identity_interval(),
            ),
            graph=graph_queries,
            task_queue=self._task_queue,
            build_info=_BuildInfo(
                engine=self._engine, model_bindings=self._model_bindings()
            ),
        )

    def _model_bindings(self) -> dict[str, str]:
        """This deployment's non-secret model bindings."""
        return _model_bindings(
            openrouter=self._model_provider_settings,
            systemone=self._systemone_settings,
            backup_settings=self._systemone_backup_settings,
        )

    def _managed_meter_scope(self):  # noqa: ANN202
        """Return the fleet-authored commercial scope, or None for OSS self-host."""
        if self._settings.meter_ingest_url is None:
            return None
        from rememberstack.core.managed_tokens import processed_input_tokens
        from rememberstack.model import ManagedMeterScope

        assert self._settings.meter_org_id is not None
        assert self._settings.meter_project_id is not None
        assert self._settings.meter_identity_key is not None
        if self._settings.meter_pdf_token_profile is not None:
            # Verify the bundled encoder before an approved PDF can spend on OCR.
            processed_input_tokens(sections=())
        return ManagedMeterScope(
            org_id=self._settings.meter_org_id,
            project_id=self._settings.meter_project_id,
            identity_key=self._settings.meter_identity_key,
            pdf_token_profile=self._settings.meter_pdf_token_profile,
            provider_cost_tariffs=self._settings.meter_supplier_tariffs,
            provider_dispatch_profile=self._provider_dispatch_profile(),
            default_processing=self._settings.default_processing,
            allow_storage_only=self._settings.meter_storage_only_enabled,
        )

    def _provider_dispatch_profile(self) -> str | None:
        """Pin the non-secret paid request settings used by the composed workers."""
        if self._settings.meter_supplier_tariffs is None:
            return None
        from rememberstack.adapters.converters.mistral_ocr import MistralOcrSettings
        from rememberstack.workers import E1Settings
        from rememberstack.workers import E2Settings
        from rememberstack.workers import E3Settings
        from rememberstack.workers import P1Settings
        from rememberstack.workers import RoleSettings
        from rememberstack.workers import SkeletonCheckSettings
        from rememberstack.workers import StructurerSettings
        from rememberstack.workers import SummarySettings

        assert isinstance(self._model_provider, OpenRouterModelProvider)
        settings = (
            self._model_provider._settings,  # noqa: SLF001 - use the actual adapter binding
            MistralOcrSettings(api_key=SecretStr("profile-fingerprint")),
            self._systemone_settings,
            self._fact_settings,
            self._work_ledger_settings,
            E1Settings(),
            E2Settings(),
            E3Settings(),
            P1Settings(),
            RoleSettings(),
            SkeletonCheckSettings(),
            StructurerSettings(),
            SummarySettings(),
        )
        pins: dict[str, object] = {
            type(binding).__name__: binding.model_dump(
                mode="json", exclude={"api_key", "invalid_completion_capture_dir"}
            )
            for binding in settings
            if binding is not None
        }
        pins["components"] = _expected_components()
        return hashlib.sha256(
            json.dumps(
                pins, sort_keys=True, separators=(",", ":"), ensure_ascii=True
            ).encode("ascii")
        ).hexdigest()

    def meter_catalog(self):  # noqa: ANN202
        """Compose the durable local outbox with its authenticated CP adapter."""
        from rememberstack.adapters.selfhost import ControlPlaneMeterReceipts
        from rememberstack.spine import ManagedMeterCatalog
        from rememberstack.spine import PipelineReadinessCatalog

        settings = self._settings
        if settings.meter_ingest_url is None or settings.meter_ingest_token is None:
            raise RuntimeError("managed metering is not configured")
        receipts = ControlPlaneMeterReceipts(
            base_url=settings.meter_ingest_url,
            token=settings.meter_ingest_token,
            timeout_s=settings.meter_receipt_timeout_s,
        )
        return ManagedMeterCatalog(
            engine=self._engine,
            deployment_id=settings.deployment_id,
            receipts=receipts,
            deliver_provider_cost=lambda evidence: receipts.acknowledge_provider_cost(
                evidence=evidence
            ),
            readiness=PipelineReadinessCatalog(
                engine=self._engine,
                expected_components=_expected_components(),
                model_bindings=self._model_bindings(),
                build_revision=_build_revision(),
            ),
        )

    def run_meter_receipts(self, *, once: bool = False, limit: int = 100) -> None:
        """Replay receipt outboxes continuously, or execute one bounded pass.

        The receipts name this context's deployment, so the context checks
        first that its database holds it (:meth:`check_deployment`).
        """
        self.check_deployment()
        catalog = self.meter_catalog()
        while True:
            result = catalog.drain_once(limit=limit)
            _logger.info(
                "managed meter drain measurements_accepted=%s parked=%s "
                "outcomes_created=%s outcomes_accepted=%s costs_accepted=%s",
                result.measurements_accepted,
                result.measurements_parked,
                result.outcomes_created,
                result.outcomes_accepted,
                result.costs_accepted,
            )
            if once:
                return
            time.sleep(self._settings.meter_receipt_poll_s)

    def worker_loop(self, *, worker_class: str, concurrency: int) -> SelfHostWorkerLoop:
        """Build one worker class's LISTEN/NOTIFY loop over all of its stages (D146).

        The context checks that its database holds this deployment first
        (:meth:`check_deployment`).
        """
        from rememberstack.adapters.selfhost import SelfHostWorkerLoop
        from rememberstack.adapters.selfhost import TokenBucket
        from rememberstack.spine import WorkLedger

        self.check_deployment()
        stages = WORKER_CLASSES[worker_class]
        return SelfHostWorkerLoop(
            worker=self._worker(stages=stages),
            ledger=WorkLedger(engine=self._engine, settings=self._work_ledger_settings),
            stages=stages,
            bucket=TokenBucket(
                rate_per_s=self._settings.worker_rate_per_s,
                capacity=self._settings.worker_burst,
            ),
            database_url=self._engine.url.set(drivername="postgresql").render_as_string(
                hide_password=False
            ),
            fallback_poll_s=self._settings.worker_fallback_poll_s,
            concurrency=concurrency,
        )

    def run_task(self, *, processing_id: UUID) -> RunResult:
        """Claim and run one named task of this deployment, if it is due (D147).

        The context first checks, once, that its database holds this
        deployment (:meth:`check_deployment`, D182), so a host that hands it
        another deployment's database gets an error, not that deployment's
        work. The task's route is then read from the database. A row that is
        gone, not due, or already claimed elsewhere answers ``no_work``. Work
        the task creates (its stage's successors) is announced through the
        context's task queue once the task has finished; see
        :mod:`rememberstack.spine.new_work`.
        """
        from rememberstack.model import RunResultOutcome
        from rememberstack.spine import WorkLedger
        from rememberstack.spine.new_work import announce_new_work
        from rememberstack.spine.new_work import collect_new_work
        from rememberstack.workers import RunResult

        self.check_deployment()
        ledger = WorkLedger(engine=self._engine, settings=self._work_ledger_settings)
        route = ledger.route_of(processing_id=processing_id)
        if route is None:
            return RunResult(processing_id=None, outcome=RunResultOutcome.NO_WORK)
        if route.stage not in _SUPPORTED_WORKER_STAGES:
            raise ValueError(
                f"the self-host profile has no handler for stage {route.stage}"
            )
        with collect_new_work() as created:
            result = self._worker(stages=(route.stage,)).run_one(
                stage=route.stage, lane=route.lane, processing_id=processing_id
            )
        announce_new_work(queue=self._queue(ledger=ledger), work=created)
        return result

    def _conversion_route_table(self) -> Mapping[str, Converter]:
        """The context's conversion routes, or those its settings name."""
        if self._conversion_routes is not None:
            return self._conversion_routes
        from rememberstack.adapters.converters import build_conversion_routes

        pdf_profile = self._settings.meter_pdf_token_profile
        route_names = self._settings.conversion_routes
        if pdf_profile is not None:
            route_names = {
                mime: "card"
                if mime.startswith(("image/", "audio/", "video/"))
                else route
                for mime, route in route_names.items()
            }
        return build_conversion_routes(
            route_names=route_names, managed_pdf_profile=pdf_profile
        )

    def _queue(self, *, ledger: WorkLedger) -> TaskQueuePort:
        """The context's task queue, or the ``pg_notify`` shell."""
        from rememberstack.adapters.selfhost import SelfHostTaskQueue

        return self._task_queue or SelfHostTaskQueue(ledger=ledger)

    def _worker(self, *, stages: tuple[PipelineStage, ...]) -> Worker:
        """The claim-and-run boundary for some stages over this deployment's ledger."""
        from rememberstack.adapters.selfhost import FanoutTelemetry
        from rememberstack.adapters.selfhost import JsonLineTelemetry
        from rememberstack.spine import WorkLedger
        from rememberstack.spine.provider_cost import dispatch_for_work
        from rememberstack.workers import HandlerRegistry
        from rememberstack.workers import Worker

        registry = HandlerRegistry()
        for stage in stages:
            registry.register(stage=stage, handler=self._handler(stage=stage))
        ledger = WorkLedger(engine=self._engine, settings=self._work_ledger_settings)
        local_telemetry = JsonLineTelemetry()
        telemetry = (
            local_telemetry
            if self._error_telemetry is None
            else FanoutTelemetry(sinks=(local_telemetry, self._error_telemetry))
        )
        dispatch_profile = self._provider_dispatch_profile()
        return Worker(
            ledger=ledger,
            registry=registry,
            deployment_id=self._settings.deployment_id,
            queue=self._queue(ledger=ledger),
            telemetry=telemetry,
            provider_dispatch=lambda work: dispatch_for_work(
                engine=self._engine,
                work=work,
                enabled=(
                    self._settings.meter_receipt_version == "v4"
                    and self._settings.meter_supplier_tariffs is not None
                ),
                dispatch_profile=dispatch_profile,
            ),
        )

    def run_worker(self, *, worker_class: str, concurrency: int) -> None:
        """Run one worker class until stopped or failed."""
        loop = self.worker_loop(worker_class=worker_class, concurrency=concurrency)
        while True:
            loop.run_for(duration_s=self._settings.worker_session_s)

    def corpus_publisher(self):  # noqa: ANN202
        """One live corpus over this context's explicitly selected stores."""
        from rememberstack.spine.corpus_export import CorpusReaderCatalog
        from rememberstack.spine.corpus_publication import CorpusPublicationCatalog
        from rememberstack.workers.corpus_publication import CorpusPublisher

        return CorpusPublisher(
            deployment_id=self._settings.deployment_id,
            catalog=CorpusPublicationCatalog(engine=self._engine),
            readers=CorpusReaderCatalog(engine=self._engine),
            raw_store=self._raw_store,
            artifact_store=self._artifact_store,
            corpus_store=self._corpusfs_store,
        )

    def seed_stored_value_reconciliation(self) -> None:
        """Seed the next daily stored-value reconciliation runs (D181 §8)."""
        from rememberstack.spine import WorkLedger
        from rememberstack.spine.new_work import announce_new_work
        from rememberstack.spine.new_work import collect_new_work
        from rememberstack.spine.stored_values import StoredValueReconciler

        with collect_new_work() as created:
            StoredValueReconciler(
                engine=self._engine, deployment_id=self._settings.deployment_id
            ).schedule()
        announce_new_work(
            queue=self._queue(
                ledger=WorkLedger(
                    engine=self._engine, settings=self._work_ledger_settings
                )
            ),
            work=created,
        )

    def seed_corpus_work(self) -> None:
        """Seed current-policy publication and the next ordinary delayed verify."""
        from rememberstack.spine import WorkLedger
        from rememberstack.spine.corpus_publication import CorpusPublicationCatalog
        from rememberstack.spine.new_work import announce_new_work
        from rememberstack.spine.new_work import collect_new_work

        catalog = CorpusPublicationCatalog(engine=self._engine)
        with collect_new_work() as created:
            catalog.seed_current_policy()
            catalog.schedule_verification(
                deployment_id=self._settings.deployment_id,
                interval_s=self._settings.corpus_verify_interval_s,
            )
        announce_new_work(
            queue=self._queue(
                ledger=WorkLedger(
                    engine=self._engine, settings=self._work_ledger_settings
                )
            ),
            work=created,
        )

    def forget(self):  # noqa: ANN202
        """The D159 forget entry point and sweep worker over this context's stores."""
        from rememberstack.profiles.selfhost_forget import SelfHostForget
        from rememberstack.workers import P1Settings

        return SelfHostForget.from_stores(
            engine=self._engine,
            deployment_id=self._settings.deployment_id,
            model_provider=self._model_provider,
            embedding_model=P1Settings().embedding_model,
            identity_interval_s=self._identity_interval(),
            object_purgers=(self._raw_store, self._artifact_store),
            corpus_store=self._corpusfs_store,
            publisher=self.corpus_publisher(),
            caches=self._corpus_caches,
            k_git=self._k_git,
            quiet_period_s=self._settings.forget_quiet_period_s,
        )

    def run_projection(self, *, plane: str) -> dict[str, object]:
        """Reconcile the live P3 tree, verifying even matching publication markers."""
        if plane != "p3":
            raise ValueError(f"unknown projection plane {plane!r}")
        self.check_deployment()
        return {"p3": self.corpus_publisher().reconcile(verify=True)}

    def _handler(self, *, stage: PipelineStage) -> StageHandler:
        """Compose the handler of one implemented stage."""
        from rememberstack.spine.corpus_publication import CorpusPublicationCatalog
        from rememberstack.workers.corpus_publication import PublishCorpusHandler
        from rememberstack.workers.corpus_publication import ReconcileCorpusHandler

        if stage is PipelineStage.PUBLISH_CORPUS:
            return PublishCorpusHandler(publisher=self.corpus_publisher())
        if stage is PipelineStage.RECONCILE_CORPUS:
            return ReconcileCorpusHandler(
                publisher=self.corpus_publisher(),
                catalog=CorpusPublicationCatalog(engine=self._engine),
                interval_s=self._settings.corpus_verify_interval_s,
            )
        if stage is PipelineStage.FORGET:
            return self.forget().handler
        if stage is PipelineStage.CONVERGE_IDENTITIES:
            from rememberstack.workers import ConvergeIdentitiesHandler

            return ConvergeIdentitiesHandler(
                build=self.identity_convergence,
                deployment_id=self._settings.deployment_id,
            )
        if stage is PipelineStage.RECONCILE_STORED_VALUES:
            from rememberstack.spine.stored_values import StoredValueReconciler
            from rememberstack.workers.stored_values import ReconcileStoredValuesHandler

            return ReconcileStoredValuesHandler(
                reconciler=StoredValueReconciler(
                    engine=self._engine, deployment_id=self._settings.deployment_id
                )
            )
        if stage is PipelineStage.DISCARD_OBJECT:
            from rememberstack.spine import DocumentCatalog
            from rememberstack.workers.discard import DiscardObjectHandler

            return DiscardObjectHandler(
                catalog=DocumentCatalog(engine=self._engine), raw_store=self._raw_store
            )
        from rememberstack.adapters.postgres_p1 import PostgresP1Index
        from rememberstack.core import chunker_version
        from rememberstack.core import ChunkerParams
        from rememberstack.core import ConversionRouter
        from rememberstack.model import ResolverConfig
        from rememberstack.spine import CascadeResolver
        from rememberstack.spine import ChunkCatalog
        from rememberstack.spine import ClaimCatalog
        from rememberstack.spine import DocumentCatalog
        from rememberstack.spine import EntityProfileRefresher
        from rememberstack.spine import EntityRegistry
        from rememberstack.spine import FactCatalog
        from rememberstack.spine import LifecycleCatalog
        from rememberstack.spine import ReferenceCatalog
        from rememberstack.spine import RESOLVER_VERSION
        from rememberstack.spine import ReviewQueue
        from rememberstack.spine import SupersessionAdjudicator
        from rememberstack.workers import AdjudicateObservationsHandler
        from rememberstack.workers import AdjudicateSupersessionHandler
        from rememberstack.workers import ChunkHandler
        from rememberstack.workers import ConvertHandler
        from rememberstack.workers import CrossrefHandler
        from rememberstack.workers import E1Settings
        from rememberstack.workers import E2Settings
        from rememberstack.workers import E3Settings
        from rememberstack.workers import EmbedChunksHandler
        from rememberstack.workers import EmbedClaimsHandler
        from rememberstack.workers import ExtractClaimsHandler
        from rememberstack.workers import FactWindowReviewHandler
        from rememberstack.workers import LabelFactsHandler
        from rememberstack.workers import NormalizeRelationsHandler
        from rememberstack.workers import P1Settings
        from rememberstack.workers import ReconcileHandler
        from rememberstack.workers import RoleSettings
        from rememberstack.workers import SkeletonCheckSettings
        from rememberstack.workers import StructureHandler
        from rememberstack.workers import StructurerSettings
        from rememberstack.workers import SummarySettings

        documents = DocumentCatalog(engine=self._engine)
        chunks = ChunkCatalog(engine=self._engine)
        claims = ClaimCatalog(engine=self._engine)
        facts = FactCatalog(engine=self._engine)

        p1_settings = P1Settings.model_validate({})
        profile_refresher = EntityProfileRefresher(
            engine=self._engine,
            model_provider=self._model_provider,
            embedding_model=p1_settings.embedding_model,
            identity_interval_s=self._identity_interval(),
        )
        index = PostgresP1Index(
            engine=self._engine, embedding_model=p1_settings.embedding_model
        )
        params = ChunkerParams()
        chunk_generation = chunker_version(params=params)
        if stage is PipelineStage.CONVERT:
            return ConvertHandler(
                deployment_id=self._settings.deployment_id,
                catalog=documents,
                raw_store=self._raw_store,
                artifact_store=self._artifact_store,
                router=ConversionRouter(routes=dict(self._conversion_route_table())),
                meter_scope=self._managed_meter_scope(),
            )
        if stage is PipelineStage.STRUCTURE:
            return StructureHandler(
                catalog=documents,
                artifact_store=self._artifact_store,
                model_provider=self._model_provider,
                settings=StructurerSettings.model_validate({}),
                check_settings=SkeletonCheckSettings.model_validate({}),
                role_settings=RoleSettings.model_validate({}),
                summary_settings=SummarySettings.model_validate({}),
            )
        if stage is PipelineStage.CROSSREF:
            return CrossrefHandler(
                references=ReferenceCatalog(
                    engine=self._engine, artifact_store=self._artifact_store
                )
            )
        if stage is PipelineStage.REVIEW_FACT_WINDOWS:
            from rememberstack.spine.fact_window_review import FactWindowReviewer

            return FactWindowReviewHandler(
                engine=self._engine,
                reviewer=FactWindowReviewer(
                    engine=self._engine,
                    model_provider=self._model_provider,
                    model=E3Settings().normalize_model,
                    settings=self._fact_settings,
                ),
            )
        hosted_embedding = isinstance(
            self._model_provider, OpenRouterModelProvider
        ) and self._model_provider.uses_hosted_embedding_ceiling(
            model=p1_settings.embedding_model
        )
        if stage is PipelineStage.CHUNK:
            return ChunkHandler(
                catalog=chunks,
                artifact_store=self._artifact_store,
                params=params,
                hosted_embedding=hosted_embedding,
            )
        if stage is PipelineStage.EMBED_CHUNK:
            return EmbedChunksHandler(
                catalog=chunks,
                artifact_store=self._artifact_store,
                model_provider=self._model_provider,
                chunk_index=index,
                settings=E1Settings.model_validate({}),
                embedding_model=p1_settings.embedding_model,
                params=params,
                hosted_embedding=hosted_embedding,
                lexical_only_cards=self._settings.meter_pdf_token_profile is not None,
            )
        if stage in (PipelineStage.EXTRACT_CLAIMS, PipelineStage.GROUND_CLAIMS):
            return ExtractClaimsHandler(
                catalog=claims,
                chunk_catalog=chunks,
                artifact_store=self._artifact_store,
                model_provider=self._model_provider,
                settings=E2Settings.model_validate({}),
                chunker_version=chunk_generation,
            )
        if stage is PipelineStage.NORMALIZE_RELATIONS:
            import httpx

            from rememberstack.adapters.typesafe import TypeSafeSystemOneClient

            resolver_config = ResolverConfig(resolver_version=RESOLVER_VERSION)
            # D167 §3.2: recognition asks the primary Jev route only; the
            # availability backup is never composed for it.
            recognition = TypeSafeSystemOneClient(
                settings=self._systemone_settings,
                openrouter=self._systemone_openrouter,
                client=None
                if self._recognition_transport is None
                else httpx.Client(
                    transport=self._recognition_transport,
                    timeout=self._systemone_settings.timeout_s,
                ),
            )
            return NormalizeRelationsHandler(
                deployment_id=self._settings.deployment_id,
                claim_catalog=claims,
                chunk_catalog=chunks,
                registry=EntityRegistry(engine=self._engine),
                resolver=CascadeResolver(
                    engine=self._engine,
                    model_provider=self._model_provider,
                    systemone=recognition,
                    wire_model=jev_wire_model_id(
                        release=resolver_config.t4_release,
                        route=self._systemone_settings.route,
                    ),
                    config=resolver_config,
                    embedding_model=p1_settings.embedding_model,
                ),
                facts=facts,
                observation_adjudicator=FactAdjudicator(
                    engine=self._engine,
                    systemone_provider=self._jev_systemone_provider(),
                    settings=self._fact_settings,
                ),
                profile_refresher=profile_refresher,
                model_provider=self._model_provider,
                settings=E3Settings.model_validate({}),
                chunker_version=chunk_generation,
            )
        if stage is PipelineStage.ADJUDICATE_OBSERVATIONS:
            return AdjudicateObservationsHandler(
                deployment_id=self._settings.deployment_id,
                facts=facts,
                observation_adjudicator=FactAdjudicator(
                    engine=self._engine,
                    systemone_provider=self._jev_systemone_provider(),
                    settings=self._fact_settings,
                ),
                profile_refresher=profile_refresher,
                chunk_catalog=chunks,
                claim_catalog=claims,
                chunker_version=chunk_generation,
            )
        if stage is PipelineStage.ADJUDICATE_SUPERSESSION:
            return AdjudicateSupersessionHandler(
                deployment_id=self._settings.deployment_id,
                adjudicator=SupersessionAdjudicator(
                    engine=self._engine, model_provider=self._model_provider
                ),
                profile_refresher=profile_refresher,
                facts=facts,
                chunk_catalog=chunks,
                claim_catalog=claims,
                chunker_version=chunk_generation,
            )
        if stage is PipelineStage.EMBED_CLAIM:
            return EmbedClaimsHandler(
                claim_catalog=claims,
                chunk_catalog=chunks,
                model_provider=self._model_provider,
                claim_index=index,
                settings=p1_settings,
                chunker_version=chunk_generation,
            )
        if stage is PipelineStage.RECONCILE:
            return ReconcileHandler(
                deployment_id=self._settings.deployment_id,
                catalog=LifecycleCatalog(engine=self._engine),
                review_queue=ReviewQueue(
                    engine=self._engine, profile_refresher=profile_refresher
                ),
                profile_refresher=profile_refresher,
                chunker_version=chunk_generation,
            )
        if stage is PipelineStage.LABEL_RELATION:
            return LabelFactsHandler(
                deployment_id=self._settings.deployment_id,
                facts=facts,
                model_provider=self._model_provider,
                fact_index=index,
                settings=p1_settings,
                profile_refresher=profile_refresher,
            )
        raise ValueError(f"the self-host profile has no handler for stage {stage}")


def run_task(context: SelfHostProfile, processing_id: UUID) -> RunResult:
    """Run one claimed task of ``context``'s deployment (D147).

    ``context`` is the deployment's profile, built from its own
    :class:`EngineSettings`; the outcome is the worker's typed result.
    """
    return context.run_task(processing_id=processing_id)


def create_api() -> FastAPI:
    """Uvicorn factory that initializes process-global API error tracking.

    The API process has no worker telemetry fanout, so the returned Sentry sink
    is intentionally unused after its process-global SDK initialization.
    """
    settings = EngineSettings.from_env()
    _initialize_error_tracking(
        command="api", deployment_slug=settings.deployment.deployment_slug
    )
    return SelfHostProfile.from_settings(settings).api()


def main(argv: list[str] | None = None) -> int:
    """Run setup, API, ordinary workers or live corpus reconciliation."""
    parser = argparse.ArgumentParser(description="rememberstack self-host profile")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("setup", help="migrate and bootstrap the deployment")
    subparsers.add_parser("api", help="serve the deployment HTTP API")
    worker = subparsers.add_parser("worker", help="run every stage of one worker class")
    worker.add_argument(
        "--class", dest="worker_class", choices=tuple(WORKER_CLASSES), required=True
    )
    worker.add_argument(
        "--concurrency",
        type=_positive_int,
        help="tasks in flight (default: 1 for convert, 20 for llm)",
    )
    meter = subparsers.add_parser(
        "meter-receipts", help="replay managed ingest measurement/outcome receipts"
    )
    meter.add_argument("--once", action="store_true")
    meter.add_argument("--limit", type=int, default=100)
    projection = subparsers.add_parser(
        "project", help="verify and reconcile the live corpus once"
    )
    projection.add_argument("--plane", choices=("p3",), required=True)
    args = parser.parse_args(argv)
    settings = SelfHostSettings.model_validate({})
    if args.command == "api":
        import uvicorn

        uvicorn.run(
            create_api(),
            host=settings.api_host,
            port=settings.api_port,
            access_log=True,
        )
        return 0
    error_telemetry = _initialize_error_tracking(
        command=args.command, deployment_slug=settings.deployment_slug
    )
    concurrency = (
        (args.concurrency or DEFAULT_WORKER_CONCURRENCY[args.worker_class])
        if args.command == "worker"
        else 0
    )
    profile = SelfHostProfile.from_settings(
        EngineSettings.from_env(),
        error_telemetry=error_telemetry,
        engine_options=_worker_pool(concurrency=concurrency) if concurrency else None,
    )
    try:
        if args.command == "setup":
            profile.setup()
            return 0
        if args.command == "project":
            print(profile.run_projection(plane=args.plane))
            return 0
        if args.command == "meter-receipts":
            profile.run_meter_receipts(once=args.once, limit=args.limit)
            return 0
        profile.run_worker(worker_class=args.worker_class, concurrency=concurrency)
        return 0
    finally:
        profile.close()


def _initialize_error_tracking(
    *, command: str, deployment_slug: str
) -> TelemetryPort | None:
    """Initialize the optional Sentry sink only for long-lived profile entrypoints."""
    if command not in {"api", "setup", "worker", "meter-receipts"}:
        return None
    settings = SentrySettings.model_validate({})
    dsn = settings.configured_dsn()
    if dsn is None:
        return None
    from rememberstack.adapters.sentry import initialize_sentry

    environment = (settings.environment or "").strip() or deployment_slug
    return initialize_sentry(
        dsn=dsn, environment=environment, sample_rate=settings.sample_rate
    )


def _worker_pool(*, concurrency: int) -> dict[str, Any]:
    """A worker's main pool: every in-flight task may hold two connections.

    One code path nests a read inside a transaction, and lease renewals and
    the reaper need a few more, so SQLAlchemy's fixed 5 + 10 would not do.
    """
    return {"pool_size": concurrency + 2, "max_overflow": concurrency}


def _positive_int(value: str) -> int:
    """Parse a strictly positive integer command-line value."""
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _expected_components() -> dict[PipelineStage, str]:
    """The per-version continuous generations composed by this profile.

    The ``crossref`` worker is composed but not listed: its work is one job per
    supplied reference generation (D140 §6.3), not one per version, so a
    version without references has none and pipeline readiness never waits
    for it. ``review_fact_windows`` is likewise per lineage and per fact
    (D140 §8.2), queued only for lineages with declared periods.
    """
    from rememberstack.spine import ADJUDICATOR_VERSION
    from rememberstack.workers import E0_CONVERT_VERSION
    from rememberstack.workers import E0_STRUCTURE_VERSION
    from rememberstack.workers import E1_CHUNK_VERSION
    from rememberstack.workers import E1_EMBED_VERSION
    from rememberstack.workers import E2_EXTRACTOR_VERSION
    from rememberstack.workers import E3_NORMALIZER_VERSION
    from rememberstack.workers import P1_EMBED_CLAIMS_VERSION
    from rememberstack.workers import RECONCILE_VERSION
    from rememberstack.workers.p1 import label_relation_component_version
    from rememberstack.workers.p1 import P1Settings

    return {
        PipelineStage.CONVERT: E0_CONVERT_VERSION,
        PipelineStage.STRUCTURE: E0_STRUCTURE_VERSION,
        PipelineStage.CHUNK: E1_CHUNK_VERSION,
        PipelineStage.EMBED_CHUNK: E1_EMBED_VERSION,
        PipelineStage.EXTRACT_CLAIMS: E2_EXTRACTOR_VERSION,
        PipelineStage.GROUND_CLAIMS: E2_EXTRACTOR_VERSION,
        PipelineStage.NORMALIZE_RELATIONS: E3_NORMALIZER_VERSION,
        PipelineStage.ADJUDICATE_OBSERVATIONS: active_flush_version(),
        PipelineStage.ADJUDICATE_SUPERSESSION: ADJUDICATOR_VERSION,
        PipelineStage.EMBED_CLAIM: P1_EMBED_CLAIMS_VERSION,
        PipelineStage.RECONCILE: RECONCILE_VERSION,
        PipelineStage.LABEL_RELATION: label_relation_component_version(
            embedding_model=P1Settings().embedding_model
        ),
    }


class _SelfHostDocumentArchive:
    """Serve archive and unarchive (D159) over this profile's spine.

    The archive (or its undo) and the currency cascade commit with durable
    corpus retry work. Corpus removal (or republication) and navigation repair
    must succeed before the surface returns. The one model call either can make
    is entity-profile re-embedding afterwards, recorded on the surface cost
    ledger under its own call site rather than disappearing.
    """

    def __init__(
        self,
        *,
        engine: Engine,
        model_provider: ModelProviderPort,
        embedding_model: str,
        identity_interval_s: float,
        publisher: CorpusPublisher,
    ) -> None:
        """Compose the archiver and the profile projection it touches."""
        from rememberstack.spine import EntityProfileRefresher
        from rememberstack.workers import DocumentArchiver

        self._engine = engine
        self._publisher = publisher
        self._archiver = DocumentArchiver(
            engine=engine,
            profile_refresher=EntityProfileRefresher(
                engine=engine,
                model_provider=model_provider,
                embedding_model=embedding_model,
                identity_interval_s=identity_interval_s,
            ),
        )

    def archive_document(self, *, deployment_id: UUID, doc_id: UUID) -> DocumentArchive:
        """Archive one lineage with metered, best-effort profile refresh."""
        with open_surface_scope(surface=SurfaceCostKind.OPERATION):
            result = self._archiver.archive_document(
                deployment_id=deployment_id,
                doc_id=doc_id,
                meter=self._meter(call_site=SurfaceCallSite.PROFILE_ARCHIVE),
            )
            self._publish(doc_id=doc_id)
            return result

    def unarchive_document(
        self, *, deployment_id: UUID, doc_id: UUID
    ) -> DocumentUnarchive:
        """Unarchive one lineage with metered, best-effort profile refresh."""
        with open_surface_scope(surface=SurfaceCostKind.OPERATION):
            result = self._archiver.unarchive_document(
                deployment_id=deployment_id,
                doc_id=doc_id,
                meter=self._meter(call_site=SurfaceCallSite.PROFILE_UNARCHIVE),
            )
            self._publish(doc_id=doc_id)
            return result

    def _meter(self, *, call_site: SurfaceCallSite) -> SurfaceCostMeter:
        """The surface cost meter for this call's profile refresh."""
        return SurfaceCostMeter(
            recorder=SqlSurfaceCostRecorder(engine=self._engine), call_site=call_site
        )

    def _publish(self, *, doc_id: UUID) -> None:
        """Bring the corpus filesystem in line before answering (D155).

        The transaction retained ordinary retry work, so a failure here leaves
        nothing stranded.
        """
        try:
            published = self._publisher.publish_corpus(doc_id=doc_id)
        except ObjectStoreUnavailableError as error:  # error-contract: raised later
            # The in-process caller may log this traceback.
            failure = ObjectStoreUnavailableError(
                operation=error.operation,
                cause_type=error.cause_type,
                provider_code=error.provider_code,
                provider_status_code=error.provider_status_code,
            )
        except Exception as error:  # error-contract: raised later
            # The server logs uncaught failures. A provider message or corpus
            # integrity error can include the document's filename.
            failure = RuntimeError(
                "Corpus publication failed during archive or unarchive."
            )
            failure.add_note(type(error).__name__)
        else:
            if published:
                return
            failure = RuntimeError(
                "document changed during corpus publication; retry work retained"
            )
        # Raise outside the catch so the ASGI stack cannot re-chain the original.
        raise failure


class _BuildInfo:
    """Answer `GET /deployment` from the spine this profile serves.

    Lives beside the profile because the binding generation is a property of
    this deployment's database, not of the HTTP layer. `build_api` composes it
    like any other capability, so the route is declared in one place with the
    rest of the surface rather than bolted onto the app afterwards.
    """

    def __init__(self, *, engine: Engine, model_bindings: dict[str, str]) -> None:
        """Bind the spine to read the binding generation from."""
        self._engine = engine
        self._model_bindings = model_bindings

    def build_info(self, *, deployment_id: UUID) -> DeploymentBuildInfo:
        """Report serving code and model bindings, plus the binding generation."""
        with self._engine.connect() as connection:
            document_binding_generation = connection.execute(
                text(
                    "SELECT document_binding_generation FROM deployments"
                    " WHERE deployment_id = :deployment_id"
                ),
                {"deployment_id": deployment_id},
            ).scalar_one()
        return DeploymentBuildInfo(
            build_revision=_build_revision(),
            model_bindings=self._model_bindings,
            document_binding_generation=document_binding_generation,
        )


def _build_revision() -> str:
    """Read the source revision stamped into this image at build time.

    Empty when the image was built without the build argument. Callers that
    need provenance treat empty as unknown rather than as agreement.
    """
    return BuildProvenanceSettings().build_revision


def _uncustodied_routes(*, routes: Mapping[str, Converter]) -> list[str]:
    """The injected routes that could spend on providers outside custody.

    Under provider-cost evidence an injected route must either read nothing
    (the engine's card) or be a D170 verified by-URL route, whose paid
    requests run only against slots the worker commits first. The check reads
    no route property, so a placeholder route that refuses to report its name
    is judged by its type alone.
    """
    from rememberstack.core import VerifiedUrlConverter
    from rememberstack.core.file_card import CardConverter

    return sorted(
        mime
        for mime, route in routes.items()
        if not isinstance(route, (CardConverter, VerifiedUrlConverter))
    )


def _jev_openrouter_settings(
    *,
    model_provider: ModelProviderPort,
    model_provider_settings: OpenRouterSettings | None,
) -> OpenRouterSettings:
    """The deployment's OpenRouter settings that govern Jev's key and ZDR.

    An injected ``OpenRouterModelProvider`` is the source of truth: explicit
    settings that differ from it are refused, because Jev would otherwise
    use another key, base URL or retention policy than the deployment's chat
    and embedding calls. Without either, the policy is unknown and the
    profile is refused, on either System One route.
    """
    injected = (
        model_provider._settings  # noqa: SLF001
        if isinstance(model_provider, OpenRouterModelProvider)
        else None
    )
    if (
        injected is not None
        and model_provider_settings is not None
        and model_provider_settings != injected
    ):
        raise ConfigurationError(
            "model_provider_settings differ from the injected OpenRouter"
            " provider's settings; Jev must use the deployment's own key and"
            " zero-data-retention policy"
        )
    settings = injected or model_provider_settings
    if settings is None:
        raise ConfigurationError(
            "System One (Jev) needs the deployment's OpenRouter settings"
            " (model_provider_settings) so its zero-data-retention policy is known"
        )
    return settings


def _check_identity_systemone(
    *, settings: TypeSafeSettings, openrouter: OpenRouterSettings
) -> None:
    """Refuse a deployment whose identity job or recognition could not ask Jev.

    Identity (D166 §7.3) and recognition's T4 (D167 §3.2) ask the primary
    route only. Require its non-blank API key and map both pinned releases
    to wire IDs on the validated route.
    """
    from rememberstack.model import T4_RELEASE
    from rememberstack.spine.identity_convergence import IdentityConvergenceSettings

    if settings.route == "openrouter":
        if not openrouter.api_key.strip():
            raise ConfigurationError(
                "REMEMBERSTACK_OPENROUTER_API_KEY is required for System One via"
                " OpenRouter"
            )
    elif not (settings.api_key or "").strip():
        raise ConfigurationError(
            "REMEMBERSTACK_TYPESAFE_API_KEY is required on"
            " REMEMBERSTACK_TYPESAFE_ROUTE=typesafe"
        )
    jev_wire_model_id(
        release=IdentityConvergenceSettings.model_validate({}).jev_release,
        route=settings.route,
    )
    jev_wire_model_id(release=T4_RELEASE, route=settings.route)


def _model_bindings(
    *,
    openrouter: OpenRouterSettings | None = None,
    systemone: TypeSafeSettings | None = None,
    backup_settings: OpenAIDecisionsSettings | None = None,
) -> dict[str, str]:
    """Non-secret provider model identities used by the composed pipeline.

    They include the identity convergence settings, release and question
    version (D166 §10). A profile supplies its checked System One settings
    and any configured Decisions backup.
    """
    from rememberstack.model import ResolutionThresholds
    from rememberstack.model import T4_RELEASE
    from rememberstack.spine import RESOLVER_VERSION
    from rememberstack.workers import E2Settings
    from rememberstack.workers import E3Settings
    from rememberstack.workers import P1Settings
    from rememberstack.workers import RoleSettings
    from rememberstack.workers import SkeletonCheckSettings
    from rememberstack.workers import StructurerSettings
    from rememberstack.workers import SummarySettings

    structurer = StructurerSettings.model_validate({})
    skeleton_check = SkeletonCheckSettings.model_validate({})
    roles = RoleSettings.model_validate({})
    summaries = SummarySettings.model_validate({})
    e2 = E2Settings.model_validate({})
    e3 = E3Settings.model_validate({})
    p1 = P1Settings.model_validate({})
    if openrouter is None:
        openrouter = OpenRouterSettings.model_validate({})
    systemone = systemone or TypeSafeSettings.model_validate({})
    bindings = {
        "structure_fallback": structurer.model,
        "skeleton_check": skeleton_check.model,
        "section_role": roles.model,
        "section_summary": summaries.model,
        "claim_extraction": e2.extract_model,
        "relation_normalization": e3.normalize_model,
        "entity_resolution": T4_RELEASE,
        "resolver_version": RESOLVER_VERSION,
        "t4_match_accept": str(ResolutionThresholds().t4_match_accept),
        "fact_adjudication": systemone.model,
        "systemone_backup": systemone.backup,
        **dict.fromkeys(
            (
                "systemone_backup_model",
                "systemone_backup_base_url",
                "systemone_backup_timeout_s",
                "systemone_backup_input_usd_per_million",
                "systemone_backup_cached_input_usd_per_million",
                "systemone_backup_cache_write_usd_per_million",
                "systemone_backup_long_context_threshold",
                "systemone_backup_long_context_multiplier",
                "systemone_backup_pricing_multiplier",
            ),
            "unset",
        ),
        "p1_embedding": p1.embedding_model,
        "openrouter_embedding_provider": openrouter.embedding_provider or "auto",
        "openrouter_embedding_provider_order": (
            ",".join(openrouter.embedding_provider_order)
            if openrouter.embedding_provider_order
            else "unset"
        ),
        "openrouter_max_completion_tokens": (
            str(openrouter.max_completion_tokens)
            if openrouter.max_completion_tokens is not None
            else "unset"
        ),
        "openrouter_reasoning_effort": openrouter.reasoning_effort or "auto",
        # Canonical (sorted-key) form so the effective per-model effort policy
        # is part of measurement provenance, not hidden behind the global pin.
        "openrouter_reasoning_effort_map": json.dumps(
            openrouter.reasoning_effort_map, sort_keys=True
        )
        if openrouter.reasoning_effort_map
        else "unset",
    }
    if openrouter.embedding_provider_only:
        # Present only when set, so deployments without the allowlist keep
        # byte-identical bindings (and benchmark fingerprints).
        bindings["openrouter_embedding_provider_only"] = ",".join(
            openrouter.embedding_provider_only
        )
    if systemone.route != "typesafe":
        # Absent on the direct route, so direct-TypeSafe bindings and
        # benchmark fingerprints stay byte-identical.
        bindings["systemone_route"] = systemone.route
    if systemone.backup == "openai_decisions":
        backup_settings = backup_settings or validate_systemone_routing(
            settings=systemone, openrouter=openrouter
        )
        assert backup_settings is not None
        native = backup_settings.model_dump(mode="json", exclude={"api_key"})
        bindings.update(
            {
                f"systemone_backup_{name}": str(value) if value is not None else "auto"
                for name, value in native.items()
            }
        )
    # D166 §10: the identity settings, pinned release and question version,
    # so a benchmark protocol pins identity convergence (LoCoMo Full-v48).
    from rememberstack.spine.identity_convergence import IdentityConvergenceSettings

    bindings.update(IdentityConvergenceSettings.model_validate({}).bindings())
    return bindings


if __name__ == "__main__":
    sys.exit(main())
