"""D147: one deployment's engine settings choose its buckets' credentials."""

from dataclasses import replace
from uuid import UUID

from pydantic import SecretStr
import pytest
from sqlalchemy.pool import NullPool

from rememberstack.adapters import OpenRouterSettings
from rememberstack.adapters.selfhost import MinIOSettings
from rememberstack.model import PipelineStage
from rememberstack.profiles import EngineSettings
from rememberstack.profiles import SelfHostProfile
from rememberstack.profiles import SelfHostSettings
from rememberstack.spine import WorkLedgerSettings
from rememberstack.spine.settings import DatabaseSettings
from rememberstack.workers import ChunkHandler
from rememberstack.workers import EmbedChunksHandler


def _store(key: str) -> MinIOSettings:
    return MinIOSettings(
        endpoint_url="https://s3.example.invalid",
        access_key=SecretStr(key),
        secret_key=SecretStr(f"{key}-secret"),
    )


def _settings() -> EngineSettings:
    return EngineSettings(
        deployment=SelfHostSettings(
            deployment_id=UUID(int=147),
            raw_bucket_name="fs-raw",
            artifacts_bucket_name="fs-artifacts",
            corpusfs_bucket_name="fs-corpus",
        ),
        database=DatabaseSettings(
            database_url=SecretStr("postgresql+psycopg://u:p@db.invalid:5432/project")
        ),
        object_store=_store("shared"),
        model_provider=OpenRouterSettings(api_key="child-key"),
        work_ledger=WorkLedgerSettings(),
        object_store_by_bucket={"fs-raw": _store("raw")},
    )


def _access_key(store: object) -> str:
    client = store._client  # type: ignore[attr-defined]  # noqa: SLF001
    return client._request_signer._credentials.access_key  # noqa: SLF001


def test_each_bucket_uses_its_own_credential_or_the_shared_one() -> None:
    settings = _settings()
    assert _access_key(settings.object_store_for(bucket="fs-raw")) == "raw"
    assert _access_key(settings.object_store_for(bucket="fs-corpus")) == "shared"


def test_from_settings_keeps_no_state_on_local_disk_and_takes_engine_options() -> None:
    profile = SelfHostProfile.from_settings(
        _settings(), engine_options={"poolclass": NullPool}
    )
    try:
        assert isinstance(profile._engine.pool, NullPool)  # noqa: SLF001
        assert _access_key(profile._raw_store) == "raw"  # noqa: SLF001
        assert _access_key(profile._artifact_store) == "shared"  # noqa: SLF001
    finally:
        profile.close()


