"""WP-0.4c contract tests for immutable S3 object storage."""

from collections.abc import Callable
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from io import BytesIO
from threading import Thread
from typing import Any
from unittest.mock import MagicMock
from unittest.mock import Mock

from botocore.awsrequest import AWSResponse
from botocore.endpoint import Endpoint
from botocore.exceptions import ClientError
from botocore.exceptions import ConnectionClosedError
from botocore.exceptions import ConnectTimeoutError
from botocore.exceptions import EndpointConnectionError
from botocore.exceptions import IncompleteReadError
from botocore.exceptions import NoCredentialsError
from botocore.exceptions import ProxyConnectionError
from botocore.exceptions import ReadTimeoutError
from botocore.exceptions import ResponseStreamingError
from botocore.exceptions import SSLError
from pydantic import SecretStr
import pytest
from urllib3.exceptions import ProxyError
from urllib3.exceptions import SSLError as Urllib3SSLError
from urllib3.response import HTTPResponse

from rememberstack.adapters.selfhost import minio
from rememberstack.adapters.selfhost import MinIOObjectStore
from rememberstack.adapters.selfhost.minio import _CreatedUpload
from rememberstack.adapters.selfhost.minio import _GetObjectOutput
from rememberstack.adapters.selfhost.minio import _HeadObjectOutput
from rememberstack.adapters.selfhost.minio import _ListObjectsOutput
from rememberstack.adapters.selfhost.minio import _ListUploadsOutput
from rememberstack.adapters.selfhost.minio import _ListVersionsOutput
from rememberstack.adapters.selfhost.minio import _MultipartUpload
from rememberstack.adapters.selfhost.minio import _PART_SIZE
from rememberstack.adapters.selfhost.minio import _Upload
from rememberstack.adapters.selfhost.minio import _UploadedPart
from rememberstack.adapters.selfhost.minio import MinIOSettings
from rememberstack.core.object_transfer import current_object_transfer
from rememberstack.core.object_transfer import object_transfer_scope
from rememberstack.model import ObjectAlreadyExistsError
from rememberstack.model import ObjectKey
from rememberstack.model import ObjectKeyEscapesRootError
from rememberstack.model import ObjectStoreUnavailableError


class _Body:
    """A close-observable response body for the read contract."""

    def __init__(self, *, content: bytes) -> None:
        """Retain content and an initially open state."""
        self._stream = BytesIO(content)
        self.closed = False

    def read(self, amt: int | None = None) -> bytes:
        """Read all remaining bytes, or at most ``amt``."""
        return self._stream.read(amt)

    def close(self) -> None:
        """Record connection release."""
        self.closed = True
        self._stream.close()


class _MemoryS3:
    """The exact S3 client seam exercised by the adapter tests."""

    def __init__(self) -> None:
        """Start with no provisioned buckets or objects."""
        self.buckets: set[str] = set()
        self.objects: dict[tuple[str, str], tuple[bytes, dict[str, str]]] = {}
        self.last_body: _Body | None = None
        self.upload_listing_error: ClientError | None = None
        self.versioning_error: ClientError | None = None

    def head_bucket(self, *, Bucket: str) -> object:
        """Raise the provider's ordinary absence code for a missing bucket."""
        if Bucket not in self.buckets:
            raise _client_error(code="NoSuchBucket", operation="HeadBucket")
        return {}

    def create_bucket(self, *, Bucket: str) -> object:
        """Create a bucket once."""
        self.buckets.add(Bucket)
        return {}

    def get_object(
        self, *, Bucket: str, Key: str, VersionId: str = ""
    ) -> _GetObjectOutput:
        """Return one streaming body."""
        try:
            payload = self.objects[(Bucket, Key)][0]
        except KeyError as error:
            raise _client_error(code="NoSuchKey", operation="GetObject") from error
        body = _Body(content=payload)
        self.last_body = body
        return {"Body": body}

    def put_object(
        self,
        *,
        Bucket: str,
        Key: str,
        Body: bytes,
        Metadata: dict[str, str],
        IfNoneMatch: str = "",
        ContentMD5: str = "",
    ) -> object:
        """Honor the S3 conditional-create header."""
        identity = (Bucket, Key)
        if IfNoneMatch == "*" and identity in self.objects:
            raise _client_error(
                code="PreconditionFailed", operation="PutObject", status=412
            )
        self.objects[identity] = (Body, Metadata)
        return {}

    def list_multipart_uploads(
        self, *, Bucket: str, Prefix: str, KeyMarker: str = "", UploadIdMarker: str = ""
    ) -> _ListUploadsOutput:
        if self.upload_listing_error is not None:
            raise self.upload_listing_error
        return {"IsTruncated": False}

    def create_multipart_upload(
        self, *, Bucket: str, Key: str, Metadata: dict[str, str]
    ) -> _CreatedUpload:
        raise NotImplementedError("multipart is exercised against real MinIO")

    def upload_part(
        self,
        *,
        Bucket: str,
        Key: str,
        UploadId: str,
        PartNumber: int,
        Body: bytes,
        ContentMD5: str,
    ) -> _UploadedPart:
        raise NotImplementedError("multipart is exercised against real MinIO")

    def complete_multipart_upload(
        self, *, Bucket: str, Key: str, UploadId: str, MultipartUpload: _MultipartUpload
    ) -> object:
        raise NotImplementedError("multipart is exercised against real MinIO")

    def abort_multipart_upload(self, *, Bucket: str, Key: str, UploadId: str) -> object:
        raise NotImplementedError("multipart is exercised against real MinIO")

    def head_object(self, *, Bucket: str, Key: str) -> _HeadObjectOutput:
        """Return metadata or the provider's ordinary absence code."""
        try:
            _, metadata = self.objects[(Bucket, Key)]
        except KeyError as error:
            raise _client_error(code="NoSuchKey", operation="HeadObject") from error
        return {"Metadata": metadata}

    def delete_object(self, *, Bucket: str, Key: str, VersionId: str = "") -> object:
        """Delete one object idempotently."""
        self.objects.pop((Bucket, Key), None)
        return {}

    def get_bucket_versioning(self, *, Bucket: str) -> dict[str, str]:
        if self.versioning_error is not None:
            raise self.versioning_error
        return {}

    def list_object_versions(
        self,
        *,
        Bucket: str,
        Prefix: str,
        KeyMarker: str = "",
        VersionIdMarker: str = "",
    ) -> _ListVersionsOutput:
        raise AssertionError("unversioned fixture must not enumerate history")

    def generate_presigned_url(
        self, ClientMethod: str, Params: dict[str, str], ExpiresIn: int
    ) -> str:
        """Sign nothing; name what would be signed."""
        return f"memory://{Params['Bucket']}/{Params['Key']}?{ClientMethod}&{ExpiresIn}"

    def list_objects_v2(
        self, *, Bucket: str, Prefix: str, ContinuationToken: str = ""
    ) -> _ListObjectsOutput:
        """Return one deterministic page; the test corpus never paginates."""
        assert ContinuationToken == ""
        return {
            "Contents": [
                {"Key": key}
                for bucket, key in sorted(self.objects)
                if bucket == Bucket and key.startswith(Prefix)
            ],
            "IsTruncated": False,
        }


def test_bucket_provision_and_immutable_round_trip() -> None:
    """The adapter provisions once, records routing, and refuses replacement."""
    client = _MemoryS3()
    store = MinIOObjectStore(bucket="raw", client=client)

    store.ensure_bucket()
    store.ensure_bucket()
    store.write_bytes(
        key=ObjectKey("documents/a.md"), content=b"first", storage_class="cold"
    )

    assert client.buckets == {"raw"}
    assert store.read_bytes(key=ObjectKey("documents/a.md")) == b"first"
    assert client.last_body is not None and client.last_body.closed
    assert store.storage_class_of(key=ObjectKey("documents/a.md")) == "cold"
    with pytest.raises(ObjectAlreadyExistsError):
        store.write_bytes(
            key=ObjectKey("documents/a.md"),
            content=b"replacement",
            storage_class="cold",
        )
    assert store.read_bytes(key=ObjectKey("documents/a.md")) == b"first"


def test_bytes_moved_are_counted_in_the_current_transfer_scope() -> None:
    """Reads and attempted writes add to the open scope; outside one, nothing is kept."""
    store = MinIOObjectStore(bucket="raw", client=_MemoryS3())
    store.ensure_bucket()
    store.write_bytes(key=ObjectKey("a.md"), content=b"12345", storage_class="hot")

    with object_transfer_scope() as transfer:
        assert store.read_bytes(key=ObjectKey("a.md")) == b"12345"
        store.write_bytes(key=ObjectKey("b.md"), content=b"123", storage_class="hot")
        with pytest.raises(ObjectAlreadyExistsError):
            store.write_bytes(
                key=ObjectKey("b.md"), content=b"1234", storage_class="hot"
            )

    assert (transfer.bytes_read, transfer.bytes_written) == (5, 7)
    assert current_object_transfer() is None


def test_missing_object_is_file_not_found() -> None:
    """Absence matches the local-FS adapter so checkpoint loads can miss cleanly."""
    store = MinIOObjectStore(bucket="raw", client=_MemoryS3())
    store.ensure_bucket()
    with pytest.raises(FileNotFoundError):
        store.read_bytes(key=ObjectKey("missing.bin"))


def test_purge_respects_prefix_boundaries_and_verifies() -> None:
    """A prefix purge removes descendants without touching sibling prefixes."""
    client = _MemoryS3()
    store = MinIOObjectStore(bucket="artifacts", client=client)
    store.ensure_bucket()
    for name in ("doc/a", "doc/nested/b", "document/sibling", "exact"):
        store.write_bytes(
            key=ObjectKey(name), content=name.encode(), storage_class="cold"
        )

    purged = store.purge_objects(
        keys=(ObjectKey("exact"),), prefixes=(ObjectKey("doc"),)
    )
    verified = store.verify_objects_purged(
        keys=(ObjectKey("exact"),), prefixes=(ObjectKey("doc"),)
    )
    assert purged == 3  # the exact key and both objects under the prefix
    assert verified.multipart_uploads == "checked"

    assert store.read_bytes(key=ObjectKey("document/sibling")) == b"document/sibling"
    store.write_bytes(
        key=ObjectKey("doc/reappeared"), content=b"unsafe", storage_class="cold"
    )
    with pytest.raises(RuntimeError, match="doc/reappeared"):
        store.verify_objects_purged(keys=(), prefixes=(ObjectKey("doc"),))


