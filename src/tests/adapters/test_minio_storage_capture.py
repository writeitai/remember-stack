"""Real PostgreSQL native cuts and MinIO live-tree capture classification.

Only the explicitly configured integration DB is used, sequentially. Provider
wire is synthetic: these tests do not qualify MinIO as a provider-at-T source.
"""

import base64
from collections.abc import Iterator
from dataclasses import dataclass
from dataclasses import replace
import json
from pathlib import Path
from typing import Any
from typing import cast
from uuid import UUID
from uuid import uuid4

import psycopg
from psycopg import sql
from pydantic import SecretStr
from pydantic import TypeAdapter
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters.fsit_storage_capture import ProviderRequest
from rememberstack.adapters.selfhost import MinIOObjectStore
from rememberstack.adapters.selfhost import MinIOSettings
from rememberstack.core.corpus_export import corpus_suffix
from rememberstack.core.corpus_export import CorpusDocument
from rememberstack.core.corpus_export import CorpusPolicy
from rememberstack.core.corpus_export import DEFAULT_CORPUS_POLICY
from rememberstack.core.corpus_export import desired_export_revision
from rememberstack.core.corpus_export import json_bytes
from rememberstack.core.corpus_export import READER_PAGE
from rememberstack.core.storage_capture import capture_request_id
from rememberstack.core.storage_capture import manifest_payload_digest
from rememberstack.core.storage_capture import terminal_receipt_digest
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import DocumentUpload
from rememberstack.model import ObjectKey
from rememberstack.model.storage_capture import StorageCaptureManifest
from rememberstack.model.storage_capture import StorageCapturePage
from rememberstack.model.storage_capture import StorageMember
from rememberstack.profiles.managed_storage_capture import _digest
from rememberstack.profiles.managed_storage_capture import (
    ManagedStorageCaptureUnavailable,
)
from rememberstack.profiles.managed_storage_capture import replay_completed_capture
from rememberstack.profiles.managed_storage_capture import StorageCaptureCatalog
from rememberstack.profiles.storage_capture_profile import build_managed_storage_profile
from rememberstack.profiles.storage_capture_profile import ManagedFilesystemBinding
from rememberstack.profiles.storage_capture_profile import ManagedStorageCaptureProfile
from rememberstack.profiles.storage_capture_profile import ManagedStoreBindings
from rememberstack.profiles.storage_capture_profile import profile_bytes
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import ForgetCatalog
from rememberstack.spine.corpus_export import CorpusReaderCatalog
from rememberstack.spine.corpus_publication import CorpusPublicationCatalog
from rememberstack.spine.references import ReferenceCatalog
from rememberstack.spine.storage_capture_catalog import install_native_capture_catalog
from rememberstack.spine.storage_capture_guard import install_native_relation_guard
from rememberstack.spine.storage_capture_view import NativeStorageCaptureCatalog
from rememberstack.workers.corpus_publication import CorpusPublisher
from rememberstack.workers.lane_checkpoints import ObjectStoreLaneCheckpoints
from tests.adapters.test_minio_forget_acceptance import _bootstrap
from tests.adapters.test_minio_forget_acceptance import _Buckets
from tests.adapters.test_minio_forget_acceptance import _DEPLOYMENT_ID
from tests.adapters.test_minio_forget_acceptance import _Stack
from tests.adapters.test_minio_forget_acceptance import buckets as buckets
from tests.adapters.test_minio_forget_acceptance import truncate_data
from tests.adapters.test_minio_object_operations import minio_settings as minio_settings
from tests.corpus_export_support import authority
from tests.corpus_export_support import digest
from tests.corpus_export_support import files_only_document
from tests.spine.test_managed_metering_sql import _due
from tests.storage_capture_support import CaptureStore
from tests.storage_capture_support import DiskEvidence
from tests.storage_capture_support import FIXTURES
from tests.storage_capture_support import SyntheticProvider
from tests.workers.test_corpus_reader_export_pg import _seed
from tests.workers.test_corpus_reader_export_pg import _seed_files_only
from tests.workers.test_corpus_reader_export_pg import engine as engine

# The deployment the live tree bootstraps; the capture bindings name it.
_LIVE_DEPLOYMENT_ID = UUID(int=1)


@dataclass
class NativeRoles:
    engine: Engine
    collector: str

    def connect(self) -> psycopg.Connection:
        return psycopg.connect(
            self.engine.url.set(
                drivername="postgresql", username=self.collector
            ).render_as_string(hide_password=False),
            autocommit=True,
            options="-c transaction_timeout=10s -c statement_timeout=10s -c lock_timeout=250ms",
        )


@pytest.fixture(scope="module")
def native_roles(engine: Engine) -> Iterator[NativeRoles]:
    """Install actual restricted LOGIN helpers in the one shared test database."""
    suffix = uuid4().hex[:12]
    definer, collector = f"capture_definer_{suffix}", f"capture_collector_{suffix}"
    conninfo = engine.url.set(drivername="postgresql").render_as_string(
        hide_password=False
    )
    with psycopg.connect(conninfo, autocommit=True) as admin:
        admin.execute("DROP SCHEMA IF EXISTS rememberstack_capture_internal CASCADE")
        admin.execute(
            sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER INHERIT").format(
                sql.Identifier(definer)
            )
        )
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOINHERIT PASSWORD {}").format(
                sql.Identifier(collector), sql.Literal(engine.url.password)
            )
        )
        owner = admin.execute(
            "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid='public.deployments'::regclass"
        ).fetchone()
        assert owner is not None
        admin.execute(
            sql.SQL("GRANT {} TO {} WITH INHERIT TRUE, SET FALSE").format(
                sql.Identifier(owner[0]), sql.Identifier(definer)
            )
        )
        admin.execute(
            sql.SQL(
                "GRANT pg_read_all_settings TO {} WITH INHERIT TRUE, SET FALSE"
            ).format(sql.Identifier(definer))
        )
        assert admin.execute(
            "SELECT has_table_privilege(%s, 'public.forgets', 'SELECT'),"
            " has_table_privilege(%s, 'public.forgets', 'SELECT')",
            (definer, collector),
        ).fetchone() == (True, False)
        install_native_relation_guard(
            connection=admin, definer_role=definer, collector_role=collector
        )
        install_native_capture_catalog(
            connection=admin, definer_role=definer, collector_role=collector
        )
        admin.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(str(engine.url.database)), sql.Identifier(collector)
            )
        )
        # Repeated migration resets leave catalog churn for autovacuum. Finish
        # it before arming cuts: the real NOWAIT guard must refuse overlapping
        # maintenance, and a success-path fixture must not depend on its timing.
        admin.execute(
            "VACUUM (ANALYZE) pg_catalog.pg_class, pg_catalog.pg_namespace, "
            "pg_catalog.pg_proc, pg_catalog.pg_extension"
        )
    try:
        yield NativeRoles(engine, collector)
    finally:
        with psycopg.connect(conninfo, autocommit=True) as admin:
            admin.execute("DROP SCHEMA rememberstack_capture_internal CASCADE")
            for role in (collector, definer):
                admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


