"""D160/D161 handoff at the D163 revisions, with the actual reader roles."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
from typing import Any

from benchmarks import d163_qualification as qualification
from benchmarks.d163_qualification import BASELINE_HEAD
from benchmarks.d163_qualification import TARGET_HEAD
import psycopg
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.profiles.selfhost import _provision_query_role_password
from rememberstack.surfaces.query_sandbox.executor import QuerySandboxExecutor
from tests.spine.d163_scale_fixture import _expand_facts
from tests.spine.test_d163_eligibility_pg import _HEAD
from tests.spine.test_d163_eligibility_pg import Corpus
from tests.spine.test_d163_eligibility_pg import scratch_database
from tests.spine.test_d163_eligibility_pg import seed_corpus


def _connect(engine: Engine, *, role: str | None = None) -> psycopg.Connection:
    url = engine.url.set(drivername="postgresql", username=role or engine.url.username)
    return psycopg.connect(
        url.render_as_string(hide_password=False), options="-c jit=off"
    )


def _executor(
    engine: Engine, corpus: Corpus, manifest_hash: str
) -> QuerySandboxExecutor:
    executor = QuerySandboxExecutor(
        deployment_id=corpus.case.deployment_id,
        connect=lambda: _connect(
            engine, role=f"rememberstack_query_{engine.url.database}"
        ),
    )
    executor._manifest_hash = manifest_hash
    return executor


def test_d163_compare_detects_public_view_value_and_multiplicity_changes() -> None:
    # The harness compares records; the current engine seeds only the head.
    with scratch_database(_HEAD) as engine:
        corpus = seed_corpus(engine)
        with engine.begin() as connection:
            _expand_facts(connection, kind="observation", size=115)
        with _connect(engine) as connection:
            _provision_query_role_password(connection=connection, engine=engine)
        sandbox = _executor(engine, corpus, qualification.MANIFEST_BY_HEAD[TARGET_HEAD])
        case = corpus.case
        case_json = case.model_dump(mode="json")

        def snapshot(head: str) -> dict[str, Any]:
            record = qualification.capture(engine, case, timeout=20)
            sampler = qualification._SandboxSampler(sandbox)
            record["cuts"].update(
                qualification._sandbox_cut_rows(
                    sandbox, evaluated_at=case.evaluated_at, timeout_ms=20_000
                )
            )
            return {
                **record,
                "schema_head": head,
                "surface_manifest_hash": qualification.MANIFEST_BY_HEAD[head],
                "case": case_json,
                "sandbox_settings": {"jit": "off"},
                "sandbox": qualification._sandbox_queries(sampler, samples=0),
            }

        baseline = snapshot(BASELINE_HEAD)
        current = baseline["cuts"]["sandbox/facts_current"]
        assert len(baseline["cuts"]["beam/facts_sample_corrected"]) == len(current) > 40
        assert {
            datetime.fromisoformat(json.loads(row)["evaluated_at"]) for row in current
        } == {case.evaluated_at}
        cut = "sandbox/evidence_lineage"
        original = baseline["cuts"][cut]
        state = baseline["sandbox"]["evidence_lineage"]
        assert state["last_rows"] == state["limits"]["row_cap"] < len(original)
        assert state["truncation"] == "row_cap"
        with engine.begin() as connection:
            definition = connection.exec_driver_sql(
                "SELECT pg_get_viewdef('memory_v1.evidence_lineage'::regclass)"
            ).scalar_one()
            changed = definition.replace(
                "lineage.source_handle,", "'changed'::text AS source_handle,"
            )
            assert changed != definition
            connection.exec_driver_sql(
                f"CREATE OR REPLACE VIEW memory_v1.evidence_lineage AS {changed}"
            )
        target = snapshot(TARGET_HEAD)
        target["cuts"]["beam/facts_predicates"].reverse()
        with engine.connect() as connection:
            report = qualification.compare(connection, baseline, target)
            assert report["raw_batches_match"] and report["ordered_top_k_match"]
            assert all(report["sandbox_completion_matches"].values())
            assert {
                name: (counts["missing"], counts["extra"])
                for name, counts in report["cuts"].items()
                if counts["missing"] or counts["extra"]
            } == {cut: (len(original), len(original))}

            target["cuts"][cut] = [*reversed(original), original[0]]
            assert qualification.compare(connection, baseline, target)["cuts"][cut] == {
                "baseline": len(original),
                "target": len(original) + 1,
                "missing": 0,
                "extra": 1,
            }


def test_beam_oracle_includes_both_predicates_tied_at_the_cutoff() -> None:
    # The oracle reads the public views; the current engine seeds only the head.
    with scratch_database(_HEAD) as engine:
        corpus = seed_corpus(engine)
        with engine.begin() as connection:
            existing = connection.exec_driver_sql(
                "SELECT count(*) FROM relations"
            ).scalar_one()
            _expand_facts(connection, kind="relation", size=existing + 24)
            connection.execute(
                text("""
                    WITH added AS (
                        INSERT INTO predicates (predicate, description, tier)
                        SELECT 'other:cutoff-' || relation_id, 'Cutoff fixture', 'other'
                        FROM relations WHERE fact_label='multi_source' AND relation_id<>:seed
                        RETURNING predicate
                    )
                    UPDATE relations AS fact SET predicate=added.predicate FROM added
                    WHERE added.predicate='other:cutoff-' || fact.relation_id
                """),
                {"seed": corpus.facts["relation", "multi_source"]},
            )
        with _connect(engine) as connection:
            _provision_query_role_password(connection=connection, engine=engine)
        sandbox = _executor(engine, corpus, qualification.MANIFEST_BY_HEAD[TARGET_HEAD])
        cuts = qualification._sandbox_cut_rows(
            sandbox, evaluated_at=corpus.case.evaluated_at, timeout_ms=20_000
        )
        counts = Counter(
            json.loads(row)["predicate"] for row in cuts["sandbox/facts_current"]
        )
        assert sorted(counts.values(), reverse=True)[24:] == [1, 1]
        aggregate = [json.loads(row) for row in cuts["beam/facts_predicates"]]
        assert Counter((row["predicate"], row["n"]) for row in aggregate) == Counter(
            counts.items()
        )
