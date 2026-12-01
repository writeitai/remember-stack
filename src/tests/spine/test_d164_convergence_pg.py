"""PostgreSQL 18 acceptance proofs for D164 batched converging profile refresh."""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from datetime import UTC
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
from threading import Event
from time import monotonic
from time import sleep
from typing import Any
from typing import cast
from uuid import NAMESPACE_URL
from uuid import UUID
from uuid import uuid4
from uuid import uuid5

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import event
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters.postgres_p1 import PostgresP1Index
from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.core.embedding_input_policy import embedding_text_hash
from rememberstack.core.entity_profile_input import entity_profile_embedding_input
from rememberstack.model import ClusterConfig
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import EmbeddingRequest
from rememberstack.model import EmbeddingResponse
from rememberstack.model import NeighborhoodReport
from rememberstack.model import ProviderCallUsage
from rememberstack.ports.p1_index import ENTITY_INPUT_POLICY
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS
from rememberstack.ports.profile_refresher import ProfileRefreshContendedError
from rememberstack.spine import clustering as clustering_module
from rememberstack.spine import ConvergingProfileRefresher
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import EntityClusterer
from rememberstack.spine import EntityProfileRefresher
from rememberstack.spine import profile_refresher as refresher_module
from rememberstack.spine.clustering import _GATHER_NEIGHBORHOOD_MANY
from rememberstack.spine.clustering import _SET_SIMILARITY_THRESHOLD
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.profile_refresher import _SELECT_SALIENT_FACTS
from rememberstack.spine.profile_refresher import _vector_literal
from rememberstack.spine.profile_refresher import PROFILE_EMBED_BATCH_SIZE
from rememberstack.spine.profile_refresher import PROFILE_REFRESH_MAX_ATTEMPTS
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database
from tests.spine.d164_pre_oracle import PRE_D164_GATHER_NEIGHBORHOOD
from tests.spine.d164_pre_oracle import PreD164EntityClusterer
from tests.spine.d164_pre_oracle import PreD164EntityProfileRefresher

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("d164b000-0000-0000-0000-000000000001")
_EMBED_MODEL = "d164-test-embed"


def _unit_vector(
    *, key: str, basis: tuple[float, ...] | None = None
) -> tuple[float, ...]:
    """Build one deterministic unit-length P1 vector."""
    if basis is not None:
        raw = list(basis) + [0.0] * (P1_VECTOR_DIMENSIONS - len(basis))
    else:
        digest = hashlib.sha256(key.encode("utf-8")).digest()
        raw = [0.0] * P1_VECTOR_DIMENSIONS
        for idx in range(16):
            raw[idx] = ((digest[idx] / 255.0) * 2.0) - 1.0
    norm = sum(v * v for v in raw) ** 0.5
    if norm == 0.0:
        raw[0] = 1.0
        norm = 1.0
    return tuple(v / norm for v in raw)


class _RecordingHashProvider(FakeModelProvider):
    """Deterministic embedder keyed strictly by text hash, recording every request."""

    def __init__(
        self,
        *,
        overrides_by_hash: dict[str, tuple[float, ...]] | None = None,
        overrides_by_substring: dict[str, tuple[float, ...]] | None = None,
        on_embed: Any = None,
    ) -> None:
        super().__init__()
        self._overrides_by_hash = dict(overrides_by_hash or {})
        self._overrides_by_substring = dict(overrides_by_substring or {})
        self._on_embed = on_embed
        self.requests: list[EmbeddingRequest] = []

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        self.requests.append(request)
        if self._on_embed is not None:
            self._on_embed(len(self.requests), request)
        vectors: list[tuple[float, ...]] = []
        for item in request.texts:
            digest = embedding_text_hash(item)
            if digest in self._overrides_by_hash:
                vectors.append(self._overrides_by_hash[digest])
                continue
            matched: tuple[float, ...] | None = None
            for needle, vector in self._overrides_by_substring.items():
                if needle in item:
                    matched = vector
                    break
            vectors.append(matched if matched is not None else _unit_vector(key=digest))
        return EmbeddingResponse(
            vectors=tuple(vectors),
            usage=ProviderCallUsage(
                model_name=request.model,
                tokens_in=sum(len(t.split()) for t in request.texts),
                tokens_out=0,
                cost_usd=Decimal(0),
                latency_ms=1,
            ),
        )


class _CostLedgerMeter:
    """Record profile embed calls into both an in-memory list and real cost_ledger."""

    def __init__(
        self,
        *,
        engine: Engine,
        deployment_id: UUID,
        processing_id: UUID,
        attempt: int = 1,
    ) -> None:
        self._engine = engine
        self._deployment_id = deployment_id
        self._processing_id = processing_id
        self._attempt = attempt
        self.call_keys: list[str] = []

    def record(
        self,
        *,
        call_key: str,
        tier: str | None,
        usage: ProviderCallUsage,
        outcome: str = "ok",
    ) -> None:
        self.call_keys.append(call_key)
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO cost_ledger (cost_id, deployment_id, processing_id,"
                    " stage, lane, target_kind, target_id, component_version, attempt,"
                    " call_key, model_name, tier, tokens_in, tokens_out, cost_usd,"
                    " latency_ms, outcome, occurred_at) VALUES"
                    " (:cost_id, :deployment_id, :processing_id, 'refresh_profile',"
                    " NULL, 'entity', :deployment_id, 'd164-test', :attempt,"
                    " :call_key, :model_name, :tier, :tokens_in, :tokens_out,"
                    " :cost_usd, :latency_ms, CAST(:outcome AS surface_cost_outcome),"
                    " clock_timestamp())"
                ),
                {
                    "cost_id": uuid4(),
                    "deployment_id": self._deployment_id,
                    "processing_id": self._processing_id,
                    "attempt": self._attempt,
                    "call_key": call_key,
                    "model_name": usage.model_name,
                    "tier": tier,
                    "tokens_in": usage.tokens_in,
                    "tokens_out": usage.tokens_out,
                    "cost_usd": usage.cost_usd,
                    "latency_ms": usage.latency_ms,
                    "outcome": outcome,
                },
            )


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Migrate a disposable PostgreSQL 18 database to head and expose its engine."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip(
            "REMEMBERSTACK_DATABASE_URL is required for D164 convergence proofs"
        )
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()


def _reset_deployment(engine: Engine) -> None:
    """Truncate and bootstrap a clean deployment for one test."""
    with engine.begin() as connection:
        for table in (
            "cost_ledger",
            "processing_state",
            "merge_events",
            "review_queue",
            "resolution_exclusions",
            "resolution_decisions",
            "mentions",
            "aliases",
            "relations",
            "observations",
        ):
            connection.execute(text(f"TRUNCATE TABLE {table} CASCADE"))
        connection.execute(text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="d164-convergence-test",
            name="D164 convergence proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


def _seed_processing_row(engine: Engine) -> UUID:
    """Insert one processing_state row for real cost_ledger FK tests."""
    processing_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO processing_state (processing_id, deployment_id,"
                " target_kind, target_id, stage, lane, component_version,"
                " content_hash, status, payload) VALUES (:pid, :dep, 'entity',"
                " :dep, 'refresh_profile', NULL, 'd164-test', 'd164-hash',"
                " 'pending', '{}'::jsonb)"
            ),
            {"pid": processing_id, "dep": _DEPLOYMENT_ID},
        )
    return processing_id


def _deterministic_uuid(label: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"d164-fixture:{label}")


_ISO_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$"
)