@pytest.mark.parametrize(
    ("base_url", "only", "hosted"),
    [
        ("https://openrouter.ai/api/v1", ["nebius/bf16"], True),
        ("https://openrouter.ai:443/api/v1", ["nebius/bf16"], True),
        ("https://OPENROUTER.AI/api/v1/", ["nebius/bf16"], True),
        ("https://openrouter.ai/api/v1", None, False),
    ],
)
def test_d162_ceiling_requires_the_normalized_endpoint_and_a_hard_pin(
    base_url: str, only: list[str] | None, hosted: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REMEMBERSTACK_P1_EMBEDDING_MODEL", "qwen/qwen3-embedding-8b")
    profile = SelfHostProfile.from_settings(
        replace(
            _settings(),
            model_provider=OpenRouterSettings(
                api_key="offline",
                base_url=base_url,
                embedding_provider_only=only,
                embedding_provider_order=["nebius/bf16"],
                zdr=True,
            ),
        )
    )
    try:
        chunk = profile._handler(stage=PipelineStage.CHUNK)  # noqa: SLF001
        embed = profile._handler(stage=PipelineStage.EMBED_CHUNK)  # noqa: SLF001
        assert isinstance(chunk, ChunkHandler)
        assert isinstance(embed, EmbedChunksHandler)
        assert chunk._hosted_embedding is hosted  # noqa: SLF001
        assert embed._hosted_embedding is hosted  # noqa: SLF001
    finally:
        profile.close()


@pytest.mark.parametrize(
    "base_url",
    ("https://openrouter.ai:8443/api/v1", "https://router.example.invalid/api/v1"),
)
def test_a_zdr_deployment_off_openrouter_refuses_to_build(base_url: str) -> None:
    """Under ZDR, System One may only go to OpenRouter itself; identity needs
    System One on every deployment, so such a profile no longer builds
    (D166 §7.3), and so no D162 ceiling is ever applied to it."""
    from rememberstack.adapters.typesafe import ConfigurationError

    settings = replace(
        _settings(),
        model_provider=OpenRouterSettings(
            api_key="offline",
            base_url=base_url,
            embedding_provider_only=["nebius/bf16"],
            embedding_provider_order=["nebius/bf16"],
            zdr=True,
        ),
    )
    with pytest.raises(ConfigurationError, match="provider.zdr has no authority"):
        SelfHostProfile.from_settings(settings)


def test_customer_sql_can_bypass_the_pooler(monkeypatch) -> None:  # noqa: ANN001
    """The query role connects to the configured host and port, else the URL's."""
    import sqlalchemy

    from rememberstack.profiles import selfhost

    seen: list[dict[str, object]] = []
    monkeypatch.setattr(
        selfhost.psycopg, "connect", lambda **kwargs: seen.append(kwargs)
    )
    monkeypatch.setattr(selfhost, "_database_identity_of", lambda **_: (1, 2))
    monkeypatch.setattr(selfhost, "_require_same_database", lambda **_: None)
    engine = sqlalchemy.create_engine(
        "postgresql+psycopg://u:p@pgbouncer.invalid:6432/project_a"
    )
    try:
        selfhost._query_role_connect_factory(engine=engine)()  # noqa: SLF001
        selfhost._query_role_connect_factory(  # noqa: SLF001
            engine=engine, host="postgres.invalid", port=5432
        )()
    finally:
        engine.dispose()
    assert [(item["host"], item["port"], item["dbname"]) for item in seen] == [
        ("pgbouncer.invalid", 6432, "project_a"),
        ("postgres.invalid", 5432, "project_a"),
    ]
    assert seen[1]["user"] == "rememberstack_query_project_a"
    # Unset TLS settings leave libpq's defaults alone.
    assert "sslmode" not in seen[0] and "sslrootcert" not in seen[0]


def test_customer_sql_tls_settings_reach_libpq(monkeypatch) -> None:  # noqa: ANN001
    """``query_role_sslmode``/``sslrootcert`` are passed to the connection."""
    from pathlib import Path

    import sqlalchemy

    from rememberstack.profiles import selfhost

    seen: list[dict[str, object]] = []
    monkeypatch.setattr(
        selfhost.psycopg, "connect", lambda **kwargs: seen.append(kwargs)
    )
    monkeypatch.setattr(selfhost, "_database_identity_of", lambda **_: (1, 2))
    monkeypatch.setattr(selfhost, "_require_same_database", lambda **_: None)
    engine = sqlalchemy.create_engine("postgresql+psycopg://u:p@pg.invalid/project_a")
    try:
        selfhost._query_role_connect_factory(  # noqa: SLF001
            engine=engine, sslmode="verify-full", sslrootcert=Path("/etc/umc/pg-ca.pem")
        )()
    finally:
        engine.dispose()
    assert seen[0]["sslmode"] == "verify-full"
    assert seen[0]["sslrootcert"] == "/etc/umc/pg-ca.pem"
    settings = SelfHostSettings(
        deployment_id=UUID(int=1),
        query_role_sslmode="verify-full",
        query_role_sslrootcert=Path("/etc/umc/pg-ca.pem"),
    )
    assert settings.query_role_sslmode == "verify-full"


def test_customer_sql_refuses_a_connection_to_another_database(monkeypatch) -> None:  # noqa: ANN001
    """A query-role connection on another cluster or database is closed and refused (D182)."""
    import sqlalchemy

    from rememberstack.model import DeploymentConflictError
    from rememberstack.profiles import selfhost

    class _Cursor:
        def __init__(self, row: tuple[object, ...]) -> None:
            self._row = row

        def __enter__(self) -> "_Cursor":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, _sql: str) -> None:
            return None

        def fetchone(self) -> tuple[object, ...]:
            return self._row

    class _Connection:
        def __init__(self, row: tuple[object, ...]) -> None:
            self.row = row
            self.closed = False

        def cursor(self) -> _Cursor:
            return _Cursor(self.row)

        def rollback(self) -> None:
            return None

        def close(self) -> None:
            self.closed = True

    opened: list[_Connection] = []

    def _connect(**_: object) -> _Connection:
        opened.append(_Connection(rows.pop(0)))
        return opened[-1]

    rows: list[tuple[object, ...]] = [(7, 16384), (8, 16384)]
    monkeypatch.setattr(selfhost.psycopg, "connect", _connect)
    monkeypatch.setattr(selfhost, "_database_identity_of", lambda **_: (7, 16384))
    engine = sqlalchemy.create_engine("postgresql+psycopg://u:p@pg.invalid/project_a")
    try:
        connect = selfhost._query_role_connect_factory(  # noqa: SLF001
            engine=engine, host="postgres.invalid", port=5432
        )
        assert connect() is opened[0]
        with pytest.raises(DeploymentConflictError, match="another database"):
            connect()
    finally:
        engine.dispose()
    assert opened[1].closed


