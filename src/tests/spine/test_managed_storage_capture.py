"""Managed storage writer grammar and independent D152 resource preimages."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from rememberstack.core.storage_capture import member_payload_digest
from rememberstack.model.storage_capture import StorageReferenceMember
from rememberstack.profiles.managed_storage_capture import _resource_set
from rememberstack.profiles.managed_storage_capture import _Spool
from rememberstack.profiles.managed_storage_capture import (
    ManagedStorageCaptureUnavailable,
)
from rememberstack.profiles.managed_storage_capture import StorageCaptureCatalog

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
                measured_bytes="18",
                original_subset="canonical_raw",
            )
    finally:
        spool.close()
