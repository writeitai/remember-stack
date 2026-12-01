# Transient object-store unavailability (D165)

**Status:** accepted; implemented. §6 amended 2026-12-01 (accepted; not yet implemented).
**Date:** 2026-11-29
**Decision log:** [**D165**](../../decisions.md#d165-classify-transient-object-store-failures-as-objectstoreunavailableerror)
**Amends:** [Error reporting contract (D158)](error_reporting_contract_design.md), [E0 files & corpus filesystem (§2, §5, §6.5)](e0_files_design.md), [TypeScript client (§4)](typescript_client_design.md), [Archive and forget (D159 §3.3, §3.6)](archive_and_forget_design.md), [D147 direct-upload registration](../../decisions.md#d147-a-deployments-engine-is-built-from-explicit-settings-and-can-run-beside-others-in-one-process)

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

- **HTTP / bridge MCP:** `map_error()` already preserves `MemoryApiError.code` and sets `retryable=True` for `status_code >= 500`, automatically emitting `ToolError(code="object_store_unavailable", status_code=503, detail="object store temporarily unavailable", retryable=True, agent_action="Retry with back-off (3–5 attempts, 2s→30s). If still failing, report an operator outage.")`.
- **In-process MCP (`surfaces/mcp.py`):** `_LocalWriteBackend.ingest` ([`mcp.py:148-174`](../../src/rememberstack/surfaces/mcp.py#L148-L174)) and `_LocalDocumentArchiveBackend` ([`mcp.py:195-212`](../../src/rememberstack/surfaces/mcp.py#L195-L212)) catch `ObjectStoreUnavailableError`, log the same single D158 `ERROR` record (`error_code="object_store_unavailable"`, fixed message, `exc_info=None`, same safe `extra`), and raise `MemoryApiError(status_code=503, detail="object store temporarily unavailable", code="object_store_unavailable", retryable=True)`. `handle_memory_write_tool` / `handle_archive_tool` then map it to the identical retryable `ToolError` without double-logging (`mapped.code` is not `internal_error`).

---

## 5. Worker classification (`src/rememberstack/workers/base.py`)

In [`Worker._run_claimed`](../../src/rememberstack/workers/base.py#L455-L627):
- Only `NonRetryableHandlerError` and `ProviderAccountingError` dead-letter immediately (`:507-550`); every other exception hits `except Exception:` (`:551`) and is already classified `retryable=True`. No worker handler wraps `ObjectStoreUnavailableError` as `NonRetryableHandlerError`, and every handler except `forget.py` lets it propagate to `Worker._run_claimed`.
- **One targeted change in [`_dependency_unavailable`](../../src/rememberstack/workers/base.py#L59-L97):** Add `ObjectStoreUnavailableError` to the `__cause__` walk so it returns `True`. Today, botocore `ClientError`, `EndpointConnectionError`, `ConnectionClosedError`, `ResponseStreamingError`, and `IncompleteReadError` all return `False`, causing an object-store outage to burn through `max_attempts` on short `2s, 4s, 8s` backoff. With `dependency_unavailable=True`, [`WorkLedger.fail`](../../src/rememberstack/spine/work_ledger.py#L804-L813) applies the existing staggered dependency-outage backoff (60 s first retry, 20 min cooldown with up to 1.2× jitter) so tasks survive transient storage outages without dead-lettering.
- **Forget sweeps (`workers/forget.py:338-350`):** `ForgetHandler.handle` catches `Exception` itself, logs `forget_sweep_failed`, writes `type(error).__name__` to the forget record's public `last_error` field (`record_error`), and schedules its own uncapped follow-up retry sweep (`self._retry(...)`) rather than using `WorkLedger.fail` / `_dependency_unavailable`. Under D165, a transient object-store outage during a forget sweep records `"ObjectStoreUnavailableError"` in `last_error` (replacing raw botocore class names such as `"ClientError"` or `"EndpointConnectionError"`), and forget sweeps continue retrying on their own schedule.
- **D158 worker logging is unchanged:** retries log `worker_item_retry` at `WARNING` and final-attempt dead-letters log `worker_item_failed` at `ERROR`, carrying `exception_type="ObjectStoreUnavailableError"` and `exc_info=None` (Rule 4), while `processing_state.last_error` retains the full traceback including the chained botocore cause for `remember ops inspect` — except for `discard_object` items (§6.3), whose error text is metadata only.

---

## 6. Ingest after a commit, refused originals and retries

*Amended 2026-12-01.* The first version of this section let an ingest answer `503` after its catalog
transaction had committed: E0 deleted its redundant copy of already-kept bytes after the commit, and
an outage during that delete failed the request. A late retry could then add a stale version if
another writer had committed in between (lineage at A; the failed request committed A; another
writer committed B; the retry of A created a third version). Now the engine finishes its own cleanup
durably, and the caller contract is §6.1.

### 6.1 What a caller can rely on

- **A `503` `object_store_unavailable` from an ingest means nothing was committed; retrying is safe.**
  No object-store call follows the transaction that registers the version (§6.2); at most a discard
  item for an unneeded object (§6.3) was committed before the failed call. After that
  commit the request answers with the committed receipt (`IngestedVersion`).
- **When the caller cannot know whether the commit happened** (timeout, dropped connection, lost
  answer, another `5xx`), a lineage ingest (`source_kind`/`source_ref`) is exactly-once only with a
  [D140](effective_time_and_section_references_design.md) `version_key`, whose semantics are
  unchanged: the key names at most one version of the lineage; a retry with the same key and bytes
  creates no version while that version is the latest (its tags and declared period are applied
  again, as for any D55 no-op) and otherwise answers `409` `version_key_conflict` naming the owner.
  Without a key, each request is decided when it commits (D55), so a late retry can add a version if
  another writer committed meanwhile. One-shot and direct uploads need no key: their lineage is their
  content, so a retry adds no version unless that lineage's latest version changed in between (a
  removal, or a sourced ingest naming the same `upload` identity). A retried direct upload whose
  object was already discarded as redundant fails to read it rather than registering anything.

There are no caller-side serialization, tag-stability or replay rules.

### 6.2 What an ingest writes

Each content (SHA-256 of the bytes) keeps one raw object, recorded on its `content_objects` row: the
*kept* object, the only one a forget purges by key.

1. **Byte ingest** (`ingest`, `ingest_observed`) validates the request and checks the refusals it
   can decide from the catalog (the D159 guard, D156 tags, D140 version-key ownership, a declared
   period start another version holds, and the lineage's versioning mode) before writing, so a resent refused request writes nothing; the
   registration checks them again. It writes the original only when no live (not retired)
   `content_objects` row keeps a raw object for the content, so an unchanged re-ingest (the
   2026-11-28 incident path) makes no object call. It writes `<doc_id>/<content_hash>/original<suffix>`
   with a conditional create that accepts an existing object, so a retry after a failure before the
   commit reuses the first attempt's object. When that key was discarded before (§6.3) it writes a
   fresh key instead. If a forget retires the content between the lookup and the registration, the
   registration rolls back and E0 writes the original and registers again. A byte ingest that
   skipped its write has no object, so it records no discard item on any outcome below.
2. **Direct upload** (`ingest_stored`, D147) registers the client's object at `uploads/<id>`.
3. **Registration** is one catalog transaction and ends in one of three ways:
   - the request's key is (or becomes) the kept object;
   - another key is kept: the request's object is redundant, and **the same transaction records a
     discard item for it** (§6.3);
   - a refusal at registration (D159 `document_forgotten` or `forget_not_complete`, D156
     `unknown_tag` or `tag_limit_exceeded`, D140 `version_key_conflict`, `effective_period_conflict`
     or `effective_time_requires_snapshot`, or, for `ingest_stored`, a discarded key, §6.3; a byte
     ingest starts again instead): the transaction rolls back to
     a savepoint taken before the lineage row is created or locked, so no lineage, reference binding
     or version survives; then, under the key lock taken again and unless a content keeps the key,
     **a discard item for the object the request wrote or found at its key is committed**, and only
     then is the refusal raised.
4. **`ingest_stored` refusals decided before registration** (declared size, content type, invalid
   metadata, either guard result) commit the discard item, with the content hash already computed, in their own
   transaction before raising. If that fails, the caller gets the database failure, and a repeat
   repeats the refusal.

E0 itself deletes nothing, and no object call follows the commit that registers a version; a
refusal is not delayed by an outage. `StoredObjectRefusedError.raw_object_deleted` is `True` when the
engine has committed the object's discard item and `False` when a content keeps the key.

### 6.3 Discard items

A discard item is a work-ledger row in a new unlaned stage, `discard_object` (target kind
`raw_object`, target id derived from the deployment and the key, the key in the payload, the
object's content hash in `content_hash`, empty when unknown). No existing stage fits: the forget sweep
is keyed by a forget record. The ledger does the rest: the item commits with the transaction that
decided it, is woken on commit (a host that delivers work by push announces the request's new work
even when the route then raises a refusal), claimed under a lease and retried; an object-store
outage takes §5's dependency backoff, and there is no practical attempt cap (as for forget), so an
outage delays the delete but never drops it. Every recording inserts a new item (its component
version carries a fresh ID), so a key discarded again after an earlier item finished is deleted
again. The stage is served by the `llm` worker class with the other unlaned stages. An expand-only
migration (D160) adds the stage and target labels and builds, concurrently (D161), a partial index of
unfinished items by deployment and content hash and an index of `content_objects` by deployment and
raw key, for the "does any content keep this key" check.

The handler purges the exact key (`purge_objects`: the current object, retained versions and
unfinished multipart uploads; absence succeeds), then clears the key from the item's payload, so a
finished item keeps no file extension; an item without a key has nothing left to delete. It also
skips a key a content keeps, a defensive check the rule below makes redundant. A failure still goes
through the worker's ordinary failure path, so an outage gets the ledger's dependency backoff, but for
this stage the worker writes to `processing_state.last_error` and the logs only the exception class
and, for `ObjectStoreUnavailableError`, its allowlisted fields (`operation`, `cause_type`,
`provider_code`, `provider_status_code`) in the `ClassName: …` form the ledger's error
classification reads; never a traceback or an exception message, which could quote the key
(D158 Rule 4).

**A discarded key is never reused.** "Check unregistered, then delete" could race a registration of
the same key: a retry's conditional create finds the object still there and its registration commits
just before the delete. Recording an item and making a key the kept object both take a
transaction-scoped PostgreSQL advisory lock on a hash of a fixed prefix, the deployment and the key
(released at commit or rollback), and:

- an item is recorded only while no content keeps the key;
- a registration never makes a key that has an item (in any status) the kept object.

Whichever transaction locks second sees the other's committed result, so once an item exists its key
is never kept again, and the handler's delete and forget's purge (§6.4) cannot be overtaken, with no
lock in either. Locks are taken in one order: the lineage row, the key's advisory lock, then the
`content_objects` row; recording an item outside a registration takes only the key lock.
Consequences:

- A byte ingest whose key has an item (a retry after a `409` that refused the same bytes) writes a
  fresh key `<doc_id>/<content_hash>/<random>/original<suffix>`, `<random>` being 32 lowercase hex
  digits, under the lineage's prefix, so the
  lineage's forget sweeps it. If an item for the request's key appears between E0's lookup and its
  registration, the registration rolls back, commits a new item for the object it wrote or found,
  and E0 starts again from the lookup, at most three times in all; past that the ingest raises a
  `RuntimeError` (HTTP `500`), after committing nothing but discard items. Storage capture (D152) classifies an
  unregistered fresh key as an unregistered original, like the first key.
- `ingest_stored` of a key with an item is refused with `StoredObjectRefusedError` wrapping
  `RawKeyDiscardedError` (upload again under a new key) after committing a new item for the object,
  because it may have landed after an earlier item finished; a key whose content is already kept
  under another key answers the kept version as before and records a new item.
- `UploadIngestor.discard_unregistered` (D147) records an item with an unknown content hash and
  returns `True`, or returns `False` when a content keeps the key. Hosts no longer serialize
  registration and discard of a key.

### 6.4 Forget

Each forget sweep (D159 §3.3) reads the unfinished (not yet succeeded) discard items whose content
hash is one of the record's or unknown, or whose key is under the forgotten document's prefix, and
purges those exact keys with the document's objects. Because a key with an item is never kept,
purging it needs no check, and the keys are never written to the record. After the purge the sweep
marks those items succeeded (setting `finished_at`, clearing `defer_reason` and `lease_until`)
and clears their keys and error text, so the
ledger keeps no forgotten document ID or file extension once the forget completes; a worker still
running such an item then finds its attempt finished and records only the usual lease-lost
warning. A sweep that removes such bytes has found residue, so the
record completes only after a sweep after the quiet period finds none; bytes of an unknown-hash
item outside the document's prefix (an abandoned upload) are purged in every sweep but are not
counted as residue, so unrelated uploads cannot keep a forget from completing. Later bytes of forgotten
content come only from an ingest that passed the first guard before the hide and still runs after
the quiet period (the existing D159 limit); a direct upload after the hide is refused at a guard
check and gets an item. Refused uploads therefore leave no forgotten bytes.

### 6.5 Stated limits

- An ingest that wrote its original and failed before its commit (database failure, crash) leaves the
  original unregistered until a retry registers it or is refused; a retry that finds the content
  kept meanwhile skips its write and leaves it too. Never retried, it is swept with its
  lineage's prefix if that lineage is forgotten; under a never-registered lineage it stays until an
  operator removes it, and an abandoned direct upload until the host discards it. A retry that has to
  write a fresh key (§6.3) leaves the failed attempt's fresh key the same way. Storage capture counts
  these as unregistered originals.
- §6.1's exactly-once limit when the commit outcome is unknown.

Other HTTP store mutations are unchanged: references (`PUT …/references`) are content-addressed and
replace the set idempotently; archive and unarchive commit their change and durable `publish_corpus`
work before publishing, and repeating either is idempotent.

### 6.6 Alternatives considered

- **`503` after the commit plus a caller contract** (serialized writes, stable tags, keys chosen
  before the first send, no automatic replays): moves an engine cleanup problem onto every caller.
- **Request receipts** for every ingest: D140 already gives exactly-once to callers who need it.
- **Retrying the delete in the request:** an outage can outlast any request.
- **A discard intent before every write, swept after a delay:** races any registration slower than the
  delay (a timing assumption).
- **A lock in the handler and an object check at registration:** both hold a database transaction
  across an object call (D161) for what the never-reuse rule gives with database work alone.
- **A fresh random key for every write:** every retry after a failure before the commit would leave
  another copy; only a write after a discarded key uses one.
- **A deterministic chain of successor keys** instead of a fresh key after a discard: a client that
  resends a refused request extends the chain each time, and every later lookup walks it.

**Reuse boundary (D56):** no converter, blockizer, chunker, Selection, Claimify, embedding,
normalizer, component version or identity key changes. Content hash, `doc_id` and the D55/D140
version decisions are unchanged; only where and when an unneeded original is deleted changes.

---

## 7. Public documentation updates (same PR as implementation, D66)

Per D66 (`website/` documents only what ships on `main`), the implementation PR updates these six existing docs pages in the same PR:

1. [`website/src/app/docs/reference/errors/page.mdx`](../../website/src/app/docs/reference/errors/page.mdx) — add `503` `{"code": "object_store_unavailable", "message": "object store temporarily unavailable", "retryable": true}` to *Deployment HTTP statuses* (retry with back-off), note `code` and `retryable` decoding on `MemoryApiError`, and note `object_store_unavailable` in *MCP tool errors*.
2. [`website/src/app/docs/reference/http-api/page.mdx`](../../website/src/app/docs/reference/http-api/page.mdx) — add `503` `object_store_unavailable` to *Status codes that can come from any route* and cross-reference *Idempotency*: on an ingest it means nothing was committed, so a retry is safe; for a write whose outcome is unknown, a D140 `version_key` gives exactly-once (§6.1).
3. [`website/src/app/docs/reference/http-api/ingest/page.mdx`](../../website/src/app/docs/reference/http-api/ingest/page.mdx) — add `503` `{"code": "object_store_unavailable", …}` to `POST /ingest` *Errors*: nothing was committed and retrying is safe; after a timeout or lost answer, use `version_key` for exactly-once (§6.1).
4. [`website/src/app/docs/reference/python-sdk/page.mdx`](../../website/src/app/docs/reference/python-sdk/page.mdx) — document `object_store_unavailable` under `MemoryApiError.code` / `retryable`: the SDK does not auto-retry writes, a caller may retry `ingest` after this `503` (nothing was committed), and after a network error a lineage ingest is exactly-once only with `version_key` (§6.1).
5. [`website/src/app/docs/reference/typescript-sdk/page.mdx`](../../website/src/app/docs/reference/typescript-sdk/page.mdx) — the matching `MemoryApiError` `code`/`retryable` note and the same `ingest` retry guidance.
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
   - Assert retrying the identical `POST /ingest` after the 503 succeeds (`200`, `created=True` once).
3. **SDK & MCP parity (`src/tests/surfaces/test_client_sdk.py`, `src/tests/surfaces/test_remember_mcp.py`, `packages/typescript-client/tests/`):**
   - Python and TypeScript clients decode `503` `object_store_unavailable` envelopes before the `/query/*` and `/readiness` branches (on `POST /ingest` and `/query/*` alike) into `MemoryApiError` with `status_code == 503`, `code == "object_store_unavailable"`, and `retryable` taken from the wire boolean (testing both `true` and `false`), reject the code on non-`503` statuses (e.g. `500` or `400`), and send **exactly one** HTTP request on `POST /ingest` (no automatic write retry).
   - Both HTTP-bridge MCP and in-process `surfaces/mcp.py` (`ingest` and `archive_document`) map `ObjectStoreUnavailableError` to `ToolError(code="object_store_unavailable", status_code=503, retryable=True, ...)`, with in-process MCP logging exactly one D158 `ERROR` record (`error_code="object_store_unavailable"`, `exc_info=None`).
4. **Worker retry & dependency backoff (`src/tests/workers/test_worker_error_codes.py` + work-ledger backoff test):**
   - A handler raising `ObjectStoreUnavailableError` (with chained `ClientError("SECRET")` cause) is retried (`RETRY_SCHEDULED` with `worker_item_retry` WARNING while attempts remain; `DEAD_LETTERED` with `worker_item_failed` ERROR on final attempt; `exc_info is None`, `"SECRET"` absent from logs).
   - `_dependency_unavailable(exception=...)` returns `True` for direct and chained `ObjectStoreUnavailableError`, so `WorkLedger.fail` schedules staggered dependency backoff (`>= 60 s` on attempt 1, `>= 20 min` on attempt 2+).
5. **No `503` after the commit; durable discard; forget (§6), each failing on the code before the 2026-12-01 amendment:**
   - With the content already kept under another key, an `ingest_stored` (and a byte ingest that lost the first-write race) whose redundant-object delete would fail answers its receipt, not an error, and leaves one `discard_object` item committed with the version; a byte ingest of content already kept makes no object-store call.
   - The `discard_object` handler purges the key (retained versions included), retries an `ObjectStoreUnavailableError` with dependency backoff and leaves only metadata in the ledger's error text, and clears the key from its payload; a self-hosted `llm` worker claims and completes an item.
   - Each registration refusal (D159 `document_forgotten`/`forget_not_complete`, D156 `unknown_tag`/`tag_limit_exceeded`, D140 `version_key_conflict`/`effective_period_conflict`/`effective_time_requires_snapshot`) and each `ingest_stored` refusal commits a discard item for the object the request wrote or found at its key (also after a conditional create found it) and makes no object call; a byte ingest refused before writing records none; a refusal whose item cannot be recorded raises the database failure; a key discarded again after its item finished gets a new item.
   - A key with a discard item is never made a kept object: a byte-ingest retry after a refusal writes a fresh key and registers it, and `ingest_stored` of that key is refused and records a new item, also after the earlier item finished.
   - A forget of content whose refused copy is still pending deletion (the store failing for the item), of content in a `discard_unregistered` object, and of a lineage with a refused draft of other bytes leaves no object with those bytes and no discard item holding a key when the forget completes.
   - Storage capture classifies an unregistered fresh key as an unregistered original.
   - A refused first ingest of a new lineage leaves no `documents` row and binds no pending references; a resent request refused for a version key, a period start or the versioning mode writes nothing and records nothing.
   - PostgreSQL-backed tests run the registration, refusal, item and forget paths against the real catalog.