def test_setup_hands_alembic_a_url_encoded_password_verbatim() -> None:
    """A password with ``@`` and ``%`` reaches Alembic intact and is never parsed."""
    from pathlib import Path

    from sqlalchemy.engine import URL

    from rememberstack.profiles.selfhost import _migration_config

    url = URL.create(
        "postgresql+psycopg",
        username="admin",
        password="p@ss%25w0rd%",
        host="db.invalid",
        database="project_a",
    ).render_as_string(hide_password=False)
    assert "%40" in url and "%25" in url  # the encoding that used to break

    config = _migration_config(path=Path("alembic.ini"), database_url=url)

    # What setup's env.py reads: the option and the interpolated section.
    assert config.get_main_option("sqlalchemy.url") == url
    section = config.get_section(config.config_ini_section) or {}
    assert section["sqlalchemy.url"] == url


@pytest.mark.parametrize(
    ("route", "backup", "message"),
    (
        ("typesafe", "none", "ROUTE=openrouter"),
        ("openrouter", "openai_decisions", "BACKUP must be none"),
    ),
)
def test_from_settings_refuses_jev_configs_that_bypass_zdr(
    monkeypatch: pytest.MonkeyPatch, route: str, backup: str, message: str
) -> None:
    """A ZDR deployment's unsafe Jev routing stops the profile at construction.

    Neither the direct TypeSafe route nor the native OpenAI backup can be held
    to zero data retention, so the profile refuses them before it serves
    readiness or takes a task, not when the first Jev task arrives.
    """
    from rememberstack.adapters.typesafe import ConfigurationError

    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", route)
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", backup)
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_API_KEY", "process-typesafe-key")
    monkeypatch.setenv("REMEMBERSTACK_OPENAI_DECISIONS_API_KEY", "native-key")
    settings = replace(
        _settings(), model_provider=OpenRouterSettings(api_key="child-key", zdr=True)
    )

    with pytest.raises(ConfigurationError, match=message):
        SelfHostProfile.from_settings(settings)


def test_from_settings_reports_the_checked_systemone_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Readiness reports the same System One settings the profile checked."""
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", "openrouter")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "none")
    settings = replace(
        _settings(), model_provider=OpenRouterSettings(api_key="child-key", zdr=True)
    )
    profile = SelfHostProfile.from_settings(settings)
    try:
        # A later change to the environment does not change what was checked.
        monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", "typesafe")
        bindings = profile._model_bindings()  # noqa: SLF001
    finally:
        profile.close()

    assert bindings["systemone_route"] == "openrouter"
    assert bindings["systemone_backup"] == "none"


def test_injected_openrouter_provider_supplies_the_retention_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ZDR provider injected without its settings still governs Jev.

    Omitting ``model_provider_settings`` must not read as "ZDR off": the
    profile takes the injected provider's own settings, so the direct
    TypeSafe route is refused for a ZDR deployment, and a provider whose
    settings cannot be known is refused for Jev altogether.
    """
    from unittest.mock import MagicMock

    import sqlalchemy

    from rememberstack.adapters import OpenRouterModelProvider
    from rememberstack.adapters.typesafe import ConfigurationError

    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", "typesafe")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "none")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_API_KEY", "process-typesafe-key")
    engine = sqlalchemy.create_engine("postgresql+psycopg://unused@127.0.0.1:1/none")
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(api_key="child-key", zdr=True)
    )
    common: dict[str, object] = {
        "settings": SelfHostSettings(deployment_id=UUID(int=148)),
        "engine": engine,
        "raw_store": MagicMock(),
        "artifact_store": MagicMock(),
        "corpusfs_store": MagicMock(),
    }
    try:
        with pytest.raises(ConfigurationError, match="ROUTE=openrouter"):
            SelfHostProfile(model_provider=provider, **common)  # type: ignore[arg-type]
        with pytest.raises(ConfigurationError, match="OpenRouter settings"):
            SelfHostProfile(model_provider=MagicMock(), **common)  # type: ignore[arg-type]
        monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", "openrouter")
        # Readiness keeps its historical source (the environment) here.
        monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "env-key")
        profile = SelfHostProfile(model_provider=provider, **common)  # type: ignore[arg-type]
        assert profile._model_bindings()["systemone_route"] == "openrouter"  # noqa: SLF001
    finally:
        provider._client.close()  # noqa: SLF001
        engine.dispose()