class _FolderS3(_MemoryS3):
    """A gateway (mountable, SeaweedFS) that keeps folders and lists empty ones.

    Writing an object creates its folders; deleting it leaves them behind. An
    empty folder is listed as a key ending in "/" and deleted by that key; a
    folder that still holds anything refuses deletion.
    """

    def __init__(self, *, sticky: bool = False) -> None:
        """Start empty; ``sticky`` folders silently survive deletion."""
        super().__init__()
        self.folders: set[tuple[str, str]] = set()
        self.sticky = sticky

    def put_object(self, *, Bucket: str, Key: str, **kwargs: Any) -> object:
        """Create the object and every folder above it."""
        parts = Key.split("/")[:-1]
        for depth in range(1, len(parts) + 1):
            self.folders.add((Bucket, "/".join(parts[:depth]) + "/"))
        return super().put_object(Bucket=Bucket, Key=Key, **kwargs)

    def delete_object(self, *, Bucket: str, Key: str, VersionId: str = "") -> object:
        """Delete a file, or an empty folder by its marker key."""
        if not Key.endswith("/"):
            return super().delete_object(Bucket=Bucket, Key=Key)
        if self._below(bucket=Bucket, folder=Key):
            raise _client_error(code="DirectoryNotEmpty", operation="DeleteObject")
        if not self.sticky:
            self.folders.discard((Bucket, Key))
        return {}

    def list_objects_v2(
        self, *, Bucket: str, Prefix: str, ContinuationToken: str = ""
    ) -> _ListObjectsOutput:
        """List files and empty folders, in key order."""
        listed = super().list_objects_v2(Bucket=Bucket, Prefix=Prefix)
        names = [item["Key"] for item in listed.get("Contents", ())]
        names += [
            folder
            for bucket, folder in self.folders
            if bucket == Bucket
            and folder.startswith(Prefix)
            and not self._below(bucket=Bucket, folder=folder)
        ]
        return {"Contents": [{"Key": name} for name in sorted(names)]}

    def _below(self, *, bucket: str, folder: str) -> bool:
        return any(
            name != folder and name.startswith(folder)
            for owner, name in (*self.objects, *self.folders)
            if owner == bucket
        )


def test_purge_removes_empty_folder_markers_deepest_first_without_counting() -> None:
    """A gateway's empty folders under a prefix go too; a later sweep is clean."""
    client = _FolderS3()
    store = MinIOObjectStore(bucket="corpus", client=client)
    store.ensure_bucket()
    for name in ("doc/a", "doc/nested/deep/b", "document/sibling"):
        store.write_bytes(key=ObjectKey(name), content=b"x", storage_class="hot")
    store.delete(key=ObjectKey("document/sibling"))  # leaves "document/" listed

    # A marker is not an object to readers; purge discovery still sees it.
    assert [key.root for key in store.iter_keys(prefix="")] == [
        "doc/a",
        "doc/nested/deep/b",
    ]
    assert "document/" in {key.root for key in store.iter_purge_keys()}
    # Files are counted; the folders they leave behind are deleted, uncounted.
    assert store.purge_objects(keys=(), prefixes=(ObjectKey("doc"),)) == 2
    assert {folder for _, folder in client.folders} == {"document/"}
    # A folder left only as a marker (an earlier sweep removed its files) is
    # purged without error and without counting as residue.
    client.folders.add(("corpus", "doc/again/"))
    with pytest.raises(RuntimeError, match="doc/again/"):
        store.verify_objects_purged(keys=(), prefixes=(ObjectKey("doc"),))
    assert store.purge_objects(keys=(), prefixes=(ObjectKey("doc"),)) == 0
    assert {folder for _, folder in client.folders} == {"document/"}
    store.verify_objects_purged(keys=(), prefixes=(ObjectKey("doc"),))


def test_a_folder_marker_that_survives_deletion_fails_the_purge() -> None:
    """A gateway that keeps the marker is visible, never mistaken for erasure."""
    client = _FolderS3(sticky=True)
    store = MinIOObjectStore(bucket="corpus", client=client)
    store.ensure_bucket()
    store.write_bytes(key=ObjectKey("doc/a"), content=b"x", storage_class="hot")

    with pytest.raises(RuntimeError, match="doc/"):
        store.purge_objects(keys=(), prefixes=(ObjectKey("doc"),))


class _VersionedS3(_MemoryS3):
    """A versioned bucket: a plain delete leaves the version behind a delete marker."""

    def __init__(self) -> None:
        """Start with no versions."""
        super().__init__()
        self.versions: list[tuple[str, str, bool]] = []

    def get_bucket_versioning(self, *, Bucket: str) -> dict[str, str]:
        return {"Status": "Enabled"}

    def put_object(self, *, Bucket: str, Key: str, **kwargs: Any) -> object:
        """Record each write as a version."""
        self.versions.append((Key, f"v{len(self.versions)}", False))
        return super().put_object(Bucket=Bucket, Key=Key, **kwargs)

    def delete_object(self, *, Bucket: str, Key: str, VersionId: str = "") -> object:
        """Delete one version, or hide the key behind a new delete marker."""
        if VersionId:
            self.versions = [v for v in self.versions if v[:2] != (Key, VersionId)]
            return {}
        self.versions.append((Key, f"m{len(self.versions)}", True))
        return super().delete_object(Bucket=Bucket, Key=Key)

    def list_object_versions(
        self,
        *,
        Bucket: str,
        Prefix: str,
        KeyMarker: str = "",
        VersionIdMarker: str = "",
    ) -> _ListVersionsOutput:
        listed = [v for v in self.versions if v[0].startswith(Prefix)]
        return {
            "Versions": [
                {"Key": key, "VersionId": vid}
                for key, vid, marker in listed
                if not marker
            ],
            "DeleteMarkers": [
                {"Key": key, "VersionId": vid} for key, vid, marker in listed if marker
            ],
            "IsTruncated": False,
        }


def test_versioned_folder_marker_purge_counts_nothing() -> None:
    """A marker's old version and a delete marker hold no bytes: the count is 0."""
    client = _VersionedS3()
    store = MinIOObjectStore(bucket="corpus", client=client)
    store.ensure_bucket()
    client.put_object(Bucket="corpus", Key="doc/", Body=b"", Metadata={})

    assert store.purge_objects(keys=(), prefixes=(ObjectKey("doc"),)) == 0
    assert client.versions == []
    store.verify_objects_purged(keys=(), prefixes=(ObjectKey("doc"),))


@pytest.mark.parametrize("value", ("/absolute", "safe/../escape"))
def test_keys_cannot_escape_the_logical_store_root(value: str) -> None:
    """The S3 store applies the same traversal boundary as the local-FS adapter."""
    store = MinIOObjectStore(bucket="raw", client=_MemoryS3())

    with pytest.raises(ObjectKeyEscapesRootError):
        store.write_bytes(key=ObjectKey(value), content=b"no", storage_class="cold")


def _client_error(
    *, code: str, operation: str, status: int | None = None
) -> ClientError:
    """Construct a real botocore error so exception handling stays production-like."""
    response: dict[str, object] = {"Error": {"Code": code, "Message": code}}
    if status is not None:
        response["ResponseMetadata"] = {"HTTPStatusCode": status}
    return ClientError(error_response=response, operation_name=operation)


