"""D140 §5 on PostgreSQL: dated versions reuse their unchanged chunks.

Before D140 the D56 key carried the version's own dates, so a newly dated
version matched nothing. These proofs run E0→E1→E2 over dated snapshot
versions and check the text origin lookup, the reuse it restores, and the
``asserted_at`` of fresh and reused claims.
"""

from datetime import datetime
from datetime import UTC
from functools import partial
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import pytest
from sqlalchemy import Connection
from sqlalchemy import text

from rememberstack.core import blocks_from_sidecar
from rememberstack.core.blockizer import BLOCKIZER_VERSION_07
from rememberstack.core.blockizer import BLOCKIZER_VERSION_07B
from rememberstack.core.blockizer import BLOCKIZER_VERSION_07C
from rememberstack.model import DocumentUpload
from rememberstack.model import IngestedVersion
from rememberstack.model import ObjectKey
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import RunResultOutcome
from rememberstack.spine import chunk_catalog
from rememberstack.workers import ChunkHandler
from rememberstack.workers import e0
from tests.workers.test_reuse_lifecycle import _DEPLOYMENT_ID
from tests.workers.test_reuse_lifecycle import _paragraphs
from tests.workers.test_reuse_lifecycle import _ReuseRig
from tests.workers.test_reuse_lifecycle import (
    bootstrapped_deployment as bootstrapped_deployment,
)
from tests.workers.test_reuse_lifecycle import database_engine as database_engine
from tests.workers.test_reuse_lifecycle import rig as rig

_DEC_2023 = datetime(2023, 12, 10, tzinfo=UTC)
_JAN_2024 = datetime(2024, 1, 10, tzinfo=UTC)
_FEB_2024 = datetime(2024, 2, 10, tzinfo=UTC)
_NOV_2025 = datetime(2025, 11, 10, tzinfo=UTC)
_MAR_2026 = datetime(2026, 3, 1, tzinfo=UTC)


def _use_legacy_blockizer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(e0, "BLOCKIZER_VERSION", BLOCKIZER_VERSION_07B)
    monkeypatch.setattr(
        e0,
        "blockize",
        partial(
            blocks_from_sidecar, blocks_doc={"blockizer_version": BLOCKIZER_VERSION_07}
        ),
    )


def _observe(
    *, rig: _ReuseRig, content: str, modified_at: datetime | None
) -> IngestedVersion:
    """One dated snapshot observation of the Travel Policy lineage."""
    version = rig.ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="intranet",
        source_ref="policy/travel",
        upload=DocumentUpload(
            filename="travel.md", mime="text/markdown", content=content.encode("utf-8")
        ),
        versioning_mode="snapshot",
        source_modified_at=modified_at,
        source_version_ref=None,
        sync_cycle_id=None,
    )
    assert version.created
    return version


def _chunks(*, rig: _ReuseRig, version_id: UUID) -> list[dict[str, Any]]:
    with rig.engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    "SELECT chunk_id, representation_id, section_id, ordinal,"
                    " chunk_content_hash, char_start, char_end,"
                    " extraction_input_hash, reuse_identity_hash, text_origin_at"
                    " FROM chunks WHERE version_id = :v ORDER BY ordinal"
                ),
                {"v": version_id},
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _run_stage(*, rig: _ReuseRig, stage: PipelineStage) -> RunResultOutcome:
    return rig.worker.run_one(
        deployment_id=_DEPLOYMENT_ID, stage=stage, lane=ProcessingLane.STEADY
    ).outcome


def _asserted_at(*, rig: _ReuseRig, chunk_id: object, minted: bool) -> set[object]:
    """asserted_at of claims minted on (or only linked to) one chunk."""
    query = (
        "SELECT cl.asserted_at FROM claims cl WHERE cl.chunk_id = :c"
        if minted
        else "SELECT cl.asserted_at FROM chunk_claims cc"
        " JOIN claims cl ON cl.claim_id = cc.claim_id WHERE cc.chunk_id = :c"
    )
    with rig.engine.connect() as connection:
        return set(connection.execute(text(query), {"c": chunk_id}).scalars())


