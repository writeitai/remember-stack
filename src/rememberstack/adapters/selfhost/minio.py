"""S3-compatible object storage for the self-host profile (Compose bundles SeaweedFS).

The module and `REMEMBERSTACK_MINIO_` names predate the bundled SeaweedFS store;
any S3 API with path-style addressing and `If-None-Match: *` works.
"""

from base64 import b64encode
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import md5
import logging
import re
from typing import cast
from typing import NotRequired
from typing import Protocol
from typing import TypedDict

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError
from botocore.exceptions import ConnectionClosedError
from botocore.exceptions import ConnectTimeoutError
from botocore.exceptions import EndpointConnectionError
from botocore.exceptions import IncompleteReadError
from botocore.exceptions import ProxyConnectionError
from botocore.exceptions import ReadTimeoutError
from botocore.exceptions import ResponseStreamingError
from pydantic import Field
from pydantic import SecretStr
from pydantic_settings import BaseSettings
from pydantic_settings import SettingsConfigDict
from urllib3.exceptions import ProxyError
from urllib3.exceptions import SSLError as Urllib3SSLError

from rememberstack.core.object_keys import matches_object_prefix
from rememberstack.core.object_keys import validate_object_path
from rememberstack.core.object_transfer import record_object_transfer
from rememberstack.core.storage_routing import COLD
from rememberstack.core.storage_routing import HOT
from rememberstack.model import ObjectAlreadyExistsError
from rememberstack.model import ObjectKey
from rememberstack.model import ObjectPurgeEvidence
from rememberstack.model import ObjectStoreUnavailableError

_logger = logging.getLogger(__name__)


class _UploadListingNotImplemented(Exception):
    """This provider owns abandoned-upload cleanup instead of serving a listing."""


class MinIOSettings(BaseSettings):
    """Connection settings for the self-host S3-compatible object store."""

    model_config = SettingsConfigDict(env_prefix="REMEMBERSTACK_MINIO_", extra="ignore")

    endpoint_url: str
    access_key: SecretStr
    secret_key: SecretStr
    region: str = "us-east-1"
    connect_timeout_s: float = Field(default=5, gt=0, allow_inf_nan=False)
    read_timeout_s: float = Field(default=30, gt=0, allow_inf_nan=False)


class _StreamingBody(Protocol):
    """The two response-body operations used by this adapter."""

    def read(self, amt: int | None = None) -> bytes:
        """Read the rest of the body, or at most ``amt`` bytes of it."""
        ...

    def close(self) -> None:
        """Release the underlying HTTP connection."""
        ...


class _GetObjectOutput(TypedDict):
    """The fields consumed from an S3 GetObject response."""

    Body: _StreamingBody


class _HeadObjectOutput(TypedDict):
    """The fields consumed from an S3 HeadObject response."""

    Metadata: NotRequired[dict[str, str]]


class _ListedObject(TypedDict):
    """One object identity returned by ListObjectsV2."""

    Key: str


class _ListObjectsOutput(TypedDict):
    """The fields consumed from one ListObjectsV2 response page."""

    Contents: NotRequired[list[_ListedObject]]
    IsTruncated: NotRequired[bool]
    NextContinuationToken: NotRequired[str]


class _Upload(TypedDict):
    Key: str
    UploadId: str


class _ListUploadsOutput(TypedDict):
    Uploads: NotRequired[list[_Upload]]
    IsTruncated: NotRequired[bool]
    NextKeyMarker: NotRequired[str]
    NextUploadIdMarker: NotRequired[str]


class _CreatedUpload(TypedDict):
    UploadId: str


class _UploadedPart(TypedDict):
    ETag: str


class _CompletedPart(TypedDict):
    PartNumber: int
    ETag: str


class _MultipartUpload(TypedDict):
    Parts: list[_CompletedPart]


class _ObjectVersion(TypedDict):
    Key: str
    VersionId: str
    IsLatest: NotRequired[bool]


class _ListVersionsOutput(TypedDict):
    Versions: NotRequired[list[_ObjectVersion]]
    DeleteMarkers: NotRequired[list[_ObjectVersion]]
    IsTruncated: NotRequired[bool]
    NextKeyMarker: NotRequired[str]
    NextVersionIdMarker: NotRequired[str]


