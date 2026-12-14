# Large-file uploads from the CLIs and SDKs (Design)

**Status.** Binding on reviewed merge
([D183](../../decisions.md#d183-the-clis-and-sdks-send-files-over-100000000-bytes-through-the-hosts-large-file-upload)).
Design acceptance does not establish shipped behavior. **Analysis.**
[Sending files over 100,000,000 bytes](../analysis/large_file_client_uploads.md).
**Unchosen extension.**
[Lineage and tags for large uploads](../proposals/large_upload_lineage_and_tags.md).

## 1. What this design decides

Today `remember ingest <file>` sends a file of any size in one `POST /ingest`.
remember.dev refuses a request body over 100,000,000 bytes, so a larger file
cannot be sent there from the CLI or the SDKs, although remember.dev stores
files up to 5 GiB. This design makes the same command and the same SDK call
send such a file through the host's **large-file upload**. That is a
multipart upload: the file goes to storage in parts, and the host then
registers it as one document.

It covers both command-line clients (`remember ingest`, from
`uvx remember` and `npx @rememberdev/client`) and both SDKs:

- Python: `MemoryClient.ingest` and `Client.ingest_file`;
- TypeScript: `Client.ingest` and `Client.ingestFile`.

Both behave identically, except for the language adaptations in §8. Nothing
changes for a file of at most 100,000,000 bytes. Nothing changes in the
engine or in the hosted runtime.

## 2. When the large-file path is taken

`MAX_SINGLE_REQUEST_BYTES = 100_000_000` is a public constant of both SDKs.
It is the largest body either client sends in one request.

- The SDK's existing local validation runs first, unchanged.
- The body's size is the length of the bytes the caller passed, or the size
  of the file. The file is opened for reading and its size is read from the
  open file before anything is sent, so an unreadable file fails locally. A
  file that is not a regular file (a pipe, for example) reports size 0 and
  takes one `POST /ingest`, as before.
- **At most `MAX_SINGLE_REQUEST_BYTES`:** one `POST /ingest`, exactly as
  before.
- **Larger:** the client starts a large-file upload (§3). If the deployment
  has no such route, the client sends one `POST /ingest` with every option the
  caller gave, exactly as before. That is the self-hosted case: a stock
  self-hosted engine has no body limit and mounts no `/uploads` route.

## 3. The large-file path, step by step

All API paths are relative to the deployment's API base URL. For a
remember.dev key that is `https://api.remember.dev/d/<deployment>`. The client
reaches them the same way it reaches `POST /ingest`: with the same route
resolution, the same key and the same error decoding.

1. **Start.** Send `POST /uploads` once, with body `{"size": <bytes>,
   "mime": <type>}`. The MIME type is chosen exactly as for `POST /ingest`: an
   explicit `mime`, else inferred from the real path or the filename, else
   `application/octet-stream`.
   - A `404` whose JSON body is exactly `{"detail": "Not Found"}` (the
     engine's answer for a route it does not have) means the deployment has
     no large-file upload. This check runs on the raw response, before error
     decoding. Go to the single request of §2. (The hosted runtime gives the
     same answer for a deployment that serves no ingest at all; the
     `POST /ingest` that follows then fails as it always did there.)
   - Any other `404` is raised. A non-JSON one means the deployment's host
     moved (D136 §8.3).
   - Any other refusal is raised as `POST /ingest` would raise it, keeping its
     code (§6). For example, `413` `upload_too_large` is a file over 5 GiB,
     and the spend and admission refusals keep their own codes.
   - A successful answer is checked before anything is sent:
     - `upload_id` is one path segment of `A–Z a–z 0–9 . _ ~ -`, other than
       `.` and `..`; it is percent-encoded when used in a path;
     - `part_size` is an integer above 0;
     - the part numbers are integers `1..n` in order, where
       `n = ceil(size / part_size)`;
     - every part URL is absolute, without user information, and either
       `https` or `http` on a loopback host (local test hosts).

     A malformed answer raises a `MemoryApiError` naming `POST /uploads`.
     Its message never contains a part URL. If the `upload_id` itself is
     valid, the upload is aborted first (step 5).
2. **Options the upload cannot carry.** The complete accepts only `filename`,
   `title`, `source_path` and `allow_forgotten`; the start takes `size` and
   `mime`. Suppose the call set any of these: `source_kind`/`source_ref`,
   `source_modified_at`, `versioning_mode="living"`, `source_version_ref`,
   `version_key`, `effective_from`/`effective_until`, or a non-empty `tags`.
   Then the client aborts the upload (step 5) and raises an input error. The
   error names those options and says that files over 100,000,000 bytes go
   through the large-file upload, which records filename, title, source path
   and MIME type only. For tags, it adds the way forward: send the file
   without them, then add them with `remember documents tag <doc_id> --add …`
   (`update_document_tags(add=…)` / `updateDocumentTags({add})`). The check comes after the
   start, so that a self-hosted engine, which has no route, still receives
   every option in one request.
3. **Parts.** The client sends each part to its URL with `PUT`:
   - **Bounded.** At most **4 parts are in flight** at once: worker threads in
     Python, a promise pool in TypeScript. The bound is a fixed starting
     value, not a setting.
   - **Read when started.** Part `k` covers bytes
     `[(k-1) * part_size, min(k * part_size, size))`. They are read from the
     file just before the part is sent, or sliced from the caller's bytes.
     The whole file is never held in memory: at most four parts are, about
     256 MiB.
   - **File changed.** A read that returns fewer bytes than the part needs
     means the file changed during the upload. That fails the upload.
   - **The request.** The body is exactly the part's bytes, with
     `Content-Length` set to its length, because the URL is signed with that
     length. The request carries no `Authorization` header, no cookies and no
     `Content-Type`. It does not follow redirects, and the client keeps no
     cookies a storage answer sets.
   - **The answer.** The client keeps the answer's `ETag` header verbatim,
     quotes included. A `2xx` without an `ETag` fails the part.
   - **Failures.** A failed part is retried under §4. A part that still
     fails cancels the other parts, as Ctrl-C does (§8), and fails the
     upload.
4. **Complete.** When every part is stored, the client sends
   `POST /uploads/{upload_id}/complete` with body
   `{"parts": [{"part_number": k, "etag": "<etag>"}, …], "filename": …}`.
   The parts are listed in ascending order. `title` and `source_path` are
   added when given, and `"allow_forgotten": true` only when set. The client
   repeats it only under §4. The answer is validated as the `IngestedVersion`
   that `POST /ingest` returns, and it is the call's result.
5. **Abort.** After a successful start, any failure or cancellation ends with
   `DELETE /uploads/{upload_id}`:
   - It is sent once, after every part request of the upload has stopped.
   - In both languages it has its own deadline of 30 seconds (a starting
     value), independent of the client's request timeout and of the caller's
     signal, which may already have fired.
   - Its result never replaces the original error, and the error keeps its
     class and fields. If the abort fails, Python adds a note
     (`add_note`) and TypeScript adds nothing; storage deletes unfinished
     parts within 7 days either way.

## 4. What is repeated, and when

D141 forbids the SDKs to repeat a write. The large-file path makes exactly
these exceptions. Every other request is sent once, as before, including the
start, the abort and every `POST /ingest`.

| Request | Repeated after | Attempts and waits | Why repeating is safe |
|---|---|---|---|
| Part `PUT` to storage | connection error, timeout, `408`, `429`, `500`, `502`, `503`, `504`, `524` | up to 5 attempts; waits 1, 2, 4, 8 s, or the answer's `Retry-After` when present, at most 60 s | Storage replaces an earlier upload of the same part number, and nothing becomes a file until the complete |
| Complete, refused | `429` | until 30 minutes after the first complete attempt; waits are `Retry-After` kept between 1 and 60 s (5 s if absent) | The host refuses it before reserving, completing or registering anything |
| Complete, outcome unknown | `502`, `503`, `504`, `524`, connection error, timeout | up to 4 more attempts; waits 2, 4, 8, 16 s; within the same 30 minutes. A `429` in between does not use up these 4 | The host registers only the object its `upload_id` names; a second registration answers the same version |

- A `Retry-After` that is not a non-negative number of seconds counts as
  absent.
- The client never waits past the 30 minutes. When the next wait would pass
  them, it stops. It raises the outcome-unknown error of §6 if any attempt's
  outcome was unknown, and otherwise the last `429` as `RateLimited`.
- A `503` whose structured error (D165) says `"retryable": false` is not
  repeated.
- Any other answer to a part fails the upload at once, without a retry. This
  covers `403` for an expired or bad signature and `404` for an upload
  storage no longer knows.
- Any other answer to the complete is raised as `POST /ingest` would raise
  it.
- A `421` is never repeated.
- A complete whose outcome-unknown retries run out raises the
  outcome-unknown error of §6.

## 5. Progress

**The SDK callback.** Python's `on_progress` (`Callable[[int, int], None]`,
called with `sent_bytes, total_bytes`) and TypeScript's `onProgress`
(`({sentBytes, totalBytes}) => void`) are optional arguments of `ingest` and
`ingestFile`. They are called only on the large-file path:

- once with `0` after the start and its checks (§3 steps 1–2) have passed,
  and never on a fallback to `POST /ingest`;
- then after each part is stored, with the total size of the parts stored so
  far.

Calls are serial and `sent_bytes` never decreases. Python calls it on the
calling thread, never on a part worker. A retried part is counted once, when
it is stored. `sent == total` means the complete is next. An exception thrown
by the callback fails the upload like any other failure (§3 step 5).

**The CLIs** print progress on stderr in human mode only. stdout carries the
same JSON result as before. With `--json`, stderr carries only the JSON error
envelope, so no progress is printed. Both CLIs print the same text:

- at the start: `Uploading <file> (<size> bytes) in parts.`;
- while parts are stored, `Uploaded <sent> of <total> MB (<percent>%)`:
  - on a terminal, one line rewritten in place;
  - otherwise, one line each time `floor(percent / 10)` grows, so at most
    ten lines;
- when every part is stored: `Registering <file> with the deployment; this
  can take a few minutes for a large file.`

`<file>` is the last component of the path argument. `<size>` is the byte
count with comma thousands separators, for example `1,073,741,824`. `<sent>`
and `<total>` are decimal megabytes (1 MB = 1,000,000 bytes), rounded half up
to a whole number (`floor((bytes + 500,000) / 1,000,000)`), with comma
separators. `<percent>` is `floor(100 × sent_bytes / total_bytes)`. On a
terminal, a line left open is ended with a newline before the registering
line or any error.

## 6. Errors

| Situation | Python | TypeScript | What the message says |
|---|---|---|---|
| Options the upload cannot carry (§3 step 2) | `ValueError` (CLI: usage failure, exit 2) | `InputValidationError` | Which options, why, and for tags the `documents tag` follow-up |
| A malformed start answer (§3 step 1) | `MemoryApiError` with the answer's status | same | `POST /uploads` returned an invalid answer; never a part URL |
| A part failed after its retries | `MemoryApiError` with the part's status (0 for a network failure), code `upload_part_failed` | same | The part number, the storage host and the status or error class, never the URL; nothing was stored |
| The file changed or became unreadable during the upload | `OSError` (CLI: `file_unreadable`) | the file-system error; for a short read, an `Error` with `syscall` `read` and the path (CLI: `file_unreadable`) | The file changed while it was being sent; nothing was stored |
| The complete's outcome is unknown after its retries | `MemoryApiError` with the status of the last attempt whose outcome was unknown (0 for a network failure), code `upload_outcome_unknown`, `retryable` false | same | The file was uploaded and may still appear as a document; check `remember documents list` before sending it again |
| The host refused the upload (`413` `upload_too_large`, `404` `upload_not_found`, `422` `upload_parts_refused` or `upload_refused`) | `MemoryApiError` keeping the code | same | The host's message |
| The complete was refused (`409` forgotten, `422` unsupported type, …) | the same error `POST /ingest` raises for that answer | same | Unchanged |
| Cancelled (Ctrl-C, `AbortSignal`) | `KeyboardInterrupt`, raised again after the abort | `AbortError` with the signal's reason | The CLIs report `interrupted` (exit 130) with their existing message, which says to check the operation's outcome before rerunning it |

**Keeping the codes.** On the `/uploads` routes both SDKs keep exactly these
codes (§9): a `detail` object with a string `message` and `code`
`upload_too_large` or `upload_parts_refused`, and a `detail` string
`upload_not_found`, `upload_refused` or `object_store_unavailable`. Any other
`detail` is decoded as on every other route. `429` `concurrency_limited` and
the registration's refusals, such as `document_forgotten`, already keep
their codes.

**The shared error mapping.** Both CLIs and MCP hosts turn errors into the
tool-error envelope with `map_error` / `mapError`. That mapping keeps these
codes before every status-based rule (transport, `401`, `403`, `413`, `429`,
`5xx`), so a storage `403` is never reported as the API key's fault and a
storage `429` is never reported as the deployment's rate limit:

| Code | `retryable` | Agent action |
|---|---|---|
| `upload_outcome_unknown` | false | Check `remember documents list` before sending the file again; it may already be stored |
| `upload_part_failed` | true | Nothing was stored; run the same ingest again |
| `upload_not_found`, `upload_parts_refused` | true | Nothing was stored; run the same ingest again |
| `upload_too_large` | false | The file is over 5 GiB, the largest file a deployment stores |

Every message that can carry a URL or a response body is redacted as the
SDKs already redact, and a part's pre-signed URL is never included.

## 7. Credentials and transports

A part URL is a bearer credential: it authorizes writing its part until it
expires (six hours on remember.dev).

- **The API key goes only to the API.** The API key and any other
  `Authorization` value is sent only to the API base URL, never to a part
  URL.
- **Part uploads never use a caller-supplied client.** A caller-supplied
  `httpx.Client` (Python `client=`) or `HttpClient` (TypeScript `client`)
  may carry default headers that hold credentials, so parts never go through
  it.
  - **Python.** Parts use an `httpx.Client` the SDK creates for the upload.
    It is built on the SDK's `transport=` when one was given, so tests and
    proxies see the part requests. Otherwise it uses httpx's default
    transport with environment proxy settings. Its cookie jar accepts no
    cookies. The SDK closes only what it created: a caller's `transport=` is
    never closed.
  - **TypeScript.** Parts use the SDK's absolute-URL transport: the caller's
    `transport`, or the Node transport the SDK built with the caller's
    `agents` (proxies, custom CAs). Neither adds credentials or keeps cookies.
    In `client` mode, parts use a default Node transport created for the
    upload and released afterwards.
- **Part URLs stay private.** A part URL never appears in an exception, a log
  line, a progress callback or CLI output.

## 8. Language specifics

**Python.**

- Parts run on a `ThreadPoolExecutor` with four workers, sharing the upload's
  `httpx.Client`.
- Each part body is a generator of 1 MiB slices with an explicit
  `Content-Length`. httpx then sends the body without chunked encoding, so
  the signed length matches.
- One cancellation flag (a `threading.Event`) serves every worker. The
  generator checks it between slices and stops the part by raising. Retry
  waits are `wait()`s on the same flag, so they end at once when it is set.
- The flag is set when a part fails for good (§3 step 3), and on any
  exception in the calling thread, including `KeyboardInterrupt` and an
  exception from the progress callback. The client then:
  1. sets the flag;
  2. lets parts in flight stop within one slice;
  3. waits for the workers;
  4. aborts the upload;
  5. raises the exception again.
- A `KeyboardInterrupt` during the complete or its waits also aborts and is
  raised again.
- The client's per-phase `httpx` timeouts apply to each request unchanged,
  except the abort's 30-second deadline (§3 step 5).

**TypeScript.**

- Parts run in a promise pool of four. Each part's bytes are read into a
  `Uint8Array` when the part starts, because the transport interface takes
  `string | Uint8Array` bodies.
- The caller's `signal` cancels the parts in flight and the waits between
  attempts.
- On the large-file path `timeoutMs` (default 300,000) bounds **each
  request**: the start, each part attempt and each complete attempt. The
  abort has its own 30-second deadline (§3 step 5). `timeoutMs` is not a
  total deadline for the whole ingest. A total default
  cannot fit a multi-gigabyte upload: 5 GiB at 5 Mbit/s takes over two hours.
  The caller bounds the whole call with `signal` when it wants a total
  deadline.
- The TypeScript CLI turns SIGINT during `remember ingest` into an abort of
  that signal, so Ctrl-C aborts the upload before the process exits. The CLI
  then reports `interrupted` (exit 130), as the Python CLI does.

## 9. The host contract the clients rely on

The routes belong to the host, not to the engine's OpenAPI document (engine
D147 items 4–5). The clients rely on exactly this shape, as served by
ultimate-memory-cloud's runtime (`runtime/src/umc_runtime/uploads.py`,
revision `e8c706fac`):

