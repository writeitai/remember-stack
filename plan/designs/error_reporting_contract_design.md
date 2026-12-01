# Error reporting contract

**Status:** proposed for review (design PR); binding once D158 is accepted.
**Date:** 2026-11-23
**Decision log:** **D158**
**Analysis:** [error_reporting_contract_analysis.md](../analysis/error_reporting_contract_analysis.md)

## 1. Outcome

Every unexpected engine failure becomes either an exception or one ERROR log
record with a stable code, through standard Python `logging`. That is the
engine's whole obligation. **The engine owns no delivery**: no tracker sink,
no queue, no exit drain. Whoever runs or embeds the engine attaches their
tracker to Python logging, which every common error tool reads: Sentry,
PostHog and OpenTelemetry. remember.dev's runtime attaches PostHog this way.

## 2. The contract

**Rule 1: an unexpected failure is raised or logged, never hidden.**

- **Handed to the host:** if the failure leaves the engine as an exception
  (to the server, the caller or the process), the engine does not log it.
  Whoever runs the engine reports what reaches them: Uvicorn's error log,
  the embedder's ASGI wrapper, the process excepthook.
- **Turned into an outcome:** if the engine turns the failure into a
  response, a value, a fallback or a skipped item, it logs it exactly once
  at ERROR on a `rememberstack.*` logger, with
  `extra={"error_code": CODE, ...}`, at the point of conversion. That
  includes a chained exception that later becomes a quiet response, such
  as the graph route's 503.

`pass`, a bare counter or a `None` result alone is not allowed.

**Rule 2: expected outcomes are not errors.** These log at WARNING with an
`error_code`:

- retries that will run again;
- disclosed query boundaries;
- budget, no-route and admission parks.

Cache misses, credential declines and 4xx client errors are not logged as
failures. A degradation that drops paid work or a capability the user sees,
such as a structuring fallback or a missing summary, is an ERROR even when
the document succeeds.

**Rule 3: the code is stable.** `error_code` is a string literal matching
`[a-z][a-z0-9_]{2,63}`, or the `code` attribute of an engine exception class
that declares one (`error.code`). Never derived text such as `str(error)`. Renaming or removing a code is
a breaking change listed in the changelog.

**Rule 4: the message is a fixed sentence.** Identifiers (ids, counts,
stage, lane, `sqlstate`) go in `extra`; document, query or prompt text never
goes in the message. A handler that sends only the exception type, the code
and the stack then still identifies the failure. Where the exception text
itself may carry customer input (including query sandbox, object-store, and
forget failures), the record omits `exc_info` and carries
`exception_type` in `extra` instead.

The record carries what Python logging always carries: message, exception
and traceback, logger name, call site, and the `extra` fields. What a
handler forwards is the handler owner's policy. remember.dev, for example,
forwards metadata only (UMC D107). The engine has no detail switch.

### 2.1 Boundaries the engine logs at