@pytest.mark.parametrize(
    ("code", "status"),
    [("NotImplemented", 501), ("NotImplemented", None), ("501", None), ("", 501)],
)
def test_purge_without_upload_listing_reports_provider_managed_cleanup(
    code: str, status: int | None, caplog: pytest.LogCaptureFixture
) -> None:
    """Mountable's 501 must not break a forget or claim uploads were checked."""
    client = _MemoryS3()
    client.upload_listing_error = _client_error(
        code=code, status=status, operation="ListMultipartUploads"
    )
    # Mountable answers every unserved subresource, versioning included, with 501.
    client.versioning_error = _client_error(
        code=code, status=status, operation="GetBucketVersioning"
    )
    store = MinIOObjectStore(bucket="raw", client=client)
    for name in ("exact", "doc/a", "doc/nested/b", "doc-other/control"):
        store.write_bytes(key=ObjectKey(name), content=b"body", storage_class="cold")

    for expected in (3, 0):
        purged = store.purge_objects(
            keys=(ObjectKey("exact"),), prefixes=(ObjectKey("doc"),)
        )
        verified = store.verify_objects_purged(
            keys=(ObjectKey("exact"),), prefixes=(ObjectKey("doc"),)
        )
        assert purged == expected
        assert verified.multipart_uploads == "provider_managed"

    assert [key.root for key in store.iter_keys(prefix="")] == ["doc-other/control"]
    assert [key.root for key in store.iter_purge_keys()] == ["doc-other/control"]
    assert store.read_bytes(key=ObjectKey("doc-other/control")) == b"body"
    assert len(caplog.records) == 5
    assert all(
        "unfinished uploads were not checked; cleanup is provider-managed"
        in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.parametrize("name", ["exact", "doc/remaining"])
def test_unsupported_upload_listing_still_verifies_published_objects(name: str) -> None:
    client = _MemoryS3()
    client.upload_listing_error = _client_error(
        code="NotImplemented", status=501, operation="ListMultipartUploads"
    )
    store = MinIOObjectStore(bucket="raw", client=client)
    store.write_bytes(key=ObjectKey(name), content=b"remaining", storage_class="cold")

    with pytest.raises(RuntimeError, match=name):
        store.verify_objects_purged(
            keys=(ObjectKey("exact"),), prefixes=(ObjectKey("doc"),)
        )


@pytest.mark.parametrize("operation", ["purge_objects", "verify_objects_purged"])
@pytest.mark.parametrize(
    ("code", "status", "transient"),
    [
        ("AccessDenied", 403, False),
        ("NoSuchBucket", 404, False),
        ("InternalError", 500, True),
        ("SlowDown", 503, True),
    ],
)
def test_upload_listing_errors_other_than_not_implemented_propagate(
    operation: str, code: str, status: int, transient: bool
) -> None:
    client = _MemoryS3()
    error = _client_error(code=code, status=status, operation="ListMultipartUploads")
    client.upload_listing_error = error
    store = MinIOObjectStore(bucket="raw", client=client)

    if transient:
        with pytest.raises(ObjectStoreUnavailableError) as raised:
            getattr(store, operation)(keys=(ObjectKey("missing"),), prefixes=())
        assert raised.value.__cause__ is error
        assert raised.value.operation == "ListMultipartUploads"
        assert raised.value.cause_type == "ClientError"
        assert raised.value.provider_code == code
        assert raised.value.provider_status_code == status
    else:
        with pytest.raises(ClientError) as permanent:
            getattr(store, operation)(keys=(ObjectKey("missing"),), prefixes=())
        assert permanent.value is error


def test_purge_keeps_unsupported_abort_failure_visible() -> None:
    class UnsupportedAbort(_MemoryS3):
        def list_multipart_uploads(
            self,
            *,
            Bucket: str,
            Prefix: str,
            KeyMarker: str = "",
            UploadIdMarker: str = "",
        ) -> _ListUploadsOutput:
            return {"Uploads": [{"Key": "exact", "UploadId": "unfinished"}]}

        def abort_multipart_upload(
            self, *, Bucket: str, Key: str, UploadId: str
        ) -> object:
            raise _client_error(
                code="NotImplemented", status=501, operation="AbortMultipartUpload"
            )

    store = MinIOObjectStore(bucket="raw", client=UnsupportedAbort())
    with pytest.raises(ClientError, match="NotImplemented"):
        store.purge_objects(keys=(ObjectKey("exact"),), prefixes=())


def test_presigned_get_is_signed_locally_for_one_object() -> None:
    """D147: a real S3 client signs a GET URL for the key without any request."""
    from urllib.parse import parse_qs
    from urllib.parse import urlparse

    from pydantic import SecretStr

    from rememberstack.adapters.selfhost import MinIOSettings
    from rememberstack.ports import PresignedReadPort

    store = MinIOObjectStore(
        bucket="fs-raw",
        settings=MinIOSettings(
            endpoint_url="https://s3.example.invalid",
            access_key=SecretStr("AKIDEXAMPLE"),
            secret_key=SecretStr("secret"),
        ),
    )
    assert isinstance(store, PresignedReadPort)
    url = urlparse(store.presign_get(key=ObjectKey("doc/hash/original.pdf"), ttl_s=900))
    query = parse_qs(url.query)
    assert (url.netloc, url.path) == (
        "s3.example.invalid",
        "/fs-raw/doc/hash/original.pdf",
    )
    assert query["X-Amz-Expires"] == ["900"]
    assert query["X-Amz-Signature"]
    with pytest.raises(ValueError, match="positive"):
        store.presign_get(key=ObjectKey("doc/hash/original.pdf"), ttl_s=0)


def test_an_object_streams_in_bounded_chunks() -> None:
    """D147: registration reads a stored object without holding it whole."""
    from rememberstack.ports import StreamingReadPort

    client = _MemoryS3()
    store = MinIOObjectStore(bucket="raw", client=client)
    store.ensure_bucket()
    store.write_bytes(key=ObjectKey("a/b"), content=b"0123456789", storage_class="hot")
    assert isinstance(store, StreamingReadPort)
    from rememberstack.core.object_transfer import object_transfer_scope

    with object_transfer_scope() as transfer:
        assert list(store.iter_bytes(key=ObjectKey("a/b"), chunk_size=4)) == [
            b"0123",
            b"4567",
            b"89",
        ]
    assert transfer.bytes_read == 10
    assert list(store.iter_bytes(key=ObjectKey("a/b"), chunk_size=4)) == [
        b"0123",
        b"4567",
        b"89",
    ]
    assert client.last_body is not None and client.last_body.closed
    with pytest.raises(FileNotFoundError):
        list(store.iter_bytes(key=ObjectKey("a/missing"), chunk_size=4))


@pytest.mark.parametrize("tokens", [(None,), ("a", "a"), ("a", "b", "a")])
def test_listing_refuses_missing_or_repeated_continuations(
    tokens: tuple[str | None, ...],
) -> None:
    class BrokenPages(_MemoryS3):
        def __init__(self) -> None:
            super().__init__()
            self.tokens = iter(tokens)

        def list_objects_v2(
            self, *, Bucket: str, Prefix: str, ContinuationToken: str = ""
        ) -> _ListObjectsOutput:
            page: _ListObjectsOutput = {"IsTruncated": True}
            token = next(self.tokens)
            if token is not None:
                page["NextContinuationToken"] = token
            return page

    store = MinIOObjectStore(bucket="corpus", client=BrokenPages())
    with pytest.raises(RuntimeError, match="continuation token"):
        list(store.iter_keys(prefix=""))


def test_listing_follows_empty_truncated_pages() -> None:
    class EmptyFirstPage(_MemoryS3):
        def list_objects_v2(
            self, *, Bucket: str, Prefix: str, ContinuationToken: str = ""
        ) -> _ListObjectsOutput:
            if not ContinuationToken:
                return {"IsTruncated": True, "NextContinuationToken": "next"}
            assert ContinuationToken == "next"
            return {
                "IsTruncated": False,
                "Contents": [{"Key": "path/a"}, {"Key": "path-other/b"}],
            }

    store = MinIOObjectStore(bucket="corpus", client=EmptyFirstPage())
    assert [k.root for k in store.iter_keys(prefix="path")] == ["path/a"]


@pytest.mark.parametrize(
    "markers",
    [
        (None,),
        (("key", ""),),
        (("", "id"),),
        (("key", "id"), ("key", "id")),
        (("a", "1"), ("b", "2"), ("a", "1")),
    ],
)
def test_purge_refuses_broken_multipart_pagination(
    markers: tuple[tuple[str, str] | None, ...],
) -> None:
    class BrokenUploads(_MemoryS3):
        def __init__(self) -> None:
            super().__init__()
            self.markers = iter(markers)

        def list_multipart_uploads(
            self,
            *,
            Bucket: str,
            Prefix: str,
            KeyMarker: str = "",
            UploadIdMarker: str = "",
        ) -> _ListUploadsOutput:
            page: _ListUploadsOutput = {"IsTruncated": True}
            marker = next(self.markers)
            if marker is not None:
                page["NextKeyMarker"], page["NextUploadIdMarker"] = marker
            return page

    store = MinIOObjectStore(bucket="corpus", client=BrokenUploads())
    with pytest.raises(RuntimeError, match="multipart listing continuation token"):
        store.purge_objects(keys=(ObjectKey("missing"),), prefixes=())


def test_purge_follows_both_multipart_markers() -> None:
    """MinIO's single-disk listing does not paginate uploads; exercise S3 markers."""

    class PagedUploads(_MemoryS3):
        def __init__(self) -> None:
            super().__init__()
            self.aborted: list[tuple[str, str]] = []

        def list_multipart_uploads(
            self,
            *,
            Bucket: str,
            Prefix: str,
            KeyMarker: str = "",
            UploadIdMarker: str = "",
        ) -> _ListUploadsOutput:
            if not KeyMarker:
                return {
                    "IsTruncated": True,
                    "NextKeyMarker": "path/a",
                    "NextUploadIdMarker": "first",
                    "Uploads": [{"Key": "path/a", "UploadId": "first"}],
                }
            assert (KeyMarker, UploadIdMarker) == ("path/a", "first")
            return {
                "IsTruncated": False,
                "Uploads": [
                    {"Key": "path/a", "UploadId": "second"},
                    {"Key": "path-other/b", "UploadId": "keep"},
                ],
            }

        def abort_multipart_upload(
            self, *, Bucket: str, Key: str, UploadId: str
        ) -> object:
            self.aborted.append((Key, UploadId))
            return {}

    client = PagedUploads()
    store = MinIOObjectStore(bucket="corpus", client=client)
    store.purge_objects(keys=(), prefixes=(ObjectKey("path"),))
    assert client.aborted == [("path/a", "first"), ("path/a", "second")]


@pytest.mark.parametrize("code", ["404", "NoSuchKey", "NotFound", "AccessDenied"])
def test_exact_delete_accepts_only_absence_errors(code: str) -> None:
    class DeleteError(_MemoryS3):
        def delete_object(
            self, *, Bucket: str, Key: str, VersionId: str = ""
        ) -> object:
            raise _client_error(code=code, operation="DeleteObject")

    store = MinIOObjectStore(bucket="corpus", client=DeleteError())
    if code == "AccessDenied":
        with pytest.raises(ClientError, match="AccessDenied"):
            store.delete(key=ObjectKey("missing"))
    else:
        store.delete(key=ObjectKey("missing"))


def test_s3_requests_have_configured_bounds_and_no_automatic_retries() -> None:
    from rememberstack.adapters.selfhost.minio import _client

    client = _client(
        settings=MinIOSettings(
            endpoint_url="https://s3.example.invalid",
            access_key=SecretStr("key"),
            secret_key=SecretStr("secret"),
            connect_timeout_s=2,
            read_timeout_s=7,
        )
    )
    config = client.meta.config  # type: ignore[attr-defined]
    assert (config.connect_timeout, config.read_timeout) == (2, 7)
    assert config.retries["total_max_attempts"] == 1
    client.close()  # type: ignore[attr-defined]


def _wire_s3_store() -> MinIOObjectStore:
    """Use the production S3 client with a synthetic endpoint and credentials."""
    return MinIOObjectStore(
        bucket="test-bucket",
        settings=MinIOSettings(
            endpoint_url="https://s3.example.invalid",
            access_key=SecretStr("key"),
            secret_key=SecretStr("secret"),
        ),
    )


def _s3_reply(
    status: int, body: bytes = b"", *, headers: dict[str, str] | None = None
) -> AWSResponse:
    return AWSResponse(
        "https://s3.example.invalid/test-bucket/key",
        status_code=status,
        headers={"content-type": "application/xml", **(headers or {})},
        raw=HTTPResponse(body=BytesIO(body), preload_content=False),
    )


_INITIATED = b"<InitiateMultipartUploadResult><UploadId>fixture-upload</UploadId></InitiateMultipartUploadResult>"


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (301, "PermanentRedirect"),
        (307, "TemporaryRedirect"),
        (400, "AuthorizationHeaderMalformed"),
    ],
)
@pytest.mark.parametrize(
    ("operation", "methods", "predecessors", "cleanups", "guards"),
    [
        ("PutObject", ["PUT"], 0, 0, 1),
        ("conditional-put", ["PUT"], 0, 0, 0),
        ("UploadPart", ["POST", "PUT", "DELETE"], 1, 1, 2),
        ("CompleteMultipartUpload", ["POST", "PUT", "POST", "DELETE"], 2, 1, 3),
        ("DeleteObject", ["DELETE"], 0, 0, 0),
        ("GetObject", ["GET"], 0, 0, 0),
        ("HeadObject", ["HEAD"], 0, 0, 0),
        ("ListObjectsV2", ["GET"], 0, 0, 0),
    ],
)
def test_s3_request_sends_once_on_region_redirect(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    code: str,
    operation: str,
    methods: list[str],
    predecessors: int,
    cleanups: int,
    guards: int,
) -> None:
    monkeypatch.setattr(minio, "_PART_SIZE", 4)
    headers = {"x-amz-bucket-region": "us-west-2"}
    if status == 307:
        headers["location"] = "https://s3.us-west-2.example.invalid/test-bucket/key"
    redirect = _s3_reply(
        status,
        f"<Error><Code>{code}</Code><Region>us-west-2</Region></Error>".encode(),
        headers=headers,
    )
    multipart = [
        _s3_reply(200, _INITIATED),
        _s3_reply(200, headers={"etag": '"opaque-etag"'}),
    ]
    send = Mock(
        side_effect=[
            *multipart[:predecessors],
            redirect,
            *([_s3_reply(204)] if cleanups else []),
            _s3_reply(200),
        ]
    )
    monkeypatch.setattr(Endpoint, "_send", send)
    guard = Mock()
    store = _wire_s3_store()
    key = ObjectKey("key")

    with pytest.raises(ClientError) as raised:
        if operation == "conditional-put":
            store.write_bytes(key=key, content=b"data", storage_class="cold")
        elif operation in {"PutObject", "UploadPart", "CompleteMultipartUpload"}:
            store.replace_stream(
                key=key,
                chunks=(b"put" if operation == "PutObject" else b"part",),
                storage_class="hot",
                before_write=guard,
            )
        elif operation == "DeleteObject":
            store.delete(key=key)
        elif operation == "GetObject":
            store.read_bytes(key=key)
        elif operation == "HeadObject":
            store.sha256_of(key=key)
        else:
            assert operation == "ListObjectsV2"
            list(store.iter_keys(prefix="key"))

    requests = [call.args[0] for call in send.call_args_list]
    assert [request.method for request in requests] == methods
    assert guard.call_count == guards
    if operation == "conditional-put":
        assert requests[0].headers["If-None-Match"] == b"*"
    if cleanups:
        assert requests[-1].url.endswith("?uploadId=fixture-upload")
    error = raised.value
    assert error.operation_name == (
        "PutObject" if operation == "conditional-put" else operation
    )
    assert error.response["Error"]["Code"] == code
    assert error.response["ResponseMetadata"]["HTTPStatusCode"] == status


