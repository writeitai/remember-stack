"""Thin CLI wiring for the operator commands."""

import json
from uuid import UUID

import pytest
import sqlalchemy

from remember.cli import main as cli_main
from rememberstack.core import STOCK_CONVERSION_ROUTE_NAMES
from rememberstack.spine import graph_catalog as graph_catalog_module
from rememberstack.spine import GraphCatalogEnsureResult
from rememberstack.spine import settings as settings_module

_DEPLOYMENT_ID = UUID("74000000-0000-0000-0000-000000000001")


class _Settings:
    def sqlalchemy_url(self) -> str:
        return "postgresql+psycopg://unused"


class _Engine:
    def __init__(self) -> None:
        self.disposed = False

    def dispose(self) -> None:
        self.disposed = True


def _serve_deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for the spine's one ``deployments`` row without a database."""
    from rememberstack.profiles.selfhost_operations import SelfHostOperations

    monkeypatch.setattr(
        SelfHostOperations, "deployment_id", lambda _self: _DEPLOYMENT_ID
    )


def test_ops_has_no_second_snapshot_builder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Snapshots are built only by `project --plane p3`, which writes to the
    store the mount publisher reads; `ops` offers no local-directory variant."""
    monkeypatch.setenv("REMEMBERSTACK_INTERNAL_OPS", "1")
    with pytest.raises(SystemExit):
        cli_main(["ops", "rebuild", "--deployment", str(_DEPLOYMENT_ID)])


def test_ops_graph_catalog_ensure_prints_semantic_diagnostics(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The operator command exposes semantic repair evidence as JSON."""
    engine = _Engine()
    monkeypatch.setenv("REMEMBERSTACK_INTERNAL_OPS", "1")
    monkeypatch.setattr(settings_module, "load_database_settings", lambda: _Settings())
    monkeypatch.setattr(sqlalchemy, "create_engine", lambda _url: engine)
    monkeypatch.setattr(
        graph_catalog_module,
        "ensure_graph_catalog",
        lambda *, engine: GraphCatalogEnsureResult(
            ready=True,
            changed=True,
            problems_before=("graph source views missing",),
            problems_after=(),
        ),
    )

    result = cli_main(["ops", "graph-catalog", "ensure"])

    assert result == 0
    assert json.loads(capsys.readouterr().out) == {
        "changed": True,
        "problems_after": [],
        "problems_before": ["graph source views missing"],
        "ready": True,
    }
    assert engine.disposed is True


@pytest.mark.parametrize("ocr_key", ["", "test-key"])
def test_ops_resume_no_route_uses_configured_routes_and_prints_released_ids(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], ocr_key: str
) -> None:
    """The resume command releases PDF only when OCR is configured."""
    from rememberstack.spine import WorkLedger

    engine = _Engine()
    calls: list[dict[str, object]] = []
    monkeypatch.setenv("REMEMBERSTACK_INTERNAL_OPS", "1")
    monkeypatch.setenv("REMEMBERSTACK_SELFHOST_DEPLOYMENT_ID", str(_DEPLOYMENT_ID))
    monkeypatch.setenv(
        "REMEMBERSTACK_SELFHOST_CONVERSION_ROUTES", '{"text/plain":"passthrough"}'
    )
    monkeypatch.setenv("REMEMBERSTACK_MISTRAL_OCR_API_KEY", ocr_key)
    monkeypatch.setattr(settings_module, "load_database_settings", lambda: _Settings())
    monkeypatch.setattr(sqlalchemy, "create_engine", lambda _url: engine)
    _serve_deployment(monkeypatch)

    def resume(_self: WorkLedger, *, routable_mimes: object) -> tuple[UUID, ...]:
        """Record the validated route table without a database dependency."""
        calls.append({"routes": routable_mimes})
        return (_DEPLOYMENT_ID,)

    monkeypatch.setattr(WorkLedger, "resume_no_route", resume)
    assert (
        cli_main(["ops", "resume-no-route", "--deployment", str(_DEPLOYMENT_ID)]) == 0
    )
    # The overlay keeps stock routes, but PDF remains parked without OCR.
    expected_routes = set(STOCK_CONVERSION_ROUTE_NAMES)
    if not ocr_key:
        expected_routes.remove("application/pdf")
    assert calls == [{"routes": frozenset(expected_routes)}]
    assert json.loads(capsys.readouterr().out) == {"released": [str(_DEPLOYMENT_ID)]}
    assert engine.disposed