class _S3Client(Protocol):
    """The narrow boto3 client subset the object-store adapter owns."""

    def head_bucket(self, *, Bucket: str) -> object:
        """Check that one bucket is reachable."""
        ...

    def create_bucket(self, *, Bucket: str) -> object:
        """Create one bucket."""
        ...

    def get_object(
        self, *, Bucket: str, Key: str, VersionId: str = ...
    ) -> _GetObjectOutput:
        """Read one object."""
        ...

    def put_object(
        self,
        *,
        Bucket: str,
        Key: str,
        Body: bytes,
        Metadata: dict[str, str],
        IfNoneMatch: str = ...,
        ContentMD5: str = ...,
    ) -> object:
        """Conditionally create one immutable object."""
        ...

    def create_multipart_upload(
        self, *, Bucket: str, Key: str, Metadata: dict[str, str]
    ) -> _CreatedUpload: ...

    def upload_part(
        self,
        *,
        Bucket: str,
        Key: str,
        UploadId: str,
        PartNumber: int,
        Body: bytes,
        ContentMD5: str,
    ) -> _UploadedPart: ...

    def complete_multipart_upload(
        self, *, Bucket: str, Key: str, UploadId: str, MultipartUpload: _MultipartUpload
    ) -> object: ...

    def abort_multipart_upload(
        self, *, Bucket: str, Key: str, UploadId: str
    ) -> object: ...

    def list_multipart_uploads(
        self, *, Bucket: str, Prefix: str, KeyMarker: str = "", UploadIdMarker: str = ""
    ) -> _ListUploadsOutput: ...

    def head_object(self, *, Bucket: str, Key: str) -> _HeadObjectOutput:
        """Read one object's metadata."""
        ...

    def delete_object(self, *, Bucket: str, Key: str, VersionId: str = ...) -> object:
        """Delete one object idempotently."""
        ...

    def get_bucket_versioning(self, *, Bucket: str) -> dict[str, str]: ...

    def list_object_versions(
        self,
        *,
        Bucket: str,
        Prefix: str,
        KeyMarker: str = "",
        VersionIdMarker: str = "",
    ) -> _ListVersionsOutput: ...

    def list_objects_v2(
        self, *, Bucket: str, Prefix: str, ContinuationToken: str = ""
    ) -> _ListObjectsOutput:
        """List one page beneath a key prefix."""
        ...

    def generate_presigned_url(
        self, ClientMethod: str, Params: dict[str, str], ExpiresIn: int
    ) -> str:
        """Sign one request locally; nothing is sent."""
        ...