@pytest.mark.parametrize("context", [{}, {"s3_redirect": []}])
def test_missing_or_invalid_botocore_redirect_context_fails_closed(
    context: dict[str, object],
) -> None:
    with pytest.raises(RuntimeError, match="expected S3 redirect context"):
        minio._disable_region_redirect(context=context)


@pytest.mark.parametrize("code", ["OperationAborted", "ConditionalRequestConflict"])
def test_raw_conditional_put_conflict_is_retryable(
    monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    send = Mock(
        return_value=_s3_reply(409, f"<Error><Code>{code}</Code></Error>".encode())
    )
    monkeypatch.setattr(Endpoint, "_send", send)

    with pytest.raises(ObjectStoreUnavailableError) as raised:
        _wire_s3_store().write_bytes(
            key=ObjectKey("key"), content=b"data", storage_class="cold"
        )

    send.assert_called_once()
    assert raised.value.operation == "PutObject"
    assert raised.value.provider_code == code
    assert raised.value.provider_status_code == 409
    assert isinstance(raised.value.__cause__, ClientError)


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("InvalidPart", ClientError),
        ("EntityTooSmall", ClientError),
        ("NoSuchUpload", ClientError),
        ("BadDigest", ClientError),
        ("InvalidDigest", ClientError),
        ("XAmzContentChecksumMismatch", ClientError),
        ("XAmzContentSHA256Mismatch", ClientError),
        ("KMS.DisabledException", ClientError),
        ("KMS.InvalidKeyUsageException", ClientError),
        ("KMS.KMSInvalidStateException", ClientError),
        ("KMS.NotFoundException", ClientError),
        ("KMSAccessDeniedException", ClientError),
        ("KMSKeyDisabledException", ClientError),
        ("KMSKeyNotFoundException", ClientError),
        ("InvalidCiphertext", ClientError),
        ("InvalidEncryptionAlgorithmError", ClientError),
        ("XMinioEncryptionError", ClientError),
        ("InvalidHostHeader", ClientError),
        ("InvalidPayer", ClientError),
        ("InvalidBucketOwnerAWSAccountID", ClientError),
        ("IncompleteBody", ClientError),
        ("MetadataTooLarge", ClientError),
        ("UnexpectedContent", ClientError),
        ("RequestTimeTooSkewed", ClientError),
        ("TagPolicyException", ClientError),
        ("InternalError", ObjectStoreUnavailableError),
        ("OperationAborted", ObjectStoreUnavailableError),
    ],
)
def test_embedded_multipart_error_classified_by_code(
    monkeypatch: pytest.MonkeyPatch, code: str, expected: type[Exception]
) -> None:
    monkeypatch.setattr(minio, "_PART_SIZE", 4)
    send = Mock(
        side_effect=[
            _s3_reply(200, _INITIATED),
            _s3_reply(200, headers={"etag": '"opaque-etag"'}),
            _s3_reply(
                200,
                f"\n<Error><Code>{code}</Code><Message>completion failed</Message></Error>".encode(),
            ),
            _s3_reply(204),
        ]
    )
    monkeypatch.setattr(Endpoint, "_send", send)

    with pytest.raises(expected) as raised:
        _wire_s3_store().replace_stream(
            key=ObjectKey("key"), chunks=(b"part",), storage_class="hot"
        )

    error: BaseException | None = raised.value
    if isinstance(error, ObjectStoreUnavailableError):
        assert error.operation == "CompleteMultipartUpload"
        assert error.provider_code == code
        error = error.__cause__
    assert isinstance(error, ClientError)
    assert error.response["Error"]["Code"] == code
    # botocore's embedded-error handler rewrites the on-wire HTTP 200.
    assert error.response["ResponseMetadata"]["HTTPStatusCode"] == 500
    assert [call.args[0].method for call in send.call_args_list] == [
        "POST",
        "PUT",
        "POST",
        "DELETE",
    ]


@pytest.mark.parametrize(
    "primary_operation",
    ["UploadPart", "CompleteMultipartUpload", None],
    ids=["upload-part", "complete", "source-eof"],
)
@pytest.mark.parametrize(
    "transient_primary", [False, True], ids=["permanent-primary", "transient-primary"]
)
def test_failed_multipart_abort_preserves_primary_error(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    primary_operation: str | None,
    transient_primary: bool,
) -> None:
    filename = "forgotten-filename.md"
    primary_code, primary_status = (
        ("SlowDown", 503) if transient_primary else ("BadDigest", 400)
    )
    abort_code, abort_status = (
        ("AccessDenied", 403) if transient_primary else ("SlowDown", 503)
    )
    primary_error = (
        ObjectStoreUnavailableError(
            operation="GetObject", cause_type="IncompleteReadError"
        )
        if transient_primary
        else ValueError(f"immutable corpus input hash mismatch: {filename}")
    )

    def chunks() -> Iterator[bytes]:
        yield b"part"
        if primary_operation is None:
            raise primary_error

    monkeypatch.setattr(minio, "_PART_SIZE", 4)
    failed_response = _s3_reply(
        primary_status, f"<Error><Code>{primary_code}</Code></Error>".encode()
    )
    replies = [
        _s3_reply(200, _INITIATED),
        failed_response
        if primary_operation == "UploadPart"
        else _s3_reply(200, headers={"etag": '"opaque-etag"'}),
    ]
    if primary_operation == "CompleteMultipartUpload":
        replies.append(failed_response)
    replies.append(
        _s3_reply(
            abort_status,
            f"<Error><Code>{abort_code}</Code><Message>cannot abort {filename}</Message></Error>".encode(),
        )
    )
    send = Mock(side_effect=replies)
    monkeypatch.setattr(Endpoint, "_send", send)
    expected = (
        type(primary_error)
        if primary_operation is None
        else (ObjectStoreUnavailableError if transient_primary else ClientError)
    )

    with pytest.raises(expected) as raised:
        _wire_s3_store().replace_stream(
            key=ObjectKey(filename), chunks=chunks(), storage_class="hot"
        )

    if primary_operation is None:
        assert raised.value is primary_error
    elif isinstance(raised.value, ObjectStoreUnavailableError):
        assert raised.value.provider_code == primary_code
        assert raised.value.operation == primary_operation
    else:
        assert isinstance(raised.value, ClientError)
        assert raised.value.response["Error"]["Code"] == primary_code
    expected_sends = ["POST", "PUT"]
    if primary_operation == "CompleteMultipartUpload":
        expected_sends.append("POST")
    assert [call.args[0].method for call in send.call_args_list] == [
        *expected_sends,
        "DELETE",
    ]
    (record,) = caplog.records
    assert record.__dict__["error_code"] == "object_store_multipart_abort_failed"
    assert record.__dict__["provider_code"] == abort_code
    assert record.__dict__["provider_status_code"] == abort_status
    assert record.__dict__["exception_type"] == (
        "AccessDenied" if transient_primary else "ObjectStoreUnavailableError"
    )
    assert record.exc_info is None
    assert filename not in caplog.text


