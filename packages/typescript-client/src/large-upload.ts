/**
 * Large-file uploads through the host's multipart routes (D183).
 *
 * A body over MAX_SINGLE_REQUEST_BYTES is not sent as one `POST /ingest`. The
 * client starts the host's large-file upload (`POST /uploads`), sends the parts
 * straight to storage with the pre-signed URLs it answers, at most
 * PARTS_IN_FLIGHT at once, and completes the upload
 * (`POST /uploads/{upload_id}/complete`), which answers exactly as
 * `POST /ingest` does. After a successful start, any failure or cancellation
 * stops the part requests and sends one `DELETE /uploads/{upload_id}`.
 *
 * Only a part after a temporary failure and the complete after `429` or an
 * unknown outcome are repeated. The binding rules are
 * plan/designs/large_file_client_upload_design.md; Python's
 * remember.large_upload follows the same rules.
 *
 * A pre-signed part URL is a credential for writing that part: it never
 * appears in an error, and part requests never carry the API's Authorization.
 */
import type { OutputIngestedVersion } from './generated';
import { validateModel } from './validation';
import type { FileHandle } from 'node:fs/promises';
import { bounded, transportError, type HttpTransport } from './http';
import { AbortError, InputValidationError, MemoryApiError, RateLimited, RequestTimeoutError } from './errors';

/** The largest body either client sends in one request: remember.dev's request cap. */
export const MAX_SINGLE_REQUEST_BYTES = 100_000_000;
/** Parts in flight at once; each is held in memory while it is sent. */
export const PARTS_IN_FLIGHT = 4;

/** Bytes of a large-file upload stored so far. */
export interface UploadProgress { sentBytes:number; totalBytes:number; }

const partAttempts=5;
const partRetryStatuses=new Set([408,429,500,502,503,504,524]);
const partMaxWaitMs=60_000;
const completeBudgetMs=30*60_000;
const completeUnknownStatuses=new Set([0,502,503,504,524]);
const completeUnknownRetries=4;
const abortTimeoutMs=30_000;
const loopbackHosts=new Set(['localhost','127.0.0.1','[::1]']);
const uploadIdPattern=/^[A-Za-z0-9._~-]+$/;
/** The retry loops' clock and waits; tests replace them. */
export const uploadTiming={now:():number=>Date.now(),sleep:(options:{milliseconds:number;signal:AbortSignal}):Promise<void>=>sleep(options)};

/** The client's single exchange with the deployment's API; read decides what a response means. */
export type Exchange=<T>(options:{method:string;path:string;body?:unknown;signal?:AbortSignal;timeoutMs?:number;read:(exchanged:{response:Response;authorization:string})=>Promise<T>})=>Promise<T>;
/** The SDK's error mapping and JSON decoding for one API response. */
export type Checked=(options:{response:Response;path:string;authorization:string})=>Promise<unknown>;

/** A body read one part at a time. */
export interface UploadSource {
  readonly size:number;
  read(options:{offset:number;length:number}):Promise<Uint8Array>;
  checkUnchanged():Promise<void>;
}

/** The file changed under the upload; reported like a file-system error. */
function changed({path}:{path:string}):Error {
  return Object.assign(new Error(`${path} changed while it was being uploaded; nothing was stored`),{syscall:'read',path});
}

/** An open file, read at each part's offset. */
export function fileSource({handle,path,size}:{handle:FileHandle;path:string;size:number}):UploadSource {
  return {
    size,
    async read({offset,length}) {
      const buffer=new Uint8Array(length);let done=0;
      while(done<length) {
        const {bytesRead}=await handle.read(buffer,done,length-done,offset+done);
        if(bytesRead===0)throw changed({path});
        done+=bytesRead;
      }
      return buffer;
    },
    async checkUnchanged() {if((await handle.stat()).size!==size)throw changed({path});},
  };
}

/** Bytes the caller passed, sliced one part at a time. */
export function bytesSource({content}:{content:Uint8Array}):UploadSource {
  return {size:content.byteLength,read:async({offset,length})=>content.subarray(offset,offset+length),checkUnchanged:async()=>undefined};
}

interface StartedPart {part_number:number;url:string;}

/**
 * Send source through the host's large-file upload.
 *
 * Returns the complete's JSON answer (an IngestedVersion), or null when the
 * deployment has no large-file upload, so the caller sends one POST /ingest
 * instead. unsupported names the options the call set that the upload cannot
 * carry; on a host that has the upload, the call is refused with
 * InputValidationError after the upload it started is aborted.
 */