@dataclass
class LiveTree:
    roles: NativeRoles
    stores: dict[str, CaptureStore]
    documents: tuple[CorpusDocument, ...]
    profile: ManagedStorageCaptureProfile
    evidence: DiskEvidence

    def request(self):
        with self.roles.engine.connect() as connection:
            now = connection.execute(
                text("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint")
            ).scalar_one()
        return self.profile.request(cut_at_unix_us=str((now + 4) * 1_000_000))

    def capture(self):
        request = self.request()
        provider = SyntheticProvider(
            request=ProviderRequest(
                cell_id=self.profile.bindings.provider_cell_id,
                cut_at_unix_us=request.cut_at_unix_us,
                filesystem_ids=tuple(
                    sorted(store.filesystem for store in self.stores.values())
                ),
                organisation_id=self.profile.bindings.provider_organisation_id,
                protocol="fsit-capture-v1",
            ),
            stores=self.stores,
        )
        catalog = StorageCaptureCatalog(
            collector_connect=self.roles.connect,
            provider=provider,
            stores=self.stores,
            evidence_store=self.evidence,
            profile=self.profile,
            identity_key=SecretStr("fixture-only"),
        )
        return catalog, request, provider


def _capture_profile(
    *,
    deployment_id: UUID,
    engine: Engine,
    stores: dict[str, CaptureStore],
    split: bool = False,
) -> ManagedStorageCaptureProfile:
    native = ManagedStorageCaptureProfile.model_validate_json(
        json.dumps(
            json.loads((FIXTURES / "live_corpus_profile.json").read_bytes())["profile"]
        )
    ).native
    if split:
        native = native.model_copy(update={"terminal_member_version": "v2"})
    return build_managed_storage_profile(
        native=native,
        bindings=ManagedStoreBindings(
            deployment_id=deployment_id.hex,
            postgres_database_name=str(engine.url.database),
            provider_organisation_id="1" * 32,
            provider_cell_id="cell-1",
            filesystems=tuple(
                ManagedFilesystemBinding(
                    role=role, filesystem_id=stores[role].filesystem
                )
                for role in ("artifacts", "corpus", "raw")
            ),
        ),
        managed_runtime_source_digest="6" * 64,
        provider_profile_digest="a" * 64,
        provider_clock_profile_digest="b" * 64,
        include_retained_byte_breakdown=split,
    )


@pytest.fixture
def live_tree(
    native_roles: NativeRoles,
    minio_settings: MinIOSettings,
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> Iterator[LiveTree]:
    """Publish four real document folders sharing immutable originals/artifacts."""
    roles = native_roles
    stores: dict[str, CaptureStore] = {}
    for role in ("artifacts", "corpus", "raw"):
        filesystem = base64.b32encode(uuid4().bytes).decode().rstrip("=").lower()
        store = MinIOObjectStore(bucket=filesystem, settings=minio_settings)
        store.ensure_bucket()
        stores[role] = CaptureStore(store, filesystem)
    source, artifacts, raw = authority()
    assert (
        source.conversion_uri is not None
        and source.markdown_uri is not None
        and source.pageindex_uri is not None
    )
    conv_uri = source.conversion_uri
    inventory = json.loads(artifacts.objects[conv_uri])
    base = conv_uri.rsplit("/", 1)[0]
    for entry in [inventory["source_map"], *inventory["derived_assets"]]:
        old = entry["uri"]
        entry["uri"] = base + (
            "/media/" + entry["name"] if "name" in entry else "/source_map.json"
        )
        artifacts.objects[entry["uri"]] = artifacts.objects.pop(old)
    for number in range(getattr(request, "param", 0)):
        name = f"pages/page-{number:04d}.png"
        content = f"page {number}".encode()
        uri = base + "/media/" + name
        inventory["derived_assets"].append(
            {
                "name": name,
                "kind": "page_image",
                "media_type": "image/png",
                "uri": uri,
                "sha256": digest(content),
            }
        )
        artifacts.objects[uri] = content
    artifacts.objects[conv_uri] = json_bytes(inventory)
    source = replace(source, manifest_hash=digest(artifacts.objects[conv_uri]))
    for name in (
        "private/blocks.json",
        "private/meta.json",
        "legacy/stale-pageindex.json",
    ):
        artifacts.objects[name] = b"{}"
    # Only referenced objects: arbitrary nearby E0 fixture keys are not part of
    # this complete store. Unknown unrelated keys have their own refusal test.
    names = {
        source.markdown_uri,
        source.conversion_uri,
        source.pageindex_uri,
        inventory["source_map"]["uri"],
        *(entry["uri"] for entry in inventory["derived_assets"]),
        "private/blocks.json",
        "private/meta.json",
        "legacy/stale-pageindex.json",
    }
    for name in names:
        stores["artifacts"].store.write_bytes(
            key=ObjectKey(name), content=artifacts.objects[name], storage_class="cold"
        )
    stores["raw"].store.write_bytes(
        key=ObjectKey(source.raw_uri),
        content=raw.objects[source.raw_uri],
        storage_class="cold",
    )
    engine = roles.engine
    truncate_data(engine)
    DeploymentBootstrapper(engine=engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_LIVE_DEPLOYMENT_ID,
            slug="live-capture",
            name="Live capture",
            default_language="en",
            raw_bucket="s3://" + stores["raw"].filesystem,
            artifacts_bucket="s3://" + stores["artifacts"].filesystem,
            corpusfs_bucket="s3://" + stores["corpus"].filesystem,
        )
    )
    for number in range(4):
        _seed(
            engine,
            replace(
                source,
                doc_id=UUID(int=number),
                version_id=UUID(int=2000 + number),
                representation_id=UUID(int=3000 + number),
                structure_generation_id=UUID(int=4000 + number),
                title=("Published", "Updating", "Hidden", "Stale")[number],
                placement_path=None if number == 0 else "Finance/Reports",
            ),
        )
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE content_objects SET byte_size=:bytes"),
            {"bytes": len(raw.objects[source.raw_uri])},
        )
        # This historical operations row must never become a corpus locator.
        connection.execute(
            text("""INSERT INTO projection_snapshots
            (snapshot_id, plane, version, gcs_uri, status, is_latest)
            VALUES (:snapshot, 'P3_corpusfs', 'retired',
                    'snapshots/P3/retired', 'published', true)"""),
            {"snapshot": uuid4()},
        )
    readers = CorpusReaderCatalog(engine=engine)
    publisher = CorpusPublisher(
        deployment_id=_LIVE_DEPLOYMENT_ID,
        catalog=CorpusPublicationCatalog(engine=engine),
        readers=readers,
        raw_store=stores["raw"].store,
        artifact_store=stores["artifacts"].store,
        corpus_store=stores["corpus"].store,
    )
    with readers.documents() as rows:
        documents = tuple(rows)
    for document in documents:
        assert publisher.publish_corpus(doc_id=document.doc_id)
    with readers.documents() as rows:
        documents = tuple(rows)
    profile = _capture_profile(
        deployment_id=_LIVE_DEPLOYMENT_ID, engine=engine, stores=stores
    )
    try:
        yield LiveTree(
            roles, stores, documents, profile, DiskEvidence(tmp_path / "evidence")
        )
    finally:
        for store in stores.values():
            store.store.purge_objects(
                keys=tuple(store.store.iter_keys(prefix="")), prefixes=()
            )
            client = cast(Any, store.store._client)
            client.delete_bucket(Bucket=store.filesystem)
            client.close()