def _normalize_json_value(value: Any, *, merge_id_map: dict[str, str]) -> Any:
    """Normalize freshly minted merge UUIDs and ISO timestamps inside JSON blobs."""
    if isinstance(value, str):
        if value in merge_id_map:
            return merge_id_map[value]
        if _ISO_TIMESTAMP_RE.match(value):
            return "<timestamp>"
        return value
    if isinstance(value, dict):
        return {
            _normalize_json_value(k, merge_id_map=merge_id_map): _normalize_json_value(
                v, merge_id_map=merge_id_map
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [
            _normalize_json_value(item, merge_id_map=merge_id_map) for item in value
        ]
    return value


def _normalize_reports(
    engine: Engine, *, reports: tuple[NeighborhoodReport, ...]
) -> tuple[tuple[int, tuple[tuple[str, str], ...], int, bool], ...]:
    """Compare full NeighborhoodReports including merge pairs and black_hole_tightened."""
    with engine.connect() as connection:
        merge_pairs = {
            UUID(str(row["merge_id"])): (
                str(row["survivor_id"]),
                str(row["absorbed_id"]),
            )
            for row in connection.execute(
                text(
                    "SELECT merge_id, survivor_id, absorbed_id"
                    " FROM merge_events WHERE deployment_id = :dep"
                ),
                {"dep": _DEPLOYMENT_ID},
            ).mappings()
        }
    return tuple(
        (
            report.members,
            tuple(merge_pairs[merge_id] for merge_id in report.merged),
            report.queued_for_review,
            report.black_hole_tightened,
        )
        for report in reports
    )


def _snapshot_state(engine: Engine) -> dict[str, object]:
    """Capture complete observable state across entities, aliases, merge_events, review_queue."""
    with engine.connect() as connection:
        entities = [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT entity_id, status::text AS status, merged_into,"
                    " profile_summary, embedding::text AS embedding,"
                    " embedding_model, embedding_input_policy_version,"
                    " embedding_text_hash"
                    " FROM entities WHERE deployment_id = :dep"
                    " ORDER BY entity_id"
                ),
                {"dep": _DEPLOYMENT_ID},
            ).mappings()
        ]
        aliases = [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT alias_id, entity_id, alias_text, normalized_lemma,"
                    " provenance::text AS provenance"
                    " FROM aliases WHERE deployment_id = :dep"
                    " ORDER BY alias_id"
                ),
                {"dep": _DEPLOYMENT_ID},
            ).mappings()
        ]
        raw_merge_rows = list(
            connection.execute(
                text(
                    "SELECT merge_id, survivor_id, absorbed_id, trigger_lemmas,"
                    " blast_radius, decided_by::text AS decided_by,"
                    " reversed_by, evidence, pre_merge_membership_snapshot"
                    " FROM merge_events WHERE deployment_id = :dep"
                    " ORDER BY decided_at, survivor_id, absorbed_id"
                ),
                {"dep": _DEPLOYMENT_ID},
            ).mappings()
        )
        merge_id_map = {
            str(row["merge_id"]): f"<merge_event:{idx}>"
            for idx, row in enumerate(raw_merge_rows)
        }
        merge_events = [
            {
                "survivor_id": str(row["survivor_id"]),
                "absorbed_id": str(row["absorbed_id"]),
                "trigger_lemmas": tuple(row["trigger_lemmas"]),
                "blast_radius": int(row["blast_radius"]),
                "decided_by": str(row["decided_by"]),
                "reversed_by": (
                    merge_id_map.get(str(row["reversed_by"]), "<unknown_merge_event>")
                    if row["reversed_by"] is not None
                    else None
                ),
                "evidence": _normalize_json_value(
                    row["evidence"], merge_id_map=merge_id_map
                ),
                "pre_merge_membership_snapshot": _normalize_json_value(
                    row["pre_merge_membership_snapshot"], merge_id_map=merge_id_map
                ),
            }
            for row in raw_merge_rows
        ]
        reviews = sorted(
            (
                {
                    "review_id": (
                        str(row["review_id"])
                        if str(row["item_kind"]) == "merge_cluster"
                        else "<ephemeral_review_id>"
                    ),
                    "item_kind": str(row["item_kind"]),
                    "status": str(row["status"]),
                    "candidate": _normalize_json_value(
                        row["candidate"], merge_id_map=merge_id_map
                    ),
                    "blast_radius": int(row["blast_radius"]),
                    "verdict_note": row["verdict_note"],
                }
                for row in connection.execute(
                    text(
                        "SELECT review_id, item_kind::text AS item_kind,"
                        " status::text AS status, candidate, blast_radius, verdict_note"
                        " FROM review_queue WHERE deployment_id = :dep"
                        " ORDER BY item_kind, review_id"
                    ),
                    {"dep": _DEPLOYMENT_ID},
                ).mappings()
            ),
            key=lambda item: (
                str(item["item_kind"]),
                str(item["review_id"]),
                json.dumps(item["candidate"], sort_keys=True),
            ),
        )
    return {
        "entities": entities,
        "aliases": aliases,
        "merge_events": merge_events,
        "review_queue": reviews,
    }


def _collect_plan_nodes(
    plan: dict[str, Any],
) -> list[tuple[str, str | None, str | None]]:
    """Flatten every (Node Type, Relation Name, Index Name) in an EXPLAIN JSON tree."""
    nodes: list[tuple[str, str | None, str | None]] = [
        (
            str(plan.get("Node Type", "")),
            str(plan["Relation Name"]) if "Relation Name" in plan else None,
            str(plan["Index Name"]) if "Index Name" in plan else None,
        )
    ]
    for child in plan.get("Plans", ()):
        nodes.extend(_collect_plan_nodes(child))
    return nodes


# ---------------------------------------------------------------------------
# 1. Gather row-set equivalence (Design §6.1a)
# ---------------------------------------------------------------------------


def test_gather_neighborhood_many_row_set_equivalence(database_engine: Engine) -> None:
    """_GATHER_NEIGHBORHOOD_MANY matches pre-D164 across boundaries & session GUC."""
    _reset_deployment(database_engine)
    # Seed entities covering:
    # - Boundary similarities around 0.3 (we verify PG similarity() values below)
    # - 1-2 char lemmas ('a', 'al', 'bo')
    # - Accented/Unicode lemmas ('café', 'cafe', 'müller', 'muller')
    # - Numeric/punctuation lemmas ('12345', '---')
    # - Phonetic-only pair (daitch_mokotoff match with trigram similarity < 0.3)
    # - Multi-hop merged chain (leaf -> mid -> root) + retired entity excluded
    base_aliases = [
        ("boundary_anchor", "abcdefghij"),
        ("boundary_low", "abcxxxxxxx"),  # similarity < 0.3
        ("boundary_exact", "abcdexxxxx"),  # similarity around 0.3
        ("boundary_high", "abcdefxxxx"),  # similarity > 0.3
        ("boundary_near1", "abcdefgxx"),
        ("boundary_near2", "abxxxxxxx"),
        ("boundary_exact_03_a", "abcdefghijkl"),  # exact float4 0.3 with _b
        ("boundary_exact_03_b", "abcdefmnopqr"),  # similarity == 0.3::real, no DM match
        ("short_1", "a"),
        ("short_2", "al"),
        ("short_other", "bo"),
        ("unicode_1", "café"),
        ("unicode_2", "cafe"),
        ("unicode_3", "müller"),
        ("unicode_4", "muller"),
        ("numeric_1", "12345"),
        ("punct_1", "---"),
        ("phonetic_1", "schmidt"),
        ("phonetic_2", "shmit"),
        ("phonetic_3", "katherine"),
        ("phonetic_4", "catherine"),
    ]
    ids: dict[str, UUID] = {}
    with database_engine.begin() as connection:
        for idx, (label, alias) in enumerate(base_aliases):
            eid = _deterministic_uuid(f"gather-{label}")
            ids[label] = eid
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id,"
                    " canonical_name, normalized_name, created_at)"
                    " VALUES (:e, :d, :n, :l, now() + make_interval(secs => :idx))"
                ),
                {"e": eid, "d": _DEPLOYMENT_ID, "n": alias, "l": alias, "idx": idx},
            )
            connection.execute(
                text(
                    "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                    " alias_text, normalized_lemma, provenance)"
                    " VALUES (:a, :d, :e, :n, :l, 'llm_canonical')"
                ),
                {
                    "a": _deterministic_uuid(f"gather-alias-{label}"),
                    "d": _DEPLOYMENT_ID,
                    "e": eid,
                    "n": alias,
                    "l": alias,
                },
            )
        # Multi-hop merged chain: chain_leaf -> chain_mid -> chain_root
        chain_root = _deterministic_uuid("gather-chain-root")
        chain_mid = _deterministic_uuid("gather-chain-mid")
        chain_leaf = _deterministic_uuid("gather-chain-leaf")
        retired_id = _deterministic_uuid("gather-retired")
        for label, eid, status, merged_into, name, alias in (
            ("root", chain_root, "active", None, "Root Target", "root target"),
            ("mid", chain_mid, "merged", chain_root, "Mid Alias", "mid alias"),
            ("leaf", chain_leaf, "merged", chain_mid, "Leaf Token", "leaf token"),
            ("ret", retired_id, "retired", None, "Leaf Token Ret", "leaf token"),
        ):
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id,"
                    " canonical_name, normalized_name, status, merged_into)"
                    " VALUES (:e, :d, :n, :l, :s, :m)"
                ),
                {
                    "e": eid,
                    "d": _DEPLOYMENT_ID,
                    "n": name,
                    "l": alias,
                    "s": status,
                    "m": merged_into,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                    " alias_text, normalized_lemma, provenance)"
                    " VALUES (:a, :d, :e, :n, :l, 'llm_canonical')"
                ),
                {
                    "a": _deterministic_uuid(f"gather-chain-alias-{label}"),
                    "d": _DEPLOYMENT_ID,
                    "e": eid,
                    "n": name,
                    "l": alias,
                },
            )

    # Confirm we actually have pairs below 0.3, at/near 0.3, above 0.3, and phonetic-only.
    with database_engine.connect() as connection:
        sims = connection.execute(
            text(
                "SELECT normalized_lemma, similarity(normalized_lemma, 'abcdefghij')"
                " FROM aliases WHERE deployment_id = :d"
                "   AND normalized_lemma LIKE 'ab%'"
                " ORDER BY 2"
            ),
            {"d": _DEPLOYMENT_ID},
        ).all()
        sim_values = [float(s) for _, s in sims]
        assert any(0.0 < s < 0.3 for s in sim_values), sims
        assert any(s >= 0.3 for s in sim_values), sims
        exact_03_check = connection.execute(
            text(
                "SELECT similarity('abcdefghijkl', 'abcdefmnopqr') = 0.3::real,"
                " daitch_mokotoff('abcdefghijkl') && daitch_mokotoff('abcdefmnopqr')"
            )
        ).one()
        assert bool(exact_03_check[0]) is True
        assert bool(exact_03_check[1]) is False
        phonetic_check = connection.execute(
            text(
                "SELECT similarity('schmidt', 'shmit'),"
                " daitch_mokotoff('schmidt') && daitch_mokotoff('shmit')"
            )
        ).one()
        assert float(phonetic_check[0]) < 0.3 and bool(phonetic_check[1])

    query_lemmas: list[str | None] = [
        "abcdefghij",
        "abcdexxxxx",
        "abcdefghijkl",
        "abcdefmnopqr",
        "a",
        "al",
        "bo",
        "café",
        "cafe",
        "müller",
        "muller",
        "12345",
        "",
        "---",
        "   ",
        "schmidt",
        "shmit",
        "katherine",
        "leaf token",
        None,
    ]

    # Set a non-default session pg_trgm.similarity_threshold = 0.8 before calling!
    with database_engine.connect() as connection:
        connection.execute(text("SET pg_trgm.similarity_threshold = 0.8"))
        connection.commit()

        # Run pre-D164 oracle per lemma.
        oracle_rows: set[tuple[str, UUID, str, datetime, UUID]] = set()
        for lemma in query_lemmas:
            if lemma is None:
                continue
            for row in connection.execute(
                PRE_D164_GATHER_NEIGHBORHOOD,
                {"deployment_id": _DEPLOYMENT_ID, "lemma": lemma},
            ).mappings():
                oracle_rows.add(
                    (
                        lemma,
                        UUID(str(row["entity_id"])),
                        str(row["canonical_name"]),
                        row["first_seen"],
                        UUID(str(row["current_root"])),
                    )
                )
        connection.commit()

        # Run D164 _GATHER_NEIGHBORHOOD_MANY inside a transaction with set_config(..., true).
        with connection.begin():
            connection.execute(_SET_SIMILARITY_THRESHOLD)
            d164_rows = {
                (
                    str(row["lemma"]),
                    UUID(str(row["entity_id"])),
                    str(row["canonical_name"]),
                    row["first_seen"],
                    UUID(str(row["current_root"])),
                )
                for row in connection.execute(
                    _GATHER_NEIGHBORHOOD_MANY,
                    {"deployment_id": _DEPLOYMENT_ID, "lemmas": query_lemmas},
                ).mappings()
            }

        # Verify session threshold reverted to 0.8 after commit (PgBouncer safe).
        reverted = float(
            connection.execute(text("SHOW pg_trgm.similarity_threshold")).scalar_one()
        )
        assert reverted == pytest.approx(0.8)
        connection.execute(text("RESET pg_trgm.similarity_threshold"))
        connection.commit()

    assert d164_rows == oracle_rows
    # Exact float4 0.3 pair must match in both branches with zero phonetic overlap.
    exact_03_matches = {row[1] for row in d164_rows if row[0] == "abcdefghijkl"}
    assert ids["boundary_exact_03_a"] in exact_03_matches
    assert ids["boundary_exact_03_b"] in exact_03_matches
    # Multi-hop leaf reached its active root and excluded the retired entity.
    leaf_matches = {row[1]: row[4] for row in d164_rows if row[0] == "leaf token"}
    assert leaf_matches == {
        _deterministic_uuid("gather-chain-leaf"): _deterministic_uuid(
            "gather-chain-root"
        ),
        _deterministic_uuid("gather-chain-root"): _deterministic_uuid(
            "gather-chain-root"
        ),
    }


