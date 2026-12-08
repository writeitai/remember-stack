# Storage capture during and after a forget (2026-12-08)

Non-binding analysis for
[D173](../../decisions.md#d173-a-forgotten-document-leaves-nothing-a-storage-capture-must-match).
The binding rules are in the
[storage capture design §4.1](../designs/storage_capture_consumer_design.md#41-a-capture-during-and-after-a-forget)
and the [forget design §3.3](../designs/archive_and_forget_design.md#33-the-sweep).

## 1. What happened

On 2026-12-08 the daily capture of a hosted deployment refused with
`capture_native_reference_unmatched`. Two other deployments in the same pass
were captured. The refused deployment had forgotten four documents the day
before. No capture of a deployment with a completed forget had run until
then.

The release was 0.22.24, but the cause is older. The catalog query and the
forget statement involved are the same in every release that has both.

## 2. Cause

A forget retires the `content_objects` row of an original that no surviving
version uses (`_RETIRE_ORIGINALS` in `spine/forget.py`). It sets `purged_at`,
clears `mime` and `byte_size`, and rewrites `raw_uri` to
`forgotten/<content hash>`. Nothing is ever stored under `forgotten/`. The
value only replaces the old key, which could contain the document's ID and
file extension.

The capture's reference catalog (`spine/storage_capture_catalog.py`) seeds
one raw reference per `content_objects` row and does not look at `purged_at`.
The consumer (`profiles/managed_storage_capture.py`) marks the seed required,
finds no store item with that key and refuses the whole capture.

The existing capture test did not catch this. Its "forgotten" document is a
soft-deleted row (`deleted_at` set, objects kept), not the result of a real
forget.

## 3. What a forget leaves, for every catalog seed

Read from `spine/forget.py` (`_Sweep.run`, `_SUBTREE`, `_RETIRE_ORIGINALS`,
`_COMPILED_ARTIFACT_STATEMENTS`, `_DEPLOYMENT_FIXTURES`) and the foreign keys
of the schema. "After" means after the sweep's PostgreSQL transaction.

| Catalog seed | Rows after | Objects | Capture today |
| --- | --- | --- | --- |
| `content_objects.raw_uri` | Retired when no surviving version of any lineage uses the content; otherwise unchanged | Purged when retired; kept when still used | **Refuses**: the retired row is a required reference to a key that never exists |
| `document_representations.*_uri` (five locators) | Deleted by the cascade from `document_versions` | Purged with the document's prefix | No seed |
| Source map and derived assets | Not rows: read from the conversion manifest of a seeded `conversion_uri` | Purged with the prefix | Not expanded, because no `conversion_uri` is seeded |
| `document_structure_generations.pageindex_uri` | Deleted | Purged with the prefix | No seed |
| `document_reference_generations.artifact_uri` | Deleted | Purged with the prefix | No seed |
| `documents` (corpus paths and served reading) | Deleted | Folder deleted, shared navigation files rewritten | No seed |
| `knowledge_compilations.session_transcript_uri` | Deleted for each compiled page the sweep rebuilds. **Kept** for a superseded compilation of a page that no longer cites the document; only its summary and suggestions are cleared | Transcript purged in both cases | **Would refuse**: the kept row still names the purged transcript |
| `knowledge_plan_runs.session_transcript_uri` | All of the deployment's plan runs are deleted | Purged | No seed |
| `knowledge_artifacts.*` | Compiled pages marked stale and rebuilt | K repository | The managed consumer refuses any K reference |
| Terminal members (`managed_ingest_outcomes`) | Kept, unchanged. A measurement without an outcome ends as `failed`, reason `source_forgotten` | None | Members as before |

Two rows survive a sweep while naming an object the sweep erases: the retired
original and the kept superseded compilation. The second cannot occur on the
managed consumer today, because that consumer refuses a deployment with a K
repository. It is the same defect and is fixed with the first.

## 4. The window between the transaction and the purge

One sweep commits its PostgreSQL transaction, then refreshes the profiles of
entities it cleared (model calls), then purges objects from the raw and
artifact stores, then deletes the corpus folder (`ForgetHandler.sweep`). If a
purge fails, the next sweep retries it after a delay. A capture that cuts in
between sees the document's objects with no row.

The consumer classifies a store item that no reference names by the engine's
own key grammar (`_unreferenced_class`). For a document in this window:

| Object | Grammar today |
| --- | --- |
| Raw original, direct upload | `raw.unregistered_original`, `raw.unregistered_upload` |
| `document.md`, `blocks.json`, `conversion.json`, `meta.json`, `source_map.json`, `media/…` | `artifacts.unregistered_representation` |
| Conversion checkpoints | `artifacts.conversion_checkpoint` |
| Corpus folder files, shared navigation | `corpus.incomplete_or_orphan`, `corpus.navigation` |
| Structure sidecar `…/<representation>/structure/<generation>/pageindex.json` | **None: refuses** with `capture_writer_class_unknown` |
| Supplied reference body `…/<content hash>/references/<input hash>.ndjson` | **None: refuses** with `capture_writer_class_unknown` |

Every converted document has a structure sidecar, so a cut in this window
refuses for almost any forgotten document. The window is normally seconds to
a few minutes per sweep. The reference body has a second way to be
unreferenced: it is written before its row, so a worker that stops in between
leaves it until the retry.

These two keys are written by `workers/e0.py` and `spine/references.py`. They
are engine writer grammar that the consumer's list missed, not unknown files.

## 5. Alternatives

1. **Seed the retired row as a non-required reference**, as `preparing`
   representations are. Rejected. Nothing can ever match it, so the capture
   would carry a reference that exists only to be ignored, and
   `forgotten/<hash>` would enter the name index as if it were a key.
2. **Delete the row in the sweep instead of retiring it.** Rejected for this
   change. The row is what a later ingest of the same bytes locks, which
   decides the race between that ingest and the sweep (forget design §3.3).
   Changing that protocol to suit a reader is the wrong direction.
3. **Let a capture skip unmatched references or unknown keys**, by option or
   for a class. Rejected. A lost object would then be measured as zero, which
   is the failure the two checks exist to prevent.
4. **Make the capture read the forget record** and subtract what it lists.
   Rejected. It couples the capture to forget's bookkeeping and is not needed:
   `purged_at` already says the bytes are gone, and three other readers use
   it that way (corpus export, the work ledger, re-ingest).
5. **Chosen.** A row is a reference only while it names a kept object: the
   catalog skips retired originals, and the sweep clears the transcript
   locator of a compilation it keeps. Objects not yet purged are classified
   by the writer grammar, completed with the two missing keys.

## 6. What the receiver needs

Nothing. A capture states what is stored at its cut; it is not a list of
changes. A purged original is absent from the reference members and its bytes
are absent from `canonical_object`. The terminal outcome of its ingest is
still a committed row, so it stays a terminal member with the same identity
and receipt digest, and the receiver matches it to the receipt it already
holds. No member kind, field, contract or digest domain changes.

The classification rules do not change either: no native class is added or
renamed, so the classification and mapping digests of an accepted profile are
the same. The source digest changes, as it does with every release.