def _put(state: LiveTree, name: str) -> None:
    state.stores["corpus"].store.replace_stream(
        key=ObjectKey(name), chunks=(b"retained copy",), storage_class="hot"
    )


def test_capture_during_and_after_real_forget(
    native_roles: NativeRoles, buckets: _Buckets, tmp_path: Path
) -> None:
    engine = native_roles.engine
    _bootstrap(engine, buckets)
    stack = _Stack(
        engine=engine, buckets=buckets, folder=tmp_path, catalog_engine=engine
    )
    target = stack.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="target.md",
            mime="text/markdown",
            content=b"# Target\n\nDana Novak works for Acme.\n",
        ),
    )
    shared_bytes = b"# Shared\n\nThe billing migration finishes in March.\n"
    shared = stack.ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="intranet",
        source_ref="shared/forgotten",
        upload=DocumentUpload(
            filename="shared.md", mime="text/markdown", content=shared_bytes
        ),
        versioning_mode="snapshot",
        source_modified_at=None,
        source_version_ref=None,
        sync_cycle_id=None,
    )
    control = stack.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="control.md", mime="text/markdown", content=shared_bytes
        ),
    )
    assert (
        shared.doc_id != control.doc_id and shared.content_hash == control.content_hash
    )
    ReferenceCatalog(engine=engine, artifact_store=stack.artifacts).set_references(
        doc_id=target.doc_id,
        version_id=target.version_id,
        body=b'{"kind":"cites","target":{"source_kind":"upload","source_ref":"policy"}}\n',
    )
    stack.process()
    stack.readiness.ready.update((target.version_id, control.version_id))
    _due(engine=engine)
    stack.meter.drain_once()
    target_receipt = next(
        receipt
        for receipt in stack.receipts.outcomes
        if receipt.document_version_id == str(target.version_id)
    )
    assert target_receipt.outcome == "succeeded"

    checkpoint_prefix = f"{target.doc_id}/{target.content_hash}/conversion-checkpoints/"
    ObjectStoreLaneCheckpoints(
        object_store=stack.artifacts, prefix=checkpoint_prefix
    ).save(lane="test-lane", fingerprint="target conversion", payload=b"{}")
    stores = {
        "artifacts": CaptureStore(stack.artifacts, buckets.names["art"]),
        "corpus": CaptureStore(stack.corpus, buckets.names["corpus"]),
        "raw": CaptureStore(stack.raw, buckets.names["raw"]),
    }
    state = LiveTree(
        native_roles,
        stores,
        (),
        _capture_profile(deployment_id=_DEPLOYMENT_ID, engine=engine, stores=stores),
        DiskEvidence(tmp_path / "evidence"),
    )
    target_corpus = stack.corpus_folder(target.doc_id)
    shared_corpus = stack.corpus_folder(shared.doc_id)
    assert target_corpus and shared_corpus and stack.corpus_folder(control.doc_id)
    raw_keys = tuple(stores["raw"].iter_capture_key_candidates())
    target_raw = next(key for key in raw_keys if key.startswith(f"{target.doc_id}/"))
    control_raw = next(key for key in raw_keys if key.startswith(f"{shared.doc_id}/"))
    artifact_keys = tuple(stores["artifacts"].iter_capture_key_candidates())
    forgotten_keys = {
        ("raw", target_raw),
        *(("corpus", key) for key in (*target_corpus, *shared_corpus)),
        *(
            ("artifacts", key)
            for key in artifact_keys
            if key.startswith((f"{target.doc_id}/", f"{shared.doc_id}/"))
        ),
    }
    control_keys = {
        ("raw", control_raw),
        *(
            ("artifacts", key)
            for key in artifact_keys
            if key.startswith(f"{control.doc_id}/")
        ),
    }
    target_artifacts = [
        key for key in artifact_keys if key.startswith(f"{target.doc_id}/")
    ]
    assert any("/structure/" in key for key in target_artifacts)
    assert any("/references/" in key for key in target_artifacts)
    assert any(key.startswith(checkpoint_prefix) for _, key in forgotten_keys)
    control_blocks = next(
        key for _, key in control_keys if key.endswith("/blocks.json")
    )

    forget_ids = (stack.forget(target.doc_id), stack.forget(shared.doc_id))
    forgets = ForgetCatalog(engine=engine)
    # Commit the real sweeps' PostgreSQL steps while all objects are still stored.
    for forget_id in forget_ids:
        forget = forgets.record(forget_id=forget_id)
        assert forgets.sweep_postgres(forget=forget).removed
    for completed in (False, True):
        if completed:
            for forget_id in forget_ids:
                stack.settle(forget_id)
        catalog, request, provider = state.capture()
        result = catalog.capture_once(request=request)
        members = [
            member
            for body in result.iter_page_bytes()
            for member in StorageCapturePage.model_validate_json(body).members
        ]
        refs = {
            member.resource_identity for member in members if member.kind == "reference"
        }
        assert {provider.keys[key] for key in control_keys} <= refs
        retired_id = catalog._native_opaque(
            native_class="content_objects.raw_uri", native_id=target.content_hash
        )
        assert all(member.opaque_id != retired_id for member in members)
        terminal = next(
            member
            for member in members
            if member.kind == "processing_outcome"
            and member.measurement_id == target_receipt.measurement_id.hex
        )
        assert terminal.outcome == "succeeded"
        assert terminal.opaque_id == target_receipt.measurement_id.hex
        assert terminal.receipt_digest == terminal_receipt_digest(
            outcome=target_receipt
        )

        remaining = forgotten_keys.intersection(provider.keys)
        assert remaining == (set() if completed else forgotten_keys)
        remaining_paths = {provider.keys[key] for key in remaining}
        assert refs.isdisjoint(remaining_paths)
        observations = {
            member.resource_evidence_digest: member.purpose
            for member in members
            if member.kind == "resource_observation"
        }
        key_by_path = {path: key for key, path in provider.keys.items()}
        expected = {"canonical_object": 0, "p3_origin": 0}
        for page in provider.pages:
            for item in page.items:
                role, key = key_by_path[item.path_id]
                if (role, key) in remaining:
                    evidence = _digest(
                        domain="rememberstack.storage_provider_item.v1", record=item
                    )
                    assert observations[evidence] == (
                        "paid_checkpoint"
                        if key.startswith(checkpoint_prefix)
                        else "staging"
                    )
                else:
                    component = "p3_origin" if role == "corpus" else "canonical_object"
                    expected[component] += int(item.logical_bytes)
        totals = {
            record.component: int(record.measured_bytes)
            for record in result.manifest.component_records
        }
        assert all(expected.values())
        assert {component: totals[component] for component in expected} == expected

    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT purged_at, raw_uri FROM content_objects WHERE content_hash=:hash"
            ),
            {"hash": target.content_hash},
        ).one()
        assert row.purged_at is not None
        assert row.raw_uri == f"forgotten/{target.content_hash}"
        assert connection.execute(
            text(
                "SELECT purged_at, raw_uri FROM content_objects WHERE content_hash=:hash"
            ),
            {"hash": shared.content_hash},
        ).one() == (None, control_raw)
    assert stack.original(control.doc_id) == shared_bytes

    for role, name in (("raw", control_raw), ("artifacts", control_blocks)):
        store = stores[role].store
        key = ObjectKey(name)
        body = store.read_bytes(key=key)
        storage_class = store.storage_class_of(key=key)
        assert storage_class in {"cold", "hot"}
        store.purge_objects(keys=(key,), prefixes=())
        catalog, request, _ = state.capture()
        with pytest.raises(
            ManagedStorageCaptureUnavailable,
            match="^capture_native_reference_unmatched$",
        ):
            catalog.capture_once(request=request)
        store.write_bytes(key=key, content=body, storage_class=storage_class)

    for role in ("artifacts", "raw"):
        store = stores[role].store
        key = ObjectKey("unclassified.bin")
        store.write_bytes(key=key, content=b"unknown", storage_class="cold")
        catalog, request, _ = state.capture()
        with pytest.raises(
            ManagedStorageCaptureUnavailable, match="^capture_writer_class_unknown$"
        ):
            catalog.capture_once(request=request)
        store.purge_objects(keys=(key,), prefixes=())

    # Model data upgraded from the earlier forget. A surviving lineage still
    # uses these bytes even though their original was retired and erased.
    with engine.begin() as connection:
        connection.execute(
            text("""UPDATE content_objects SET purged_at=now(),
                raw_uri='forgotten/' || content_hash, byte_size=NULL,
                mime='application/x-forgotten' WHERE content_hash=:hash"""),
            {"hash": control.content_hash},
        )
    stack.raw.purge_objects(keys=(ObjectKey(control_raw),), prefixes=())
    catalog, request, _ = state.capture()
    with pytest.raises(
        ManagedStorageCaptureUnavailable, match="^capture_native_reference_unmatched$"
    ):
        catalog.capture_once(request=request)


