import {Agent as HttpAgent,request as httpRequest} from 'node:http';
import {Agent as HttpsAgent,request as httpsRequest} from 'node:https';
import { AbortError, AgentPermissionDisabled, IdentityRefused, InputValidationError, LayerUnavailable, MemoryApiError, NumericPrecisionError, RateLimited, RequestTimeoutError, UnknownTag } from './errors';
import { parseJson } from './json';
import constants from './constants.generated';

const readinessRetryableStatuses = new Set([502, 503, 504, 524]);

/** Fields of one request; every adapter must send once and honor cancellation. */
export type HttpHeaders = Headers | Record<string,string> | [string,string][];
export interface RequestFields { method:string; query?:URLSearchParams; headers?:HttpHeaders; body?:string|Uint8Array; signal?:AbortSignal; }
/** Caller-owned relative-path adapter with its own base URL and headers. */
export interface HttpClient { request(options:RelativeHttpRequest):Promise<Response>; }
/** Caller-owned absolute-URL transport retaining SDK headers and routing. */
export interface HttpTransport { request(options:AbsoluteHttpRequest):Promise<Response>; }
export interface RelativeHttpRequest extends RequestFields { path:string; url?:never; }
export interface AbsoluteHttpRequest extends RequestFields { url:string; path?:never; }
export type HttpRequest = RelativeHttpRequest|AbsoluteHttpRequest;
export interface ClientAgents { http?:HttpAgent; https?:HttpsAgent; }
export interface OwnedTransport { transport:HttpTransport; close():void; }

/** Create a single-send Node transport; close destroys only agents we create. */
export function nodeHttp({agents={}}:{agents?:ClientAgents}={}):OwnedTransport {
  const httpAgent=agents.http??new HttpAgent({keepAlive:true,timeout:4000});
  const httpsAgent=agents.https??new HttpsAgent({keepAlive:true,timeout:4000});
  return {
    /** Release SDK resources without touching borrowed agent pools. */
    close():void {if(!agents.http)httpAgent.destroy();if(!agents.https)httpsAgent.destroy();},
    transport:{
      /** Send exactly once and buffer the response within the caller's deadline. */
      async request({method,url,query,headers,body,signal}:AbsoluteHttpRequest):Promise<Response> {
        if(signal?.aborted)throw signal.reason;
        const target=new URL(url);
        if(query)for(const[name,value]of query)target.searchParams.append(name,value);
        if(!['http:','https:'].includes(target.protocol))throw new InputValidationError({detail:'transport requires HTTP or HTTPS'});
        const fields:Record<string,string>={};
        new Headers(headers).forEach((value,name)=>{fields[name]=value;});
        if(body!==undefined&&!('content-length'in fields))fields['content-length']=String(typeof body==='string'?Buffer.byteLength(body):body.byteLength);
        return new Promise<Response>((resolve,reject)=>{
          const send=target.protocol==='https:'?httpsRequest:httpRequest;
          const request=send(target,{method,headers:fields,signal,agent:target.protocol==='https:'?httpsAgent:httpAgent},response=>{
            // Stop queued requests from taking a socket which rejected this host.
            if(response.statusCode===421)request.shouldKeepAlive=false;
            const chunks:Buffer[]=[];
            response.on('data',(chunk:Buffer)=>chunks.push(chunk));
            response.once('error',error=>reject(signal?.aborted?signal.reason:transportError({error})));
            response.once('end',()=>{
              const status=response.statusCode??500;
              const responseHeaders=new Headers();
              for(let i=0;i<response.rawHeaders.length;i+=2)responseHeaders.append(response.rawHeaders[i]!,response.rawHeaders[i+1]!);
              try{resolve(new Response([204,205,304].includes(status)?null:Buffer.concat(chunks),{status,headers:responseHeaders}));}
              catch(error){reject(transportError({error}));}
            });
          });
          request.once('error',error=>reject(signal?.aborted?signal.reason:transportError({error})));
          // Idle agent timeouts are not active-operation timeouts.
          request.end(body);
        });
      },
    },
  };
}
const processTransport=nodeHttp().transport;
const pairedTransports=new WeakMap<HttpAgent,WeakMap<HttpsAgent,HttpTransport>>();
const processHttp=new HttpAgent({keepAlive:true,timeout:4000});
const processHttps=new HttpsAgent({keepAlive:true,timeout:4000});
/** Share discovery only across identical borrowed transport or agent objects. */
export function discoveryTransport({transport,agents}:{transport?:HttpTransport;agents?:ClientAgents}={}):HttpTransport {
  if(transport)return transport;
  if(!agents)return processTransport;
  const http=agents.http??processHttp;const https=agents.https??processHttps;
  let pairs=pairedTransports.get(http);
  if(!pairs){pairs=new WeakMap();pairedTransports.set(http,pairs);}
  let result=pairs.get(https);
  if(!result){result=nodeHttp({agents:{http,https}}).transport;pairs.set(https,result);}
  return result;
}