@pytest.mark.parametrize("code", ["NotImplemented", "501"])
def test_unsupported_abort_failure_keeps_provider_code(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, code: str
) -> None:
    monkeypatch.setattr(minio, "_PART_SIZE", 4)
    body = b"<Error><Code>NotImplemented</Code></Error>" if code != "501" else b""
    send = Mock(
        side_effect=[
            _s3_reply(200, _INITIATED),
            _s3_reply(400, b"<Error><Code>BadDigest</Code></Error>"),
            _s3_reply(501, body),
        ]
    )
    monkeypatch.setattr(Endpoint, "_send", send)
    with pytest.raises(ClientError) as raised:
        _wire_s3_store().replace_stream(
            key=ObjectKey("key"), chunks=(b"part",), storage_class="hot"
        )

    assert raised.value.response["Error"]["Code"] == "BadDigest"
    assert send.call_count == 3
    (record,) = caplog.records
    assert record.__dict__["error_code"] == "object_store_multipart_abort_failed"
    assert record.__dict__["provider_code"] == code
    assert record.__dict__["provider_status_code"] == 501
    assert record.exc_info is None


@pytest.mark.parametrize("failure_point", ["read", "abort", "close"])
@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
def test_interrupted_upload_or_cleanup_propagates(
    monkeypatch: pytest.MonkeyPatch, failure_point: str, interrupt: type[BaseException]
) -> None:
    signal = interrupt()
    source = MagicMock()
    source.__iter__.side_effect = lambda: source
    source.__next__.side_effect = [
        b"part",
        signal if failure_point == "read" else OSError("source read failed"),
    ]
    if failure_point == "close":
        source.close.side_effect = signal
    monkeypatch.setattr(minio, "_PART_SIZE", 4)
    send = Mock(
        side_effect=[
            _s3_reply(200, _INITIATED),
            _s3_reply(200, headers={"etag": '"opaque-etag"'}),
            signal if failure_point == "abort" else _s3_reply(204),
        ]
    )
    monkeypatch.setattr(Endpoint, "_send", send)
    with pytest.raises(interrupt) as raised:
        _wire_s3_store().replace_stream(
            key=ObjectKey("key"), chunks=source, storage_class="hot"
        )

    assert raised.value is signal
    source.close.assert_called_once_with()
    assert [call.args[0].method for call in send.call_args_list] == [
        "POST",
        "PUT",
        "DELETE",
    ]


@pytest.mark.parametrize("part_fails", [False, True])
def test_upload_source_close_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, part_fails: bool
) -> None:
    filename = "private-upload-filename.pdf"
    close_error = OSError(f"could not close {filename}")
    source = MagicMock()
    source.__iter__.side_effect = lambda: source
    source.__next__.side_effect = [b"part", StopIteration]
    source.close.side_effect = close_error
    monkeypatch.setattr(minio, "_PART_SIZE", 4)
    if part_fails:
        replies = [
            _s3_reply(503, b"<Error><Code>SlowDown</Code></Error>"),
            _s3_reply(204),
        ]
    else:
        replies = [
            _s3_reply(200, headers={"etag": '"opaque-etag"'}),
            _s3_reply(200, b"<CompleteMultipartUploadResult/>"),
        ]
    send = Mock(side_effect=[_s3_reply(200, _INITIATED), *replies])
    monkeypatch.setattr(Endpoint, "_send", send)

    with pytest.raises(ObjectStoreUnavailableError if part_fails else OSError) as exc:
        _wire_s3_store().replace_stream(
            key=ObjectKey(filename), chunks=source, storage_class="hot"
        )

    source.close.assert_called_once_with()
    assert [call.args[0].method for call in send.call_args_list] == [
        "POST",
        "PUT",
        "DELETE" if part_fails else "POST",
    ]
    if part_fails:
        assert isinstance(exc.value, ObjectStoreUnavailableError)
        assert exc.value.operation == "UploadPart"
        assert exc.value.provider_code == "SlowDown"
        assert isinstance(exc.value.__cause__, ClientError)
        (record,) = caplog.records
        assert record.__dict__["error_code"] == "object_store_stream_close_failed"
        assert record.__dict__["operation"] == "ReplaceStream"
        assert record.__dict__["exception_type"] == "OSError"
        assert record.exc_info is None
        assert filename not in caplog.text
    else:
        assert exc.value is close_error
        assert not caplog.records


@pytest.mark.parametrize("method", ["read_bytes", "iter_bytes"])
@pytest.mark.parametrize("read_fails", [False, True])
def test_read_body_close_error(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    method: str,
    read_fails: bool,
) -> None:
    filename = "private-read-filename.pdf"
    read_error = ResponseStreamingError(error=OSError(f"could not read {filename}"))
    close_error = OSError(f"could not close {filename}")
    body = Mock()
    body.read.side_effect = read_error if read_fails else [b"data", b""]
    body.close.side_effect = close_error
    client = _MemoryS3()
    monkeypatch.setattr(client, "get_object", lambda **_: {"Body": body})
    store = MinIOObjectStore(bucket="raw", client=client)
    key = ObjectKey(filename)

    with pytest.raises(ObjectStoreUnavailableError if read_fails else OSError) as exc:
        if method == "read_bytes":
            store.read_bytes(key=key)
        else:
            list(store.iter_bytes(key=key, chunk_size=4))

    body.close.assert_called_once_with()
    if read_fails:
        assert isinstance(exc.value, ObjectStoreUnavailableError)
        assert exc.value.operation == "GetObject"
        assert exc.value.__cause__ is read_error
        (record,) = caplog.records
        assert record.__dict__["error_code"] == "object_store_stream_close_failed"
        assert record.__dict__["operation"] == "GetObject"
        assert record.__dict__["exception_type"] == "OSError"
        assert record.exc_info is None
        assert filename not in caplog.text
    else:
        assert exc.value is close_error
        assert not caplog.records


def test_closing_read_iterator_surfaces_its_only_close_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    close_error = OSError("could not close the response")
    body = Mock()
    body.read.return_value = b"data"
    body.close.side_effect = close_error
    client = _MemoryS3()
    monkeypatch.setattr(client, "get_object", lambda **_: {"Body": body})
    store = MinIOObjectStore(bucket="raw", client=client)
    stream = store.iter_bytes(key=ObjectKey("key"), chunk_size=4)
    assert next(stream) == b"data"
    with pytest.raises(OSError) as exc:
        stream.close()  # type: ignore[attr-defined]
    assert exc.value is close_error


@pytest.mark.parametrize("status", [301, 302, 307, 308, 403, 407, 503])
def test_proxy_connect_refusals_classify_by_status(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    requests: list[str] = []

    class Proxy(BaseHTTPRequestHandler):
        def do_CONNECT(self) -> None:
            requests.append(self.path)
            self.send_response_only(status)
            if 300 <= status < 400:
                self.send_header("Location", "https://proxy.example.invalid/login")
            self.end_headers()

    # The origin never sees a request. urllib3 and botocore wrap the actual
    # CONNECT response from this local proxy.
    with ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as proxy:
        monkeypatch.setenv("https_proxy", f"http://127.0.0.1:{proxy.server_port}")
        monkeypatch.setenv("no_proxy", "")
        server = Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.01})
        server.start()
        try:
            expected = (
                ObjectStoreUnavailableError if status == 503 else ProxyConnectionError
            )
            with pytest.raises(expected) as raised:
                _wire_s3_store().write_bytes(
                    key=ObjectKey("key"), content=b"x", storage_class="cold"
                )
        finally:
            proxy.shutdown()
            server.join()

    if status == 503:
        assert isinstance(raised.value.__cause__, ProxyConnectionError)
    assert requests == ["s3.example.invalid:443"]


@pytest.mark.parametrize("field", ["connect_timeout_s", "read_timeout_s"])
@pytest.mark.parametrize("value", [0, -1, float("inf"), float("nan")])
def test_s3_timeout_bounds_must_be_positive_and_finite(
    field: str, value: float
) -> None:
    from pydantic import ValidationError

    from rememberstack.adapters.selfhost.minio import MinIOSettings

    with pytest.raises(ValidationError):
        MinIOSettings.model_validate(
            {
                "endpoint_url": "https://s3.example.invalid",
                "access_key": "key",
                "secret_key": "secret",
                field: value,
            }
        )


def _client_error_with_message(
    *, code: str, message: str, operation: str, status: int | None = None
) -> ClientError:
    """Build a botocore ClientError carrying a diagnostic canary in Message."""
    response: dict[str, object] = {"Error": {"Code": code, "Message": message}}
    if status is not None:
        response["ResponseMetadata"] = {"HTTPStatusCode": status}
    return ClientError(error_response=response, operation_name=operation)