@pytest.mark.parametrize("split", [False, True])
def test_live_tree_classes_and_separate_original_quantities(
    live_tree: LiveTree, split: bool
) -> None:
    state = live_tree
    published, updating, hidden, stale = state.documents
    if split:
        state = replace(
            state,
            profile=_capture_profile(
                deployment_id=_LIVE_DEPLOYMENT_ID,
                engine=state.roles.engine,
                stores=state.stores,
                split=True,
            ),
        )
    with state.roles.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE documents SET corpus_published_revision=NULL WHERE doc_id=:id"
            ),
            {"id": updating.doc_id},
        )
        # A soft-deleted row has no served reading or recorded folder. Its
        # original and representation references still exist.
        connection.execute(
            text(
                "UPDATE documents SET deleted_at=now(), current_version_id=NULL, corpus_paths=NULL WHERE doc_id=:id"
            ),
            {"id": hidden.doc_id},
        )
        # A non-null old marker must fail even if invalidation was omitted.
        connection.execute(
            text(
                "UPDATE document_metadata SET title='Changed inputs' WHERE version_id=:id"
            ),
            {"id": stale.version_id},
        )
    orphan = "pdf/unrecorded--" + corpus_suffix(uuid4()) + "/original.pdf"
    _put(state, orphan)
    extra = published.path + "/unrecognized.bin"
    _put(state, extra)
    _put(state, "pdf/~/ab/~/abc/_index.md")
    catalog, request, provider = state.capture()
    result = catalog.capture_once(request=request)
    assert provider.completed
    members = [
        member
        for body in result.iter_page_bytes()
        for member in json.loads(body)["members"]
    ]
    typed = [TypeAdapter(StorageMember).validate_python(member) for member in members]
    observations = {
        member.resource_evidence_digest: member.purpose
        for member in typed
        if member.kind == "resource_observation"
    }
    expected_p3 = 0
    for page in provider.pages:
        for item in page.items:
            role, name = next(
                key for key, path in provider.keys.items() if path == item.path_id
            )
            purpose = observations[
                _digest(domain="rememberstack.storage_provider_item.v1", record=item)
            ]
            if role == "corpus":
                excluded = (
                    name == orphan
                    or name == extra
                    or any(
                        name.startswith(document.path + "/")
                        for document in (updating, hidden, stale)
                    )
                )
                assert purpose == ("staging" if excluded else "projection_origin"), name
                if not excluded:
                    expected_p3 += int(item.logical_bytes)
                assert (
                    state.stores[role].store.storage_class_of(key=ObjectKey(name))
                    == "hot"
                )
            else:
                assert purpose == (
                    "canonical_raw" if role == "raw" else "referenced_artifact"
                )
    totals = {
        record.component: int(record.measured_bytes)
        for record in result.manifest.component_records
    }
    assert totals["p3_origin"] == expected_p3
    expected_canonical = sum(
        int(item.logical_bytes)
        for page in provider.pages
        for item in page.items
        if item.filesystem_id != state.stores["corpus"].filesystem
    )
    assert totals["canonical_object"] == expected_canonical
    raw = [
        member
        for member in typed
        if member.kind == "reference" and member.purpose == "canonical_raw"
    ]
    assert len(raw) == 1  # four lineages share one actual canonical original
    original_path = provider.keys[("corpus", published.path + "/original.pdf")]
    copies = [
        member
        for member in typed
        if member.kind == "reference" and member.resource_identity == original_path
    ]
    assert len(copies) == 1 and copies[0].component == "p3_origin"
    assert (
        copies[0].purpose == "projection_origin"
        and copies[0].logical_bytes == raw[0].logical_bytes
    )
    if split:
        breakdown = result.manifest.retained_byte_breakdown
        assert breakdown is not None
        assert breakdown.canonical_raw_bytes == raw[0].logical_bytes
        assert breakdown.corpus_original_copy_bytes == copies[0].logical_bytes
        assert totals["p3_origin"] > int(breakdown.corpus_original_copy_bytes)
        assert result.manifest.contract == "rememberstack.storage_capture.v3"
        assert all(
            StorageCapturePage.model_validate_json(body).contract
            == "rememberstack.storage_capture_page.v2"
            for body in result.iter_page_bytes()
        )
        body = profile_bytes(record=result.manifest)
        assert (
            replay_completed_capture(
                evidence_store=state.evidence,
                request=request,
                profile=state.profile,
                body=body,
            ).manifest
            == result.manifest
        )
        with pytest.raises(
            ManagedStorageCaptureUnavailable,
            match="capture_completed_identity_conflict",
        ):
            replay_completed_capture(
                evidence_store=state.evidence,
                request=request,
                profile=live_tree.profile,
                body=body,
            )
        substitute = StorageCaptureManifest.model_validate_json(
            json.dumps(
                {
                    **result.manifest.model_dump(
                        mode="json", exclude={"retained_byte_breakdown"}
                    ),
                    "contract": "rememberstack.storage_capture.v2",
                }
            )
        )
        substitute = substitute.model_copy(
            update={"manifest_digest": manifest_payload_digest(manifest=substitute)}
        )
        with pytest.raises(
            ManagedStorageCaptureUnavailable,
            match="capture_completed_identity_conflict",
        ):
            replay_completed_capture(
                evidence_store=state.evidence,
                request=request,
                profile=state.profile,
                body=profile_bytes(record=substitute),
            )
    else:
        assert result.manifest.retained_byte_breakdown is None
    assert copies[0].opaque_id == catalog._native_opaque(
        native_class="documents.corpus_original",
        native_id=f"{published.doc_id}:{published.corpus_published_revision}:original.pdf",
    )
    for name, native_class in (
        ("document.md", "documents.corpus_derivative"),
        (READER_PAGE, "documents.corpus_derivative"),
        ("_index.md", "corpus.navigation"),
    ):
        path = provider.keys[("corpus", published.path + "/" + name)]
        reference = next(
            member
            for member in typed
            if member.kind == "reference" and member.resource_identity == path
        )
        assert reference.opaque_id == catalog._native_opaque(
            native_class=native_class,
            native_id=f"{published.doc_id}:{published.corpus_published_revision}:{name}",
        )