- **Start.** `POST /uploads` takes `{size: int > 0, mime: str (1–255)}` and
  answers `{upload_id: str, part_size: int, parts: [{part_number: int,
  url: str}], expires_at: datetime}`. Extra request fields are refused.
- **Complete.** `POST /uploads/{upload_id}/complete` takes
  `{parts: [{part_number: int ≥ 1, etag: str}] (≥ 1), filename: str (≥ 1),
  title?: str | null, source_path?: str (≥ 1) | null, allow_forgotten?: bool}`
  and answers `IngestedVersion`.
  - `404` `upload_not_found` is returned for an unknown or foreign upload.
  - `422` `upload_parts_refused` means storage refused the listed parts.
- **Abort.** `DELETE /uploads/{upload_id}` answers `204`, also for an upload
  that was already completed.
- **Refusals.** These use FastAPI's `{"detail": …}` body:
  - `413` with `{"detail": {"code": "upload_too_large", "message": …}}`;
  - `422` with `{"detail": {"code": "upload_parts_refused", "message": …}}`;
  - `429` with `{"detail": {"code": "concurrency_limited", "message": …}}`
    and `Retry-After`;
  - `404` with `{"detail": "upload_not_found"}`;
  - `422` with `{"detail": "upload_refused"}`;
  - `503` with `{"detail": "object_store_unavailable"}`.

  The registration's refusals are mapped as `POST /ingest` maps them, for
  example `409` `document_forgotten`.