class MinIOObjectStore:
    """Immutable E0 creation and mutable corpus operations in one S3 bucket."""

    def __init__(
        self,
        *,
        bucket: str,
        settings: MinIOSettings | None = None,
        client: _S3Client | None = None,
    ) -> None:
        """Bind one bucket to either an injected test client or the configured store."""
        if not bucket:
            raise ValueError("an S3 object store requires a non-empty bucket")
        if client is None and settings is None:
            raise ValueError("S3 settings are required when no client is injected")
        self._bucket = bucket
        self._client = client or _client(settings=cast("MinIOSettings", settings))

    def ensure_bucket(self) -> None:
        """Provision the configured bucket if it does not exist."""
        with _translate_transient_errors(operation="HeadBucket"):
            try:
                self._client.head_bucket(Bucket=self._bucket)
                return
            except ClientError as error:
                if _error_code(error=error) not in {"404", "NoSuchBucket", "NotFound"}:
                    raise
        with _translate_transient_errors(operation="CreateBucket"):
            try:
                self._client.create_bucket(Bucket=self._bucket)
            except ClientError as error:
                if _error_code(error=error) not in {
                    "BucketAlreadyExists",
                    "BucketAlreadyOwnedByYou",
                }:
                    raise

    def read_bytes(self, *, key: ObjectKey) -> bytes:
        """Read all bytes stored at one validated object key."""
        validated = _validated_key(key=key)
        with _translate_transient_errors(operation="GetObject"):
            try:
                response = self._client.get_object(Bucket=self._bucket, Key=validated)
            except ClientError as error:
                if _error_code(error=error) in {"404", "NoSuchKey", "NotFound"}:
                    raise FileNotFoundError(
                        f"object key {key.root!r} does not exist"
                    ) from error
                raise
        body = response["Body"]
        with (
            _closing_stream(body.close, operation="GetObject"),
            _translate_transient_errors(operation="GetObject"),
        ):
            content = body.read()
        record_object_transfer(bytes_read=len(content))
        return content

    def write_bytes(
        self, *, key: ObjectKey, content: bytes, storage_class: str
    ) -> None:
        """Create immutable bytes atomically, refusing an occupied key."""
        if storage_class not in {HOT, COLD}:
            raise ValueError("invalid storage class")
        metadata = {"storage-class": storage_class}
        validated = _validated_key(key=key)
        # Counted as sent: a put refused because the key exists still uploaded.
        record_object_transfer(bytes_written=len(content))
        with _translate_transient_errors(operation="PutObject"):
            try:
                self._client.put_object(
                    Bucket=self._bucket,
                    Key=validated,
                    Body=content,
                    IfNoneMatch="*",
                    Metadata=metadata,
                )
            except ClientError as error:
                code = _error_code(error=error)
                status = _http_status_code(error=error)
                if status == 412 and code in {"412", "PreconditionFailed"}:
                    raise ObjectAlreadyExistsError(
                        f"object key {key.root!r} is already occupied; objects are immutable"
                    ) from error
                # A concurrent delete can cause a 409 while the key is absent.
                if status == 409 and code == "409":
                    raise ObjectStoreUnavailableError(
                        operation="PutObject",
                        cause_type=type(error).__name__,
                        provider_code=code,
                        provider_status_code=status,
                    ) from error
                raise

    def storage_class_of(self, *, key: ObjectKey) -> str | None:
        """Return the routing class recorded in object metadata, when present."""
        validated = _validated_key(key=key)
        with _translate_transient_errors(operation="HeadObject"):
            response = self._client.head_object(Bucket=self._bucket, Key=validated)
        return response.get("Metadata", {}).get("storage-class")

    def replace_stream(
        self,
        *,
        key: ObjectKey,
        chunks: Iterable[bytes],
        storage_class: str,
        sha256: str | None = None,
        before_write: Callable[[], None] | None = None,
    ) -> None:
        """Replace only after normal input exhaustion; abort any failed multipart.

        One 8 MiB part is buffered, regardless of object size. A producer may
        raise at EOF on a size/hash mismatch to prevent publication. Part ETags
        are completion tokens, never interpreted as content hashes.
        """
        if storage_class not in {HOT, COLD}:
            raise ValueError("invalid storage class")
        name = _validated_key(key=key)
        metadata = {"storage-class": storage_class}
        if sha256 is not None:
            metadata["sha256"] = sha256
        guard = before_write or (lambda: None)
        upload_id: str | None = None
        parts: list[_CompletedPart] = []
        buffer = bytearray()
        source = iter(chunks)
        with _closing_stream(getattr(source, "close", None), operation="ReplaceStream"):
            try:
                for chunk in source:
                    view = memoryview(chunk)
                    while view:
                        count = min(_PART_SIZE - len(buffer), len(view))
                        buffer.extend(view[:count])
                        view = view[count:]
                        if len(buffer) == _PART_SIZE:
                            if upload_id is None:
                                guard()
                                with _translate_transient_errors(
                                    operation="CreateMultipartUpload"
                                ):
                                    upload_id = self._client.create_multipart_upload(
                                        Bucket=self._bucket, Key=name, Metadata=metadata
                                    )["UploadId"]
                            self._upload_part(
                                name=name,
                                upload_id=upload_id,
                                content=bytes(buffer),
                                parts=parts,
                                before_write=guard,
                            )
                            buffer.clear()
                if upload_id is None:
                    content = bytes(buffer)
                    guard()
                    record_object_transfer(bytes_written=len(buffer))
                    with _translate_transient_errors(operation="PutObject"):
                        self._client.put_object(
                            Bucket=self._bucket,
                            Key=name,
                            Body=content,
                            Metadata=metadata,
                            ContentMD5=_content_md5(content),
                        )
                    return
                if buffer:
                    self._upload_part(
                        name=name,
                        upload_id=upload_id,
                        content=bytes(buffer),
                        parts=parts,
                        before_write=guard,
                    )
                guard()
                with _translate_transient_errors(operation="CompleteMultipartUpload"):
                    self._client.complete_multipart_upload(
                        Bucket=self._bucket,
                        Key=name,
                        UploadId=upload_id,
                        MultipartUpload={"Parts": parts},
                    )
            except BaseException:
                if upload_id is not None:
                    self._abort_failed_upload(name=name, upload_id=upload_id)
                raise

    def _upload_part(
        self,
        *,
        name: str,
        upload_id: str,
        content: bytes,
        parts: list[_CompletedPart],
        before_write: Callable[[], None],
    ) -> None:
        """Send one bounded part, counting attempted network bytes as for E0."""
        if len(parts) == 10_000:
            raise ValueError("object exceeds the multipart part limit")
        before_write()
        record_object_transfer(bytes_written=len(content))
        with _translate_transient_errors(operation="UploadPart"):
            result = self._client.upload_part(
                Bucket=self._bucket,
                Key=name,
                UploadId=upload_id,
                PartNumber=len(parts) + 1,
                Body=content,
                ContentMD5=_content_md5(content),
            )
        parts.append({"PartNumber": len(parts) + 1, "ETag": result["ETag"]})

    def abort_uploads(
        self, *, prefix: str, before_write: Callable[[], None]
    ) -> ObjectPurgeEvidence:
        """Clean unfinished uploads under the caller's publication lock."""
        boundary = validate_object_path(prefix, prefix=True)
        try:
            for name, upload_id in self._iter_uploads(prefix=boundary):
                if matches_object_prefix(name, prefix=boundary):
                    before_write()
                    self._abort_upload(name=name, upload_id=upload_id)
        except _UploadListingNotImplemented:
            return ObjectPurgeEvidence(multipart_uploads="provider_managed")
        return ObjectPurgeEvidence(multipart_uploads="checked")

    def sha256_of(self, *, key: ObjectKey) -> str | None:
        """Read the publisher's expected digest; multipart ETags are not hashes."""
        validated = _validated_key(key=key)
        with _translate_transient_errors(operation="HeadObject"):
            try:
                response = self._client.head_object(Bucket=self._bucket, Key=validated)
            except ClientError as error:
                if _error_code(error=error) in {"404", "NoSuchKey", "NotFound"}:
                    return None
                raise
        return response.get("Metadata", {}).get("sha256")

    def delete(self, *, key: ObjectKey) -> None:
        """Idempotently remove one exact key, never its descendants."""
        validated = _validated_key(key=key)
        with _translate_transient_errors(operation="DeleteObject"):
            try:
                self._client.delete_object(Bucket=self._bucket, Key=validated)
            except ClientError as error:
                if _error_code(error=error) not in {"404", "NoSuchKey", "NotFound"}:
                    raise

    def iter_keys(self, *, prefix: str) -> Iterator[ObjectKey]:
        """Enumerate all pages of boundary-matching object names.

        A folder marker (see ``remove_empty_folder_markers``) is not an object.
        """
        for name in self._iter_listed(prefix=prefix):
            if not name.endswith("/"):
                yield ObjectKey(name)

    def remove_empty_folder_markers(
        self, *, prefix: str, before_write: Callable[[], None] | None = None
    ) -> None:
        """Delete the empty-folder markers below ``prefix``, deepest first.

        Some S3 gateways (mountable, SeaweedFS) keep a folder after its last
        object is deleted and list it as a key ending in "/", which no engine
        key can be. Deleting one can empty its parent, which the gateway then
        lists, so list again until none remain. A marker that survives its
        deletion raises rather than pass for an empty folder.
        """
        deleted: set[str] = set()
        while markers := sorted(
            (name for name in self._iter_listed(prefix=prefix) if name.endswith("/")),
            key=lambda name: (-name.count("/"), name),
        ):
            if deleted.issuperset(markers):
                raise RuntimeError(f"folder markers survived deletion: {markers!r}")
            for name in markers:
                validate_object_path(name, prefix=True)
                if before_write:
                    before_write()
                with _translate_transient_errors(operation="DeleteObject"):
                    try:
                        self._client.delete_object(Bucket=self._bucket, Key=name)
                    except ClientError as error:
                        if _error_code(error=error) not in {
                            "404",
                            "NoSuchKey",
                            "NotFound",
                        }:
                            raise
            deleted.update(markers)

    def _iter_listed(self, *, prefix: str) -> Iterator[str]:
        """Every listed name under the boundary, folder markers included."""
        boundary = validate_object_path(prefix, prefix=True)
        token = ""
        seen: set[str] = set()
        while True:
            with _translate_transient_errors(operation="ListObjectsV2"):
                page = (
                    self._client.list_objects_v2(
                        Bucket=self._bucket, Prefix=boundary, ContinuationToken=token
                    )
                    if token
                    else self._client.list_objects_v2(
                        Bucket=self._bucket, Prefix=boundary
                    )
                )
            for item in page.get("Contents", ()):
                if matches_object_prefix(item["Key"], prefix=boundary):
                    yield item["Key"]
            if not page.get("IsTruncated", False):
                return
            token = page.get("NextContinuationToken", "")
            if not token or token in seen:
                raise RuntimeError(
                    "incomplete or repeated object listing continuation token"
                )
            seen.add(token)

    def purge_objects(
        self,
        *,
        keys: tuple[ObjectKey, ...],
        prefixes: tuple[ObjectKey, ...],
        before_write: Callable[[], None] | None = None,
        keep: tuple[ObjectKey, ...] = (),
    ) -> int:
        """Delete exact keys/descendants; return how many objects were removed.

        The count covers current objects, retained versions and unfinished
        uploads, so a caller can tell erasure from absence. Empty-folder
        markers below a prefix are deleted too, but not counted. Only existing
        objects are deleted, so a versioned bucket gains no delete marker for
        an absent key. ``keep`` names exact keys (with their versions) that
        are never touched.
        """
        # Validate all destructive inputs before touching the store.
        kept = {_validated_key(key=key) for key in keep}
        exact = {_validated_key(key=key) for key in keys} - kept
        boundaries = tuple(validate_object_path(p.root, prefix=True) for p in prefixes)
        removed = 0
        for name in sorted(exact):
            if self._exists(normalized=name):
                if before_write:
                    before_write()
                self.delete(key=ObjectKey(name))
                removed += 1
        for boundary in boundaries:
            for key in self.iter_keys(prefix=boundary):
                if key.root in kept:
                    continue
                if before_write:
                    before_write()
                self.delete(key=key)
                removed += 1
            self.remove_empty_folder_markers(prefix=boundary, before_write=before_write)
        # Suspended versioning still retains source-bearing history. Never
        # confuse an empty current listing with erasure of those bytes.
        if self._has_versions():
            for name, version, holds_bytes in self._iter_versions(prefix=""):
                if name in kept:
                    continue
                if name in exact or any(
                    matches_object_prefix(name, prefix=boundary)
                    for boundary in boundaries
                ):
                    if before_write:
                        before_write()
                    with _translate_transient_errors(operation="DeleteObject"):
                        self._client.delete_object(
                            Bucket=self._bucket, Key=name, VersionId=version
                        )
                    # A delete marker or folder-marker version holds no bytes;
                    # counting it would keep a clean sweep looking dirty.
                    if holds_bytes and not name.endswith("/"):
                        removed += 1
        try:
            for name, upload_id in self._iter_uploads(prefix=""):
                if name in kept:
                    continue
                if name in exact or any(
                    matches_object_prefix(name, prefix=boundary)
                    for boundary in boundaries
                ):
                    if before_write:
                        before_write()
                    self._abort_upload(name=name, upload_id=upload_id)
                    removed += 1
        except _UploadListingNotImplemented:
            pass  # logged by _iter_uploads; the provider's cleanup policy applies
        return removed

    def verify_objects_purged(
        self, *, keys: tuple[ObjectKey, ...], prefixes: tuple[ObjectKey, ...]
    ) -> ObjectPurgeEvidence:
        """Verify object absence and report whether unfinished uploads were checked."""
        remaining: list[str] = []
        exact = {_validated_key(key=key) for key in keys}
        for key in keys:
            normalized = _validated_key(key=key)
            if self._exists(normalized=normalized):
                remaining.append(normalized)
        for prefix in prefixes:
            remaining.extend(self._iter_listed(prefix=prefix.root))
        boundaries = tuple(validate_object_path(p.root, prefix=True) for p in prefixes)
        if self._has_versions():
            for name, version, _ in self._iter_versions(prefix=""):
                if name in exact or any(
                    matches_object_prefix(name, prefix=boundary)
                    for boundary in boundaries
                ):
                    remaining.append(f"version:{name}:{version}")
        evidence = ObjectPurgeEvidence(multipart_uploads="checked")
        try:
            for name, _ in self._iter_uploads(prefix=""):
                if name in exact or any(
                    matches_object_prefix(name, prefix=boundary)
                    for boundary in boundaries
                ):
                    remaining.append(f"multipart:{name}")
        except _UploadListingNotImplemented:
            evidence = ObjectPurgeEvidence(multipart_uploads="provider_managed")
        if remaining:
            raise RuntimeError(
                f"object purge verification found: {sorted(remaining)!r}"
            )
        return evidence

    def purge_retained_versions_containing(
        self, *, keys: tuple[ObjectKey, ...], needle: bytes
    ) -> int:
        """Delete non-current versions of exact keys whose bytes contain ``needle``."""
        if not keys or not self._has_versions():
            return 0
        names = {_validated_key(key=key) for key in keys}
        removed = 0
        for name in sorted(names):
            for item in self._iter_version_items(prefix=name):
                if item["Key"] != name or item.get("IsLatest", False):
                    continue
                with _translate_transient_errors(operation="GetObject"):
                    body = self._client.get_object(
                        Bucket=self._bucket, Key=name, VersionId=item["VersionId"]
                    )["Body"]
                with (
                    _closing_stream(body.close, operation="GetObject"),
                    _translate_transient_errors(operation="GetObject"),
                ):
                    found = needle in body.read()
                if found:
                    with _translate_transient_errors(operation="DeleteObject"):
                        self._client.delete_object(
                            Bucket=self._bucket, Key=name, VersionId=item["VersionId"]
                        )
                    removed += 1
        return removed

    def iter_purge_keys(self) -> Iterator[ObjectKey]:
        """Include retained keys and uploads that no published object exposes.

        Folder markers are listed too, so a folder left only as a marker is
        still found by name (a corpus folder by its document suffix).
        """
        yield from (ObjectKey(name) for name in self._iter_listed(prefix=""))
        if self._has_versions():
            for name, _, _ in self._iter_versions(prefix=""):
                yield ObjectKey(name)
        try:
            for name, _ in self._iter_uploads(prefix=""):
                yield ObjectKey(name)
        except _UploadListingNotImplemented:
            pass  # purge/verification return provider_managed evidence as usual

    def _has_versions(self) -> bool:
        """Fail closed on an unknown bucket policy; no unsupported-listing waiver.

        A provider that does not implement the versioning subresource at all
        (mountable answers 501) serves no object versions to erase.
        """
        with _translate_transient_errors(operation="GetBucketVersioning"):
            try:
                status = self._client.get_bucket_versioning(Bucket=self._bucket).get(
                    "Status"
                )
            except ClientError as error:
                if not _not_implemented(error=error):
                    raise
                return False
        return status in {"Enabled", "Suspended"}

    def _iter_versions(self, *, prefix: str) -> Iterator[tuple[str, str, bool]]:
        """Every version and delete marker: (key, version id, holds bytes)."""
        for page in self._iter_version_pages(prefix=prefix):
            for item in page.get("Versions", ()):
                yield item["Key"], item["VersionId"], True
            for item in page.get("DeleteMarkers", ()):
                yield item["Key"], item["VersionId"], False

    def _iter_version_items(self, *, prefix: str) -> Iterator[_ObjectVersion]:
        """Every object version, all pages."""
        for page in self._iter_version_pages(prefix=prefix):
            yield from page.get("Versions", ())

    def _iter_version_pages(self, *, prefix: str) -> Iterator[_ListVersionsOutput]:
        """Every page of the version listing, refusing a broken continuation."""
        key_marker = version_marker = ""
        seen: set[tuple[str, str]] = set()
        while True:
            with _translate_transient_errors(operation="ListObjectVersions"):
                page = self._client.list_object_versions(
                    Bucket=self._bucket,
                    Prefix=prefix,
                    KeyMarker=key_marker,
                    VersionIdMarker=version_marker,
                )
            yield page
            if not page.get("IsTruncated", False):
                return
            key_marker = page.get("NextKeyMarker", "")
            version_marker = page.get("NextVersionIdMarker", "")
            marker = (key_marker, version_marker)
            if not key_marker or not version_marker or marker in seen:
                raise RuntimeError(
                    "incomplete or repeated version listing continuation token"
                )
            seen.add(marker)

    def iter_bytes(self, *, key: ObjectKey, chunk_size: int) -> Iterator[bytes]:
        """Stream one object's body, at most ``chunk_size`` bytes at a time."""
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive")
        validated = _validated_key(key=key)
        with _translate_transient_errors(operation="GetObject"):
            try:
                response = self._client.get_object(Bucket=self._bucket, Key=validated)
            except ClientError as error:
                if _error_code(error=error) in {"404", "NoSuchKey", "NotFound"}:
                    raise FileNotFoundError(
                        f"object key {key.root!r} does not exist"
                    ) from error
                raise
        body = response["Body"]
        with _closing_stream(body.close, operation="GetObject"):
            while True:
                with _translate_transient_errors(operation="GetObject"):
                    chunk = body.read(chunk_size)
                if not chunk:
                    break
                record_object_transfer(bytes_read=len(chunk))
                try:
                    yield chunk
                except GeneratorExit:
                    # The consumer closed the iterator before exhausting it.
                    return

    def presign_get(self, *, key: ObjectKey, ttl_s: int) -> str:
        """A SigV4 query-signed ``GET`` URL for one object, valid ``ttl_s`` seconds."""
        if ttl_s <= 0:
            raise ValueError("a pre-signed URL needs a positive lifetime")
        return self._client.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": self._bucket, "Key": _validated_key(key=key)},
            ExpiresIn=ttl_s,
        )

    def keys_under(self, *, prefix: ObjectKey) -> tuple[str, ...]:
        """Every key at or below ``prefix`` (prefix-boundary safe)."""
        return tuple(key.root for key in self.iter_keys(prefix=prefix.root))

    def capture_store_identity(self) -> str:
        """Identify the actual store bound by this ordinary S3 reader."""
        return self._bucket

    def iter_capture_key_candidates(self) -> Iterator[str]:
        """Stream names only; D63 original provider evidence owns membership/T.

        A current listing never proves historical absence, bytes or versions.
        The engine matches candidate hashes to the qualified provider-at-T set;
        missing original items make capture unavailable, never zero.
        """
        for key in self.iter_keys(prefix=""):
            yield key.root

    def _exists(self, *, normalized: str) -> bool:
        """Return whether one exact object exists, propagating non-absence errors."""
        with _translate_transient_errors(operation="HeadObject"):
            try:
                self._client.head_object(Bucket=self._bucket, Key=normalized)
                return True
            except ClientError as error:
                if _error_code(error=error) in {"404", "NoSuchKey", "NotFound"}:
                    return False
                raise

    def _abort_upload(self, *, name: str, upload_id: str) -> None:
        """Absence is success; every other cleanup failure stays visible."""
        with _translate_transient_errors(operation="AbortMultipartUpload"):
            try:
                self._client.abort_multipart_upload(
                    Bucket=self._bucket, Key=name, UploadId=upload_id
                )
            except ClientError as error:
                if _error_code(error=error) != "NoSuchUpload":
                    raise

    def _abort_failed_upload(self, *, name: str, upload_id: str) -> None:
        """Report a cleanup failure while the original error is unwinding."""
        try:
            self._abort_upload(name=name, upload_id=upload_id)
        except Exception as error:  # noqa: BLE001 — preserve the primary failure
            code, status = _s3_failure_code_and_status(error)
            _logger.error(
                "Multipart upload abort failed.",
                extra={
                    "error_code": "object_store_multipart_abort_failed",
                    "exception_type": type(error).__name__,
                    "operation": "AbortMultipartUpload",
                    "provider_code": code,
                    "provider_status_code": status,
                },
            )

    def _iter_uploads(self, *, prefix: str) -> Iterator[tuple[str, str]]:
        """Page through abandoned uploads, including several uploads for one key."""
        key_marker = upload_marker = ""
        seen: set[tuple[str, str]] = set()
        while True:
            with _translate_transient_errors(operation="ListMultipartUploads"):
                try:
                    page = self._client.list_multipart_uploads(
                        Bucket=self._bucket,
                        Prefix=prefix,
                        KeyMarker=key_marker,
                        UploadIdMarker=upload_marker,
                    )
                except ClientError as error:
                    if not _not_implemented(error=error):
                        raise
                    # Mountable sweeps its own abandoned uploads. Existing callers
                    # may ignore returned evidence, so keep this limitation in logs too.
                    _logger.warning(
                        "ListMultipartUploads is not implemented for bucket %s; "
                        "unfinished uploads were not checked; cleanup is provider-managed",
                        self._bucket,
                    )
                    raise _UploadListingNotImplemented from error
            for upload in page.get("Uploads", ()):
                yield upload["Key"], upload["UploadId"]
            if not page.get("IsTruncated", False):
                return
            key_marker = page.get("NextKeyMarker", "")
            upload_marker = page.get("NextUploadIdMarker", "")
            marker = (key_marker, upload_marker)
            if not key_marker or not upload_marker or marker in seen:
                raise RuntimeError(
                    "incomplete or repeated multipart listing continuation token"
                )
            seen.add(marker)