@pytest.mark.parametrize(
    "live_tree", [DEFAULT_CORPUS_POLICY.member_limit], indirect=True
)
def test_published_document_subindexes_are_navigation(live_tree: LiveTree) -> None:
    state = live_tree
    document = state.documents[0]
    catalog, request, provider = state.capture()
    result = catalog.capture_once(request=request)
    members = [
        TypeAdapter(StorageMember).validate_python(member)
        for body in result.iter_page_bytes()
        for member in json.loads(body)["members"]
    ]
    references = {
        member.resource_identity: member
        for member in members
        if member.kind == "reference" and member.store_binding_id == "corpus"
    }
    observations = {
        member.resource_evidence_digest: member.purpose
        for member in members
        if member.kind == "resource_observation"
    }
    paths = {
        name: path
        for (role, name), path in provider.keys.items()
        if role == "corpus" and name.startswith(document.path + "/")
    }
    assert len(paths) > DEFAULT_CORPUS_POLICY.member_limit
    indexes = {
        name.removeprefix(document.path + "/"): path
        for name, path in paths.items()
        if name.endswith("/_index.md")
    }
    assert "_index.md" in indexes and len(indexes) > 1
    assert any(name.startswith("~/") for name in indexes)
    for name, path in indexes.items():
        reference = references[path]
        assert reference.opaque_id == catalog._native_opaque(
            native_class="corpus.navigation",
            native_id=f"{document.doc_id}:{document.corpus_published_revision}:{name}",
        )
        assert reference.purpose == "projection_origin"
        assert reference.component == "p3_origin"
    for page in provider.pages:
        for item in page.items:
            if item.path_id in paths.values():
                assert (
                    observations[
                        _digest(
                            domain="rememberstack.storage_provider_item.v1", record=item
                        )
                    ]
                    == "projection_origin"
                )


