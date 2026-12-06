# D123 managed metering integration

This operator contract accompanies the engine producer for UMC D123. The
engine measures input and certifies processing evidence. UMC owns customer
continuation, funding, rating, and settlement. See the [D123 UMC design](https://github.com/writeitai/ultimate-memory-cloud/blob/61b34b2b8aa341aa78255f6f73b96076b7928723/design/designs/universal-processed-input-meter.md)
and the [synthetic interoperability vectors](d123-meter-vectors.json).

## Release and profile selection

Apply migration `p9_62_0083` before starting the new producer. The release
defaults to managed v3. During the coordinated cut, stop old producers and
collectors and drain pre-cut work and holds under the original protocol.
Configure the same deployment-scoped meter credential and commercial scope
across the managed API, workers, and meter drain. Set
`REMEMBERSTACK_SELFHOST_METER_RECEIPT_VERSION=v4` and provide an operator-owned
JSON object in `REMEMBERSTACK_SELFHOST_METER_PDF_TOKEN_PROFILE`. These are
deployment settings. Set the PDF byte, page, response, and final token bounds
to the jointly qualified release/profile values.

The settings are `max_source_bytes`, `max_pages`, `max_ocr_response_bytes`, and
`max_tokens_per_page`. Each PDF fits one OCR request. Its accepted source
quantity is its page-tree count. Its reserved token ceiling is that count
times `max_tokens_per_page`. The profile binds the converter version,
normalization and tokenizer versions, encoder SHA-256, PDF limits, and layer
profile. The identifier is `d123-<digest>:<layer-profile>`. Compute the digest
over compact sorted ASCII JSON with keys `converter_version`, `encoder_sha256`,
`normalizer_version`, `pdf_limits`, and `tokenizer_version`. `pdf_limits` is
the exact profile object for PDF and null for text. Rate authority must also
pin the engine release and actual runtime and provider settings.

The engine measures strict UTF-8 after collapsing runs from the pinned
Unicode 16 `White_Space` set. `tiktoken==0.12.0` and the verified bundled
`o200k_base` ranks count the complete input with `encode_ordinary`. Text
preflight reads locally and parks without committing conversion artifacts.
The approved conversion verifies the same source bytes and exact count before
chaining paid stages. For PDF the approved worker OCRs the original file,
including text-layer pages. It joins page readings by ascending page index,
including the OCR header and footer where present. Generated blank-page
labels and retained image bytes are excluded. Card routes have no processing
measurement. The engine submits single-source trees because its converters do
not admit archive members or attachments as separate sources.

## Authenticated receipts

POST v4 measurements and outcomes to the existing `/processed-input/measurements`
and `/processed-input/outcomes` endpoints with the deployment's `umc_mi_`
authorization. Canonical bytes are compact sorted ASCII JSON encoded in UTF-8.
Timestamps are aware and rendered in UTC with `Z`. Emit only applicable v4
operands. SHA-256 over those exact bytes is the receipt digest. Historical
v3 receipt rendering retains its original null fields and digest.

UMC can return `parked` until the customer continues the exact quote. To
approve v4 dispatch the authenticated response includes `decision=approved`,
both `processing_hold_id` and `storage_growth_hold_id`, and a
`dispatch_authorization` object. Its fields are `quote_id`, `quote_digest`,
`measurement_digest`, and `dispatch_expires_at`. The engine checks the
measurement digest and expiry before releasing costly conversion or chaining
processing from its verified local text. UMC verifies customer acceptance,
scope, funding, rate and storage policy before granting authorization.

An outcome is immutable and replayed until acknowledged. A successful outcome
binds the measurement digest, committed version, profile completeness and final
tokens. PDF success also binds the count of distinct accepted pages with OCR
text results. Blank text counts as a completed page. Incomplete or over-limit
outputs fail the conversion and emit a failure with a bounded reason.

## Attested read costs

A successful read uses its existing spend lease commit. With
`REMEMBERSTACK_SELFHOST_READ_PROVIDER_COST_ENABLED=true`, the engine includes
the exact aggregate `provider_cost_usd` alongside `embedding_cost_usd` and
`embedding_tokens`. The control plane authenticates the forwarded customer
Bearer and the existing deployment meter token in
`X-Remember-Meter-Authorization`. A document list with no provider calls
reports `"0"`. An unresolved provider attempt leaves the aggregate absent and
logs `read_provider_cost_unavailable`. The receiver can use the embedding
operands on incumbent rates.

The flag defaults to false and requires an HTTPS spend lease URL. Verify the
deployed receiver accepts both cost
operands with the scoped meter credential before enabling it. Check the
enabled sender across all managed read-serving generations before activating
successor rates. A transport retry of the commit reuses the reservation and
the identical body. The replay can finish in the spend worker after the
middleware's response deadline. A failed read releases its reservation.

## Original retained-storage capture

Install the exact release's native guard and catalog reader using the
operator-owned capture roles and new schema pin. The accepted native profile
sets `terminal_member_version` to `v2`. The reader uses the original
repeatable-read cut for the full terminal set, including historical v3 rows
and terminals awaiting ordinary delivery acknowledgement. Each member carries
its original `terminal_contract_version` and ordinary `receipt_digest`.
The capture member, page, manifest, and page-set digest domains advance to v2.
Request, witness, and ACK contracts keep their existing domains. In the UMC
receiver these records travel in the D123 `umc.retained_storage_capture.v3`
envelope. Match the exact authenticated version, measurement ID, outcome and
receipt digest. A matching member is storage evidence for reconciliation.

## Qualification evidence

- The synthetic PDF profile caps a request at 100,000 source bytes, three
  pages and 1,000,000 response bytes. The two-page fixture reserves 64 tokens
  and completes at 0, 1 or 50 tokens. A 65-token result or a missing OCR page
  has a failed outcome. The bounded HTTP fixture records USD 0.002 in the
  provider event for two pages at its configured synthetic USD 1 per 1,000
  pages, including when a billed response exceeds the byte limit.
- PostgreSQL fixtures cover quote parking, expiry before OCR, exact text
  replay, no-op uploads, failure and mixed v3/v4 original-cut members. The
  managed PDF converter version adds `managed-page-order-v1` because it
  sorts otherwise unordered OCR results before rendering. Equal ordered
  content retains its bytes and source-origin inputs. The OSS converter
  versions and the downstream reuse key generations keep their existing
  values. The OCR page reading stays private.
- Paid activation still needs the exact provider model, tariff, retry and
  failed-work allowance, aggregate stage fan-out, provider call budgets, and
  CPU, memory, wall-time, storage and transfer bounds in the actual deployment.
  The response limit and fixture costs are inputs to qualification ticket
  `93b08b8d-a462-4723-b6a5-09d36c1fe7ad`. UMC rating and funded provisioning
  are tracked in `45da5ae3-a6b7-4355-8de1-df48f4eb7c28`.

## Closed provider cost evidence

The managed worker can issue `rememberstack.processed_input_cost.v1` alongside
a v4 receipt. The meter drain waits for acknowledgement of the ordinary v4
outcome before it sends the canonical cost body. Both receipts refer to the
same committed source version and outcome digest. The capture reader uses the
ordinary receipt.

The managed fleet supplies
`REMEMBERSTACK_SELFHOST_METER_SUPPLIER_TARIFFS` as a JSON list on the v4
producer and workers. A blank setting keeps historical metering. An empty
list enables cost proofs for reported-USD providers. A unit tariff specifies
`provider`, `model`, `unit` and a decimal string `usd_per_unit`. Mistral OCR
uses `mistral_ocr` with `page`. Direct Jev uses `typesafe` with
`input_token`. If the requested model is an alias, `serving_model` pins the
exact model identifier the response must report. Configure the qualified tariff before
admitting work. Each tariff's digest is the SHA-256 of compact, sorted ASCII
JSON. The v4 processing profile includes the sorted tariff digests, and the
local measurement retains the full tariff operands. Record the qualified
profile and tariffs with the control-plane catalog before admitting paid
sources. Drain prior producers before changing the fleet settings.

The processing profile also pins the workers' model, routing, request limits,
retry and component settings. A worker with different settings cannot issue
provider work for the earlier profile. The ordinary v4 outcome requires the
current fact projections of the admitted source to finish, including shared
application work. The separate cost ledger also checks those attempts before
sealing.

An application with one incoming source keeps that source's quote even when
another worker in the entity's ordered stream handles the application.
Applications that span several admitted source versions remain operator work.
The application that changed a fact projection owns the paid embedding for
that revision. A newer revision carries forward any open source prerequisites.
Entity-level profile refreshes and fallback projections for unowned revisions
remain in the operator ledger. An ended quote's staged membership can be
retired while other admitted sources reuse the existing application.

A database slot is committed before each paid transport attempt. The slot
retains the owning admission and lease attempt without the request content.
A provider response can resolve it using reported USD or exact returned
billable units and a pinned tariff. A timeout, missing native identity or
failed accounting write leaves the slot unresolved. An unbilled slot needs
an explicit supplier rejection. OCR page completeness and supplier-billed
pages are checked independently, including for blank PDFs.

Mistral OCR's native identity is the `mistral-correlation-id` response
header: real OCR answers carry neither `x-request-id` nor a body `id`. The
header must hold one non-empty value without a comma. An `x-request-id` header
or a body `id`, if present, must agree with it, or the slot stays unresolved.
`usage_info.pages_processed` supplies the billable pages, including blank
pages, and the response's `model` must match the tariff's `serving_model`, or
its `model` when no serving model is pinned.

To investigate exposure, join `managed_provider_calls` to
`managed_ingest_measurements` and `managed_ingest_outcomes` by measurement.
Inspect unresolved slots, late and conflicting resolutions, failed outcomes,
and `provider_cost_close_reason`. Repeated or conflicting reports on an
already resolved slot are recorded separately from the immutable cost
proof. Deployment-wide work and work shared across sources remain in
`cost_ledger`. The cost-attestation outbox records the custody acknowledgement
or permanent rejection. The included storage capture rules classify the
provider evidence tables as operational records.

## By-URL routes: verified reads and provider-call custody

A hosted fleet can convert in a credential-free service that fetches each
source from a pre-signed URL ([D170](../../decisions.md#d170-metered-conversion-by-url-proves-what-it-read-and-runs-paid-requests-only-against-pre-issued-slots)).
Under a v4 profile the worker uses such a route only if it implements
`rememberstack.core.VerifiedUrlConverter`, plus `VerifiedUrlPageCounter` for
PDF. Every other injected route must be the engine's `CardConverter`;
otherwise a profile with `REMEMBERSTACK_SELFHOST_METER_SUPPLIER_TARIFFS`
refuses to build.

1. Counting: the worker refuses a PDF over `max_source_bytes`, then calls
   `count_pages_verified(url, size, sha256)`. The answer is a
   `VerifiedPageCount`: the page count and the `VerifiedRead` (byte length and
   SHA-256) of the object counted. A different size or hash fails the version
   with `d123_canonical_source_changed`; a count outside `1..max_pages` fails
   it with `d123_pdf_page_limit`. The receipt pins the route's `version`.
2. Conversion: the worker asks `provider_calls(mime)` for the paid requests one
   conversion may make. The managed PDF route (`PdfConverter.provider_calls`)
   declares one `mistral_ocr` request for the configured model, billed by
   `page`; text and card routes declare none. An admitted PDF must declare
   exactly one request (`d123_pdf_requires_one_ocr_request`) and any other
   source none (`d123_unadmitted_provider_calls`). Inside provider-cost
   custody the worker commits one durable slot per request, then calls
   `convert_verified(url, size, sha256, mime, hints, custody)`. `custody` is
   None when the attempt has no provider-cost custody. A verified route is
   never handed bytes under a v4 profile: without a pre-signing raw store or a
   recorded size, a text or PDF version that passes the reading and provider
   limits (and is not carded for size under D138) fails with
   `d123_verified_route_requires_url_reading` (media is carded instead; see
   below).
3. The service downloads the object and should refuse a different size or hash
   before any provider request (`VerifiedRead.require`). It runs the engine
   converter inside `capture_provider_calls(grants=custody.grants)` in the
   converter's own thread. An adapter request without a matching grant raises
   `ProviderDispatchDenied` before it is sent, and so does any request after
   the `with` block ends or after `evidence()` is read. The service answers
   with `capture.evidence()` whether the conversion succeeded or failed, and
   with the `VerifiedRead` of what it read. Grants are single-use: the route
   must not resend the same grants after a timeout or a 5xx. A retry is a new
   worker attempt, which issues new slots.
4. The route calls `custody.report(evidence=...)` as soon as the answer arrives
   and before it returns or raises. If the service answers that it refused
   before running any adapter, the route reports every grant as `unused`. A
   timeout, a 5xx, or a transport error without an evidence body is not a
   refusal: the route reports nothing, so those slots stay unresolved. The worker resolves each slot from
   its evidence: `cost` through the pinned tariff, `unbilled` and `unused` as
   unbilled. It then compares the returned read with the version and fails a
   mismatch after the spend is recorded. A PDF conversion that succeeds while
   its OCR grant is reported `unused` fails with
   `d123_paid_request_reported_unused`.

A sent request whose answer is lost has no evidence. Its slot stays
unresolved, so the source never gets a cost proof: if a later attempt
succeeds, the measurement closes with `unresolved_or_conflicting_call`; if the
source fails, it closes with `source_failed`, which never carries a proof. An
OCR answer without a single `mistral-correlation-id` (for example from a
gateway that returns only `x-request-id`) has the same effect: the adapter
cannot name the provider call, so it records nothing for its slot.
`ConversionResult.ocr_page_text` is excluded from `model_dump`; a wire format must carry it explicitly, or every v4 PDF fails
`d123_incomplete_ocr_page_coverage`. The grant and evidence wire shapes are in
the [route custody vectors](d170-route-custody-vectors.json). Under a v4
profile images, audio and video are carded; a verified card route for their
MIME type makes the card in the service when the raw store can pre-sign and
the version has a recorded size; otherwise the worker cards it itself.

## Pending processing quote references

After applying migration `p9_67_0088`, the meter drain advertises
`X-Remember-Meter-Pending-Quote: 1` on v4 measurement requests. The
control plane may return `pending_processing_quote` only on a
`quote_acceptance_required` parked response to an opted-in producer.
The reference contains the quote ID, quote digest, measurement digest,
issuance sequence and expiry. The sequence orders quotes for one receipt even
when the receiver clock changes. The drain checks the digest of the installed
canonical receipt before recording the reference on that receipt's exact
document and version.
An unavailable receiver, a legacy reply, or an expired or mismatched replay
leaves the last verified projection visible until its expiry. A verified
newer issuance supersedes an older reference even if it expires in flight.
A refusal after continuation includes `retired_processing_quote` with that
quote's ID, issuance sequence and measurement digest. This clears that issuance
even when the refused decision arrives before its open-quote replay, and a
refusal of an older issuance leaves a newer quote visible. Approval clears the
reference as part of releasing work.
The drain holds the live source's shared lock through each bounded v4
admission request so a concurrent forget cannot commit before the send.
For a failed or forgotten version it sends a failed outcome through the
terminal outbox, even when the first admission response was lost. The receipt
digest identifies the source without sending its local version ID. If the receiver sees the
failure before its matching measurement, it records the exact deployment and
receipt digests so the delayed measurement ends without a quote or holds. An
already in-flight admission is checked again for deletion before releasing
work. The receiver refuses continuation once it records the terminal outcome.
During the reader-first rollout an older receiver can defer an unseen terminal
receipt with `measurement_unavailable`. The reader retains the original
outcome, checks again after five minutes, and never starts the forgotten work.
Canonical receipt bytes and the two-hold dispatch approval contract stay the
same.

Deploy compatible readers before enabling the response. Apply the new
schema with storage capture paused and its matching native guard and catalog
helpers installed. Register the regenerated native capture profile before
resuming storage capture. The HTTP polling endpoints project only the quote
ID, quote digest and expiry within the authorised deployment.