def test_object_store_unavailable_error_contract() -> None:
    """D165 §2: direct Exception subclass exported from rememberstack.model only."""
    import rememberstack.model as model_pkg
    import rememberstack.ports.object_store as object_store_port

    assert ObjectStoreUnavailableError.__bases__ == (Exception,)
    for forbidden in (OSError, ConnectionError, TimeoutError, ValueError, RuntimeError):
        assert not issubclass(ObjectStoreUnavailableError, forbidden)
    assert hasattr(model_pkg, "ObjectStoreUnavailableError")
    assert not hasattr(object_store_port, "ObjectStoreUnavailableError")
    err = ObjectStoreUnavailableError(
        operation="PutObject",
        cause_type="ClientError",
        provider_code="SlowDown",
        provider_status_code=503,
    )
    assert err.code == "object_store_unavailable"
    assert str(err) == "object store temporarily unavailable"
    assert not hasattr(err, "status_code")


@pytest.mark.parametrize(
    ("code", "status", "expected_provider_code"),
    [
        ("SlowDown", 503, "SlowDown"),
        ("ServiceUnavailable", 503, "ServiceUnavailable"),
        ("InternalError", 500, "InternalError"),
        ("RequestTimeout", 408, "RequestTimeout"),
        ("RequestTimeoutException", 408, "RequestTimeoutException"),
        ("PriorRequestNotComplete", 409, "PriorRequestNotComplete"),
        ("RequestThrottled", 429, "RequestThrottled"),
        ("Throttling", 429, "Throttling"),
        ("ThrottlingException", 429, "ThrottlingException"),
        ("TooManyRequestsException", 429, "TooManyRequestsException"),
        ("BandwidthLimitExceeded", 503, "BandwidthLimitExceeded"),
        ("503", 503, "503"),
        ("CustomGatewayOverload", 408, None),
        ("CustomGatewayOverload", 429, None),
        ("CustomGatewayOverload", 500, None),
        ("CustomGatewayOverload", 502, None),
        ("CustomGatewayOverload", 503, None),
        ("CustomGatewayOverload", 504, None),
    ],
)
def test_transient_client_error_matrix_on_write_bytes(
    code: str, status: int, expected_provider_code: str | None
) -> None:
    """D165 §1 & §8.1: transient HTTP statuses and allowlisted codes map cleanly."""
    canary = "SECRET-BUCKET-KEY-CANARY-98765"
    error = _client_error_with_message(
        code=code,
        message=f"gateway rejected {canary}",
        operation="PutObject",
        status=status,
    )

    class FailingPut(_MemoryS3):
        def put_object(self, **kwargs: Any) -> object:
            raise error

    store = MinIOObjectStore(bucket="raw", client=FailingPut())
    with pytest.raises(ObjectStoreUnavailableError) as raised:
        store.write_bytes(
            key=ObjectKey("doc/hash/original.md"),
            content=b"hello",
            storage_class="cold",
        )
    exc = raised.value
    assert exc.__cause__ is error
    assert exc.code == "object_store_unavailable"
    assert str(exc) == "object store temporarily unavailable"
    assert canary not in str(exc)
    assert exc.operation == "PutObject"
    assert exc.cause_type == "ClientError"
    assert exc.provider_code == expected_provider_code
    assert exc.provider_status_code == status


@pytest.mark.parametrize(
    ("method", "expected_op"),
    [
        ("write_bytes", "PutObject"),
        ("read_bytes", "GetObject"),
        ("iter_bytes", "GetObject"),
        ("storage_class_of", "HeadObject"),
        ("sha256_of", "HeadObject"),
        ("delete", "DeleteObject"),
        ("iter_keys", "ListObjectsV2"),
        ("remove_empty_folder_markers_list", "ListObjectsV2"),
        ("remove_empty_folder_markers_delete", "DeleteObject"),
        ("replace_stream_single", "PutObject"),
        ("replace_stream_create", "CreateMultipartUpload"),
        ("replace_stream_part", "UploadPart"),
        ("replace_stream_complete", "CompleteMultipartUpload"),
        ("abort_uploads_list", "ListMultipartUploads"),
        ("abort_uploads_abort", "AbortMultipartUpload"),
        ("ensure_bucket_head", "HeadBucket"),
        ("ensure_bucket_create", "CreateBucket"),
        ("purge_objects_head", "HeadObject"),
        ("purge_objects_versioning", "GetBucketVersioning"),
        ("purge_objects_versions", "ListObjectVersions"),
        ("purge_objects_delete_version", "DeleteObject"),
        ("purge_retained_get", "GetObject"),
        ("purge_retained_delete", "DeleteObject"),
    ],
)
def test_transient_client_errors_map_across_all_adapter_operations(
    method: str, expected_op: str
) -> None:
    """D165 §8.1: every S3 network operation translates transient ClientError."""
    canary = "CANARY-OP-SECRET"
    status = 200 if method == "replace_stream_complete" else 503
    code = (
        "InternalError" if method == "replace_stream_complete" else "ServiceUnavailable"
    )
    error = _client_error_with_message(
        code=code, message=f"failed on {canary}", operation=expected_op, status=status
    )

    class FailingClient(_MemoryS3):
        def head_bucket(self, *, Bucket: str) -> object:
            if method == "ensure_bucket_head":
                raise error
            raise _client_error(code="NoSuchBucket", operation="HeadBucket", status=404)

        def create_bucket(self, *, Bucket: str) -> object:
            if method == "ensure_bucket_create":
                raise error
            return super().create_bucket(Bucket=Bucket)

        def get_object(
            self, *, Bucket: str, Key: str, VersionId: str = ""
        ) -> _GetObjectOutput:
            if method in {"read_bytes", "iter_bytes", "purge_retained_get"}:
                raise error
            return {"Body": _Body(content=b"needle inside retained version")}

        def put_object(self, **kwargs: Any) -> object:
            if method in {"write_bytes", "replace_stream_single"}:
                raise error
            return super().put_object(**kwargs)

        def head_object(self, *, Bucket: str, Key: str) -> _HeadObjectOutput:
            if method in {"storage_class_of", "sha256_of", "purge_objects_head"}:
                raise error
            return {"Metadata": {}}

        def delete_object(
            self, *, Bucket: str, Key: str, VersionId: str = ""
        ) -> object:
            if method in {
                "delete",
                "remove_empty_folder_markers_delete",
                "purge_objects_delete_version",
                "purge_retained_delete",
            }:
                raise error
            return {}

        def list_objects_v2(
            self, *, Bucket: str, Prefix: str, ContinuationToken: str = ""
        ) -> _ListObjectsOutput:
            if method in {"iter_keys", "remove_empty_folder_markers_list"}:
                raise error
            if method == "remove_empty_folder_markers_delete":
                return {"Contents": [{"Key": "doc/dir/"}], "IsTruncated": False}
            return {"IsTruncated": False}

        def create_multipart_upload(
            self, *, Bucket: str, Key: str, Metadata: dict[str, str]
        ) -> _CreatedUpload:
            if method == "replace_stream_create":
                raise error
            return {"UploadId": "u-1"}

        def upload_part(
            self,
            *,
            Bucket: str,
            Key: str,
            UploadId: str,
            PartNumber: int,
            Body: bytes,
            ContentMD5: str,
        ) -> _UploadedPart:
            if method == "replace_stream_part":
                raise error
            return {"ETag": f"etag-{PartNumber}"}

        def complete_multipart_upload(
            self,
            *,
            Bucket: str,
            Key: str,
            UploadId: str,
            MultipartUpload: _MultipartUpload,
        ) -> object:
            if method == "replace_stream_complete":
                raise error
            return {}

        def abort_multipart_upload(
            self, *, Bucket: str, Key: str, UploadId: str
        ) -> object:
            if method == "abort_uploads_abort":
                raise error
            return {}

        def list_multipart_uploads(
            self,
            *,
            Bucket: str,
            Prefix: str,
            KeyMarker: str = "",
            UploadIdMarker: str = "",
        ) -> _ListUploadsOutput:
            if method == "abort_uploads_list":
                raise error
            if method == "abort_uploads_abort":
                return {
                    "Uploads": [{"Key": "doc/a", "UploadId": "u-1"}],
                    "IsTruncated": False,
                }
            return {"IsTruncated": False}

        def get_bucket_versioning(self, *, Bucket: str) -> dict[str, str]:
            if method == "purge_objects_versioning":
                raise error
            if method in {
                "purge_objects_versions",
                "purge_objects_delete_version",
                "purge_retained_get",
                "purge_retained_delete",
            }:
                return {"Status": "Enabled"}
            return {}

        def list_object_versions(
            self,
            *,
            Bucket: str,
            Prefix: str,
            KeyMarker: str = "",
            VersionIdMarker: str = "",
        ) -> _ListVersionsOutput:
            if method == "purge_objects_versions":
                raise error
            return {
                "Versions": [{"Key": "doc/a", "VersionId": "v-old", "IsLatest": False}],
                "IsTruncated": False,
            }

    store = MinIOObjectStore(bucket="raw", client=FailingClient())
    big_chunks = [b"x" * _PART_SIZE, b"tail"]

    with pytest.raises(ObjectStoreUnavailableError) as raised:
        if method == "write_bytes":
            store.write_bytes(
                key=ObjectKey("doc/a"), content=b"x", storage_class="cold"
            )
        elif method == "read_bytes":
            store.read_bytes(key=ObjectKey("doc/a"))
        elif method == "iter_bytes":
            list(store.iter_bytes(key=ObjectKey("doc/a"), chunk_size=4))
        elif method == "storage_class_of":
            store.storage_class_of(key=ObjectKey("doc/a"))
        elif method == "sha256_of":
            store.sha256_of(key=ObjectKey("doc/a"))
        elif method == "delete":
            store.delete(key=ObjectKey("doc/a"))
        elif method == "iter_keys":
            list(store.iter_keys(prefix="doc"))
        elif method in {
            "remove_empty_folder_markers_list",
            "remove_empty_folder_markers_delete",
        }:
            store.remove_empty_folder_markers(prefix="doc")
        elif method == "replace_stream_single":
            store.replace_stream(
                key=ObjectKey("doc/a"), chunks=[b"small"], storage_class="hot"
            )
        elif method in {
            "replace_stream_create",
            "replace_stream_part",
            "replace_stream_complete",
        }:
            store.replace_stream(
                key=ObjectKey("doc/a"), chunks=big_chunks, storage_class="hot"
            )
        elif method in {"abort_uploads_list", "abort_uploads_abort"}:
            store.abort_uploads(prefix="doc", before_write=lambda: None)
        elif method in {"ensure_bucket_head", "ensure_bucket_create"}:
            store.ensure_bucket()
        elif method in {
            "purge_objects_head",
            "purge_objects_versioning",
            "purge_objects_versions",
            "purge_objects_delete_version",
        }:
            keys = (ObjectKey("doc/a"),) if method != "purge_objects_versioning" else ()
            store.purge_objects(keys=keys, prefixes=())
        elif method in {"purge_retained_get", "purge_retained_delete"}:
            store.purge_retained_versions_containing(
                keys=(ObjectKey("doc/a"),), needle=b"needle"
            )
        else:
            raise AssertionError(f"unhandled case {method}")

    exc = raised.value
    assert exc.__cause__ is error
    assert str(exc) == "object store temporarily unavailable"
    assert canary not in str(exc)
    assert exc.operation == expected_op
    assert exc.cause_type == "ClientError"
    assert exc.provider_code == code
    assert exc.provider_status_code == status