export async function uploadLargeFile({exchange,checked,storage,source,mime,filename,title,sourcePath,allowForgotten,processing,unsupported,onProgress,signal,timeoutMs,controllers}:{
  exchange:Exchange;checked:Checked;storage:HttpTransport;source:UploadSource;mime:string;filename:string;title?:string|null;sourcePath?:string|null;allowForgotten:boolean;
  processing?:'files_only'|'sources'|'full'|null;
  unsupported:readonly string[];onProgress?:((progress:UploadProgress)=>void)|undefined;signal?:AbortSignal|undefined;timeoutMs:number;controllers:Set<AbortController>;
}):Promise<OutputIngestedVersion|null> {
  if(signal?.aborted)throw new AbortError({cause:signal.reason});
  // The caller's signal and close() end the whole upload; timeoutMs bounds each request.
  const upload=new AbortController();
  const cancel=():void=>upload.abort(new AbortError({cause:signal?.reason}));
  signal?.addEventListener('abort',cancel,{once:true});
  controllers.add(upload);
  try {
    const startBody:Record<string,unknown>={size:source.size,mime};
    if(processing!=null)startBody.processing=processing;
    const answer=await exchange({method:'POST',path:'/uploads',body:startBody,signal:upload.signal,timeoutMs,read:async({response,authorization})=>{
      // The engine's own 404 for an unknown route: a self-hosted engine, which takes any size in one request.
      if(response.status===404&&await noSuchRoute({response}))return null;
      return {payload:await checked({response,path:'/uploads',authorization}),status:response.status};
    }});
    if(answer===null)return null;
    const uploadPath=`/uploads/${encodeURIComponent(uploadId({payload:answer.payload,status:answer.status}))}`;
    try {
      const parts=startedParts({payload:answer.payload,status:answer.status,size:source.size});
      const confirmed=(answer.payload as {processing?:unknown}).processing;
      if(processing!=null&&confirmed!==processing)throw new MemoryApiError({statusCode:answer.status,code:'processing_level_unconfirmed',retryable:false,
        detail:`POST /uploads did not confirm requested processing level '${processing}'; the upload was aborted and nothing was stored.`});
      if(unsupported.length)throw new InputValidationError({detail:'Files over 100,000,000 bytes are sent with the large-file upload, which records the filename, title, source path and MIME type'
        +` only; it cannot carry ${unsupported.join(', ')}. Send the file without them`
        +(unsupported.includes('tags')?', then add the tags with `remember documents tag <doc_id> --add <tag>` (updateDocumentTags({add})).':'.')});
      onProgress?.({sentBytes:0,totalBytes:source.size});
      const etags=await sendParts({storage,source,parts,onProgress,signal:upload.signal,timeoutMs});
      await source.checkUnchanged();
      const body:Record<string,unknown>={parts:[...etags.keys()].sort((a,b)=>a-b).map(number=>({part_number:number,etag:etags.get(number)})),filename};
      if(title!=null)body.title=title;
      if(sourcePath!=null)body.source_path=sourcePath;
      if(allowForgotten)body.allow_forgotten=true;
      const value=await complete({exchange,checked,path:`${uploadPath}/complete`,body,signal:upload.signal,timeoutMs});
      // Only a missing start route can signal fallback to a single POST.
      return validateModel({name:'IngestedVersion',value,response:true});
    } catch(error) {
      await abortUpload({exchange,checked,path:uploadPath});
      throw error;
    }
  } finally {
    signal?.removeEventListener('abort',cancel);
    controllers.delete(upload);
  }
}

/** Whether a 404 is exactly the engine's answer for a route it lacks. */
async function noSuchRoute({response}:{response:Response}):Promise<boolean> {
  try {
    const body=JSON.parse(await response.clone().text()) as unknown;
    return body!==null&&typeof body==='object'&&!Array.isArray(body)&&Object.keys(body).length===1&&(body as {detail?:unknown}).detail==='Not Found';
  } catch {return false;}
}

/** A start answer the client cannot use; never quotes a part URL. */
function invalidStart({status}:{status:number}):MemoryApiError {return new MemoryApiError({statusCode:status,detail:'POST /uploads returned an invalid answer'});}

/** The answer's upload ID: one path segment other than . and .. */
function uploadId({payload,status}:{payload:unknown;status:number}):string {
  const value=payload!==null&&typeof payload==='object'?(payload as {upload_id?:unknown}).upload_id:undefined;
  if(typeof value!=='string'||!uploadIdPattern.test(value)||value==='.'||value==='..')throw invalidStart({status});
  return value;
}