# ---------------------------------------------------------------------------
# 2. Profile refresher equivalence, commit edge cases, fail-closed, contention
# ---------------------------------------------------------------------------


def _seed_refresher_equivalence_fixture(engine: Engine) -> tuple[UUID, ...]:
    """Seed 135 entities with mixed states: stale, current, empty, retired, merged, dated."""
    _reset_deployment(engine)
    entity_ids: list[UUID] = []
    with engine.begin() as connection:
        for i in range(135):
            eid = _deterministic_uuid(f"ref-eq-{i:04d}")
            entity_ids.append(eid)
            status = "retired" if i == 134 else "active"
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id,"
                    " canonical_name, normalized_name, status)"
                    " VALUES (:e, :d, :n, :l, :s)"
                ),
                {
                    "e": eid,
                    "d": _DEPLOYMENT_ID,
                    "n": f"Entity {i:03d}",
                    "l": f"entity {i:03d}",
                    "s": status,
                },
            )
        # Merge entity 10 into entity 9 so merged-member local prose is exercised.
        connection.execute(
            text(
                "UPDATE entities SET status = 'merged', merged_into = :survivor"
                " WHERE entity_id = :member"
            ),
            {"survivor": entity_ids[9], "member": entity_ids[10]},
        )
        # Seed observations for 0..130 (leaving 131..133 empty and 134 retired).
        for i in range(131):
            valid_from = datetime(2023, 1, 1, tzinfo=UTC) if i % 7 == 0 else None
            valid_until = datetime(2024, 6, 1, tzinfo=UTC) if i % 7 == 0 else None
            precision = "day" if i % 7 == 0 else "unknown"
            window_claim_ids = (
                [_deterministic_uuid(f"ref-obs-claim-{i:04d}")] if i % 7 == 0 else []
            )
            connection.execute(
                text(
                    "INSERT INTO observations (observation_id, deployment_id,"
                    " subject_entity_id, statement, evidence_count,"
                    " valid_from, valid_until, valid_precision, window_claim_ids,"
                    " normalizer_version)"
                    " VALUES (:oid, :d, :e, :st, :ec, :vf, :vu, :vp,"
                    " CAST(:wc AS uuid[]), 'd164-eq')"
                ),
                {
                    "oid": _deterministic_uuid(f"ref-obs-{i:04d}"),
                    "d": _DEPLOYMENT_ID,
                    "e": entity_ids[i],
                    "st": f"Entity {i:03d} has property {i}",
                    "ec": (i % 5) + 1,
                    "vf": valid_from,
                    "vu": valid_until,
                    "vp": precision,
                    "wc": window_claim_ids,
                },
            )
        # Relation from merged member 10 to entity 11 (local prose vs survivor prose).
        connection.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id,"
                " evidence_count, normalizer_version)"
                " VALUES (:rid, :d, :s, 'works_for', :o, 3, 'd164-eq')"
            ),
            {
                "rid": _deterministic_uuid("ref-rel-10-11"),
                "d": _DEPLOYMENT_ID,
                "s": entity_ids[10],
                "o": entity_ids[11],
            },
        )
        # Give entity 131 (empty) and entity 134 (retired) stale non-null caches to clear.
        for idx in (131, 134):
            connection.execute(
                text(
                    "UPDATE entities SET profile_summary = 'stale cache',"
                    " embedding = CAST(:vec AS vector), embedding_model = :model,"
                    " embedding_input_policy_version = :policy,"
                    " embedding_text_hash = 'stale-hash'"
                    " WHERE entity_id = :e"
                ),
                {
                    "e": entity_ids[idx],
                    "vec": _vector_literal(_unit_vector(key=f"stale-{idx}")),
                    "model": _EMBED_MODEL,
                    "policy": ENTITY_INPUT_POLICY,
                },
            )
    # Pre-populate entity 0..5 as already-current.
    EntityProfileRefresher(
        engine=engine,
        model_provider=_RecordingHashProvider(),
        embedding_model=_EMBED_MODEL,
    ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=tuple(entity_ids[:6]))
    return tuple(entity_ids)


def test_profile_refresher_batched_equivalence_and_call_keys(
    database_engine: Engine,
) -> None:
    """D164 refresh_many matches pre-D164 across rows, texts, batches, call_keys & retries."""

    def _run(use_d164: bool) -> dict[str, Any]:
        entity_ids = _seed_refresher_equivalence_fixture(database_engine)
        pid = _seed_processing_row(database_engine)
        meter = _CostLedgerMeter(
            engine=database_engine, deployment_id=_DEPLOYMENT_ID, processing_id=pid
        )
        mutated = False
        drift_target = sorted(entity_ids, key=str)[20]

        def _on_embed(call_no: int, request: EmbeddingRequest) -> None:
            nonlocal mutated
            del request
            if call_no == 1 and not mutated:
                mutated = True
                with database_engine.begin() as conn:
                    conn.execute(
                        text(
                            "INSERT INTO observations (observation_id, deployment_id,"
                            " subject_entity_id, statement, evidence_count,"
                            " normalizer_version) VALUES (:oid, :d, :e,"
                            " 'Concurrent drift fact', 99, 'd164-eq')"
                        ),
                        {
                            "oid": _deterministic_uuid("ref-drift-obs"),
                            "d": _DEPLOYMENT_ID,
                            "e": drift_target,
                        },
                    )

        provider = _RecordingHashProvider(on_embed=_on_embed)
        cls = EntityProfileRefresher if use_d164 else PreD164EntityProfileRefresher
        results = cls(
            engine=database_engine,
            model_provider=provider,
            embedding_model=_EMBED_MODEL,
        ).refresh_many(
            deployment_id=_DEPLOYMENT_ID,
            entity_ids=entity_ids,
            meter=meter,
            call_key="refresh_eq",
        )
        return {
            "results": results,
            "batches": [req.texts for req in provider.requests],
            "call_keys": list(meter.call_keys),
            "state": _snapshot_state(database_engine),
        }

    oracle = _run(use_d164=False)
    d164 = _run(use_d164=True)

    assert len(d164["batches"]) >= 3  # 2 batches on attempt 1 + 1 retry batch
    assert d164["batches"] == oracle["batches"]
    assert d164["call_keys"] == oracle["call_keys"]
    assert len(set(d164["call_keys"])) == len(d164["call_keys"])
    assert d164["results"] == oracle["results"]
    assert d164["state"] == oracle["state"]