@pytest.mark.parametrize(
    "key",
    [
        "unknown",
        "llms.txt.bak",
        "_paths/doc.json",
        "pdf/not-a-document/document.md",
        "snapshots/P3/latest/MANIFEST.json",
    ],
)
def test_unknown_corpus_keys_fail_closed(live_tree: LiveTree, key: str) -> None:
    _put(live_tree, key)
    catalog, request, _ = live_tree.capture()
    with pytest.raises(
        ManagedStorageCaptureUnavailable, match="capture_writer_class_unknown"
    ):
        catalog.capture_once(request=request)
    assert (
        live_tree.evidence.read_manifest(capture_id=capture_request_id(request=request))
        is None
    )


def test_missing_published_copy_never_completes(live_tree: LiveTree) -> None:
    state = live_tree
    state.stores["corpus"].store.delete(
        key=ObjectKey(state.documents[0].path + "/original.pdf")
    )
    catalog, request, _ = state.capture()
    with pytest.raises(
        ManagedStorageCaptureUnavailable, match="capture_native_reference_unmatched"
    ):
        catalog.capture_once(request=request)
    assert (
        state.evidence.read_manifest(capture_id=capture_request_id(request=request))
        is None
    )


@pytest.mark.parametrize("case", ["unrecorded", "cleanup_incomplete", "old_policy"])
def test_marker_and_recorded_folder_must_both_match(
    live_tree: LiveTree, case: str
) -> None:
    state = live_tree
    document = state.documents[0]
    with state.roles.engine.begin() as connection:
        if case == "old_policy":
            connection.execute(
                text(
                    "UPDATE documents SET corpus_published_revision=:revision WHERE doc_id=:id"
                ),
                {
                    "id": document.doc_id,
                    "revision": desired_export_revision(
                        document, policy=CorpusPolicy(builder_version="retired-policy")
                    ),
                },
            )
        else:
            paths = (
                None
                if case == "unrecorded"
                else [document.path, "pdf/old--" + corpus_suffix(document.doc_id)]
            )
            connection.execute(
                text("UPDATE documents SET corpus_paths=:paths WHERE doc_id=:id"),
                {"id": document.doc_id, "paths": paths},
            )
    catalog, request, provider = state.capture()
    result = catalog.capture_once(request=request)
    observations = {
        member["resource_evidence_digest"]: member["purpose"]
        for body in result.iter_page_bytes()
        for member in json.loads(body)["members"]
        if member["kind"] == "resource_observation"
    }
    paths = {
        path
        for (role, key), path in provider.keys.items()
        if role == "corpus" and key.startswith(document.path + "/")
    }
    assert paths
    for page in provider.pages:
        for item in page.items:
            if item.path_id in paths:
                assert (
                    observations[
                        _digest(
                            domain="rememberstack.storage_provider_item.v1", record=item
                        )
                    ]
                    == "staging"
                )


def test_capture_helpers_refuse_any_other_schema_head(live_tree: LiveTree) -> None:
    state = live_tree
    with state.roles.engine.begin() as connection:
        head = connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()
        connection.execute(text("UPDATE alembic_version SET version_num='p9_53_0074'"))
    try:
        with state.roles.connect() as collector:
            collector.execute("BEGIN")
            with pytest.raises(
                psycopg.errors.ObjectNotInPrerequisiteState, match="native_guard_schema"
            ):
                collector.execute(
                    "SELECT rememberstack_capture_internal.guard_relation_allocation(floor(extract(epoch FROM clock_timestamp())*1000000)::bigint+9000000)"
                )
            collector.execute("ROLLBACK")
            collector.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            with pytest.raises(
                psycopg.errors.ObjectNotInPrerequisiteState,
                match="native_catalog_scope",
            ):
                collector.execute(
                    "SELECT rememberstack_capture_internal.read_capture_catalog('bind','','',1)"
                )
            collector.execute("ROLLBACK")
    finally:
        with state.roles.engine.begin() as connection:
            connection.execute(
                text("UPDATE alembic_version SET version_num=:head"), {"head": head}
            )


