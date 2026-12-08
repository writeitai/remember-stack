# Storage capture during and after a forget (2026-12-08)

Non-binding analysis for
[D173](../../decisions.md#d173-a-forgotten-document-leaves-nothing-a-storage-capture-must-match).
The binding rules are in the
[storage capture design §4.1](../designs/storage_capture_consumer_design.md#41-a-capture-during-and-after-a-forget).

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
sets `mime` to `application/x-forgotten`, clears `byte_size` and rewrites
`raw_uri` to `forgotten/<content hash>`. Nothing is ever stored under
`forgotten/`. The value only replaces the old key, which could contain the
document's ID and file extension.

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
| Terminal members (`managed_ingest_outcomes`) | Kept, unchanged | None | Members as before |
| K: `knowledge_artifacts.git_path`, `curation_path` | The row and its paths are kept; a compiled page is marked stale | The K step deletes the compiled file until it is rebuilt | Not reached: see §3.1 |
| K: `knowledge_compilations.session_transcript_uri` | Deleted for each compiled page the sweep rebuilds. Kept for a superseded compilation of a page that no longer cites the document; only its summary and suggestions are cleared | Transcript purged in both cases | Not reached: see §3.1 |
| K: `knowledge_plan_runs.session_transcript_uri` | All of the deployment's plan runs are deleted | Purged | Not reached: see §3.1 |

For the raw, artifact and corpus stores, the retired original is the only
row that survives a sweep while naming an object the sweep erases.

### 3.1 K rows

The managed adapter binds no K store and refuses a deployment whose
`deployments.knowledge_repo_uri` is set (`_check_native_bindings`). That
check does not prove that no K worker ran. The K planner
(`workers/knowledge_planner.py`) and the K prose compiler
(`workers/knowledge_writer.py`) write transcripts into a transcript store
they are given, which is the artifact store, and need no K repository. The
catalog seeds their rows with the store role `artifacts`, and the managed
profile has classes for them (`audit_operations`, no component). The
consumer would therefore accept such a row while its transcript exists. A
`knowledge_artifacts` row is different: the profile has no class for a K
repository path, so it refuses (`capture_native_class_unknown`).

What keeps K out is that no shipped composition constructs a K worker:
nothing under `profiles/` or `surfaces/` does. A deployment the managed
consumer accepts therefore has no K row and no K transcript, and D173 makes
no rule for them. What a forget would leave of them refuses the capture and
is not passed over (design §4.1).

A consumer that binds a K store would meet these states:

- A stale compiled page keeps `git_path` and `curation_path` while its file
  is gone.
- A kept superseded compilation still has the locator of its erased
  transcript.
- Writer and planner transcripts are written before their rows, and their
  key layouts have no unreferenced class, although the profile lists
  `artifacts.session_transcript`.

## 4. Objects that outlive the sweep's transaction

One sweep commits its PostgreSQL transaction, then refreshes the profiles of
entities it cleared (model calls), then purges objects from the raw and
artifact stores, then deletes the corpus folder (`ForgetHandler.sweep`). If a
purge fails, a later sweep retries it; the delay doubles per failure, from
the quiet period up to 64 times it. Until the purge succeeds the document's
objects are stored and no row names them.

The consumer classifies a store item that no reference names by the engine's
own key grammar (`_unreferenced_class`). For such a document:

| Object | Grammar today |
| --- | --- |
| Raw original | `raw.unregistered_original` |
| Direct upload `uploads/<id>` | `raw.unregistered_upload` when the id has exactly 32 characters, the length the managed runtime's upload API issues. Upload registration accepts 16 to 128 (`workers/e0.py`); see below |
| `document.md`, `blocks.json`, `conversion.json`, `meta.json`, `source_map.json`, `media/…` | `artifacts.unregistered_representation` |
| Conversion checkpoints | `artifacts.conversion_checkpoint` |
| Corpus folder files, shared navigation | `corpus.incomplete_or_orphan`, `corpus.navigation` |
| Structure sidecar `<document>/<content hash>/<representation>/structure/<generation>/pageindex.json` | **None: refuses** with `capture_writer_class_unknown` |
| Earlier sidecar location `<document>/<content hash>/<representation>/pageindex.json`, which the D79 migration kept as the locator of generations that existed then | **None: refuses** |
| Supplied reference body `<document>/<content hash>/references/<input hash>.ndjson` | **None: refuses** |

Every converted document has a structure sidecar. So while a forgotten
document's objects wait for a retried purge, every capture of the deployment
refuses. The reference body has a second way to be unreferenced: it is
written before its row, so a request that stops in between leaves it until
the retry.

These keys are written by `workers/e0.py` and `spine/references.py`. They are
engine writer grammar that the consumer's list missed, not unknown files.

The upload grammar is left as it is. The engine writes no upload key; the
uploader chooses it. The managed profile is qualified on the condition that
the managed runtime's upload API is the only uploader and issues ids of 32
characters. The engine's tests register uploads with other lengths, but
under that condition no writer of a captured deployment does. Widening the
grammar to the 16 to 128 characters that registration accepts would name
keys that nothing writes.

### 4.1 What the grammar cannot fix

The provider's evidence lists the objects that existed at the cut by opaque
path identity, without names. The consumer derives the identity of each key
it knows from a row. For the remaining items it lists the stores' current
keys after the cut, and it reads conversion manifests from the stores after
the cut. An object that existed at the cut and is deleted before those reads
therefore has no name, or no body, and the capture refuses
(`capture_original_item_unmatched`, `capture_manifest_read_unavailable`).

A sweep that deletes objects in the minutes after a cut has this effect, with
or without the changes of D173. Design §6 already settles it: a failed cut is
not repaired and the next cut is taken. Closing it would need the names of
deleted objects from somewhere other than the stores, which the erasure
contract does not keep. A sweep's deletes are short, so the exposure is a cut
that coincides with one.

The same holds for a row that is committed before its object is written. The
structure stage records a generation and then uploads its sidecar; a cut in
between refuses with `capture_native_reference_unmatched`.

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
4. **Make the capture subtract what the forget record lists.** Rejected. It
   couples the capture to the sweep's bookkeeping (collected keys, sweep
   state) and is not needed. The chosen rule reads one fact from `forgets`:
   whether a document has a record.
5. **Skip every row whose `purged_at` is set.** Rejected as too wide. The
   sweep retires a row only when no surviving version uses its content, and
   an ingest that attaches to a retired row revives it. So a retired row with
   a surviving version cannot arise from the current forget. It can exist in
   data upgraded from the earlier forget (D74), which did not count a
   soft-deleted lineage as a user of shared bytes; the archive migration then
   made that lineage a readable archived document. Its original is lost, and
   a capture that skipped the row would pass over the loss.
6. **Chosen.** The catalog skips a row only when it is retired and no
   surviving version uses its content, which is the sweep's own condition for
   retiring it. Objects that outlive the sweep's transaction are classified
   by the writer grammar, completed with the missing keys.

## 6. What the receiver needs

Nothing. A capture states what is stored at its cut; it is not a list of
changes. A retired original is absent from the reference members and its
bytes are absent from `canonical_object`. A forget neither changes nor
removes a committed outcome row, so its terminal member keeps its identity
and receipt digest. The receiver matches it to its receipt, which can arrive
after the capture. No member kind, field, contract or digest domain changes.

No native class is added or renamed, so the rules of the classification and
mapping documents are the same. Their digests change, because the
classification document binds the source digest and the mapping document
binds the classification digest. That happens with every release; the
operator generates and registers the new release's profile as usual.
