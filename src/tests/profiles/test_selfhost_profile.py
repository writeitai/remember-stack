"""The stock self-host profile exposes the complete implemented runtime shape."""

from decimal import Decimal
import json
from pathlib import Path
import re
import subprocess
import sys
from unittest.mock import MagicMock
from uuid import UUID
from uuid import uuid4

from pydantic import ValidationError
import pytest

from rememberstack.model import PipelineStage
from rememberstack.profiles.selfhost import _expected_components
from rememberstack.profiles.selfhost import _initialize_error_tracking
from rememberstack.profiles.selfhost import _model_bindings
from rememberstack.profiles.selfhost import _SUPPORTED_WORKER_STAGES
from rememberstack.profiles.selfhost import DEFAULT_WORKER_CONCURRENCY
from rememberstack.profiles.selfhost import SelfHostProfile
from rememberstack.profiles.selfhost import SelfHostSettings
from rememberstack.profiles.selfhost import WORKER_CLASSES

_ROOT = Path(__file__).resolve().parents[3]


def test_selfhost_setup_seeds_shipped_examples() -> None:
    """Self-host setup installs examples.* via the registry seed path, not Alembic."""
    from rememberstack.profiles import selfhost as selfhost_mod

    source = Path(selfhost_mod.__file__).read_text(encoding="utf-8")
    assert "seed_shipped_examples" in source
    assert "seed_canonical_operations" in source
    assert "publish_surface_hash" in source
    assert source.index("publish_surface_hash(") < source.index(
        "seed_shipped_examples("
    )


def test_selfhost_assured_operations_share_the_live_graph_authority() -> None:
    """The D97 recipe and typed graph API share one bounded graph facade."""
    from rememberstack.profiles import selfhost as selfhost_mod

    source = Path(selfhost_mod.__file__).read_text(encoding="utf-8")
    assert "graph_queries = GraphQueries(" in source
    assert "graph_queries=graph_queries" in source
    assert "graph=graph_queries" in source


def test_selfhost_convert_routes_come_from_settings_and_default_to_stock() -> None:
    """The route table is deployment config (D38); its default is the stock table."""
    from rememberstack.adapters.converters import build_conversion_routes
    from rememberstack.core import STOCK_CONVERSION_ROUTE_NAMES
    from rememberstack.profiles import selfhost as selfhost_mod
    from rememberstack.profiles.selfhost import SelfHostSettings

    settings = SelfHostSettings(deployment_id=uuid4())
    assert settings.conversion_routes == STOCK_CONVERSION_ROUTE_NAMES
    routes = build_conversion_routes(route_names=settings.conversion_routes)
    assert routes["text/plain"].name == "text"
    assert routes["text/markdown"] is routes["text/plain"]
    assert routes["application/octet-stream"].name == "card"
    assert routes["text/html"].name == "markitdown"
    source = Path(selfhost_mod.__file__).read_text(encoding="utf-8")
    assert "build_conversion_routes" in source


def test_selfhost_composes_every_implemented_continuous_route() -> None:
    """Continuous handlers run; enum-only/fused stages do not get dummy workers."""
    assert _SUPPORTED_WORKER_STAGES == (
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
    )
    # crossref work is per reference generation and window reviews per lineage
    # and fact (D140), so readiness never waits on either
    assert tuple(_expected_components()) == tuple(
        stage
        for stage in _SUPPORTED_WORKER_STAGES
        if stage
        not in (
            PipelineStage.CROSSREF,
            PipelineStage.REVIEW_FACT_WINDOWS,
            PipelineStage.PUBLISH_CORPUS,
            PipelineStage.RECONCILE_CORPUS,
            PipelineStage.FORGET,
            PipelineStage.CONVERGE_IDENTITIES,
            PipelineStage.DISCARD_OBJECT,
        )
    )


def test_worker_classes_split_convert_from_the_rest_downstream_first() -> None:
    """D146: convert alone; every other stage in one class, downstream first."""
    assert WORKER_CLASSES["convert"] == (PipelineStage.CONVERT,)
    assert WORKER_CLASSES["llm"] == tuple(reversed(_SUPPORTED_WORKER_STAGES[1:]))
    assert DEFAULT_WORKER_CONCURRENCY == {"convert": 1, "llm": 20}