@pytest.mark.parametrize(
    "conflict",
    (
        {"zdr": False},
        {"api_key": "other-project-key"},
        {"base_url": "https://gateway.example/api/v1"},
    ),
)
def test_jev_refuses_settings_that_differ_from_the_injected_provider(
    monkeypatch: pytest.MonkeyPatch, conflict: dict[str, object]
) -> None:
    """Jev never uses another key, base URL or ZDR policy than the provider's."""
    from unittest.mock import MagicMock

    import sqlalchemy

    from rememberstack.adapters import OpenRouterModelProvider
    from rememberstack.adapters.typesafe import ConfigurationError

    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", "openrouter")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "none")
    engine = sqlalchemy.create_engine("postgresql+psycopg://unused@127.0.0.1:1/none")
    injected = OpenRouterSettings(api_key="child-key", zdr=True)
    provider = OpenRouterModelProvider(settings=injected)
    explicit = injected.model_copy(update=conflict)
    try:
        with pytest.raises(ConfigurationError, match="differ from the injected"):
            SelfHostProfile(
                settings=SelfHostSettings(deployment_id=UUID(int=149)),
                engine=engine,
                raw_store=MagicMock(),
                artifact_store=MagicMock(),
                corpusfs_store=MagicMock(),
                model_provider=provider,
                model_provider_settings=explicit,
            )
    finally:
        provider._client.close()  # noqa: SLF001
        engine.dispose()


