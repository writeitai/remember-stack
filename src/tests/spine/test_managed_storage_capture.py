"""Managed storage writer grammar and independent D152 resource preimages."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

from pydantic import SecretStr
import pytest

from rememberstack.adapters.fsit_storage_capture import ProviderRequest
from rememberstack.core.corpus_export import desired_export_revision
from rememberstack.core.corpus_export import GeneratedFile
from rememberstack.core.storage_capture import capture_request_id
from rememberstack.core.storage_capture import member_payload_digest
from rememberstack.model.storage_capture import StorageNativeWitness
from rememberstack.model.storage_capture import StorageReferenceMember
from rememberstack.profiles.managed_storage_capture import _resource_set
from rememberstack.profiles.managed_storage_capture import _Spool
from rememberstack.profiles.managed_storage_capture import check_capture_configuration
from rememberstack.profiles.managed_storage_capture import (
    ManagedStorageCaptureUnavailable,
)
from rememberstack.profiles.managed_storage_capture import replay_completed_capture
from rememberstack.profiles.managed_storage_capture import StorageCaptureCatalog
from rememberstack.profiles.storage_capture_profile import build_managed_storage_profile
from rememberstack.profiles.storage_capture_profile import ManagedStorageCaptureProfile
from rememberstack.profiles.storage_capture_profile import profile_bytes
from rememberstack.spine.storage_capture_catalog import NativeCorpusDocument
from rememberstack.workers.corpus_export import load_document_export
from tests.corpus_export_support import authority
from tests.corpus_export_support import AuthorityStore
from tests.corpus_export_support import digest
from tests.corpus_export_support import files_only_document
from tests.storage_capture_support import CaptureStore
from tests.storage_capture_support import DiskEvidence
from tests.storage_capture_support import FIXTURES
from tests.storage_capture_support import SyntheticProvider

_DOCUMENT = "00000000-0000-0000-0000-000000000001"
_PREFIX = f"{_DOCUMENT}/{'a' * 64}"
_REPRESENTATION = f"{_PREFIX}/00000000-0000-0000-0000-000000000002"
_GENERATION = "00000000-0000-0000-0000-000000000003"
_INPUT = "c" * 64


@pytest.mark.parametrize(
    "key",
    [
        f"{_REPRESENTATION}/pageindex.json",
        f"{_REPRESENTATION}/structure/{_GENERATION}/pageindex.json",
        f"{_PREFIX}/references/{_INPUT}.ndjson",
    ],
)
def test_unregistered_sidecars_and_reference_bodies_are_representation_artifacts(
    key: str,
) -> None:
    assert (
        StorageCaptureCatalog._unreferenced_class(role="artifacts", key=key)
        == "artifacts.unregistered_representation"
    )
    with pytest.raises(
        ManagedStorageCaptureUnavailable, match="^capture_writer_class_unknown$"
    ):
        StorageCaptureCatalog._unreferenced_class(role="raw", key=key)
    with pytest.raises(
        ManagedStorageCaptureUnavailable, match="^capture_writer_class_unknown$"
    ):
        StorageCaptureCatalog._unreferenced_class(role="corpus", key=key)


@pytest.mark.parametrize(
    "key",
    [
        f"{_REPRESENTATION}/extra/pageindex.json",
        f"{_REPRESENTATION}/structure/pageindex.json",
        f"{_REPRESENTATION}/structure/{_GENERATION}/other.json",
        f"{_REPRESENTATION}/structure/{_GENERATION}/pageindex.ndjson",
        f"{_REPRESENTATION}/structure/not-a-uuid/pageindex.json",
        f"{_REPRESENTATION}/structure/{_GENERATION}/extra/pageindex.json",
        f"{_REPRESENTATION}/structure/{_GENERATION}/pageindex.json/extra",
        f"{_REPRESENTATION}/references/{_INPUT}.ndjson",
        f"{_PREFIX}/references/{_INPUT}/body.ndjson",
        f"{_PREFIX}/references/{_INPUT}.json",
        f"{_PREFIX}/references/{'z' * 64}.ndjson",
        f"{_PREFIX}/references/{'c' * 63}.ndjson",
        f"{_PREFIX}/references/{'c' * 65}.ndjson",
        f"{_PREFIX}/references/{'C' * 64}.ndjson",
        f"{_PREFIX}/references/{_INPUT}xndjson",
        f"{_PREFIX}/pageindex.json",
        f"{_REPRESENTATION}/pageindexxjson",
        f"{_DOCUMENT}/{'z' * 64}/references/{_INPUT}.ndjson",
    ],
)
def test_unregistered_artifact_near_misses_fail_closed(key: str) -> None:
    with pytest.raises(
        ManagedStorageCaptureUnavailable, match="^capture_writer_class_unknown$"
    ):
        StorageCaptureCatalog._unreferenced_class(role="artifacts", key=key)


def test_unregistered_upload_accepts_managed_upload_id() -> None:
    upload_id = "aZ0_-" * 6 + "aZ"
    assert (
        StorageCaptureCatalog._unreferenced_class(
            role="raw", key=f"uploads/{upload_id}"
        )
        == "raw.unregistered_upload"
    )


@pytest.mark.parametrize(
    "upload_id", ["a" * 31, "a" * 33, "a" * 31 + ".", "a" * 32 + "/child"]
)
def test_unregistered_upload_near_misses_fail_closed(upload_id: str) -> None:
    with pytest.raises(
        ManagedStorageCaptureUnavailable, match="^capture_writer_class_unknown$"
    ):
        StorageCaptureCatalog._unreferenced_class(
            role="raw", key=f"uploads/{upload_id}"
        )


def test_resource_set_matches_independent_document_and_keeps_zero(
    tmp_path: Path,
) -> None:
    """Match the binding literal JSON/preimage and actual once-counted amounts."""
    spool = _Spool(path=tmp_path / "resource.sqlite")
    try:
        for identity, amount in (("b" * 64, "17"), ("a" * 64, "0")):
            spool.resource(
                component="canonical_object",
                store="raw",
                identity=identity,
                version="c" * 64,
                evidence="d" * 64,
                measured_bytes=amount,
                original_subset="canonical_raw",
            )
        # Repeated logical references never make an additional stored origin.
        spool.resource(
            component="canonical_object",
            store="raw",
            identity="b" * 64,
            version="c" * 64,
            evidence="d" * 64,
            measured_bytes="17",
            original_subset="canonical_raw",
        )
        excluded = StorageReferenceMember(
            opaque_id="f" * 64,
            payload_digest="0" * 64,
            component="canonical_object",
            purpose="privacy_control",
            store_binding_id="artifacts",
            resource_identity="a" * 64,
            version_identity="c" * 64,
            logical_bytes="9999",
            alias_group=None,
        )
        excluded = excluded.model_copy(
            update={"payload_digest": member_payload_digest(member=excluded)}
        )
        spool.member(member=excluded)
        spool.resource(
            component=None,
            store="artifacts",
            identity=excluded.resource_identity,
            version=excluded.version_identity,
            evidence="d" * 64,
            measured_bytes=excluded.logical_bytes,
        )
        assert tuple(spool.members()) == (excluded,)
        actual, measured = _resource_set(
            spool=spool, capture_id="e" * 64, component="canonical_object"
        )
        document = {
            "contract": "rememberstack.storage_resource_set.v1",
            "capture_id": "e" * 64,
            "component": "canonical_object",
            "resources": [
                {
                    "store_binding_id": "raw",
                    "resource_identity": identity,
                    "version_identity": "c" * 64,
                    "resource_evidence_digest": "d" * 64,
                    "measured_bytes": amount,
                }
                for identity, amount in (("a" * 64, "0"), ("b" * 64, "17"))
            ],
        }
        canonical = json.dumps(
            document, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ).encode()
        assert (
            actual
            == hashlib.sha256(
                b"rememberstack.storage_resource_set.v1\0" + canonical
            ).hexdigest()
        )
        assert measured == 17
        # A distinct serving copy and a derivative are in the same component.
        for identity in ("b" * 64, "e" * 64):
            spool.resource(
                component="p3_origin",
                store="corpus",
                identity=identity,
                version="c" * 64,
                evidence="d" * 64,
                measured_bytes="17",
                original_subset="corpus_original_copy"
                if identity == "b" * 64
                else None,
            )
        breakdown = spool.retained_byte_breakdown()
        assert breakdown.canonical_raw_bytes == "17"
        assert breakdown.corpus_original_copy_bytes == "17"
        assert (
            _resource_set(spool=spool, capture_id="e" * 64, component="p3_origin")[1]
            == 34
        )
        with pytest.raises(
            ManagedStorageCaptureUnavailable,
            match="capture_resource_ownership_conflict",
        ):
            spool.resource(
                component="canonical_object",
                store="raw",
                identity="b" * 64,
                version="c" * 64,
                evidence="d" * 64,
                measured_bytes="17",
                original_subset=None,
            )
        with pytest.raises(
            ManagedStorageCaptureUnavailable,
            match="capture_resource_ownership_conflict",
        ):
            spool.resource(
                component="canonical_object",
                store="raw",
                identity="b" * 64,
                version="c" * 64,
                evidence="d" * 64,
                measured_bytes="18",
                original_subset="canonical_raw",
            )
    finally:
        spool.close()


@pytest.mark.parametrize("mixed", [False, True])
def test_versioned_original_breakdown_follows_provider_origins(
    tmp_path: Path, mixed: bool
) -> None:
    """Exercise exact provider classification and durable v3 assembly locally."""
    fixture = json.loads((FIXTURES / "live_corpus_profile.json").read_bytes())
    prior = ManagedStorageCaptureProfile.model_validate_json(
        json.dumps(fixture["profile"])
    )
    profile = build_managed_storage_profile(
        native=prior.native.model_copy(update={"terminal_member_version": "v2"}),
        bindings=prior.bindings,
        managed_runtime_source_digest=prior.managed_runtime_source_digest,
        provider_profile_digest=prior.provider_profile_digest,
        provider_clock_profile_digest=prior.provider_clock_profile_digest,
        include_retained_byte_breakdown=True,
    )
    folder = "pdf/original--" + "a" * 24
    original = folder + "/original.pdf"
    derivative = folder + "/document.md"
    artifact = _REPRESENTATION + "/document.md"
    objects = {
        "raw": {"canonical": b"file", "uploads/" + "a" * 32: b"staged upload"},
        "artifacts": {artifact: b"body"},
        "corpus": {
            original: b"file",
            derivative: b"derived",
            "llms.txt": b"nav",
            folder + "/staging.pdf": b"staging",
        },
    }

    def store_for(role: str, bodies: dict[str, bytes]) -> Any:
        """Expose ordinary lookups without a production MinIO dependency."""
        store = Mock(spec=CaptureStore)
        store.filesystem = profile.bindings.filesystem_for(role=role)
        store.capture_store_identity.return_value = store.filesystem
        store.iter_capture_key_candidates.side_effect = lambda: iter(bodies)
        store.read_bytes.side_effect = lambda *, key: bodies[key.root]
        return store

    stores = {role: store_for(role, bodies) for role, bodies in objects.items()}
    request = profile.request(cut_at_unix_us="1800000000000000")
    capture_id = capture_request_id(request=request)
    binding = profile.bindings
    provider = SyntheticProvider(
        request=ProviderRequest(
            cell_id=binding.provider_cell_id,
            cut_at_unix_us=request.cut_at_unix_us,
            filesystem_ids=tuple(
                sorted(row.filesystem_id for row in binding.filesystems)
            ),
            organisation_id=binding.provider_organisation_id,
            protocol="fsit-capture-v1",
        ),
        stores=stores,
    )
    evidence = DiskEvidence(tmp_path / "evidence")
    key = SecretStr("fixture-only")
    connect = Mock(
        side_effect=AssertionError("assembly cannot open a native connection")
    )
    catalog = StorageCaptureCatalog(
        collector_connect=connect,
        provider=provider,
        stores=stores,
        evidence_store=evidence,
        profile=profile,
        identity_key=key,
    )
    check_capture_configuration(
        request=request, profile=profile, stores=stores, identity_key=key
    )
    manifest = provider.manifest
    witness = StorageNativeWitness(
        capture_id=capture_id,
        deployment_id=request.deployment_id,
        profile_digest=request.native_capture_profile_digest,
        source_digest="7" * 64,
        schema_digest="8" * 64,
        backend_identity="backend",
        transaction_identity="transaction",
        view_identity="view",
        view_acquired_before_unix_us="1",
        view_acquired_after_unix_us="2",
        guard_acquired_before_unix_us="1",
        guard_acquired_after_unix_us="2",
        guard_checked_after_unix_us="3",
        release_before_unix_us="4",
        release_after_unix_us="5",
        clock_profile_digest="9" * 64,
        clock_error_us="1",
        allocation_records_digest="a" * 64,
    )
    references = [
        ("raw", "canonical", "content_objects.raw_uri", "original-one"),
        ("raw", "canonical", "content_objects.raw_uri", "original-alias"),
        ("artifacts", artifact, "document_representations.markdown_uri", "artifact"),
        ("corpus", original, "documents.corpus_original", "mounted-original"),
        ("corpus", derivative, "documents.corpus_derivative", "derived"),
    ]
    if mixed:
        references.append(("corpus", original, "documents.corpus_derivative", "mixed"))
    tmp_path.mkdir(parents=True, exist_ok=True)
    spool = _Spool(path=tmp_path / "capture.sqlite")
    try:
        catalog._stage_provider(
            spool=spool, pending=provider, provider=manifest, capture_id=capture_id
        )
        for role, name, native_class, native_id in references:
            catalog._reference(
                spool=spool,
                provider=manifest,
                role=role,
                key=name,
                native_class=native_class,
                native_id=native_id,
                recorded_bytes=None,
                required=True,
            )
        if mixed:
            with pytest.raises(
                ManagedStorageCaptureUnavailable, match="capture_mixed_original_subset"
            ):
                catalog._classify_items(
                    spool=spool, provider=manifest, capture_id=capture_id, native=Mock()
                )
            return
        catalog._classify_items(
            spool=spool, provider=manifest, capture_id=capture_id, native=Mock()
        )
        evidence.persist_native_evidence(
            capture_id=capture_id,
            witness=profile_bytes(record=witness),
            allocations=b"fixture",
            profile=profile_bytes(record=profile),
        )
        completed = catalog._publish(
            spool=spool, request=request, witness=witness, provider=manifest
        )
        assert completed.contract == "rememberstack.storage_capture.v3"
        breakdown = completed.retained_byte_breakdown
        assert breakdown is not None
        assert breakdown.canonical_raw_bytes == "4"
        assert breakdown.corpus_original_copy_bytes == "4"
        totals = {
            row.component: row.measured_bytes for row in completed.component_records
        }
        assert totals["canonical_object"] == "8"
        assert totals["p3_origin"] == "14"
        body = evidence.read_manifest(capture_id=capture_id)
        assert body is not None
        assert (
            replay_completed_capture(
                evidence_store=evidence, request=request, profile=profile, body=body
            ).manifest
            == completed
        )
    finally:
        spool.close()


def _run_corpus_capture(
    *,
    tmp_path: Path,
    raw_objects: dict[str, bytes],
    artifact_objects: dict[str, bytes],
    corpus_objects: dict[str, bytes],
    raw_refs: list[tuple[str, str, str | None]],
    artifact_refs: list[tuple[str, str, str]],
    corpus_seeds: list[NativeCorpusDocument],
):
    fixture = json.loads((FIXTURES / "live_corpus_profile.json").read_bytes())
    prior = ManagedStorageCaptureProfile.model_validate_json(
        json.dumps(fixture["profile"])
    )
    profile = build_managed_storage_profile(
        native=prior.native.model_copy(update={"terminal_member_version": "v2"}),
        bindings=prior.bindings,
        managed_runtime_source_digest=prior.managed_runtime_source_digest,
        provider_profile_digest=prior.provider_profile_digest,
        provider_clock_profile_digest=prior.provider_clock_profile_digest,
        include_retained_byte_breakdown=True,
    )

    def store_for(role: str, bodies: dict[str, bytes]) -> Any:
        store = Mock(spec=CaptureStore)
        store.filesystem = profile.bindings.filesystem_for(role=role)
        store.capture_store_identity.return_value = store.filesystem
        store.iter_capture_key_candidates.side_effect = lambda: iter(bodies)
        store.read_bytes.side_effect = lambda *, key: bodies[key.root]
        return store

    stores = {
        "raw": store_for("raw", raw_objects),
        "artifacts": store_for("artifacts", artifact_objects),
        "corpus": store_for("corpus", corpus_objects),
    }
    request = profile.request(cut_at_unix_us="1800000000000000")
    capture_id = capture_request_id(request=request)
    binding = profile.bindings
    provider = SyntheticProvider(
        request=ProviderRequest(
            cell_id=binding.provider_cell_id,
            cut_at_unix_us=request.cut_at_unix_us,
            filesystem_ids=tuple(
                sorted(row.filesystem_id for row in binding.filesystems)
            ),
            organisation_id=binding.provider_organisation_id,
            protocol="fsit-capture-v1",
        ),
        stores=stores,
    )
    evidence = DiskEvidence(tmp_path / "evidence")
    catalog = StorageCaptureCatalog(
        collector_connect=Mock(side_effect=AssertionError("no live DB needed")),
        provider=provider,
        stores=stores,
        evidence_store=evidence,
        profile=profile,
        identity_key=SecretStr("fixture-only"),
    )
    manifest = provider.manifest
    witness = StorageNativeWitness(
        capture_id=capture_id,
        deployment_id=request.deployment_id,
        profile_digest=request.native_capture_profile_digest,
        source_digest="7" * 64,
        schema_digest="8" * 64,
        backend_identity="backend",
        transaction_identity="transaction",
        view_identity="view",
        view_acquired_before_unix_us="1",
        view_acquired_after_unix_us="2",
        guard_acquired_before_unix_us="1",
        guard_acquired_after_unix_us="2",
        guard_checked_after_unix_us="3",
        release_before_unix_us="4",
        release_after_unix_us="5",
        clock_profile_digest="9" * 64,
        clock_error_us="1",
        allocation_records_digest="a" * 64,
    )
    tmp_path.mkdir(parents=True, exist_ok=True)
    spool = _Spool(path=tmp_path / "capture.sqlite")
    try:
        catalog._stage_provider(
            spool=spool, pending=provider, provider=manifest, capture_id=capture_id
        )
        for key, native_id, byte_len in raw_refs:
            catalog._reference(
                spool=spool,
                provider=manifest,
                role="raw",
                key=key,
                native_class="content_objects.raw_uri",
                native_id=native_id,
                recorded_bytes=byte_len,
                required=True,
            )
        for key, native_class, native_id in artifact_refs:
            catalog._reference(
                spool=spool,
                provider=manifest,
                role="artifacts",
                key=key,
                native_class=native_class,
                native_id=native_id,
                recorded_bytes=None,
                required=True,
            )
        for seed in corpus_seeds:
            catalog._stage_corpus_document(spool=spool, seed=seed, provider=manifest)
        catalog._classify_items(
            spool=spool, provider=manifest, capture_id=capture_id, native=Mock()
        )
        evidence.persist_native_evidence(
            capture_id=capture_id,
            witness=profile_bytes(record=witness),
            allocations=b"fixture",
            profile=profile_bytes(record=profile),
        )
        return catalog._publish(
            spool=spool, request=request, witness=witness, provider=manifest
        ), stores
    finally:
        spool.close()


def test_files_only_capture_classifies_original_once_without_conversion_manifest(
    tmp_path: Path,
) -> None:
    raw_bytes = b"closed session transcript bytes\n"
    raw_hash = digest(raw_bytes)
    doc = files_only_document(content_hash=raw_hash, byte_size=len(raw_bytes))
    pinned = doc.path
    revision = desired_export_revision(doc)
    published_doc = files_only_document(
        content_hash=raw_hash,
        byte_size=len(raw_bytes),
        corpus_pinned_path=pinned,
        corpus_published_revision=revision,
    )
    export = load_document_export(published_doc, artifact_store=AuthorityStore())
    doc_json = next(f for f in export.files if f.path == "document.json")
    index_md = next(f for f in export.files if f.path == "_index.md")
    assert isinstance(doc_json, GeneratedFile) and isinstance(index_md, GeneratedFile)

    completed, stores = _run_corpus_capture(
        tmp_path=tmp_path,
        raw_objects={doc.raw_uri: raw_bytes},
        artifact_objects={},
        corpus_objects={
            f"{pinned}/original.txt": raw_bytes,
            f"{pinned}/document.json": doc_json.content,
            f"{pinned}/_index.md": index_md.content,
            "llms.txt": b"root nav",
        },
        raw_refs=[(doc.raw_uri, raw_hash, str(len(raw_bytes)))],
        artifact_refs=[],
        corpus_seeds=[
            NativeCorpusDocument(
                doc_id=doc.doc_id, paths=(pinned,), document=published_doc
            )
        ],
    )
    stores["artifacts"].read_bytes.assert_not_called()
    totals = {r.component: int(r.measured_bytes) for r in completed.component_records}
    assert totals["canonical_object"] == len(raw_bytes)
    expected_p3 = (
        len(raw_bytes)
        + len(doc_json.content)
        + len(index_md.content)
        + len(b"root nav")
    )
    assert totals["p3_origin"] == expected_p3
    breakdown = completed.retained_byte_breakdown
    assert breakdown is not None
    assert int(breakdown.canonical_raw_bytes) == len(raw_bytes)
    assert int(breakdown.corpus_original_copy_bytes) == len(raw_bytes)
    # Billable file bytes = canonical_object + p3_origin - corpus_original_copy_bytes
    assert totals["canonical_object"] + totals["p3_origin"] - int(
        breakdown.corpus_original_copy_bytes
    ) == len(raw_bytes) + len(doc_json.content) + len(index_md.content) + len(
        b"root nav"
    )


def test_files_only_capture_rejects_length_mismatch_missing_length_and_bad_pin(
    tmp_path: Path,
) -> None:
    raw_bytes = b"session bytes"
    raw_hash = digest(raw_bytes)
    doc = files_only_document(content_hash=raw_hash, byte_size=len(raw_bytes))
    pinned = doc.path
    revision = desired_export_revision(doc)
    published_doc = files_only_document(
        content_hash=raw_hash,
        byte_size=len(raw_bytes),
        corpus_pinned_path=pinned,
        corpus_published_revision=revision,
    )
    # Truncated corpus original copy refuses via recorded_bytes mismatch.
    with pytest.raises(
        ManagedStorageCaptureUnavailable, match="^capture_reference_length_mismatch$"
    ):
        _run_corpus_capture(
            tmp_path=tmp_path / "mismatch",
            raw_objects={doc.raw_uri: raw_bytes},
            artifact_objects={},
            corpus_objects={
                f"{pinned}/original.txt": b"short",
                f"{pinned}/document.json": b"{}",
                f"{pinned}/_index.md": b"idx",
            },
            raw_refs=[(doc.raw_uri, raw_hash, str(len(raw_bytes)))],
            artifact_refs=[],
            corpus_seeds=[
                NativeCorpusDocument(
                    doc_id=doc.doc_id, paths=(pinned,), document=published_doc
                )
            ],
        )

    # Missing byte_size on unconverted doc refuses explicitly.
    missing_len_doc = files_only_document(
        content_hash=raw_hash,
        byte_size=None,
        corpus_pinned_path=pinned,
        corpus_published_revision=revision,
    )
    with pytest.raises(
        ManagedStorageCaptureUnavailable,
        match="^capture_corpus_original_length_missing$",
    ):
        _run_corpus_capture(
            tmp_path=tmp_path / "missing_len",
            raw_objects={doc.raw_uri: raw_bytes},
            artifact_objects={},
            corpus_objects={
                f"{pinned}/original.txt": raw_bytes,
                f"{pinned}/document.json": b"{}",
                f"{pinned}/_index.md": b"idx",
            },
            raw_refs=[(doc.raw_uri, raw_hash, str(len(raw_bytes)))],
            artifact_refs=[],
            corpus_seeds=[
                NativeCorpusDocument(
                    doc_id=doc.doc_id, paths=(pinned,), document=missing_len_doc
                )
            ],
        )

    # Forged corpus_pinned_path refuses with declared capture_corpus_path_invalid.
    forged_doc = files_only_document(
        content_hash=raw_hash,
        byte_size=len(raw_bytes),
        corpus_pinned_path="document/con--" + "0" * 24,
        corpus_published_revision=revision,
    )
    with pytest.raises(
        ManagedStorageCaptureUnavailable, match="^capture_corpus_path_invalid$"
    ):
        _run_corpus_capture(
            tmp_path=tmp_path / "bad_pin",
            raw_objects={doc.raw_uri: raw_bytes},
            artifact_objects={},
            corpus_objects={},
            raw_refs=[(doc.raw_uri, raw_hash, str(len(raw_bytes)))],
            artifact_refs=[],
            corpus_seeds=[
                NativeCorpusDocument(
                    doc_id=doc.doc_id, paths=(pinned,), document=forged_doc
                )
            ],
        )


def test_promoted_files_only_capture_reuses_pinned_path_and_excludes_original_once(
    tmp_path: Path,
) -> None:
    unconverted = files_only_document()
    pinned = unconverted.path
    promoted_base, artifact_store, raw_store = authority()
    raw_bytes = raw_store.objects[promoted_base.raw_uri]
    raw_hash = digest(raw_bytes)
    promoted = promoted_base.__class__(
        **{
            **promoted_base.__dict__,
            "doc_id": unconverted.doc_id,
            "version_id": unconverted.version_id,
            "content_hash": raw_hash,
            "raw_uri": unconverted.raw_uri,
            "mime": "text/plain",
            "family": "text",
            "title": "Promoted Title",
            "placement_path": "Finance/Promoted",
            "byte_size": len(raw_bytes),
            "corpus_pinned_path": pinned,
        }
    )
    revision = desired_export_revision(promoted)
    promoted = promoted.__class__(
        **{**promoted.__dict__, "corpus_published_revision": revision}
    )
    export = load_document_export(promoted, artifact_store=artifact_store)
    assert export.path == pinned
    corpus_objects: dict[str, bytes] = {}
    for file in export.files:
        if isinstance(file, GeneratedFile):
            corpus_objects[f"{pinned}/{file.path}"] = file.content
        elif file.store == "raw":
            corpus_objects[f"{pinned}/{file.path}"] = raw_bytes
        else:
            corpus_objects[f"{pinned}/{file.path}"] = artifact_store.objects[file.uri]
    assert (
        promoted.conversion_uri is not None
        and promoted.markdown_uri is not None
        and promoted.pageindex_uri is not None
    )
    conv_uri = promoted.conversion_uri
    md_uri = promoted.markdown_uri
    pi_uri = promoted.pageindex_uri
    artifact_objects = {
        conv_uri: artifact_store.objects[conv_uri],
        md_uri: artifact_store.objects[md_uri],
        pi_uri: artifact_store.objects[pi_uri],
        "recorded/maps/source.json": artifact_store.objects[
            "recorded/maps/source.json"
        ],
        "recorded/assets/plot": artifact_store.objects["recorded/assets/plot"],
    }
    promoted_artifact_refs = [
        (conv_uri, "document_representations.conversion_uri", "r1"),
        (md_uri, "document_representations.markdown_uri", "r1"),
        (pi_uri, "document_structure_generations.pageindex_uri", "g1"),
        ("recorded/maps/source.json", "document_representations.source_map", "r1"),
        ("recorded/assets/plot", "document_representations.derived_asset", "r1:a"),
    ]
    completed, _ = _run_corpus_capture(
        tmp_path=tmp_path / "promoted",
        raw_objects={promoted.raw_uri: raw_bytes},
        artifact_objects=artifact_objects,
        corpus_objects=corpus_objects,
        raw_refs=[(promoted.raw_uri, raw_hash, str(len(raw_bytes)))],
        artifact_refs=promoted_artifact_refs,
        corpus_seeds=[
            NativeCorpusDocument(
                doc_id=promoted.doc_id, paths=(pinned,), document=promoted
            )
        ],
    )
    totals = {r.component: int(r.measured_bytes) for r in completed.component_records}
    breakdown = completed.retained_byte_breakdown
    assert breakdown is not None
    assert int(breakdown.canonical_raw_bytes) == len(raw_bytes)
    assert int(breakdown.corpus_original_copy_bytes) == len(raw_bytes)
    assert totals["p3_origin"] == sum(len(body) for body in corpus_objects.values())
    assert totals["p3_origin"] > len(raw_bytes)

    # Mid-promotion / archived capture (cleared marker or unselected doc) leaves folder as staging.
    updating_doc = promoted.__class__(
        **{**promoted.__dict__, "corpus_published_revision": None}
    )
    mid_completed, _ = _run_corpus_capture(
        tmp_path=tmp_path / "updating",
        raw_objects={promoted.raw_uri: raw_bytes},
        artifact_objects=artifact_objects,
        corpus_objects=corpus_objects,
        raw_refs=[(promoted.raw_uri, raw_hash, str(len(raw_bytes)))],
        artifact_refs=promoted_artifact_refs,
        corpus_seeds=[
            NativeCorpusDocument(
                doc_id=promoted.doc_id, paths=(pinned,), document=updating_doc
            )
        ],
    )
    mid_totals = {
        r.component: int(r.measured_bytes) for r in mid_completed.component_records
    }
    mid_breakdown = mid_completed.retained_byte_breakdown
    assert mid_breakdown is not None
    assert mid_totals["p3_origin"] == 0
    assert int(mid_breakdown.corpus_original_copy_bytes) == 0
    assert int(mid_breakdown.canonical_raw_bytes) == len(raw_bytes)

    # Promoted originals must also require registered byte_size and reject truncation.
    promoted_no_len = promoted.__class__(**{**promoted.__dict__, "byte_size": None})
    with pytest.raises(
        ManagedStorageCaptureUnavailable,
        match="^capture_corpus_original_length_missing$",
    ):
        _run_corpus_capture(
            tmp_path=tmp_path / "promoted_no_len",
            raw_objects={promoted.raw_uri: raw_bytes},
            artifact_objects=artifact_objects,
            corpus_objects=corpus_objects,
            raw_refs=[(promoted.raw_uri, raw_hash, str(len(raw_bytes)))],
            artifact_refs=promoted_artifact_refs,
            corpus_seeds=[
                NativeCorpusDocument(
                    doc_id=promoted.doc_id, paths=(pinned,), document=promoted_no_len
                )
            ],
        )
    truncated_corpus = {**corpus_objects, f"{pinned}/original.txt": b"short"}
    with pytest.raises(
        ManagedStorageCaptureUnavailable, match="^capture_reference_length_mismatch$"
    ):
        _run_corpus_capture(
            tmp_path=tmp_path / "promoted_truncated",
            raw_objects={promoted.raw_uri: raw_bytes},
            artifact_objects=artifact_objects,
            corpus_objects=truncated_corpus,
            raw_refs=[(promoted.raw_uri, raw_hash, str(len(raw_bytes)))],
            artifact_refs=promoted_artifact_refs,
            corpus_seeds=[
                NativeCorpusDocument(
                    doc_id=promoted.doc_id, paths=(pinned,), document=promoted
                )
            ],
        )


def test_files_only_stray_file_and_archive_republish_across_capture_boundary(
    tmp_path: Path,
) -> None:
    raw_bytes = b"session log bytes for capture boundary\n"
    raw_hash = digest(raw_bytes)
    doc = files_only_document(content_hash=raw_hash, byte_size=len(raw_bytes))
    pinned = doc.path
    revision = desired_export_revision(doc)
    published_doc = files_only_document(
        content_hash=raw_hash,
        byte_size=len(raw_bytes),
        corpus_pinned_path=pinned,
        corpus_published_revision=revision,
    )
    export = load_document_export(published_doc, artifact_store=AuthorityStore())
    doc_json = next(f for f in export.files if f.path == "document.json")
    index_md = next(f for f in export.files if f.path == "_index.md")
    assert isinstance(doc_json, GeneratedFile) and isinstance(index_md, GeneratedFile)

    # Cut 1: published files_only folder plus a stray leftover derivative -> stray is staging, original counted once.
    cut1, _ = _run_corpus_capture(
        tmp_path=tmp_path / "cut1",
        raw_objects={doc.raw_uri: raw_bytes},
        artifact_objects={},
        corpus_objects={
            f"{pinned}/original.txt": raw_bytes,
            f"{pinned}/document.json": doc_json.content,
            f"{pinned}/_index.md": index_md.content,
            f"{pinned}/document.md": b"leftover staging",
        },
        raw_refs=[(doc.raw_uri, raw_hash, str(len(raw_bytes)))],
        artifact_refs=[],
        corpus_seeds=[
            NativeCorpusDocument(
                doc_id=doc.doc_id, paths=(pinned,), document=published_doc
            )
        ],
    )
    t1 = {r.component: int(r.measured_bytes) for r in cut1.component_records}
    b1 = cut1.retained_byte_breakdown
    assert b1 is not None
    assert t1["p3_origin"] == len(raw_bytes) + len(doc_json.content) + len(
        index_md.content
    )
    assert int(b1.corpus_original_copy_bytes) == len(raw_bytes)

    # Cut 2: archived/unselected across boundary -> folder objects classify as staging, raw stays canonical_raw.
    cut2, _ = _run_corpus_capture(
        tmp_path=tmp_path / "cut2",
        raw_objects={doc.raw_uri: raw_bytes},
        artifact_objects={},
        corpus_objects={
            f"{pinned}/original.txt": raw_bytes,
            f"{pinned}/document.json": doc_json.content,
            f"{pinned}/_index.md": index_md.content,
        },
        raw_refs=[(doc.raw_uri, raw_hash, str(len(raw_bytes)))],
        artifact_refs=[],
        corpus_seeds=[
            NativeCorpusDocument(doc_id=doc.doc_id, paths=(pinned,), document=None)
        ],
    )
    t2 = {r.component: int(r.measured_bytes) for r in cut2.component_records}
    b2 = cut2.retained_byte_breakdown
    assert b2 is not None
    assert t2["p3_origin"] == 0
    assert int(b2.corpus_original_copy_bytes) == 0
    assert int(b2.canonical_raw_bytes) == len(raw_bytes)

    # Cut 3: republished after unarchive at the exact same pinned path -> original excluded once again.
    cut3, _ = _run_corpus_capture(
        tmp_path=tmp_path / "cut3",
        raw_objects={doc.raw_uri: raw_bytes},
        artifact_objects={},
        corpus_objects={
            f"{pinned}/original.txt": raw_bytes,
            f"{pinned}/document.json": doc_json.content,
            f"{pinned}/_index.md": index_md.content,
        },
        raw_refs=[(doc.raw_uri, raw_hash, str(len(raw_bytes)))],
        artifact_refs=[],
        corpus_seeds=[
            NativeCorpusDocument(
                doc_id=doc.doc_id, paths=(pinned,), document=published_doc
            )
        ],
    )
    t3 = {r.component: int(r.measured_bytes) for r in cut3.component_records}
    b3 = cut3.retained_byte_breakdown
    assert b3 is not None
    assert t3["p3_origin"] == len(raw_bytes) + len(doc_json.content) + len(
        index_md.content
    )
    assert int(b3.corpus_original_copy_bytes) == len(raw_bytes)