# botocore keeps 10 pooled connections by default, fewer than one `llm` worker's
# default 20 tasks in flight (D146); excess requests would open and discard
# connections. 50 leaves headroom for API request threads sharing the client.
_MAX_POOL_CONNECTIONS = 50
_PART_SIZE = 8 * 1024 * 1024


def _client(*, settings: MinIOSettings) -> _S3Client:
    """Construct the path-style S3 client the bundled store supports."""
    client = boto3.client(
        "s3",
        endpoint_url=settings.endpoint_url,
        aws_access_key_id=settings.access_key.get_secret_value(),
        aws_secret_access_key=settings.secret_key.get_secret_value(),
        region_name=settings.region,
        config=Config(
            signature_version="s3v4",
            connect_timeout=settings.connect_timeout_s,
            read_timeout=settings.read_timeout_s,
            retries={"total_max_attempts": 1},
            s3={"addressing_style": "path"},
            max_pool_connections=_MAX_POOL_CONNECTIONS,
            request_checksum_calculation="when_required",
        ),
    )
    client.meta.events.register("before-call.s3", _disable_region_redirect)
    return cast("_S3Client", client)


def _disable_region_redirect(*, context: dict[str, object], **_: object) -> None:
    """Keep requests on the configured endpoint and signing region."""
    # S3RegionRedirectorv2 in botocore 1.43.53 annotates this context during
    # parameter build and skips its separate retry handler when the flag is true.
    redirect = context.get("s3_redirect")
    if not isinstance(redirect, dict):
        raise RuntimeError("botocore did not provide the expected S3 redirect context")
    redirect["redirected"] = True