def test_readiness_keeps_its_settings_source_when_settings_are_omitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Omitted settings still report the environment's bindings, as on main.

    Jev routing reads the injected provider's settings, but the serialized
    readiness bindings for a profile built without explicit settings keep
    their historical source.
    """
    from unittest.mock import MagicMock

    import sqlalchemy

    from rememberstack.adapters import OpenRouterModelProvider
    from rememberstack.profiles.selfhost import _model_bindings

    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", "openrouter")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "none")
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "env-key")
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_MAX_COMPLETION_TOKENS", "32000")
    engine = sqlalchemy.create_engine("postgresql+psycopg://unused@127.0.0.1:1/none")
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(api_key="child-key", max_completion_tokens=8192)
    )
    try:
        profile = SelfHostProfile(
            settings=SelfHostSettings(deployment_id=UUID(int=150)),
            engine=engine,
            raw_store=MagicMock(),
            artifact_store=MagicMock(),
            corpusfs_store=MagicMock(),
            model_provider=provider,
        )
        bindings = profile._model_bindings()  # noqa: SLF001
    finally:
        provider._client.close()  # noqa: SLF001
        engine.dispose()

    assert bindings == _model_bindings()
    assert bindings["openrouter_max_completion_tokens"] == "32000"


@pytest.mark.parametrize("api_key", (None, "  "))
def test_profile_refuses_enabled_decisions_backup_without_a_native_key(
    monkeypatch: pytest.MonkeyPatch, api_key: str | None
) -> None:
    """A deployment key for the primary route cannot authorize the backup."""
    from rememberstack.adapters.typesafe import ConfigurationError

    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "openai_decisions")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("REMEMBERSTACK_OPENAI_DECISIONS_API_KEY", raising=False)
    monkeypatch.delenv("REMEMBERSTACK_OPENAI_DECISIONS_BASE_URL", raising=False)
    if api_key is not None:
        monkeypatch.setenv("REMEMBERSTACK_OPENAI_DECISIONS_API_KEY", api_key)
    with pytest.raises(
        ConfigurationError, match="REMEMBERSTACK_OPENAI_DECISIONS_API_KEY"
    ):
        _bare_profile()


@pytest.mark.parametrize(
    ("base_url", "error"),
    [
        ("http://api.openai.com/v1", "must be HTTPS"),
        ("https://decisions.example.test/v1", "needs a pricing_multiplier"),
    ],
)
def test_profile_refuses_invalid_decisions_backup_endpoint(
    monkeypatch: pytest.MonkeyPatch, base_url: str, error: str
) -> None:
    from rememberstack.adapters.typesafe import ConfigurationError

    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "openai_decisions")
    monkeypatch.setenv("REMEMBERSTACK_OPENAI_DECISIONS_API_KEY", "native-key")
    monkeypatch.setenv("REMEMBERSTACK_OPENAI_DECISIONS_BASE_URL", base_url)
    monkeypatch.delenv(
        "REMEMBERSTACK_OPENAI_DECISIONS_PRICING_MULTIPLIER", raising=False
    )
    with pytest.raises(ConfigurationError, match=error):
        _bare_profile()


def test_fact_handlers_and_readiness_reuse_the_checked_backup_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The profile keeps the backup policy and credential validated at build."""
    from rememberstack.adapters.systemone import AvailabilityFallbackSystemOne

    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "offline-test")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "openai_decisions")
    monkeypatch.setenv("REMEMBERSTACK_OPENAI_DECISIONS_API_KEY", "native-key")
    monkeypatch.setenv(
        "REMEMBERSTACK_OPENAI_DECISIONS_BASE_URL", "https://decisions.example.test/v1"
    )
    monkeypatch.setenv("REMEMBERSTACK_OPENAI_DECISIONS_PRICING_MULTIPLIER", "1.1")
    profile = _bare_profile()
    monkeypatch.setenv("REMEMBERSTACK_OPENAI_DECISIONS_API_KEY", "")
    monkeypatch.setenv(
        "REMEMBERSTACK_OPENAI_DECISIONS_BASE_URL", "http://invalid.test/v1"
    )
    try:
        bindings = profile._model_bindings()  # noqa: SLF001
        assert bindings["fact_adjudication"] == "jev-latest"
        assert bindings["systemone_backup"] == "openai_decisions"
        assert (
            bindings["systemone_backup_base_url"] == "https://decisions.example.test/v1"
        )
        assert bindings["systemone_backup_pricing_multiplier"] == "1.1"
        provider = profile._jev_systemone_provider()  # noqa: SLF001
        assert isinstance(provider, AvailabilityFallbackSystemOne)
        provider._primary.close()  # type: ignore[attr-defined]  # noqa: SLF001
        provider._backup.close()  # type: ignore[attr-defined]  # noqa: SLF001
    finally:
        profile.close()