| Boundary | Code | Level |
|---|---|---|
| Worker item fails and a retry is scheduled (`workers/base.py:485`) | `worker_item_retry` | WARNING |
| Worker item fails with no retry left (`:485`) or non-retryable (`:451`) | `worker_item_failed`, or the exception's declared `code` | ERROR |
| Expired lease requeued / dead-lettered by the reaper (`:612`). A failed requeue wake (`:627`) is logged and the sweep continues with the remaining rows | `worker_lease_expired_retry` (WARNING), `worker_lease_expired` (ERROR), `worker_requeue_announce_failed` (ERROR) | as listed |
| Worker finalizer (`:671`), lease renewal (`:257`), usage persistence (`:692`) | `worker_finalizer_failed`, `worker_lease_renewal_failed`, `provider_usage_unrecorded` | ERROR |
| HTTP `ProviderCallError` handler (`surfaces/http_api.py:805`) | `provider_call_failed`; same 503 | ERROR |
| HTTP `ObjectStoreUnavailableError` handler (`surfaces/http_api.py`, [D165](object_store_unavailable_design.md)) | `object_store_unavailable`; 503 with retryable structured envelope (`{"detail": {"code": "object_store_unavailable", "message": "object store temporarily unavailable", "retryable": true}}`); fixed message with `exception_type`, `cause_type`, `operation`, `provider_code` (closed allowlist), `provider_status_code` in `extra` and no `exc_info` (Rule 4) | ERROR |
| Live graph route: `TimeoutError` or `OperationalError` turned into a 503 (`surfaces/http_api.py:1332`) | `graph_query_failed`; same 503 | ERROR |
| In-process MCP `ObjectStoreUnavailableError` in write/archive backends (`surfaces/mcp.py`, [D165](object_store_unavailable_design.md)) | `object_store_unavailable`; retryable `ToolError` (503); same Rule 4 metadata-only `extra` and no `exc_info` | ERROR |
| Multipart abort fails while an upload error is already unwinding (`adapters/selfhost/minio.py`) | `object_store_multipart_abort_failed`. Fixed message with exception class, operation and any allowlisted provider code and HTTP status. The upload error continues to the caller. | ERROR |
| An upload source or download body fails to close during another error (`adapters/selfhost/minio.py`) | `object_store_stream_close_failed`. Same safe fields as failed multipart abort. The primary error continues to the caller. | ERROR |
| A local object write fails and closing the source, closing the temporary file, or unlinking it also fails (`adapters/selfhost/object_store.py`) | `local_object_cleanup_failed`. Fixed message with `exception_type` and `operation`, without `exc_info`. The primary error continues to the caller. | ERROR |
| A corpus publication source fails to close during another error (`workers/corpus_publication.py`) | `corpus_source_close_failed`. Fixed message with `exception_type` and `source_store`, without `exc_info`. The primary error continues to the caller. | ERROR |
| Closing the download stream or temporary spool also fails during staged-upload registration (`workers/e0.py`) | `stored_upload_stream_close_failed` or `stored_upload_spool_close_failed`. Fixed message with `exception_type`, without `exc_info`. The primary error continues to the caller. | ERROR |
| A D165 discard item finds its key kept by a content, which only a previous-release process during a rolling upgrade can cause (`workers/discard.py`) | `discard_object_key_kept`. Fixed message with `processing_id` and `deployment_id`; the key is not deleted and not logged. | ERROR |
| Forget sweep reschedules after a failure (`workers/forget.py`) | `forget_sweep_failed`. Fixed message with exception class, deployment, document and forget IDs, sweep number and typed outage metadata when available. `last_error` stores the class name. | ERROR |
| Forget profile refresh or K redaction sync fails (`workers/forget.py`) | `forget_profile_refresh_failed` or `forget_redaction_sync_failed`. Fixed message with exception class and forget ID. | ERROR |
| Recording an authored-page redaction failure also fails (`workers/forget.py`) | `forget_redaction_bookkeeping_failed`. Fixed message with `exception_type` and `forget_id`, without `exc_info`. The record stays pending for the next K sync. | ERROR |
| K redaction sync or checkout cleanup also fails after a knowledge cycle error (`workers/knowledge_driver.py`) | `knowledge_cycle_redaction_sync_failed` or `knowledge_cycle_checkout_cleanup_failed`. Fixed message with `exception_type` and `deployment_id`, without `exc_info`. The cycle error continues to the caller. | ERROR |
| Removing a private Git mirror or checkout also fails while another error unwinds (`adapters/selfhost/git.py`) | `k_git_directory_cleanup_failed`. Fixed message with `exception_type`, without `exc_info`. The primary error continues to the caller. | ERROR |
| Releasing the Plane-K commit lease fails or finds it lost while a cycle error unwinds (`spine/knowledge.py`) | `k_commit_lease_release_failed`. Fixed message with `exception_type` and `deployment_id`, without `exc_info`. The cycle error continues to the caller. | ERROR |
| Best-effort forget mount invalidation fails (`adapters/selfhost/projection.py`) | `forget_mount_invalidation_failed`. Fixed message with exception class and document ID. | WARNING |
| MCP tool unexpected failure (`_internal_error`, `surfaces/mcp.py:630`) | `mcp_tool_failed`; same tool error | ERROR |
| Query sandbox: a failure that becomes a query result, logged once by the executor on the **original cause**, unwrapping `SandboxRejection` and chained causes. That covers database errors in `surfaces/query_sandbox/executor.py:118`, `:837`–`:944` and operational bridge rejections from `bridge.py:369`. The one exemption: the cause is a budget timeout (the existing `budget_exhausted` classifier: `57014`/`25P04` or an admission timeout) **and** the request's deadline had passed **when the error was first observed**. The executor captures that bit at the first catch, before transaction cleanup. If it is unknown, or the deadline had not passed, the failure is logged. Any other cause is logged, even after the deadline. The record has a fixed message, `sqlstate` and `exception_type`, and no `exc_info` (Rule 4) | `query_database_failed` (database cause) or `query_dependency_unavailable` (bridge provider or projection cause); same wire result | ERROR |
| Live graph: `GraphHydrationError` (`graph_queries.py:77`, quiet 503 at `http_api.py:1324`); `GraphBusyError` (`:73`) | `graph_hydration_mismatch` (ERROR); `graph_capacity_exhausted` (WARNING) | as listed |
| Managed metering: producer credential rejected (`MeterReceiptUnauthorized`, `spine/managed_metering.py:164`, `:423`) | `meter_receipt_unauthorized`; replay continues | ERROR |
| Storage capture, per failed scope (`profiles/storage_capture_batch.py`) | the refusal's declared `code`, else `storage_capture_failed` | ERROR |

Archive and forget tool failures recorded as `mcp_tool_failed` carry the
tool name and exception class only. A non-outage failure during synchronous
archive corpus publication reaches the host with a fixed message and the
exception class. Its provider exception chain is suppressed in the traceback.

