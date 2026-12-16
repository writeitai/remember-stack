# Engine-owned retained-storage captures

**Status: accepted; the managed reference consumer is implemented.**
This is the complete consumer contract. The current integration and its
functional validation limits are recorded in
[the implementation documentation](../../docs/development/storage-capture-managed-assembly.md).
Operators independently qualify deployed source, stores, clocks and costs
and accept the commercial mapping.
[Analysis and source boundary](../analysis/storage_capture_consumer_20261111.md).
The broader growth-permission proposal remains unchosen
([scope boundary](#8-what-this-decision-does-not-adopt)).

## 1. Problem, decision and ownership

A provider can prove which stored entries existed at an instant; it cannot
decide which are the engine's canonical sources, failed copies, knowledge or
projections. A processing success cannot describe all retained bytes either:
a card, unchanged upload, failed conversion or privacy operation can retain
resources without a successful paid processing receipt.

The engine owns one read-only capture consumer. It joins a native engine view
and qualified store evidence for one deployment at one requested UTC instant.
It classifies every retained reference and observed resource, checks the
complete sets in both directions, and publishes immutable evidence. Native
reference/allocation meaning and completeness remain in this open-source
library. An operator receives content-free quantities and evidence identities,
and decides funding and permitted commercial mapping through D61. No port can
create a document, decide E/K/P truth or fabricate a native commit.

The same contract covers the two maintained substrate families. The self-host
adapter supplies qualified local/store evidence; the managed reference adapter
supplies authenticated provider evidence. Their required capabilities are
identical. A configured store without a qualified consistent-view capability
returns unsupported; an ordinary directory listing, S3 listing, latest counter
or old collector is never a fallback. This limitation concerns the storage
evidence capability, not ordinary unmetered memory correctness or reads.

Capture remains available for parked, deletion/reconciliation and privacy
work. It does not require a customer storage top-up merely to observe existing
resources. The operator provisions and accounts for collection/evidence work.
No price, minimum, new customer quota, debt permission or free interval is
introduced.

## 2. One typed input and one original view

An engine request has exactly:

- contract: rememberstack.storage_capture_request.v1;
- deployment_id, an actual engine UUID32;
- cut_at_unix_us, an unsigned decimal-string UTC microsecond instant;
- store_binding_digest, schema_profile_digest, classification_digest and
  native_capture_profile_digest;
- operator_mapping_digest, naming the operator's independently accepted
  component mapping, never caller-authored byte totals or prices.

The capture identity is SHA256 of the contract's ASCII bytes, one NUL byte and
canonical request JSON. Same identity/different input conflicts. Bindings
identify the native PostgreSQL store and every configured canonical, artifact,
corpus and K store,
with role, exact store identity and admitted representation/profile. No
customer prefix or filesystem display name repairs an incomplete binding.
An absent component is zero only when configuration and the closed writer
profile prove that the component cannot exist.

The operator invokes the one library operation
StorageCaptureCatalog.capture_once(request). Scheduling and invocation
authority belong to the deployment
operator; no daemon, new task queue or release coordinator is added. The
operator can batch independent deployments at the same instant; one
deployment's missing evidence never authorises another's bytes.

Before the earliest possible cut, acquire the qualified native engine
mutation/schema/maintenance guard. Its original transaction checks an absolute
native deadline before acquiring locks and remains alive through the full
engine clock-uncertainty interval. The profile pins
the required SHARE/DDL/maintenance exclusions, supported index access methods
and extension writers. An advisory convention or MVCC view alone cannot freeze
physical allocation. Unsupported/background writers refuse qualification.

The guard uses one fixed owner-installed native operation with minimal EXECUTE
authority for the scoped collector LOGIN, not an owning-role password or
arbitrary SQL/table names in the API. It derives the deployment and closed
relation set from native state and the installed profile. Preserve actual
LOGIN attribution. Neither a customer key nor a caller-supplied role/clock
enlarges that authority. The original transaction's finite lock, statement and
transaction bounds must fit the original boundary budget; no reconnect or
late re-lock continuation is permitted.

While that guard holds, establish one original read-only repeatable engine
view and record its backend/transaction/snapshot identity and actual native
acquisition-before/acquisition-after clock bracket. Pin extraction relations
against DDL for that view. Sampling time when enumeration starts is not its
acquisition time. Read and spool every qualified PostgreSQL allocated-byte
value, including pg_relation_size/pg_total_relation_size reconciliation, while
the short guard still excludes writers across the cut. These immutable physical
records live outside the measured customer set before that guard releases.
Repeatable read and an AccessShare extraction pin do not freeze physical file
sizes against subsequent DML; later enumeration must not resample those sizes
and label them as the earlier cut.
The first consistent snapshot of that repeatable-read transaction must be
acquired under the guard. Any earlier role/configuration query ends its own
transaction before this view begins; locking after an earlier SELECT would
not refresh a frozen view. The native guard also excludes the actual engine
migration/partition/maintenance entry points; table locks alone are not a
promise against unaccounted schema or extension changes.

Arm the one provider invocation early enough for its own qualified boundary.
The two systems independently establish their witnesses around the same T.
Release the engine's short guard after its own continuity/bracket and definite
release evidence; do not wait for the provider's long materialisation or
final manifest. The provider never calls back into the engine. Stream complete
reference/classification/member pages through the
same original engine view. No later reader pool or exported-handle handoff
recreates the view. The view has the profile's finite native lifetime and
measured retention/I/O envelope. Loss, expiry or a missed cut gives no completed
historic capture. Never hold the guard while enumerating millions of entries,
waiting for model work, delivering evidence, obtaining funds or receiving ACK.
Materialise the two sides independently after their short releases. Complete
the engine result only when the finished provider witness also proves the
required overlapping bracket, release, scope and complete pages. Provider
failure makes this attempted engine capture unavailable; it does not justify
retaining the engine guard or reconstructing an older cut. No extra early
provider callback/API is needed.

## 3. Provider boundary and complete matching

The provider capability captures one nonempty exact set of distinct filesystem
IDs in one organisation and cell. Cardinality belongs to its qualified native
transport/batch/work bounds, not a customer quota or an integration's role count.
The managed adapter consumes that one fsit D63 protocol and independently
requires its exact three distinct raw/artifacts/corpus role filesystems (D159 removed
the separate forget store).
It rejects missing roles, extra requested scope and implicit sibling expansion;
other provider consumers need not pad their own valid scope to three.
Its request remains fsit-capture-v1 with the existing
organisation UUID32, literal cell ID, sorted canonical filesystem IDs and
cut_at_unix_us. Each filesystem is sixteen bytes encoded as 26 lowercase
unpadded base32 characters; decode/re-encode exactly. Path and alias framing
uses those decoded bytes, never a synthetic UUID alias.
The same three-ID request retains exactly the same canonical bytes and hashes;
there is one current protocol/decoder, not a compatibility path.

The agreed item boundary has exactly filesystem_id, path_id, version_id,
entry_kind, logical_bytes, inline_bytes, alias_group and storage_flags.
Entry kinds are regular, directory and symlink; a hard link retains its
resolved supported kind plus an alias group. Non-links use explicit null
alias_group. Size/inline integers are unsigned decimal strings. The five
independent boolean flags are metadata_gzip, inline_content, chunk_backed,
chunk_manifest and remote_backed. Mixed flags remain explicit. Unsupported or
contradictory modes, device/FIFO/socket/irregular representations, malformed
link ownership or unknown integer values refuse rather than being normalised.
Version identity binds both original stored byte rows when a link is resolved.

The provider owns the decoder and durable page/manifest wire implementation;
the engine adapter validates that one versioned protocol, not a second
decoder or substitute API. The complete manifest binds request/scope,
qualified provider/filer/schema profile, actual writer/process lifecycle,
both original views, clock/guard/release evidence, one explicit scoped set per
requested filesystem (three under the managed binding), counts and ordered page
digests, completion and expiry. One empty set is
not a missing set. Page ordinals are contiguous and replay returns the exact
same immutable result. The authenticated transport/current scoped grant
proves origin/authority; a digest alone does not.

The engine derives path identities for its known keys under that exact
capture/filesystem and matches references to provider items in both
directions. Duplicate members, absent canonical entries, inconsistent
versions/sizes, unproved aliases or unknown entries cannot become zero.
Distinct stored copies remain distinct even when content hashes match.
A qualified alias collapses only one demonstrated stored origin, not provider
resource counters or unrelated logical references. Names, contents, symlink
targets and owning-role query results never leave the provider boundary.
Several logical references may name one stored version: retain those reference
members while counting that actual stored origin only once.

Resource facts remain separate: filesystem retained/pending/sealed counters;
chunk groups by pending/uploading/sealed and deletion mark; multipart groups
by open/completing/committing/aborting with upload/registered-part counts and
bytes. Sealed is a subset of retained, not an extra charge; uploading bytes
remain a reservation until sealing records actual size. Groups preserve zero,
state and deletion distinctions. Cross-scope, negative, overflowing or unknown
states refuse. These dimensions overlap and are never summed into billable
logical bytes. Their witness records the ORIGINAL resource-view acquisition
bracket separately from namespace acquisition and extraction duration. They
are not asserted to be all physical resources at the requested cut.

The self-host adapter must supply equivalent complete, authenticated immutable
store evidence under its qualified native snapshot/journal profile. A mutable
local walk or a generic S3 listing after guard release does not meet it.
Qualifying that concrete substrate mechanism is mandatory; this interface does
not claim that current LocalFS/S3 adapters already provide it.

## 4. Component meaning and commercial mapping

For PostgreSQL, the engine closes the schema and writer inventory for its exact source.
Relations resolve by catalog ancestry and approved partition templates/bounds,
indexes by pg_index and TOAST by reltoastrelid. Count each qualified physical
fork/file once and reconcile the physical-table pg_total_relation_size sum.
Partitioned parents/indexes have no payload of their own. Sequences, WAL,
system/catalog/extension side resources and operational evidence remain
separate. Do not replace allocated bytes with row-length estimates or
subtract guessed dead/free pages.

Purpose classification distinguishes canonical raw/referenced artifacts,
truth-defining provenance, K repository origin/history, P3 durable origin,
staging/failed attempts, paid-work checkpoints,
audit/operations, scratch/rebuilds, caches and serving replicas. Hot/cold
placement is a different field. The closed source inventory, not a name
prefix, owns these classes. Unknown/mixed purpose remains explicit and cannot
be assigned a fictional physical row fraction.

The operator mapping may select only qualified engine-owned purposes for its
four component totals. It cannot classify memory truth, silently include
excluded operator resources or suppress their cost. A mixed physical root
without an accepted exact mapping yields no chargeable component result.
The captured allocation/purpose remains evidence; it is not zero.

Under D155 and D185, corpus capture reads `documents.corpus_paths` and the
served document's publication inputs (including nullable
`documents.corpus_pinned_path` and `content_objects.byte_size`) in the original
native view. A recorded folder is only a cleanup target until its nullable
marker matches the current export revision and its recorded set is exactly the
desired folder (at `corpus_pinned_path` when pinned).

- **Converted readings (`sources` or `full`, including promoted files):** expand
  known original/derivative files through the hash-bound immutable E0 conversion
  manifest and check `original<suffix>` against `content_objects.byte_size`;
  never use mutable corpus metadata as publication authority.
- **Served unconverted originals (`files_only`, or a `files_only` document whose
  promotion has not yet committed a representation):** no conversion manifest
  exists, so capture derives the expected three-file folder directly from the
  native database view and registered raw metadata: `original<suffix>` as
  `documents.corpus_original` (checked against `content_objects.byte_size`,
  excluding the mounted copy exactly once via `corpus_original_copy_bytes`
  alongside the once-counted `canonical_raw` original), `document.json` as
  `documents.corpus_derivative` (`p3_origin`), and `_index.md` as
  `corpus.navigation` (`p3_origin`). Promotion adds converted derivatives inside
  the same pinned folder while keeping `original<suffix>` classified once as
  `documents.corpus_original`. While an update, promotion publish, archive or
  forget leaves the marker cleared or the document unselected, the folder's
  objects classify as excluded `staging` (`corpus.incomplete_or_orphan`), never
  as a second original or unknown writer class.

Separate native classes identify corpus original copies, derivatives and
navigation (`projection_origin`, `p3_origin`), while canonical raw originals
remain `canonical_raw` in `canonical_object`. No new native class, storage
component or capture manifest version is introduced for `files_only`. Shared
type/topic/radix `_index.md` and root `llms.txt` are navigation. Other objects
beneath D155 document folders, including stale, updating, deleted/forgotten and
unrecorded folders, are excluded `staging`. Unknown keys outside that writer
grammar refuse completion. The marker retains D155's once-published meaning and
accepted late-request repair race, rather than asserting a whole-tree snapshot.
[Classification rationale](../analysis/live_corpus_storage_capture_20261114.md).

Serving a durable P3 origin in place does not create another physical copy.
An additional staging/served tree is a distinct operator replica. Distinct
raw/artifact and P3 objects stay distinct resources even when their payloads
match; the operator's accepted mapping determines permitted inclusion without
invented content-hash deduplication. K uses qualified actual repository object/
pack ownership and retained byte evidence, not one charge per checkout.

Only a complete capture with a current matching mapping may produce the four
operator component amounts and their checked sum. Missing qualification,
unknown representations or incomplete classification produces no valid billing
snapshot. Observations may still be retained as explicitly unqualified
diagnostics. The operator's existing missing-data policy owns consequences.

### Original-file breakdown (D177)

The four measured totals describe storage resources. Two subsets distinguish
source files from the additional data created by the engine. A native capture
can report both without reading more file bodies or requesting a second cut.

| Field | Included bytes |
| --- | --- |
| `canonical_raw_bytes` | Included `canonical_object` origins in `raw` classified as `canonical_raw`. |
| `corpus_original_copy_bytes` | Included `p3_origin` resources matched to `documents.corpus_original` under the current publication witness. |

Derive these counts from the exact included resource set used for the four
components. Each store, resource identity and version contributes once, even
when several native references name it. Conflicting classes that disagree on
subset membership refuse capture. Staging objects, obsolete corpus copies and
other excluded resources remain outside both subsets. Distinct origins stay
distinct even when their content matches.

The managed profile's mapping selects the manifest format. Keep
`rememberstack.storage_mapping.v1` unchanged. The closed
`rememberstack.storage_mapping.v2` requires `manifest_contract` equal to
`rememberstack.storage_capture.v3` in addition to the v1 mapping fields. Hash
the complete mapping under its own domain and bind it through the request's
`operator_mapping_digest`. Changing the format therefore changes the capture
identity. A v2 mapping requires native terminal-member v2. A v1 mapping
continues to select the legacy manifest that matches the native terminal
version. Reject any other pair before the original cut.

A v3 manifest carries a required, closed `retained_byte_breakdown` object
with exactly the two fields above. Both values are canonical unsigned decimal
strings and each is at most its enclosing component amount. Zero is explicit.
Hash the canonical manifest body without `manifest_digest` using the
`rememberstack.storage_capture.v3` domain and the existing NUL framing. Use
`rememberstack.storage_capture_page.v2` pages and the
`rememberstack.storage_capture_set.v2` digest. Refuse v1 pages in this
manifest. v1 and v2 manifests refuse any `retained_byte_breakdown` key,
including null. Legacy bytes and digest preimages remain exact.

On completion and replay, derive the expected manifest contract from the
accepted profile for that capture's request. Verify the profile-derived
request, including its mapping digest, equals the original request and that
the manifest contract equals the expected one. If the matching original
profile is unavailable or the contract differs, refuse replay. Use the existing
durable manifest and v2 pages without reopening native or provider state. ACK,
terminal and provider evidence encodings keep their existing domains. A
consumer checks the attested counts, bounds, and digest binding. The opaque
public members carry no independent corpus-original classification.

### 4.1 A capture during and after a forget

A forget ([D159](archive_and_forget_design.md#3-forget)) erases a document in
steps. The request hides it. A sweep then deletes its rows in one PostgreSQL
transaction. After that transaction commits, the same sweep deletes its
objects and its corpus folder; a delete that fails is retried by a later
sweep. A capture does not use a forget's bookkeeping. It reads neither the
keys a forget collected nor the state of its sweeps, and it subtracts
nothing. From the `forgets` table it reads one fact: whether a document has a
forget record (rule 1). Three rules settle what it does with what a forget
leaves (D173).
[Analysis](../analysis/storage_capture_after_forget_20261208.md).

The rules cover what the ingest and corpus writers put into the raw, artifact
and corpus stores. K is a non-goal here. The managed adapter binds no K store
and refuses a deployment that has a K repository
(`capture_native_binding_mismatch`). That check alone does not prove that no
K worker ran: the K planner and the K prose compiler need no K repository to
write a transcript into the artifact store. No shipped composition runs a K
worker, so a deployment this consumer accepts has no K row and no K
transcript. The rules here do not cover what a forget would leave of them.
Such a leftover refuses the capture and is never passed over:

- a `knowledge_artifacts` row refuses, because the managed profile has no
  class for a K repository path (`capture_native_class_unknown`);
- a transcript that no row names any more refuses
  (`capture_writer_class_unknown`);
- a row that names an erased transcript refuses
  (`capture_native_reference_unmatched`).

The analysis records the K rows that a forget keeps.

Before the sweep's transaction the document is only hidden. Its rows and
objects exist and stay references. Its corpus folder is already `staging`,
because the document is no longer served (above).

**Rule 1. A retired original is not a reference.** After the sweep's
transaction these rows are left:

| Native source | After the sweep's transaction | Capture seed |
| --- | --- | --- |
| `content_objects` | Unchanged while a surviving version uses the content. Otherwise the row is *retired*: `purged_at` is set, `mime` becomes `application/x-forgotten`, `byte_size` is cleared and `raw_uri` becomes `forgotten/<content hash>`. The row stays because a later ingest of the same bytes locks it. | A reference, unless the row is retired and no surviving version uses its content (below). |
| `document_representations`: its five locators, and the source map and derived assets named in its conversion manifest | Deleted with the document's versions. | None. The capture opens a conversion manifest only through a seeded `conversion_uri`, so it never reads a forgotten one. |
| `document_structure_generations`, `document_reference_generations` | Deleted. | None. |
| `documents`: corpus paths and the served reading | Deleted. | None. |
| `managed_ingest_measurements`, `managed_ingest_outcomes` | Kept and not changed. They hold no content. | Terminal members (rule 3). |

Nothing is ever stored under `forgotten/`. The value replaces a key that
could hold the document's ID and file extension. The sweep retires a row only
when no surviving version uses its content. A surviving version is a version
whose lineage has no forget record; an archived document's versions survive.
The catalog applies the same test: it seeds `content_objects.raw_uri` unless
the row is retired and no surviving version uses its content. For that test
it reads, in the capture's original view, whether the document of a version
has a row in `forgets`, and nothing else from that row. `forgets` is pinned
with the other extraction relations (§2). A retired row that a surviving
version still uses names a lost original. It stays a required reference, so
the capture refuses.

**Rule 2. An object that a sweep has not deleted yet is classified like any
other object that no row names.** After the sweep's transaction the
document's objects can still exist, most often because a delete failed and
waits for its retry. No row names them. The capture classifies each by the
engine's writer grammar, as it does for an object written by an attempt that
never registered it. Each class below has no component, so the object is a
resource observation and adds nothing to a component:

- `raw.unregistered_original`, purpose `staging`: a raw original
  `<document>/<content hash>/original<extension>`, with an optional attempt
  folder before the file name;
- `raw.unregistered_upload`, purpose `staging`: a direct upload
  `uploads/<id>` with an id of 32 characters. The engine writes no upload
  key itself: the uploader chooses it. It is a qualification condition of
  the managed profile that the managed runtime's upload API is the only
  uploader and issues ids of 32 characters. Upload registration accepts 16
  to 128, but an unreferenced key of another length has no known writer
  here and refuses;
- `artifacts.unregistered_representation`, purpose `staging`: every file the
  engine writes under a version's artifact prefix
  `<document>/<content hash>/`, except checkpoints. Under
  `<representation>/` these are `document.md`, `blocks.json`,
  `conversion.json`, `meta.json`, `source_map.json`, `media/` assets, the
  structure sidecar `structure/<generation>/pageindex.json` and
  `pageindex.json`, where the engine wrote the sidecar before D79 and where
  the D79 migration left it. Beside the representations it is a supplied
  reference body `references/<input hash>.ndjson`;
- `artifacts.conversion_checkpoint`, purpose `paid_checkpoint`. No row ever
  names a checkpoint, so a forget does not change its class;
- `corpus.incomplete_or_orphan`, purpose `staging`: files in the document's
  corpus folder.

Shared navigation files stay `corpus.navigation` in `p3_origin`, whether or
not the sweep has rewritten them yet.

A capture can be unavailable when a sweep deletes objects around its cut.
The provider records which objects existed at the cut. The consumer derives
the keys of referenced objects from the native rows and from the conversion
manifests it has read; this includes the files of a published corpus folder.
It reads the names of all other objects, and the bodies of conversion
manifests, from the stores afterwards. An object whose key it cannot derive
and that is deleted before the stores are listed has no name
(`capture_original_item_unmatched`). A conversion manifest that is deleted
before it is read has no body (`capture_manifest_read_unavailable`). In both
cases the capture refuses. §6 applies: nothing repairs that cut, and the
next cut is taken. A forget does not wait for a capture, and a capture does
not wait for a forget.

**Rule 3. A capture says nothing to its receiver about a forget.** A capture
states what is stored at its cut. It is not a list of changes. A retired
original is absent from the reference members and its bytes are absent from
`canonical_object`. A forget neither changes nor removes a committed outcome
row, so the terminal member of the forgotten version's ingest keeps its
identity and receipt digest. The receiver matches it to its receipt, which
can arrive after the capture. An ingest that had no committed outcome at
the cut has no terminal member, as for any other document. A measurement
that the meter settles after it finds the source forgotten gets the outcome
`failed` with reason `source_forgotten`. No member kind, field, contract or
digest domain is added. No native class is
added or renamed, so the rules of the classification and mapping documents
are the same. Their digests change with every release: the classification
document binds the source digest, and the mapping document binds the
classification digest. The operator generates and registers the profile of
the new release as usual.

These rules do not weaken the two completeness checks. A row that is not
retired and whose object is absent still refuses the capture
(`capture_native_reference_unmatched`); this includes an object whose row was
committed before its write finished. A store item whose key the writer
grammar does not name still refuses it (`capture_writer_class_unknown`). No
option, class or state skips either check.

## 5. Exact evidence set, publication and ACK

The immutable engine manifest binds the request, native witness, provider
manifest digest, component records, purpose/resource observations and exact
native membership pages. Members identify actual classified references and
committed terminal processing outcomes visible in the same engine view by
their stable opaque IDs and payload digests. Outstanding/uncertain operations
remain explicit observations; a processing failure does not prove their
stored resources disappeared. Classification does not require a paid receipt.
Enumerate every actually present committed terminal row in the captured view,
without filtering by processing-delivery ACK or a sequence range. Existing
privacy/deletion authority is not delayed to preserve financial membership.

Only actually visible committed terminal members can establish storage
eligibility; an allocated processing sequence, a maximum sequence, a count or
an earlier HTTP/task ACK cannot. Processing receipt contracts and processing
success/failure economics remain unchanged. The storage channel does not
silently consume or reinterpret the processing outbox's ACK state.

The closed content-free record shapes are:

| Record | Required fields |
| --- | --- |
| Reference member | kind=reference, opaque_id, payload_digest, component, purpose, store_binding_id, resource_identity, version_identity, logical_bytes, alias_group |
| Terminal member | kind=processing_outcome, opaque_id, payload_digest, measurement_id, outcome, receipt_digest |
| Resource observation | kind=resource_observation, opaque_id, payload_digest, store_binding_id, purpose, resource_evidence_digest |
| Component record | component, measured_bytes, classification_digest, operator_mapping_digest, evidence_digest, resource_set_digest |
| Native witness | contract, capture_id, deployment_id, profile_digest, source_digest, schema_digest, backend_identity, transaction_identity, view_identity, view_acquired_before_unix_us, view_acquired_after_unix_us, guard_acquired_before_unix_us, guard_acquired_after_unix_us, guard_checked_after_unix_us, release_before_unix_us, release_after_unix_us, clock_profile_digest, clock_error_us, allocation_records_digest |
| Page | contract, capture_id, page_ordinal, members, member_count, page_digest |
| Manifest | contract, capture_id, request, native_witness_digest, provider_manifest_digest, component_records, reference_count, terminal_count, resource_observation_count, page_count, page_digests, set_digest, manifest_digest. The v3 manifest also requires retained_byte_breakdown. |
| ACK | contract, capture_id, manifest_digest, set_digest |

Components are postgres_allocated, canonical_object, k_repository and p3_origin,
each exactly once and ordered by literal component name. Every measured_bytes
is an unsigned decimal integer string, including explicit zero for a qualified
empty component. A reference's purpose is one source-classified value:
canonical_raw, referenced_artifact, truth_provenance, knowledge_origin,
projection_origin, privacy_control, staging, failed_attempt, paid_checkpoint,
audit_operations, adapter_metadata, scratch_rebuild, cache, serving_replica or
mixed_unresolved.
An unresolved value cannot produce a qualified component amount.
Resource observations retain excluded/staged exposure without turning it into
customer bytes. Receipt digests bind existing native v3 terminal receipts;
terminal outcome is succeeded or failed, and only actually committed succeeded
members are eligible for the operator's successful-growth allocation.
Member payload/receipt digests cover content-free native metadata, never raw
source, claim, prompt or filename bytes. They are not exported content hashes.
The receipt digest binds the existing immutable canonical v3 receipt body,
without delivery/ACK state or reformatting its identifiers into this new
protocol's representation. No processing receipt/key is changed.
Specifically, receipt_digest is the existing v3 terminal digest: take the complete
v3 JSON model form, including defaults and nulls; preserve its UUID strings,
string identifiers, booleans and JSON integers. Require an aware completed_at,
convert it to UTC, use datetime.isoformat() with its existing automatic
microsecond precision and replace +00:00 with Z. Encode compact sorted-key JSON
with ensure_ascii=true as UTF-8, then take plain SHA256. There is no capture
contract/domain prefix and no UUID32 conversion in this inner digest. The
terminal member's own payload_digest separately uses its capture-member domain.
The [cross-repository vectors](../analysis/storage_capture_receipt_digest_vectors.json)
pin equivalent-offset timestamps, microseconds, nulls and existing identifiers.

A reference member names a store-backed reference. Its logical_bytes is that
reference's complete stored-version length, checked against the qualified
native/store evidence, not an estimate of a PostgreSQL row or its disk pages.
Several references can repeat the same length; never sum those reference
lengths into a component. The PostgreSQL component uses only the allocated
physical values spooled under the short guard. Canonical-object and P3-origin
components use the logical stored lengths of the mapped actual origins, each
once after qualified alias/origin matching. K uses the native profile's actual
retained compressed object/pack-file lengths, each stored file once, not an
uncompressed object total or repeated checkout size. The mapping selects
permitted purposes; it cannot silently switch these byte bases. Provider
retained/pending/sealed or multipart resource counters are never replacements
for any of those amounts. Reference logical_bytes is matching evidence, not an
additional fifth component. The checked total is only the four measured_bytes.

The native witness contract is rememberstack.storage_native_witness.v1.
Its identities name the original sessions/view, not newly sampled replacements.
Its clock profile binds the native/UTC uncertainty and continuity proof.
Guard acquisition's upper bound is no later than T-error; same-transaction
guard continuity is checked after T+error, and definite release follows that
check within the original deadline. View acquisition retains its own actual
bracket. A delayed command or a later enumeration timestamp cannot satisfy
those inequalities for an earlier view.

Opaque member/resource/version identities are typed native UUID32 or
profile-domain SHA256 identities, never paths or content hashes. The profile
fixes which kind uses which identity representation. Members are unique by
(kind, opaque_id), ordered by literal kind then canonical opaque identity, and
paged without omission. The native capture profile pins one positive
page_member_limit for deterministic consecutive blocks of that sorted set;
page ordinals start at zero, only the final page may be shorter, and no page
is empty. An empty member set has zero pages and an explicit empty digest list.
This is a collection-memory bound, not a customer resource cap. A changed
payload for one member conflicts. Counts
are unsigned decimal strings, equal the actual complete member sets, and
explicitly include zero. The manifest has four component records and an
ordered page-digest list even for an empty logical store. A missing list is
not an empty one.

Canonical JSON is compact UTF-8 with no insignificant whitespace and
lexicographically sorted ASCII keys. Contract/identity/enum string values use
their declared ASCII vocabularies; booleans and required nulls are JSON values.
Unsigned decimal strings match 0|[1-9][0-9]*, without signs or leading zeroes.
Engine UUIDs use UUID32 and SHA256 digests use lowercase hexadecimal.
Each record digest uses its contract's ASCII bytes, NUL and canonical bytes
excluding its own digest field. Engine request/page/manifest/ACK contracts are
rememberstack.storage_capture_request.v1, rememberstack.storage_capture_page.v1,
rememberstack.storage_capture.v1 and rememberstack.storage_capture_ack.v1.
Reference, terminal-member and resource-observation payload digests use
rememberstack.storage_reference.v1, rememberstack.storage_terminal_member.v1
and rememberstack.storage_resource_observation.v1 respectively. Their canonical
preimage is the complete corresponding closed member record above, retaining
kind and excluding only payload_digest; the domain is not an extra member field.
Pages bind capture ID, ordinal, exact ordered members and page digest.
The manifest binds ordered page digests and explicit component/member counts;
its set digest binds that same ordered exact membership. Duplicates, gaps,
changed order/content or missing context refuse.
The set digest is SHA256 over ASCII rememberstack.storage_capture_set.v1,
NUL and the ordered raw 32-byte page digests. Native/provider witness schemas
and profile identities are independently pinned; an arbitrary untyped map is
not an accepted witness.

The component digests have these exact preimages. Each is SHA256 over its
listed ASCII contract, NUL and the canonical JSON document described below;
the document contains that contract and no digest of itself.

| Digest | Contract and complete canonical document |
| --- | --- |
| classification_digest | rememberstack.storage_classification.v1; contract, source_digest, schema_profile_digest, rules. Each rule has native_class_id and purpose, ordered by native_class_id. Every installed source/writer class appears exactly once; native_class_id is the pinned native profile's opaque class identity. |
| operator_mapping_digest | rememberstack.storage_mapping.v1; contract, classification_digest, store_binding_digest, rules. Each rule has native_class_id, store_binding_id and component (explicit null means excluded), ordered by native_class_id then store_binding_id. The independently accepted complete mapping covers every admitted class/store pair and preserves the exclusions and byte bases above; it has no prices or caller byte amounts. |
| resource_set_digest | rememberstack.storage_resource_set.v1; contract, capture_id, component, resources. Each resource has store_binding_id, resource_identity, version_identity, resource_evidence_digest and measured_bytes; order by the first three fields. Include each qualified stored origin/fork exactly once after proven alias/ownership resolution, with unsigned byte strings; conflicting or mixed ownership refuses qualification. |
| evidence_digest | rememberstack.storage_component_evidence.v1; contract, capture_id, component, native_witness_digest, provider_manifest_digest, classification_digest, operator_mapping_digest, resource_set_digest and measured_bytes. |

Resource evidence points to the exact native allocated-byte record or the
qualified immutable store item/version under its pinned witness schema, never
a new live query. A proven absent component has an explicit empty resource
list. Actual zero-byte origins/forks remain resource members with zero amounts;
they are not dropped merely because their component sums to zero. The
consumer checks that its unique resource amounts sum to that component and
that all four components match the manifest. Profile documents are immutable,
versioned canonical JSON under their declared closed schemas; unknown schemas,
missing rules or changed accepted documents refuse rather than being treated
as arbitrary JSON policy. Their exact canonical bytes, not a display name or
an operator's in-memory interpretation, determine the digests.

ACK contains exactly contract, capture_id, manifest_digest and set_digest.
Persist completion in separately classified operational storage before
delivery. Lost ACK replays identical bytes; it never drops unseen members or
acknowledges a numeric prefix. A different exact set conflicts. Financial
settlement and its native idempotency stay with the operator. No source text,
filenames, prompts, claim contents, object content hashes or credentials are
sent with the content-free receipt.

## 6. Failure, privacy and economics

Capture never repairs a failed historical cut with present bytes. Take a newly
named forward cut; the operator applies its existing missing-data rule. Reads,
archive, forget and ordinary forward fixes do not depend on a
successful capture ACK. Short native locks release on timeout/process loss;
there is no release recovery coordinator or historical rollout settlement.
An unproved release/view lifetime gives no completed receipt.

Collection is O(native roots plus references, entries and accounted resources).
Pages bound memory, not total work. For N encoded items averaging m bytes, one
capture spool is approximately N*m before indexes/WAL/backups; three retained
copies are approximately 3*N*m. No new retention promise follows from this
formula. FSIT artifacts expire 72 hours after the cut under D63; engine/operator
retention and acknowledgement must meet the accepted privacy/financial policy.
Spool, view retention, I/O, pauses, retries and excluded resources have
attributable operator cost and belong in the existing qualified floor.

No new price, customer cap, waiver, minimum or cross-meter cost allocation
solves a failed coverage vector. Report the exact uncovered vector for an
explicit operator decision. The measured fresh-schema catalog is not a
populated maintenance, minimum footprint or margin proof.

## 7. Implementation-facing acceptance

Before advertising capture capability, qualify actual source/schema/adapter
profiles on populated storage: all roots/indexes/TOAST/forks and admitted
maintenance; same-session guard/view loss; clock steps/deadlines; provider
scope/key/link/version/alias mismatches; complete empty and multi-page sets;
staging/failed/card/no-op/forget paths; exact committed-set holes; duplicate/
lost ACK and persistence failure; current authority/expiry; deletion during
extraction; and fixed ordinary LOGIN authority without owner credentials.
The forget path is a real forget, not a soft-deleted row (§4.1). The
forgotten document has a structure sidecar and a supplied reference body. A
capture after the forget completes is complete. A capture after the sweep's
transaction is complete when the sweep's deletes stay pending until the
capture has read names and manifests; the objects that no row names any more
add no bytes to a component. An original that the forgotten document shares
with a surviving document stays a reference in `canonical_object`. Removing
an object that a live row names still refuses, and so does a retired
original that a surviving version uses.
Retain two-version/provider-call D56 tests; no content or paid reuse key changes.

Managed deployment requires the matching accepted UMC D55/D102 measurement and
eligibility amendment and the provider's matching accepted exact-set contract
before implementing/enabling that adapter. Its current
three-credit rate, usable-time quantity, exclusions, held-only/no-debt behavior,
processing economics and 48-hour safety policy survive. UMC must replace the
retired-journal/counter-sum/processing-watermark path atomically; this document
does not authorise a compatibility collector or a parallel financial executor.

## 8. What this decision does not adopt

The broader proposal's ResourceEnvelope/ResourceProfile permissions, all-writer
pre-growth financial authority and storage intent/disposition protocol remain
unchosen. This consumer observes and classifies resources; it does not make a
read-only observation conditional on implementing that separate permission
system. Existing admission/funding invariants are not weakened. If a workload
needs a changed admission rule to satisfy its current-terms floor, that exact
operator change requires its own accepted design.

Rejected shortcuts are provider counter sums, incomplete/live listings,
cloud-side semantic classification, processing watermarks, row-byte guesses,
and counting equal hashes as one stored copy. None proves the same scope,
instant, purpose, membership or supplier exposure.