def test_window_review_uses_the_e3_model_and_fact_confidence_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reviews use the deployed chat provider and meter successful calls on their tier."""
    from uuid import uuid4

    from rememberstack.adapters.testing import FakeModelProvider
    from rememberstack.workers.fact_window_review import FactWindowReviewHandler
    from tests.workers.e3_test_doubles import RecordingCostMeter

    monkeypatch.setenv("REMEMBERSTACK_E3_NORMALIZE_MODEL", "review-chat-model")
    monkeypatch.setenv("REMEMBERSTACK_FACT_CONFIDENCE_FLOOR", "0.91")
    provider = FakeModelProvider(
        generate_payloads={
            "PromptWindowReview": {
                "decision": "keep",
                "window": None,
                "confidence": 0.94,
                "rationale": "The original window still holds.",
            }
        }
    )
    profile = _bare_profile(model_provider=provider)
    try:
        handler = profile._handler(stage=PipelineStage.REVIEW_FACT_WINDOWS)  # noqa: SLF001
        assert isinstance(handler, FactWindowReviewHandler)
        reviewer = handler._reviewer  # noqa: SLF001
        assert reviewer._settings.confidence_floor == 0.91  # noqa: SLF001
        fact_id = uuid4()
        meter = RecordingCostMeter()
        answer = reviewer._infer(  # noqa: SLF001
            inputs={"digest": "same-input", "presentation": {}},
            meter=meter,
            call_key="review",
            fact_id=fact_id,
        )
        assert answer.decision == "keep"
        (request,) = provider.generated_requests
        assert request.model == "review-chat-model"
        assert meter.records == [(f"review:{fact_id}:same-input", "fact_adjudication")]
    finally:
        profile.close()


def test_setup_fails_when_the_binding_cutover_does_not_verify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D167 §3.1.2: a binding rebuild that does not verify fails setup before
    anything after it runs, so Compose never starts the workers with document
    replay off."""
    from rememberstack.profiles import selfhost
    from rememberstack.spine import DeploymentBootstrapper
    from rememberstack.spine.document_bindings import DocumentBindingRebuilder
    from rememberstack.spine.document_bindings import DocumentBindingRebuildError
    from rememberstack.spine.section_index_backfill import SectionIndexBackfill

    later: list[str] = []

    def unverified(self: object) -> bool:
        raise DocumentBindingRebuildError("not every live decision is represented")

    monkeypatch.setattr(selfhost, "_migration_config", lambda **_: None)
    monkeypatch.setattr(selfhost.command, "upgrade", lambda **_: None)
    monkeypatch.setattr(
        DeploymentBootstrapper, "bootstrap_deployment", lambda *_, **__: None
    )
    monkeypatch.setattr(DocumentBindingRebuilder, "rebuild_if_needed", unverified)
    monkeypatch.setattr(
        SectionIndexBackfill, "run", lambda *_, **__: later.append("backfill")
    )
    profile = SelfHostProfile.from_settings(_settings())
    try:
        for store in ("_raw_store", "_artifact_store", "_corpusfs_store"):
            monkeypatch.setattr(getattr(profile, store), "ensure_bucket", lambda: None)
        monkeypatch.setattr(profile, "_reconcile_processing_layers", lambda: None)
        with pytest.raises(DocumentBindingRebuildError):
            profile.setup()
    finally:
        profile.close()
    assert later == []  # setup stopped at the cutover


def test_identity_convergence_uses_the_primary_jev_client_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D166 §6, §7.3: identity asks the pinned release through the primary
    client's wire id across System One model settings; the verdict key stores the release name."""
    from rememberstack.adapters.typesafe import TypeSafeSystemOneClient
    from rememberstack.workers import ConvergeIdentitiesHandler

    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", "openrouter")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "openai_decisions")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_MODEL", "jev-latest")
    monkeypatch.setenv("REMEMBERSTACK_OPENAI_DECISIONS_API_KEY", "native-key")
    profile = SelfHostProfile.from_settings(_settings())
    try:
        convergence = profile.identity_convergence()
        handler = profile._handler(stage=PipelineStage.CONVERGE_IDENTITIES)  # noqa: SLF001
    finally:
        profile.close()
    systemone = convergence._systemone  # noqa: SLF001
    assert type(systemone) is TypeSafeSystemOneClient
    systemone.close()
    assert isinstance(handler, ConvergeIdentitiesHandler)
    assert convergence.settings.auto_merge_enabled is True  # the slice-6 flip
    assert convergence.settings.jev_release == "jev-1.14"
    assert convergence._wire_model == "typesafe/jev-1.14"  # noqa: SLF001