- **Parts.** Each part URL takes one `PUT` of exactly its signed
  `Content-Length` and answers an `ETag`.

The clients' tests pin this shape with fixtures. A change to these routes
needs a coordinated client release, which the host's change must name.

## 10. Tests

Both SDKs, with the same fixtures, against an in-process fake of the host
routes and storage:

- **Choosing the path.**
  - A body of exactly 100,000,000 bytes takes one `POST /ingest`.
  - One byte more starts an upload.
  - A file larger than the threshold is never read whole.
- **Fallback.**
  - The engine's exact JSON `404` on start falls back to `POST /ingest` with
    every option.
  - A non-engine `404`, and a JSON `404` with any other detail, raise without
    falling back.
- **Start answer.** A bad `upload_id`, part size, part numbering or part URL
  (plain `http` on a public host, user information) raises without sending a
  part; an answer whose `upload_id` is valid is aborted first.
- **Refused options.** Each option the upload cannot carry, on a host that
  has the route, aborts and raises the input error naming it.
- **Parts.**
  - Byte ranges follow the answer's `part_size`, not a constant.
  - At most four parts are in flight.
  - Every part request lacks `Authorization` and cookies, also after a
    storage answer set a cookie.
  - A caller's injected client is never used for a part, and a caller's
    transport is not closed by the upload.
  - `ETag`s are listed in order.
  - A missing `ETag` fails the part.
