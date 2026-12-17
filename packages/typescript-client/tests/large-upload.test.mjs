/** D183: bodies over the single-request cap go through the host's large-file upload. */
import {test,beforeEach,afterEach} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,writeFileSync,truncateSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {Client,MemoryClient,MemoryApiError,RateLimited,InputValidationError,AbortError,mapError,MAX_SINGLE_REQUEST_BYTES,PARTS_IN_FLIGHT,uploadTiming} from '../.test-build/internal.js';

const API='https://memory.test';
const STORAGE='storage.test';
const OVER=MAX_SINGLE_REQUEST_BYTES+1;
const version={deployment_id:'10000000-0000-0000-0000-000000000001',doc_id:'10000000-0000-0000-0000-000000000002',version_id:'10000000-0000-0000-0000-000000000003',
  content_hash:'a'.repeat(64),created:true,mime:'application/pdf',title:'big',versioning_mode:'snapshot'};
let directory;
const realTiming={...uploadTiming};
beforeEach(()=>{
  directory=mkdtempSync(join(tmpdir(),'remember-large-'));
  uploadTiming.sleep=async()=>undefined;
});
afterEach(()=>{rmSync(directory,{recursive:true,force:true});Object.assign(uploadTiming,realTiming);});

/** A sparse file of size bytes, cheap at any size. */
function sparse(size,name='big.pdf'){const path=join(directory,name);writeFileSync(path,'');truncateSync(path,size);return path;}

/** An in-process fake of the hosted upload routes and their storage. */
function host({partSize=10_000_000,start,part,complete,processingLevels}={}) {
  const state={log:[],partHeaders:[],stored:new Map(),attempts:new Map(),inFlight:0,mostInFlight:0,completeBodies:[],ingestQueries:[],aborts:0};
  state.request=async({method,url,query,headers,body,signal})=>{
    const target=new URL(url);for(const [name,value] of query??[])target.searchParams.append(name,value);
    state.log.push([method,target.pathname]);
    if(target.hostname===STORAGE) {
      const number=Number(target.searchParams.get('partNumber'));
      state.partHeaders.push(new Headers(headers));
      state.inFlight++;state.mostInFlight=Math.max(state.mostInFlight,state.inFlight);
      const attempt=(state.attempts.get(number)??0)+1;state.attempts.set(number,attempt);
      try {
        await new Promise(resolve=>setTimeout(resolve,2));
        if(signal?.aborted)throw signal.reason;
        const answer=part?.(number,attempt);
        if(answer)return answer;
        assert.equal(Number(new Headers(headers).get('content-length')),body.byteLength);
        state.stored.set(number,body.byteLength);
        return new Response(null,{status:200,headers:{ETag:`"etag-${number}"`}});
      } finally {state.inFlight--;}
    }
    if(method==='GET'&&target.pathname==='/ingest/processing-levels') {
      if(!processingLevels)return Response.json({detail:'Not Found'},{status:404});
      return Response.json(processingLevels);
    }
    if(method==='POST'&&target.pathname==='/uploads') {
      const request=JSON.parse(body);state.start=request;
      if(start)return start(request);
      const count=Math.ceil(request.size/partSize);
      return Response.json({upload_id:'descriptor.mac',part_size:partSize,expires_at:'2026-12-14T18:00:00Z',
        ...(request.processing?{processing:request.processing}:{}),
        parts:Array.from({length:count},(_,index)=>({part_number:index+1,url:`https://${STORAGE}/raw/k?partNumber=${index+1}&X-Amz-Signature=presigned-secret`}))});
    }
    if(method==='POST'&&target.pathname==='/uploads/descriptor.mac/complete') {
      state.completeBodies.push(JSON.parse(body));
      const answer=complete?.(state.completeBodies.length);
      return answer??Response.json({...version,...(state.start?.processing?{processing:state.start.processing}:{})});
    }
    if(method==='DELETE'&&target.pathname==='/uploads/descriptor.mac'){state.aborts++;return new Response(null,{status:204});}
    if(method==='POST'&&(target.pathname==='/ingest'||target.pathname==='/ingest/with-processing')) {
      state.ingestQueries.push([...target.searchParams]);
      return Response.json({...version,...(target.pathname==='/ingest/with-processing'?{processing:target.searchParams.get('processing')}:{})});
    }
    return Response.json({detail:'Not Found'},{status:404});
  };
  return state;
}

