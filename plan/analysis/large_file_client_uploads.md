# Sending files over 100,000,000 bytes from the CLI and SDKs (analysis)

**Date.** 2026-12-14. **Status.** Non-binding analysis behind
[D183](../../decisions.md#d183-the-clis-and-sdks-send-files-over-100000000-bytes-through-the-hosts-large-file-upload)
and the [binding design](../designs/large_file_client_upload_design.md).
**Ticket.** Autoboard cdb41cb7.

## 1. The question

An agent runs `remember ingest report.pdf`, or calls `client.ingest(path)` in
Python or `client.ingest({source})` in TypeScript. On remember.dev, any file
larger than 100,000,000 bytes is refused today. What should the CLIs and SDKs
do so that the same command sends a file of any size the deployment can
store, and what must stay unchanged?

AGENTS.md and Autoboard D55 require the CLIs and SDKs to cover every public
API operation. The hosted deployment already serves an upload route for large
files, but neither client calls it. So an agent cannot send a file over
100 MB, although remember.dev can store one up to 5 GiB.

## 2. What exists today

**The clients send one request.** Python `MemoryClient.ingest`
(`src/remember/client.py`) reads the whole file (`Path.read_bytes()`) and
sends it as the body of one `POST /ingest`. The TypeScript `Client.ingest`
(`packages/typescript-client/src/client.ts`) also reads the whole file into
memory and sends it once. Its `timeoutMs` (300 s by default) bounds the whole
operation, including the upload. Neither client ever repeats a write (D141's
safety clause).

**The hosted request cap.** remember.dev answers through Cloudflare's proxy,
and on the Free and Pro plans Cloudflare accepts request bodies of at most
100 MB
([Cloudflare request limits](https://developers.cloudflare.com/workers/platform/limits/#request-limits),
retrieved 2026-12-14). The engine there is configured with the same
100,000,000-byte cap (`ingest_body_max_bytes`) and answers `413`
`body_too_large` before it reads the body. The docs currently tell a user
with a larger file to split it. Splitting changes what is stored: a one-shot
upload's identity is its bytes (CLAUDE.md Rule 4), so each piece becomes its
own document.

**The hosted large-file upload.** Engine D147 item 4 added
`UploadIngestor.ingest_stored`, which registers an object that a client wrote
to the raw store itself. Item 5 lets a host mount its own routes on the engine
app and open them to ingest-scope keys. remember.dev's runtime
(`runtime/src/umc_runtime/uploads.py` in ultimate-memory-cloud; its design is
`task-dispatch-and-portability.md` §7, "Large uploads") mounts three routes
under each deployment's API base URL:

| Route | Body | Answer |
|---|---|---|
| `POST /uploads` | `{size, mime}`; no other fields | `{upload_id, part_size, parts: [{part_number, url}], expires_at}`. Refused with `413` `upload_too_large` over 5 GiB |
| `PUT <part url>` (storage, not the API) | exactly the part's bytes | `200` with an `ETag` header |
| `POST /uploads/{upload_id}/complete` | `{parts: [{part_number, etag}], filename, title?, source_path?, allow_forgotten?}`; no other fields | exactly what `POST /ingest` answers (`IngestedVersion`) |
| `DELETE /uploads/{upload_id}` | none | `204`, also for an upload already completed |

The runtime's details that matter to a client:

- **Parts.** Every part except the last is `part_size` bytes. That is 64 MiB
  today: at least the S3 minimum of 5 MiB and below Cloudflare's 100 MB. Each
  part URL is a pre-signed S3 `UploadPart` request on `s3.mountable.io`,
  signed with that part's exact `Content-Length`. The URLs stay valid for six
  hours. The client never holds a storage key.
- **Complete can be repeated.** If storage no longer knows the multipart
  upload but the object is stored at its declared size, an earlier complete
  finished the upload, so the runtime registers the stored object again.
  Registering the same object again changes nothing and answers the same
  version.
- **Registrations are limited.** At most two completes of one Project
  register at once in an API process. Another complete is refused with `429`
  `concurrency_limited` and `Retry-After: 5`, before anything is reserved,
  completed or registered. The design expects the client to retry it.
- **Registration is slow for large objects.** The engine streams the whole
  object once to hash it. The runtime's design says this "can take minutes
  for 5 GiB".
- **Abandoned uploads clean themselves up.** Storage deletes the parts of an
  upload that was never completed when the upload is aborted, or 7 days after
  it started. The sweeper discards an object that was completed but never
  registered after 24 hours.
- **Metadata is limited.** Size and MIME type are fixed at the start;
  filename, title, source path and `allow_forgotten` at the complete.
  Lineage options are not accepted: `source_kind`/`source_ref`,
  `source_modified_at`, living mode, `source_version_ref`, `version_key` and
  effective periods. Neither are `tags`. `ingest_stored` registers one-shot
  uploads only.

**Self-hosted engines.** A stock self-hosted engine has no body cap unless
the operator sets `REMEMBERSTACK_SELFHOST_INGEST_BODY_MAX_BYTES`, and it
mounts no `/uploads` routes. An unknown route answers the engine's JSON
`404` (`{"detail": "Not Found"}`).

**Storage repeats parts safely.** S3 states: "If you upload a new part using
the same part number that was used with a previous part, the previously
uploaded part is overwritten"
([UploadPart](https://docs.aws.amazon.com/AmazonS3/latest/API/API_UploadPart.html),
retrieved 2026-12-14). mountable.io's gateway does the same. Its end-to-end
test `internal/gateway/s3_e2e_test.go` uploads part 2 again and checks that the
replaced part's chunks are deleted. On abort, S3 warns that "if any part
uploads are currently in progress, those part uploads might or might not
succeed"
([AbortMultipartUpload](https://docs.aws.amazon.com/AmazonS3/latest/API/API_AbortMultipartUpload.html),
retrieved 2026-12-14). A client should therefore stop its own part uploads
before it aborts.

## 3. Alternatives

**A. The clients use the host's large-file upload above the cap (chosen).**
The route exists, has been reviewed, and keeps every guard of `POST /ingest`:
the same key scopes, admission, the same spend hold for the declared size and
MIME type, the same registration and deduplication. The work is all
client-side. The browser console can later use the same protocol.

**B. Raise the single-request limit.** Cloudflare Business allows 200 MB and
Enterprise up to 5 GB (same source). That costs a plan upgrade and still
leaves a cap below 5 GiB on Business. Serving the API from a DNS-only
hostname would drop Cloudflare's protection for every request. A 5 GiB body
in one request also cannot resume or retry any part of itself. Rejected.

**C. The client splits the file into several documents.** This changes the
stored identity, so search results and provenance point at fragments, not at
the file. It also contradicts "the same command". Rejected.

**D. A resumable protocol that survives a process restart** (an upload
journal on disk, or a protocol such as tus). The largest file is 5 GiB, part
URLs last six hours, and the multipart upload is already the unit of
cleanup. An interrupted run aborts and the user runs the command again. A
journal would add state and a recovery path for a rare case. Rejected; no
adoption trigger is recorded, because the hosted route would have to change
first, keeping part URLs or uploads alive beyond one run.

**E. The self-hosted engine also serves `/uploads`.** A stock self-hosted
deployment has no request cap, so it needs no second path. MinIO could
pre-sign parts, but nothing requires that today. This is a non-goal of the
design, not a deferred phase. A self-hosted deployment behind a capped proxy
would be the reason to revisit it.

## 4. Choices within A

### 4.1 When to take the large-file path

Take it when the file is larger than 100,000,000 bytes. That is the hosted
cap, and the exact figure the docs, the console and the runtime already use.
Use the same named constant in both SDKs. A file of exactly 100,000,000 bytes
still goes in one request.

The client cannot know beforehand whether a deployment offers the route, and
no capability endpoint says so. Starting the upload is the probe. A `404`
carrying the engine's JSON error body means the route does not exist
(self-hosted). The client then sends the file in one `POST /ingest`, exactly
as today. Any other `404`, such as an HTML page from a proxy, is the moved-host
signal of D136 §8.3. The client reports that as an error and does not fall
back.

### 4.2 Options the large-file upload cannot carry

Section 2 lists what the complete route does not accept. Four ways to treat
a call that asks for one of those options with a file over the cap:

1. **Refuse before sending anything.** This breaks self-hosted callers, who
   can send such a file in one request today.
2. **Send one request as today.** Self-hosted keeps working. On remember.dev
   the client would read the whole file into memory and push it at a proxy
   that refuses it. The failure is a `413` or a broken connection, after the
   upload time.
3. **Start the upload to learn whether the host has the route; on a host
   that has it, abort at once and refuse clearly.** Self-hosted keeps every
   option. On remember.dev the caller learns within one round trip which
   options to drop. The cost is a start and an abort: the start checks spend
   for the declared size and MIME type, then releases the hold.
4. **Carry the options.** Extend the complete route and `ingest_stored` to
   every `POST /ingest` field. Lineage registration goes through
   `ingest_observed`, which takes bytes, so this means engine changes in the
   Rule 4 reuse path, a runtime change, and both releases coordinated. Or add
   tags with a second call after the complete. That loses `POST /ingest`'s
   all-or-nothing rule, under which an unknown tag stores nothing.

Choice: **3**, with the refusal naming the options and the way forward. For
tags, that is to send the file without them and then run
`remember documents tag <doc_id> --add …`. Option 4 is kept as a proposal
([lineage and tags for large uploads](../proposals/large_upload_lineage_and_tags.md))
with its adoption trigger. One-shot uploads carry filename, title, path and
MIME type, and they are what agents and people send by hand.

### 4.3 Part concurrency

There is a fixed bound of **4 parts at once**. It is a starting value, to be
measured. Each part in flight is held in memory (64 MiB), so the client holds
at most about 256 MiB of file data. Common S3 tools use smaller parts with
more of them in flight; boto3's default is ten concurrent requests of 8 MiB
([TransferConfig](https://docs.aws.amazon.com/boto3/latest/reference/customizations/s3.html),
retrieved 2026-12-14). With parts eight times larger, four in flight already keep a typical uplink
busy, and the host registers at most two files of a Project at once anyway.
It is not a setting: nothing needs to tune it yet.

The parts are read from disk as they are needed, so the whole file is never
held in memory. This is unlike today's single request. If a read returns
fewer bytes than the part needs, the file changed during the upload. The
client stops and aborts.

### 4.4 Retrying a part

A part `PUT` is repeated only after a failure that may be temporary: a
connection error, a timeout, `408`, `429`, `500`, `502`, `503`, `504` or
`524` (a Cloudflare timeout, if storage sits behind one). Up
to 5 attempts, waiting 1, 2, 4 and 8 seconds between them, or the
`Retry-After` the storage gives (at most 60 seconds). Storage replaces a part
number's earlier bytes (§2), and nothing is stored as a file until the
complete. So a repeated part can neither duplicate nor corrupt the file. Any
other answer, such as `403` for an expired or invalid signature or `404` for
an upload that no longer exists, fails the upload at once.

### 4.5 Retrying the complete

D141 says the SDKs never repeat a write. That rule protects calls whose
second send could do something twice. The complete is different, as the
runtime defines it (§2): it can only register the one object its
`upload_id` names, and registering that object again answers the same
version. The two kinds of retry carry different risks:

- **`429` `concurrency_limited`.** The runtime refuses it before doing
  anything, so a retry is a first attempt. The client waits the
  `Retry-After` (5 s when absent) and tries again, for up to 30 minutes in
  total. That allows for several large registrations from other callers.
- **Outcome unknown.** These are `502`, `503`, `504`, `524`, a connection
  error and a timeout. The runtime may still be registering. A retry is safe:
  it waits on the same object's lock and then answers that version. But it
  streams the object again. Up to 4 more attempts, waiting 2, 4, 8 and 16
  seconds, within the same 30 minutes. After that, the client tells the user
  that the file was uploaded and may still appear as a document, and that
  they should check `remember documents list` before sending it again.

The spend hold of a repeated complete is the same as when a user ingests the
same bytes again, which deduplicates to the same version.

**Risk: Cloudflare's proxy read timeout.** Cloudflare answers `524` when the
origin has not responded "before the default 125 seconds Proxy Read Timeout",
and only Enterprise customers can raise it
([Error 524](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/error-524/),
retrieved 2026-12-14). Registration streams the object. If that takes longer
than 125 s for the largest files, the first complete answers `524` while the
registration finishes in the background. Each retry also streams the object
again, so it can time out the same way. The bounded retries and the
outcome-unknown message keep the client honest, but they do not remove this
risk. The live check with a file over 100 MB (ticket cdb41cb7) must measure
registration time at several sizes. If the largest files exceed the proxy
timeout, the fix belongs in the hosted runtime: a complete that answers
before registration finishes, and a way to ask for the outcome later. That
fix is outside this client design.

### 4.6 Abort and cancellation

After a start succeeds, any failure or cancellation ends with one
`DELETE /uploads/{upload_id}`. The client sends it only after its own part
uploads have stopped (§2, S3's warning). The abort is safe in every phase.
Before completion it deletes the parts. After completion the runtime leaves
the upload as it is: the object is either registered or swept after 24 hours.
The abort is sent once. If it fails, the original error is still the one
reported, and the parts expire at storage within 7 days.

What the user is told depends on the phase:

- **Failure while sending parts.** Nothing was stored.
- **Failure or cancellation after the complete was sent.** The file may still
  appear as a document.

**Cancelling.** In Python, Ctrl-C raises `KeyboardInterrupt` in the main
thread. The client sets a flag. Each part body is sent in 1 MiB pieces that
check the flag, so parts in flight stop within one piece. The client then
aborts and raises `KeyboardInterrupt` again. The CLI already maps that to
exit 130 and `interrupted`.

In TypeScript, the caller's `AbortSignal` cancels the requests in flight. The
client then aborts the upload under its own short deadline, because the
caller's signal has already fired, and raises `AbortError`. The TypeScript
CLI turns SIGINT into that signal while an ingest runs.

### 4.7 Progress

Progress counts **bytes stored**: the sum of the parts whose `PUT` answered.
That number is true even when a part is retried; bytes merely handed to a
socket are not. With 64 MiB parts it moves in coarse steps. So the CLI says
at the start how large the file is and how many parts it will send, and it
prints a line when registration starts, because the complete can take
minutes for a large file.

The output goes to stderr in human mode, so stdout keeps the same JSON
result. With `--json`, stderr carries only the JSON error envelope, so the CLI
prints no progress. When stderr is a terminal, one line is rewritten in
place. When it is not (agents, CI logs), the CLI prints a line at each 10%
step, at most ten lines, so the output stays small.

The SDKs expose the same count through an optional callback. It is called
only on the large-file path, after each stored part.

### 4.8 Timeouts

Python's `httpx` timeouts are per phase (connect, read, write, pool) and
apply to each request, so the existing 300 s setting already fits each start,
part and complete.

TypeScript's `timeoutMs` today is a total deadline for the whole operation.
At 5 Mbit/s, a 5 GiB file takes more than two hours, so no single total
default fits. On the large-file path `timeoutMs` therefore bounds each request
(the start, each part attempt, each complete attempt). The caller's `signal`
still bounds the whole upload. The binding design records this as a
TypeScript adaptation.

The abort is different in both languages. It runs after a failure or a
cancellation, when the caller's signal may already have fired, and Ctrl-C
should not wait five minutes on a broken network. So it gets its own short
deadline (30 seconds), independent of both settings.

### 4.9 Credentials

A part URL is a bearer credential for writing that part: anyone holding it
can write the part until the URL expires. The client must:

- send the API key only to the API, never to storage;
- send part uploads without the API's `Authorization` header and without
  cookies;
- never print a part URL in an error, log or exception. Errors name the part
  number and the storage host only.

A client built around a caller's own `httpx.Client` (Python) or `HttpClient`
(TypeScript) may carry the caller's default headers, so part uploads never go
through it. They go through a client the SDK creates for the upload. That
client uses the transport the SDK was given when there is one, so tests and
proxies still see the traffic, and the platform default otherwise.

## 5. Consequences

- No engine change and no runtime change. The CLIs, SDKs, their tests and the
  docs change.
- Reuse keys (Rule 4) are unaffected. The registered version is a one-shot
  upload identified by its bytes, as with `POST /ingest`.
- No read changes (Rule 5).
- The client depends on the runtime's wire shape (§2), which is not in the
  engine's OpenAPI document. The binding design states the shape the clients
  rely on, and the clients' tests pin it. A change to the hosted routes must
  update the clients in the same coordinated release.
- `remember mcp` in engine mode with path ingest passes the bytes it read
  (up to its 256 MiB path guard) to the SDK, so it takes the same path with no
  MCP change.

## Sources

- Cloudflare, request limits by plan:
  <https://developers.cloudflare.com/workers/platform/limits/#request-limits>
  (retrieved 2026-12-14).
- Cloudflare, error 524 and the 125 s proxy read timeout:
  <https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/error-524/>
  (retrieved 2026-12-14).
- Amazon S3, UploadPart:
  <https://docs.aws.amazon.com/AmazonS3/latest/API/API_UploadPart.html>
  (retrieved 2026-12-14).
- Amazon S3, AbortMultipartUpload:
  <https://docs.aws.amazon.com/AmazonS3/latest/API/API_AbortMultipartUpload.html>
  (retrieved 2026-12-14).
- boto3 `TransferConfig` defaults (`multipart_chunksize` 8,388,608,
  `max_concurrency` 10):
  <https://docs.aws.amazon.com/boto3/latest/reference/customizations/s3.html>
  (retrieved 2026-12-14).
- Amazon S3, multipart upload limits:
  <https://docs.aws.amazon.com/AmazonS3/latest/userguide/qfacts.html>
  (retrieved 2026-12-14).
- ultimate-memory-cloud `runtime/src/umc_runtime/uploads.py` and
  `design/designs/task-dispatch-and-portability.md` §7 at `e8c706fac`.
- fsit `internal/gateway/s3_multipart.go` and `s3_e2e_test.go` at `592d24a0`.