def _validated_key(*, key: ObjectKey) -> str:
    """Reject absolute and parent-traversal keys for local/S3 parity."""
    return validate_object_path(key.root)


def _content_md5(content: bytes) -> str:
    """Portable S3/XML transport checksum; not an object identity or ETag."""
    return b64encode(md5(content, usedforsecurity=False).digest()).decode("ascii")


def _error_code(*, error: ClientError) -> str:
    """Return the provider's stable error code without trimming the exception."""
    return str(error.response.get("Error", {}).get("Code", ""))


def _http_status_code(*, error: ClientError) -> int | None:
    """Return the upstream integer HTTP status code from botocore metadata."""
    raw = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


_NOT_IMPLEMENTED_CODES = frozenset({"NotImplemented", "501"})


def _not_implemented(*, error: ClientError) -> bool:
    """Whether the provider does not serve this operation at all (HTTP 501)."""
    return (
        _error_code(error=error) in _NOT_IMPLEMENTED_CODES
        or _http_status_code(error=error) == 501
    )


_TRANSIENT_HTTP_STATUS_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})
# S3 error codes for bucket, object and multipart operations, including
# signing and endpoint refusals. https://docs.aws.amazon.com/AmazonS3/latest/developerguide/ErrorResponses.html
# Includes the bundled SeaweedFS checksum and SSE-KMS spellings:
# https://github.com/seaweedfs/seaweedfs/blob/4.44/weed/s3api/s3err/s3api_errors.go#L518-L522
# https://github.com/seaweedfs/seaweedfs/blob/4.44/weed/s3api/s3err/s3api_errors.go#L629-L648
_PERMANENT_PROVIDER_CODES: frozenset[str] = frozenset(
    {
        "AccessDenied",
        "AccessControlListNotSupported",
        "AccountProblem",
        "AllAccessDisabled",
        "AmbiguousGrantByEmailAddress",
        "AuthorizationHeaderMalformed",
        "AuthorizationQueryParametersError",
        "BadDigest",
        "BadRequest",
        "BucketAlreadyExists",
        "BucketAlreadyOwnedByYou",
        "CredentialsNotSupported",
        "EndpointNotFound",
        "EntityTooLarge",
        "EntityTooSmall",
        "ExpiredToken",
        "IllegalLocationConstraintException",
        "IncompleteBody",
        "IncorrectEndpoint",
        "InvalidAccessKeyId",
        "InvalidAccessPoint",
        "InvalidAccessPointAliasError",
        "InvalidAddressingHeader",
        "InvalidArgument",
        "InvalidBucketAclWithObjectOwnership",
        "InvalidBucketName",
        "InvalidBucketOwnerAWSAccountID",
        "InvalidBucketState",
        "InvalidCiphertext",
        "InvalidDigest",
        "InvalidEncryptionAlgorithmError",
        "InvalidHostHeader",
        "InvalidHttpMethod",
        "InvalidLocationConstraint",
        "InvalidObjectState",
        "InvalidPart",
        "InvalidPartOrder",
        "InvalidPayer",
        "InvalidRange",
        "InvalidRequest",
        "InvalidSecurity",
        "InvalidSessionException",
        "InvalidSignature",
        "InvalidStorageClass",
        "InvalidTag",
        "InvalidToken",
        "InvalidURI",
        "KMS.AccessDeniedException",
        "KMS.DisabledException",
        "KMS.InvalidKeyUsageException",
        "KMS.KMSInvalidStateException",
        "KMS.NotFoundException",
        "KMSAccessDeniedException",
        "KMSKeyDisabledException",
        "KMSKeyNotFoundException",
        "KeyTooLongError",
        "MalformedACLError",
        "MalformedXML",
        "MaxMessageLengthExceeded",
        "MetadataTooLarge",
        "MethodNotAllowed",
        "MissingAuthenticationToken",
        "MissingContentLength",
        "MissingRequestBodyError",
        "MissingSecurityHeader",
        "NoSuchAccessPoint",
        "NoSuchBucket",
        "NoSuchKey",
        "NoSuchObjectLockConfiguration",
        "NoSuchPart",
        "NoSuchUpload",
        "NoSuchVersion",
        "NotFound",
        "NotModified",
        "NotSignedUp",
        "ObjectLockConfigurationNotFoundError",
        "PermanentRedirect",
        "PermanentRedirectControlError",
        "PreconditionFailed",
        "Redirect",
        "RequestHeaderSectionTooLarge",
        "RequestTimeTooSkewed",
        "ServerSideEncryptionConfigurationNotFoundError",
        "SignatureDoesNotMatch",
        "TagPolicyException",
        "TemporaryRedirect",
        "TokenCodeInvalidError",
        "TokenRefreshRequired",
        "TooManyBuckets",
        "UnauthorizedAccessError",
        "UnexpectedContent",
        "UnexpectedIPError",
        "UnresolvableGrantByEmailAddress",
        "UnsupportedArgument",
        "UnsupportedSignature",
        "XAmzContentChecksumMismatch",
        "XAmzContentSHA256Mismatch",
        "XMinioEncryptionError",
        "301",
        "304",
        "307",
        "400",
        "401",
        "403",
        "404",
        "405",
        "407",
        "411",
        "412",
        "413",
        "416",
    }
)
_TRANSIENT_PROVIDER_CODES: frozenset[str] = frozenset(
    {
        "InternalError",
        "ServiceUnavailable",
        "SlowDown",
        "RequestTimeout",
        "RequestTimeoutException",
        "PriorRequestNotComplete",
        "RequestThrottled",
        "Throttling",
        "ThrottlingException",
        "TooManyRequestsException",
        "BandwidthLimitExceeded",
        "ConditionalRequestConflict",
        "OperationAborted",
        "408",
        "429",
        "500",
        "502",
        "503",
        "504",
    }
)
# Concrete transient subclasses only (never botocore.exceptions.ConnectionError)
# so permanent TLS failures (SSLError) stay excluded from translation.
_TRANSIENT_BOTOCORE_ERRORS: tuple[type[Exception], ...] = (
    EndpointConnectionError,
    ConnectTimeoutError,
    ProxyConnectionError,
    ReadTimeoutError,
    ConnectionClosedError,
    ResponseStreamingError,
    IncompleteReadError,
)