def test_profile_refresher_commit_skips_already_current_and_guards_returning_mismatch(
    database_engine: Engine,
) -> None:
    """Commit skips concurrently-populated current rows and raises on RETURNING mismatch."""
    _reset_deployment(database_engine)
    e1 = _deterministic_uuid("commit-edge-1")
    e2 = _deterministic_uuid("commit-edge-2")
    with database_engine.begin() as conn:
        for eid, name, stmt in (
            (e1, "Alpha", "Alpha works in Prague"),
            (e2, "Beta", "Beta works in Vienna"),
        ):
            conn.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id,"
                    " canonical_name, normalized_name) VALUES (:e, :d, :n, :l)"
                ),
                {"e": eid, "d": _DEPLOYMENT_ID, "n": name, "l": name.lower()},
            )
            conn.execute(
                text(
                    "INSERT INTO observations (observation_id, deployment_id,"
                    " subject_entity_id, statement, evidence_count,"
                    " normalizer_version) VALUES (:o, :d, :e, :st, 1, 'd164')"
                ),
                {"o": uuid4(), "d": _DEPLOYMENT_ID, "e": eid, "st": stmt},
            )

    # (a) Populate e1 concurrently during the embed call with its exact current profile.
    e1_input = entity_profile_embedding_input(
        canonical_name="Alpha",
        profile_summary="Alpha works in Prague",
        salient_facts=("Alpha works in Prague",),
    )
    e1_hash = embedding_text_hash(e1_input)
    concurrent_vec = _unit_vector(key="concurrent-e1-vector")

    def _populate_e1(call_no: int, request: EmbeddingRequest) -> None:
        del call_no, request
        with database_engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE entities SET profile_summary = 'Alpha works in Prague',"
                    " embedding = CAST(:vec AS vector), embedding_model = :model,"
                    " embedding_input_policy_version = :policy,"
                    " embedding_text_hash = :h WHERE entity_id = :e"
                ),
                {
                    "vec": _vector_literal(concurrent_vec),
                    "model": _EMBED_MODEL,
                    "policy": ENTITY_INPUT_POLICY,
                    "h": e1_hash,
                    "e": e1,
                },
            )

    results = EntityProfileRefresher(
        engine=database_engine,
        model_provider=_RecordingHashProvider(on_embed=_populate_e1),
        embedding_model=_EMBED_MODEL,
    ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=(e1, e2))
    by_id = {r.entity_id: r for r in results}
    assert by_id[e1].updated is False
    assert by_id[e1].has_evidence is True
    assert by_id[e1].input_hash == e1_hash
    assert by_id[e2].updated is True
    assert by_id[e2].has_evidence is True

    # (b) RETURNING mismatch via a PostgreSQL BEFORE UPDATE trigger suppressing e2.
    with database_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE entities SET profile_summary = NULL, embedding = NULL,"
                " embedding_model = NULL, embedding_input_policy_version = NULL,"
                " embedding_text_hash = NULL WHERE deployment_id = :d"
            ),
            {"d": _DEPLOYMENT_ID},
        )
        conn.execute(
            text(
                f"""
                CREATE OR REPLACE FUNCTION d164_drop_e2_update() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN
                  IF NEW.entity_id = '{e2}'::uuid AND NEW.embedding IS NOT NULL THEN
                    RETURN NULL;
                  END IF;
                  RETURN NEW;
                END;
                $$;
                CREATE TRIGGER tr_d164_drop_e2
                  BEFORE UPDATE ON entities
                  FOR EACH ROW EXECUTE FUNCTION d164_drop_e2_update();
                """
            )
        )
    try:
        with pytest.raises(RuntimeError, match="batch update mismatch"):
            EntityProfileRefresher(
                engine=database_engine,
                model_provider=_RecordingHashProvider(),
                embedding_model=_EMBED_MODEL,
            ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=(e1, e2))
    finally:
        with database_engine.begin() as conn:
            conn.execute(text("DROP TRIGGER IF EXISTS tr_d164_drop_e2 ON entities"))
            conn.execute(text("DROP FUNCTION IF EXISTS d164_drop_e2_update()"))


def _seed_stale_entities(engine: Engine, *, count: int) -> tuple[UUID, ...]:
    """Seed `count` entities that all hold stale non-null profiles and current facts."""
    _reset_deployment(engine)
    ids = tuple(
        sorted((_deterministic_uuid(f"stale-{i:04d}") for i in range(count)), key=str)
    )
    stale_vec = _vector_literal(_unit_vector(key="stale-seed"))
    with engine.begin() as conn:
        for i, eid in enumerate(ids):
            conn.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id,"
                    " canonical_name, normalized_name, profile_summary,"
                    " embedding, embedding_model, embedding_input_policy_version,"
                    " embedding_text_hash)"
                    " VALUES (:e, :d, :n, :l, 'OLD STALE SUMMARY',"
                    " CAST(:vec AS vector), :model, :policy, 'old-stale-hash')"
                ),
                {
                    "e": eid,
                    "d": _DEPLOYMENT_ID,
                    "n": f"Stale {i:04d}",
                    "l": f"stale {i:04d}",
                    "vec": stale_vec,
                    "model": _EMBED_MODEL,
                    "policy": ENTITY_INPUT_POLICY,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO observations (observation_id, deployment_id,"
                    " subject_entity_id, statement, evidence_count,"
                    " normalizer_version) VALUES (:o, :d, :e, :st, 1, 'd164')"
                ),
                {
                    "o": _deterministic_uuid(f"stale-obs-{i:04d}"),
                    "d": _DEPLOYMENT_ID,
                    "e": eid,
                    "st": f"Stale {i:04d} fresh observation",
                },
            )
    return ids


def test_profile_refresher_fail_closed_mid_embed_failure(
    database_engine: Engine,
) -> None:
    """Fail on embed batch 2 of 4: batches 0-1 stay committed, 2-3 cleared, retry skips 0-1."""
    ids = _seed_stale_entities(database_engine, count=200)

    def _fail_batch_3(call_no: int, request: EmbeddingRequest) -> None:
        del request
        if call_no == 3:
            raise RuntimeError("simulated embedder outage on batch 2 of 4")

    with pytest.raises(RuntimeError, match="simulated embedder outage"):
        EntityProfileRefresher(
            engine=database_engine,
            model_provider=_RecordingHashProvider(on_embed=_fail_batch_3),
            embedding_model=_EMBED_MODEL,
        ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=ids)

    batch_0_1 = set(ids[: 2 * PROFILE_EMBED_BATCH_SIZE])
    batch_2_3 = set(ids[2 * PROFILE_EMBED_BATCH_SIZE :])
    with database_engine.connect() as conn:
        rows = {
            UUID(str(eid)): (summary, has_emb, model, policy, h)
            for eid, summary, has_emb, model, policy, h in conn.execute(
                text(
                    "SELECT entity_id, profile_summary, embedding IS NOT NULL,"
                    " embedding_model, embedding_input_policy_version,"
                    " embedding_text_hash FROM entities WHERE deployment_id = :d"
                ),
                {"d": _DEPLOYMENT_ID},
            )
        }
    for eid in batch_0_1:
        assert rows[eid][1] is True and rows[eid][0] != "OLD STALE SUMMARY"
    for eid in batch_2_3:
        assert rows[eid] == (None, False, None, None, None)

    retry_provider = _RecordingHashProvider()
    retry_results = EntityProfileRefresher(
        engine=database_engine,
        model_provider=retry_provider,
        embedding_model=_EMBED_MODEL,
    ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=ids)
    # Zero embedding calls for batches 0-1; only batches 2-3 embedded!
    assert sum(len(req.texts) for req in retry_provider.requests) == len(batch_2_3)
    assert [len(req.texts) for req in retry_provider.requests] == [64, 8]
    by_id = {r.entity_id: r for r in retry_results}
    assert all(not by_id[eid].updated for eid in batch_0_1)
    assert all(by_id[eid].updated for eid in batch_2_3)


def test_profile_refresher_fail_closed_optimistic_exhaustion(
    database_engine: Engine,
) -> None:
    """Repeated concurrent mutations exhaust retries with every stale target cleared NULL."""
    ids = _seed_stale_entities(database_engine, count=70)
    counter = 0

    def _mutate_every_call(call_no: int, request: EmbeddingRequest) -> None:
        nonlocal counter
        del call_no, request
        counter += 1
        with database_engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE observations SET statement = statement || ' v' || :n,"
                    " updated_at = now() WHERE deployment_id = :d"
                ),
                {"n": counter, "d": _DEPLOYMENT_ID},
            )

    with pytest.raises(ProfileRefreshContendedError):
        EntityProfileRefresher(
            engine=database_engine,
            model_provider=_RecordingHashProvider(on_embed=_mutate_every_call),
            embedding_model=_EMBED_MODEL,
        ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=ids)

    assert counter >= PROFILE_REFRESH_MAX_ATTEMPTS
    with database_engine.connect() as conn:
        non_null = conn.execute(
            text(
                "SELECT count(*) FROM entities WHERE deployment_id = :d"
                " AND num_nonnulls(profile_summary, embedding, embedding_model,"
                "   embedding_input_policy_version, embedding_text_hash) > 0"
            ),
            {"d": _DEPLOYMENT_ID},
        ).scalar_one()
    assert non_null == 0