/** A client whose API and storage requests both reach the fake. */
function client(state,options={}) {return new Client({apiKey:'rmb_test-key',baseUrl:API,transport:{request:options=>state.request(options)},...options});}

test('the cap is remember.dev request limit, four parts in flight',()=>{
  assert.equal(MAX_SINGLE_REQUEST_BYTES,100_000_000);
  assert.equal(PARTS_IN_FLIGHT,4);
});

test('a body at the cap takes one request',async()=>{
  const state=host();const memory=client(state);
  try {await memory.ingest({content:new Uint8Array(MAX_SINGLE_REQUEST_BYTES),filename:'at-cap.bin'});}
  finally {memory.close();}
  assert.deepEqual(state.log,[['POST','/ingest']]);
});

test('a large file is sent in parts with progress and no credential',async()=>{
  const state=host();const memory=client(state);const progress=[];
  let result;
  try {result=await memory.ingestFile({filePath:sparse(OVER),title:'Big',sourcePath:'docs/',onProgress:value=>progress.push(value)});}
  finally {memory.close();}
  assert.equal(result.version_id,version.version_id);
  assert.deepEqual(state.start,{size:OVER,mime:'application/pdf'});
  assert.equal(state.stored.size,11);
  assert.equal([...state.stored.values()].reduce((a,b)=>a+b,0),OVER);
  assert.ok(state.mostInFlight<=PARTS_IN_FLIGHT);
  for(const headers of state.partHeaders) {
    assert.equal(headers.get('authorization'),null);
    assert.equal(headers.get('cookie'),null);
    assert.equal(headers.get('content-type'),null);
  }
  assert.deepEqual(state.completeBodies,[{parts:Array.from({length:11},(_,index)=>({part_number:index+1,etag:`"etag-${index+1}"`})),filename:'big.pdf',title:'Big',source_path:'docs/'}]);
  assert.equal(state.aborts,0);
  assert.deepEqual(progress[0],{sentBytes:0,totalBytes:OVER});
  assert.deepEqual(progress.at(-1),{sentBytes:OVER,totalBytes:OVER});
  assert.equal(progress.length,12);
  assert.ok(progress.every((value,index)=>index===0||value.sentBytes>progress[index-1].sentBytes));
});

test('a host without the route takes one request with every option',async()=>{
  const state=host({start:()=>Response.json({detail:'Not Found'},{status:404})});const memory=client(state);
  try {await memory.ingestFile({filePath:sparse(OVER),sourceKind:'contracts',sourceRef:'acme',versionKey:'v1',tags:['project:x']});}
  finally {memory.close();}
  assert.deepEqual(state.log.map(([method,path])=>`${method} ${path}`),['POST /uploads','POST /ingest']);
  const query=Object.fromEntries(state.ingestQueries[0]);
  assert.equal(query.source_ref,'acme');assert.equal(query.version_key,'v1');assert.equal(query.tags,'project:x');
});

for(const answer of [()=>new Response('<html>moved</html>',{status:404}),()=>Response.json({detail:'deployment_not_found'},{status:404}),()=>Response.json({detail:'Not Found',extra:1},{status:404})]) {
  test('any other 404 on start is raised',async()=>{
    const state=host({start:answer});const memory=client(state);
    try {await assert.rejects(memory.ingestFile({filePath:sparse(OVER)}),error=>error instanceof MemoryApiError&&error.statusCode===404);}
    finally {memory.close();}
    assert.ok(!state.log.some(([,path])=>path==='/ingest'));
  });
}