def _bare_profile(**overrides: object) -> SelfHostProfile:
    """Build a profile on an unused engine; the caller disposes nothing."""
    from unittest.mock import MagicMock

    import sqlalchemy

    arguments: dict[str, object] = {
        "settings": SelfHostSettings(deployment_id=UUID(int=153)),
        "engine": sqlalchemy.create_engine(
            "postgresql+psycopg://unused@127.0.0.1:1/none"
        ),
        "raw_store": MagicMock(),
        "artifact_store": MagicMock(),
        "corpusfs_store": MagicMock(),
        "model_provider": MagicMock(),
        "model_provider_settings": OpenRouterSettings(api_key="child-key"),
        **overrides,
    }
    return SelfHostProfile(**arguments)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("environment", "overrides", "message"),
    (
        # no OpenRouter settings: a non-OpenRouter provider, on either route
        (
            {"ROUTE": "openrouter"},
            {"model_provider_settings": None},
            "OpenRouter settings",
        ),
        (
            {"ROUTE": "typesafe", "TYPESAFE_API_KEY": "direct-key"},
            {"model_provider_settings": None},
            "OpenRouter settings",
        ),
        # unsafe under ZDR (the primary route alone is checked for identity)
        (
            {"ROUTE": "typesafe", "TYPESAFE_API_KEY": "direct-key"},
            {"model_provider_settings": OpenRouterSettings(api_key="k", zdr=True)},
            "ROUTE=openrouter",
        ),
        # a blank key on either route
        (
            {"ROUTE": "openrouter"},
            {"model_provider_settings": OpenRouterSettings(api_key="   ")},
            "REMEMBERSTACK_OPENROUTER_API_KEY",
        ),
        ({"ROUTE": "typesafe"}, {}, "REMEMBERSTACK_TYPESAFE_API_KEY"),
        (
            {"ROUTE": "typesafe", "TYPESAFE_API_KEY": "  "},
            {},
            "REMEMBERSTACK_TYPESAFE_API_KEY",
        ),
        # an unpinned release
        (
            {"ROUTE": "openrouter", "JEV_RELEASE": "jev-latest"},
            {},
            "jev-<major>.<minor>",
        ),
    ),
)
def test_a_deployment_without_a_routable_jev_release_refuses_to_build(
    monkeypatch: pytest.MonkeyPatch,
    environment: dict[str, str],
    overrides: dict[str, object],
    message: str,
) -> None:
    """D166 §4.1, §7.3, §13 and D167 §3.2: whatever the facts layer says, the
    profile refuses when identity or recognition could not ask Jev, instead of
    failing its slots."""
    from rememberstack.adapters.typesafe import ConfigurationError

    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "none")
    monkeypatch.delenv("REMEMBERSTACK_TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("TYPESAFE_AI_API_KEY", raising=False)
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", environment["ROUTE"])
    if "TYPESAFE_API_KEY" in environment:
        monkeypatch.setenv(
            "REMEMBERSTACK_TYPESAFE_API_KEY", environment["TYPESAFE_API_KEY"]
        )
    if "JEV_RELEASE" in environment:
        monkeypatch.setenv(
            "REMEMBERSTACK_IDENTITY_JEV_RELEASE", environment["JEV_RELEASE"]
        )
    with pytest.raises(ConfigurationError, match=message):
        _bare_profile(**overrides)


def test_the_direct_route_with_its_key_builds_and_maps_the_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A routable direct TypeSafe configuration still builds; identity asks
    the release's direct wire id."""
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "none")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", "typesafe")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_API_KEY", "direct-key")
    profile = _bare_profile()
    convergence = profile.identity_convergence()
    convergence._systemone.close()  # type: ignore[attr-defined]  # noqa: SLF001
    assert convergence._wire_model == "jev-1.14.0"  # noqa: SLF001


@pytest.mark.parametrize(
    ("route", "wire_model"),
    (("openrouter", "typesafe/jev-1.14"), ("typesafe", "jev-1.14.0")),
)
def test_recognition_asks_the_primary_jev_route_with_a_fact_backup(
    monkeypatch: pytest.MonkeyPatch, route: str, wire_model: str
) -> None:
    """D167 §3.2: T4 is one Jev Choice on the primary client under the pinned
    release's wire id, never the fact engine's backup, and readiness reports
    the recognition bindings."""
    from rememberstack.adapters.typesafe import TypeSafeSystemOneClient
    from rememberstack.model import PipelineStage
    from rememberstack.model import T4_MATCH_ACCEPT
    from rememberstack.spine import RESOLVER_VERSION

    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "openai_decisions")
    monkeypatch.setenv("REMEMBERSTACK_OPENAI_DECISIONS_API_KEY", "native-key")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", route)
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_API_KEY", "direct-key")
    profile = _bare_profile()
    handler = profile._handler(stage=PipelineStage.NORMALIZE_RELATIONS)  # noqa: SLF001
    resolver = handler._resolver  # type: ignore[attr-defined]  # noqa: SLF001
    client = resolver._systemone  # noqa: SLF001
    assert type(client) is TypeSafeSystemOneClient
    client.close()
    assert resolver._wire_model == wire_model  # noqa: SLF001
    bindings = profile._model_bindings()  # noqa: SLF001
    assert bindings["entity_resolution"] == "jev-1.14"
    assert bindings["resolver_version"] == RESOLVER_VERSION
    assert bindings["t4_match_accept"] == str(T4_MATCH_ACCEPT)
    assert bindings.get("systemone_route") == (None if route == "typesafe" else route)
    # the backup serves fact adjudication only (§11)
    assert bindings["systemone_backup"] == "openai_decisions"