/** Normalize network failures from Node requests and caller-owned adapters consistently. */
export function transportError({ error }: { error: unknown }): MemoryApiError | AbortError {
  if(error instanceof MemoryApiError || error instanceof AbortError)return error;
  const code=(error as {cause?:{code?:string};code?:string})?.cause?.code ?? (error as {code?:string})?.code;
  if(['ETIMEDOUT','ESOCKETTIMEDOUT','UND_ERR_CONNECT_TIMEOUT','UND_ERR_HEADERS_TIMEOUT','UND_ERR_BODY_TIMEOUT'].includes(code??'')
    ||(error instanceof Error && error.name==='TimeoutError'))return new RequestTimeoutError({cause:error});
  const retryable = !(error instanceof InputValidationError) && code !== 'ERR_INVALID_URL';
  return new MemoryApiError({statusCode:0,detail:'network request failed',retryable,cause:error});
}

/** Bound routing, network and body reads; a caller abort keeps its own identity. */
export async function bounded<T>({ work, signal, timeoutMs = 300000, controllers }: {
  work: (signal: AbortSignal) => Promise<T>;
  signal?: AbortSignal;
  timeoutMs?: number;
  controllers?: Set<AbortController>;
}): Promise<T> {
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0 || timeoutMs > 2147483647) throw new InputValidationError({ detail: 'timeoutMs must be positive, finite and at most 2147483647' });
  if (signal?.aborted) throw new AbortError({ cause: signal.reason });
  const controller = new AbortController();
  controllers?.add(controller);
  /** Relay user cancellation without confusing its reason with our deadline. */
  const cancel = (): void => controller.abort(new AbortError({ cause: signal?.reason }));
  signal?.addEventListener('abort', cancel, { once: true });
  const timer = setTimeout(() => controller.abort(new RequestTimeoutError()), timeoutMs);
  let rejectAbort: (() => void) | undefined;
  const aborted = new Promise<never>((_resolve, reject) => {
    /** Reject even when an injected adapter ignores AbortSignal. */
    rejectAbort = (): void => reject(controller.signal.reason);
    controller.signal.addEventListener('abort', rejectAbort, { once: true });
  });
  try { return await Promise.race([work(controller.signal), aborted]); }
  finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', cancel);
    if (rejectAbort) controller.signal.removeEventListener('abort', rejectAbort);
    controllers?.delete(controller);
  }
}

/** A waiter can cancel shared discovery without aborting another client's work. */
export async function waitShared<T>({ promise, signal }: { promise: Promise<T>; signal?: AbortSignal }): Promise<T> {
  if (!signal) return promise;
  if (signal.aborted) throw new AbortError({ cause: signal.reason });
  let cancel: (() => void) | undefined;
  const aborted = new Promise<never>((_resolve, reject) => {
    /** Preserve the cancelling waiter's reason without poisoning the cache. */
    cancel = (): void => reject(new AbortError({ cause: signal.reason }));
    signal.addEventListener('abort', cancel, { once: true });
  });
  try { return await Promise.race([promise, aborted]); }
  finally { if (cancel) signal.removeEventListener('abort', cancel); }
}

/** Decode response text without returning rounded integers or malformed JSON. */
export async function responseJson({ response }: { response: Response }): Promise<unknown> {
  try { return parseJson({ text: await response.text(), statusCode: response.status }); }
  catch (error) { throw jsonResponseError({error, statusCode: response.status}); }
}

function jsonResponseError({error, statusCode}: {error: unknown; statusCode: number}): Error {
  if (error instanceof NumericPrecisionError || error instanceof AbortError || error instanceof RequestTimeoutError) return error;
  return new MemoryApiError({statusCode, detail: 'response did not contain valid JSON'});
}

