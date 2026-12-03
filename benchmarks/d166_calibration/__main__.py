"""D166 calibration harness (design §11); procedure in ``benchmarks/d166.md``.

Subcommands: ``extract`` (one restored store), ``synthesize``, ``sample``,
``estimate``, ``run`` (paid; needs ``--authorized-budget-usd``),
``merge-labels`` and ``analyze``. Only ``run`` calls a provider.
"""

import argparse
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import UUID

from benchmarks.d166_calibration.analyze import analyze
from benchmarks.d166_calibration.analyze import markdown
from benchmarks.d166_calibration.fixture import estimate
from benchmarks.d166_calibration.fixture import merge_labels
from benchmarks.d166_calibration.fixture import read_jsonl
from benchmarks.d166_calibration.fixture import sample
from benchmarks.d166_calibration.fixture import sample_report
from benchmarks.d166_calibration.fixture import write_jsonl
from benchmarks.d166_calibration.run import BudgetNotAuthorizedError
from benchmarks.d166_calibration.run import run
from benchmarks.d166_calibration.run import wire_model
from benchmarks.d166_calibration.synthesize import synthesize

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

    command = commands.add_parser("sample", help="stratified unlabelled fixture")
    command.add_argument("--extracted", required=True, nargs="+", type=Path)
    command.add_argument("--synthetic", required=True, type=Path)
    command.add_argument("--main-real", type=int, default=300)
    command.add_argument("--guarded-real", type=int, default=200)
    command.add_argument("--out", type=Path, default=FIXTURE)

    command = commands.add_parser("estimate", help="Jev calls and spend; no calls")
    command.add_argument("--fixture", type=Path, default=FIXTURE)

    command = commands.add_parser("run", help="paid: ask Jev in both orders")
    command.add_argument("--fixture", type=Path, default=FIXTURE)
    command.add_argument("--answers", required=True, type=Path)
    command.add_argument("--release", default="jev-1.14")
    command.add_argument("--authorized-budget-usd", type=Decimal)

    command = commands.add_parser("merge-labels", help="fold labeller JSONL in")
    command.add_argument("--fixture", type=Path, default=FIXTURE)
    command.add_argument("--labels", required=True, nargs=2, type=Path)
    command.add_argument("--adjudication", type=Path)
    command.add_argument("--out", type=Path, default=FIXTURE)

    command = commands.add_parser("analyze", help="thresholds from labels + answers")
    command.add_argument("--fixture", type=Path, default=FIXTURE)
    command.add_argument("--answers", required=True, type=Path)

    args = parser.parse_args()
    report: Any
    if args.command == "extract":
        report = _extract(args)
    elif args.command == "synthesize":
        records = synthesize()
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
    elif args.command == "estimate":
        report = estimate(records=read_jsonl(path=args.fixture))
    elif args.command == "run":
        report = _run(args)
    elif args.command == "merge-labels":
        merged, report = merge_labels(
            fixture=read_jsonl(path=args.fixture),
            labellers=[read_jsonl(path=path) for path in args.labels],
            adjudication=read_jsonl(path=args.adjudication)
            if args.adjudication
            else [],
        )
        write_jsonl(path=args.out, records=merged)
    else:
        result = analyze(
            fixture=read_jsonl(path=args.fixture), answers=read_jsonl(path=args.answers)
        )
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


def _run(args: argparse.Namespace) -> dict[str, Any]:
    """Build the deployment's primary Jev client; refuse without a budget."""
    if args.authorized_budget_usd is None:
        raise SystemExit(
            "refusing the paid run: pass --authorized-budget-usd with the budget "
            "the owner authorized"
        )
    from rememberstack.adapters import OpenRouterSettings  # noqa: PLC0415
    from rememberstack.adapters.typesafe import TypeSafeSettings  # noqa: PLC0415
    from rememberstack.adapters.typesafe import TypeSafeSystemOneClient  # noqa: PLC0415

    settings = TypeSafeSettings()
    client = TypeSafeSystemOneClient(
        settings=settings,
        openrouter=OpenRouterSettings.model_validate({})
        if settings.route == "openrouter"
        else None,
    )
    try:
        return run(
            records=read_jsonl(path=args.fixture),
            client=client,
            release=args.release,
            model=wire_model(release=args.release, route=settings.route),
            authorized_budget_usd=args.authorized_budget_usd,
            answers_path=args.answers,
        )
    except BudgetNotAuthorizedError as error:
        raise SystemExit(str(error)) from error
    finally:
        client.close()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    main()