def _transient_client_error(
    *, error: ClientError, operation: str
) -> ObjectStoreUnavailableError | None:
    """Return ``ObjectStoreUnavailableError`` for transient S3 errors, else ``None``."""
    if _not_implemented(error=error):
        return None
    code = _error_code(error=error)
    # Botocore uses HTTP 500 for an error embedded in a successful response.
    # Known S3 refusal codes take precedence over that status.
    if code in _PERMANENT_PROVIDER_CODES:
        return None
    status = _http_status_code(error=error)
    allowlisted = code if code in _TRANSIENT_PROVIDER_CODES else None
    if (
        status is not None and status in _TRANSIENT_HTTP_STATUS_CODES
    ) or allowlisted is not None:
        return ObjectStoreUnavailableError(
            operation=operation,
            cause_type=type(error).__name__,
            provider_code=allowlisted,
            provider_status_code=status,
        )
    return None


def _s3_failure_code_and_status(error: BaseException) -> tuple[str | None, int | None]:
    """Return secondary-failure fields that cannot carry provider text."""
    if isinstance(error, ObjectStoreUnavailableError):
        return error.provider_code, error.provider_status_code
    if isinstance(error, ClientError):
        raw_code = _error_code(error=error)
        code = (
            raw_code
            if raw_code in _PERMANENT_PROVIDER_CODES
            or raw_code in _TRANSIENT_PROVIDER_CODES
            or raw_code in _NOT_IMPLEMENTED_CODES
            else None
        )
        return code, _http_status_code(error=error)
    return None, None