def test_profile_refresher_prepare_lock_timeout_continues_remaining_chunks(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lock timeout on chunk 1 of 3 still clears chunks 0 and 2, zero embed calls, raises Contended."""
    ids = _seed_stale_entities(database_engine, count=140)
    chunk_0 = set(ids[:PROFILE_EMBED_BATCH_SIZE])
    chunk_1 = set(ids[PROFILE_EMBED_BATCH_SIZE : 2 * PROFILE_EMBED_BATCH_SIZE])
    chunk_2 = set(ids[2 * PROFILE_EMBED_BATCH_SIZE :])
    locked_entity = ids[PROFILE_EMBED_BATCH_SIZE + 5]

    monkeypatch.setattr(
        refresher_module,
        "_SET_PROFILE_TIMEOUTS",
        text(
            "SELECT set_config('statement_timeout', '150ms', true),"
            " set_config('idle_in_transaction_session_timeout', '15s', true)"
        ),
    )
    provider = _RecordingHashProvider()

    with database_engine.begin() as holder:
        holder.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"{_DEPLOYMENT_ID}:obs:{locked_entity}"},
        )
        with pytest.raises(ProfileRefreshContendedError):
            EntityProfileRefresher(
                engine=database_engine,
                model_provider=provider,
                embedding_model=_EMBED_MODEL,
            ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=ids)

    assert provider.requests == []
    with database_engine.connect() as conn:
        cleared = {
            UUID(str(eid))
            for eid in conn.execute(
                text(
                    "SELECT entity_id FROM entities WHERE deployment_id = :d"
                    " AND profile_summary IS NULL AND embedding IS NULL"
                ),
                {"d": _DEPLOYMENT_ID},
            ).scalars()
        }
    assert chunk_0 <= cleared
    assert chunk_2 <= cleared
    assert chunk_1.isdisjoint(cleared)


# ---------------------------------------------------------------------------
# 3. Clusterer equivalence, deferral, waiting row lock, auto-merge, non-ASCII
# ---------------------------------------------------------------------------


def _seed_cluster_entity(
    engine: Engine,
    *,
    entity_id: UUID,
    canonical_name: str,
    aliases: tuple[str, ...],
    statement: str,
    vector: tuple[float, ...],
    status: str = "active",
    merged_into: UUID | None = None,
    created_offset_s: int = 0,
) -> None:
    """Insert one entity with explicit aliases, observation, and current profile."""
    profile_input = entity_profile_embedding_input(
        canonical_name=canonical_name,
        profile_summary=statement,
        salient_facts=(statement,),
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id,"
                " canonical_name, normalized_name, status, merged_into,"
                " profile_summary, embedding, embedding_model,"
                " embedding_input_policy_version, embedding_text_hash,"
                " created_at)"
                " VALUES (:e, :d, :n, :nn, :s, :m, :ps, CAST(:vec AS vector),"
                " :model, :policy, :h, now() + make_interval(secs => :off))"
            ),
            {
                "e": entity_id,
                "d": _DEPLOYMENT_ID,
                "n": canonical_name,
                "nn": normalized_lemma(surface=canonical_name),
                "s": status,
                "m": merged_into,
                "ps": statement,
                "vec": _vector_literal(vector),
                "model": _EMBED_MODEL,
                "policy": ENTITY_INPUT_POLICY,
                "h": embedding_text_hash(profile_input),
                "off": created_offset_s,
            },
        )
        for idx, alias in enumerate(aliases):
            conn.execute(
                text(
                    "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                    " alias_text, normalized_lemma, provenance)"
                    " VALUES (:a, :d, :e, :at, :nl, 'llm_canonical')"
                ),
                {
                    "a": _deterministic_uuid(f"alias-{entity_id}-{idx}-{alias}"),
                    "d": _DEPLOYMENT_ID,
                    "e": entity_id,
                    "at": alias,
                    "nl": alias,
                },
            )
        conn.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:o, :d, :e, :st, 1, 'd164-cluster')"
            ),
            {
                "o": _deterministic_uuid(f"obs-{entity_id}"),
                "d": _DEPLOYMENT_ID,
                "e": entity_id,
                "st": statement,
            },
        )


def test_clusterer_proposal_mode_defers_only_obs_contended_and_waits_for_row_lock(
    database_engine: Engine,
) -> None:
    """Held :obs: defers only affected lemmas; transient entities FOR UPDATE waits & completes."""
    same_vec = _unit_vector(key="close", basis=(1.0, 0.0))

    def _seed_pairs() -> tuple[UUID, UUID, UUID, UUID]:
        _reset_deployment(database_engine)
        a1 = _deterministic_uuid("prop-a1")
        a2 = _deterministic_uuid("prop-a2")
        b1 = _deterministic_uuid("prop-b1")
        b2 = _deterministic_uuid("prop-b2")
        _seed_cluster_entity(
            database_engine,
            entity_id=a1,
            canonical_name="Alice Novak",
            aliases=("alice novak",),
            statement="Alice Novak is a physicist",
            vector=same_vec,
            created_offset_s=1,
        )
        _seed_cluster_entity(
            database_engine,
            entity_id=a2,
            canonical_name="A. Novak",
            aliases=("alice novak",),
            statement="A. Novak is a physicist",
            vector=same_vec,
            created_offset_s=2,
        )
        _seed_cluster_entity(
            database_engine,
            entity_id=b1,
            canonical_name="Bruno Kral",
            aliases=("bruno kral",),
            statement="Bruno Kral is a baker",
            vector=same_vec,
            created_offset_s=3,
        )
        _seed_cluster_entity(
            database_engine,
            entity_id=b2,
            canonical_name="B. Kral",
            aliases=("bruno kral",),
            statement="B. Kral is a baker",
            vector=same_vec,
            created_offset_s=4,
        )
        return a1, a2, b1, b2

    # (a) Held :obs: lock on a1 defers 'alice novak' while deciding 'bruno kral' in same batch.
    results_by_mode: dict[
        str, tuple[tuple[NeighborhoodReport, ...], dict[str, object]]
    ] = {}
    for label, cls in (("oracle", PreD164EntityClusterer), ("d164", EntityClusterer)):
        a1, a2, b1, b2 = _seed_pairs()
        clusterer = cls(
            engine=database_engine,
            entity_index=PostgresP1Index(
                engine=database_engine, embedding_model=_EMBED_MODEL
            ),
            profile_refresher=EntityProfileRefresher(
                engine=database_engine,
                model_provider=_RecordingHashProvider(),
                embedding_model=_EMBED_MODEL,
            ),
            config=ClusterConfig(auto_merge_enabled=False, distance_cut=0.35),
        )
        with database_engine.begin() as holder:
            holder.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"{_DEPLOYMENT_ID}:obs:{a1}"},
            )
            reports = clusterer.recluster_entities(
                deployment_id=_DEPLOYMENT_ID, entity_ids=(a1, b1)
            )
        results_by_mode[label] = (reports, _snapshot_state(database_engine))

    assert results_by_mode["d164"][0] == results_by_mode["oracle"][0]
    assert results_by_mode["d164"][1] == results_by_mode["oracle"][1]
    assert results_by_mode["d164"][0][0] == NeighborhoodReport(
        members=2, queued_for_review=0
    )
    assert results_by_mode["d164"][0][1] == NeighborhoodReport(
        members=2, queued_for_review=1
    )

    # (b) Transient entities row lock WITHOUT :obs: (matching _BUMP_MENTION_COUNT) waits & completes.
    a1, a2, b1, b2 = _seed_pairs()
    locked = Event()

    def _brief_row_lock() -> None:
        with database_engine.begin() as conn:
            conn.execute(
                text(
                    "SELECT 1 FROM entities WHERE deployment_id = :d"
                    " AND entity_id = :e FOR UPDATE"
                ),
                {"d": _DEPLOYMENT_ID, "e": a1},
            )
            locked.set()
            sleep(0.2)

    clusterer = EntityClusterer(
        engine=database_engine,
        entity_index=PostgresP1Index(
            engine=database_engine, embedding_model=_EMBED_MODEL
        ),
        profile_refresher=EntityProfileRefresher(
            engine=database_engine,
            model_provider=_RecordingHashProvider(),
            embedding_model=_EMBED_MODEL,
        ),
        config=ClusterConfig(auto_merge_enabled=False, distance_cut=0.35),
    )
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(_brief_row_lock)
        assert locked.wait(timeout=5)
        reports = clusterer.recluster_entities(
            deployment_id=_DEPLOYMENT_ID, entity_ids=(a1, b1)
        )
        future.result(timeout=5)
    assert reports == (
        NeighborhoodReport(members=2, queued_for_review=1),
        NeighborhoodReport(members=2, queued_for_review=1),
    )


def test_clusterer_auto_merge_mid_batch_split_merge_and_entity_cap(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mid-batch split & merge stop immediately, refresh, and match pre-D164 under entity caps."""
    v_robert = _unit_vector(key="rob", basis=(1.0, 0.0))
    v_rklein = _unit_vector(key="rkl", basis=(0.74, 0.673))
    v_rachel = _unit_vector(key="rac", basis=(0.0, 1.0))
    v_z = _unit_vector(key="zz", basis=(0.0, 0.0, 1.0))

    overrides = {
        "ENTITY: Robert Klein": v_robert,
        "ENTITY: R. Klein": v_rklein,
        "ENTITY: Rachel Klein": v_rachel,
        "ENTITY: Zeta": v_z,
    }

    def _seed_automerge_case() -> tuple[UUID, ...]:
        _reset_deployment(database_engine)
        rachel = _deterministic_uuid("am-rachel")
        rklein = _deterministic_uuid("am-rklein")
        robert = _deterministic_uuid("am-robert")
        z1 = _deterministic_uuid("am-z1")
        z2 = _deterministic_uuid("am-z2")
        # R. Klein starts greedily merged into Rachel; Robert now arrives -> triggers split + re-merge!
        _seed_cluster_entity(
            database_engine,
            entity_id=rachel,
            canonical_name="Rachel Klein",
            aliases=("rachel klein",),
            statement="Rachel Klein runs labs",
            vector=v_rachel,
            created_offset_s=1,
        )
        _seed_cluster_entity(
            database_engine,
            entity_id=rklein,
            canonical_name="R. Klein",
            aliases=("r. klein",),
            statement="R. Klein works on rockets",
            vector=v_rklein,
            status="merged",
            merged_into=rachel,
            created_offset_s=2,
        )
        _seed_cluster_entity(
            database_engine,
            entity_id=robert,
            canonical_name="Robert Klein",
            aliases=("robert klein",),
            statement="Robert Klein builds rockets",
            vector=v_robert,
            created_offset_s=3,
        )
        # Seed live merge_event so _split_disagreeing_members can reverse R. Klein -> Rachel.
        with database_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO merge_events (merge_id, deployment_id, survivor_id,"
                    " absorbed_id, trigger_lemmas, evidence, blast_radius,"
                    " pre_merge_membership_snapshot, decided_by)"
                    " VALUES (:mid, :d, :surv, :abs, ARRAY['r. klein'], '{}'::jsonb,"
                    " 1, '{\"mentions_by_entity\":{}}'::jsonb, 'auto')"
                ),
                {
                    "mid": _deterministic_uuid("am-initial-merge"),
                    "d": _DEPLOYMENT_ID,
                    "surv": rachel,
                    "abs": rklein,
                },
            )
        _seed_cluster_entity(
            database_engine,
            entity_id=z1,
            canonical_name="Zeta One",
            aliases=("zeta",),
            statement="Zeta One statement",
            vector=v_z,
            created_offset_s=4,
        )
        _seed_cluster_entity(
            database_engine,
            entity_id=z2,
            canonical_name="Zeta Two",
            aliases=("zeta",),
            statement="Zeta Two statement",
            vector=v_z,
            created_offset_s=5,
        )
        # Refresh Rachel's survivor profile so it reflects both Rachel + merged R. Klein facts.
        EntityProfileRefresher(
            engine=database_engine,
            model_provider=_RecordingHashProvider(overrides_by_substring=overrides),
            embedding_model=_EMBED_MODEL,
        ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=(rachel,))
        return (rachel, rklein, robert, z1, z2)

    def _run_case(
        use_d164: bool,
    ) -> tuple[
        tuple[tuple[int, tuple[tuple[str, str], ...], int, bool], ...],
        dict[str, object],
    ]:
        ids = _seed_automerge_case()
        provider = _RecordingHashProvider(overrides_by_substring=overrides)
        refresher = (
            EntityProfileRefresher if use_d164 else PreD164EntityProfileRefresher
        )(engine=database_engine, model_provider=provider, embedding_model=_EMBED_MODEL)
        clusterer_cls = EntityClusterer if use_d164 else PreD164EntityClusterer
        clusterer = clusterer_cls(
            engine=database_engine,
            entity_index=PostgresP1Index(
                engine=database_engine, embedding_model=_EMBED_MODEL
            ),
            profile_refresher=refresher,
            config=ClusterConfig(auto_merge_enabled=True, distance_cut=0.35),
        )
        reports = clusterer.recluster_entities(
            deployment_id=_DEPLOYMENT_ID, entity_ids=ids
        )
        return (
            _normalize_reports(database_engine, reports=reports),
            _snapshot_state(database_engine),
        )

    oracle_reports, oracle_state = _run_case(use_d164=False)
    # Test RECLUSTER_TXN_ENTITIES trimming AND single slot > cap staying atomic (cap = 2 < 3 members).
    monkeypatch.setattr(clustering_module, "RECLUSTER_TXN_ENTITIES", 2)
    d164_reports, d164_state = _run_case(use_d164=True)

    assert len(d164_reports) == len(oracle_reports)
    assert d164_reports == oracle_reports
    assert d164_state == oracle_state
    # Verify real split AND real merge happened.
    merge_events = cast(list[dict[str, Any]], d164_state["merge_events"])
    assert any(event["reversed_by"] is not None for event in merge_events)
    assert sum(len(merge_pairs) for _, merge_pairs, _, _ in d164_reports) >= 2


