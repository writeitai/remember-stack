import { readFile } from 'node:fs/promises';
import { basename } from 'node:path';
import { createInterface } from 'node:readline';
import { Client } from '../client';
import { loadCredentials } from '../credentials';
import { CredentialError, InputValidationError, PipelineDeadLettered, TimeoutError } from '../errors';
import type { UploadProgress } from '../large-upload';
import type { DocumentSearchFilters, JsonValue, ReferenceInput } from '../generated';
import { parseJson } from '../json';
import { modelDump, validateModel } from '../validation';
import { Arguments, UsageError } from './arguments';
import { failure, interrupted, json, warn } from './output';

type MemoryCommand = (client: Client, args: Arguments, machine: boolean) => Promise<void>;

export function requestTimeout(args: Arguments): number {
  const raw = args.get<number | undefined>('timeout') ??
    Object.entries(process.env).find(([name]) => name.toLowerCase() === 'remember_timeout')?.[1] ?? 300;
  const seconds = Number(raw);
  if (!Number.isFinite(seconds) || seconds <= 0 || seconds * 1000 > 2147483647) {
    throw failure('invalid_configuration', 'Invalid environment configuration or input (timeout).', 'Check the named settings or arguments and rerun.');
  }
  return Math.max(1, Math.ceil(seconds * 1000));
}

export function warnIfExpiring(): void {
  try {
    const expires = loadCredentials()?.expires_at;
    if (!expires) return;
    const days = (Date.parse(expires) - Date.now()) / 86400000;
    if (days <= 0) warn(`the stored key expired on ${expires}; run \`remember login\` to replace it`);
    else if (days <= 30) warn(`the stored key expires on ${expires} (${Math.floor(days)}d); run \`remember login\` to replace it`);
  } catch (error) {
    if (!(error instanceof CredentialError)) throw error;
  }
}

function tagFilter(args: Arguments): DocumentSearchFilters['tags'] {
  const all = args.get<string[]>('tag');
  const any = args.get<string[]>('any_tag');
  const none = args.get<string[]>('not_tag');
  if (!(all.length || any.length || none.length)) return undefined;
  try {
    return validateModel({ name: 'DocumentTagFilter', value: { all, any, none } });
  } catch (error) {
    if (error instanceof InputValidationError) throw new UsageError(error.message);
    throw error;
  }
}

function parameters(args: Arguments): JsonValue[] {
  const raw = args.get<string | undefined>('parameters');
  if (!raw) return [];
  let value: unknown;
  try {
    value = parseJson({ text: raw });
  } catch {
    throw new UsageError('parameters must be a JSON array');
  }
  if (!Array.isArray(value)) throw new UsageError('parameters must be a JSON array');
  return value;
}

function keyValues(args: string[], decode = false): Record<string, JsonValue> {
  return Object.fromEntries(args.map(pair => {
    const equals = pair.indexOf('=');
    if (equals <= 0) throw new UsageError('Expected an argument in key=value form.');
    const key = pair.slice(0, equals);
    const raw = pair.slice(equals + 1);
    if (decode) {
      try {
        return [key, parseJson({ text: raw }) as JsonValue];
      } catch (error) {
        if (!(error instanceof SyntaxError)) throw error;
      }
    }
    return [key, raw];
  }));
}

function page(result: { next_cursor?: string | null }): void {
  json(result);
  if (result.next_cursor) process.stderr.write(`# next_cursor=${result.next_cursor}\n`);
}

function lines(result: unknown[], machine: boolean): void {
  if (machine) json(result);
  else for (const row of result) json(row);
}

function unreadable(file: string, error: unknown) {
  return failure('file_unreadable', `Could not read ${file}: ${error instanceof Error ? error.message : 'read failed'}`,
    'Check that the file exists and is readable, then rerun.');
}

let stopIngest: (() => void) | undefined;

/** Ctrl-C during `remember ingest` aborts its upload before the process exits (D183); a second one exits at once. */
export function interruptIngest(): boolean {
  if (!stopIngest) return false;
  stopIngest();
  stopIngest = undefined;
  return true;
}