@contextmanager
def _closing_stream(
    close: Callable[[], None] | None, *, operation: str
) -> Iterator[None]:
    """Close a stream and preserve any failure already unwinding."""
    if close is None:
        yield
        return
    try:
        yield
    except BaseException:
        try:
            close()
        except Exception as error:  # noqa: BLE001 — preserve the primary failure
            code, status = _s3_failure_code_and_status(error)
            _logger.error(
                "Object-store stream close failed.",
                extra={
                    "error_code": "object_store_stream_close_failed",
                    "exception_type": type(error).__name__,
                    "operation": operation,
                    "provider_code": code,
                    "provider_status_code": status,
                },
            )
        raise
    else:
        close()


def _permanent_proxy_failure(*, error: ProxyConnectionError) -> bool:
    """Recognize proxy configuration refusals inside botocore's wrapper."""
    proxy_error = error.kwargs.get("error")
    if not isinstance(proxy_error, ProxyError):
        return False
    reason = proxy_error.original_error
    if isinstance(reason, Urllib3SSLError):
        return True
    if isinstance(reason, OSError):
        # http.client exposes the CONNECT status only through this OSError text.
        prefix, _, detail = str(reason).partition(": ")
        status = detail.partition(" ")[0]
        return prefix == "Tunnel connection failed" and (
            re.fullmatch(r"3[0-9]{2}", status) is not None
            or status in {"400", "401", "403", "404", "405", "407", "501"}
        )
    return False


@contextmanager
def _translate_transient_errors(*, operation: str) -> Iterator[None]:
    """Map transient S3/botocore failures to ``ObjectStoreUnavailableError`` (D165)."""
    try:
        yield
    except ClientError as error:
        translated = _transient_client_error(error=error, operation=operation)
        if translated is not None:
            raise translated from error
        raise
    except _TRANSIENT_BOTOCORE_ERRORS as error:
        if isinstance(error, ProxyConnectionError) and _permanent_proxy_failure(
            error=error
        ):
            raise
        raise ObjectStoreUnavailableError(
            operation=operation, cause_type=type(error).__name__
        ) from error