def test_clusterer_non_ascii_sql_order_and_one_to_one_report_parity(
    database_engine: Engine,
) -> None:
    """Non-ASCII SQL collation order, re-normalised lemmas, <2 and lock-skipped slots match 1-to-1."""
    vec_cafe = _unit_vector(key="cafe-group", basis=(1.0, 0.0))
    vec_apfel = _unit_vector(key="apfel-group", basis=(0.0, 1.0))

    def _seed_non_ascii() -> tuple[UUID, ...]:
        _reset_deployment(database_engine)
        e_cafe1 = _deterministic_uuid("na-cafe1")
        e_cafe2 = _deterministic_uuid("na-cafe2")
        e_apfel1 = _deterministic_uuid("na-apfel1")
        e_apfel2 = _deterministic_uuid("na-apfel2")
        e_solo = _deterministic_uuid("na-solo")
        e_locked = _deterministic_uuid("na-locked")
        # Deliberately insert un-normalized / non-ASCII strings into aliases.normalized_lemma:
        # 'Café', 'cafe', 'İ', 'Äpfel', 'az', 'áb', 'z'
        _seed_cluster_entity(
            database_engine,
            entity_id=e_cafe1,
            canonical_name="Café Central",
            aliases=("Café", "cafe"),
            statement="Café Central serves coffee",
            vector=vec_cafe,
            created_offset_s=1,
        )
        _seed_cluster_entity(
            database_engine,
            entity_id=e_cafe2,
            canonical_name="Cafe Central",
            aliases=("cafe",),
            statement="Cafe Central serves espresso",
            vector=vec_cafe,
            created_offset_s=2,
        )
        _seed_cluster_entity(
            database_engine,
            entity_id=e_apfel1,
            canonical_name="Äpfel Hof",
            aliases=("Äpfel", "áb"),
            statement="Äpfel Hof grows apples",
            vector=vec_apfel,
            created_offset_s=3,
        )
        _seed_cluster_entity(
            database_engine,
            entity_id=e_apfel2,
            canonical_name="Apfel Hof",
            aliases=("apfel", "ab"),
            statement="Apfel Hof sells cider",
            vector=vec_apfel,
            created_offset_s=4,
        )
        _seed_cluster_entity(
            database_engine,
            entity_id=e_solo,
            canonical_name="İ Solo",
            aliases=("İ", "z"),
            statement="Solo entity",
            vector=_unit_vector(key="solo"),
            created_offset_s=5,
        )
        _seed_cluster_entity(
            database_engine,
            entity_id=e_locked,
            canonical_name="Az Locked",
            aliases=("az",),
            statement="Az locked entity",
            vector=_unit_vector(key="az"),
            created_offset_s=6,
        )
        return (e_cafe1, e_cafe2, e_apfel1, e_apfel2, e_solo, e_locked)

    def _run_non_ascii(
        use_d164: bool,
    ) -> tuple[tuple[NeighborhoodReport, ...], dict[str, object]]:
        ids = _seed_non_ascii()
        cls = EntityClusterer if use_d164 else PreD164EntityClusterer
        clusterer = cls(
            engine=database_engine,
            entity_index=PostgresP1Index(
                engine=database_engine, embedding_model=_EMBED_MODEL
            ),
            profile_refresher=EntityProfileRefresher(
                engine=database_engine,
                model_provider=_RecordingHashProvider(),
                embedding_model=_EMBED_MODEL,
            ),
            config=ClusterConfig(auto_merge_enabled=False, distance_cut=0.35),
        )
        with database_engine.begin() as holder:
            holder.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"{_DEPLOYMENT_ID}:cluster:az"},
            )
            reports = clusterer.recluster_entities(
                deployment_id=_DEPLOYMENT_ID, entity_ids=ids
            )
        return reports, _snapshot_state(database_engine)

    oracle_reports, oracle_state = _run_non_ascii(use_d164=False)
    d164_reports, d164_state = _run_non_ascii(use_d164=True)

    assert d164_reports == oracle_reports
    assert d164_state == oracle_state
    # Verify non-trivial parity: 1-to-1 reports include locked (members=0), <2, and queued!
    assert len(d164_reports) >= 7
    assert any(r.members == 0 for r in d164_reports)
    assert any(r.queued_for_review >= 1 for r in d164_reports)


# ---------------------------------------------------------------------------
# 4. Checked-in deterministic full-convergence replay fixture (Design §6.4)
# ---------------------------------------------------------------------------