@pytest.mark.parametrize(
    "argv",
    (
        ["worker", "--stage", "convert"],
        ["worker", "--class", "embed"],
        ["worker", "--class", "llm", "--concurrency", "0"],
    ),
)
def test_worker_command_takes_a_class_and_a_positive_concurrency(
    argv: list[str],
) -> None:
    """The per-stage form is gone; bad classes and concurrency are refused."""
    from rememberstack.profiles.selfhost import main

    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 2


def test_enum_only_and_fused_stages_are_not_advertised_as_workers() -> None:
    """A stage enum is not proof that an independently runnable handler exists."""
    assert {
        PipelineStage.RESOLVE_ENTITIES,
        PipelineStage.EMBED_RELATION,
        PipelineStage.EMBED_OBSERVATION,
        PipelineStage.LABEL_OBSERVATION,
        PipelineStage.REFRESH_PROFILE,
    }.isdisjoint(_SUPPORTED_WORKER_STAGES)


def test_compose_wires_the_exact_supported_worker_set_and_projection_job() -> None:
    """Keep deployable Compose wiring in lockstep with the executable profile."""
    compose = (_ROOT / "compose.yaml").read_text(encoding="utf-8")
    composed_classes = tuple(
        re.findall(
            r'command: \["worker", "--class", "([^"]+)", "--concurrency"', compose
        )
    )

    assert composed_classes == tuple(WORKER_CLASSES) == ("convert", "llm")
    served = [stage for stages in WORKER_CLASSES.values() for stage in stages]
    assert sorted(served) == sorted(_SUPPORTED_WORKER_STAGES)
    assert len(served) == len(set(served))
    assert 'profiles: ["operations"]' in compose
    assert 'command: ["project", "--plane", "p3"]' in compose
    for name in (
        "REMEMBERSTACK_SENTRY_DSN",
        "REMEMBERSTACK_SENTRY_ENVIRONMENT",
        "REMEMBERSTACK_SENTRY_SAMPLE_RATE",
        "REMEMBERSTACK_SELFHOST_API_BEARER_BIND",
        "REMEMBERSTACK_SELFHOST_API_BEARER_TOKEN",
        "REMEMBERSTACK_SELFHOST_SPEND_LEASE_URL",
        "REMEMBERSTACK_SELFHOST_API_KEY_ISSUER",
        "REMEMBERSTACK_SELFHOST_API_KEY_TENANT_ID",
        "REMEMBERSTACK_SELFHOST_API_KEY_PROJECT_ID",
        "REMEMBERSTACK_SELFHOST_API_SIGNING_KEYS_URL",
        "REMEMBERSTACK_SELFHOST_API_REVOCATION_URL",
    ):
        assert f"{name}: ${{{name}:-}}" in compose
    for name, default in (
        ("REMEMBERSTACK_SELFHOST_GRAPH_POOL_SIZE", "4"),
        ("REMEMBERSTACK_SELFHOST_GRAPH_POOL_TIMEOUT_S", "1"),
        ("REMEMBERSTACK_SELFHOST_GRAPH_MAX_CONCURRENCY", "2"),
        ("REMEMBERSTACK_SELFHOST_GRAPH_WORK_MEM_KIB", "16384"),
        ("REMEMBERSTACK_SELFHOST_RETRIEVAL_POOL_SIZE", "4"),
        ("REMEMBERSTACK_SELFHOST_RETRIEVAL_POOL_TIMEOUT_S", "1"),
        ("REMEMBERSTACK_SELFHOST_RETRIEVAL_MAX_CONCURRENCY", "4"),
        ("REMEMBERSTACK_SELFHOST_API_KEY_REFRESH_S", "60"),
        ("REMEMBERSTACK_SELFHOST_API_REVOCATION_MAX_AGE_S", "3600"),
    ):
        assert f"{name}: ${{{name}:-{default}}}" in compose
    assert (
        "REMEMBERSTACK_SELFHOST_REQUIRE_API_AUTH: "
        "${REMEMBERSTACK_SELFHOST_REQUIRE_API_AUTH:-false}" in compose
    )
    assert 'meter-receipts:\n    <<: *app\n    command: ["meter-receipts"]' in compose
    assert 'profiles: ["managed"]' in compose
    # The engine builds no model-call tracer; only the benchmark harness does.
    assert "LANGFUSE" not in compose


