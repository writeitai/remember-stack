# Transient object-store unavailability (D165)

**Status:** accepted; implemented. §6.1 (retry contract amendment, 2026-12-01): proposed.
**Date:** 2026-11-29; amended 2026-12-01
**Decision log:** [**D165**](../../decisions.md#d165-classify-transient-object-store-failures-as-objectstoreunavailableerror)
**Amends:** [Error reporting contract (D158)](error_reporting_contract_design.md), [E0 files & corpus filesystem (§5, §6.5)](e0_files_design.md), [TypeScript client (§4)](typescript_client_design.md)

**Problem in plain language.** The S3-compatible object-store adapter (`MinIOObjectStore`, [`src/rememberstack/adapters/selfhost/minio.py`](../../src/rememberstack/adapters/selfhost/minio.py)) deliberately disables automatic botocore retries (`retries={"total_max_attempts": 1}`, commit `a8e0417ce`) so a write retry can never fire after a worker loses its PostgreSQL advisory lock or claim. Today, however, `MinIOObjectStore` lets every unhandled botocore error escape raw. On 2026-11-28 at 08:30:30 UTC (release `v0.22.6` on `remember.dev`), a single transient S3 `ClientError` inside `UploadIngestor.ingest_observed` (`write_bytes`) turned an unchanged-document ingest into an unhandled HTTP `500` (`api_unhandled_exception`); because log messages are sanitized, the provider error code was lost, and re-running the identical ingest succeeded as a no-op. In workers, raw botocore errors (`ClientError`, `EndpointConnectionError`, `ResponseStreamingError`, `IncompleteReadError`) also miss `workers/base.py:_dependency_unavailable`, so an object-store blip burns through retry attempts on short backoff instead of staggered dependency backoff.

D165 introduces one port-level typed error (`ObjectStoreUnavailableError`), classifies transient vs. permanent provider failures inside `MinIOObjectStore` without re-enabling automatic boto retries, maps it to a retryable HTTP `503` (logged once per D158 Rules 1 and 4), gives workers dependency-outage backoff, and keeps every existing semantic and permanent failure path unchanged. Zero new configuration knobs are added.

---

## 1. Transient vs. permanent provider failure taxonomy

`MinIOObjectStore` is the engine's sole `boto3`/`botocore` adapter. It issues 14 network S3 operations (`head_bucket`, `create_bucket`, `get_object`, `put_object`, `create_multipart_upload`, `upload_part`, `complete_multipart_upload`, `abort_multipart_upload`, `list_multipart_uploads`, `head_object`, `delete_object`, `get_bucket_versioning`, `list_object_versions`, `list_objects_v2`) plus `StreamingBody.read()` on `get_object` responses (`read_bytes`, `iter_bytes`, `purge_retained_versions_containing`), and one local-only call (`generate_presigned_url`, no network I/O).

Every network S3 call and every `StreamingBody.read()` call in `MinIOObjectStore` evaluates failures in strict precedence order:

1. **Existing method-specific semantic handling runs first (unchanged):**
   - `write_bytes` (`put_object` with `IfNoneMatch="*"`, [`minio.py:298-308`](../../src/rememberstack/adapters/selfhost/minio.py#L298-L308)): `409`, `412`, `ConditionalRequestConflict`, `PreconditionFailed` → `ObjectAlreadyExistsError`.
   - Absence codes (`404`, `NoSuchKey`, `NotFound`) on `read_bytes` / `iter_bytes` → `FileNotFoundError`; on `sha256_of` → `None`; on `_exists` → `False`; on `delete` / `remove_empty_folder_markers` → idempotent success; `404`/`NoSuchBucket`/`NotFound` on `ensure_bucket`'s `head_bucket` → `create_bucket`; `BucketAlreadyExists`/`BucketAlreadyOwnedByYou` on `create_bucket` → success; `NoSuchUpload` on `_abort_upload` → success.
   - Unsupported subresources (`_not_implemented`: error code in `{"NotImplemented", "501"}` or HTTP status `501`, [`minio.py:875-880`](../../src/rememberstack/adapters/selfhost/minio.py#L875-L880)): `get_bucket_versioning` → `False` (`_has_versions`); `list_multipart_uploads` → warning + `_UploadListingNotImplemented` (`provider_managed`).
2. **Unsupported capability (`_not_implemented`) is never transient:** On every other operation (such as `abort_multipart_upload`, tested by [`test_purge_keeps_unsupported_abort_failure_visible`](../../src/tests/adapters/test_minio_store.py#L501-L522), or a store rejecting `IfNoneMatch`), HTTP `501` / `NotImplemented` is a permanent capability mismatch and propagates as `ClientError` unchanged.
3. **Transient failures → raise `ObjectStoreUnavailableError(...) from error`:**
   - **Transient `ClientError`** (excluding `_not_implemented`):
     - HTTP status code (`error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")`) in **`{408, 429, 500, 502, 503, 504}`**, **or**
     - Provider error code (`_error_code(error)`) in the closed transient allowlist:
       `{"InternalError", "ServiceUnavailable", "SlowDown", "RequestTimeout", "RequestTimeoutException", "PriorRequestNotComplete", "RequestThrottled", "Throttling", "ThrottlingException", "TooManyRequestsException", "BandwidthLimitExceeded", "408", "429", "500", "502", "503", "504"}`.
       Matching by code in addition to HTTP status covers bodyless `HEAD` responses (where botocore synthesizes numeric code strings such as `"503"`) and S3's `CompleteMultipartUpload` quirk (HTTP `200` carrying an XML `<Error><Code>InternalError</Code></Error>` or `<Code>SlowDown</Code>` body).
   - **Transient botocore transport and stream exceptions** (checked against installed `botocore.exceptions` MRO):
     - `EndpointConnectionError`, `ConnectTimeoutError`, `ProxyConnectionError` (subclasses of `botocore.exceptions.ConnectionError`, explicitly **excluding** `SSLError`),
     - `ReadTimeoutError`, `ConnectionClosedError`, `ResponseStreamingError` (subclasses of `botocore.exceptions.HTTPClientError`; `StreamingBody.read()` raises `ReadTimeoutError` and `ResponseStreamingError`),
     - `IncompleteReadError` (direct subclass of `BotoCoreError`, raised by `StreamingBody._verify_content_length()` on a truncated body).
4. **Permanent failures propagate unchanged (never wrapped as `ObjectStoreUnavailableError`):**
   - **Auth, credentials, TLS, and configuration:** `NoCredentialsError`, `PartialCredentialsError`, `CredentialRetrievalError`, `SSLError` (bad certificate/CA/hostname), `ParamValidationError`, `InvalidRegionError`, `EndpointResolutionError`, and `ClientError` with `401`/`403` (`AccessDenied`, `InvalidAccessKeyId`, `SignatureDoesNotMatch`, `ExpiredToken`, `AccountProblem`, `AllAccessDisabled`).
   - **Bucket, key, and request errors:** `NoSuchBucket` (outside `ensure_bucket`), unmapped `404`/`NoSuchKey`, `400`/`405`/`411`/`413` (`InvalidRequest`, `InvalidArgument`, `MalformedXML`, `BadDigest`, `EntityTooLarge`, `KeyTooLongError`, `MethodNotAllowed`, `InvalidBucketName`).
   - **Local validation, pagination, integrity, and caller guard errors:** `ValueError`, `ObjectKeyEscapesRootError`, `RuntimeError` (broken continuation tokens, surviving folder markers, purge verification residue), and any exception raised by a caller-supplied `before_write` lock/claim guard in `replace_stream`, `abort_uploads`, `remove_empty_folder_markers`, or `purge_objects`.

**Local filesystem adapter (`LocalFSObjectStore`).** [`src/rememberstack/adapters/selfhost/object_store.py`](../../src/rememberstack/adapters/selfhost/object_store.py) is a development/local-disk adapter; local `OSError` faults (full disk, bad permissions, read-only mount) are host defects rather than transient remote store outages and stay unchanged.

---

## 2. Port-level typed error (`ObjectStoreUnavailableError`)

Define `ObjectStoreUnavailableError` in [`src/rememberstack/model/object_store.py`](../../src/rememberstack/model/object_store.py) beside `ObjectAlreadyExistsError` and `ObjectKeyEscapesRootError`, and re-export it from `rememberstack.model` only — not from `rememberstack.ports.object_store` (matching `ObjectAlreadyExistsError` and `ObjectKeyEscapesRootError`, and satisfying `.importlinter`'s layer contracts so `ports`, `adapters`, `spine`, `workers`, `surfaces`, and `profiles` all share one type without importing `adapters`).

Contract:
- **Base class:** Direct subclass of `Exception` (`class ObjectStoreUnavailableError(Exception):`), like `ObjectAlreadyExistsError` and `ObjectKeyEscapesRootError` — **never** `OSError`, `ConnectionError`, `TimeoutError`, `ValueError`, or `RuntimeError`. A wrong base would hijack MCP `map_error` (`(ConnectionError, TimeoutError)` → `transport_error`, `ValueError` → `invalid_arguments`), match existing `except OSError` handlers in converters and clients, trigger `e0._STORED_REFUSALS` (`(ValueError, DocumentForgottenError)`), or pull the class into `test_error_contract.FAILURE_CLASSES` subclass expansion.
- **Fixed message (D158 Rule 4):** `"object store temporarily unavailable"`. Never interpolate `str(error)`, bucket names, object keys, endpoint URLs, or provider response bodies.
- **Chained cause:** Always raised with `raise ObjectStoreUnavailableError(...) from error` so Python's `__cause__` preserves the underlying `ClientError` / botocore exception for worker `processing_state.last_error` tracebacks (`remember ops inspect`) and local debugging.
- **Content-free diagnostic attributes (D158 Rule 4):**
  - `code: ClassVar[str] = "object_store_unavailable"` (stable D158 Rule 3 literal).
  - `operation: str` — fixed S3 operation literal (e.g. `"PutObject"`, `"GetObject"`, `"HeadObject"`, `"ListObjectsV2"`, `"UploadPart"`, `"CompleteMultipartUpload"`, `"DeleteObject"`).
  - `cause_type: str` — `type(error).__name__` (e.g. `"ClientError"`, `"ReadTimeoutError"`, `"EndpointConnectionError"`).
  - `provider_code: str | None = None` — recorded **only** when `_error_code(error)` is in §1's closed transient allowlist (e.g. `"SlowDown"`, `"ServiceUnavailable"`, `"InternalError"`); otherwise `None`. Arbitrary gateway error strings never enter this attribute.
  - `provider_status_code: int | None = None` — upstream S3 provider's integer HTTP status code from `ResponseMetadata.HTTPStatusCode` when present (e.g. `503`, `500`, `429`), else `None`. Named `provider_status_code` (not `status_code`) so it is never confused with RememberStack's own `503` response status and cannot collide with MCP `map_error`'s `status_code` duck typing ([`_errors.py:163-165`](../../src/remember/mcp_tools/_errors.py#L163-L165)).

Because every attribute is a fixed literal, a class name, a closed-allowlist code, or an integer, metadata-only log forwarders capture *which* operation and transient error occurred (closing the blind spot from the 2026-11-28 incident) without risking customer-content echo.

---

## 3. Adapter retry policy (writes and reads)

Keep `retries={"total_max_attempts": 1}` uniformly on the single S3 client in [`minio.py:847-855`](../../src/rememberstack/adapters/selfhost/minio.py#L847-L855) — **no automatic write retries and no automatic read retries inside the adapter**, and **no new configuration knobs**.

- **Writes (non-negotiable):** Automatic write retries remain disabled so a retry can never execute a second mutation after P3 corpus publication loses its PostgreSQL advisory lock or live work claim (commit `a8e0417ce`, [E0 §6.5](e0_files_design.md#65-incremental-work-publication-order-and-reader-observations)). On `POST /ingest`, failing fast with `503` lets the caller control backoff rather than hiding retries inside the request handler.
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

Today, both SDK response decoders ([`src/remember/client.py:1739-1813`](../../src/remember/client.py#L1739-L1813) and [`packages/typescript-client/src/http.ts:211-246`](../../packages/typescript-client/src/http.ts#L211-L246)) run their `/query/*` and `/readiness` branches first (`client.py:1742-1762`, `http.ts:214-229`) before checking narrow `detail["code"]` allowlists for other routes. If `object_store_unavailable` were added only at the end of that chain, a `503 object_store_unavailable` from any `/query/*` route would hit `_QUERY_ERROR_HTTP_STATUS` and be rejected as `"deployment API returned a malformed structured error"`.

Decode `object_store_unavailable` **first** (before the `/query/*` and `/readiness` branches) in both SDKs, accepting it **only when HTTP status is `503`**, `detail["code"] == "object_store_unavailable"`, `detail["message"]` is a non-empty `str`, and `detail["retryable"]` is a `bool`:
- Populate `MemoryApiError(status_code=503, code="object_store_unavailable", detail=message, retryable=wire_retryable)` — taking `retryable` from the wire boolean value (never hardcoded). Any non-`503` response carrying `code == "object_store_unavailable"` does not match this branch.

**No automatic SDK write retries.** Both SDKs keep their standing rule that writes (including `POST /ingest`) are never automatically replayed; `MemoryApiError.retryable` is an explicit caller signal, not permission for silent SDK replay.

### 4.3 MCP (`src/remember/mcp_tools/_errors.py`, `packages/typescript-client/src/tool-errors.ts`, `src/rememberstack/surfaces/mcp.py`)

- **HTTP / bridge MCP:** `map_error()` already preserves `MemoryApiError.code` and sets `retryable=True` for `status_code >= 500`, automatically emitting `ToolError(code="object_store_unavailable", status_code=503, detail="object store temporarily unavailable", retryable=True, agent_action="Retry with back-off (3–5 attempts, 2s→30s). If still failing, report an operator outage.")`. For `ingest`, §6.1 point 8 qualifies this hint.
- **In-process MCP (`surfaces/mcp.py`):** `_LocalWriteBackend.ingest` ([`mcp.py:148-174`](../../src/rememberstack/surfaces/mcp.py#L148-L174)) and `_LocalDocumentArchiveBackend` ([`mcp.py:195-212`](../../src/rememberstack/surfaces/mcp.py#L195-L212)) catch `ObjectStoreUnavailableError`, log the same single D158 `ERROR` record (`error_code="object_store_unavailable"`, fixed message, `exc_info=None`, same safe `extra`), and raise `MemoryApiError(status_code=503, detail="object store temporarily unavailable", code="object_store_unavailable", retryable=True)`. `handle_memory_write_tool` / `handle_archive_tool` then map it to the identical retryable `ToolError` without double-logging (`mapped.code` is not `internal_error`).

---

## 5. Worker classification (`src/rememberstack/workers/base.py`)

In [`Worker._run_claimed`](../../src/rememberstack/workers/base.py#L455-L627):
- Only `NonRetryableHandlerError` and `ProviderAccountingError` dead-letter immediately (`:507-550`); every other exception hits `except Exception:` (`:551`) and is already classified `retryable=True`. No worker handler wraps `ObjectStoreUnavailableError` as `NonRetryableHandlerError`, and every handler except `forget.py` lets it propagate to `Worker._run_claimed`.
- **One targeted change in [`_dependency_unavailable`](../../src/rememberstack/workers/base.py#L59-L97):** Add `ObjectStoreUnavailableError` to the `__cause__` walk so it returns `True`. Today, botocore `ClientError`, `EndpointConnectionError`, `ConnectionClosedError`, `ResponseStreamingError`, and `IncompleteReadError` all return `False`, causing an object-store outage to burn through `max_attempts` on short `2s, 4s, 8s` backoff. With `dependency_unavailable=True`, [`WorkLedger.fail`](../../src/rememberstack/spine/work_ledger.py#L804-L813) applies the existing staggered dependency-outage backoff (60 s first retry, 20 min cooldown with up to 1.2× jitter) so tasks survive transient storage outages without dead-lettering.
- **Forget sweeps (`workers/forget.py:338-350`):** `ForgetHandler.handle` catches `Exception` itself, logs `forget_sweep_failed`, writes `type(error).__name__` to the forget record's public `last_error` field (`record_error`), and schedules its own uncapped follow-up retry sweep (`self._retry(...)`) rather than using `WorkLedger.fail` / `_dependency_unavailable`. Under D165, a transient object-store outage during a forget sweep records `"ObjectStoreUnavailableError"` in `last_error` (replacing raw botocore class names such as `"ClientError"` or `"EndpointConnectionError"`), and forget sweeps continue retrying on their own schedule.
- **D158 worker logging is unchanged:** retries log `worker_item_retry` at `WARNING` and final-attempt dead-letters log `worker_item_failed` at `ERROR`, carrying `exception_type="ObjectStoreUnavailableError"` and `exc_info=None` (Rule 4), while `processing_state.last_error` retains the full traceback including the chained botocore cause for `remember ops inspect`.

---

## 6. Retry semantics for ingest and other HTTP store writes

Clients and sync connectors may retry a `POST /ingest` that fails with `503 object_store_unavailable` (with exponential backoff), within the §6.1 contract. **A `503` can arrive after the catalog transaction has already committed** — both `UploadIngestor.ingest` (`e0.py:339-343`) and `UploadIngestor.ingest_observed` (`e0.py:611-615`) call `_release_unretained` (`e0.py:646-665`, which runs `purge_objects` when the deployment already keeps those bytes under another raw object key) *after* `record_upload` commits. Retrying `POST /ingest` still converges with no duplicate rows or duplicate pipeline work **as long as no other write to the same document lineage commits between the attempts** (§6.1 states the full contract and what concurrent writers do instead), **but because the first attempt may have committed before `_release_unretained` failed, the retry can answer `created=False`**:

1. **Keyless (one-shot) upload (`UploadIngestor.ingest`, [`workers/e0.py:266-344`](../../src/rememberstack/workers/e0.py#L266-L344), D55):** `source_ref = content_hash` (SHA-256 of bytes) and `doc_id` is deterministically derived from `(deployment_id, UPLOAD_SOURCE_KIND, content_hash)`. `write_bytes` uses conditional create (`IfNoneMatch="*"`, [`minio.py:295`](../../src/rememberstack/adapters/selfhost/minio.py#L295)). If the first request landed bytes before failing, the retry gets `409`/`412` → `ObjectAlreadyExistsError`, which `e0.py:315-316` ignores before calling `_register`. Inside `record_upload`, an uncommitted version is created once (`created=True`); an already-committed version (including after a post-commit `_release_unretained` `503`) is a deterministic D55 no-op (`created=False`, zero duplicate rows, zero new pipeline work) and `_release_unretained` completes any remaining duplicate-key cleanup.
2. **Lineage-addressed ingest (`UploadIngestor.ingest_observed`, [`workers/e0.py:537-616`](../../src/rememberstack/workers/e0.py#L537-L616), D55 — the 2026-11-28 incident path):** `doc_id` is deterministically derived from `(deployment_id, source_kind, source_ref)` and `raw_uri = f"{doc_id}/{content_hash}/original{suffix}"`. `write_bytes` again uses `IfNoneMatch="*"` and ignores `ObjectAlreadyExistsError` (`e0.py:608-609`). Retrying identical bytes against the latest version returns `created=False` (while that version is still latest, §6.1); retrying new bytes after a pre-commit `write_bytes` failure creates the version once (`created=True`); retrying after a post-commit `_release_unretained` `503` converges as a no-op with `created=False`.
3. **Direct-upload registration (`UploadIngestor.ingest_stored`, [`workers/e0.py:346-500`](../../src/rememberstack/workers/e0.py#L346-L500), D147 — in-process library API, not served over HTTP):** Pre-commit storage failures while streaming `iter_bytes` (`e0.py:417-425`) are not refusals and delete nothing, so retrying registration succeeds. **Post-commit caveat:** `_release_unretained` (`e0.py:497-499, 646-665`) runs `purge_objects` (`minio.py:539-590`: `head_object`, `delete_object`, `get_bucket_versioning`, `list_object_versions`, `list_multipart_uploads`) after `record_upload` commits when another raw key is already kept for those bytes. If a transient storage error occurs inside `purge_objects` *after* `delete_object` removed the uploaded key, `ingest_stored` raises `ObjectStoreUnavailableError` for a completed registration, and blindly retrying `ingest_stored` on that deleted key raises `FileNotFoundError` in `iter_bytes`. In-process callers of `ingest_stored` therefore cannot assume every `ObjectStoreUnavailableError` is pre-commit or blindly retryable.
4. **Other HTTP store mutations:** `PUT /documents/{doc_id}/versions/{version_id}/references` ([`spine/references.py:194-201`](../../src/rememberstack/spine/references.py#L194-L201)) writes content-addressed NDJSON tolerating `ObjectAlreadyExistsError` and replaces the supplied set idempotently. `POST /documents/{doc_id}/archive` and `unarchive` ([`profiles/selfhost.py:2187-2235`](../../src/rememberstack/profiles/selfhost.py#L2187-L2235)) commit the DB transaction and retain durable `publish_corpus` work before synchronous `_publish`, and repeating either call is idempotent.

### 6.1 What a retry guarantees, and what it does not

*Amendment, 2026-12-01, from the post-merge review of PR #693/#695. It replaces the unqualified "retrying is safe" wording in §6 and D165.*

**Why a limit is needed.** Without a `version_key`, the catalog decides between "new version" and "no-op" by comparing the bytes with the lineage's **latest** version ([`document_catalog.py` `record_upload`](../../src/rememberstack/spine/document_catalog.py), D55). A keyless retry therefore cannot tell a replay of a committed request from a deliberate revert (A → B → A).

*Scenario.*
1. Client 1 ingests A to lineage L. A commits.
2. Post-commit cleanup (`_release_unretained`) fails, and the API answers `503`.
3. While client 1 backs off, client 2 commits B, and B becomes latest.
4. Client 1 retries A without a key. (Client 1 and client 2 may even be one process that sent B before resolving A.) A differs from B, so the catalog creates a third version with A's bytes and queues its conversion. L's latest content is now older than B.

This is not specific to D165. The same thing happens whenever a client resends a request whose response it never received: a read timeout, a dropped connection, or a proxy `502`/`504` after the engine committed. D165 adds one more such case, a `503` after commit.

**The contract.** Retries are resolved by the catalog's existing version selection; the engine adds no request identity and does not order concurrent writers.

1. **Keyless ingest: a retry is a no-op exactly when the lineage's latest version is live and has the same bytes.** Then it answers `created=False`, adds no version and queues no conversion. Otherwise it creates a version, including the stale A in the scenario above. Keyless retries are therefore exact replays only for **one serialized writer per lineage**: a writer that resolves each ingest (a receipt, or a definitive refusal) before it sends the next one for the same lineage. That is the usual connector model, where one sync process owns a `source_ref`. A single process that sends B while a retry of A is pending is two concurrent writers. A keyless one-shot upload (`POST /ingest` without `source_kind`/`source_ref`) follows the same rule; its lineage is derived from the content hash, so in practice only identical bytes reach it, but a caller who explicitly names it (`source_kind=upload`, `source_ref` = the hash) can append to it.
2. **Keyed ingest: at most one committed version per `version_key` within a retained `doc_id`** (D140, [`effective_time.py` `resolve_version_key_on`](../../src/rememberstack/spine/effective_time.py)). Concurrent writers that need replay safety use one key per logical ingest, unique across writers, and resend the same bytes and parameters on retry. Version selection for a keyed retry has three branches; the ingest's usual validation still applies in each (for example `effective_period_conflict` when another version already claimed the declared start, or `effective_time_requires_snapshot` on a living lineage):
   - **no version owns the key** (the first attempt never committed): a version is created now (`created=True`). It can land after another writer's version: late arrival, not duplication;
   - **the key's version is the live latest with the same bytes:** a no-op (`created=False`);
   - **otherwise** (another version became latest, the key's version was deleted, or the bytes differ): `409` `version_key_conflict`, naming the key's owner `version_id`. When the caller kept its key unique and its payload unchanged, this means "your request committed as `version_id`".
3. **Ordering is the caller's job.** Neither form orders concurrent writers. Callers that need "B wins" serialize their writes through retry resolution. No compare-and-set ("expected latest version") precondition is added; no current caller needs one.
4. **A forget ends the guarantee.** A hard forget (D159) erases the lineage's versions and their keys. While its guards are active, a pending retry is refused (`document_forgotten`, or `forget_not_complete` while the forget is still `erasing`). After the content has been deliberately re-added (`allow_forgotten=true`), the guards are released and an old replay, keyed or not, is an ordinary new ingest to the replacement lineage. Callers drop pending retries for a document they forget.
5. **Effects of a retry, separated.**
   - *Catalog and work:* a refused retry (any `409`) commits no catalog change and queues no work. A no-op retry (`created=False`) creates no version and no conversion, but still applies its declarations like any ingest of the latest bytes: names, tags, and effective periods. A retried period can therefore reopen a period another writer closed between the attempts and queue its fact-window review; writers that change one version's periods concurrently coordinate (ordering again).
   - *Objects:* `write_bytes` runs before the catalog transaction, so any retry, including one refused with `409`, can (re)create a redundant copy of bytes another key keeps, under the lineage's own prefix (`{doc_id}/{content_hash}/original…`). It is redundant storage, not a privacy leak: a D159 hard forget deletes every object under the document's prefix that no surviving version references ([archive_and_forget_design §2](archive_and_forget_design.md)). A synchronous purge on every refusal was rejected: it races with a concurrent ingest of the same bytes that adopts the key (needing per-key serialization across processes), and a purge failure would hide the `409` behind a `503`.
6. **Direct-upload registration (`ingest_stored`, D147, in-process).** Its retry assurance ("storage failures delete nothing, so a retry can succeed") holds for failures while the engine streams and classifies the staged key, before any refusal or commit. Two cleanup paths delete the key and are not retry-safe:
   - *a refusal* (size, type, metering, forgotten identity): the engine deletes the refused key. **Engine change:** the refusal stays the raised error when its cleanup fails (the same primary-error rule as the multipart-abort fix in the D165 follow-up): `StoredObjectRefusedError(raw_object_deleted=False)` is raised with the cleanup failure logged as metadata, instead of `ObjectStoreUnavailableError` replacing the refusal. A refused key is never retried; a host sweep with `discard_unregistered` (absence succeeds) finishes the cleanup;
   - *post-commit cleanup* (`_release_unretained`): the registration completed and the registered version is authoritative; the key may already be gone, so a retry of the same key raises `FileNotFoundError`.
7. **SDKs expose the conflict's owner, strictly.** Both SDKs decode a `409` whose `detail.code` is exactly `version_key_conflict`, whose `detail.version_id` is a valid UUID and whose `detail.version_key` is a non-empty string, into a typed `MemoryApiError` subclass (Python `VersionKeyConflict`, TypeScript `VersionKeyConflict`) carrying `code`, `version_id`/`versionId` and `version_key`/`versionKey`, following the `RateLimited` pattern. Anything else, including `409` `effective_period_conflict` (which also carries a `version_id`, possibly of another writer's version), stays the generic error. Parity tests cover the valid envelope, wrong codes, malformed or missing fields and wrong statuses in both SDKs. The new public type is added to D141's checked exception mapping.
8. **MCP retry hint.** The `agent_action` for `object_store_unavailable` on `ingest`, in both MCP modes, no longer says only "retry with back-off". It says: replay the exact request only if no other write to that document was sent since; with several writers, use a `version_key` and read a `version_key_conflict` as "already stored". The shipped skill (`skills/remember/SKILL.md`) already says this for lost replies; the starter guide matches it.

**Why not a request-receipt table.** A receipt keyed by a caller request id would add a table and a retention policy and duplicate `version_key`. Callers would still have to send the id. A receipt written at commit also cannot prevent the late-arrival case in point 2. Only caller coordination or a compare-and-set precondition can, and nothing needs that today.

**Documentation (same PR as the engine change).** Replace the unqualified "retry is safe" wording with this contract, and keep each statement next to the sentence it qualifies, in:
- the HTTP *Idempotency* section and the `503` row ([`http-api/page.mdx`](../../website/src/app/docs/reference/http-api/page.mdx));
- `POST /ingest` *Errors* ([`ingest/page.mdx`](../../website/src/app/docs/reference/http-api/ingest/page.mdx));
- the errors reference ([`errors/page.mdx`](../../website/src/app/docs/reference/errors/page.mdx)). Its `version_key_conflict` row must no longer advise "use a new key" for a retry, because a new key appends the stale bytes again;
- the ingest guide ([`guides/ingest-files/page.mdx`](../../website/src/app/docs/guides/ingest-files/page.mdx));
- the documents-and-sources concept page ("safe to retry") and the versions-in-force guide ("a harmless retry");
- the MCP `ingest` retry hint (point 8) and the starter guide;
- both SDK reference pages.

D147's "storage failures delete nothing, so a retry can succeed" is qualified in its own entry by this amendment (point 6).

**Tests.** HTTP-level PostgreSQL tests through `POST /ingest` with injected object-store failures. Each asserts the HTTP result, the lineage's versions and latest, the durable work count, and the raw-object state:
- (a) a post-commit cleanup `503`, then B, then a keyless retry of A: a third version (documented);
- (b) the same with a key, where the first attempt's cleanup fails *after* deleting the duplicate: `409` naming A's `version_id`, no new version, no new work; the retry's `write_bytes` recreated the copy under the lineage prefix, and a hard forget of the document removes it;
- (d) `ingest_stored` with a size mismatch whose cleanup fails after deleting the key: `StoredObjectRefusedError(raw_object_deleted=False)`, not `ObjectStoreUnavailableError`;
- (c) a pre-commit `write_bytes` `503`, then B, then a keyed retry of A: `created=True`, landing after B (documented).

SDK parity tests cover `VersionKeyConflict` decoding.

**Reuse boundary (D56):** No converter, blockizer, chunker, Selection, Claimify, embedding, normalizer, or component version or identity key changes.

---

## 7. Public documentation updates (same PR as implementation, D66)

*Qualified by §6.1:* every "retry is safe" statement below holds only within the §6.1 contract (keyless retries replay exactly only for one serialized writer per lineage; keyed retries commit at most one version per key; concurrent writers are not ordered).

Per D66 (`website/` documents only what ships on `main`), the implementation PR updates these six existing docs pages in the same PR:

1. [`website/src/app/docs/reference/errors/page.mdx`](../../website/src/app/docs/reference/errors/page.mdx) — add `503` `{"code": "object_store_unavailable", "message": "object store temporarily unavailable", "retryable": true}` to *Deployment HTTP statuses* (retry with back-off), note `code` and `retryable` decoding on `MemoryApiError`, and note `object_store_unavailable` in *MCP tool errors*.
2. [`website/src/app/docs/reference/http-api/page.mdx`](../../website/src/app/docs/reference/http-api/page.mdx) — add `503` `object_store_unavailable` to *Status codes that can come from any route* and cross-reference *Idempotency* for safe client retries (noting a `503` can arrive after commit, in which case a retry still converges and may answer `created=False`).
3. [`website/src/app/docs/reference/http-api/ingest/page.mdx`](../../website/src/app/docs/reference/http-api/ingest/page.mdx) — add `503` `{"code": "object_store_unavailable", …}` to `POST /ingest` *Errors*, stating that retrying an identical ingest is safe because ingest is idempotent by content, and that a `503` can arrive after commit so a retry may answer `created=False`.
4. [`website/src/app/docs/reference/python-sdk/page.mdx`](../../website/src/app/docs/reference/python-sdk/page.mdx) — document `object_store_unavailable` under `MemoryApiError.code` / `retryable`, noting that the SDK does not auto-retry writes and that callers may safely retry `ingest` on retryable `503` or network errors (a `503` can arrive after commit, in which case the retry converges with `created=False`).
5. [`website/src/app/docs/reference/typescript-sdk/page.mdx`](../../website/src/app/docs/reference/typescript-sdk/page.mdx) — matching `MemoryApiError` `code`/`retryable` note and caller-side `ingest` retry safety (including the post-commit `created=False` note).
6. [`website/src/app/docs/self-hosting/observability/page.mdx`](../../website/src/app/docs/self-hosting/observability/page.mdx) — add `object_store_unavailable` (`ERROR`, no `exc_info`, metadata-only fields including `provider_status_code`) to the Rule 4 list and boundary table.

---

## 8. Acceptance tests

1. **Adapter mapping (`src/tests/adapters/test_minio_store.py`):**
   - Assert `ObjectStoreUnavailableError.__bases__ == (Exception,)` (not `OSError`, `ConnectionError`, `TimeoutError`, `ValueError`, or `RuntimeError`).
   - Parametrized transient `ClientError` matrix across `write_bytes`, `read_bytes`, `iter_bytes`, `storage_class_of`, `sha256_of`, `delete`, `iter_keys`, `remove_empty_folder_markers`, `replace_stream` (`create_multipart_upload`, `upload_part`, `complete_multipart_upload`), `abort_uploads`, `ensure_bucket`, and `purge_objects`: HTTP statuses `408`, `429`, `500`, `502`, `503`, `504`, provider codes `SlowDown`, `ServiceUnavailable`, `InternalError`, `RequestTimeout`, `PriorRequestNotComplete`, `Throttling`, `ThrottlingException`, `TooManyRequestsException`, `BandwidthLimitExceeded`, `"503"`, and HTTP `200` + `InternalError` on `CompleteMultipartUpload` all raise `ObjectStoreUnavailableError` with `__cause__ is error`, fixed message (never echoing provider message/key/bucket canary), and exact `operation`, `cause_type`, `provider_code` (allowlisted or `None` for unknown custom code on HTTP 503), and `provider_status_code`.
   - Parametrized botocore transport & stream errors: `EndpointConnectionError`, `ConnectTimeoutError`, `ProxyConnectionError`, `ReadTimeoutError`, `ConnectionClosedError`, `ResponseStreamingError`, and `IncompleteReadError` (including mid-stream during `read_bytes` and `iter_bytes` `StreamingBody.read()`) all raise `ObjectStoreUnavailableError` with `__cause__` chained and `body.close()` still called.
   - Assert that a transient failure on `put_object` (`write_bytes` and single-part `replace_stream`), `upload_part`, and `complete_multipart_upload` issues **exactly one** client call (no retry), and that `replace_stream` still calls `abort_multipart_upload` on a transient `upload_part` or `complete_multipart_upload` failure before propagating `ObjectStoreUnavailableError`.
   - Update [`test_upload_listing_errors_other_than_not_implemented_propagate`](../../src/tests/adapters/test_minio_store.py#L478-L499): `InternalError` (500) and `SlowDown` (503) now raise `ObjectStoreUnavailableError` (`__cause__ is error`), while `AccessDenied` (403) and `NoSuchBucket` (404) continue to propagate `ClientError`.
   - **Unchanged non-transient & semantic paths:**
     - `write_bytes` `409`/`412`/`ConditionalRequestConflict`/`PreconditionFailed` → `ObjectAlreadyExistsError`.
     - `read_bytes` / `iter_bytes` `404`/`NoSuchKey`/`NotFound` → `FileNotFoundError`; `delete` absence → no-op; `sha256_of` absence → `None`.
     - `NotImplemented` / HTTP `501` → `provider_managed` / `False` on `list_multipart_uploads` and `get_bucket_versioning`, and raw `ClientError` on all other methods (e.g. `abort_multipart_upload`, preserving `test_purge_keeps_unsupported_abort_failure_visible`).
     - Permanent failures (`AccessDenied`, `InvalidAccessKeyId`, `SignatureDoesNotMatch`, `NoSuchBucket`, `BadDigest`, `InvalidRequest`, `SSLError`, `NoCredentialsError`, `before_write` lock/claim loss) propagate unchanged (never `ObjectStoreUnavailableError`).
   - Existing `test_s3_requests_have_configured_bounds_and_no_automatic_retries` continues to assert `config.retries["total_max_attempts"] == 1`.
2. **HTTP API & D158 logging (`src/tests/surfaces/test_http_api_robustness.py`):**
   - `POST /ingest` (both keyless and `source_kind`/`source_ref`), `PUT /documents/{doc_id}/versions/{version_id}/references`, and `POST /documents/{doc_id}/archive` raising `ObjectStoreUnavailableError` answer HTTP `503` with `{"detail": {"code": "object_store_unavailable", "message": "object store temporarily unavailable", "retryable": true}}`.
   - Assert exactly one `rememberstack` `ERROR` record with `error_code == "object_store_unavailable"`, `exc_info is None`, `exception_type == "ObjectStoreUnavailableError"`, `cause_type`, `operation`, `provider_code`, `provider_status_code`, and a secret/key canary in the chained `ClientError` message absent from both HTTP body and logs (Rule 4).
   - Assert a permanent `ClientError` (e.g. `AccessDenied`) is **not** caught by the 503 handler and still leaves the route unhandled (500).
   - Assert retrying the identical `POST /ingest` after the 503 succeeds when no other write to the lineage commits in between (§6.1) (`200`, `created=True` once when the failure was pre-commit, or `created=False` when the first attempt had already committed or bytes already existed).
3. **SDK & MCP parity (`src/tests/surfaces/test_client_sdk.py`, `src/tests/surfaces/test_remember_mcp.py`, `packages/typescript-client/tests/`):**
   - Python and TypeScript clients decode `503` `object_store_unavailable` envelopes before the `/query/*` and `/readiness` branches (on `POST /ingest` and `/query/*` alike) into `MemoryApiError` with `status_code == 503`, `code == "object_store_unavailable"`, and `retryable` taken from the wire boolean (testing both `true` and `false`), reject the code on non-`503` statuses (e.g. `500` or `400`), and send **exactly one** HTTP request on `POST /ingest` (no automatic write retry).
   - Both HTTP-bridge MCP and in-process `surfaces/mcp.py` (`ingest` and `archive_document`) map `ObjectStoreUnavailableError` to `ToolError(code="object_store_unavailable", status_code=503, retryable=True, ...)`, with in-process MCP logging exactly one D158 `ERROR` record (`error_code="object_store_unavailable"`, `exc_info=None`).
4. **Worker retry & dependency backoff (`src/tests/workers/test_worker_error_codes.py` + work-ledger backoff test):**
   - A handler raising `ObjectStoreUnavailableError` (with chained `ClientError("SECRET")` cause) is retried (`RETRY_SCHEDULED` with `worker_item_retry` WARNING while attempts remain; `DEAD_LETTERED` with `worker_item_failed` ERROR on final attempt; `exc_info is None`, `"SECRET"` absent from logs).
   - `_dependency_unavailable(exception=...)` returns `True` for direct and chained `ObjectStoreUnavailableError`, so `WorkLedger.fail` schedules staggered dependency backoff (`>= 60 s` on attempt 1, `>= 20 min` on attempt 2+).
