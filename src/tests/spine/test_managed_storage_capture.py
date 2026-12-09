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