- **Retries.**
  - A part is retried on each retryable status and on connection errors,
    honouring `Retry-After`.
  - A part is not retried on `403` or `404`.
  - Five failed attempts abort the upload, and nothing is completed.
  - The complete is retried on `429` with `Retry-After`, and on
    `502`/`503`/`504`/`524`/connection errors up to the bound.
  - Exhausted retries raise `upload_outcome_unknown`; so does running out of
    the 30 minutes on `429` after an unknown outcome.
  - A refused complete, and a `503` whose structured error says
    `"retryable": false`, are not retried.
- **Abort.**
  - A part failure, a file that shrank, a malformed start answer, a refused
    complete and cancellation each send exactly one abort.
  - The abort comes after the part requests have stopped.
  - The original error survives a failed abort.
- **Cancellation.** In Python, a `KeyboardInterrupt` during parts stops the
  parts within one slice, aborts and re-raises. In TypeScript, an aborted
  signal aborts and raises `AbortError`.
- **Progress.**
  - The callback receives `0`, then cumulative stored sizes up to the total.
  - A retried part is counted once.
  - The CLIs print the §5 lines on stderr in human mode, and nothing with
    `--json`. A sparse file one byte over the threshold keeps the CLI parity
    run cheap.
- **Error mapping.** `map_error` / `mapError` keep `upload_outcome_unknown`
  (not retryable) for status `0` and `5xx`, `upload_part_failed` for a
  storage `403` and `429`, and `upload_too_large` for `413`, with the §6
  actions.