def test_unchanged_chunks_of_a_dated_version_are_reused(rig: _ReuseRig) -> None:
    """Edition 2 keeps edition 1's origin and key for unchanged chunks."""
    first = _observe(rig=rig, content=_paragraphs(edited=False), modified_at=_DEC_2023)
    rig.drain()
    baseline_selection = rig.selection_calls()
    second = _observe(rig=rig, content=_paragraphs(edited=True), modified_at=_NOV_2025)
    rig.drain()
    selection_v2 = rig.selection_calls() - baseline_selection

    v1 = _chunks(rig=rig, version_id=first.version_id)
    v2 = _chunks(rig=rig, version_id=second.version_id)
    assert all(row["reuse_identity_hash"] for row in v1 + v2)
    assert {row["text_origin_at"] for row in v1} == {_DEC_2023}
    v1_by_identity = {row["reuse_identity_hash"]: row for row in v1}
    inherited = [row for row in v2 if row["reuse_identity_hash"] in v1_by_identity]
    fresh = [row for row in v2 if row["reuse_identity_hash"] not in v1_by_identity]
    assert inherited
    assert fresh  # the edited chunk and its same-section neighbours
    for row in inherited:
        match = v1_by_identity[row["reuse_identity_hash"]]
        assert row["text_origin_at"] == _DEC_2023
        assert row["extraction_input_hash"] == match["extraction_input_hash"]
    for row in fresh:
        assert row["text_origin_at"] == _NOV_2025
        assert row["extraction_input_hash"] not in {
            match["extraction_input_hash"] for match in v1
        }
    # D56 holds again for a dated version: only the new text is selected
    assert selection_v2 == len(fresh)
    assert 1 <= selection_v2 <= 3

    # fresh claims are stamped with the new version's date; reused claims keep
    # the date they were stamped with, which is the inherited origin
    for row in fresh:
        assert _asserted_at(rig=rig, chunk_id=row["chunk_id"], minted=True) == {
            _NOV_2025
        }
    reused = [
        row
        for row in inherited
        if not _asserted_at(rig=rig, chunk_id=row["chunk_id"], minted=True)
    ]
    assert reused
    # an inherited chunk whose Claimify re-ran (a preceding producer changed,
    # D122) mints claims stamped with its origin, not the version date
    for row in inherited:
        minted = _asserted_at(rig=rig, chunk_id=row["chunk_id"], minted=True)
        assert minted in (set(), {_DEC_2023})
    for row in reused:
        assert _asserted_at(rig=rig, chunk_id=row["chunk_id"], minted=False) == {
            _DEC_2023
        }


def test_returning_text_matches_the_earliest_version(rig: _ReuseRig) -> None:
    """A→B→A: edition 3 matches editions 1 and 2; ties resolve to version 1."""
    first = _observe(rig=rig, content=_paragraphs(edited=False), modified_at=_DEC_2023)
    rig.drain()
    _observe(rig=rig, content=_paragraphs(edited=True), modified_at=_NOV_2025)
    rig.drain()
    before_third = rig.selection_calls()
    third = _observe(rig=rig, content=_paragraphs(edited=False), modified_at=_MAR_2026)
    rig.drain()

    v1 = _chunks(rig=rig, version_id=first.version_id)
    v3 = _chunks(rig=rig, version_id=third.version_id)
    assert [row["reuse_identity_hash"] for row in v3] == [
        row["reuse_identity_hash"] for row in v1
    ]
    assert {row["text_origin_at"] for row in v3} == {_DEC_2023}
    assert rig.selection_calls() == before_third  # nothing new to extract

    matches = rig.chunk_catalog.text_origin_matches(
        deployment_id=_DEPLOYMENT_ID,
        doc_id=first.doc_id,
        version_id=first.version_id,
        reuse_identity_hashes=tuple(str(row["reuse_identity_hash"]) for row in v1),
        not_after=_MAR_2026,
    )
    assert len(matches) == len({row["reuse_identity_hash"] for row in v1})
    # unchanged chunks exist in all three versions with the same origin; the
    # tie goes to the lowest version number, then the lowest ordinal
    assert {match.version_no for match in matches.values()} == {1}
    for row in v1:
        assert matches[str(row["reuse_identity_hash"])].ordinal <= row["ordinal"]