def _transient_botocore_instances() -> list[Exception]:
    """Every transient botocore transport and stream exception from D165 §1."""
    return [
        EndpointConnectionError(endpoint_url="https://s3.secret.internal/bucket"),
        ConnectTimeoutError(endpoint_url="https://s3.secret.internal/bucket"),
        ProxyConnectionError(proxy_url="http://proxy.secret.internal"),
        ReadTimeoutError(endpoint_url="https://s3.secret.internal/bucket"),
        ConnectionClosedError(endpoint_url="https://s3.secret.internal/bucket"),
        ResponseStreamingError(error=RuntimeError("SECRET stream reset")),
        IncompleteReadError(actual_bytes=5, expected_bytes=100),
    ]


@pytest.mark.parametrize(
    "transport_error",
    _transient_botocore_instances(),
    ids=lambda exc: type(exc).__name__,
)
def test_transient_botocore_transport_errors_map_on_put_and_streams(
    transport_error: Exception,
) -> None:
    """D165 §8.1: transport and mid-stream botocore failures map and close bodies."""

    class FailingPut(_MemoryS3):
        def put_object(self, **kwargs: Any) -> object:
            raise transport_error

    store = MinIOObjectStore(bucket="raw", client=FailingPut())
    with pytest.raises(ObjectStoreUnavailableError) as put_raised:
        store.write_bytes(key=ObjectKey("doc/a"), content=b"x", storage_class="cold")
    assert put_raised.value.__cause__ is transport_error
    assert put_raised.value.operation == "PutObject"
    assert put_raised.value.cause_type == type(transport_error).__name__
    assert put_raised.value.provider_code is None
    assert put_raised.value.provider_status_code is None
    assert str(put_raised.value) == "object store temporarily unavailable"
    assert "secret" not in str(put_raised.value).lower()

    # Mid-stream failure during StreamingBody.read() on read_bytes and iter_bytes.
    class MidStreamBody:
        def __init__(self, *, fail_after_first: bool) -> None:
            self.closed = False
            self._calls = 0
            self._fail_after_first = fail_after_first

        def read(self, amt: int | None = None) -> bytes:
            self._calls += 1
            if self._fail_after_first and self._calls == 1:
                return b"first"
            raise transport_error

        def close(self) -> None:
            self.closed = True

    bodies: list[MidStreamBody] = []

    class StreamingFailureS3(_MemoryS3):
        def __init__(self, *, fail_after_first: bool) -> None:
            super().__init__()
            self._fail_after_first = fail_after_first

        def get_object(
            self, *, Bucket: str, Key: str, VersionId: str = ""
        ) -> _GetObjectOutput:
            body = MidStreamBody(fail_after_first=self._fail_after_first)
            bodies.append(body)
            return {"Body": body}

    read_store = MinIOObjectStore(
        bucket="raw", client=StreamingFailureS3(fail_after_first=False)
    )
    with pytest.raises(ObjectStoreUnavailableError) as read_raised:
        read_store.read_bytes(key=ObjectKey("doc/a"))
    assert read_raised.value.__cause__ is transport_error
    assert read_raised.value.operation == "GetObject"
    assert bodies[-1].closed is True

    iter_store = MinIOObjectStore(
        bucket="raw", client=StreamingFailureS3(fail_after_first=True)
    )
    chunks_seen: list[bytes] = []
    with pytest.raises(ObjectStoreUnavailableError) as iter_raised:
        for chunk in iter_store.iter_bytes(key=ObjectKey("doc/a"), chunk_size=5):
            chunks_seen.append(chunk)
    assert chunks_seen == [b"first"]
    assert iter_raised.value.__cause__ is transport_error
    assert iter_raised.value.operation == "GetObject"
    assert bodies[-1].closed is True


def test_transient_writes_issue_one_call_and_abort_failed_multipart() -> None:
    """D165 §3 & §8.1: zero adapter retries; multipart failures still abort."""
    transient = _client_error(code="SlowDown", status=503, operation="Write")

    class CountingS3(_MemoryS3):
        def __init__(self, *, fail_on: str) -> None:
            super().__init__()
            self.fail_on = fail_on
            self.calls: list[str] = []

        def put_object(self, **kwargs: Any) -> object:
            self.calls.append("put_object")
            if self.fail_on == "put_object":
                raise transient
            return {}

        def create_multipart_upload(
            self, *, Bucket: str, Key: str, Metadata: dict[str, str]
        ) -> _CreatedUpload:
            self.calls.append("create_multipart_upload")
            return {"UploadId": "u-99"}

        def upload_part(self, **kwargs: Any) -> _UploadedPart:
            self.calls.append("upload_part")
            if self.fail_on == "upload_part":
                raise transient
            return {"ETag": "e1"}

        def complete_multipart_upload(self, **kwargs: Any) -> object:
            self.calls.append("complete_multipart_upload")
            if self.fail_on == "complete_multipart_upload":
                raise transient
            return {}

        def abort_multipart_upload(
            self, *, Bucket: str, Key: str, UploadId: str
        ) -> object:
            self.calls.append("abort_multipart_upload")
            assert UploadId == "u-99"
            return {}

    put_client = CountingS3(fail_on="put_object")
    with pytest.raises(ObjectStoreUnavailableError):
        MinIOObjectStore(bucket="raw", client=put_client).write_bytes(
            key=ObjectKey("a"), content=b"x", storage_class="cold"
        )
    assert put_client.calls == ["put_object"]

    single_replace_client = CountingS3(fail_on="put_object")
    with pytest.raises(ObjectStoreUnavailableError):
        MinIOObjectStore(bucket="corpus", client=single_replace_client).replace_stream(
            key=ObjectKey("a"), chunks=[b"small"], storage_class="hot"
        )
    assert single_replace_client.calls == ["put_object"]

    part_client = CountingS3(fail_on="upload_part")
    with pytest.raises(ObjectStoreUnavailableError) as part_err:
        MinIOObjectStore(bucket="corpus", client=part_client).replace_stream(
            key=ObjectKey("a"), chunks=[b"x" * _PART_SIZE], storage_class="hot"
        )
    assert part_err.value.operation == "UploadPart"
    assert part_client.calls == [
        "create_multipart_upload",
        "upload_part",
        "abort_multipart_upload",
    ]

    complete_client = CountingS3(fail_on="complete_multipart_upload")
    with pytest.raises(ObjectStoreUnavailableError) as complete_err:
        MinIOObjectStore(bucket="corpus", client=complete_client).replace_stream(
            key=ObjectKey("a"), chunks=[b"x" * _PART_SIZE], storage_class="hot"
        )
    assert complete_err.value.operation == "CompleteMultipartUpload"
    assert complete_client.calls == [
        "create_multipart_upload",
        "upload_part",
        "complete_multipart_upload",
        "abort_multipart_upload",
    ]


@pytest.mark.parametrize("code", ["412", "PreconditionFailed"])
def test_conditional_put_precondition_failure_means_object_already_exists(
    code: str,
) -> None:
    """Only a failed existence precondition proves the object occupies the key."""

    class ConflictS3(_MemoryS3):
        def put_object(self, **kwargs: Any) -> object:
            raise _client_error(code=code, operation="PutObject", status=412)

    with pytest.raises(ObjectAlreadyExistsError):
        MinIOObjectStore(bucket="raw", client=ConflictS3()).write_bytes(
            key=ObjectKey("a"), content=b"x", storage_class="cold"
        )


@pytest.mark.parametrize("code", ["409", "ConditionalRequestConflict"])
def test_conditional_put_409_is_retryable(code: str) -> None:
    """A conflicting conditional write gives no evidence that the object exists."""
    error = _client_error(code=code, operation="PutObject", status=409)

    class ConflictS3(_MemoryS3):
        def put_object(self, **kwargs: Any) -> object:
            assert kwargs["IfNoneMatch"] == "*"
            raise error

    store = MinIOObjectStore(bucket="raw", client=ConflictS3())
    with pytest.raises(ObjectStoreUnavailableError) as raised:
        store.write_bytes(key=ObjectKey("a"), content=b"x", storage_class="cold")

    assert raised.value.__cause__ is error
    assert raised.value.provider_code == code
    assert raised.value.provider_status_code == 409