- **Decoding.** Only the §6 codes are kept on `/uploads`; any other `detail`
  string there, such as `Forbidden`, is not a code.
- **Secrets.** No error, log line or callback value contains a part URL or
  the API key.

## 11. Documentation

The same pull request as the implementation updates the pages below (D66).
They describe what ships, not this design:

- the ingest guide (`/docs/guides/ingest-files`), replacing "Split the file";
- remember.dev's limits and compatibility pages (`/docs/cloud/limits`,
  `/docs/cloud/compatibility`);
- the CLI and SDK references;
- the generated `llms.txt`.

## 12. Non-goals

- **Large-upload routes in the self-hosted engine.** A stock self-hosted
  deployment takes any size in one request. A self-hosted deployment behind a
  proxy that caps request bodies would be the reason to add them.
- **Resuming an upload in a later process.** An interrupted run aborts, and
  the user runs the command again. The largest file is 5 GiB, and part URLs
  last six hours.
- **Lineage, version and tag options on the large-file path.** The host's
  complete registers one-shot uploads only. Carrying these options is the
  [proposal](../proposals/large_upload_lineage_and_tags.md), with its
  adoption trigger.
- **The browser console.** It uses the same routes from its own code once
  storage answers browser CORS requests. That is outside this repository
  (Rule 3).