test('upload_too_large keeps its code',async()=>{
  const state=host({start:()=>Response.json({detail:{code:'upload_too_large',message:'over 5 GiB'}},{status:413})});const memory=client(state);
  try {await assert.rejects(memory.ingestFile({filePath:sparse(OVER)}),error=>error.code==='upload_too_large'&&error.detail==='over 5 GiB');}
  finally {memory.close();}
  assert.equal(mapError({error:new MemoryApiError({statusCode:413,detail:'d',code:'upload_too_large'})}).code,'upload_too_large');
});

for(const [option,value] of [['tags',['project:x']],['versionKey','v1'],['versioningMode','living'],['sourceRef','acme']]) {
  test(`${option} cannot ride the upload: it aborts and is refused`,async()=>{
    const state=host();const memory=client(state);
    const options={filePath:sparse(OVER),[option]:value,...(option==='tags'?{}:{sourceKind:'contracts',sourceRef:'acme'})};
    try {await assert.rejects(memory.ingestFile(options),error=>error instanceof InputValidationError&&error.message.includes(option)&&(option!=='tags'||error.message.includes('documents tag')));}
    finally {memory.close();}
    assert.equal(state.aborts,1);
    assert.equal(state.stored.size,0);
  });
}

test('a part is retried after a temporary failure',async()=>{
  const state=host({part:(number,attempt)=>number===2&&attempt<3?new Response(null,{status:503,headers:{'Retry-After':'0'}}):undefined});const memory=client(state);
  try {await memory.ingestFile({filePath:sparse(OVER)});}
  finally {memory.close();}
  assert.equal(state.attempts.get(2),3);
  assert.equal(state.aborts,0);
});

for(const status of [403,404]) {
  test(`a part answered ${status} aborts without a retry`,async()=>{
    const state=host({part:number=>number===1?new Response('denied',{status}):undefined});const memory=client(state);
    try {
      await assert.rejects(memory.ingestFile({filePath:sparse(OVER)}),error=>error.code==='upload_part_failed'&&error.statusCode===status
        &&!error.message.includes('presigned-secret')&&error.message.includes(STORAGE));
    } finally {memory.close();}
    assert.equal(state.attempts.get(1),1);
    assert.equal(state.aborts,1);
    assert.equal(state.completeBodies.length,0);
    assert.deepEqual(state.log.at(-1),['DELETE','/uploads/descriptor.mac']);
  });
}

test('a part failing five times aborts',async()=>{
  const state=host({part:number=>number===1?new Response(null,{status:500}):undefined});const memory=client(state);
  try {await assert.rejects(memory.ingestFile({filePath:sparse(OVER)}),error=>error.code==='upload_part_failed');}
  finally {memory.close();}
  assert.equal(state.attempts.get(1),5);
  assert.equal(state.aborts,1);
});

test('a network failure on a part is retried',async()=>{
  const state=host({part:(number,attempt)=>{if(number===3&&attempt===1)throw Object.assign(new Error('reset'),{code:'ECONNRESET'});}});const memory=client(state);
  try {await memory.ingestFile({filePath:sparse(OVER)});}
  finally {memory.close();}
  assert.equal(state.attempts.get(3),2);
});

test('complete waits out a busy deployment and repeats unknown outcomes',async()=>{
  const waits=[];uploadTiming.sleep=async({milliseconds})=>{waits.push(milliseconds);};
  const state=host({complete:attempt=>attempt===1?Response.json({detail:{code:'concurrency_limited',message:'busy'}},{status:429,headers:{'Retry-After':'-5'}})
    :attempt===2?new Response('timeout',{status:524}):undefined});
  const memory=client(state);
  try {await memory.ingestFile({filePath:sparse(OVER)});}
  finally {memory.close();}
  assert.equal(state.completeBodies.length,3);
  assert.deepEqual(waits,[5000,2000]);
});

test('invalid completion never falls back to ingest',async()=>{
  const state=host({complete:()=>Response.json(null)});const memory=client(state);
  try {await assert.rejects(memory.ingestFile({filePath:sparse(OVER)}),MemoryApiError);}
  finally {memory.close();}
  assert.equal(state.completeBodies.length,1);
  assert.equal(state.aborts,1);
  assert.deepEqual(state.ingestQueries,[]);
});

