"""Generated D152 profile pins and the explicit live-tree commercial bases."""

import hashlib
import json
from typing import get_args

from pydantic import ValidationError
import pytest
from scripts.generate_storage_capture_fixture import FIXTURE
from scripts.generate_storage_capture_fixture import render

from rememberstack.profiles.storage_capture_profile import build_managed_storage_profile
from rememberstack.profiles.storage_capture_profile import current_class_rules
from rememberstack.profiles.storage_capture_profile import ManagedStorageCaptureProfile
from rememberstack.profiles.storage_capture_profile import StorageMapping
from rememberstack.spine import storage_capture_catalog
from rememberstack.spine import storage_capture_guard
from rememberstack.spine.storage_capture_view import NativeCaptureProfile


def test_original_breakdown_mapping_binds_format_without_changing_terminal_version() -> (
    None
):
    """Keep legacy mapping bytes and refuse the v3/v1 native pairing."""
    prior = ManagedStorageCaptureProfile.model_validate_json(
        json.dumps(json.loads(render())["profile"])
    )

    def build(
        *, native: NativeCaptureProfile, split: bool
    ) -> ManagedStorageCaptureProfile:
        """Switch the mapping independently of the fixture's other pins."""
        return build_managed_storage_profile(
            native=native,
            include_retained_byte_breakdown=split,
            bindings=prior.bindings,
            managed_runtime_source_digest=prior.managed_runtime_source_digest,
            provider_profile_digest=prior.provider_profile_digest,
            provider_clock_profile_digest=prior.provider_clock_profile_digest,
        )

    with pytest.raises(
        ValidationError, match="storage_manifest_requires_v2_terminal_members"
    ):
        build(native=prior.native, split=True)
    native = prior.native.model_copy(update={"terminal_member_version": "v2"})
    v2 = build(native=native, split=False)
    v3 = build(native=native, split=True)
    assert v2.expected_manifest_contract == "rememberstack.storage_capture.v2"
    assert v3.expected_manifest_contract == "rememberstack.storage_capture.v3"
    assert "manifest_contract" not in v2.mapping.model_dump()
    request_v2 = v2.request(cut_at_unix_us="1800000000000000")
    request_v3 = v3.request(cut_at_unix_us="1800000000000000")
    assert request_v2.operator_mapping_digest != request_v3.operator_mapping_digest
    encoded = json.dumps(
        v3.mapping.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    ).encode()
    assert (
        request_v3.operator_mapping_digest
        == hashlib.sha256(b"rememberstack.storage_mapping.v2\0" + encoded).hexdigest()
    )
    for mapping, change in (
        (v2.mapping, {"manifest_contract": None}),
        (v2.mapping, {"manifest_contract": "rememberstack.storage_capture.v3"}),
        (v3.mapping, {"manifest_contract": None}),
        (v3.mapping, {"manifest_contract": "rememberstack.storage_capture.v2"}),
        (v3.mapping, {}),
    ):
        data = mapping.model_dump(mode="json", exclude={"manifest_contract"})
        with pytest.raises(ValidationError):
            StorageMapping.model_validate_json(json.dumps({**data, **change}))
    assert (
        request_v2.model_copy(
            update={"operator_mapping_digest": request_v3.operator_mapping_digest}
        )
        == request_v3
    )


def test_generated_live_profile_is_current() -> None:
    assert FIXTURE.read_text() == render()
    fixture = json.loads(FIXTURE.read_text())
    assert fixture["schema"]["head"] == "p9_79_0100"


def test_native_capture_helpers_accept_the_profile_schema_head() -> None:
    """The shipped SQL and sample model agree with the Alembic-derived head."""
    head = json.loads(render())["schema"]["head"]
    check = f"(SELECT version_num FROM public.alembic_version) <> '{head}'"
    assert check in storage_capture_guard._BODY
    assert check in storage_capture_catalog._BODY
    assert f"'schema_head','{head}'" in storage_capture_guard._BODY
    field = storage_capture_guard.NativeRelationGuardSample.model_fields["schema_head"]
    assert get_args(field.annotation) == (head,)


def test_corpus_copies_never_count_as_canonical_raw() -> None:
    rules = {
        name: (store, purpose, component)
        for name, store, purpose, component in current_class_rules()
    }
    assert rules["content_objects.raw_uri"] == (
        "raw",
        "canonical_raw",
        "canonical_object",
    )
    for name in (
        "documents.corpus_original",
        "documents.corpus_derivative",
        "corpus.navigation",
    ):
        assert rules[name] == ("corpus", "projection_origin", "p3_origin")
    assert rules["corpus.incomplete_or_orphan"] == ("corpus", "staging", None)
    assert "projection_snapshots.gcs_uri" not in rules
    assert "corpus.unpublished_snapshot" not in rules
