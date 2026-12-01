# Transient object-store unavailability (D165)

**Status:** accepted; implemented.
**Date:** 2026-11-29
**Decision log:** [**D165**](../../decisions.md#d165-classify-transient-object-store-failures-as-objectstoreunavailableerror)
**Amends:** [Error reporting contract (D158)](error_reporting_contract_design.md), [E0 files & corpus filesystem (§5, §6.5)](e0_files_design.md), [TypeScript client (§4)](typescript_client_design.md)

**Problem in plain language.** On 2026-11-28 at 08:30:30 UTC (release `v0.22.6` on `remember.dev`), a transient S3 error during an unchanged-document ingest produced an unhandled HTTP `500`. The sanitized log lacked a provider error code, and repeating the ingest succeeded as a no-op. Workers also treated raw S3 transport errors as ordinary failures and could exhaust their attempts on short backoff during a storage outage.

The S3-compatible adapter [`MinIOObjectStore`](../../src/rememberstack/adapters/selfhost/minio.py) classifies provider failures at the storage boundary. `ObjectStoreUnavailableError` gives HTTP callers a retryable `503`, workers dependency-outage backoff, and operators content-free diagnostics under D158. A request to the configured endpoint makes at most one send. This keeps the caller's lock or claim check adjacent to the mutation it authorizes.

---

## 1. Transient vs. permanent provider failure taxonomy

`MinIOObjectStore` is the engine's sole `boto3`/`botocore` adapter. It issues 14 network S3 operations (`head_bucket`, `create_bucket`, `get_object`, `put_object`, `create_multipart_upload`, `upload_part`, `complete_multipart_upload`, `abort_multipart_upload`, `list_multipart_uploads`, `head_object`, `delete_object`, `get_bucket_versioning`, `list_object_versions`, `list_objects_v2`) plus `StreamingBody.read()` on `get_object` responses (`read_bytes`, `iter_bytes`, `purge_retained_versions_containing`), and one local-only call (`generate_presigned_url`, no network I/O).

Every network S3 call and every `StreamingBody.read()` call in `MinIOObjectStore` evaluates failures in strict precedence order:

1. **Method-specific semantic handling runs first.**
   - `write_bytes` sends `PutObject` with `IfNoneMatch="*"`. HTTP `412` with `PreconditionFailed` or the numeric code `"412"` proves the existence precondition failed and raises `ObjectAlreadyExistsError`. A bodyless `409` (numeric code `"409"`) on this conditional write raises `ObjectStoreUnavailableError`. A concurrent delete can cause a `409` while the object is absent. E0 must retry the write before registering a version that refers to those bytes. [S3 conditional write behavior](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html)
   - Absence codes (`404`, `NoSuchKey`, `NotFound`) on `read_bytes` / `iter_bytes` → `FileNotFoundError`; on `sha256_of` → `None`; on `_exists` → `False`; on `delete` / `remove_empty_folder_markers` → idempotent success; `404`/`NoSuchBucket`/`NotFound` on `ensure_bucket`'s `head_bucket` → `create_bucket`; `BucketAlreadyExists`/`BucketAlreadyOwnedByYou` on `create_bucket` → success; `NoSuchUpload` on `_abort_upload` → success.
   - Unsupported subresources (`NotImplemented`, `"501"`, HTTP `501`) yield `False` on `get_bucket_versioning` and log a warning and yield `provider_managed` evidence on multipart listing.
2. **Known permanent provider codes take precedence over HTTP status.** HTTP `501` or `NotImplemented` outside the subresource exceptions above propagates as a capability failure. Other permanent codes include:
   - Authentication and permissions, such as `AccessDenied`, `InvalidAccessKeyId`, `SignatureDoesNotMatch`, `ExpiredToken`, `AccountProblem`, and `AllAccessDisabled`.
   - Endpoint or region configuration, such as `AuthorizationHeaderMalformed`, `PermanentRedirect`, `IncorrectEndpoint`, and `IllegalLocationConstraintException`.
   - Bucket, key, size, request, and integrity errors, such as `NoSuchBucket`, `NoSuchKey`, `InvalidArgument`, `InvalidRequest`, `MalformedXML`, `BadDigest`, `InvalidDigest`, `EntityTooLarge`, `KeyTooLongError`, `MethodNotAllowed`, and `InvalidBucketName`.
     MinIO's `XAmzContentChecksumMismatch` and `XAmzContentSHA256Mismatch` are also permanent. [MinIO error definitions](https://github.com/minio/minio/blob/master/cmd/api-errors.go#L1264-L1274)
   - Encryption key and configuration refusals, such as `KMS.DisabledException`, `KMS.InvalidKeyUsageException`, `KMS.KMSInvalidStateException`, `KMS.NotFoundException`, and `InvalidEncryptionAlgorithmError`. [S3 error codes](https://docs.aws.amazon.com/AmazonS3/latest/developerguide/ErrorResponses.html)
     The bundled SeaweedFS also emits `KMSKeyNotFoundException`, `KMSAccessDeniedException`, `KMSKeyDisabledException`, and `InvalidCiphertext`. [SeaweedFS 4.44 error codes](https://github.com/seaweedfs/seaweedfs/blob/4.44/weed/s3api/s3err/s3api_errors.go#L629-L648)
     MinIO emits `XMinioEncryptionError` for encryption refusals. [MinIO error mapping](https://github.com/minio/minio/blob/master/cmd/api-errors.go#L2517-L2522)
   - Multipart completion errors such as `InvalidPart`, `InvalidPartOrder`, `NoSuchUpload`, and `EntityTooSmall`. The provider can start a completion response with HTTP `200` and send an XML error in the body. Botocore 1.43.53 reports the embedded error as a `ClientError` with HTTP `500`. The named code determines whether the caller can retry. [S3 CompleteMultipartUpload](https://docs.aws.amazon.com/AmazonS3/latest/API/API_CompleteMultipartUpload.html)
3. **Transient `ClientError` raises `ObjectStoreUnavailableError(...) from error`.** The transient provider codes are
   `InternalError`, `ServiceUnavailable`, `SlowDown`, `RequestTimeout`, `RequestTimeoutException`, `PriorRequestNotComplete`, `RequestThrottled`, `Throttling`, `ThrottlingException`, `TooManyRequestsException`, `BandwidthLimitExceeded`, the conditional conflicts `ConditionalRequestConflict` and `OperationAborted`, and numeric strings `"408"`, `"429"`, `"500"`, `"502"`, `"503"`, `"504"` (used, for example, on a bodyless HEAD). For unknown codes, HTTP status `408`, `429`, `500`, `502`, `503`, or `504` is the fallback. Other `ClientError` values propagate unchanged.
4. **Transport and stream failures.** `EndpointConnectionError`, `ConnectTimeoutError`, `ReadTimeoutError`, `ConnectionClosedError`, `ResponseStreamingError`, and `IncompleteReadError` are transient. `ProxyConnectionError` is transient for a connection failure or transient CONNECT response such as `503`. A proxy TLS error, any explicit CONNECT redirect (`3xx`), or a known CONNECT refusal (`400`, `401`, `403`, `404`, `405`, `407`, `501`) propagates unchanged. Botocore wraps urllib3's `ProxyError`, which retains the original TLS error or the CONNECT status in the HTTP client's tunnel error. A `302` can require proxy sign-in and `407` requires proxy credentials before the request can reach the store. [Botocore 1.43.53 HTTP session](https://github.com/boto/botocore/blob/1.43.53/botocore/httpsession.py)
5. **Other failures propagate unchanged.** These include credentials, TLS and configuration errors (`NoCredentialsError`, `PartialCredentialsError`, `CredentialRetrievalError`, `SSLError`, `ParamValidationError`, `InvalidRegionError`, `EndpointResolutionError`), local validation and integrity errors, broken pagination, and exceptions raised by a caller's `before_write` lock or claim guard.

**Local filesystem adapter (`LocalFSObjectStore`).** [`src/rememberstack/adapters/selfhost/object_store.py`](../../src/rememberstack/adapters/selfhost/object_store.py) is a development/local-disk adapter; local `OSError` faults (full disk, bad permissions, read-only mount) are host defects rather than transient remote store outages and stay unchanged.

---

## 2. Port-level typed error (`ObjectStoreUnavailableError`)

Define `ObjectStoreUnavailableError` in [`src/rememberstack/model/object_store.py`](../../src/rememberstack/model/object_store.py) beside `ObjectAlreadyExistsError` and `ObjectKeyEscapesRootError`, and re-export it from `rememberstack.model` only — not from `rememberstack.ports.object_store` (matching `ObjectAlreadyExistsError` and `ObjectKeyEscapesRootError`, and satisfying `.importlinter`'s layer contracts so `ports`, `adapters`, `spine`, `workers`, `surfaces`, and `profiles` all share one type without importing `adapters`).

Contract:
- **Base class:** Direct subclass of `Exception` (`class ObjectStoreUnavailableError(Exception):`), like `ObjectAlreadyExistsError` and `ObjectKeyEscapesRootError` — **never** `OSError`, `ConnectionError`, `TimeoutError`, `ValueError`, or `RuntimeError`. A wrong base would hijack MCP `map_error` (`(ConnectionError, TimeoutError)` → `transport_error`, `ValueError` → `invalid_arguments`), match existing `except OSError` handlers in converters and clients, trigger `e0._STORED_REFUSALS` (`(ValueError, DocumentForgottenError)`), or pull the class into `test_error_contract.FAILURE_CLASSES` subclass expansion.
- **Fixed message (D158 Rule 4):** `"object store temporarily unavailable"`. Never interpolate `str(error)`, bucket names, object keys, endpoint URLs, or provider response bodies.
- **Chained cause:** The adapter raises with `raise ObjectStoreUnavailableError(...) from error` so Python's `__cause__` preserves the provider or transport exception for local debugging. Workers persist and export the metadata below. In-process archive and unarchive carry those fields into a new error of the same type and raise it after leaving the provider exception's catch block.
- **Content-free diagnostic attributes (D158 Rule 4):**
  - `code: ClassVar[str] = "object_store_unavailable"` (stable D158 Rule 3 literal).
  - `operation: str` — fixed S3 operation literal (e.g. `"PutObject"`, `"GetObject"`, `"HeadObject"`, `"ListObjectsV2"`, `"UploadPart"`, `"CompleteMultipartUpload"`, `"DeleteObject"`).
  - `cause_type: str` — `type(error).__name__` (e.g. `"ClientError"`, `"ReadTimeoutError"`, `"EndpointConnectionError"`).
  - `provider_code: str | None = None` — recorded for §1's closed transient allowlist and the numeric conditional PUT code `"409"`. Unknown gateway codes are omitted.
  - `provider_status_code: int | None = None` — upstream S3 provider's integer HTTP status code from `ResponseMetadata.HTTPStatusCode` when present (e.g. `503`, `500`, `429`), else `None`. Named `provider_status_code` (not `status_code`) so it is never confused with RememberStack's own `503` response status and cannot collide with MCP `map_error`'s `status_code` duck typing ([`_errors.py:163-165`](../../src/remember/mcp_tools/_errors.py#L163-L165)).

Because every attribute is a fixed literal, a class name, a closed-allowlist code, or an integer, metadata-only log forwarders capture *which* operation and transient error occurred (closing the blind spot from the 2026-11-28 incident) without risking customer-content echo.

---

## 3. Adapter retry policy (writes and reads)

The single S3 client sets `retries={"total_max_attempts": 1}` and disables S3 region redirects via a `before-call.s3` event. Botocore 1.43.53's region redirector can otherwise resend a request independently of the retry limit. The event marks the request as ineligible for a region redirect before botocore sends it. Every request stays on the configured endpoint and region. [Boto3 event hooks](https://docs.aws.amazon.com/boto3/latest/guide/events.html), [botocore 1.43.53 region redirector](https://github.com/boto/botocore/blob/1.43.53/botocore/utils.py#L1734-L1790)

- **Writes:** One send per guarded PUT, multipart mutation, or deletion ensures a lost advisory lock or live claim cannot authorize a second send. Callers control when to try the operation again. [E0 §6.5](e0_files_design.md#65-incremental-work-publication-order-and-reader-observations)
- **Multipart cleanup:** After a part, guard, completion, or source stream fails, the adapter attempts to abort its own upload ID and re-raises the original exception. A failed abort records `object_store_multipart_abort_failed` at ERROR with the exception class, operation and any allowlisted provider code and HTTP status. The record carries no object key, upload ID, provider message, or traceback. Standalone aborts during reconciliation or erasure still surface failures to their caller.
- **Stream close:** If closing an upload source or download body fails during another failure, the adapter emits `object_store_stream_close_failed` with the same safe fields and raises the primary failure. A close failure by itself reaches the caller.
- **Local corpus copies:** A local destination preserves the primary copy error when closing its source, closing its temporary file, or unlinking that file also fails (`local_object_cleanup_failed`). If closing the raw or artifact iterator also fails, the corpus worker preserves the read error and emits `corpus_source_close_failed`. Both codes identify the cleanup step using metadata. [D158 boundary table](error_reporting_contract_design.md#21-boundaries-the-engine-logs-at)
- **Reads (`GET`/`HEAD`/`LIST` — evaluated and deliberately kept at 1 attempt):**
  - *Single client and pool:* Adding read-only retries would require either a second `boto3` client (doubling the 50-connection urllib3 pool per bucket — 300 sockets instead of 150 across `raw`, `artifacts`, `corpusfs`) or a custom adapter retry loop that could accidentally wrap a mutation.
  - *Existing retry boundaries:* Every engine worker already retries through `WorkLedger` with staggered dependency backoff (§5); every HTTP route answers retryable `503` (§4).
  - *Streaming limit:* `iter_bytes` yields chunks to callers as they arrive; once the first chunk is yielded, botocore cannot transparently retry a mid-stream `ResponseStreamingError` or `IncompleteReadError`.
- **Documented non-goal / adoption trigger:** Bounded adapter-level retries on non-streaming `GET`/`HEAD` reads are a deliberate non-goal. The adoption trigger is production telemetry showing frequent transient read blips causing avoidable worker requeues during large `publish_corpus` or `reconcile` runs; if met, bounded retries for non-streaming reads only (never writes, never after the first yielded chunk) can be added inside `MinIOObjectStore` behind the same `ObjectStoreUnavailableError` contract without changing any port or caller.

---

## 4. HTTP API, SDK, and MCP handling

### 4.1 HTTP API (`src/rememberstack/surfaces/http_api.py`)

Register an application-wide `@app.exception_handler(ObjectStoreUnavailableError)` directly beside `@app.exception_handler(ProviderCallError)` ([`http_api.py:805-818`](../../src/rememberstack/surfaces/http_api.py#L805-L818)) so every route that touches any object store — `POST /ingest`, `PUT /documents/{doc_id}/versions/{version_id}/references`, `POST /documents/{doc_id}/archive`, `POST /documents/{doc_id}/unarchive`, and any future object-backed route — answers consistently:

- **HTTP status:** `503 Service Unavailable`.
- **Response body (public structured error envelope):**
  ```json
  {
    "detail": {
      "code": "object_store_unavailable",
      "message": "object store temporarily unavailable",
      "retryable": true
    }
  }
  ```
  This matches the structured `{"detail": {"code", "message", "retryable"}}` envelope already parsed by the Python and TypeScript clients (matching `/query/*` and `/readiness` structured errors while keeping the `ProviderCallError` handler untouched).
- **Logging (D158 Rules 1, 3, and 4):** Log **exactly once** at `ERROR` on `http_api.py`'s module logger with a fixed message (`"object store call failed; answering 503"`), **no `exc_info`** (so chained provider text never enters the log record), and structured `extra`:
  ```python
  extra={
      "error_code": "object_store_unavailable",
      "exception_type": type(error).__name__,
      "cause_type": error.cause_type,
      "operation": error.operation,
      "provider_code": error.provider_code,
      "provider_status_code": error.provider_status_code,
  }
  ```

### 4.2 Python and TypeScript SDKs (`src/remember/client.py`, `packages/typescript-client/src/http.ts`)

Both SDKs recognize the reserved code before classifying a response as host movement,
decoding success or rate limits, or applying route-specific handling such as
`/query/*` or `/readiness`. The response must have HTTP status `503`, one top-level
`detail` field. The allowed fields in `detail` are `code`, a non-empty string
`message`, a boolean `retryable`, and an optional string `request_id`. A valid
envelope produces `MemoryApiError` with the retry hint, including `false`, and any
request ID. Both clients redact credentials from the message and request ID before exposing
them on the exception. This covers literal, percent-encoded (RFC 3986 and `encodeURIComponent`)
and JSON-escaped credentials, including JSON's `\/`. The hex digits in percent escapes match
regardless of case. If a credential can still be recovered from the redacted text by up to two
rounds of URL or JSON decoding, the whole message or request ID is replaced with `[redacted]`. An invalid envelope, including a
code at the top level or a numeric token such as `NaN` where the boolean belongs, produces a plain
`MemoryApiError` with the actual HTTP status, a fixed malformed-error diagnostic,
and no code or retry hint.
This keeps a malformed outage from refreshing host discovery or triggering readiness
polling.

**No automatic SDK write retries.** Both SDKs keep their standing rule that writes (including `POST /ingest`) are never automatically replayed; `MemoryApiError.retryable` is an explicit caller signal, not permission for silent SDK replay.

### 4.3 MCP (`src/remember/mcp_tools/_errors.py`, `packages/typescript-client/src/tool-errors.ts`, `src/rememberstack/surfaces/mcp.py`)

- **HTTP / bridge MCP:** `map_error()` already preserves `MemoryApiError.code` and sets `retryable=True` for `status_code >= 500`, automatically emitting `ToolError(code="object_store_unavailable", status_code=503, detail="object store temporarily unavailable", retryable=True, agent_action="Retry with back-off (3–5 attempts, 2s→30s). If still failing, report an operator outage.")`.
- **In-process MCP (`surfaces/mcp.py`):** `_LocalWriteBackend.ingest` ([`mcp.py:148-174`](../../src/rememberstack/surfaces/mcp.py#L148-L174)) and `_LocalDocumentArchiveBackend` ([`mcp.py:195-212`](../../src/rememberstack/surfaces/mcp.py#L195-L212)) catch `ObjectStoreUnavailableError`, log the same single D158 `ERROR` record (`error_code="object_store_unavailable"`, fixed message, `exc_info=None`, same safe `extra`), and raise `MemoryApiError(status_code=503, detail="object store temporarily unavailable", code="object_store_unavailable", retryable=True)`. `handle_memory_write_tool` / `handle_archive_tool` then map it to the identical retryable `ToolError` without double-logging (`mapped.code` is not `internal_error`).

---

## 5. Worker classification (`src/rememberstack/workers/base.py`)

In [the worker runner](../../src/rememberstack/workers/base.py):
- `AdmissionPendingError` and `NoRouteHandlerError` park the attempt. `NonRetryableHandlerError` and `ProviderAccountingError` dead-letter immediately. The worker classifies other failures, including `ObjectStoreUnavailableError`, as retryable. The forget handler schedules its sweeps on a separate retry schedule.
- **Dependency backoff:** [`_dependency_unavailable`](../../src/rememberstack/workers/base.py#L59-L97) recognizes a direct or chained `ObjectStoreUnavailableError`. The work ledger uses staggered dependency-outage backoff (60 s first retry, 20 min cooldown with up to 1.2× jitter).
- **Section-summary cache:** A missing, legacy, or malformed sidecar is a cache miss. Other sidecar read failures propagate before generating summaries. On an outage, the worker backs off until it can discover and reuse any prior paid results.
- **Forget sweeps:** `ForgetHandler.handle` logs `forget_sweep_failed` with a fixed message, safe identifiers, the exception class, and the typed outage metadata when available. It omits tracebacks because provider messages and erasure verification can echo forgotten keys. The forget record's public `last_error` is the exception class, and the handler schedules an uncapped follow-up retry on the forget schedule.
- **Worker diagnostics (D158):** Retries log `worker_item_retry` at `WARNING` and
  terminal failures log `worker_item_failed` at `ERROR`, with the exception class.
  For a direct or chained `ObjectStoreUnavailableError`, the ledger's
  `processing_state.last_error` and the `worker.run` telemetry event carry
  the class and available outage metadata. Corpus publication, corpus reconciliation
  and forget also use metadata for other failures because their error messages can
  quote keys. The worker and forget handlers extract that metadata while catching
  the original error and release the exception before bookkeeping. A traceback
  from a failed ledger, queue or telemetry write can therefore capture local
  variables without picking up the original provider exception. K checks authored
  redactions outside the cycle's exception context. A failure to record a redaction
  error logs metadata and leaves the record pending for the next sync. The driver
  preserves a cycle error if redaction sync, checkout cleanup, Git mirror removal or the
  Plane-K lease release also fails.
  Other worker failures retain their traceback for `remember ops inspect`.

---

## 6. Retry semantics for ingest and other HTTP store writes

Clients and sync connectors may safely retry a `POST /ingest` that fails with `503 object_store_unavailable` (with exponential backoff). **A `503` can arrive after the catalog transaction has already committed** — both `UploadIngestor.ingest` (`e0.py:339-343`) and `UploadIngestor.ingest_observed` (`e0.py:611-615`) call `_release_unretained` (`e0.py:646-665`, which runs `purge_objects` when the deployment already keeps those bytes under another raw object key) *after* `record_upload` commits. Retrying `POST /ingest` still converges with no duplicate rows or duplicate pipeline work, **but because the first attempt may have committed before `_release_unretained` failed, the retry can answer `created=False`**:

1. **Keyless (one-shot) upload (`UploadIngestor.ingest`, [`workers/e0.py:266-344`](../../src/rememberstack/workers/e0.py#L266-L344), D55):** `source_ref = content_hash` (SHA-256 of bytes) and `doc_id` is deterministically derived from `(deployment_id, UPLOAD_SOURCE_KIND, content_hash)`. `write_bytes` uses conditional create (`IfNoneMatch="*"`, [`minio.py:295`](../../src/rememberstack/adapters/selfhost/minio.py#L295)). If the bytes already exist, the conditional write returns `412` → `ObjectAlreadyExistsError`, which `e0.py:315-316` ignores before calling `_register`. A conditional conflict (`409`) is retryable and requires a fresh conditional write before registration on either byte-ingest path. Inside `record_upload`, an uncommitted version is created once (`created=True`); an already-committed version (including after a post-commit `_release_unretained` `503`) is a deterministic D55 no-op (`created=False`, zero duplicate rows, zero new pipeline work) and `_release_unretained` completes any remaining duplicate-key cleanup.
2. **Lineage-addressed ingest (`UploadIngestor.ingest_observed`, [`workers/e0.py:537-616`](../../src/rememberstack/workers/e0.py#L537-L616), D55 — the 2026-11-28 incident path):** `doc_id` is deterministically derived from `(deployment_id, source_kind, source_ref)` and `raw_uri = f"{doc_id}/{content_hash}/original{suffix}"`. `write_bytes` again uses `IfNoneMatch="*"` and ignores `ObjectAlreadyExistsError` (`e0.py:608-609`). Retrying identical bytes against the latest version returns `created=False`; retrying new bytes after a pre-commit `write_bytes` failure creates the version once (`created=True`); retrying after a post-commit `_release_unretained` `503` converges as a no-op with `created=False`.
3. **Direct-upload registration (`UploadIngestor.ingest_stored`, [`workers/e0.py:346-500`](../../src/rememberstack/workers/e0.py#L346-L500), D147 — in-process library API, not served over HTTP):** Pre-commit storage failures while streaming `iter_bytes` (`e0.py:417-425`) are not refusals and delete nothing, so retrying registration succeeds. **Post-commit caveat:** `_release_unretained` (`e0.py:497-499, 646-665`) runs `purge_objects` (`minio.py:539-590`: `head_object`, `delete_object`, `get_bucket_versioning`, `list_object_versions`, `list_multipart_uploads`) after `record_upload` commits when another raw key is already kept for those bytes. If a transient storage error occurs inside `purge_objects` *after* `delete_object` removed the uploaded key, `ingest_stored` raises `ObjectStoreUnavailableError` for a completed registration, and blindly retrying `ingest_stored` on that deleted key raises `FileNotFoundError` in `iter_bytes`. In-process callers of `ingest_stored` therefore cannot assume every `ObjectStoreUnavailableError` is pre-commit or blindly retryable.
4. **Other HTTP store mutations:** `PUT /documents/{doc_id}/versions/{version_id}/references` ([`spine/references.py:194-201`](../../src/rememberstack/spine/references.py#L194-L201)) writes content-addressed NDJSON tolerating `ObjectAlreadyExistsError` and replaces the supplied set idempotently. `POST /documents/{doc_id}/archive` and `unarchive` ([`profiles/selfhost.py:2187-2235`](../../src/rememberstack/profiles/selfhost.py#L2187-L2235)) commit the DB transaction and retain durable `publish_corpus` work before synchronous `_publish`, and repeating either call is idempotent.

See [D159's stated limits for refused-upload cleanup](archive_and_forget_design.md#39-stated-limits).

**Reuse boundary (D56):** No converter, blockizer, chunker, Selection, Claimify, embedding, normalizer, or component version or identity key changes.

---

## 7. Public documentation updates (same PR as implementation, D66)

The public [errors reference](../../website/src/app/docs/reference/errors/page.mdx) and the [Python](../../website/src/app/docs/reference/python-sdk/page.mdx) and [TypeScript](../../website/src/app/docs/reference/typescript-sdk/page.mdx) SDK references describe validation of the reserved code. The [HTTP API](../../website/src/app/docs/reference/http-api/page.mdx) and [ingest](../../website/src/app/docs/reference/http-api/ingest/page.mdx) references describe the retry contract, including post-commit cleanup. [Observability](../../website/src/app/docs/self-hosting/observability/page.mdx) lists the metadata-only diagnostics.

---

## 8. Acceptance tests

1. **Adapter mapping (`src/tests/adapters/test_minio_store.py`):**
   - Assert `ObjectStoreUnavailableError.__bases__ == (Exception,)` (not `OSError`, `ConnectionError`, `TimeoutError`, `ValueError`, or `RuntimeError`).
   - Parametrized transient `ClientError` matrix across `write_bytes`, `read_bytes`, `iter_bytes`, `storage_class_of`, `sha256_of`, `delete`, `iter_keys`, `remove_empty_folder_markers`, `replace_stream` (`create_multipart_upload`, `upload_part`, `complete_multipart_upload`), `abort_uploads`, `ensure_bucket`, and `purge_objects`: HTTP statuses `408`, `429`, `500`, `502`, `503`, `504`, provider codes `SlowDown`, `ServiceUnavailable`, `InternalError`, `RequestTimeout`, `PriorRequestNotComplete`, `Throttling`, `ThrottlingException`, `TooManyRequestsException`, `BandwidthLimitExceeded`, `"503"`, and HTTP `200` + `InternalError` on `CompleteMultipartUpload` all raise `ObjectStoreUnavailableError` with `__cause__ is error`, fixed message (never echoing provider message/key/bucket canary), and exact `operation`, `cause_type`, `provider_code` (allowlisted or `None` for unknown custom code on HTTP 503), and `provider_status_code`.
   - Parametrized botocore transport & stream errors: `EndpointConnectionError`, `ConnectTimeoutError`, `ProxyConnectionError`, `ReadTimeoutError`, `ConnectionClosedError`, `ResponseStreamingError`, and `IncompleteReadError` (including mid-stream during `read_bytes` and `iter_bytes` `StreamingBody.read()`) all raise `ObjectStoreUnavailableError` with `__cause__` chained and `body.close()` still called.
   - Assert that a transient failure on `put_object` (`write_bytes` and single-part `replace_stream`), `upload_part`, and `complete_multipart_upload` issues **exactly one** client call (no retry), and that `replace_stream` still calls `abort_multipart_upload` on a transient `upload_part` or `complete_multipart_upload` failure before propagating `ObjectStoreUnavailableError`.
   - Update [`test_upload_listing_errors_other_than_not_implemented_propagate`](../../src/tests/adapters/test_minio_store.py#L478-L499): `InternalError` (500) and `SlowDown` (503) now raise `ObjectStoreUnavailableError` (`__cause__ is error`), while `AccessDenied` (403) and `NoSuchBucket` (404) continue to propagate `ClientError`.
   - A raw S3 region error on a conditional PUT, single-part replacement, multipart part or completion, delete, or read produces one send of the affected operation. Multipart failures still attempt abort. Embedded AWS and SeaweedFS KMS errors, checksum errors and multipart input errors stay permanent, and embedded `InternalError` stays transient. Raw `409 OperationAborted` is transient. CONNECT `3xx` and `407` stay permanent. A proxy `503` stays retryable.
   - A failed abort or close during a primary error logs only metadata and preserves the primary error. A lone close failure reaches the caller.
   - **Other semantic paths:**
     - `write_bytes` maps HTTP `412 PreconditionFailed` to `ObjectAlreadyExistsError` and HTTP `409 ConditionalRequestConflict` to `ObjectStoreUnavailableError`. The E0 regression exercises both ingest entry points and observes zero version registrations on a `409`.
     - `read_bytes` / `iter_bytes` `404`/`NoSuchKey`/`NotFound` → `FileNotFoundError`; `delete` absence → no-op; `sha256_of` absence → `None`.
     - `NotImplemented` / HTTP `501` → `provider_managed` / `False` on `list_multipart_uploads` and `get_bucket_versioning`, and raw `ClientError` on all other methods (e.g. `abort_multipart_upload`, preserving `test_purge_keeps_unsupported_abort_failure_visible`).
     - Permanent failures (`AccessDenied`, `InvalidAccessKeyId`, `SignatureDoesNotMatch`, `NoSuchBucket`, `BadDigest`, `InvalidRequest`, `SSLError`, `NoCredentialsError`, `before_write` lock/claim loss) propagate unchanged (never `ObjectStoreUnavailableError`).
   - Existing `test_s3_requests_have_configured_bounds_and_no_automatic_retries` continues to assert `config.retries["total_max_attempts"] == 1`.
2. **HTTP API & D158 logging (`src/tests/surfaces/test_http_api_robustness.py`):**
   - `POST /ingest` (both keyless and `source_kind`/`source_ref`), `PUT /documents/{doc_id}/versions/{version_id}/references`, and `POST /documents/{doc_id}/archive` raising `ObjectStoreUnavailableError` answer HTTP `503` with `{"detail": {"code": "object_store_unavailable", "message": "object store temporarily unavailable", "retryable": true}}`.
   - Assert exactly one `rememberstack` `ERROR` record with `error_code == "object_store_unavailable"`, `exc_info is None`, `exception_type == "ObjectStoreUnavailableError"`, `cause_type`, `operation`, `provider_code`, `provider_status_code`, and a secret/key canary in the chained `ClientError` message absent from both HTTP body and logs (Rule 4).
   - Assert a permanent `ClientError` (e.g. `AccessDenied`) is **not** caught by the 503 handler and still leaves the route unhandled (500).
   - Assert retrying the identical `POST /ingest` after the 503 succeeds (`200`, `created=True` once when the failure was pre-commit, or `created=False` when the first attempt had already committed or bytes already existed).
   - Formatted tracebacks from in-process archive and unarchive omit a filename echoed by the provider. The raised outage retains its diagnostic fields.
3. **SDK & MCP parity (`src/tests/surfaces/test_client_sdk.py`, `src/tests/surfaces/test_remember_mcp.py`, `packages/typescript-client/tests/`):**
   - Python and TypeScript clients accept both wire booleans in a valid `503` envelope. They reject non-`503` statuses and malformed fields, including oversized integers and deeply nested arrays on `/readiness`, while preserving the HTTP status and omitting the retry hint. A signed read receiving the reserved code with `421` fails before rediscovery.
   - Both SDKs and the Python MCP bridge redact credentials echoed in `request_id`, using the same canary response fixture.
   - Both HTTP-bridge MCP and in-process `surfaces/mcp.py` (`ingest` and `archive_document`) map `ObjectStoreUnavailableError` to `ToolError(code="object_store_unavailable", status_code=503, retryable=True, ...)`, with in-process MCP logging exactly one D158 `ERROR` record (`error_code="object_store_unavailable"`, `exc_info=None`).
4. **Worker retry & dependency backoff (`src/tests/workers/test_worker_error_codes.py` + work-ledger backoff test):**
   - A handler raising `ObjectStoreUnavailableError` (with chained `ClientError("SECRET")` cause) is retried (`RETRY_SCHEDULED` with `worker_item_retry` WARNING while attempts remain; `DEAD_LETTERED` with `worker_item_failed` ERROR on final attempt; `exc_info is None`, `"SECRET"` absent from logs).
   - `_dependency_unavailable(exception=...)` returns `True` for direct and chained `ObjectStoreUnavailableError`, so `WorkLedger.fail` schedules staggered dependency backoff (`>= 60 s` on attempt 1, `>= 20 min` on attempt 2+).
   - A summary cache outage propagates before the first model call. Missing and malformed sidecars still allow later cache hits.
   - A forget sweep logs a fixed error with safe identifiers, records the class and schedules another sweep. Filename canaries stay out of the ledger and telemetry when a queued archive publication fails or when recording a failed forget sweep itself fails.
   - A staged-upload read failure survives a failed spool close and leaves registration and deletion untouched. Direct-upload size and erasing-forget refusals survive a cleanup failure. Both admission checks preserve the forget ID. An unregistered copy can remain after the causing forget completes when immediate cleanup fails. [D147](../../decisions.md#d147-a-deployments-engine-is-built-from-explicit-settings-and-can-run-beside-others-in-one-process) · [D159 stated limits](archive_and_forget_design.md#39-stated-limits)
