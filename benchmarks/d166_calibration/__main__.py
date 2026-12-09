"""D166 calibration harness (design §11); procedure in ``benchmarks/d166.md``.

Fixture preparation, estimates, labelling and analysis run offline.
``run`` and ``recognition-run`` call Jev through TypeSafe direct or
OpenRouter and require ``--max-calls``. ``recognition-score`` calls the
deployment's embedding model for production T3. ``replay`` uses TypeSafe
direct for Jev and OpenRouter for embeddings on a private restored clone.
"""

import argparse
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx

from benchmarks.d166_calibration import recognition
from benchmarks.d166_calibration.analyze import AnalysisRefusedError
from benchmarks.d166_calibration.analyze import analyze
from benchmarks.d166_calibration.analyze import markdown
from benchmarks.d166_calibration.fixture import estimate
from benchmarks.d166_calibration.fixture import export_votes
from benchmarks.d166_calibration.fixture import merge_labels
from benchmarks.d166_calibration.fixture import read_jsonl
from benchmarks.d166_calibration.fixture import sample
from benchmarks.d166_calibration.fixture import sample_report
from benchmarks.d166_calibration.fixture import write_jsonl
from benchmarks.d166_calibration.recognition_cases import real_cases
from benchmarks.d166_calibration.recognition_cases import synthetic_cases
from benchmarks.d166_calibration.run import check_endpoint
from benchmarks.d166_calibration.run import check_run
from benchmarks.d166_calibration.run import run
from benchmarks.d166_calibration.run import RunRefusedError
from benchmarks.d166_calibration.run import wire_model
from benchmarks.d166_calibration.synthesize import synthesize
from benchmarks.d166_calibration.upgrade import upgrade_pairs
from rememberstack.adapters.openrouter import OpenRouterSettings
from rememberstack.adapters.typesafe import TypeSafeSettings
from rememberstack.adapters.typesafe import TypeSafeSystemOneClient

FIXTURE = Path(__file__).with_name("candidates.jsonl.gz")