test('aborting the signal waits for each PUT before the DELETE',async()=>{
  const controller=new AbortController();
  const state=host({part:number=>{if(number===1)controller.abort();}});
  const request=state.request;let pendingAtDelete;
  state.request=async options=>{
    if(options.method==='DELETE')pendingAtDelete=state.inFlight;
    return request(options);
  };
  const memory=client(state);
  try {await assert.rejects(memory.ingestFile({filePath:sparse(OVER),signal:controller.signal}),AbortError);}
  finally {memory.close();}
  assert.equal(pendingAtDelete,0);
});

test('closing the client from initial progress aborts before any part',async()=>{
  const state=host();const memory=client(state);
  await assert.rejects(memory.ingestFile({filePath:sparse(OVER),onProgress:()=>memory.close()}),AbortError);
  assert.deepEqual(state.log,[['POST','/uploads'],['DELETE','/uploads/descriptor.mac']]);
});

test('complete gives up with an unknown outcome',async()=>{
  const state=host({complete:()=>new Response('bad gateway',{status:502})});const memory=client(state);
  try {await assert.rejects(memory.ingestFile({filePath:sparse(OVER)}),error=>error.code==='upload_outcome_unknown'&&error.retryable===false&&error.statusCode===502);}
  finally {memory.close();}
  assert.equal(state.completeBodies.length,5);
  const mapped=mapError({error:new MemoryApiError({statusCode:0,detail:'d',code:'upload_outcome_unknown'})});
  assert.equal(mapped.code,'upload_outcome_unknown');assert.equal(mapped.retryable,false);
});

test('a busy deployment after an unknown outcome is still unknown',async()=>{
  let now=0;uploadTiming.now=()=>now;uploadTiming.sleep=async({milliseconds})=>{now+=milliseconds;};
  const state=host({complete:attempt=>attempt===1?new Response('timeout',{status:524}):Response.json({detail:{code:'concurrency_limited',message:'busy'}},{status:429,headers:{'Retry-After':'600'}})});
  const memory=client(state);
  try {await assert.rejects(memory.ingestFile({filePath:sparse(OVER)}),error=>error.code==='upload_outcome_unknown'&&error.statusCode===524);}
  finally {memory.close();}
});

test('a refused complete is not repeated',async()=>{
  const state=host({complete:()=>Response.json({detail:'upload_not_found'},{status:404})});const memory=client(state);
  try {await assert.rejects(memory.ingestFile({filePath:sparse(OVER)}),error=>error.code==='upload_not_found');}
  finally {memory.close();}
  assert.equal(state.completeBodies.length,1);
  assert.equal(state.aborts,1);
});

for(const fields of [{part_size:0},{part_size:true},{parts:[{part_number:'1',url:`https://${STORAGE}/p`}]},{parts:[{part_number:1,url:`http://${STORAGE}/p`}]},{parts:[{part_number:1,url:`https://u:p@${STORAGE}/p`}]}]) {
  test(`a malformed start answer aborts: ${JSON.stringify(fields)}`,async()=>{
    const state=host({start:()=>Response.json({upload_id:'descriptor.mac',part_size:OVER,parts:[{part_number:1,url:`https://${STORAGE}/p?partNumber=1`}],...fields})});const memory=client(state);
    try {await assert.rejects(memory.ingestFile({filePath:sparse(OVER)}),error=>error instanceof MemoryApiError&&error.detail==='POST /uploads returned an invalid answer');}
    finally {memory.close();}
    assert.equal(state.aborts,1);
  });
}

test('an invalid upload ID raises without an abort',async()=>{
  const state=host({start:()=>Response.json({upload_id:'../x',part_size:OVER,parts:[]})});const memory=client(state);
  try {await assert.rejects(memory.ingestFile({filePath:sparse(OVER)}),/invalid answer/);}
  finally {memory.close();}
  assert.deepEqual(state.log.map(([method])=>method),['POST']);
});