/** Group thousands with commas, independent of the locale. */
function grouped(value: number): string {
  return String(value).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

/** Decimal megabytes rounded half up, as the Python CLI rounds them. */
function megabytes(size: number): number {
  return Math.floor((size + 500_000) / 1_000_000);
}

/** A large-file upload's progress on stderr (D183): one line rewritten on a terminal, else one per 10% step. */
function uploadProgress(name: string): ((progress: UploadProgress) => void) & { close(): void } {
  const stream = process.stderr;
  const terminal = Boolean(stream.isTTY);
  let step = 0;
  let open = false;
  const close = (): void => {
    if (!open) return;
    open = false;
    stream.write('\n');
  };
  const report = ({ sentBytes: sent, totalBytes: total }: UploadProgress): void => {
    if (sent === 0) {
      stream.write(`Uploading ${name} (${grouped(total)} bytes) in parts.\n`);
      return;
    }
    const line = `Uploaded ${grouped(megabytes(sent))} of ${grouped(megabytes(total))} MB (${Math.floor((sent * 100) / total)}%)`;
    if (terminal) {
      stream.write(`\r${line}`);
      open = true;
    } else if (Math.floor((sent * 10) / total) > step) {
      step = Math.floor((sent * 10) / total);
      stream.write(`${line}\n`);
    }
    if (sent === total) {
      close();
      stream.write(`Registering ${name} with the deployment; this can take a few minutes for a large file.\n`);
    }
  };
  return Object.assign(report, { close });
}

async function ingest(client: Client, a: Arguments, machine: boolean): Promise<void> {
  const file = a.get<string>('file');
  const progress = machine ? undefined : uploadProgress(basename(file));
  const controller = new AbortController();
  stopIngest = () => controller.abort();
  let result;
  try {
    result = await client.ingestFile({
      filePath: file, filename: a.get('filename'), mime: a.get('mime'), title: a.get('title'),
      sourceKind: a.get('source_kind'), sourceRef: a.get('source_ref'),
      sourceModifiedAt: a.get('source_modified_at'), versioningMode: a.get('versioning_mode'),
      sourceVersionRef: a.get('source_version_ref'), versionKey: a.get('version_key'),
      effectiveFrom: a.get('effective_from'), effectiveUntil: a.get('effective_until'),
      tags: a.get('tag'), allowForgotten: a.get('allow_forgotten'), processing: a.get('processing'),
      onProgress: progress, signal: controller.signal,
    });
  } catch (error) {
    if (controller.signal.aborted) throw interrupted();
    if (error instanceof InputValidationError) throw new UsageError(error.message);
    if (error instanceof Error && 'syscall' in error) throw unreadable(file, error);
    throw error;
  } finally {
    stopIngest = undefined;
    progress?.close();
  }
  // Match Python's IngestedVersion.model_dump(mode="json"): omit exclude=True and exclude_if=None fields.
  const receipt = modelDump({ name: 'IngestedVersion', value: result });
  json(receipt);
  if (receipt.parked === 'no_route') warn(`${file} was stored but is parked waiting for a conversion route for its file type (parked: no_route). An operator adds a route if needed, then runs \`remember ops resume-no-route\`.`);
}

async function readiness(client: Client, a: Arguments): Promise<void> {
  const versionIds = a.get<string[]>('version_ids');
  const p3 = a.get<boolean>('require_p3');
  const pollInterval = a.get<number>('poll_interval');
  if (!Number.isFinite(pollInterval) || pollInterval <= 0 || pollInterval * 1000 > 2147483647) throw new UsageError('--poll-interval must be a finite positive number.');
  if (!a.get('wait')) {
    json(await client.pipelineReadiness({ versionIds, require: { pipeline: true, p1: true, live_graph: true, p3 } }));
    return;
  }
  const timeout = a.get<number | undefined>('timeout') ?? 1800;
  try {
    json(await client.waitForReadiness({ versionIds, timeoutMs: timeout * 1000, pollIntervalMs: pollInterval * 1000, requireP3: p3 }));
  } catch (error) {
    if (error instanceof PipelineDeadLettered) {
      throw failure('pipeline_dead_lettered', error.message, 'Ask the deployment operator to inspect the dead-lettered stage.');
    }
    if (error instanceof TimeoutError) {
      if (error.report) json(error.report);
      const detail = `Versions did not become ready after ${timeout} seconds.`;
      throw failure('readiness_timeout', error.lastError ? `${detail} Last readiness check error: ${error.lastError.message}` : detail,
        error.lastError ? 'Check deployment connectivity before waiting again.' : 'Inspect the last report for pending work before waiting again.');
    }
    throw error;
  }
}

async function referencesFromFile(file: string): Promise<ReferenceInput[]> {
  let text: string;
  try {
    text = await readFile(file, 'utf8');
  } catch (error) {
    throw unreadable(file, error);
  }
  return text.split(/\r?\n/).flatMap((line, index) => {
    if (!line.trim()) return [];
    try {
      return [validateModel<ReferenceInput>({ name: 'ReferenceInput', value: parseJson({ text: line }) })];
    } catch {
      throw new UsageError(`Invalid reference on line ${index + 1} of ${file}.`);
    }
  });
}

async function forget(client: Client, a: Arguments, machine: boolean): Promise<void> {
  const docId = a.get<string>('doc_id');
  let confirmed = a.get<boolean>('yes');
  if (!confirmed && !machine) {
    const input = createInterface({ input: process.stdin, terminal: false });
    process.stderr.write(`Forget document ${docId}? It and everything derived only from it are erased for good; there is no undo. [y/N] `);
    try {
      const { value } = await input[Symbol.asyncIterator]().next();
      confirmed = typeof value === 'string' && ['y', 'yes'].includes(value.trim().toLowerCase());
    } finally {
      input.close();
    }
  }
  if (!confirmed) throw failure('confirmation_required', 'Not confirmed; nothing was forgotten.', "Get the user's confirmation, then rerun with --yes.");
  json(await client.forgetDocument({ docId }));
}

export const memoryCommands: Readonly<Record<string, MemoryCommand>> = {
  'operations list': async (c, _a, machine) => lines(await c.listOperations(), machine),
  'operations run': async (c, a) => json(await c.runOperation({
    name: a.get('operation'), arguments: keyValues(a.get('arg'), true), layers: a.get('layers'),
  })),
  'query text': async (c, a) => {
    const query = a.get<string>('query_text');
    const layers = a.get<string[] | undefined>('layers');
    const tags = tagFilter(a);
    const documents = tags ? { tags } : undefined;
    if (a.get('combined')) json(await c.combinedContext({ query, layers, documents }), 2);
    else if (layers) {
      const filters = documents ? modelDump({ name: 'DocumentSearchFilters', value: documents, excludeDefaults: true }) : undefined;
      json(await c.runOperation({ name: 'facts_context', layers, arguments: { query, ...(filters ? { documents: filters as JsonValue } : {}) } }), 2);
    } else json(await c.factsContext({ query, documents }), 2);
  },
  'query sql': async (c, a) => json(await c.querySql({ sql: a.get('statement'), parameters: parameters(a), maxRows: a.get('max_rows'), layers: a.get('layers') })),
  'query explain-sql': async (c, a) => json(await c.explainSql({ sql: a.get('statement'), parameters: parameters(a), layers: a.get('layers') })),
  'query space': async (c, a) => json(await c.describeQuerySpace({ pattern: a.get('pattern'), includeExamples: a.get('include_examples') })),
  'query search-space': async (c, a) => json(await c.searchQuerySpace({ query: a.get('query'), k: a.get('k') })),
  'query list-saved': async (c, a) => json(await c.listSavedQueries({ namespace: a.get('namespace'), status: a.get('status') })),
  'query describe-saved': async (c, a) => json(await c.describeSavedQuery({ namespace: a.get('namespace'), name: a.get('name'), version: a.get('version') })),
  'query run-saved': async (c, a) => json(await c.runSavedQuery({
    namespace: a.get('namespace'), name: a.get('name'), version: a.get('version'),
    parameters: parameters(a), maxRows: a.get('max_rows'), layers: a.get('layers'),
  })),
  'query adjacent-chunks': async (c, a) => json(await c.adjacentChunks({ chunkId: a.get('chunk_id'), window: a.get('window') }), 2),
  ingest,
  readiness,
  deployment: async c => json(await c.deploymentBuildInfo()),
  'processing-layers': async c => json(await c.processingLayers()),
  resolve: async (c, a) => json(await c.resolve({ name: a.get('name'), contextEntityIds: a.get('context_entity_id') })),
  'search claims': async (c, a) => json(await c.searchClaims({ query: a.get('query'), k: a.get('k'), channel: a.get('channel'), documents: a.get('documents'), time: a.get('time') })),
  'search chunks': async (c, a) => json(await c.searchChunks({ query: a.get('query'), k: a.get('k'), channel: a.get('channel'), documents: a.get('documents'), time: a.get('time') })),
  'lookup relations': async (c, a) => json(await c.lookupRelations({
    subjectEntityId: a.get('subject_entity_id'), predicate: a.get('predicate'), objectEntityId: a.get('object_entity_id'),
    validAt: a.get('valid_at'), limit: a.get('limit'), cursor: a.get('cursor'),
  })),
  'lookup observations': async (c, a) => json(await c.lookupObservations({
    entityId: a.get('entity_id'), propertyQuery: a.get('property_query'), k: a.get('k'), limit: a.get('limit'), cursor: a.get('cursor'),
  })),
  'graph neighborhood': async (c, a) => json(await c.graphNeighborhood({
    entityId: a.get('entity_id'), hops: a.get('hops'), predicates: a.get('predicate'), validAt: a.get('valid_at'),
    believedAt: a.get('believed_at'), limit: a.get('limit'), cursor: a.get('cursor'), includePaths: a.get('include_paths'),
  })),
  'graph path': async (c, a) => json(await c.graphPath({
    fromEntityId: a.get('from_entity_id'), toEntityId: a.get('to_entity_id'), maxHops: a.get('max_hops'),
    predicates: a.get('predicate'), validAt: a.get('valid_at'), believedAt: a.get('believed_at'),
  })),
  'graph citation-path': async (c, a) => json(await c.graphCitationPath({ fromDocId: a.get('from_doc_id'), toDocId: a.get('to_doc_id'), maxHops: a.get('max_hops') })),
  'relation hydrate': async (c, a) => json(await c.hydrateRelation({ relationId: a.get('relation_id') })),
  'relation transcript': async (c, a) => json(await c.transcriptRelation({ relationId: a.get('relation_id') })),
  'documents list': async (c, a) => page(await c.listDocuments({
    limit: a.get('limit'), cursor: a.get('cursor'), status: a.get('status'),
    processing: a.get('processing'), includeArchived: a.get('include_archived'),
  })),
  'documents search': async (c, a) => {
    const query = a.get<string | undefined>('query');
    const cursor = a.get<string | undefined>('cursor');
    if (query !== undefined && cursor !== undefined) throw new UsageError('Cursor pages filter-only searches; drop query or cursor.');
    page(await c.searchDocuments({
      query, versions: a.get('versions'),
      ...(query ? { k: a.get<number>('limit') } : { limit: a.get<number>('limit'), cursor }),
      filters: {
        family: a.get('family'), authors: a.get('author'), recipients: a.get('recipient'),
        created_from: a.get('created_from') ?? null, created_to: a.get('created_to') ?? null,
        modified_from: a.get('modified_from') ?? null, modified_to: a.get('modified_to') ?? null,
        language: a.get('language') ?? null, thread_ref: a.get('thread_ref') ?? null,
        doc_ids: a.get('doc_id'), tags: tagFilter(a) ?? null, include_archived: a.get('include_archived'),
      },
    }));
  },
  'documents archive': async (c, a) => json(await c.archiveDocument({ docId: a.get('doc_id') })),
  'documents unarchive': async (c, a) => json(await c.unarchiveDocument({ docId: a.get('doc_id') })),
  'documents forget': forget,
  'documents tag': async (c, a) => {
    const set = a.get<string[] | undefined>('set');
    const add = a.get<string[]>('add');
    const remove = a.get<string[]>('remove');
    if (set && (add.length || remove.length)) throw new UsageError('--set excludes --add and --remove.');
    json(await c.updateDocumentTags({ docId: a.get('doc_id'), add, remove, set: set?.filter(Boolean) }));
  },
  'documents section-history': async (c, a) => page(await c.sectionHistory({
    docId: a.get('doc_id'), sectionKey: a.get('section_key'), time: a.get('time'), limit: a.get('limit'), cursor: a.get('cursor'),
  })),
  'documents references': async (c, a) => {
    if (a.get('section_key') !== undefined && a.get('doc_id') === undefined) throw new UsageError('--section-key requires --doc-id.');
    page(await c.documentReferences({
      docId: a.get('doc_id'), chunkId: a.get('chunk_id'), sectionKey: a.get('section_key'), direction: a.get('direction'),
      kinds: a.get('kind'), time: a.get('time'), limit: a.get('limit'), cursor: a.get('cursor'),
    }));
  },
  'documents reference-generations': async (c, a) => json(await c.referenceGenerations({ docId: a.get('doc_id'), versionId: a.get('version_id') })),
  'documents set-references': async (c, a) => json(await c.setReferences({ docId: a.get('doc_id'), versionId: a.get('version_id'), references: await referencesFromFile(a.get('file')) })),
  'documents set-effective-periods': async (c, a) => json(await c.setEffectivePeriods({ docId: a.get('doc_id'), versionId: a.get('version_id'), periods: a.get('periods') })),
  'documents clear-effective-periods': async (c, a) => json(await c.clearEffectiveTime({ docId: a.get('doc_id') })),
  'forget list': async c => json(await c.listForgets()),
  'forget status': async (c, a) => json(await c.getForget({ forgetId: a.get('forget_id') })),
  'identity merges': async (c, a) => page(await c.listIdentityMerges({ limit: a.get('limit'), cursor: a.get('cursor') })),
  'identity unmerge': async (c, a) => json(await c.unmergeIdentity({ mergeId: a.get('merge_id') })),
  'identity decide': async (c, a) => json(await c.decideIdentityPair({
    entityA: a.get('entity_a'), entityB: a.get('entity_b'), decision: a.get<boolean>('merge') ? 'merge' : 'keep_apart',
  })),
  'tags list': async (c, a) => json(await c.listTags({ query: a.get('query') })),
  'tags create': async (c, a) => json(await c.createTag({ name: a.get('name'), description: a.get('description') })),
  'tags update': async (c, a) => {
    const name = a.get<string | undefined>('name');
    const description = a.get<string | undefined>('description');
    if (name === undefined && description === undefined) throw new UsageError('Give --name, --description or both.');
    json(await c.updateTag({ tag: a.get('tag'), name, description }));
  },
  'tags delete': async (c, a) => json(await c.deleteTag({ tag: a.get('tag') })),
  'connectors list': async (c, _a, machine) => lines(await c.connectors(), machine),
  'connectors add': async (c, a) => json(await c.addConnector({
    connector: { kind: a.get('kind'), name: a.get('name'), configuration: keyValues(a.get('config')), credential_ref: a.get('credential_ref') ?? null },
  })),
  'connectors pause': async (c, a) => json(await c.pauseConnector({ connectorId: a.get('connector_id') })),
  'connectors status': async (c, a) => json(await c.connectorStatus({ connectorId: a.get('connector_id') })),
};

export async function runMemoryCommand(args: Arguments, machine: boolean): Promise<void> {
  warnIfExpiring();
  const client = new Client({
    apiKey: args.get('api_key'), baseUrl: args.get('api_url'), project: args.get('project'), timeoutMs: requestTimeout(args),
  });
  try {
    await memoryCommands[args.command]!(client, args, machine);
  } catch (error) {
    if (error instanceof InputValidationError && (args.command.startsWith('query ') || args.command === 'connectors add')) {
      throw new UsageError(error.message);
    }
    throw error;
  } finally {
    client.close();
  }
}