def test_deterministic_convergence_replay_zero_diffs(database_engine: Engine) -> None:
    """Non-vacuous ConvergingProfileRefresher replay yields zero diffs vs pre-D164."""
    v_pair = _unit_vector(key="replay-pair", basis=(1.0, 0.0))
    v_rachel = _unit_vector(key="replay-rachel", basis=(0.0, 1.0))
    v_robert = _unit_vector(key="replay-robert", basis=(0.0, 0.0, 1.0))
    v_rklein = _unit_vector(key="replay-rklein", basis=(0.0, 0.673, 0.74))
    v_busy = _unit_vector(key="replay-busy", basis=(0.0, 0.0, 0.0, 1.0))

    overrides = {
        "Maria": v_pair,
        "M. Silva": v_pair,
        "Rachel Klein": v_rachel,
        "Robert Klein": v_robert,
        "R. Klein": v_rklein,
        "Busy One": v_busy,
        "Busy Two": v_busy,
    }

    def _seed_replay_store() -> tuple[tuple[UUID, ...], UUID]:
        _reset_deployment(database_engine)
        m1 = _deterministic_uuid("rep-m1")
        m2 = _deterministic_uuid("rep-m2")
        rachel = _deterministic_uuid("rep-rachel")
        rklein = _deterministic_uuid("rep-rklein")
        robert = _deterministic_uuid("rep-robert")
        b1 = _deterministic_uuid("rep-b1")
        b2 = _deterministic_uuid("rep-b2")
        for eid, name, alias, stmt, vec, status, merged_into, off in (
            (
                m1,
                "Maria Silva",
                "maria silva",
                "Maria Silva lives in Lisbon",
                v_pair,
                "active",
                None,
                1,
            ),
            (
                m2,
                "M. Silva",
                "maria silva",
                "M. Silva lives in Lisbon",
                v_pair,
                "active",
                None,
                2,
            ),
            (
                rachel,
                "Rachel Klein",
                "rachel klein",
                "Rachel Klein teaches math",
                v_rachel,
                "active",
                None,
                3,
            ),
            (
                rklein,
                "R. Klein",
                "r. klein",
                "R. Klein studies rockets",
                v_rklein,
                "merged",
                rachel,
                4,
            ),
            (
                robert,
                "Robert Klein",
                "robert klein",
                "Robert Klein builds rockets",
                v_robert,
                "active",
                None,
                5,
            ),
            (
                b1,
                "Busy One",
                "busy team",
                "Busy One builds bridges",
                v_busy,
                "active",
                None,
                6,
            ),
            (
                b2,
                "Busy Two",
                "busy team",
                "Busy Two builds bridges",
                v_busy,
                "active",
                None,
                7,
            ),
        ):
            _seed_cluster_entity(
                database_engine,
                entity_id=eid,
                canonical_name=name,
                aliases=(alias,),
                statement=stmt,
                vector=vec,
                status=status,
                merged_into=merged_into,
                created_offset_s=off,
            )
        with database_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO merge_events (merge_id, deployment_id, survivor_id,"
                    " absorbed_id, trigger_lemmas, evidence, blast_radius,"
                    " pre_merge_membership_snapshot, decided_by)"
                    " VALUES (:mid, :d, :surv, :abs, ARRAY['r. klein'], '{}'::jsonb,"
                    " 1, '{\"mentions_by_entity\":{}}'::jsonb, 'auto')"
                ),
                {
                    "mid": _deterministic_uuid("rep-init-merge"),
                    "d": _DEPLOYMENT_ID,
                    "surv": rachel,
                    "abs": rklein,
                },
            )
            # Clear a deterministic subset of profiles so refresh_many executes real embed batches!
            conn.execute(
                text(
                    "UPDATE entities SET profile_summary = NULL, embedding = NULL,"
                    " embedding_model = NULL, embedding_input_policy_version = NULL,"
                    " embedding_text_hash = NULL"
                    " WHERE entity_id = ANY(:ids)"
                ),
                {"ids": [m1, robert, b2]},
            )
        return (m1, m2, rachel, rklein, robert, b1, b2), b1

    @dataclass(frozen=True)
    class _ReplayOutcome:
        embed_batches: int
        reports: tuple[NeighborhoodReport, ...]
        normalized_reports: tuple[
            tuple[int, tuple[tuple[str, str], ...], int, bool], ...
        ]
        state: dict[str, object]

    def _run_replay(*, use_d164: bool, auto_merge: bool) -> _ReplayOutcome:
        ids, busy_id = _seed_replay_store()
        provider = _RecordingHashProvider(overrides_by_substring=overrides)
        refresher = (
            EntityProfileRefresher if use_d164 else PreD164EntityProfileRefresher
        )(engine=database_engine, model_provider=provider, embedding_model=_EMBED_MODEL)
        clusterer_cls = EntityClusterer if use_d164 else PreD164EntityClusterer
        captured_reports: list[NeighborhoodReport] = []

        class _CapturingClusterer(clusterer_cls):  # type: ignore[valid-type, misc]
            def recluster_entities(
                self, **kwargs: Any
            ) -> tuple[NeighborhoodReport, ...]:
                out = super().recluster_entities(**kwargs)
                captured_reports.extend(out)
                return out

        clusterer = _CapturingClusterer(
            engine=database_engine,
            entity_index=PostgresP1Index(
                engine=database_engine, embedding_model=_EMBED_MODEL
            ),
            profile_refresher=refresher,
            config=ClusterConfig(auto_merge_enabled=auto_merge, distance_cut=0.35),
        )
        converging = ConvergingProfileRefresher(
            refresher=refresher, clusterer=clusterer
        )
        if not auto_merge:
            # Refresh profiles first, then hold :obs: on busy_id during clustering for deferral!
            results = refresher.refresh_many(
                deployment_id=_DEPLOYMENT_ID, entity_ids=ids
            )
            with database_engine.begin() as holder:
                holder.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                    {"key": f"{_DEPLOYMENT_ID}:obs:{busy_id}"},
                )
                clusterer.recluster_entities(
                    deployment_id=_DEPLOYMENT_ID,
                    entity_ids=tuple(r.entity_id for r in results if r.has_evidence),
                )
        else:
            converging.refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=ids)
        reports_tuple = tuple(captured_reports)
        return _ReplayOutcome(
            embed_batches=len(provider.requests),
            reports=reports_tuple,
            normalized_reports=_normalize_reports(
                database_engine, reports=reports_tuple
            ),
            state=_snapshot_state(database_engine),
        )

    for auto_merge in (False, True):
        oracle = _run_replay(use_d164=False, auto_merge=auto_merge)
        d164 = _run_replay(use_d164=True, auto_merge=auto_merge)

        # Require real non-vacuous execution!
        assert d164.embed_batches >= 1
        assert d164.embed_batches == oracle.embed_batches
        assert d164.state == oracle.state
        assert d164.normalized_reports == oracle.normalized_reports
        if not auto_merge:
            assert sum(r.queued_for_review for r in d164.reports) >= 1
            # Busy team deferred (members=2, queued_for_review=0)
            assert any(
                r.members == 2 and r.queued_for_review == 0 for r in d164.reports
            )
        else:
            assert sum(len(r.merged) for r in d164.reports) >= 2
            merge_events = cast(list[dict[str, Any]], d164.state["merge_events"])
            assert any(event["reversed_by"] is not None for event in merge_events)


# ---------------------------------------------------------------------------
# 5. SQL plans + Measured-shape timing & query-budget test (Design §6.1b & §6.5)
# ---------------------------------------------------------------------------


def _build_measured_shape_corpus(engine: Engine) -> tuple[UUID, ...]:
    """Build 1,364 active entities (1,133 profiled) and 3,862 distinct lemmas (mean ~7.9, max 76)."""
    _reset_deployment(engine)
    total_entities = 1364
    profiled_entities = 1133
    total_lemmas = 3862

    # Cluster sizes summing to 1,364 with exact max 76 and mean ~7.9 across 3,862 lemmas:
    # - 1 large cluster of 76 entities (76 lemmas -> 76 * 76 = 5,776 evals)
    # - 145 clusters of 8 entities = 1,160 entities (2,400 lemmas -> 19,200 evals)
    # - 32 clusters of 4 entities = 128 entities (1,386 lemmas -> 5,544 evals)
    # Total: 1,364 entities, 3,862 lemmas, 30,520 evals -> mean = 7.90, max = 76!
    cluster_sizes = [76] + [8] * 145 + [4] * 32
    assert sum(cluster_sizes) == total_entities

    # Use 7 consonants from distinct Daitch-Mokotoff classes (t=3, s=4, k=5, m=6,
    # p=7, l=8, r=9) with a coprime stride across base-7 6-digit space + varied
    # vowels so all 178 clusters have unique DM codes AND zero cross-cluster
    # trigram overlap (no shared prefixes or suffixes).
    dm_consonants = "tskmplr"
    vowel_pool = "aeiou"
    stems: list[str] = []
    for cid in range(len(cluster_sizes)):
        val = ((cid + 1) * 19477) % (7**6)
        v_val = ((cid + 1) * 3137) % (5**6)
        chars: list[str] = []
        for _ in range(6):
            chars.append(dm_consonants[val % 7])
            val //= 7
            chars.append(vowel_pool[v_val % 5])
            v_val //= 5
        stems.append("".join(chars))

    entity_ids = [
        _deterministic_uuid(f"scale-ent-{i:04d}") for i in range(total_entities)
    ]
    entity_cluster: list[int] = []
    for cid, size in enumerate(cluster_sizes):
        entity_cluster.extend([cid] * size)

    entity_rows: list[dict[str, object]] = []
    alias_rows: list[dict[str, object]] = []
    obs_rows: list[dict[str, object]] = []
    rel_rows: list[dict[str, object]] = []

    # Select 1,133 profiled entities across all 178 clusters so all 3,862 touched
    # lemmas are owned by profiled entities and evaluated by recluster_entities:
    # - Cluster 0 (size 76): all 76 entities profiled (76 lemmas -> 76 * 76 = 5,776)
    # - Clusters 1..145 (145 * 8 = 1,160): first 929 entities profiled (2,400 lemmas -> 19,200)
    # - Clusters 146..177 (32 * 4 = 128): all 128 entities profiled (1,386 lemmas -> 5,544)
    # Total profiled = 76 + 929 + 128 = 1,133; unprofiled = 231; active = 1,364!
    # Total lemmas owned by profiled entities = 76 + 2,400 + 1,386 = 3,862;
    # mean neighborhood = 30,520 / 3,862 = 7.90, max = 76!
    size8_profiled = list(range(76, 76 + 929))
    size8_unprofiled = list(range(76 + 929, 76 + 145 * 8))
    size4_profiled = list(range(76 + 145 * 8, total_entities))
    profiled_indices = list(range(76)) + size8_profiled + size4_profiled
    assert len(profiled_indices) == profiled_entities
    assert len(size8_unprofiled) == total_entities - profiled_entities

    used_lemmas: set[str] = set()
    for i, eid in enumerate(entity_ids):
        stem = stems[entity_cluster[i]]
        name = f"{stem} a{i:04d}"
        entity_rows.append(
            {
                "entity_id": eid,
                "deployment_id": _DEPLOYMENT_ID,
                "canonical_name": name,
                "normalized_name": name,
            }
        )
        # Unprofiled entities share a cluster's existing alias text so they stay
        # reachable in the 8-entity neighborhood without adding un-touched lemmas.
        lemma = (
            f"{stem} a{size8_profiled[0]:04d}" if i in set(size8_unprofiled) else name
        )
        if i not in set(size8_unprofiled):
            used_lemmas.add(lemma)
        else:
            # Attach the unprofiled entity to its own cluster's first profiled entity lemma.
            cluster_first = 76 + (entity_cluster[i] - 1) * 8
            lemma = f"{stems[entity_cluster[i]]} a{cluster_first:04d}"
        alias_rows.append(
            {
                "alias_id": _deterministic_uuid(f"scale-al-0-{i:04d}"),
                "deployment_id": _DEPLOYMENT_ID,
                "entity_id": eid,
                "alias_text": name,
                "normalized_lemma": lemma,
            }
        )

    # Top up size-8 profiled entities to 2,400 distinct lemmas (+1,471) and
    # size-4 profiled entities to 1,386 distinct lemmas (+1,258).
    for j in range(2400 - len(size8_profiled)):
        e_idx = size8_profiled[j % len(size8_profiled)]
        eid = entity_ids[e_idx]
        stem = stems[entity_cluster[e_idx]]
        extra_lemma = f"{stem} b{j:04d}"
        assert extra_lemma not in used_lemmas
        used_lemmas.add(extra_lemma)
        alias_rows.append(
            {
                "alias_id": _deterministic_uuid(f"scale-al-8-{j:04d}"),
                "deployment_id": _DEPLOYMENT_ID,
                "entity_id": eid,
                "alias_text": extra_lemma,
                "normalized_lemma": extra_lemma,
            }
        )
    for j in range(1386 - len(size4_profiled)):
        e_idx = size4_profiled[j % len(size4_profiled)]
        eid = entity_ids[e_idx]
        stem = stems[entity_cluster[e_idx]]
        extra_lemma = f"{stem} c{j:04d}"
        assert extra_lemma not in used_lemmas
        used_lemmas.add(extra_lemma)
        alias_rows.append(
            {
                "alias_id": _deterministic_uuid(f"scale-al-4-{j:04d}"),
                "deployment_id": _DEPLOYMENT_ID,
                "entity_id": eid,
                "alias_text": extra_lemma,
                "normalized_lemma": extra_lemma,
            }
        )
    assert len(used_lemmas) == total_lemmas

    for pos, e_idx in enumerate(profiled_indices):
        eid = entity_ids[e_idx]
        obs_rows.append(
            {
                "observation_id": _deterministic_uuid(f"scale-obs-{e_idx:04d}"),
                "deployment_id": _DEPLOYMENT_ID,
                "subject_entity_id": eid,
                "statement": f"Entity {e_idx:04d} operates in sector {e_idx % 19}",
                "evidence_count": (e_idx % 5) + 1,
            }
        )
        peer = entity_ids[profiled_indices[(pos + 1) % profiled_entities]]
        rel_rows.append(
            {
                "relation_id": _deterministic_uuid(f"scale-rel-{e_idx:04d}"),
                "deployment_id": _DEPLOYMENT_ID,
                "subject_entity_id": eid,
                "predicate": "works_for",
                "object_entity_id": peer,
                "evidence_count": (e_idx % 4) + 1,
            }
        )

    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id,"
                " canonical_name, normalized_name)"
                " VALUES (:entity_id, :deployment_id, :canonical_name, :normalized_name)"
            ),
            entity_rows,
        )
        conn.execute(
            text(
                "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                " alias_text, normalized_lemma, provenance)"
                " VALUES (:alias_id, :deployment_id, :entity_id,"
                " :alias_text, :normalized_lemma, 'llm_canonical')"
            ),
            alias_rows,
        )
        conn.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:observation_id, :deployment_id, :subject_entity_id,"
                " :statement, :evidence_count, 'd164-scale')"
            ),
            obs_rows,
        )
        conn.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id,"
                " evidence_count, normalizer_version)"
                " VALUES (:relation_id, :deployment_id, :subject_entity_id,"
                " :predicate, :object_entity_id, :evidence_count, 'd164-scale')"
            ),
            rel_rows,
        )
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql("ANALYZE entities, aliases, observations, relations")
    return tuple(entity_ids)