/** The parts, which must cover the file exactly once at safe URLs. */
function startedParts({payload,status,size}:{payload:unknown;status:number;size:number}):{parts:StartedPart[];partSize:number} {
  const {part_size:partSize,parts}=payload as {part_size?:unknown;parts?:unknown};
  if(typeof partSize!=='number'||!Number.isSafeInteger(partSize)||partSize<=0||!Array.isArray(parts))throw invalidStart({status});
  const count=Math.ceil(size/partSize);
  if(parts.length!==count)throw invalidStart({status});
  parts.forEach((part:unknown,index)=>{
    const {part_number:number,url}=(part??{}) as {part_number?:unknown;url?:unknown};
    if(number!==index+1||!storageUrl({url}))throw invalidStart({status});
  });
  return {parts:parts as StartedPart[],partSize};
}

/** Absolute, no user information, https or http on a loopback host (local test hosts). */
function storageUrl({url}:{url:unknown}):boolean {
  if(typeof url!=='string')return false;
  let parsed:URL;
  try {parsed=new URL(url);} catch {return false;}
  if(!parsed.hostname||parsed.username||parsed.password)return false;
  return parsed.protocol==='https:'||(parsed.protocol==='http:'&&loopbackHosts.has(parsed.hostname));
}

/** Store every part, at most PARTS_IN_FLIGHT at once; their ETags by part number. */
async function sendParts({storage,source,parts:{parts,partSize},onProgress,signal,timeoutMs}:{
  storage:HttpTransport;source:UploadSource;parts:{parts:StartedPart[];partSize:number};onProgress?:((progress:UploadProgress)=>void)|undefined;signal:AbortSignal;timeoutMs:number;
}):Promise<Map<number,string>> {
  // One part failing for good, or the upload ending, stops every other part.
  if(signal.aborted)throw signal.reason;
  const stop=new AbortController();
  const relay=():void=>stop.abort(signal.reason);
  signal.addEventListener('abort',relay,{once:true});
  const queue=[...parts];const etags=new Map<number,string>();
  let stored=0;let failure:{error:unknown}|undefined;
  const worker=async():Promise<void>=>{
    while(queue.length&&!stop.signal.aborted) {
      const part=queue.shift()!;
      const offset=(part.part_number-1)*partSize;const length=Math.min(partSize,source.size-offset);
      etags.set(part.part_number,await sendPart({storage,source,part,count:parts.length,offset,length,signal:stop.signal,timeoutMs}));
      stored+=length;
      onProgress?.({sentBytes:stored,totalBytes:source.size});
    }
  };
  try {
    await Promise.all(Array.from({length:Math.min(PARTS_IN_FLIGHT,parts.length)},async()=>{
      try {await worker();}
      catch(error) {failure??={error};stop.abort(error);}
    }));
  } finally {signal.removeEventListener('abort',relay);}
  if(failure)throw failure.error;
  if(signal.aborted)throw signal.reason;
  return etags;
}

/** PUT one part, repeating only temporary failures; its ETag. */
async function sendPart({storage,source,part,count,offset,length,signal,timeoutMs}:{
  storage:HttpTransport;source:UploadSource;part:StartedPart;count:number;offset:number;length:number;signal:AbortSignal;timeoutMs:number;
}):Promise<string> {
  const data=await source.read({offset,length});
  const host=new URL(part.url).hostname||'storage';
  const failed=({status,cause}:{status:number;cause:string}):MemoryApiError=>new MemoryApiError({statusCode:status,code:'upload_part_failed',retryable:false,
    detail:`Part ${part.part_number} of ${count} could not be stored at ${host} (${cause}). The upload was aborted; nothing was stored.`});
  for(let attempt=1;attempt<=partAttempts;attempt++) {
    if(signal.aborted)throw signal.reason;
    let status=0;let cause:string;let waitMs:number|undefined;
    try {
      // No Authorization, cookies or Content-Type: the URL itself is the credential.
      // Deliver cancellation to storage, then wait for the PUT to settle
      // before cleanup. The request deadline still bounds a stuck transport.
      const response=await bounded({timeoutMs,work:active=>storage.request({method:'PUT',url:part.url,headers:{'Content-Length':String(length)},body:data,signal:AbortSignal.any([signal,active])})});
      if(signal.aborted)throw signal.reason;
      status=response.status;
      await response.body?.cancel();
      if(response.ok) {
        const etag=response.headers.get('etag');
        if(!etag)throw failed({status,cause:'no ETag in the answer'});
        return etag;
      }
      cause=`HTTP ${status}`;
      if(!partRetryStatuses.has(status))throw failed({status,cause});
      waitMs=retryAfterMs({response});
    } catch(error) {
      if(signal.aborted)throw signal.reason;
      if(error instanceof MemoryApiError&&error.code==='upload_part_failed')throw error;
      // Only a network failure or a timed-out attempt (RequestTimeoutError) is repeated.
      const failure=transportError({error});
      if(!(failure instanceof MemoryApiError)||failure.statusCode!==0||failure.retryable===false)throw failure;
      cause=failure instanceof RequestTimeoutError?'timeout':String((failure.cause as {code?:unknown}|undefined)?.code??'network error');
    }
    if(attempt===partAttempts)throw failed({status,cause});
    await uploadTiming.sleep({milliseconds:Math.min(waitMs??1000*2**(attempt-1),partMaxWaitMs),signal});
  }
  throw new Error('unreachable part state');
}

