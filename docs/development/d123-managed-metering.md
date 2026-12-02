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