test('a file that shrinks during the upload aborts',async()=>{
  const path=sparse(OVER);
  const state=host({part:number=>{if(number===1)truncateSync(path,5);}});const memory=client(state);
  try {await assert.rejects(memory.ingestFile({filePath:path}),error=>'syscall' in error&&/changed while it was being uploaded/.test(error.message));}
  finally {memory.close();}
  assert.equal(state.aborts,1);
  assert.equal(state.completeBodies.length,0);
});

test('aborting the signal stops the parts, aborts and raises AbortError',async()=>{
  const controller=new AbortController();
  const state=host({part:number=>{if(number===2)controller.abort();}});const memory=client(state);
  try {await assert.rejects(memory.ingestFile({filePath:sparse(OVER),signal:controller.signal}),AbortError);}
  finally {memory.close();}
  assert.equal(state.aborts,1);
  assert.equal(state.completeBodies.length,0);
  assert.deepEqual(state.log.at(-1),['DELETE','/uploads/descriptor.mac']);
});

test('parts never use an injected client',async()=>{
  const state=host();const seen=[];
  const memory=new MemoryClient({client:{request:async({method,path,query,headers,body,signal})=>{
    seen.push(path);
    return state.request({method,url:API+path,query,headers,body,signal});
  }}});
  // The default Node transport cannot reach storage.test: the parts fail there, never through the injected client.
  try {await assert.rejects(memory.ingest({content:new Uint8Array(OVER),filename:'z.bin'}),error=>error.code==='upload_part_failed'&&error.statusCode===0);}
  finally {memory.close();}
  assert.deepEqual(seen,['/uploads','/uploads/descriptor.mac']);
});

test('the shared error mapping keeps upload codes ahead of status rules',()=>{
  for(const [code,status,retryable] of [['upload_part_failed',403,true],['upload_part_failed',429,true],['upload_outcome_unknown',429,false],['upload_parts_refused',422,true]]) {
    const mapped=mapError({error:new MemoryApiError({statusCode:status,detail:'d',code})});
    assert.equal(mapped.code,code);assert.equal(mapped.retryable,retryable);
  }
  for(const [code,status] of [['processing_level_conflict',409],['processing_level_unavailable',409],['storage_only_not_supported',409],['processing_level_admission_mismatch',409],['storage_only_admission_required',403],['processing_levels_unsupported',404],['processing_level_unconfirmed',200]]) {
    const mapped=mapError({error:new MemoryApiError({statusCode:status,detail:'d',code})});
    assert.equal(mapped.code,code);assert.equal(mapped.status_code,status);assert.equal(mapped.retryable,false);
  }
});

