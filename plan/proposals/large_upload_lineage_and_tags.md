# Proposal: lineage, version and tag options for large-file uploads

**Status:** not chosen (2026-12-14). Live proposal; see the adoption trigger.
**Builds on:** [D183](../../decisions.md#d183-the-clis-and-sdks-send-files-over-100000000-bytes-through-the-hosts-large-file-upload),
the [large-file upload design](../designs/large_file_client_upload_design.md),
engine D147 (`ingest_stored`), D55 (lineage), D140 (version keys and
effective periods) and D156 (tags). Analysis:
[§4.2](../analysis/large_file_client_uploads.md#42-options-the-large-file-upload-cannot-carry).

## The gap

`POST /ingest` takes a one-shot upload or a version of a stable lineage. A
lineage version carries `source_kind` and `source_ref`, and can also carry
`source_modified_at`, living mode, `source_version_ref`, a `version_key` and
effective periods. Either kind can carry tags.

The host's large-file upload registers its object through
`UploadIngestor.ingest_stored`, which records a one-shot upload with a
filename, title and source path only. Under D183 the clients therefore refuse
those options for a file over 100,000,000 bytes on a host that has the
large-file upload. Example: a 300 MB contract PDF, re-sent each quarter as a
new version of `source_kind=contracts, source_ref=acme-msa`, cannot be sent
to remember.dev from the CLI. A 300 MB file meant to carry
`--tag project:mountable` must be tagged with a second command.

## The idea

Give the stored-object registration the same metadata as `POST /ingest`:

1. **Engine.** `ingest_stored` gains the lineage arguments. With
   `source_kind`/`source_ref` it registers through the same guards, version
   key and effective-period checks and D55 deduplication as `ingest_observed`.
   It also gains `tags` with D156's all-or-nothing check. The object is still
   streamed once and never held in memory. Lineage reuse (Rule 4) sees the
   same converted bytes as for a byte ingest, so no reuse key changes. The
   reuse lifecycle test would prove it on a stored-object version pair.
2. **Host.** The complete route accepts the same fields as `POST /ingest`'s
   query parameters, and passes them through.
3. **Clients.** The refusal of D183 §3 step 2 is removed. Every option travels
   on the large-file path.

## Adoption trigger

Adopt when either of these happens:

- A customer, a connector feeding the hosted API, or an agent workflow needs
  versioned lineage or ingest-time tags for files over 100,000,000 bytes.
- The refusal is reported as a problem in support or by an agent.

Until then, one-shot uploads cover the files people and agents send by hand.

## Cost

This proposal needs an engine change in the ingest path, which a Rule 4
reviewer checks. The host route, and both SDKs and CLIs, change in one
coordinated release.