def main() -> None:
    """Parse the subcommand and run it; print a JSON report."""
    parser = argparse.ArgumentParser(prog="python -m benchmarks.d166_calibration")
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("extract", help="candidate pairs of one store")
    command.add_argument("--database-url", required=True)
    command.add_argument("--store", required=True, help="e.g. conv-26")
    command.add_argument("--deployment-id", type=UUID)
    command.add_argument("--out", required=True, type=Path)

    command = commands.add_parser("synthesize", help="synthetic failure classes")
    command.add_argument("--out", required=True, type=Path)

    command = commands.add_parser("upgrade-d174", help="rebuild D174 pairs offline")
    command.add_argument("--fixture", type=Path, required=True, help="historical pairs")
    command.add_argument("--out", type=Path, required=True)

    command = commands.add_parser("sample", help="stratified unlabelled fixture")
    command.add_argument("--extracted", required=True, nargs="+", type=Path)
    command.add_argument("--synthetic", required=True, type=Path)
    command.add_argument("--main-real", type=int, default=300)
    command.add_argument("--guarded-real", type=int, default=200)
    # never the checked-in fixture: it holds the votes until they are folded in
    command.add_argument("--out", type=Path, required=True)

    command = commands.add_parser("export-votes", help="the fixture's vote files")
    command.add_argument("--fixture", type=Path, default=FIXTURE)
    command.add_argument("--out", type=Path, required=True, help="a directory")

    command = commands.add_parser("estimate", help="Jev calls and spend; no calls")
    command.add_argument("--fixture", type=Path, default=FIXTURE)
    command.add_argument("--release", default="jev-1.14")

    command = commands.add_parser("run", help="paid: ask Jev in both orders")
    command.add_argument("--fixture", type=Path, default=FIXTURE)
    command.add_argument("--answers", required=True, type=Path)
    command.add_argument("--release", default="jev-1.14")
    command.add_argument("--max-calls", type=int)

    command = commands.add_parser("merge-labels", help="fold labeller JSONL in")
    command.add_argument("--fixture", type=Path, default=FIXTURE)
    command.add_argument("--labels", required=True, nargs=2, type=Path)
    command.add_argument("--adjudication", type=Path)
    command.add_argument(
        "--cross-check", type=Path, help="the cross-family labeller's votes"
    )
    command.add_argument("--out", type=Path, default=FIXTURE)

    command = commands.add_parser("analyze", help="thresholds from labels + answers")
    command.add_argument("--fixture", type=Path, default=FIXTURE)
    command.add_argument("--answers", required=True, type=Path)

    command = commands.add_parser(
        "replay", help="paid: settle a private store clone with auto-merge on"
    )
    command.add_argument("--database-url", required=True)
    command.add_argument("--store", required=True, help="e.g. conv-26")
    command.add_argument("--fixture", type=Path, default=FIXTURE)
    command.add_argument("--max-calls", type=int, required=True)
    command.add_argument("--max-wait-s", type=float, default=1800.0)

    command = commands.add_parser("recognition-build", help="D167 cases; no calls")
    command.add_argument("--d166-fixture", type=Path, default=FIXTURE)
    command.add_argument(
        "--reuse-votes-from",
        type=Path,
        help="carry validated historical real-case votes",
    )
    command.add_argument("--out", type=Path, required=True)

    command = commands.add_parser(
        "recognition-score", help="paid embeddings: production's T3 and routing"
    )
    command.add_argument("--fixture", type=Path, required=True)
    command.add_argument("--out", type=Path, required=True)

    command = commands.add_parser(
        "recognition-refresh-routing",
        help="offline: rebuild routing from stored T3 scores",
    )
    command.add_argument("--fixture", type=Path, required=True)
    command.add_argument("--out", type=Path, required=True)

    command = commands.add_parser("recognition-packets", help="real-case packets")
    command.add_argument("--fixture", type=Path, default=recognition.FIXTURE)
    command.add_argument("--out", type=Path, required=True)

    command = commands.add_parser("recognition-merge-labels", help="fold votes in")
    command.add_argument("--fixture", type=Path, default=recognition.FIXTURE)
    command.add_argument("--labels", required=True, nargs=2, type=Path)
    command.add_argument("--adjudication", type=Path)
    command.add_argument("--cross-check", type=Path)
    command.add_argument("--out", type=Path, default=recognition.FIXTURE)

    command = commands.add_parser("recognition-estimate", help="T4 calls; no calls")
    command.add_argument("--fixture", type=Path, default=recognition.FIXTURE)
    command.add_argument("--release", default="jev-1.14")

    command = commands.add_parser("recognition-run", help="paid: one Jev T4 per case")
    command.add_argument("--fixture", type=Path, default=recognition.FIXTURE)
    command.add_argument("--answers", required=True, type=Path)
    command.add_argument("--release", default="jev-1.14")
    command.add_argument("--max-calls", type=int)

    command = commands.add_parser("recognition-analyze", help="t4_match_accept")
    command.add_argument("--fixture", type=Path, default=recognition.FIXTURE)
    command.add_argument("--answers", required=True, type=Path)
    command.add_argument("--release", default="jev-1.14")

    args = parser.parse_args()
    if args.command.startswith("recognition-"):
        _recognition(args)
        return
    report: Any
    if args.command == "extract":
        report = _extract(args)
    elif args.command == "synthesize":
        records = synthesize()
        write_jsonl(path=args.out, records=records)
        report = sample_report(records=records)
    elif args.command == "upgrade-d174":
        if args.out.resolve() == args.fixture.resolve():
            parser.error("upgrade-d174 needs a separate output path")
        records = upgrade_pairs(historical=read_jsonl(path=args.fixture))
        write_jsonl(path=args.out, records=records)
        report = sample_report(records=records)
    elif args.command == "sample":
        records = sample(
            extracted=[r for path in args.extracted for r in read_jsonl(path=path)],
            synthetic=read_jsonl(path=args.synthetic),
            main_real=args.main_real,
            guarded_real=args.guarded_real,
        )
        write_jsonl(path=args.out, records=records)
        report = sample_report(records=records)
    elif args.command == "export-votes":
        files = export_votes(records=read_jsonl(path=args.fixture))
        for labeller, rows in files.items():
            write_jsonl(path=args.out / f"{labeller}.jsonl", records=rows)
        report = {labeller: len(rows) for labeller, rows in files.items()}
    elif args.command == "estimate":
        route = TypeSafeSettings().route
        report = estimate(
            records=read_jsonl(path=args.fixture),
            model=wire_model(release=args.release, route=route),
            route=route,
        )
    elif args.command == "run":
        report = _run(args)
    elif args.command == "replay":
        report = _replay(args)
    elif args.command == "merge-labels":
        merged, report = merge_labels(
            fixture=read_jsonl(path=args.fixture),
            labellers=[read_jsonl(path=path) for path in args.labels],
            adjudication=read_jsonl(path=args.adjudication)
            if args.adjudication
            else [],
            cross_check=read_jsonl(path=args.cross_check) if args.cross_check else [],
        )
        write_jsonl(path=args.out, records=merged)
    else:
        try:
            result = analyze(
                fixture=read_jsonl(path=args.fixture),
                rows=read_jsonl(path=args.answers),
            )
        except AnalysisRefusedError as error:
            raise SystemExit(f"refusing the analysis: {error}") from error
        print(
            markdown(
                report=result,
                fixture_sha256=_sha256(args.fixture),
                answers_sha256=_sha256(args.answers),
            )
        )
        return
    print(json.dumps(report, indent=2, sort_keys=True))