/** Match Python truthiness for optional JSON diagnostic message/code fields. */
function diagnosticValue({value}:{value:unknown}):boolean {
  if(Array.isArray(value))return value.length>0;
  if(value!==null&&typeof value==='object')return Object.keys(value).length>0;
  return !!value;
}
/** Keep primitive error messages readable, including non-string legacy diagnostics. */
function diagnosticText({value}:{value:unknown}):string {
  if(typeof value==='string')return value;
  if(value===true)return 'True';if(value===false)return 'False';
  return value!==null&&typeof value==='object'?JSON.stringify(value):String(value);
}

const JSON_ESCAPE = /\\(?:u([0-9A-Fa-f]{4})|(["\\/bfnrt]))/g;
const JSON_SIMPLE_ESCAPES: Record<string, string> = {
  '"': '"', '\\': '\\', '/': '/', b: '\b', f: '\f', n: '\n', r: '\r', t: '\t',
};
/** Decode JSON string escapes leniently, leaving anything else as it is. */
function jsonUnescaped(text: string): string {
  return text.replace(JSON_ESCAPE, (_match, hex: string | undefined, simple: string | undefined) =>
    hex ? String.fromCharCode(parseInt(hex, 16)) : JSON_SIMPLE_ESCAPES[simple as string] as string);
}
/** Decode runs of percent escapes as UTF-8, as Python's unquote does. */
function percentDecoded(text: string): string {
  return text.replace(/(?:%[0-9A-Fa-f]{2})+/g, run => new TextDecoder().decode(
    Uint8Array.from(run.match(/%[0-9A-Fa-f]{2}/g) as string[], escape => parseInt(escape.slice(1), 16))));
}
/** The text as written and after up to two rounds of URL or JSON decoding. */
function decodedViews(text: string): Set<string> {
  const views = new Set([text]);
  for (let round = 0; round < 2; round += 1) {
    for (const view of [...views]) {
      views.add(percentDecoded(view));
      views.add(jsonUnescaped(view));
    }
  }
  return views;
}

/**
 * Remove the presenting key if it appears in a diagnostic.
 *
 * Known spellings of the key are replaced where they appear. If the key can
 * still be recovered by URL or JSON decoding (an encoding no spelling covers),
 * the whole text is withheld.
 */
export function redactDiagnostic({value, authorization}: {value: string; authorization: string}): string {
  const secrets = [authorization];
  if (/^bearer /i.test(authorization)) {
    secrets.push(authorization.slice('Bearer '.length).trim());
  }
  const escapeLiteral = (text: string): string => text.replace(/[.*+?^$(){}|[\]\\]/g, '\\$&');
  const patterns: Array<[pattern: string, length: number]> = [];
  for (const secret of secrets) {
    if (!secret) continue;
    // RFC 3986 percent-encoding (Python's quote(safe='')) and encodeURIComponent.
    const component = encodeURIComponent(secret);
    const rfc3986 = component.replace(/[!'()*]/g, character =>
      '%' + character.charCodeAt(0).toString(16).toUpperCase());
    for (const encoded of [rfc3986, component]) {
      // Fold the hex digits in percent escapes, keeping the key case-sensitive.
      const percentPattern = escapeLiteral(encoded).replace(/%[0-9A-F]{2}/g, escape =>
        escape.replace(/[A-F]/g, digit => '[' + digit + digit.toLowerCase() + ']'));
      patterns.push([percentPattern, encoded.length]);
    }
    const json = JSON.stringify(secret).slice(1, -1);
    // Also cover JSON serializers that escape non-ASCII UTF-16 code units.
    const asciiJson = json.replace(/[\u007f-\uffff]/g, character =>
      '\\u' + character.charCodeAt(0).toString(16).padStart(4, '0'));
    const escaped = [json, asciiJson];
    // JSON may also escape "/" as "\/".
    escaped.push(...escaped.map(spelling => spelling.replace(/\//g, '\\/')));
    for (const spelling of [secret, ...escaped]) {
      patterns.push([escapeLiteral(spelling), spelling.length]);
    }
  }
  if (patterns.length) {
    // Prefer the full bearer value and longer escaped spellings at each position.
    patterns.sort((left, right) => right[1] - left[1]);
    value = value.replace(new RegExp(patterns.map(([pattern]) => pattern).join('|'), 'g'), '[redacted]');
    const views = decodedViews(value);
    if (secrets.some(secret => secret && [...views].some(view => view.includes(secret)))) return '[redacted]';
  }
  return value.replace(/(https?:\/\/)[^/\s@]+@/g, '$1[redacted]@');
}

function malformedStructuredError(response: Response): MemoryApiError {
  return new MemoryApiError({
    statusCode: response.status, detail: 'deployment API returned a malformed structured error', response,
  });
}

/** Inspect the reserved outage code before any route or status fallback. */
function inspectApiEnvelope({payload, response, authorization}: {
  payload: unknown; response: Response; authorization: string;
}) {
  const statusCode = response.status;
  const envelope = payload !== null && typeof payload === 'object' && !Array.isArray(payload)
    ? payload as Record<string, unknown> : undefined;
  const detail = envelope?.detail;
  const fields = detail !== null && typeof detail === 'object' && !Array.isArray(detail)
    ? detail as Record<string, unknown> : undefined;
  const code = 'object_store_unavailable';
  if (envelope && (envelope.code === code || fields?.code === code)) {
    const requestId = fields?.request_id;
    if (statusCode !== 503 || Object.keys(envelope).length !== 1
      || fields?.code !== code
      || Object.keys(fields).length !== (requestId === undefined ? 3 : 4)
      || typeof fields.message !== 'string' || fields.message.length === 0
      || typeof fields.retryable !== 'boolean'
      || (requestId !== undefined && typeof requestId !== 'string')) {
      throw malformedStructuredError(response);
    }
    throw new MemoryApiError({
      statusCode, detail: redactDiagnostic({value: fields.message, authorization}),
      code, retryable: fields.retryable, response,
      requestId: requestId ? redactDiagnostic({value: requestId, authorization}) : requestId,
    });
  }
  return {envelope, fields};
}

/** Recover only an envelope candidate after strict JSON or precision validation fails. */
function unparsedEnvelope({text, error}: {text: string; error: unknown}): unknown {
  if (!text.trimStart().startsWith('{')) return undefined;
  // Python's JSON parser also accepts NaN and infinities. Leave strings alone
  // and use null for those tokens when detecting a malformed reserved error.
  const candidate = error instanceof SyntaxError ? text.replace(
    /"(?:[^"\\]|\\[\s\S])*"|-?Infinity\b|\bNaN\b/g,
    token => token.startsWith('"') ? token : 'null',
  ) : text;
  try { return JSON.parse(candidate) as unknown; }
  catch { return undefined; }
}

async function decodeApiBody({response, authorization}: {response: Response; authorization: string}) {
  const statusCode = response.status;
  let text: string;
  try { text = await response.text(); }
  catch (error) {
    if (!response.ok) throw error;
    throw jsonResponseError({error, statusCode});
  }
  let payload: unknown;
  try { payload = parseJson({text, statusCode}); }
  catch (error) {
    // A numeric or depth failure in the reviver must not hide a reserved code.
    inspectApiEnvelope({payload: unparsedEnvelope({text, error}), response, authorization});
    if (response.ok) throw jsonResponseError({error, statusCode});
    if (error instanceof RangeError) throw malformedStructuredError(response);
    return {text, payload: undefined, envelope: undefined, fields: undefined};
  }
  return {text, payload, ...inspectApiEnvelope({payload, response, authorization})};
}

/** Decode the engine's admission refusal once the reserved error is ruled out. */
function rateLimited({response, envelope, fields, authorization}: {
  response: Response;
  envelope: Record<string, unknown> | undefined;
  fields: Record<string, unknown> | undefined;
  authorization: string;
}): RateLimited {
  const hint = response.headers.get('retry-after');
  const retryAfter = hint !== null && hint.trim() !== '' && Number.isFinite(Number(hint)) ? Number(hint) : undefined;
  const code = typeof fields?.code === 'string' ? fields.code : undefined;
  let detail = typeof envelope?.detail === 'string' ? envelope.detail : 'rate limited';
  if (fields) {
    const value = diagnosticValue({value: fields.message}) ? fields.message : code || detail;
    detail = diagnosticText({value});
  }
  return new RateLimited({
    detail: redactDiagnostic({value: detail, authorization}),
    code: code === undefined ? undefined : redactDiagnostic({value: code, authorization}),
    retryAfter,
  });
}

/** Decode issuer-account errors independently of engine-specific query envelopes. */
export async function checkedAccountResponse({response, authorization}:{response:Response; authorization:string}):Promise<unknown> {
  const {text, payload, envelope: body, fields} = await decodeApiBody({response, authorization});
  if (response.ok) return payload;
  if (response.status === 429) throw rateLimited({response, envelope: body, fields, authorization});
  const envelope = body?.detail;
  const code = typeof fields?.code === 'string' ? fields.code
    : response.status === 403 && envelope === 'owner_only' ? envelope : undefined;
  let detail = text;
  if (fields) {
    detail = diagnosticText({value: diagnosticValue({value: fields.message}) ? fields.message
      : diagnosticValue({value: fields.code}) ? fields.code : fields});
  } else if (envelope != null) {
    detail = diagnosticText({value: envelope});
  }
  const redact = (value: string): string => redactDiagnostic({value, authorization});
  if (response.status === 403 && code === 'agent_permission_disabled') {
    throw new AgentPermissionDisabled({
      detail: redact(detail),
      action: typeof fields?.action === 'string' ? redact(fields.action) : undefined,
      settingsUrl: typeof fields?.settings_url === 'string' ? redact(fields.settings_url) : undefined,
    });
  }
  throw new MemoryApiError({statusCode: response.status, detail: redact(detail), code: code === undefined ? undefined : redact(code)});
}

/** Decode exact public errors at their bound status, without generic retry policy. */
export async function checkedResponse({response, path, authorization = ''}: {
  response: Response; path: string; authorization?: string;
}): Promise<unknown> {
  const {text, payload, envelope, fields: detailObject} = await decodeApiBody({response, authorization});
  if (response.ok) return payload;
  if (response.status === 429) throw rateLimited({response, envelope, fields: detailObject, authorization});
  let detail = text;
  let code: string | undefined;
  const readinessFailure = path === '/readiness' && response.status >= 500 && response.status < 600;
  let retryable = readinessFailure ? readinessRetryableStatuses.has(response.status) : undefined;
  let requestId: string | undefined;
  if (envelope && 'detail' in envelope) {
    if (Object.keys(envelope).length !== 1) detail = 'deployment API returned a malformed error envelope';
    else if (detailObject) {
      if (path.startsWith('/query/')) {
        const keys = Object.keys(detailObject);
        const valid = keys.includes('code') && keys.includes('message') && keys.every(key => ['code','message','retryable','request_id'].includes(key))
          && typeof detailObject.code === 'string' && typeof detailObject.message === 'string' && detailObject.message.length > 0
          && (constants.queryErrorStatus as Record<string, number>)[detailObject.code] === response.status
          && (!('retryable' in detailObject) || typeof detailObject.retryable === 'boolean')
          && (!('request_id' in detailObject) || typeof detailObject.request_id === 'string');
        if (valid) {
          code = detailObject.code as string; detail = detailObject.message as string;
          retryable = detailObject.retryable as boolean | undefined; requestId = detailObject.request_id as string | undefined;
        } else detail = 'deployment API returned a malformed structured error';
      } else if (readinessFailure) {
        detail = typeof detailObject.message === 'string' && detailObject.message ? detailObject.message : JSON.stringify(detailObject);
        if (typeof detailObject.code === 'string') code = detailObject.code;
        if (typeof detailObject.retryable === 'boolean') retryable = detailObject.retryable;
        if (typeof detailObject.request_id === 'string') requestId = detailObject.request_id;
      } else if (detailObject.code === 'layer_unavailable') {
        throw new LayerUnavailable({ detail: detailObject.message ? String(detailObject.message) : '', layer: detailObject.layer ? String(detailObject.layer) : '' });
      } else if (detailObject.code === 'unknown_tag' && Array.isArray(detailObject.tags)) {
        throw new UnknownTag({ tags: detailObject.tags.map(tag => String(tag)), statusCode: response.status });
      } else if ((detailObject.code === 'conflict' || detailObject.code === 'tag_limit_exceeded') && typeof detailObject.message === 'string') {
        // D156 refusals keep their code: a duplicate tag name and a tag limit.
        code = detailObject.code; detail = detailObject.message;
      } else if (path.startsWith('/identity/') && typeof detailObject.code === 'string' && identityErrorCodes.has(detailObject.code) && typeof detailObject.message === 'string') {
        // D166: every identity refusal keeps its code; already_merged keeps its merge ids.
        const raw = 'merge_ids' in detailObject ? detailObject.merge_ids : [];
        const mergeIds = Array.isArray(raw) ? raw.map(value => String(value)) : null;
        if (mergeIds === null || !mergeIds.every(value => uuidPattern.test(value))) detail = 'deployment API returned a malformed identity refusal';
        else throw new IdentityRefused({ detail: detailObject.message, statusCode: response.status, code: String(detailObject.code), mergeIds: mergeIds.map(value => value.toLowerCase()) });
      } else if (detailObject.code === 'document_forgotten' || detailObject.code === 'forget_not_complete') {
        // D159: an ingest a forget record refuses keeps its code; the detail keeps the forget_id.
        code = detailObject.code; detail = JSON.stringify(detailObject);
      } else if (typeof detailObject.code === 'string' && processingErrorCodes.has(detailObject.code)) {
        // D185: per-file processing refusals keep their structured code.
        code = detailObject.code;
        detail = typeof detailObject.message === 'string' ? detailObject.message : JSON.stringify(detailObject);
      } else if (detailObject.code === 'invalid_parameter' && typeof detailObject.message === 'string') {
        // The structured 422 of operation arguments and of a D143 layers selection keeps its code.
        code = 'invalid_parameter'; detail = detailObject.message;
      } else if (path.startsWith('/uploads') && uploadErrorCodes.has(String(detailObject.code)) && typeof detailObject.message === 'string') {
        // The large-file upload's structured refusals (D183) keep their code.
        code = String(detailObject.code); detail = detailObject.message;
      } else detail = JSON.stringify(detailObject);
    } else {
      detail = typeof envelope.detail==='object' ? JSON.stringify(envelope.detail) : String(envelope.detail);
      // The large-file upload's plain string refusals (D183) keep their code.
      if (path.startsWith('/uploads') && uploadDetailCodes.has(detail)) code = detail;
    }
  }
  throw new MemoryApiError({ statusCode: response.status, detail, code, retryable, requestId, response });
}

/** D185 per-file processing refusal codes; each keeps its code on every surface. */
const processingErrorCodes = new Set([
  'processing_level_conflict', 'processing_level_unavailable',
  'storage_only_not_supported', 'storage_only_admission_required',
  'processing_level_admission_mismatch',
]);

/** The large-file upload's refusals (D183) that keep their code, as Python keeps them. */
const uploadErrorCodes = new Set(['upload_too_large', 'upload_parts_refused']);
const uploadDetailCodes = new Set(['upload_not_found', 'upload_refused', 'object_store_unavailable']);

/** D166 identity refusal codes; each keeps its code on every surface. */
const identityErrorCodes = new Set(['unknown_merge', 'is_reversal', 'absorbed_not_merged_into_survivor', 'survivor_unrooted', 'reversed_concurrently',
  'unknown_decision', 'same_entity', 'unknown_entity', 'retired_entity', 'unrooted_entity', 'already_merged', 'merge_failed']);
const uuidPattern = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;

/** Classify reads from the engine-owned route scope including read-only POSTs. */
export function readRoute({ method, path }: { method: string; path: string }): boolean {
  return constants.readRoutes.some(route => route.method === method.toUpperCase() && new RegExp(route.pattern).test(path));
}

/** Check for a misdirected response after validating the reserved error. */
export async function looksMoved({ response, authorization }: {
  response: Response; authorization: string;
}): Promise<boolean> {
  if (response.status !== 421 && response.status !== 404) return false;
  let text: string;
  try { text = await response.clone().text(); }
  catch { return true; }
  let payload: unknown;
  try { payload = JSON.parse(text) as unknown; }
  catch (error) {
    inspectApiEnvelope({payload: unparsedEnvelope({text, error}), response, authorization});
    return true;
  }
  const {envelope} = inspectApiEnvelope({payload, response, authorization});
  return response.status === 421 || !(envelope && 'detail' in envelope);
}