test('explicit processing preflights, routes direct and multipart, and fails closed on legacy',async()=>{
  const levels={levels:['files_only','sources','full'],default:'full'};
  // Direct upload uses /ingest/with-processing after preflight.
  const direct=host({processingLevels:levels});const dc=client(direct);
  try {
    const res=await dc.ingest({content:new TextEncoder().encode('hello'),filename:'log.txt',processing:'files_only'});
    assert.equal(res.processing,'files_only');
  } finally {dc.close();}
  assert.deepEqual(direct.log,[['GET','/ingest/processing-levels'],['POST','/ingest/with-processing']]);
  assert.equal(Object.fromEntries(direct.ingestQueries[0]).processing,'files_only');

  // Multipart sends processing on POST /uploads start only and verifies echo.
  const multi=host({processingLevels:levels});const mc=client(multi);
  try {
    const res=await mc.ingestFile({filePath:sparse(OVER),processing:'files_only'});
    assert.equal(res.processing,'files_only');
  } finally {mc.close();}
  assert.deepEqual(multi.start,{size:OVER,mime:'application/pdf',processing:'files_only'});
  assert.equal('processing' in multi.completeBodies[0],false);
  assert.equal(multi.aborts,0);

  // Legacy server (404 on preflight) fails closed without sending bytes.
  const legacy=host();const lc=client(legacy);
  try {
    await assert.rejects(lc.ingest({content:new TextEncoder().encode('hi'),filename:'a.txt',processing:'files_only'}),
      error=>error instanceof MemoryApiError&&error.statusCode===404&&error.code==='processing_levels_unsupported');
    await assert.rejects(lc.ingestFile({filePath:sparse(OVER),processing:'files_only'}),
      error=>error instanceof MemoryApiError&&error.statusCode===404&&error.code==='processing_levels_unsupported');
  } finally {lc.close();}
  assert.deepEqual(legacy.log,[['GET','/ingest/processing-levels'],['GET','/ingest/processing-levels']]);

  // Missing echoed processing on POST /uploads aborts before parts.
  const noEcho=host({processingLevels:levels,start:()=>Response.json({upload_id:'descriptor.mac',part_size:OVER,parts:[{part_number:1,url:`https://${STORAGE}/raw/k?partNumber=1`}]})});
  const nec=client(noEcho);
  try {
    await assert.rejects(nec.ingestFile({filePath:sparse(OVER),processing:'files_only'}),
      error=>error instanceof MemoryApiError&&error.code==='processing_level_unconfirmed');
  } finally {nec.close();}
  assert.equal(noEcho.aborts,1);
  assert.equal(noEcho.stored.size,0);

  // Self-hosted 404 on /uploads falls back to /ingest/with-processing.
  const selfhost=host({processingLevels:levels,start:()=>Response.json({detail:'Not Found'},{status:404})});
  const sc=client(selfhost);
  try {
    const res=await sc.ingestFile({filePath:sparse(OVER),processing:'sources'});
    assert.equal(res.processing,'sources');
  } finally {sc.close();}
  assert.deepEqual(selfhost.log,[['GET','/ingest/processing-levels'],['POST','/uploads'],['POST','/ingest/with-processing']]);

  // Mutating options.processing after invoking ingest() cannot silently drop it.
  const mutable=host({processingLevels:levels});const mutc=client(mutable);
  try {
    const opts={source:sparse(12),filename:'note.txt',processing:'files_only'};
    const promise=mutc.ingest(opts);
    opts.processing=undefined;
    const res=await promise;
    assert.equal(res.processing,'files_only');
  } finally {mutc.close();}
  assert.deepEqual(mutable.log,[['GET','/ingest/processing-levels'],['POST','/ingest/with-processing']]);

  // listDocuments sends include_processing=true and fails closed on legacy unfiltered response.
  const seenParams=[];let sendLevel=true;
  const docClient=new Client({baseUrl:API,apiKey:'rmb_test-key',transport:{request:async({query})=>{
    seenParams.push(Object.fromEntries(query??[]));
    const latest={version_id:'00000000-0000-0000-0000-000000000003',version_no:1,status:'ready',ingested_at:'2026-12-16T00:00:00Z',...(sendLevel?{processing:'files_only'}:{})};
    return Response.json({documents:[{doc_id:'00000000-0000-0000-0000-000000000002',title:'Note',source_kind:'upload',first_seen_at:'2026-12-16T00:00:00Z',latest,serving:true}]});
  }}});
  try {
    const page=await docClient.listDocuments({processing:'files_only'});
    assert.equal(seenParams.at(-1).include_processing,'true');
    assert.equal(seenParams.at(-1).processing,'files_only');
    assert.equal(page.documents[0].latest.processing,'files_only');
    sendLevel=false;
    await assert.rejects(docClient.listDocuments({processing:'files_only'}),
      error=>error instanceof MemoryApiError&&error.code==='processing_level_unconfirmed');
    const unfiltered=await docClient.listDocuments();
    assert.equal(unfiltered.documents[0].latest.processing??null,null);
  } finally {docClient.close();}

  // Invalid processing rejected locally without network.
  const unused=host({processingLevels:levels});const uc=client(unused);
  try {
    await assert.rejects(uc.ingest({content:new Uint8Array(1),filename:'a.txt',processing:'bogus'}),InputValidationError);
    await assert.rejects(uc.listDocuments({processing:'bogus'}),InputValidationError);
  } finally {uc.close();}
  assert.deepEqual(unused.log,[]);
});
