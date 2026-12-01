# Transient object-store unavailability (D165)

**Status:** The original object-store error contract is accepted and implemented.
The §6 retry amendment is accepted. PR #704 implements §6.1 and §6.3 and
delivers §6.4 except acceptance test (e). PR #702 delivers the two §6.2
`ingest_stored` cleanup-error fixes and test (e). Both PRs must merge for §6
to be fully implemented.
[PR #704](https://github.com/writeitai/remember-stack/pull/704) ·
[PR #702](https://github.com/writeitai/remember-stack/pull/702)

**Date:** 2026-11-29; amended 2026-12-01
**Decision log:** [**D165**](../../decisions.md#d165-classify-transient-object-store-failures-as-objectstoreunavailableerror)
**Amends:** [Error reporting contract (D158)](error_reporting_contract_design.md), [E0 files & corpus filesystem (§2, §5, §6.5)](e0_files_design.md), [TypeScript client (§4)](typescript_client_design.md), [Document tags (§3.3)](document_tags_design.md), [Effective time (§2)](effective_time_and_section_references_design.md)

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

- **HTTP / bridge MCP** (*for writes, §6.3 replaces the back-off hint; 2026-12-01*): `map_error()` already preserves `MemoryApiError.code` and sets `retryable=True` for `status_code >= 500`, automatically emitting `ToolError(code="object_store_unavailable", status_code=503, detail="object store temporarily unavailable", retryable=True, agent_action="Retry with back-off (3–5 attempts, 2s→30s). If still failing, report an operator outage.")`. For `ingest`, archive and unarchive, §6.3 replaces this hint.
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

*Rewritten 2026-12-01 (amendment, from the post-merge review of PR #693/#695). The original §6 said that retrying a failed `POST /ingest` is safe and converges to `created=False`; that is true only under the conditions in §6.1.*

**Why a `503` can follow a commit.** `UploadIngestor.ingest` and `UploadIngestor.ingest_observed` ([`workers/e0.py`](../../src/rememberstack/workers/e0.py)) write the original with a conditional create (a key already occupied by the same bytes is tolerated), register the version in one catalog transaction (`record_upload`), and only then run `_release_unretained`. That step deletes the copy this ingest wrote when the deployment already keeps those bytes under another raw key. A storage failure in that post-commit step answers `503` for a request whose version is committed. The same ambiguity follows any lost reply: a read timeout, a dropped connection, a proxy `502`/`504`.

**Other HTTP store mutations** are idempotent replacements: `PUT /documents/{doc_id}/versions/{version_id}/references` writes content-addressed NDJSON and replaces the supplied set, and `POST /documents/{doc_id}/archive` / `unarchive` ([`profiles/selfhost.py`](../../src/rememberstack/profiles/selfhost.py)) commit the database change and retain durable `publish_corpus` work before publishing. Repeating one converges to the request's state, so a replay is safe only while the caller serializes mutations of the same target: if another caller unarchived the document, or replaced its references, between the attempts, the replay undoes that change. A replayed reference body is a no-op only when it matches the version's latest reference intent (the pending set when one exists, otherwise the active set). If another caller made B pending while A was active, replaying A cancels B. A body that was rejected (for example an invalid section key) records a new rejected generation on each replay.

### 6.1 What an ingest retry guarantees, and what it does not

**The rule.** The engine has no request identity for ingest. Every ingest request (a first attempt, a retry, or an earlier attempt that is still in flight) is evaluated on its own, when it commits, by the catalog's version selection ([`document_catalog.py` `record_upload`](../../src/rememberstack/spine/document_catalog.py), D55, D140):

- **Without a `version_key`:** the request is a no-op (`created=False`, no new version) exactly when the lineage's latest version (the highest registered version number) is not deleted and has the same bytes. Otherwise it creates a version. A same-bytes version committed by another writer in between also makes a retry answer `created=False`; the answer describes the lineage, not the request.
- **With a `version_key`** (only with an explicit `source_kind`/`source_ref` pair; a one-shot upload cannot carry a key, `422`): at most one version per key exists within a retained `doc_id` ([`effective_time.py` `resolve_version_key_on`](../../src/rememberstack/spine/effective_time.py)). If no version owns the key, the request creates one. If the key's version is the live latest with the same bytes, it is a no-op. Otherwise (another version became latest, the key's version was deleted, or the bytes differ) it is refused with `409` `version_key_conflict`, naming the owner `version_id`.
- In every case the ingest's usual validation still applies (for example `effective_period_conflict`, `effective_time_requires_snapshot`, the forget guards). Neither form orders concurrent writers, and no compare-and-set ("expected latest version") precondition is added; no current caller needs one.

**What callers can rely on.** Version selection above is the engine's rule. The points below are **caller rules**: replay discipline the engine cannot enforce.

0. **Serialization is the precondition for every point below.** A caller serializes its writes to a document when it sends no new write to it, whether an ingest, a retry, or a metadata change (tags, periods, references, archive state), until every earlier attempt can no longer commit. An attempt can no longer commit once the caller holds a terminal reply from the engine itself (a receipt or a definitive refusal) or equivalent evidence. A gateway's `502`/`504` is not terminal: the origin may still commit. A timed-out attempt may still commit, even after a later retry succeeded. Without serialization, writes to one document are unordered, and any interleaving of the attempts can happen. Example: A1 times out, the retry A2 succeeds, the caller removes a tag, then A1 commits late as a no-op and adds the tag back. A successful retry confirms that *a* commit happened. It does not show that earlier attempts are finished.

   **Stable bindings are the second precondition.** Every attempt resolves tag names and IDs again. An ID that is no longer registered falls back to name matching. The selectors must resolve to the same tags across attempts and through registration. A rename, deletion, or reuse of a name can change what a byte-identical replay assigns, even though no write touched the document. A caller that cannot establish stable bindings reports the uncertain outcome and makes a fresh decision. The HTTP, SDK and MCP guidance (§6.3) carries this precondition.

1. **Callers may rely on a keyless retry being a no-op only if every earlier attempt has finished and no other write to the lineage committed since** (serialize writes per lineage through retry resolution). Otherwise its outcome is whatever version selection gives at commit time: it can still answer `created=False` when an intervening commit has the same bytes, and the receipt describes the lineage's latest version, not this request. "Finished" means the caller holds a terminal reply from the engine itself or has equivalent evidence (rule 0). A timed-out attempt may still commit later. In this scenario a stale version appears:
   1. Client 1 sends A; its reply is lost, or it answers `503` after commit.
   2. Client 2 (or client 1 itself) commits B.
   3. A's retry, or the delayed first attempt, is compared with B and appends A again.
   A one-shot upload (no `source_kind`/`source_ref`) follows the same rule. Its lineage is derived from the content hash, so in practice only identical bytes reach it, but a caller who explicitly names it (`source_kind=upload`, `source_ref` = the hash) can append to it.
2. **For writes whose outcome can be ambiguous, choose a `version_key` before the first send** and resend exactly that key with **the same bytes** and parameters on every retry. A caller that cannot reproduce the original bytes (for example a file path whose file may have changed) does not replay; it reports the uncertain outcome. A key with different bytes either creates a version under the old key's identity, when the first attempt never committed, or is refused. Never add a key to a retry of a keyless request: a new key always creates a version. With a key:
   - a retry creates the version only if no attempt committed (late arrival after another writer is possible; duplication is not);
   - a retry is a no-op while the committed version is the live latest;
   - otherwise it answers `version_key_conflict`. If the caller kept the key unique to this logical write and the payload unchanged, that means "your write committed as `version_id`".
3. **A no-op still applies the request's declarations.** Names, tags and effective periods are applied as for any ingest of the latest bytes. A replayed period can reopen one that another writer closed between the attempts, and queue its fact-window review. A no-op can also queue conversion when a component generation has changed since the version was processed. It never creates a version.
4. **A refused ingest (any `409`, or a `422` raised at registration) records no version and queues no work; its catalog change rolls back.** What it leaves in storage depends on where it was refused:
   - *before the object write* (an unknown tag or a tag limit found at preflight, or a forget guard at admission): nothing;
   - *after the object write* (`version_key_conflict`, `effective_period_conflict`, `effective_time_requires_snapshot` against an existing living lineage, or `unknown_tag` / `tag_limit_exceeded` at registration): an unregistered object under the lineage's own prefix (`{doc_id}/{content_hash}/original…`) may remain. `unknown_tag` applies when the selector no longer resolves. If a replacement tag took the same name after preflight, registration can succeed and assign the replacement. The remaining object is a redundant copy when another key already keeps those bytes, or the only copy of bytes new to the deployment. No new object remains when the conditional create found the key already occupied (for example by the registered original of the same bytes), and a forget guard re-checked under the lineage lock tries to purge the copy it wrote (`UploadIngestor._register`; when that cleanup fails before the delete, the copy remains and the refusal is still raised, #702).

   A D159 hard forget **of that document** deletes it, together with every other object under the document's prefix that no surviving version references ([archive_and_forget_design §3.3](archive_and_forget_design.md#33-the-sweep), item 2). The sweep needs a forgettable document: if the refused request was the lineage's first ingest, the rollback also removes the document row, so the object sits under a `doc_id` whose forget answers `404`. **Known limits (pre-existing on `main`, open residuals):** that orphan; and forgetting a *different* document that holds the only registered copy of the same bytes does not reach this object. Example: X holds the bytes, an ingest of the same bytes into lineage Y is refused with `effective_period_conflict`, then X is forgotten; the copy under Y's prefix survives until Y itself is forgotten. Closing this needs either cleanup that is serialized with key adoption, or a forget that searches every prefix by content hash; neither is part of this amendment. Both are recorded as open residuals. An unsynchronized purge on refusal was rejected: it would race with a concurrent ingest of the same bytes that adopts the key, and a purge failure would hide the `409` behind a `503`.
5. **A forget ends the guarantee.** A hard forget (D159) erases the lineage's versions and their keys. While a forget guard is active, a pending replay is refused (`document_forgotten`, or `forget_not_complete` while the forget is still `erasing`). A request carrying `allow_forgotten=true` is a deliberate re-add decision. Replaying it after an ambiguous outcome can re-add content that someone forgot in the meantime, so callers make a fresh decision instead of replaying it. Callers drop pending retries for a document they forget.

**Why not a request-receipt table.** A receipt keyed by a caller request id would add a table and a retention policy and would duplicate `version_key`, and callers would still have to send the id. A receipt written at commit also cannot stop a delayed first attempt from committing after another writer. Only caller discipline (point 1) or a compare-and-set precondition can, and nothing needs that today.

### 6.2 Direct-upload registration (`ingest_stored`, D147, in-process)

The staged key is only an object locator; registration then follows §6.1's version selection like any keyless ingest of those bytes (a writer that commits other bytes to the same lineage in between makes a later registration of these bytes a new version). The engine streams and classifies the staged key, then registers it. Storage and database failures during streaming and classification delete nothing, so a retry of the same key can succeed. Three paths try to delete the key. A retry after them is refused (a refusal is final), or finds the key unreadable (`FileNotFoundError`) when the delete happened. When the cleanup failed before the delete, the key is still readable:

- **A refusal** (size, type, invalid metadata, forgotten identity) tries to delete the refused key (the cleanup can fail before or after the delete), unless a content keeps it as its raw object (a refused re-registration of a registered key leaves it readable), and raises `StoredObjectRefusedError`. **Engine change:** when that cleanup fails, the refusal stays the raised error (`raw_object_deleted=False`), and the cleanup failure is logged as metadata. Before, `ObjectStoreUnavailableError` replaced the refusal. This is the same primary-error rule as the multipart-abort fix. `raw_object_deleted=False` therefore means "deletion not confirmed": the key may be gone or still present. A cleanup that failed before deleting leaves the key in place, so the caller can still read it; a refused key is not retried either way. A host sweep with `discard_unregistered` (absence succeeds) finishes the cleanup.
- **`forget_not_complete` while the forget is `erasing`** tries to delete the staged key (again, the cleanup can fail before or after the delete). Two handlers in [`e0.py` `ingest_stored`](../../src/rememberstack/workers/e0.py) do this: one at admission, one when registration meets a forget that started meanwhile. **Engine change:** `ForgetNotCompleteError`, with its `forget_id`, stays the raised error when that cleanup fails.
- **Post-commit cleanup** (`_release_unretained`): the registration completed and the registered version is authoritative. A retry of the same key raises `FileNotFoundError` only if the cleanup had already deleted the key. If the cleanup failed before deleting, the retry reads the key and converges by version selection.

### 6.3 Clients

**One rule for every client hint.** A write whose outcome is unknown must not be replayed blindly. The outcome is unknown after `object_store_unavailable`, any other `5xx` (including a bridge-generated `502`/`504` while the origin attempt may still be running), a timeout, or a dropped connection. There is no automatic exception. Within a retained `doc_id`, resending a keyed inline ingest with the same reserved `version_key` cannot duplicate a version. It re-applies the request's declarations (tags, names, effective periods), so it is safe only for a caller that serializes every write to that document through retry resolution and whose tag bindings remain stable through registration (§6.1). Every hint (SDK docs, MCP `agent_action`, CLI messages) follows this rule. MCP's existing mapping keeps `retryable=true` on these errors. The hint governs replay. Both SDKs continue to use the wire boolean on a valid object-store `503`, including `false` (§4.2).

- **SDKs.**
  - **Conflict decoding.** Both SDKs decode a `409` into a typed `MemoryApiError` subclass when `detail.code` is exactly `version_key_conflict`, `detail.version_id` is a valid UUID, and `detail.version_key` is a non-empty string. The subclass is Python `VersionKeyConflict` / TypeScript `VersionKeyConflict`; it carries `version_id`/`versionId` and `version_key`/`versionKey` and follows the `RateLimited` pattern.
  - **Other envelopes** keep their existing mapping. For example, `429` stays `RateLimited`, and `409` `effective_period_conflict` stays generic because its `version_id` may name another writer's version.
  - **Tests and contract.** Parity tests cover the valid envelope, wrong codes, malformed or missing fields, and wrong statuses. `VersionKeyConflict` is added to D141's checked exception table ([typescript_client_design](typescript_client_design.md)), to the exported-name inventory checked by `scripts/export_typescript_contracts.py`, and to the generated contracts.
  - **Docs.** The SDK docs show a keyed retry that replays the captured bytes and the original parameters, with tags given by tag ID, under §6.1's stable-bindings precondition: the examples assume the IDs remain registered, and a caller that cannot establish that reports the uncertain outcome and decides afresh instead of replaying, for a caller that serializes every write to the document (ingest and metadata changes) through retry resolution. They also say that re-reading a path that has changed sends different bytes.
- **MCP `ingest`** (both modes). The `agent_action` for an unknown outcome applies these rules in order:
  1. If the request carried `allow_forgotten=true`, or the document may have been forgotten since the first attempt (the agent cannot establish that the same `doc_id` has been retained throughout): do not resend. Report it and ask the user to decide again.
  2. If the body was a `path`: do not resend, because the file may have changed. Report the uncertain outcome, with the path and the key if there was one.
  3. If the request carried a `version_key` that the agent reserved for this one logical write and its body was inline (`text` or `content_base64`): do not resend automatically either. Report the uncertain outcome and say that resending exactly the same call cannot create a second version for that key in the retained document. Tell the user that a replay re-resolves tag selectors at registration and re-applies tags, names and effective periods, so it can assign a different tag or undo an intervening change. The user decides, or a caller that serializes all writes to the document through retry resolution and can establish stable tag bindings through registration decides. A `version_key_conflict` for that key means "an attempt committed as `version_id`". Whether that version is still current is a separate read.
  4. Keyless: do not resend, and do not add a key. Report the uncertain outcome. The document's version history shows only what has committed so far, not what may still commit, so resending is the user's decision.
- **MCP `archive_document` / `unarchive_document`** (both modes). An unknown outcome is reported, not replayed: another caller may have changed the archive state in between. The agent reads the document's current archive state and reports it.
- **CLI.** `remember ingest`, `remember documents archive`, `remember documents unarchive` and `remember documents set-references` print the same guidance instead of the generic back-off hint: the outcome is unknown; check the document (its versions, its archive state, or the version's reference generations) before rerunning; and rerunning `ingest` or `set-references` on a path re-reads the file.
- **Reference writes** (`PUT …/references` over HTTP, the SDK method, and the CLI above; MCP has only the `document_references` read): an unknown outcome is checked against the version's reference generations before anything is resent.
- **Tests.**
  - MCP: both modes, including the `allow_forgotten` branch. A completed intervening B is covered, as is a bridge-generated `504` while the origin attempt is still running.
  - The changed-file case runs through engine-mode stdio (`EngineMcpServer` with `path_ingest=True`; bridge mode has no local `path` ingest).
  - Archive: an intervening unarchive. References: A active, B pending, A's reply lost; the CLI does not advise rerunning A.
  - Keyed MCP ingest: the hint reports instead of resending (cases: another writer closed a declared period, or removed a declared tag, in between).
  - SDK guidance: a keyed retry with a tag name after a registry rename binds the new tag, while the same retry with tag IDs does not; and a retry whose tag ID was deleted and reused as another tag's name binds that tag (documented: bindings must stay stable).
  - SDK guidance: a timed-out keyed attempt A1, a successful retry A2, a tag removal, then A1 committing late re-adds the tag (documented; serialization rule 0).
  - CLI: regressions for `ingest`, `archive` and `set-references`.
- **Shipped guidance.** The shipped skill (`skills/remember/SKILL.md`) and the starter guide say the same.

### 6.4 Documentation and tests (same PR as the client changes)

**Documentation.** Replace every unqualified "retry is safe" statement with §6.1, next to the sentence it qualifies, in:
- the HTTP *Idempotency* section and `503` row ([`http-api/page.mdx`](../../website/src/app/docs/reference/http-api/page.mdx));
- `POST /ingest` *Errors*, effective-period prose, and tag preflight descriptions ([`ingest/page.mdx`](../../website/src/app/docs/reference/http-api/ingest/page.mdx)). A period conflict can leave the original in object storage. Preflight can pass even if a selector no longer resolves at registration or the tag limit has been reached by then;
- the errors reference ([`errors/page.mdx`](../../website/src/app/docs/reference/errors/page.mdx)). Its `422` `unknown_tag` row, and the `POST /ingest` page's own `422` `unknown_tag` row, note the registration-time case. Its `409` rows, and the `POST /ingest` page's own `409` rows, say "no version was recorded" instead of "nothing was stored", and the `version_key_conflict` row no longer advises a new key for a retry;
- the ingest guide, the documents-and-sources concept page, and the versions-in-force guide;
- the `POST /ingest` identity section, whose one-shot example also covers the explicit `source_kind=upload` alias;
- the archive and references routes: replay is safe only for serialized mutations of the same target;
- both SDK reference pages;
- the MCP reference and the CLI reference;
- E0's blanket "re-ingesting an identical file is a `content_hash` no-op" ([e0_files_design](e0_files_design.md)), qualified by the latest-version rule.

**Tests.** HTTP-level PostgreSQL tests go through `POST /ingest` with injected object-store failures. Each asserts the HTTP result, the lineage's versions and latest, the durable work count and the raw-object state:
- (a) post-commit cleanup `503`, then B, then a keyless retry of A: a third version (documented);
- (a2) a refused ingest into Y of bytes only X keeps, then a forget of Y: the copy under Y's prefix is gone; the same followed by a forget of X only: the copy survives (documented limit); and a refused *first* ingest of a new lineage: the object remains and a forget of that `doc_id` answers `404` (documented limit);
- (b) the same with a key, where the first attempt's cleanup fails *after* deleting the duplicate: `409` with exactly `code=version_key_conflict`, the key and A's `version_id`; no new version and no new work. The retry recreated the copy under the lineage prefix, and a hard forget removes it;
- (c) a pre-commit `write_bytes` `503`, then B, then a keyed retry of A: `created=True`, landing after B (documented);
- (d) a keyless first attempt paused before registration, its retry committed, then B committed, then the first attempt resumed: it appends A (documented; point 1);
- (e0) in-process `ingest_stored` whose post-commit cleanup fails after deleting the staged key: the registered version exists, and a retry of the same key raises `FileNotFoundError`; and the same with the cleanup failing before the delete: the retry converges with `created=False`;
- (e) in-process `ingest_stored` with a size mismatch, and with an `erasing` forget forced both at admission and during registration, each with cleanup failing after the key is deleted: the refusal (`StoredObjectRefusedError(raw_object_deleted=False)`, or `ForgetNotCompleteError` with its `forget_id`) is raised, not `ObjectStoreUnavailableError`.

SDK parity tests and MCP tests cover §6.3.

**Reuse boundary (D56):** No converter, blockizer, chunker, Selection, Claimify, embedding, normalizer, or component version or identity key changes.

---

## 7. Public documentation updates (same PR as implementation, D66)

*Retry wording for writes follows §6.3–§6.4* (2026-12-01): the shared `503` row and every write route say the outcome is unknown and point to §6.1 instead of recommending back-off; back-off applies to reads. The items below list only the error-code documentation.

Per D66 (`website/` documents only what ships on `main`), the implementation PR updates these six existing docs pages in the same PR:

1. [`website/src/app/docs/reference/errors/page.mdx`](../../website/src/app/docs/reference/errors/page.mdx) — add `503` `{"code": "object_store_unavailable", "message": "object store temporarily unavailable", "retryable": true}` to *Deployment HTTP statuses* (back-off for reads; for writes the outcome is unknown, see §6.3–§6.4), note `code` and `retryable` decoding on `MemoryApiError`, and note `object_store_unavailable` in *MCP tool errors*.
2. [`website/src/app/docs/reference/http-api/page.mdx`](../../website/src/app/docs/reference/http-api/page.mdx) — add `503` `object_store_unavailable` to *Status codes that can come from any route*; ingest retry wording per §6.4.
3. [`website/src/app/docs/reference/http-api/ingest/page.mdx`](../../website/src/app/docs/reference/http-api/ingest/page.mdx) — add `503` `{"code": "object_store_unavailable", …}` to `POST /ingest` *Errors*; ingest retry wording per §6.4.
4. [`website/src/app/docs/reference/python-sdk/page.mdx`](../../website/src/app/docs/reference/python-sdk/page.mdx) — document `object_store_unavailable` under `MemoryApiError.code` / `retryable`; ingest retry wording per §6.4.
5. [`website/src/app/docs/reference/typescript-sdk/page.mdx`](../../website/src/app/docs/reference/typescript-sdk/page.mdx) — matching `MemoryApiError` `code`/`retryable` note; ingest retry wording per §6.4.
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
   - Assert retrying the identical `POST /ingest` after the 503 succeeds when every earlier attempt has finished and no other write to the lineage commits in between (§6.1) (`200`, with `created` as §6.1's version selection gives it. Keyless: `created=False` exactly when the lineage's latest version is live with the same bytes, for example because the first attempt committed; `created=True` otherwise, even when another lineage already stores the bytes. Keyed: `created=True` when no version owns the key (a fresh key creates a version even when its bytes equal the latest), `created=False` when the key's version is the live latest with the same bytes).
3. **SDK & MCP parity (`src/tests/surfaces/test_client_sdk.py`, `src/tests/surfaces/test_remember_mcp.py`, `packages/typescript-client/tests/`):**
   - Python and TypeScript clients decode `503` `object_store_unavailable` envelopes before the `/query/*` and `/readiness` branches (on `POST /ingest` and `/query/*` alike) into `MemoryApiError` with `status_code == 503`, `code == "object_store_unavailable"`, and `retryable` taken from the wire boolean (testing both `true` and `false`), reject the code on non-`503` statuses (e.g. `500` or `400`), and send **exactly one** HTTP request on `POST /ingest` (no automatic write retry).
   - Both HTTP-bridge MCP and in-process `surfaces/mcp.py` (`ingest` and `archive_document`) map `ObjectStoreUnavailableError` to `ToolError(code="object_store_unavailable", status_code=503, retryable=True, ...)`, with in-process MCP logging exactly one D158 `ERROR` record (`error_code="object_store_unavailable"`, `exc_info=None`).
4. **Worker retry & dependency backoff (`src/tests/workers/test_worker_error_codes.py` + work-ledger backoff test):**
   - A handler raising `ObjectStoreUnavailableError` (with chained `ClientError("SECRET")` cause) is retried (`RETRY_SCHEDULED` with `worker_item_retry` WARNING while attempts remain; `DEAD_LETTERED` with `worker_item_failed` ERROR on final attempt; `exc_info is None`, `"SECRET"` absent from logs).
   - `_dependency_unavailable(exception=...)` returns `True` for direct and chained `ObjectStoreUnavailableError`, so `WorkLedger.fail` schedules staggered dependency backoff (`>= 60 s` on attempt 1, `>= 20 min` on attempt 2+).