The worker's ledger diagnostics (`processing_state.last_error`) and
`worker.run` telemetry usually include the exception chain for operators.
Typed object-store outages and failures in corpus publication, corpus
reconciliation and forget use content-free metadata in both places. These
failures can carry a filename or an object key even if the outer exception
comes from a failed database update. The class, cause class and available
typed outage fields identify the failure. See [D165](object_store_unavailable_design.md#5-worker-classification-srcrememberstackworkersbasepy).

**Storage capture.** The declared codes are the fixed reason strings its
refusals already use: `NativeStorageCaptureRefused`, the managed capture
refusals (`profiles/managed_storage_capture.py:105`),
`ProviderCaptureUnavailable` (e.g. `provider_transport_lost`,
`adapters/fsit_storage_capture_transport.py:378`) and the batch admission
errors. Each class gains a `code` attribute set from the same literal.
Arbitrary exception text never becomes a code.

The per-scope ERROR is logged at first detection, before the batch waits
for peers or provider cleanup. A caller that needs the codes in another
process attaches a logging handler and forwards them; there is no separate
callback API.

## 3. Connecting a tracker (documentation)

[Observability](../../website/src/app/docs/self-hosting/observability/page.mdx)
documents the contract, including the boundary table and the code format,
and shows a few lines of setup for each tool:

- **Sentry, GlitchTip, Bugsink.** The `REMEMBERSTACK_SENTRY_DSN` adapter's
  logging integration strips extras and drops `rememberstack.workers.base`
  records. It reports worker failures from `worker.run` telemetry after the
  ledger transition. Under [D165](object_store_unavailable_design.md#5-worker-classification-srcrememberstackworkersbasepy),
  metadata-only failures yield a synthetic Sentry exception event with the
  exception class and any safe outage fields as tags, grouped by a fingerprint
  of the stage and those fields so unrelated failures do not share one issue. This covers typed storage
  outages and failures in corpus publication, corpus reconciliation and forget.
  Operators who want coded logging events can initialise the SDK with its
  logging integration in a custom entrypoint.
- **PostHog.** A short `logging.Handler` that calls the PostHog SDK's
  `capture_exception` with `error_code` as a property, attached to the
  `rememberstack` logger. For a record without an exception it passes
  `RuntimeError(error_code)`. The page also shows OTLP logs to PostHog Logs
  (`/i/v1/logs`), noting that this feeds Logs, not Error Tracking.
- **Where setup runs.** In Compose, a short bootstrap module, set as the
  service's command wrapper, attaches the handler and then starts the API
  or worker. The engine's own entrypoint logs on `rememberstack.*` rather
  than `__main__`, so setup errors reach the same handler.
- **OpenTelemetry.** Run under `opentelemetry-instrument` (zero-code logs),
  or attach `opentelemetry.sdk._logs.LoggingHandler` to `rememberstack` in
  a few lines.

The examples attach to the `rememberstack` logger at ERROR level, and also
keep a stderr handler so container logs continue.

## 4. Enforcement in CI

**One rule** (a test parsing `src/rememberstack` with `ast`). Every `except`
that catches a failure class (analysis §5.1) must do one of these:

- contain a `raise` that propagates an exception. `raise HTTPException(...)`
  doesn't count: FastAPI turns it into a response, which is a conversion
  that needs a coded log;
- contain a logging call at ERROR (`.error` or `.exception` on a module
  logger) whose `extra` includes `"error_code"` set to a literal matching
  Rule 3, or to `<name>.code`;
- call `_internal_error`, which logs that way;
- carry `# error-contract: <reason>` on the `except` line.

Separately, every `.error`, `.exception` and `.critical` logging call in
`src/rememberstack` passes `error_code` in that form. Whether every branch of a handler is right is checked in review,
not by the rule.

Boundary tests assert the code and level for each row of §2.1, and that
wire responses are unchanged. That includes:

- a sandbox budget timeout whose deadline had passed at first observation
  is not logged; a `57014` observed before the deadline is logged, even if
  cleanup finishes after it; any other cause is logged once, without
  exception text;
- a failed requeue wake doesn't stop the sweep;
- a scope's ERROR is logged before a peer scope finishes;
- an unhandled route exception is not logged by the engine.

## 5. Work list

Analysis §5 is the implementation backlog: the handler tables, the
branch-raising handlers, the 18 ERROR calls and the boundaries. Per-site
precision is reviewed in the implementation PRs. A site found later follows
the same rules in that PR and is added to the analysis; it doesn't reopen
this design.

## 6. Not in scope

- Any delivery in the engine: sinks, queues, drains, exit hooks.
- A detail switch.
- Generalizing the built-in Sentry adapter into an engine delivery API.
- Traces, spans and metrics.
- A central code registry.
- Reporting from the `remember` client CLI.