def _extract(args: argparse.Namespace) -> dict[str, Any]:
    from sqlalchemy import create_engine  # noqa: PLC0415
    from sqlalchemy.pool import NullPool  # noqa: PLC0415

    from benchmarks.d166_calibration.extract import extract_store  # noqa: PLC0415

    records, summary = extract_store(
        engine=create_engine(args.database_url, poolclass=NullPool),
        store=args.store,
        deployment_id=args.deployment_id,
    )
    write_jsonl(path=args.out, records=records)
    return summary


def _check_run_endpoint(settings: TypeSafeSettings) -> OpenRouterSettings | None:
    if settings.route == "openrouter":
        openrouter = OpenRouterSettings.model_validate({})
        check_endpoint(base_url=openrouter.base_url, route=settings.route)
        return openrouter
    check_endpoint(base_url=settings.base_url, route=settings.route)
    return None


def _run(args: argparse.Namespace) -> dict[str, Any]:
    """Ask through the deployment's selected Jev route."""
    settings = TypeSafeSettings()
    records = read_jsonl(path=args.fixture)
    try:
        # every refusal is checked before a client is built
        openrouter = _check_run_endpoint(settings)
        check_run(
            records=records,
            route=settings.route,
            release=args.release,
            max_calls=args.max_calls,
        )
        client = TypeSafeSystemOneClient(settings=settings, openrouter=openrouter)
        try:
            return run(
                records=records,
                client=client,
                route=settings.route,
                release=args.release,
                max_calls=args.max_calls,
                answers_path=args.answers,
            )
        finally:
            client.close()
    except RunRefusedError as error:
        raise SystemExit(f"refusing the paid run: {error}") from error


def _replay(args: argparse.Namespace) -> dict[str, Any]:
    """Settle one private clone through the engine's job (design §15).

    Jev is asked through TypeSafe's direct route under a hard call limit;
    merged survivors' profiles are re-embedded through OpenRouter, as the
    deployment does.
    """
    from sqlalchemy import create_engine  # noqa: PLC0415
    from sqlalchemy.pool import NullPool  # noqa: PLC0415

    from benchmarks.d166_calibration.replay import CappedSystemOne  # noqa: PLC0415
    from benchmarks.d166_calibration.replay import replay_store  # noqa: PLC0415
    from rememberstack.adapters import OpenRouterModelProvider  # noqa: PLC0415
    from rememberstack.spine.identity_convergence import (  # noqa: PLC0415
        IdentityConvergenceSettings,
    )
    from rememberstack.workers import P1Settings  # noqa: PLC0415

    settings = TypeSafeSettings()
    release = IdentityConvergenceSettings.model_construct().jev_release
    try:
        check_endpoint(base_url=settings.base_url)
        if settings.route != "typesafe":
            raise RunRefusedError(
                "the replay supports only REMEMBERSTACK_TYPESAFE_ROUTE=typesafe"
            )
        if args.max_calls <= 0:
            raise RunRefusedError("the replay needs a positive --max-calls")
    except RunRefusedError as error:
        raise SystemExit(f"refusing the replay: {error}") from error
    client = TypeSafeSystemOneClient(settings=settings)
    provider = OpenRouterModelProvider(settings=OpenRouterSettings.model_validate({}))
    engine = create_engine(args.database_url, poolclass=NullPool)
    try:
        return replay_store(
            engine=engine,
            store=args.store,
            fixture=read_jsonl(path=args.fixture),
            systemone=CappedSystemOne(client=client, max_calls=args.max_calls),
            wire_model=client.wire_model_id(release),
            model_provider=provider,
            embedding_model=P1Settings.model_validate({}).embedding_model,
            max_wait_s=args.max_wait_s,
        )
    finally:
        client.close()
        engine.dispose()