def test_ops_converge_identities_refuses_while_the_facts_layer_is_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D166 §10: the command exits 1 with a clear code when facts are disabled,
    checking the stored gate before it composes the profile or a Jev client."""
    from types import SimpleNamespace

    from rememberstack.profiles import selfhost as selfhost_module
    from rememberstack.spine import identity_convergence as convergence_module

    engine = _Engine()
    checked: list[object] = []
    monkeypatch.setenv("REMEMBERSTACK_INTERNAL_OPS", "1")
    monkeypatch.setattr(settings_module, "load_database_settings", lambda: _Settings())
    monkeypatch.setattr(sqlalchemy, "create_engine", lambda _url: engine)
    _serve_deployment(monkeypatch)

    def held(*, engine: object) -> bool:
        checked.append(engine)
        return True

    def never(*_: object, **__: object) -> None:
        raise AssertionError("a held deployment must not compose a profile")

    monkeypatch.setattr(convergence_module, "identity_convergence_held", held)
    monkeypatch.setattr(
        selfhost_module.EngineSettings,
        "from_env",
        lambda: SimpleNamespace(
            deployment=SimpleNamespace(deployment_id=_DEPLOYMENT_ID)
        ),
    )
    monkeypatch.setattr(selfhost_module.SelfHostProfile, "from_settings", never)
    result = cli_main(
        ["ops", "converge-identities", "--deployment", str(_DEPLOYMENT_ID)]
    )
    assert result == 1
    assert checked == [engine]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "facts layer of deployment" in captured.err
    assert "identity_convergence_held" in captured.err
    assert "REMEMBERSTACK_SELFHOST_FACTS_LAYER=true" in captured.err
    assert engine.disposed


def test_ops_converge_identities_refuses_a_generation_mismatch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D166 §10: when this process's generation is not the recorded target the
    command refuses before releasing or taking any request, prints the report
    with ``stopped_because = generation_mismatch`` and the generation, and
    exits non-zero."""
    from types import SimpleNamespace

    from rememberstack.profiles import selfhost as selfhost_module
    from rememberstack.spine import identity_convergence as convergence_module
    from rememberstack.spine.identity_convergence import IdentityGenerationStatus
    from rememberstack.spine.identity_convergence import IdentityStatus
    from rememberstack.spine.identity_convergence import OUTCOMES

    engine = _Engine()
    monkeypatch.setenv("REMEMBERSTACK_INTERNAL_OPS", "1")
    monkeypatch.setattr(settings_module, "load_database_settings", lambda: _Settings())
    monkeypatch.setattr(sqlalchemy, "create_engine", lambda _url: engine)
    monkeypatch.setattr(
        convergence_module, "identity_convergence_held", lambda **_: False
    )
    _serve_deployment(monkeypatch)

    class _Convergence:
        def status(self) -> IdentityStatus:
            return IdentityStatus(
                requests=3,
                oldest_age_s=1.0,
                remaining={"unparked": 3, "parked": 0},
                error_codes={},
                generation=IdentityGenerationStatus(
                    target="the-target", seeded_at=None, this_process="an-older-process"
                ),
                current_guard_refusals={"hub": 0, "closure": 0},
                outcomes=dict.fromkeys(OUTCOMES, 0),
            )

        def release_parked(self, **_: object) -> int:
            raise AssertionError("a mismatched generation releases nothing")

        def run(self, **_: object) -> None:
            raise AssertionError("a mismatched generation takes no request")

    class _Profile:
        def check_deployment(self) -> None:
            pass

        def identity_convergence(self) -> _Convergence:
            return _Convergence()

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        selfhost_module.EngineSettings,
        "from_env",
        lambda: SimpleNamespace(
            deployment=SimpleNamespace(deployment_id=_DEPLOYMENT_ID)
        ),
    )
    monkeypatch.setattr(
        selfhost_module.SelfHostProfile, "from_settings", lambda _settings: _Profile()
    )
    result = cli_main(
        [
            "ops",
            "converge-identities",
            "--deployment",
            str(_DEPLOYMENT_ID),
            "--until-settled",
            "--retry-parked",
        ]
    )
    assert result == 1
    report = json.loads(capsys.readouterr().out)
    assert report["stopped_because"] == "generation_mismatch"
    assert report["settled"] is False
    assert report["generation"] == {
        "target": "the-target",
        "seeded_at": None,
        "this_process": "an-older-process",
    }
    assert report["released_parked"] == 0 and report["runs"] == 0
    assert report["remaining"] == {"unparked": 3, "parked": 0}
    assert engine.disposed