def test_blockizer_upgrade_skips_truncated_origin_donors(
    rig: _ReuseRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    january = "We ship tomorrow\u2028if the audit passes."
    february = "We ship\u2028 tomorrow"
    with monkeypatch.context() as legacy:
        _use_legacy_blockizer(legacy)
        first = _observe(rig=rig, content=january, modified_at=_JAN_2024)
        rig.drain()
    [truncated] = _chunks(rig=rig, version_id=first.version_id)
    source = rig.chunk_catalog.chunk_source(
        representation_id=truncated["representation_id"]
    )
    legacy_reads: list[str] = []
    read_bytes = rig.artifact_store.read_bytes

    def track_legacy_reads(*, key: ObjectKey) -> bytes:
        if key.root in (source.markdown_uri, source.blocks_uri):
            legacy_reads.append(key.root)
        return read_bytes(key=key)

    monkeypatch.setattr(rig.artifact_store, "read_bytes", track_legacy_reads)
    before_february = rig.selection_calls()
    second = _observe(rig=rig, content=february, modified_at=_FEB_2024)
    rig.drain()

    [corrected] = _chunks(rig=rig, version_id=second.version_id)
    assert january[truncated["char_start"] : truncated["char_end"]] == (
        "We ship tomorrow\u2028"
    )
    assert february[corrected["char_start"] : corrected["char_end"]] == february
    assert corrected["reuse_identity_hash"] == truncated["reuse_identity_hash"]
    assert truncated["text_origin_at"] == _JAN_2024
    assert corrected["text_origin_at"] == _FEB_2024
    assert rig.selection_calls() == before_february + 1
    assert _asserted_at(rig=rig, chunk_id=corrected["chunk_id"], minted=True) == {
        _FEB_2024
    }

    # A third edition still finds February after rejecting the earlier donor.
    before_third = rig.selection_calls()
    third = _observe(rig=rig, content="We\u2028 ship tomorrow", modified_at=_MAR_2026)
    rig.drain()
    [inherited] = _chunks(rig=rig, version_id=third.version_id)
    assert inherited["reuse_identity_hash"] == corrected["reuse_identity_hash"]
    assert inherited["text_origin_at"] == _FEB_2024
    assert rig.selection_calls() == before_third
    # January still ranks ahead of corrected February, but its artifact
    # comparisons survive across the two CHUNK jobs in this worker.
    assert legacy_reads == [source.markdown_uri, source.blocks_uri]


def test_blockizer_upgrade_preserves_date_proved_by_an_exact_duplicate(
    rig: _ReuseRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    shipping = "# Shipping\n\nWe ship  tomorrow"
    january = (
        shipping + "\n\n# Returns\n\nWe accept returns for 30 days."
        "\n\n# Shipping\n\nWe ship tomorrow\u2028if the audit passes."
    )
    with monkeypatch.context() as legacy:
        _use_legacy_blockizer(legacy)
        first = _observe(rig=rig, content=january, modified_at=_JAN_2024)
        rig.drain()
    exact, *_, truncated = _chunks(rig=rig, version_id=first.version_id)
    assert january[exact["char_start"] : exact["char_end"]] == shipping
    assert january[truncated["char_start"] : truncated["char_end"]] == (
        "# Shipping\n\nWe ship tomorrow\u2028"
    )
    assert exact["section_id"] != truncated["section_id"]
    assert exact["reuse_identity_hash"] == truncated["reuse_identity_hash"]
    assert exact["text_origin_at"] == truncated["text_origin_at"] == _JAN_2024

    february = january.replace("30 days", "60 days")
    second = _observe(rig=rig, content=february, modified_at=_FEB_2024)
    rig.drain()
    unchanged, *rest = _chunks(rig=rig, version_id=second.version_id)
    assert february[unchanged["char_start"] : unchanged["char_end"]] == shipping
    assert unchanged["reuse_identity_hash"] == exact["reuse_identity_hash"]
    assert unchanged["text_origin_at"] == _JAN_2024
    assert unchanged["extraction_input_hash"] == exact["extraction_input_hash"]
    assert {row["text_origin_at"] for row in rest} == {_FEB_2024}
    old_claims = rig.claim_catalog.claims_for_chunks(chunk_ids=(exact["chunk_id"],))
    new_claims = rig.claim_catalog.claims_for_chunks(chunk_ids=(unchanged["chunk_id"],))
    assert old_claims and new_claims == old_claims


@pytest.mark.parametrize(
    ("january", "february", "legacy_donor", "inherit"),
    (
        pytest.param(
            "We ship tomorrow\u2028if the audit passes.",
            "We ship  tomorrow",
            True,
            False,
            id="truncated-legacy-donor",
        ),
        pytest.param(
            "We ship  tomorrow",
            "We ship tomorrow\u2028if the audit passes.",
            False,
            False,
            id="truncated-legacy-receiver",
        ),
        pytest.param(
            "We ship\u2028 tomorrow",
            "We ship  tomorrow",
            False,
            True,
            id="exact-legacy-receiver",
        ),
    ),
)
def test_saved_legacy_conversion_checks_both_sides_of_date_inheritance(
    rig: _ReuseRig,
    monkeypatch: pytest.MonkeyPatch,
    january: str,
    february: str,
    legacy_donor: bool,
    inherit: bool,
) -> None:
    with monkeypatch.context() as legacy:
        if legacy_donor:
            _use_legacy_blockizer(legacy)
        first = _observe(rig=rig, content=january, modified_at=_JAN_2024)
        rig.drain()
    with monkeypatch.context() as legacy:
        _use_legacy_blockizer(legacy)
        second = _observe(rig=rig, content=february, modified_at=_FEB_2024)
        assert (
            _run_stage(rig=rig, stage=PipelineStage.CONVERT)
            is RunResultOutcome.SUCCEEDED
        )
    assert not _chunks(rig=rig, version_id=second.version_id)
    rig.drain()

    [donor] = _chunks(rig=rig, version_id=first.version_id)
    [receiver] = _chunks(rig=rig, version_id=second.version_id)
    source = rig.chunk_catalog.chunk_source(
        representation_id=receiver["representation_id"]
    )
    assert source.blockizer_version == BLOCKIZER_VERSION_07B
    assert receiver["reuse_identity_hash"] == donor["reuse_identity_hash"]
    assert receiver["text_origin_at"] == (_JAN_2024 if inherit else _FEB_2024)
    assert (
        receiver["extraction_input_hash"] == donor["extraction_input_hash"]
    ) == inherit
    if not inherit:
        assert _asserted_at(rig=rig, chunk_id=receiver["chunk_id"], minted=True) == {
            _FEB_2024
        }


def test_saved_legacy_donor_keeps_date_established_by_deleted_corrected_version(
    rig: _ReuseRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    january = (
        "# Shipping\n\nWe ship tomorrow.\n\n# Returns\n\nWe accept returns for 14 days."
    )
    first = _observe(rig=rig, content=january, modified_at=_JAN_2024)
    rig.drain()
    january_chunk, _ = _chunks(rig=rig, version_id=first.version_id)
    january_source = rig.chunk_catalog.chunk_source(
        representation_id=january_chunk["representation_id"]
    )
    assert january_source.blockizer_version == BLOCKIZER_VERSION_07C

    with monkeypatch.context() as legacy:
        _use_legacy_blockizer(legacy)
        second = _observe(
            rig=rig,
            content=january.replace("14 days", "21 days"),
            modified_at=_FEB_2024,
        )
        assert (
            _run_stage(rig=rig, stage=PipelineStage.CONVERT)
            is RunResultOutcome.SUCCEEDED
        )
    rig.drain()
    february_chunk, _ = _chunks(rig=rig, version_id=second.version_id)
    february_source = rig.chunk_catalog.chunk_source(
        representation_id=february_chunk["representation_id"]
    )
    assert february_source.blockizer_version == BLOCKIZER_VERSION_07B
    assert (
        february_chunk["text_origin_at"] == january_chunk["text_origin_at"] == _JAN_2024
    )
    assert february_chunk["reuse_identity_hash"] == january_chunk["reuse_identity_hash"]

    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE document_versions SET deleted_at = now() WHERE version_id = :v"
            ),
            {"v": first.version_id},
        )

    read_bytes = Mock(wraps=rig.artifact_store.read_bytes)
    monkeypatch.setattr(rig.artifact_store, "read_bytes", read_bytes)
    before_calls = len(rig.calls)
    before_embeddings = len(rig.provider.embedded_texts)
    third = _observe(
        rig=rig, content=january.replace("14 days", "28 days"), modified_at=_MAR_2026
    )
    rig.drain()

    unchanged, edited = _chunks(rig=rig, version_id=third.version_id)
    assert unchanged["reuse_identity_hash"] == february_chunk["reuse_identity_hash"]
    assert unchanged["text_origin_at"] == _JAN_2024
    assert unchanged["extraction_input_hash"] == february_chunk["extraction_input_hash"]
    assert edited["text_origin_at"] == _MAR_2026
    reads = {call.kwargs["key"].root for call in read_bytes.call_args_list}
    assert {february_source.markdown_uri, february_source.blocks_uri} <= reads
    assert reads.isdisjoint({january_source.markdown_uri, january_source.blocks_uri})
    assert [response_type for response_type, _ in rig.calls[before_calls:]] == [
        "SelectionResponse",
        "ClaimifyResponse",
    ]
    assert len(rig.provider.embedded_texts) == before_embeddings + 1
    prior_claims = rig.claim_catalog.claims_for_chunks(
        chunk_ids=(february_chunk["chunk_id"],)
    )
    reused_claims = rig.claim_catalog.claims_for_chunks(
        chunk_ids=(unchanged["chunk_id"],)
    )
    assert prior_claims and reused_claims == prior_claims


@pytest.mark.parametrize("tombstone", (False, True))
def test_blockizer_upgrade_rejects_dates_inherited_through_exact_legacy_windows(
    rig: _ReuseRig, monkeypatch: pytest.MonkeyPatch, tombstone: bool
) -> None:
    january = "We ship tomorrow\u2028if the audit passes."
    # The extra space matches the length and origin hash of January's slice
    # without changing the block hash. February's legacy grid is exact.
    february = "We ship  tomorrow"
    with monkeypatch.context() as legacy:
        _use_legacy_blockizer(legacy)
        first = _observe(rig=rig, content=january, modified_at=_JAN_2024)
        rig.drain()
        second = _observe(rig=rig, content=february, modified_at=_FEB_2024)
        for stage in (
            PipelineStage.CONVERT,
            PipelineStage.STRUCTURE,
            PipelineStage.CHUNK,
        ):
            assert _run_stage(rig=rig, stage=stage) is RunResultOutcome.SUCCEEDED
    [inexact] = _chunks(rig=rig, version_id=first.version_id)
    [exact] = _chunks(rig=rig, version_id=second.version_id)
    assert january[: inexact["char_end"]] == "We ship tomorrow\u2028"
    assert february[: exact["char_end"]] == february
    assert exact["reuse_identity_hash"] == inexact["reuse_identity_hash"]
    # Seed the origin and Selection key that the previous release could save.
    with rig.engine.begin() as connection:
        connection.execute(
            text("""
                UPDATE chunks SET text_origin_at = :origin, extraction_input_hash = :key
                WHERE chunk_id = :chunk
            """),
            {
                "origin": inexact["text_origin_at"],
                "key": inexact["extraction_input_hash"],
                "chunk": exact["chunk_id"],
            },
        )
        if tombstone:
            # The retained January row is available as proof after deletion.
            connection.execute(
                text(
                    "UPDATE document_versions SET deleted_at = now() WHERE version_id = :v"
                ),
                {"v": first.version_id},
            )
    rig.drain()
    [inherited] = _chunks(rig=rig, version_id=second.version_id)
    assert inherited["text_origin_at"] == inexact["text_origin_at"] == _JAN_2024

    before_march = rig.selection_calls()
    third = _observe(rig=rig, content="We ship\u2028 tomorrow", modified_at=_MAR_2026)
    rig.drain()
    [corrected] = _chunks(rig=rig, version_id=third.version_id)
    assert corrected["reuse_identity_hash"] == inherited["reuse_identity_hash"]
    assert corrected["reuse_identity_hash"] == inexact["reuse_identity_hash"]
    assert corrected["text_origin_at"] == _MAR_2026
    assert rig.selection_calls() == before_march + 1
    assert _asserted_at(rig=rig, chunk_id=corrected["chunk_id"], minted=True) == {
        _MAR_2026
    }


def test_blockizer_upgrade_checks_same_section_neighbors(
    rig: _ReuseRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The packer's token budget separates the two paragraphs in one section.
    target = (
        "Stable target "
        + "in the report " * 5
        + "confirmed by the audit team this week."
    )
    with monkeypatch.context() as legacy:
        _use_legacy_blockizer(legacy)
        first = _observe(
            rig=rig,
            content=target + "\n\nWe ship tomorrow\u2028if the audit passes.",
            modified_at=_JAN_2024,
        )
        rig.drain()
    second = _observe(
        rig=rig, content=target + "\n\nWe ship  tomorrow", modified_at=_FEB_2024
    )
    rig.drain()

    old_target, old_neighbor = _chunks(rig=rig, version_id=first.version_id)
    new_target, new_neighbor = _chunks(rig=rig, version_id=second.version_id)
    assert old_target["section_id"] == old_neighbor["section_id"]
    assert new_target["section_id"] == new_neighbor["section_id"]
    assert old_target["char_end"] == new_target["char_end"] == len(target)
    assert old_target["reuse_identity_hash"] == new_target["reuse_identity_hash"]
    assert new_target["text_origin_at"] == _FEB_2024


@pytest.mark.parametrize("extra_legacy_grid", (False, True))
def test_legacy_origin_reads_and_locked_recheck(
    rig: _ReuseRig, monkeypatch: pytest.MonkeyPatch, extra_legacy_grid: bool
) -> None:
    with monkeypatch.context() as legacy:
        _use_legacy_blockizer(legacy)
        first = _observe(rig=rig, content="We ship  tomorrow", modified_at=_JAN_2024)
        rig.drain()
    [donor] = _chunks(rig=rig, version_id=first.version_id)
    source = rig.chunk_catalog.chunk_source(
        representation_id=donor["representation_id"]
    )
    handler = rig.worker._registry.handler_for(stage=PipelineStage.CHUNK)
    assert isinstance(handler, ChunkHandler)
    read_bytes = rig.artifact_store.read_bytes
    legacy_reads: list[str] = []

    def read_donor_without_lock(*, key: ObjectKey) -> bytes:
        if key.root == source.markdown_uri:
            legacy_reads.append(key.root)
            with rig.engine.begin() as connection:
                connection.execute(
                    text(
                        "SELECT doc_id FROM documents WHERE doc_id=:d FOR UPDATE NOWAIT"
                    ),
                    {"d": first.doc_id},
                ).scalar_one()
                if extra_legacy_grid:
                    # A second packing generation can publish during the
                    # artifact read. Its row sorts after the checked donor.
                    connection.execute(
                        text("""
                            INSERT INTO chunks (
                                chunk_id, deployment_id, doc_id, version_id, representation_id,
                                section_id, ordinal, block_start, block_end, chunk_content_hash,
                                extraction_input_hash, char_start, char_end, chunker_version,
                                reuse_identity_hash, text_origin_at
                            )
                            SELECT :new, deployment_id, doc_id, version_id, representation_id,
                                   section_id, ordinal, block_start, block_end, chunk_content_hash,
                                   extraction_input_hash, char_start, char_end, 'rolling-generation',
                                   reuse_identity_hash, text_origin_at
                            FROM chunks WHERE chunk_id=:original
                        """),
                        {
                            "new": UUID(int=(1 << 128) - 1),
                            "original": donor["chunk_id"],
                        },
                    )
        return read_bytes(key=key)

    chunk_artifacts = Mock(wraps=rig.artifact_store)
    chunk_artifacts.read_bytes.side_effect = read_donor_without_lock
    monkeypatch.setattr(handler, "_artifact_store", chunk_artifacts)
    second = _observe(rig=rig, content="We ship\u2028 tomorrow", modified_at=_FEB_2024)
    rig.drain()
    [corrected] = _chunks(rig=rig, version_id=second.version_id)
    identity = corrected["reuse_identity_hash"]
    assert identity == donor["reuse_identity_hash"]
    assert legacy_reads == [source.markdown_uri]
    assert corrected["text_origin_at"] == _JAN_2024
    matches = rig.chunk_catalog.text_origin_matches(
        deployment_id=_DEPLOYMENT_ID,
        doc_id=first.doc_id,
        version_id=second.version_id,
        reuse_identity_hashes=(identity,),
        not_after=_MAR_2026,
    )
    assert matches[identity].version_no == 2  # 07c wins the date tie.
    handler._legacy_block_exactness.cache_clear()
    third = _observe(rig=rig, content="We\u2028 ship tomorrow", modified_at=_MAR_2026)
    rig.drain()
    [inherited] = _chunks(rig=rig, version_id=third.version_id)
    assert inherited["text_origin_at"] == _JAN_2024
    assert legacy_reads == [source.markdown_uri]  # No reads even on a cold cache.


def test_locked_origin_recheck_validates_fallback_after_corrected_donor_is_deleted(
    rig: _ReuseRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = "We ship  tomorrow"
    with monkeypatch.context() as legacy:
        _use_legacy_blockizer(legacy)
        first = _observe(rig=rig, content=original, modified_at=_JAN_2024)
        rig.drain()
    second = _observe(rig=rig, content="We ship\u2028 tomorrow", modified_at=_FEB_2024)
    rig.drain()
    [legacy_donor] = _chunks(rig=rig, version_id=first.version_id)
    [corrected_donor] = _chunks(rig=rig, version_id=second.version_id)
    assert (
        legacy_donor["text_origin_at"] == corrected_donor["text_origin_at"] == _JAN_2024
    )
    assert legacy_donor["reuse_identity_hash"] == corrected_donor["reuse_identity_hash"]

    source = rig.chunk_catalog.chunk_source(
        representation_id=legacy_donor["representation_id"]
    )
    handler = rig.worker._registry.handler_for(stage=PipelineStage.CHUNK)
    assert isinstance(handler, ChunkHandler)
    handler._legacy_block_exactness.cache_clear()
    lock_lineage = chunk_catalog.lock_chunk_lineage
    read_bytes = rig.artifact_store.read_bytes
    legacy_reads: list[str] = []
    exclusive_locks = 0

    def delete_before_first_lock(
        *, connection: Connection, deployment_id: UUID, doc_id: UUID, exclusive: bool
    ) -> None:
        nonlocal exclusive_locks
        if exclusive:
            exclusive_locks += 1
            if exclusive_locks == 1:
                assert not legacy_reads  # The corrected donor won the preflight tie.
                with rig.engine.begin() as writer:
                    writer.execute(
                        text(
                            "UPDATE document_versions SET deleted_at = now() WHERE version_id = :v"
                        ),
                        {"v": second.version_id},
                    )
        lock_lineage(
            connection=connection,
            deployment_id=deployment_id,
            doc_id=doc_id,
            exclusive=exclusive,
        )

    def read_fallback_without_lock(*, key: ObjectKey) -> bytes:
        if key.root in (source.markdown_uri, source.blocks_uri):
            legacy_reads.append(key.root)
            with rig.engine.begin() as writer:
                writer.execute(
                    text(
                        "SELECT doc_id FROM documents WHERE doc_id=:d FOR UPDATE NOWAIT"
                    ),
                    {"d": first.doc_id},
                ).scalar_one()
        return read_bytes(key=key)

    chunk_artifacts = Mock(wraps=rig.artifact_store)
    chunk_artifacts.read_bytes.side_effect = read_fallback_without_lock
    monkeypatch.setattr(handler, "_artifact_store", chunk_artifacts)
    monkeypatch.setattr(chunk_catalog, "lock_chunk_lineage", delete_before_first_lock)
    before_calls = len(rig.calls)
    before_embeddings = len(rig.provider.embedded_texts)
    third = _observe(rig=rig, content=original, modified_at=_MAR_2026)
    rig.drain()

    [receiver] = _chunks(rig=rig, version_id=third.version_id)
    assert receiver["text_origin_at"] == _JAN_2024
    assert receiver["extraction_input_hash"] == legacy_donor["extraction_input_hash"]
    assert exclusive_locks == 2
    assert legacy_reads == [source.markdown_uri, source.blocks_uri]
    assert len(rig.calls) == before_calls
    assert len(rig.provider.embedded_texts) == before_embeddings


def test_chunk_retries_when_a_second_deletion_exposes_an_unchecked_fallback(
    rig: _ReuseRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    shipping = "# Shipping\n\nWe ship tomorrow."
    returns = "# Returns\n\nWe accept returns."
    original = f"{shipping}\n\n{returns}"
    with monkeypatch.context() as legacy:
        _use_legacy_blockizer(legacy)
        first = _observe(rig=rig, content=original, modified_at=_JAN_2024)
        rig.drain()
    second = _observe(
        rig=rig,
        content=f"{shipping}\n\n# Returns\n\nWe refuse returns.",
        modified_at=_FEB_2024,
    )
    rig.drain()
    third = _observe(
        rig=rig,
        content=f"# Shipping\n\nWe wait for approval.\n\n{returns}",
        modified_at=_NOV_2025,
    )
    rig.drain()

    donors = _chunks(rig=rig, version_id=first.version_id)
    assert len(donors) == 2
    for version_id, index in ((second.version_id, 0), (third.version_id, 1)):
        corrected = _chunks(rig=rig, version_id=version_id)[index]
        assert corrected["reuse_identity_hash"] == donors[index]["reuse_identity_hash"]
        assert corrected["text_origin_at"] == _JAN_2024
    source = rig.chunk_catalog.chunk_source(
        representation_id=donors[0]["representation_id"]
    )
    handler = rig.worker._registry.handler_for(stage=PipelineStage.CHUNK)
    assert isinstance(handler, ChunkHandler)
    handler._legacy_block_exactness.cache_clear()
    lock_lineage = chunk_catalog.lock_chunk_lineage
    read_bytes = rig.artifact_store.read_bytes
    deleted: set[UUID] = set()

    def delete_donor(version_id: UUID) -> None:
        with rig.engine.begin() as writer:
            writer.execute(
                text("SELECT doc_id FROM documents WHERE doc_id=:d FOR UPDATE NOWAIT"),
                {"d": first.doc_id},
            ).scalar_one()
            writer.execute(
                text(
                    "UPDATE document_versions SET deleted_at = now() WHERE version_id = :v"
                ),
                {"v": version_id},
            )
        deleted.add(version_id)

    def delete_before_first_lock(
        *, connection: Connection, deployment_id: UUID, doc_id: UUID, exclusive: bool
    ) -> None:
        if exclusive and second.version_id not in deleted:
            delete_donor(second.version_id)
        lock_lineage(
            connection=connection,
            deployment_id=deployment_id,
            doc_id=doc_id,
            exclusive=exclusive,
        )

    def delete_during_fallback_read(*, key: ObjectKey) -> bytes:
        if key.root == source.markdown_uri and third.version_id not in deleted:
            assert deleted == {second.version_id}
            delete_donor(third.version_id)
        return read_bytes(key=key)

    chunk_artifacts = Mock(wraps=rig.artifact_store)
    chunk_artifacts.read_bytes.side_effect = delete_during_fallback_read
    monkeypatch.setattr(handler, "_artifact_store", chunk_artifacts)
    monkeypatch.setattr(chunk_catalog, "lock_chunk_lineage", delete_before_first_lock)
    before_calls = len(rig.calls)
    before_embeddings = len(rig.provider.embedded_texts)
    fourth = _observe(rig=rig, content=original, modified_at=_MAR_2026)
    for stage in (PipelineStage.CONVERT, PipelineStage.STRUCTURE):
        assert _run_stage(rig=rig, stage=stage) is RunResultOutcome.SUCCEEDED
    assert (
        _run_stage(rig=rig, stage=PipelineStage.CHUNK)
        is RunResultOutcome.RETRY_SCHEDULED
    )
    assert deleted == {second.version_id, third.version_id}
    assert not _chunks(rig=rig, version_id=fourth.version_id)
    assert _run_stage(rig=rig, stage=PipelineStage.CHUNK) is RunResultOutcome.SUCCEEDED
    rig.drain()

    receivers = _chunks(rig=rig, version_id=fourth.version_id)
    for donor, receiver in zip(donors, receivers, strict=True):
        assert receiver["text_origin_at"] == donor["text_origin_at"] == _JAN_2024
        assert receiver["extraction_input_hash"] == donor["extraction_input_hash"]
        old_claims = rig.claim_catalog.claims_for_chunks(chunk_ids=(donor["chunk_id"],))
        new_claims = rig.claim_catalog.claims_for_chunks(
            chunk_ids=(receiver["chunk_id"],)
        )
        assert old_claims and new_claims == old_claims
    assert len(rig.calls) == before_calls
    assert len(rig.provider.embedded_texts) == before_embeddings


def test_back_filled_older_edition_is_extracted_afresh(rig: _ReuseRig) -> None:
    """A 2024 edition ingested after the 2026 one never inherits 2026."""
    newer = _observe(rig=rig, content=_paragraphs(edited=True), modified_at=_MAR_2026)
    rig.drain()
    newer_chunks = _chunks(rig=rig, version_id=newer.version_id)
    baseline_selection = rig.selection_calls()
    older = _observe(rig=rig, content=_paragraphs(edited=False), modified_at=_JAN_2024)
    rig.drain()

    older_chunks = _chunks(rig=rig, version_id=older.version_id)
    shared = {row["reuse_identity_hash"] for row in newer_chunks} & {
        row["reuse_identity_hash"] for row in older_chunks
    }
    assert shared  # the identity matches, the date rule refuses it
    assert {row["text_origin_at"] for row in older_chunks} == {_JAN_2024}
    assert rig.selection_calls() - baseline_selection == len(older_chunks)
    for row in older_chunks:
        assert _asserted_at(rig=rig, chunk_id=row["chunk_id"], minted=True) == {
            _JAN_2024
        }
    # the 2026 claims keep the date they were stamped with
    for row in newer_chunks:
        assert _asserted_at(rig=rig, chunk_id=row["chunk_id"], minted=True) == {
            _MAR_2026
        }


def test_deleted_origin_version_is_not_eligible(rig: _ReuseRig) -> None:
    """Chunks created after a deletion never draw on the deleted version."""
    first = _observe(rig=rig, content=_paragraphs(edited=False), modified_at=_DEC_2023)
    rig.drain()
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE document_versions SET deleted_at = now() WHERE version_id = :v"
            ),
            {"v": first.version_id},
        )
    baseline_selection = rig.selection_calls()
    second = _observe(rig=rig, content=_paragraphs(edited=True), modified_at=_NOV_2025)
    rig.drain()

    v2 = _chunks(rig=rig, version_id=second.version_id)
    assert {row["text_origin_at"] for row in v2} == {_NOV_2025}
    assert rig.selection_calls() - baseline_selection == len(v2)
    # the deleted version's own rows keep the origin they were recorded with
    assert {
        row["text_origin_at"] for row in _chunks(rig=rig, version_id=first.version_id)
    } == {_DEC_2023}


def test_undated_version_has_no_origin_and_no_match(rig: _ReuseRig) -> None:
    """With no version date the origin stays unknown; nothing is inherited."""
    _observe(rig=rig, content=_paragraphs(edited=False), modified_at=_DEC_2023)
    rig.drain()
    baseline_selection = rig.selection_calls()
    second = _observe(rig=rig, content=_paragraphs(edited=True), modified_at=None)
    rig.drain()

    v2 = _chunks(rig=rig, version_id=second.version_id)
    assert {row["text_origin_at"] for row in v2} == {None}
    assert all(row["reuse_identity_hash"] for row in v2)
    assert rig.selection_calls() - baseline_selection == len(v2)
    for row in v2:
        assert _asserted_at(rig=rig, chunk_id=row["chunk_id"], minted=True) == {None}


def test_pre_d140_chunk_rows_are_never_matched(rig: _ReuseRig) -> None:
    """Rows without an identity or origin (created before D140) match nothing."""
    first = _observe(rig=rig, content=_paragraphs(edited=False), modified_at=_DEC_2023)
    rig.drain()
    identities = tuple(
        str(row["reuse_identity_hash"])
        for row in _chunks(rig=rig, version_id=first.version_id)
    )
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE chunks SET text_origin_at = NULL, reuse_identity_hash = NULL"
                " WHERE version_id = :v"
            ),
            {"v": first.version_id},
        )
    assert (
        rig.chunk_catalog.text_origin_matches(
            deployment_id=_DEPLOYMENT_ID,
            doc_id=first.doc_id,
            version_id=first.version_id,
            reuse_identity_hashes=identities,
            not_after=_NOV_2025,
        )
        == {}
    )