/** A Retry-After in milliseconds, when the answer gives a usable one. */
function retryAfterMs({response}:{response:Response}):number|undefined {
  const value=response.headers.get('retry-after')?.trim();
  if(!value)return undefined;
  const seconds=Number(value);
  return Number.isFinite(seconds)&&seconds>=0?seconds*1000:undefined;
}

/** Complete the upload, repeating it only after 429 or an unknown outcome. */
async function complete({exchange,checked,path,body,signal,timeoutMs}:{exchange:Exchange;checked:Checked;path:string;body:Record<string,unknown>;signal:AbortSignal;timeoutMs:number}):Promise<unknown> {
  const giveUpAt=uploadTiming.now()+completeBudgetMs;
  let unknown=0;let last:MemoryApiError|undefined;let lastUnknown:MemoryApiError|undefined;
  while(true) {
    let waitMs:number;
    try {
      return await exchange({method:'POST',path,body,signal,timeoutMs,read:({response,authorization})=>checked({response,path,authorization})});
    } catch(error) {
      if(signal.aborted)throw error;
      if(error instanceof RateLimited) {
        last=error;
        const asked=error.retryAfter;
        waitMs=1000*Math.min(Math.max(asked!==undefined&&Number.isFinite(asked)&&asked>=0?asked:5,1),60);
      } else if(error instanceof MemoryApiError&&completeUnknownStatuses.has(error.statusCode)&&!(error.statusCode===503&&error.retryable===false)) {
        // A D165 storage outage the host says not to repeat is raised above.
        last=lastUnknown=error;
        if(unknown===completeUnknownRetries)throw outcomeUnknown({error});
        unknown+=1;waitMs=1000*2**unknown;
      } else throw error;
    }
    if(uploadTiming.now()+waitMs>giveUpAt) {
      // An earlier attempt may have registered the file.
      if(lastUnknown)throw outcomeUnknown({error:lastUnknown});
      throw last;
    }
    await uploadTiming.sleep({milliseconds:waitMs,signal});
  }
}

/** The complete may have registered the file; say so instead of guessing. */
function outcomeUnknown({error}:{error:MemoryApiError}):MemoryApiError {
  return new MemoryApiError({statusCode:error.statusCode,code:'upload_outcome_unknown',retryable:false,cause:error,
    detail:`The file was uploaded, but the deployment did not confirm its registration (${error.detail}). It may still appear as a document: check \`remember documents list\` before sending it again.`});
}

/** Abort the upload once, with its own deadline; the original error stays the one raised. */
async function abortUpload({exchange,checked,path}:{exchange:Exchange;checked:Checked;path:string}):Promise<void> {
  try {
    await exchange({method:'DELETE',path,timeoutMs:abortTimeoutMs,read:async({response,authorization})=>{
      if(!response.ok)await checked({response,path,authorization});
      await response.body?.cancel();
    }});
  } catch {
    // Storage deletes unfinished parts within 7 days.
  }
}

/** Wait, ending at once when the upload is cancelled. */
async function sleep({milliseconds,signal}:{milliseconds:number;signal:AbortSignal}):Promise<void> {
  if(signal.aborted)throw signal.reason;
  await new Promise<void>((resolve,reject)=>{
    const done=():void=>{signal.removeEventListener('abort',cancel);resolve();};
    const cancel=():void=>{clearTimeout(timer);reject(signal.reason);};
    const timer=setTimeout(done,milliseconds);signal.addEventListener('abort',cancel,{once:true});
  });
}