def _recognition(args: argparse.Namespace) -> None:
    """The D167 subcommands; each prints a JSON report or the markdown."""
    report: Any
    if args.command == "recognition-build":
        d166 = read_jsonl(path=args.d166_fixture)
        records = [*real_cases(d166=d166), *synthetic_cases()]
        if args.reuse_votes_from:
            if args.out.resolve() == args.reuse_votes_from.resolve():
                raise SystemExit("recognition-build needs a separate output path")
            records = recognition.reuse_votes(
                records=records, historical=read_jsonl(path=args.reuse_votes_from)
            )
        write_jsonl(path=args.out, records=records)
        report = {"cases": len(records), "by_class": _classes(records)}
    elif args.command == "recognition-score":
        report = _recognition_score(args)
    elif args.command == "recognition-refresh-routing":
        records = recognition.refresh_routing(records=read_jsonl(path=args.fixture))
        write_jsonl(path=args.out, records=records)
        report = {"cases": len(records), "routing": _routing(records)}
    elif args.command == "recognition-packets":
        rows = recognition.packets(records=read_jsonl(path=args.fixture))
        write_jsonl(path=args.out, records=rows)
        report = {"packets": len(rows)}
    elif args.command == "recognition-merge-labels":
        merged, report = merge_labels(
            fixture=read_jsonl(path=args.fixture),
            labellers=[read_jsonl(path=path) for path in args.labels],
            adjudication=read_jsonl(path=args.adjudication)
            if args.adjudication
            else [],
            cross_check=read_jsonl(path=args.cross_check) if args.cross_check else [],
            allowed_states=recognition.labelling_states,
        )
        write_jsonl(path=args.out, records=merged)
    elif args.command == "recognition-estimate":
        route = TypeSafeSettings().route
        report = recognition.estimate(
            records=read_jsonl(path=args.fixture),
            model=wire_model(release=args.release, route=route),
            route=route,
        )
    elif args.command == "recognition-run":
        report = _recognition_run(args)
    else:
        try:
            result = recognition.analyze(
                fixture=read_jsonl(path=args.fixture),
                rows=read_jsonl(path=args.answers),
                release=args.release,
            )
        except recognition.RecognitionRefusedError as error:
            raise SystemExit(f"refusing the analysis: {error}") from error
        print(
            recognition.markdown(
                report=result,
                fixture_sha256=_sha256(args.fixture),
                answers_sha256=_sha256(args.answers),
            )
        )
        return
    print(json.dumps(report, indent=2, sort_keys=True))


def _classes(records: list[dict[str, Any]]) -> dict[str, int]:
    found: dict[str, int] = {}
    for record in records:
        key = f"{record['source']['class']}|{record['expected']}"
        found[key] = found.get(key, 0) + 1
    return dict(sorted(found.items()))


def _recognition_score(args: argparse.Namespace) -> dict[str, Any]:
    """Embed with the deployment's embedding model over OpenRouter (T3)."""
    from rememberstack.adapters.openrouter import (
        OpenRouterModelProvider,  # noqa: PLC0415
    )
    from rememberstack.model import EmbeddingRequest  # noqa: PLC0415
    from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS  # noqa: PLC0415

    model = recognition.EMBEDDING_MODEL
    provider = OpenRouterModelProvider(settings=OpenRouterSettings.model_validate({}))
    spent: list[str] = []

    def embed(texts: Any) -> Any:
        response = provider.embed(
            request=EmbeddingRequest(
                model=model, texts=tuple(texts), dimensions=P1_VECTOR_DIMENSIONS
            )
        )
        spent.append(str(response.usage.cost_usd))
        return response.vectors

    records = recognition.score(
        records=read_jsonl(path=args.fixture), embed=embed, model=model
    )
    write_jsonl(path=args.out, records=records)
    return {
        "cases": len(records),
        "embedding_model": model,
        "embedding_calls": len(spent),
        "embedding_usd": str(sum((Decimal(value) for value in spent), Decimal(0))),
        "routing": _routing(records),
    }


def _routing(records: list[dict[str, Any]]) -> dict[str, int]:
    found: dict[str, int] = {}
    for record in records:
        key = f"{record['routing']}|{record['expected']}"
        found[key] = found.get(key, 0) + 1
    return dict(sorted(found.items()))


def _recognition_run(args: argparse.Namespace) -> dict[str, Any]:
    """Ask through the deployment's selected Jev route."""
    settings = TypeSafeSettings()
    records = read_jsonl(path=args.fixture)
    try:
        openrouter = _check_run_endpoint(settings)
        recognition.check_run(
            records=records,
            route=settings.route,
            release=args.release,
            max_calls=args.max_calls,
        )
        reported: list[str | None] = [None]

        def remember_model(response: httpx.Response) -> None:
            response.read()
            try:
                body = response.json()
            except ValueError:
                body = None
            model = body.get("model") if isinstance(body, dict) else None
            reported[0] = model if isinstance(model, str) else None

        client = TypeSafeSystemOneClient(
            settings=settings,
            openrouter=openrouter,
            client=httpx.Client(
                timeout=settings.timeout_s, event_hooks={"response": [remember_model]}
            ),
        )
        try:
            return recognition.run(
                records=records,
                client=client,
                route=settings.route,
                release=args.release,
                max_calls=args.max_calls,
                answers_path=args.answers,
                provider_model=lambda: reported[0],
            )
        finally:
            client.close()
    except RunRefusedError as error:
        raise SystemExit(f"refusing the paid run: {error}") from error


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    main()