def test_d163_collector_handoff(
    native_roles: NativeRoles, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old helpers refuse admission after the first real DDL commit.

    D182 cannot be downgraded, so the pre-D163 schema is a scratch database
    migrated up to it rather than the live database migrated down.
    """
    from alembic import command

    from rememberstack.spine import storage_capture_catalog
    from rememberstack.spine import storage_capture_guard
    from tests.spine.test_d163_eligibility_pg import migration_config
    from tests.spine.test_d163_eligibility_pg import scratch_database

    roles = native_roles
    live_dsn = roles.engine.url.set(drivername="postgresql").render_as_string(
        hide_password=False
    )
    with psycopg.connect(live_dsn, autocommit=True) as live:
        owner = live.execute("""
            SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE oid=to_regprocedure(
              'rememberstack_capture_internal.guard_relation_allocation(bigint)')
        """).fetchone()
    assert owner is not None
    with scratch_database("p9_55_0076") as scratch:
        dsn = scratch.url.set(drivername="postgresql").render_as_string(
            hide_password=False
        )
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(str(scratch.url.database)),
                    sql.Identifier(roles.collector),
                )
            )
            # D163 changes only the schema-head literals in these shipped helpers.
            with monkeypatch.context() as old:
                for module in (storage_capture_guard, storage_capture_catalog):
                    old.setattr(
                        module,
                        "_BODY",
                        module._BODY.replace("p9_86_0107", "p9_55_0076"),
                    )
                install_native_relation_guard(
                    connection=admin,
                    definer_role=owner[0],
                    collector_role=roles.collector,
                )
                install_native_capture_catalog(
                    connection=admin,
                    definer_role=owner[0],
                    collector_role=roles.collector,
                )
        command.upgrade(config=migration_config(scratch), revision="p9_56_0077")
        with NativeRoles(scratch, roles.collector).connect() as collector:
            with pytest.raises(
                psycopg.errors.ObjectNotInPrerequisiteState, match="native_guard_schema"
            ):
                collector.execute(
                    "SELECT rememberstack_capture_internal.guard_relation_allocation("
                    "floor(extract(epoch FROM clock_timestamp())*1000000)::bigint+9000000)"
                )
            collector.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            with pytest.raises(
                psycopg.errors.ObjectNotInPrerequisiteState,
                match="native_catalog_scope",
            ):
                collector.execute(
                    "SELECT rememberstack_capture_internal.read_capture_catalog('bind','','',1)"
                )
            collector.execute("ROLLBACK")


def test_corpus_catalog_keeps_original_view_across_pages(
    live_tree: LiveTree, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = live_tree
    # Small pages exercise real SQL keyset cursors, not just the first page.
    monkeypatch.setattr(
        "rememberstack.spine.storage_capture_view.CATALOG_PAGE_LIMIT", 1
    )
    with NativeStorageCaptureCatalog(
        connect=state.roles.connect, profile=state.profile.native
    ).open_view(request=state.request()) as native:
        rows = native.iter_corpus_documents()
        first = next(rows)
        with state.roles.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE documents SET corpus_published_revision=NULL, corpus_paths=NULL"
                )
            )
        captured = (first, *rows)
        assert tuple(row.doc_id for row in captured) == tuple(
            document.doc_id for document in state.documents
        )
        assert all(
            row.paths == (document.path,)
            and row.document
            and row.document.corpus_published_revision
            == document.corpus_published_revision
            for row, document in zip(captured, state.documents, strict=True)
        )
        assert all(
            seed.store_role != "corpus" for seed in native.iter_store_references()
        )


def test_files_only_and_promoted_capture_accounts_original_once_in_pg_minio(
    native_roles: NativeRoles, minio_settings: MinIOSettings, tmp_path: Path
) -> None:
    """D185+D177: live PG+MinIO capture for files_only, promotion at pinned path, and archive/republish."""
    roles = native_roles
    stores: dict[str, CaptureStore] = {}
    for role in ("artifacts", "corpus", "raw"):
        filesystem = base64.b32encode(uuid4().bytes).decode().rstrip("=").lower()
        store = MinIOObjectStore(bucket=filesystem, settings=minio_settings)
        store.ensure_bucket()
        stores[role] = CaptureStore(store, filesystem)
    engine = roles.engine
    truncate_data(engine)
    DeploymentBootstrapper(engine=engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_LIVE_DEPLOYMENT_ID,
            slug="files-only-capture",
            name="Files only capture",
            default_language="en",
            raw_bucket="s3://" + stores["raw"].filesystem,
            artifacts_bucket="s3://" + stores["artifacts"].filesystem,
            corpusfs_bucket="s3://" + stores["corpus"].filesystem,
        )
    )
    raw_bytes = b"files only original bytes for live capture\n"
    raw_hash = digest(raw_bytes)
    doc = files_only_document(
        doc_id=UUID(int=77),
        version_id=UUID(int=2077),
        content_hash=raw_hash,
        raw_uri="uploads/" + "c" * 32,
        byte_size=len(raw_bytes),
    )
    stores["raw"].store.write_bytes(
        key=ObjectKey(doc.raw_uri), content=raw_bytes, storage_class="cold"
    )
    _seed_files_only(engine, doc)
    readers = CorpusReaderCatalog(engine=engine)
    publisher = CorpusPublisher(
        deployment_id=_LIVE_DEPLOYMENT_ID,
        catalog=CorpusPublicationCatalog(engine=engine),
        readers=readers,
        raw_store=stores["raw"].store,
        artifact_store=stores["artifacts"].store,
        corpus_store=stores["corpus"].store,
    )
    profile = _capture_profile(
        deployment_id=_LIVE_DEPLOYMENT_ID, engine=engine, stores=stores, split=True
    )
    try:
        assert publisher.publish_corpus(doc_id=doc.doc_id)
        pinned = doc.path

        # Cut 1: published files_only -> original excluded once, metadata/nav counted in p3_origin.
        tree = LiveTree(roles, stores, (), profile, DiskEvidence(tmp_path / "ev1"))
        catalog, request, _ = tree.capture()
        cut1 = catalog.capture_once(request=request).manifest
        assert cut1.retained_byte_breakdown is not None
        assert int(cut1.retained_byte_breakdown.canonical_raw_bytes) == len(raw_bytes)
        assert int(cut1.retained_byte_breakdown.corpus_original_copy_bytes) == len(
            raw_bytes
        )
        totals1 = {r.component: int(r.measured_bytes) for r in cut1.component_records}
        assert totals1["canonical_object"] == len(raw_bytes)
        assert totals1["p3_origin"] > len(raw_bytes)

        # Promote same version at pinned path and republish.
        rep_id, gen_id = uuid4(), uuid4()
        markdown = b"# Promoted\n\nBody.\n"
        inventory = json_bytes(
            {
                "route": "text",
                "converter": {"name": "text", "version": "1"},
                "markdown_sha256": digest(markdown),
                "derived_assets": [],
                "coverage": {"policy": "full", "complete": True, "gaps": []},
                "derivation_ranges": [],
                "warnings": [],
            }
        )
        pageindex = b'{"generation":"active","sections":[]}\n'
        md_uri = f"{doc.doc_id}/{raw_hash}/{rep_id}/document.md"
        conv_uri = f"{doc.doc_id}/{raw_hash}/{rep_id}/conversion.json"
        pi_uri = f"{doc.doc_id}/{raw_hash}/{rep_id}/structure/{gen_id}/pageindex.json"
        blocks_uri = f"{doc.doc_id}/{raw_hash}/{rep_id}/blocks.json"
        meta_uri = f"{doc.doc_id}/{raw_hash}/{rep_id}/meta.json"
        legacy_pi = f"{doc.doc_id}/{raw_hash}/{rep_id}/pageindex.json"
        for uri, body in (
            (md_uri, markdown),
            (conv_uri, inventory),
            (pi_uri, pageindex),
            (blocks_uri, b"{}"),
            (meta_uri, b"{}"),
            (legacy_pi, b"{}"),
        ):
            stores["artifacts"].store.write_bytes(
                key=ObjectKey(uri), content=body, storage_class="cold"
            )
        with engine.begin() as connection:
            connection.execute(
                text("""INSERT INTO document_representations (representation_id, version_id,
                route, converter_name, converter_version, blockizer_version, markdown_uri, markdown_hash,
                conversion_uri, manifest_hash, blocks_uri, meta_uri, pageindex_uri, status)
                VALUES (:r, :v, 'text', 'test', 'test', 'test', :md, :mh, :conv, :ch,
                :blocks, :meta, :lpi, 'ready')"""),
                {
                    "r": rep_id,
                    "v": doc.version_id,
                    "md": md_uri,
                    "mh": digest(markdown),
                    "conv": conv_uri,
                    "ch": digest(inventory),
                    "blocks": blocks_uri,
                    "meta": meta_uri,
                    "lpi": legacy_pi,
                },
            )
            connection.execute(
                text("""INSERT INTO document_structure_generations (structure_generation_id,
                doc_id, version_id, representation_id, skeleton_version, skeleton_hash,
                skeleton_producer_family, roles_version, summary_version, placement_version,
                route_tag, candidate_skeleton_hash, stats_version, stats, pageindex_uri)
                VALUES (:g, :doc, :v, :r, 'test', 'test', 'N/A', 'test', 'test', 'test',
                'parser', 'test', 'test', '{}'::jsonb, :pi)"""),
                {
                    "g": gen_id,
                    "doc": doc.doc_id,
                    "v": doc.version_id,
                    "r": rep_id,
                    "pi": pi_uri,
                },
            )
            connection.execute(
                text("""INSERT INTO document_sections (section_id, doc_id, version_id,
                representation_id, structure_generation_id, node_path, block_start, block_end,
                role, char_start, char_end, ordinal, summary, placement_path, title)
                VALUES (:g, :doc, :v, :r, :g, '0', 0, 0, 'body', 0, 10, 0,
                'Promoted.', 'Finance/Reports', 'Promoted Title')"""),
                {"g": gen_id, "doc": doc.doc_id, "v": doc.version_id, "r": rep_id},
            )
            connection.execute(
                text(
                    "UPDATE document_representations SET current_structure_generation_id = :g "
                    "WHERE representation_id = :r"
                ),
                {"g": gen_id, "r": rep_id},
            )
            connection.execute(
                text(
                    "UPDATE document_versions SET current_representation_id = :r, processing = 'sources' "
                    "WHERE version_id = :v"
                ),
                {"r": rep_id, "v": doc.version_id},
            )
        assert publisher.publish_corpus(doc_id=doc.doc_id)

        # Cut 2: promoted at pinned path -> original STILL excluded once; derivatives & artifacts included.
        tree2 = LiveTree(roles, stores, (), profile, DiskEvidence(tmp_path / "ev2"))
        catalog2, request2, _ = tree2.capture()
        cut2 = catalog2.capture_once(request=request2).manifest
        assert cut2.retained_byte_breakdown is not None
        assert int(cut2.retained_byte_breakdown.canonical_raw_bytes) == len(raw_bytes)
        assert int(cut2.retained_byte_breakdown.corpus_original_copy_bytes) == len(
            raw_bytes
        )
        totals2 = {r.component: int(r.measured_bytes) for r in cut2.component_records}
        assert totals2["canonical_object"] > len(raw_bytes)
        assert totals2["p3_origin"] > totals1["p3_origin"]

        # Cut 3: archive across boundary -> corpus folder removed/staging, raw still counted once.
        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE documents SET archived_at = now(), archived_by = 'caller' "
                    "WHERE doc_id = :id"
                ),
                {"id": doc.doc_id},
            )
        assert publisher.publish_corpus(doc_id=doc.doc_id)
        assert list(stores["corpus"].store.iter_keys(prefix=pinned)) == []
        tree3 = LiveTree(roles, stores, (), profile, DiskEvidence(tmp_path / "ev3"))
        catalog3, request3, _ = tree3.capture()
        cut3 = catalog3.capture_once(request=request3).manifest
        assert cut3.retained_byte_breakdown is not None
        assert int(cut3.retained_byte_breakdown.canonical_raw_bytes) == len(raw_bytes)
        assert int(cut3.retained_byte_breakdown.corpus_original_copy_bytes) == 0

        # Cut 4: unarchive & republish at exact same pinned path -> original excluded once again.
        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE documents SET archived_at = NULL, archived_by = NULL "
                    "WHERE doc_id = :id"
                ),
                {"id": doc.doc_id},
            )
        assert publisher.publish_corpus(doc_id=doc.doc_id)
        tree4 = LiveTree(roles, stores, (), profile, DiskEvidence(tmp_path / "ev4"))
        catalog4, request4, _ = tree4.capture()
        cut4 = catalog4.capture_once(request=request4).manifest
        assert cut4.retained_byte_breakdown is not None
        assert int(cut4.retained_byte_breakdown.canonical_raw_bytes) == len(raw_bytes)
        assert int(cut4.retained_byte_breakdown.corpus_original_copy_bytes) == len(
            raw_bytes
        )
    finally:
        for store in stores.values():
            store.store.purge_objects(
                keys=tuple(store.store.iter_keys(prefix="")), prefixes=()
            )
            client = cast(Any, store.store._client)
            client.delete_bucket(Bucket=store.filesystem)
            client.close()