def test_compose_restarts_long_running_services_but_not_one_shot_jobs() -> None:
    """A crashed worker comes back; setup and the projection job run once."""
    compose = (_ROOT / "compose.yaml").read_text(encoding="utf-8")
    anchor = compose.split("\nservices:\n", maxsplit=1)[0]
    assert "\n  restart: unless-stopped\n" in anchor
    for one_shot in (
        'setup:\n    <<: *app\n    command: ["setup"]\n    restart: "no"\n',
        'projections:\n    <<: *app\n    command: ["project", "--plane", "p3"]\n'
        '    restart: "no"\n',
    ):
        assert one_shot in compose
    for dependency in ("postgres", "object-store"):
        block = compose.split(f"\n  {dependency}:\n", maxsplit=1)[1]
        block = block.split("\n\n", maxsplit=1)[0]
        assert "    restart: unless-stopped\n" in block


def test_postgres_connection_limit_covers_the_stock_stack_ceilings() -> None:
    """API pools plus each worker class's pool and LISTEN connection fit, with headroom."""
    compose = (_ROOT / "compose.yaml").read_text(encoding="utf-8")
    limits = re.findall(
        r"- max_connections=\$\{REMEMBERSTACK_POSTGRES_MAX_CONNECTIONS:-(\d+)\}\n",
        compose,
    )
    assert len(limits) == 1
    concurrency = [
        int(value)
        for value in re.findall(
            r'"--concurrency", "\$\{REMEMBERSTACK_SELFHOST_[A-Z]+_CONCURRENCY:-(\d+)\}"',
            compose,
        )
    ]
    assert concurrency == [DEFAULT_WORKER_CONCURRENCY[c] for c in WORKER_CLASSES]
    api = 15 + 4 + 4  # general pool (5 + 10 overflow), retrieval 4, graph 4
    # A worker's pool is (concurrency + 2) + concurrency overflow, plus LISTEN.
    ceiling = api + sum(2 * n + 2 + 1 for n in concurrency)
    assert ceiling == 71
    assert int(limits[0]) >= ceiling + 50