def test_measured_shape_plans_query_budget_and_timing(
    database_engine: Engine, record_property: Callable[[str, object], None]
) -> None:
    """Verify GIN + v2 salience index plans, <= 2,500 queries and WAN <= 60s.

    The 0%-changed local wall time is recorded as a test property, not asserted.
    """
    entity_ids = _build_measured_shape_corpus(database_engine)

    # 1. Verify EXPLAIN (ANALYZE, FORMAT JSON) uses GIN indexes on aliases (zero Seq Scan)
    #    and uses all three *_v2 salience indexes for _SELECT_SALIENT_FACTS!
    with database_engine.begin() as conn:
        sample_lemmas = list(
            conn.execute(
                text(
                    "SELECT normalized_lemma FROM aliases WHERE deployment_id = :d"
                    " ORDER BY normalized_lemma LIMIT 3"
                ),
                {"d": _DEPLOYMENT_ID},
            ).scalars()
        )
        conn.execute(_SET_SIMILARITY_THRESHOLD)
        gather_plan_raw = conn.execute(
            text("EXPLAIN (ANALYZE, FORMAT JSON) " + str(_GATHER_NEIGHBORHOOD_MANY)),
            {"deployment_id": _DEPLOYMENT_ID, "lemmas": sample_lemmas},
        ).scalar_one()
        gather_plan = (
            json.loads(gather_plan_raw)
            if isinstance(gather_plan_raw, str)
            else gather_plan_raw
        )
        gather_nodes = _collect_plan_nodes(gather_plan[0]["Plan"])
        gather_indexes = {idx for _, _, idx in gather_nodes if idx is not None}
        assert "ix_aliases_lemma_trgm" in gather_indexes, gather_nodes
        assert "ix_aliases_lemma_dm" in gather_indexes, gather_nodes
        assert not any(
            node_type == "Seq Scan" and rel == "aliases"
            for node_type, rel, _ in gather_nodes
        ), gather_nodes

        salient_plan_raw = conn.execute(
            text("EXPLAIN (ANALYZE, FORMAT JSON) " + str(_SELECT_SALIENT_FACTS)),
            {
                "deployment_id": _DEPLOYMENT_ID,
                "entity_ids": list(entity_ids[:64]),
                "limit": 16,
            },
        ).scalar_one()
        salient_plan = (
            json.loads(salient_plan_raw)
            if isinstance(salient_plan_raw, str)
            else salient_plan_raw
        )
        salient_nodes = _collect_plan_nodes(salient_plan[0]["Plan"])
        salient_indexes = {idx for _, _, idx in salient_nodes if idx is not None}
        assert "ix_observations_profile_salience_v2" in salient_indexes, salient_nodes
        assert "ix_relations_profile_subject_salience_v2" in salient_indexes, (
            salient_nodes
        )
        assert "ix_relations_profile_object_salience_v2" in salient_indexes, (
            salient_nodes
        )

    # 2. Run 100%-changed converging refresh (initial population of all 1,133 profiles).
    query_count = 0
    inject_rtt_s = 0.0

    def _before_cursor_execute(
        conn: Any,
        cursor: Any,
        statement: Any,
        parameters: Any,
        context: Any,
        executemany: Any,
    ) -> None:
        nonlocal query_count
        del conn, cursor, statement, parameters, context, executemany
        query_count += 1
        if inject_rtt_s > 0.0:
            sleep(inject_rtt_s)

    provider = _RecordingHashProvider()
    refresher = EntityProfileRefresher(
        engine=database_engine, model_provider=provider, embedding_model=_EMBED_MODEL
    )
    clusterer = EntityClusterer(
        engine=database_engine,
        entity_index=PostgresP1Index(
            engine=database_engine, embedding_model=_EMBED_MODEL
        ),
        profile_refresher=refresher,
        config=ClusterConfig(auto_merge_enabled=False, distance_cut=0.05),
    )
    converging = ConvergingProfileRefresher(refresher=refresher, clusterer=clusterer)

    event.listen(database_engine, "before_cursor_execute", _before_cursor_execute)
    try:
        # 100%-changed mode (local measurement + exact query count).
        query_count = 0
        inject_rtt_s = 0.0
        t0 = monotonic()
        converging.refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=entity_ids)
        local_100_s = monotonic() - t0
        queries_100 = query_count
        embed_batches_100 = len(provider.requests)

        assert embed_batches_100 == 18  # ceil(1133 / 64) == 18
        assert queries_100 <= 2500
        # Computed 100%-changed WAN figure (local wall time + 10 ms/query RTT model;
        # live 10 ms-injected WAN is directly measured in the 0%-changed pass below).
        computed_wan_100_db_rtt_s = local_100_s + queries_100 * 0.010
        assert computed_wan_100_db_rtt_s <= 60.0
        assert computed_wan_100_db_rtt_s + embed_batches_100 * 2.0 <= 120.0

        # 0%-changed mode (queries <= 2,500). The local wall time is recorded as a
        # test property but not asserted: CI shares its runner host with other
        # workloads, so a tight local bound measures the host (see the D164 design).
        # The wider injected-latency WAN budgets below stay asserted.
        provider.requests.clear()
        query_count = 0
        inject_rtt_s = 0.0
        t1 = monotonic()
        converging.refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=entity_ids)
        local_0_s = monotonic() - t1
        queries_0 = query_count

        assert provider.requests == []
        assert queries_0 <= 2500
        record_property("local_0_changed_s", round(local_0_s, 3))

        # Verify the synthetic corpus matches the measured neighborhood shape
        # (mean ~7.9, max 76) while running 0%-changed with real 10 ms/query latency.
        query_count = 0
        inject_rtt_s = 0.010
        t2 = monotonic()
        profiled_ids = tuple(
            r.entity_id
            for r in refresher.refresh_many(
                deployment_id=_DEPLOYMENT_ID, entity_ids=entity_ids
            )
            if r.has_evidence
        )
        reports = clusterer.recluster_entities(
            deployment_id=_DEPLOYMENT_ID, entity_ids=profiled_ids
        )
        wan_0_real_s = monotonic() - t2
        queries_0_wan = query_count

        member_counts = [r.members for r in reports]
        assert len(member_counts) == 3862
        assert max(member_counts) == 76
        mean_members = sum(member_counts) / len(member_counts)
        assert 6.5 <= mean_members <= 9.5, (
            f"unexpected mean neighborhood size {mean_members:.2f}"
        )
        assert queries_0_wan <= 2500
        assert wan_0_real_s <= 60.0
    finally:
        event.remove(database_engine, "before_cursor_execute", _before_cursor_execute)