@pytest.mark.parametrize("absence_code", ["404", "NoSuchKey", "NotFound"])
def test_semantic_absence_paths_stay_unchanged(absence_code: str) -> None:
    """D165 §1: 404/NoSuchKey/NotFound keep their exact semantic outcomes."""

    class AbsentS3(_MemoryS3):
        def get_object(
            self, *, Bucket: str, Key: str, VersionId: str = ""
        ) -> _GetObjectOutput:
            raise _client_error(code=absence_code, operation="GetObject", status=404)

        def head_object(self, *, Bucket: str, Key: str) -> _HeadObjectOutput:
            raise _client_error(code=absence_code, operation="HeadObject", status=404)

        def delete_object(
            self, *, Bucket: str, Key: str, VersionId: str = ""
        ) -> object:
            raise _client_error(code=absence_code, operation="DeleteObject", status=404)

    store = MinIOObjectStore(bucket="raw", client=AbsentS3())
    with pytest.raises(FileNotFoundError):
        store.read_bytes(key=ObjectKey("missing"))
    with pytest.raises(FileNotFoundError):
        list(store.iter_bytes(key=ObjectKey("missing"), chunk_size=8))
    assert store.sha256_of(key=ObjectKey("missing")) is None
    store.delete(key=ObjectKey("missing"))


@pytest.mark.parametrize(
    "permanent_error",
    [
        _client_error(code="AccessDenied", status=403, operation="PutObject"),
        _client_error(code="InvalidAccessKeyId", status=403, operation="PutObject"),
        _client_error(code="SignatureDoesNotMatch", status=403, operation="PutObject"),
        _client_error(code="NoSuchBucket", status=404, operation="PutObject"),
        _client_error(code="BadDigest", status=400, operation="PutObject"),
        _client_error(code="InvalidRequest", status=400, operation="PutObject"),
        _client_error(code="NotImplemented", status=501, operation="PutObject"),
        SSLError(endpoint_url="https://s3.example.invalid", error="bad cert"),
        ProxyConnectionError(
            proxy_url="https://proxy.example.invalid",
            error=ProxyError("unable to connect", Urllib3SSLError("bad proxy cert")),
        ),
        NoCredentialsError(),
    ],
    ids=[
        "AccessDenied",
        "InvalidAccessKeyId",
        "SignatureDoesNotMatch",
        "NoSuchBucket",
        "BadDigest",
        "InvalidRequest",
        "NotImplemented501",
        "SSLError",
        "ProxySSLError",
        "NoCredentialsError",
    ],
)
def test_permanent_failures_propagate_unchanged(permanent_error: Exception) -> None:
    """D165 §1 & §8.1: permanent and 501 errors are never wrapped as unavailable."""

    class PermanentFailureS3(_MemoryS3):
        def put_object(self, **kwargs: Any) -> object:
            raise permanent_error

    store = MinIOObjectStore(bucket="raw", client=PermanentFailureS3())
    with pytest.raises(type(permanent_error)) as raised:
        store.write_bytes(key=ObjectKey("a"), content=b"x", storage_class="cold")
    assert raised.value is permanent_error
    assert not isinstance(raised.value, ObjectStoreUnavailableError)


@pytest.mark.parametrize(
    "guard_error",
    [
        _client_error(code="SlowDown", status=503, operation="Guard"),
        EndpointConnectionError(endpoint_url="https://s3.example.invalid"),
    ],
    ids=["SlowDown-503", "EndpointConnectionError"],
)
def test_before_write_guard_failure_propagates_unchanged(
    guard_error: Exception,
) -> None:
    """D165 §1 & §8.1: caller guard errors are never wrapped, even if translator-wrappable."""

    def fail_on_call(*, target: int) -> Callable[[], None]:
        calls = 0

        def guard() -> None:
            nonlocal calls
            calls += 1
            if calls == target:
                raise guard_error

        return guard

    class MultipartGuardS3(_MemoryS3):
        def __init__(self) -> None:
            super().__init__()
            self.calls: list[str] = []
            self.listed_uploads: list[_Upload] = []

        def create_multipart_upload(
            self, *, Bucket: str, Key: str, Metadata: dict[str, str]
        ) -> _CreatedUpload:
            self.calls.append("create_multipart_upload")
            return {"UploadId": "u-guard"}

        def upload_part(self, **kwargs: Any) -> _UploadedPart:
            self.calls.append("upload_part")
            return {"ETag": "e1"}

        def complete_multipart_upload(self, **kwargs: Any) -> object:
            self.calls.append("complete_multipart_upload")
            return {}

        def abort_multipart_upload(
            self, *, Bucket: str, Key: str, UploadId: str
        ) -> object:
            self.calls.append("abort_multipart_upload")
            return {}

        def list_multipart_uploads(
            self,
            *,
            Bucket: str,
            Prefix: str,
            KeyMarker: str = "",
            UploadIdMarker: str = "",
        ) -> _ListUploadsOutput:
            return {"IsTruncated": False, "Uploads": list(self.listed_uploads)}

    # 1. replace_stream single-part (before PutObject).
    single_client = _MemoryS3()
    single_store = MinIOObjectStore(bucket="corpus", client=single_client)
    with pytest.raises(type(guard_error)) as raised:
        single_store.replace_stream(
            key=ObjectKey("a"),
            chunks=[b"small"],
            storage_class="hot",
            before_write=fail_on_call(target=1),
        )
    assert raised.value is guard_error
    assert not isinstance(raised.value, ObjectStoreUnavailableError)
    assert single_client.objects == {}

    # 2. replace_stream multipart: before create, before upload_part, before complete.
    for target, expected_calls in (
        (1, []),
        (2, ["create_multipart_upload", "abort_multipart_upload"]),
        (3, ["create_multipart_upload", "upload_part", "abort_multipart_upload"]),
    ):
        mp_client = MultipartGuardS3()
        mp_store = MinIOObjectStore(bucket="corpus", client=mp_client)
        with pytest.raises(type(guard_error)) as mp_raised:
            mp_store.replace_stream(
                key=ObjectKey("big"),
                chunks=[b"x" * _PART_SIZE],
                storage_class="hot",
                before_write=fail_on_call(target=target),
            )
        assert mp_raised.value is guard_error
        assert not isinstance(mp_raised.value, ObjectStoreUnavailableError)
        assert mp_client.calls == expected_calls

    # 3. abort_uploads.
    abort_client = MultipartGuardS3()
    abort_client.listed_uploads = [{"Key": "doc/a", "UploadId": "u-1"}]
    abort_store = MinIOObjectStore(bucket="corpus", client=abort_client)
    with pytest.raises(type(guard_error)) as abort_raised:
        abort_store.abort_uploads(prefix="doc", before_write=fail_on_call(target=1))
    assert abort_raised.value is guard_error
    assert not isinstance(abort_raised.value, ObjectStoreUnavailableError)
    assert abort_client.calls == []

    # 4. remove_empty_folder_markers.
    folder_client = _FolderS3()
    folder_store = MinIOObjectStore(bucket="corpus", client=folder_client)
    folder_store.write_bytes(key=ObjectKey("doc/a"), content=b"x", storage_class="hot")
    folder_store.delete(key=ObjectKey("doc/a"))
    with pytest.raises(type(guard_error)) as folder_raised:
        folder_store.remove_empty_folder_markers(
            prefix="doc", before_write=fail_on_call(target=1)
        )
    assert folder_raised.value is guard_error
    assert not isinstance(folder_raised.value, ObjectStoreUnavailableError)
    assert ("corpus", "doc/") in folder_client.folders

    # 5a. purge_objects: exact key delete.
    exact_client = _MemoryS3()
    exact_store = MinIOObjectStore(bucket="corpus", client=exact_client)
    exact_store.write_bytes(key=ObjectKey("exact"), content=b"x", storage_class="hot")
    with pytest.raises(type(guard_error)) as exact_raised:
        exact_store.purge_objects(
            keys=(ObjectKey("exact"),), prefixes=(), before_write=fail_on_call(target=1)
        )
    assert exact_raised.value is guard_error
    assert not isinstance(exact_raised.value, ObjectStoreUnavailableError)
    assert ("corpus", "exact") in exact_client.objects

    # 5b. purge_objects: prefix key delete.
    prefix_client = _MemoryS3()
    prefix_store = MinIOObjectStore(bucket="corpus", client=prefix_client)
    prefix_store.write_bytes(key=ObjectKey("doc/a"), content=b"x", storage_class="hot")
    with pytest.raises(type(guard_error)) as prefix_raised:
        prefix_store.purge_objects(
            keys=(), prefixes=(ObjectKey("doc"),), before_write=fail_on_call(target=1)
        )
    assert prefix_raised.value is guard_error
    assert not isinstance(prefix_raised.value, ObjectStoreUnavailableError)
    assert ("corpus", "doc/a") in prefix_client.objects

    # 5c. purge_objects: retained version delete.
    versioned_client = _VersionedS3()
    versioned_store = MinIOObjectStore(bucket="corpus", client=versioned_client)
    versioned_store.write_bytes(
        key=ObjectKey("doc/v"), content=b"x", storage_class="hot"
    )
    versioned_store.delete(key=ObjectKey("doc/v"))
    retained_before = list(versioned_client.versions)
    with pytest.raises(type(guard_error)) as versioned_raised:
        versioned_store.purge_objects(
            keys=(ObjectKey("doc/v"),), prefixes=(), before_write=fail_on_call(target=1)
        )
    assert versioned_raised.value is guard_error
    assert not isinstance(versioned_raised.value, ObjectStoreUnavailableError)
    assert versioned_client.versions == retained_before

    # 5d. purge_objects: unfinished multipart upload abort.
    purge_mp_client = MultipartGuardS3()
    purge_mp_client.listed_uploads = [{"Key": "doc/u", "UploadId": "u-2"}]
    purge_mp_store = MinIOObjectStore(bucket="corpus", client=purge_mp_client)
    with pytest.raises(type(guard_error)) as purge_mp_raised:
        purge_mp_store.purge_objects(
            keys=(ObjectKey("doc/u"),), prefixes=(), before_write=fail_on_call(target=1)
        )
    assert purge_mp_raised.value is guard_error
    assert not isinstance(purge_mp_raised.value, ObjectStoreUnavailableError)
    assert purge_mp_client.calls == []