def test_stock_compose_empty_meter_scope_is_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resolved `${VAR:-}` UUID blanks cannot crash ordinary OSS services."""
    monkeypatch.setenv("REMEMBERSTACK_SELFHOST_METER_RECEIPT_VERSION", "")
    monkeypatch.setenv("REMEMBERSTACK_SELFHOST_METER_PDF_TOKEN_PROFILE", "")
    settings = SelfHostSettings.model_validate(
        {
            "deployment_id": uuid4(),
            "meter_ingest_url": "",
            "meter_ingest_token": "",
            "meter_identity_key": "",
            "meter_org_id": "",
            "meter_project_id": "",
        }
    )
    assert settings.meter_ingest_url is None
    assert settings.meter_org_id is None
    assert settings.meter_project_id is None
    assert settings.meter_receipt_version == "v3"
    assert settings.meter_pdf_token_profile is None


def test_v4_composes_bounded_pdf_and_unread_media(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rememberstack.adapters.converters.pdf import PdfConverter

    monkeypatch.setenv("REMEMBERSTACK_MISTRAL_OCR_API_KEY", "fixture")
    monkeypatch.setenv("REMEMBERSTACK_SELFHOST_METER_RECEIPT_VERSION", "v4")
    with pytest.raises(
        ValidationError, match="requires managed scope and a bounded PDF profile"
    ):
        SelfHostSettings(deployment_id=uuid4())
    profile_limits = {
        "max_source_bytes": 100_000,
        "max_pages": 3,
        "max_tokens_per_page": 32,
        "max_ocr_response_bytes": 1_000_000,
    }
    monkeypatch.setenv(
        "REMEMBERSTACK_SELFHOST_METER_PDF_TOKEN_PROFILE", json.dumps(profile_limits)
    )
    monkeypatch.setenv(
        "REMEMBERSTACK_SELFHOST_METER_SUPPLIER_TARIFFS",
        '[{"provider":"mistral_ocr","model":"test-ocr","unit":"page","usd_per_unit":0.123456789012345678}]',
    )
    settings = SelfHostSettings.model_validate(
        {
            "deployment_id": uuid4(),
            "meter_ingest_url": "https://meter.example.test/v1/meter",
            "meter_ingest_token": "umc_mi_fixture",
            "meter_identity_key": "umc_mik_fixture_only_abcdefghijklmnopqrstuvwxyz",
            "meter_org_id": uuid4(),
            "meter_project_id": uuid4(),
            "conversion_routes": {
                "image/png": "image_ocr_description",
                "video/mp4": "card",
            },
        }
    )
    assert settings.meter_supplier_tariffs is not None
    assert settings.meter_supplier_tariffs[0].usd_per_unit == Decimal(
        "0.123456789012345678"
    )
    profile = object.__new__(SelfHostProfile)
    profile._settings = settings  # pyright: ignore[reportPrivateUsage]
    profile._conversion_routes = None  # pyright: ignore[reportPrivateUsage]
    routes = profile._conversion_route_table()  # pyright: ignore[reportPrivateUsage]
    pdf = routes["application/pdf"]
    assert isinstance(pdf, PdfConverter)
    assert pdf.provider_limit_bytes == 100_000
    assert pdf.version.endswith(":managed-page-order-v1")
    assert routes["image/png"].name == routes["video/mp4"].name == "card"


def test_selfhost_fact_authority_and_p1_share_bounded_retrieval_pool() -> None:
    """P1 nomination and fact confirmation use one private admission authority."""
    from rememberstack.profiles import selfhost as selfhost_mod

    source = Path(selfhost_mod.__file__).read_text(encoding="utf-8")
    assert "retrieval_reads = BoundedPostgresReadPool(" in source
    assert "read_pool=retrieval_reads" in source
    assert "fact_read_pool=retrieval_reads" in source


def test_selfhost_retrieval_concurrency_cannot_exceed_private_pool() -> None:
    """The shared admission count cannot exceed its physical connection pool."""
    with pytest.raises(ValidationError, match="retrieval_max_concurrency"):
        SelfHostSettings(
            deployment_id=UUID("43000000-0000-0000-0000-000000000001"),
            retrieval_pool_size=1,
            retrieval_max_concurrency=2,
        )


def test_observability_imports_are_absent_without_environment_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default profile/benchmark imports do not load either optional SDK or shim."""
    for name in (
        "REMEMBERSTACK_SENTRY_DSN",
        "REMEMBERSTACK_SENTRY_ENVIRONMENT",
        "REMEMBERSTACK_SENTRY_SAMPLE_RATE",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_HOST",
    ):
        monkeypatch.delenv(name, raising=False)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys;"
                " import rememberstack.profiles.selfhost;"
                " import benchmarks.locomo.runner;"
                " forbidden = {"
                "'sentry_sdk', 'langfuse',"
                " 'rememberstack.adapters.sentry',"
                " 'benchmarks.locomo.tracing'};"
                " loaded = forbidden.intersection(sys.modules);"
                " assert not loaded, sorted(loaded)"
            ),
        ],
        cwd=_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_sentry_environment_defaults_to_deployment_slug(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Self-host startup passes the deployment slug and default sample rate."""
    from rememberstack.adapters import sentry as sentry_adapter

    marker = object()
    calls: list[dict[str, object]] = []

    def initialize(**values: object) -> object:
        calls.append(values)
        return marker

    monkeypatch.setattr(sentry_adapter, "initialize_sentry", initialize)
    monkeypatch.setenv("REMEMBERSTACK_SENTRY_DSN", "https://public@example.test/1")
    monkeypatch.delenv("REMEMBERSTACK_SENTRY_ENVIRONMENT", raising=False)
    monkeypatch.setenv("REMEMBERSTACK_SENTRY_SAMPLE_RATE", "")

    telemetry = _initialize_error_tracking(
        command="worker", deployment_slug="customer-memory"
    )

    assert telemetry is marker
    assert calls == [
        {
            "dsn": "https://public@example.test/1",
            "environment": "customer-memory",
            "sample_rate": 1.0,
        }
    ]


def test_compose_forwards_the_dedicated_summary_seat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D66/D70: Compose and readiness expose the same summary binding."""
    compose = (_ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert (
        "REMEMBERSTACK_SUMMARY_MODEL: ${REMEMBERSTACK_SUMMARY_MODEL:-openai/gpt-6-luna}"
    ) in compose
    monkeypatch.delenv("REMEMBERSTACK_SUMMARY_MODEL", raising=False)
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    assert _model_bindings()["section_summary"] == "openai/gpt-6-luna"


@pytest.mark.parametrize(
    ("configured", "reported"), (("nebius", "nebius"), ("", "auto"))
)
def test_model_bindings_report_embedding_provider_without_secrets(
    monkeypatch: pytest.MonkeyPatch, configured: str, reported: str
) -> None:
    """Readiness fingerprints the routing choice without exposing credentials."""
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER", configured)

    bindings = _model_bindings()

    assert bindings["openrouter_embedding_provider"] == reported
    assert "test-key" not in bindings.values()


@pytest.mark.parametrize(
    ("configured", "reported"),
    (("nebius,deepinfra,siliconflow", "nebius,deepinfra,siliconflow"), ("", "unset")),
)
def test_model_bindings_report_embedding_provider_order(
    monkeypatch: pytest.MonkeyPatch, configured: str, reported: str
) -> None:
    """Readiness fingerprints the ordered shortlist without secrets."""
    compose = (_ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert (
        "REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ORDER:"
        " ${REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ORDER:-}"
    ) in compose
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ORDER", configured)

    bindings = _model_bindings()

    assert bindings["openrouter_embedding_provider_order"] == reported


@pytest.mark.parametrize(
    ("configured", "reported"), (("nebius,deepinfra", "nebius,deepinfra"), ("", None))
)
def test_model_bindings_report_embedding_allowlist_only_when_set(
    monkeypatch: pytest.MonkeyPatch, configured: str, reported: str | None
) -> None:
    """The hard allowlist is disclosed; unset keeps the historic binding keys."""
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ONLY", configured)

    bindings = _model_bindings()

    assert bindings.get("openrouter_embedding_provider_only") == reported


@pytest.mark.parametrize(
    ("configured", "reported"), (("64000", "64000"), ("", "32000"))
)
def test_compose_and_model_bindings_expose_max_completion_tokens(
    monkeypatch: pytest.MonkeyPatch, configured: str, reported: str
) -> None:
    """Compose forwards the cap and readiness fingerprints its effective value."""
    compose = (_ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert (
        "REMEMBERSTACK_OPENROUTER_MAX_COMPLETION_TOKENS:"
        " ${REMEMBERSTACK_OPENROUTER_MAX_COMPLETION_TOKENS:-}"
    ) in compose
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_MAX_COMPLETION_TOKENS", configured)

    bindings = _model_bindings()

    assert bindings["openrouter_max_completion_tokens"] == reported


@pytest.mark.parametrize(("configured", "reported"), (("none", "none"), ("", "auto")))
def test_model_bindings_report_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch, configured: str, reported: str
) -> None:
    """Readiness fingerprints the configured generation reasoning policy."""
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_REASONING_EFFORT", configured)

    bindings = _model_bindings()

    assert bindings["openrouter_reasoning_effort"] == reported


def test_blank_routes_env_falls_back_to_the_stock_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compose interpolates an unset routes variable as empty — startup must
    use the stock table, not fail JSON-decoding inside the settings source."""
    from rememberstack.core import STOCK_CONVERSION_ROUTE_NAMES
    from rememberstack.profiles.selfhost import SelfHostSettings

    monkeypatch.setenv("REMEMBERSTACK_SELFHOST_CONVERSION_ROUTES", "")
    settings = SelfHostSettings(deployment_id=uuid4())
    assert settings.conversion_routes == STOCK_CONVERSION_ROUTE_NAMES


def test_routes_env_overlays_the_stock_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """D138 §3: configured routes add or override entries, never replace the table.

    Existing route names keep working: ``passthrough`` can still be bound.
    """
    from rememberstack.core import STOCK_CONVERSION_ROUTE_NAMES
    from rememberstack.profiles.selfhost import SelfHostSettings

    monkeypatch.setenv(
        "REMEMBERSTACK_SELFHOST_CONVERSION_ROUTES",
        '{"image/png": "image_ocr_description", "application/pdf": "mistral_ocr",'
        ' "text/plain": "passthrough"}',
    )
    routes = SelfHostSettings(deployment_id=uuid4()).conversion_routes
    assert routes == {
        **STOCK_CONVERSION_ROUTE_NAMES,
        "image/png": "image_ocr_description",
        "application/pdf": "mistral_ocr",
        "text/plain": "passthrough",
    }
    # untouched stock entries survive the overlay
    assert routes["text/markdown"] == "text"
    assert routes["image/jpeg"] == "card"


def test_corpus_verification_cadence_is_configurable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert SelfHostSettings(deployment_id=uuid4()).corpus_verify_interval_s == 86400
    monkeypatch.setenv("REMEMBERSTACK_SELFHOST_CORPUS_VERIFY_INTERVAL_S", "172800")
    assert SelfHostSettings(deployment_id=uuid4()).corpus_verify_interval_s == 172800
    with pytest.raises(ValidationError):
        SelfHostSettings(deployment_id=uuid4(), corpus_verify_interval_s=0)


def test_model_bindings_ignore_chat_routing_transport_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chat provider rotation must not move the benchmark fingerprint.

    Routing hosts, throttle budgets, and the ZDR flag are transport, not model
    identity: setting them changes neither the bindings dict nor any value.
    """
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")

    baseline = _model_bindings()

    monkeypatch.setenv(
        "REMEMBERSTACK_OPENROUTER_CHAT_PROVIDER_ORDER", "deepinfra,relace,wafer"
    )
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_CHAT_THROTTLE_RETRIES", "7")
    monkeypatch.setenv(
        "REMEMBERSTACK_OPENROUTER_CHAT_UPSTREAM_OVERLOAD_MAX_RETRY_AFTER_S", "5.0"
    )
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_ZDR", "true")

    assert _model_bindings() == baseline
    assert not any(
        key.startswith("openrouter_chat_") or key == "openrouter_zdr"
        for key in baseline
    )


def test_compose_hands_the_whole_env_file_to_every_engine_service() -> None:
    """Any engine setting in .env reaches the containers, not a fixed list."""
    compose = (_ROOT / "compose.yaml").read_text(encoding="utf-8")
    anchor, services = compose.split("\nservices:\n", 1)
    assert "  env_file:\n    - path: .env\n      required: false\n" in anchor
    engine_services = re.findall(r"\n  ([a-z0-9-]+):\n    <<: \*app\n", services)
    assert {"setup", "api", "projections", "meter-receipts"} <= set(engine_services)
    assert len(engine_services) == len(WORKER_CLASSES) + 4


def test_no_shared_deployment_id_ships() -> None:
    """Each install generates its own id; Compose refuses to start without one."""
    compose = (_ROOT / "compose.yaml").read_text(encoding="utf-8")
    example = (_ROOT / ".env.example").read_text(encoding="utf-8")
    assert (
        "REMEMBERSTACK_SELFHOST_DEPLOYMENT_ID:"
        " ${REMEMBERSTACK_SELFHOST_DEPLOYMENT_ID:?set"
        " REMEMBERSTACK_SELFHOST_DEPLOYMENT_ID}"
    ) in compose
    assert not re.search(r"^REMEMBERSTACK_SELFHOST_DEPLOYMENT_ID=", example, re.M)
    assert "REMEMBERSTACK_SELFHOST_DEPLOYMENT_ID=%s" in example


def test_model_bindings_report_the_embedding_model_actually_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One embedding model serves every vector, so only it is reported."""
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("REMEMBERSTACK_P1_EMBEDDING_MODEL", "vendor/embedder")
    monkeypatch.setenv("REMEMBERSTACK_E1_EMBEDDING_MODEL", "ignored/model")

    bindings = _model_bindings()

    assert bindings["p1_embedding"] == "vendor/embedder"
    assert "chunk_embedding" not in bindings
    assert "context_prefix" not in bindings
    assert "fact_label" not in bindings


def test_retired_model_settings_are_gone_from_compose_and_env_example() -> None:
    """Settings nothing reads are not offered to operators."""
    compose = (_ROOT / "compose.yaml").read_text(encoding="utf-8")
    example = (_ROOT / ".env.example").read_text(encoding="utf-8")
    for name in (
        "REMEMBERSTACK_E1_EMBEDDING_MODEL",
        "REMEMBERSTACK_E1_PREFIX_MODEL",
        "REMEMBERSTACK_P1_LABEL_MODEL",
        "REMEMBERSTACK_OBS_FRONTIER_MODEL",
        "REMEMBERSTACK_OBS_EMBEDDING_MODEL",
        "REMEMBERSTACK_ADJUDICATOR_",
    ):
        assert name not in compose
        assert name not in example


@pytest.mark.parametrize("budget", [0.0, -1.0, 3601.0, float("inf"), float("nan")])
def test_retrieval_database_budget_rejects_unbounded_values(budget: float) -> None:
    """The operator cannot accidentally disable the operation deadline."""
    with pytest.raises(ValidationError, match="retrieval_database_budget_s"):
        SelfHostSettings(deployment_id=uuid4(), retrieval_database_budget_s=budget)


def test_retrieval_database_budget_is_environment_configurable_and_deployment_local(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicit deployment policy wins without mutating another deployment."""
    monkeypatch.setenv("REMEMBERSTACK_SELFHOST_RETRIEVAL_DATABASE_BUDGET_S", "240")
    from_env = SelfHostSettings(deployment_id=uuid4())
    explicit = SelfHostSettings(deployment_id=uuid4(), retrieval_database_budget_s=75)
    assert from_env.retrieval_database_budget_s == 240
    assert explicit.retrieval_database_budget_s == 75


@pytest.mark.parametrize("budget", [0.0, -1.0, 3601.0, float("inf"), float("nan")])
def test_query_engine_rejects_invalid_database_budget(budget: float) -> None:
    """Direct library composition enforces the same finite positive contract."""
    from rememberstack.surfaces import QueryEngine

    with pytest.raises(ValueError, match="finite and positive"):
        QueryEngine(
            engine=MagicMock(),
            search_index=MagicMock(),
            model_provider=MagicMock(),
            embedding_model="budget-test",
            database_budget_seconds=budget,
        )


def test_query_engine_database_budget_does_not_leak_between_instances() -> None:
    """Two deployments can choose different deadlines in the same process."""
    from rememberstack.surfaces import QueryEngine

    first = QueryEngine(
        engine=MagicMock(),
        search_index=MagicMock(),
        model_provider=MagicMock(),
        embedding_model="budget-test",
        database_budget_seconds=240,
    )
    second = QueryEngine(
        engine=MagicMock(),
        search_index=MagicMock(),
        model_provider=MagicMock(),
        embedding_model="budget-test",
        database_budget_seconds=75,
    )
    assert first.database_budget_seconds == 240
    assert second.database_budget_seconds == 75


@pytest.mark.parametrize(
    ("route", "reported"),
    (("openrouter", "openrouter"), ("", "openrouter"), ("typesafe", None)),
)
def test_model_bindings_omit_systemone_route_only_on_the_direct_route(
    monkeypatch: pytest.MonkeyPatch, route: str, reported: str | None
) -> None:
    """Direct-TypeSafe deployments keep byte-identical bindings; the default is OpenRouter."""
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("REMEMBERSTACK_FACT_ADJUDICATION_ENGINE", "jev")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "none")
    if route:
        monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", route)
    else:
        monkeypatch.delenv("REMEMBERSTACK_TYPESAFE_ROUTE", raising=False)

    bindings = _model_bindings()

    assert bindings.get("systemone_route") == reported
    assert "test-key" not in bindings.values()


@pytest.mark.parametrize(
    "stage", (PipelineStage.NORMALIZE_RELATIONS, PipelineStage.ADJUDICATE_OBSERVATIONS)
)
def test_jev_via_openrouter_uses_each_deployments_own_key(
    monkeypatch: pytest.MonkeyPatch, stage: PipelineStage
) -> None:
    """A multi-deployment host gives every deployment its own key and ZDR flag."""
    import sqlalchemy

    from rememberstack.adapters.openrouter import OpenRouterSettings
    from rememberstack.profiles.selfhost import SelfHostProfile

    monkeypatch.setenv("REMEMBERSTACK_FACT_ADJUDICATION_ENGINE", "jev")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", "openrouter")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_BACKUP", "none")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_API_KEY", "process-typesafe-key")
    engine = sqlalchemy.create_engine("postgresql+psycopg://unused@127.0.0.1:1/none")
    seen: list[tuple[str | None, str, bool]] = []
    try:
        for key in ("project-a-key", "project-b-key"):
            profile = SelfHostProfile(
                settings=SelfHostSettings(deployment_id=uuid4()),
                engine=engine,
                raw_store=MagicMock(),
                artifact_store=MagicMock(),
                corpusfs_store=MagicMock(),
                model_provider=MagicMock(),
                model_provider_settings=OpenRouterSettings(api_key=key, zdr=True),
            )
            handler = profile._handler(stage=stage)  # noqa: SLF001 - wiring seam
            client = handler._observation_adjudicator._systemone_provider  # type: ignore[attr-defined]  # noqa: SLF001
            seen.append(
                (client._settings.api_key, client._settings.base_url, client._zdr)
            )  # noqa: SLF001
            client.close()
    finally:
        engine.dispose()

    assert seen == [
        ("project-a-key", "https://openrouter.ai/api/v1", True),
        ("project-b-key", "https://openrouter.ai/api/v1", True),
    ]


def test_compose_reads_the_retention_policy_only_from_dotenv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The engine ZDR flag and the embedding allowlist come only from ``.env``.

    An ``environment:`` entry outranks ``env_file``, so ``${VAR:-false}`` or
    ``${VAR-false}`` would let a shell export, or an alternate ``--env-file``
    that omits the key, silently override or clear what ``.env`` sets. With no
    entry, every app service gets ``.env``'s value through ``env_file``, and a
    blank value there stops startup instead of reading as ``false``.
    """
    from pydantic import ValidationError
    import yaml

    from rememberstack.adapters.converters.image_ocr_description import (
        ImageDescriptionSettings,
    )
    from rememberstack.adapters.openrouter import OpenRouterSettings

    compose = (_ROOT / "compose.yaml").read_text(encoding="utf-8")
    services = yaml.safe_load(compose)["services"]
    policy = (
        "REMEMBERSTACK_OPENROUTER_ZDR",
        "REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ONLY",
    )
    for name in ("setup", "api", "worker-convert", "worker-llm", "projections"):
        service = services[name]
        assert service["env_file"] == [{"path": ".env", "required": False}]
        assert not set(policy) & set(service.get("environment", {}))
    example = (_ROOT / ".env.example").read_text(encoding="utf-8")
    for name in policy:
        assert f"# {name}=" in example

    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("REMEMBERSTACK_IMAGE_DESCRIPTION_API_KEY", "test-key")
    assert OpenRouterSettings().zdr is False  # pyright: ignore[reportCallIssue]
    assert ImageDescriptionSettings().zdr is False  # pyright: ignore[reportCallIssue]
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_ZDR", "")
    with pytest.raises(ValidationError, match="zdr"):
        OpenRouterSettings()  # pyright: ignore[reportCallIssue]
    monkeypatch.setenv("REMEMBERSTACK_IMAGE_DESCRIPTION_ZDR", "")
    with pytest.raises(ValidationError, match="zdr"):
        ImageDescriptionSettings()  # pyright: ignore[reportCallIssue]


def test_stages_compose_the_base_refresher_and_no_convergence(tmp_path: Path) -> None:
    """D166 §15 item 13: every stage that publishes profiles is composed with
    the base ``EntityProfileRefresher``. Nothing nominates, gathers, attests or
    clusters inside a stage any more; identity work is the periodic job's."""
    from sqlalchemy import create_engine

    from rememberstack.adapters.openrouter import OpenRouterSettings
    from rememberstack.adapters.selfhost.object_store import LocalFSObjectStore
    from rememberstack.adapters.testing import FakeModelProvider
    from rememberstack.profiles.selfhost import SelfHostProfile
    from rememberstack.spine import EntityProfileRefresher
    from rememberstack.spine import ReviewQueue

    engine = create_engine(  # never connected: composition only
        "postgresql+psycopg://unused:unused@127.0.0.1:1/unused"
    )
    stores = [
        LocalFSObjectStore(root=tmp_path / name)
        for name in ("raw", "artifacts", "corpus")
    ]
    profile = SelfHostProfile(
        settings=SelfHostSettings(deployment_id=uuid4()),
        engine=engine,
        raw_store=stores[0],  # type: ignore[arg-type]
        artifact_store=stores[1],  # type: ignore[arg-type]
        corpusfs_store=stores[2],  # type: ignore[arg-type]
        model_provider=FakeModelProvider(),
        model_provider_settings=OpenRouterSettings(api_key="unused"),
    )
    for stage in (
        PipelineStage.NORMALIZE_RELATIONS,
        PipelineStage.ADJUDICATE_OBSERVATIONS,
        PipelineStage.ADJUDICATE_SUPERSESSION,
        PipelineStage.RECONCILE,
        PipelineStage.LABEL_RELATION,
    ):
        handler = profile._handler(stage=stage)  # pyright: ignore[reportPrivateUsage]
        refresher = vars(handler)["_profile_refresher"]
        assert type(refresher) is EntityProfileRefresher, stage
        review_queue = vars(handler).get("_review_queue")
        if review_queue is not None:
            assert isinstance(review_queue, ReviewQueue)
            assert type(vars(review_queue)["_profile_refresher"]) is (
                EntityProfileRefresher
            )
    import rememberstack.spine as spine

    assert not hasattr(spine, "ConvergingProfileRefresher")
    assert not hasattr(spine, "EntityClusterer")