class _VerifiedRoute:
    """A D170 verified by-URL route; its name is never read by the guard."""

    accepts_verified_url = True
    url_ttl_s = 60

    @property
    def name(self) -> str:
        """Like a placeholder admission route: not available here."""
        raise RuntimeError("the guard must not read a route's name")

    @property
    def version(self) -> str:
        """Not available here either."""
        raise RuntimeError("the guard must not read a route's version")

    def convert(self, *, content: bytes, mime: str) -> object:
        """Refuse bytes."""
        raise AssertionError((content, mime))

    def provider_calls(self, *, mime: str) -> tuple[object, ...]:
        """No paid requests."""
        return ()

    def convert_verified(self, **kwargs: object) -> object:
        """Not called while building a profile."""
        raise AssertionError(kwargs)


def test_cost_evidence_accepts_only_custody_carrying_injected_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D170: injected routes must prove their reads and carry slot custody."""
    from unittest.mock import MagicMock

    import sqlalchemy

    from rememberstack.adapters import OpenRouterModelProvider
    from rememberstack.adapters.typesafe import ConfigurationError
    from rememberstack.core import MarkdownPassthroughConverter
    from rememberstack.core.file_card import CardConverter

    monkeypatch.setenv(
        "REMEMBERSTACK_SELFHOST_METER_PDF_TOKEN_PROFILE",
        '{"max_source_bytes":100000,"max_pages":3,"max_tokens_per_page":32,'
        '"max_ocr_response_bytes":1000000}',
    )
    settings = SelfHostSettings.model_validate(
        {
            "deployment_id": UUID(int=170),
            "meter_ingest_url": "https://meter.example.test/v1/meter",
            "meter_ingest_token": "umc_mi_fixture",
            "meter_identity_key": "umc_mik_fixture_only_abcdefghijklmnopqrstuvwxyz",
            "meter_org_id": UUID(int=171),
            "meter_project_id": UUID(int=172),
            "meter_receipt_version": "v4",
            "meter_supplier_tariffs": [],
        }
    )
    assert settings.meter_supplier_tariffs == ()
    engine = sqlalchemy.create_engine("postgresql+psycopg://unused@127.0.0.1:1/none")
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="child-key"))
    common = {
        "settings": settings,
        "engine": engine,
        "raw_store": MagicMock(),
        "artifact_store": MagicMock(),
        "corpusfs_store": MagicMock(),
    }
    try:
        SelfHostProfile(
            model_provider=provider,
            conversion_routes={
                "application/pdf": _VerifiedRoute(),  # type: ignore[dict-item]
                "image/png": CardConverter(),
            },
            **common,  # type: ignore[arg-type]
        )
        SelfHostProfile(model_provider=provider, **common)  # type: ignore[arg-type]
        with pytest.raises(ConfigurationError, match="uncustodied: text/plain$"):
            SelfHostProfile(
                model_provider=provider,
                conversion_routes={
                    "application/pdf": _VerifiedRoute(),  # type: ignore[dict-item]
                    "text/plain": MarkdownPassthroughConverter(),
                },
                **common,  # type: ignore[arg-type]
            )
        with pytest.raises(ConfigurationError, match="instrumented model binding"):
            SelfHostProfile(model_provider=MagicMock(), **common)  # type: ignore[arg-type]
        monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "openai_decisions")
        monkeypatch.setenv("REMEMBERSTACK_OPENAI_DECISIONS_API_KEY", "native-key")
        with pytest.raises(ConfigurationError, match="instrumented Jev route"):
            SelfHostProfile(model_provider=provider, **common)  # type: ignore[arg-type]
    finally:
        provider._client.close()  # noqa: SLF001
        engine.dispose()
