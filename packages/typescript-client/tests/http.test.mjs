/** Actual loopback HTTP exercises SDK routing, bearer isolation and write non-replay. */
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {readFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {Client,MemoryClient,MemoryApiError,RequestTimeoutError,AbortError,TimeoutError,PipelineDeadLettered,InputValidationError,RateLimited,LayerUnavailable,NumericPrecisionError,clearHostCache,clearMetadataCache,mapError} from '../dist/index.js';
const fixtures=JSON.parse(readFileSync(new URL('./fixtures/python-methods.json',import.meta.url))).responses;
const outageFixture = JSON.parse(readFileSync(new URL('./fixtures/object-store-outage.json', import.meta.url)));
const id='10000000-0000-0000-0000-000000000001';
process.env.REMEMBER_CONFIG_DIR=join(tmpdir(),`remember-http-fixture-${process.pid}`);
for(const name of ['REMEMBER_API_URL','REMEMBER_API_KEY','REMEMBER_PROJECT','REMEMBER_ISSUER'])delete process.env[name];

/** Start an isolated server and force-close held sockets during fixture cleanup. */
async function server({handler}) {
  const requests=[];
  const http=createServer(async(request,response)=>{
    const buffers=[];for await(const chunk of request)buffers.push(chunk);
    const recorded={method:request.method,url:request.url,headers:request.headers,body:Buffer.concat(buffers)};requests.push(recorded);
    try {await handler({request,response,recorded});}catch(error){response.destroy(error);}
  });
  await new Promise(resolve=>http.listen(0,'127.0.0.1',resolve));
  return {url:`http://127.0.0.1:${http.address().port}`,requests,
    /** Close without waiting for a deliberately hanging test response. */
    close:async()=>{http.closeAllConnections();await new Promise(resolve=>http.close(resolve));}};
}
/** Send JSON from a real HTTP server. */
function json({response,value,status=200,headers={}}) {response.writeHead(status,{'content-type':'application/json',...headers});response.end(JSON.stringify(value));}
/** Produce routing claims only; no production key or authentic signature. */
function signedKey({issuer}) {return 'eyJhbGciOiJFUzI1NiJ9.'+Buffer.from(JSON.stringify({iss:issuer,projects:['p1','p2']})).toString('base64url')+'.fixture';}
/** Start two engines and one issuer that moves only after the first engine request. */
async function moving({firstOutcome='421',successfulValue=fixtures.ingest,firstBody={message:'moved'}}) {
  clearMetadataCache();clearHostCache();let moved=false;
  const next=await server({handler:({response})=>json({response,value:successfulValue})});
  const first=await server({handler:({response,request})=>{
    moved=true;
    if(firstOutcome==='network')request.socket.destroy();
    else if(firstOutcome==='timeout')return;
    else if(firstOutcome==='engine-404')json({response,value:{detail:'not found'},status:404});
    else if (typeof firstBody === 'string') {
      response.writeHead(Number(firstOutcome), {'content-type': 'application/json'});
      response.end(firstBody);
    }
    else json({response,value:firstBody,status:Number(firstOutcome)});
  }});
  let issuer;
  issuer=await server({handler:({recorded,response})=>{
    if(recorded.url.startsWith('/.well-known/'))json({response,value:{issuer:issuer.url,remember_project_endpoint:issuer.url+'/project'}});
    else json({response,value:{project:'p1',name:'fixture',api_url:moved?next.url:first.url}});
  }});
  return {first,next,issuer,key:signedKey({issuer:issuer.url}),
    /** Close all task-owned servers. */
    close:async()=>{await Promise.all([first.close(),next.close(),issuer.close()]);}};
}

for(const firstOutcome of ['421','404','network'])for(const kind of ['ingest','archive','unarchive','connector','pause','assured','references','periods','clear-time'])test(`${kind} is never replayed after ${firstOutcome}; next call uses fresh mapping`,async()=>{
  const setup=await moving({firstOutcome});const client=new Client({apiKey:setup.key});
  const actions={references:()=>client.setReferences({docId:id,versionId:id,references:[]}),periods:()=>client.setEffectivePeriods({docId:id,versionId:id,periods:[]}),'clear-time':()=>client.clearEffectiveTime({docId:id}),ingest:()=>client.ingest({content:new Uint8Array([1]),filename:'note.md'}),archive:()=>client.archiveDocument({docId:id}),unarchive:()=>client.unarchiveDocument({docId:id}),connector:()=>client.addConnector({connector:{kind:'custom',name:'fixture'}}),pause:()=>client.pauseConnector({connectorId:id}),assured:()=>client.runOperation({name:'facts_context',arguments:{query:'fixture'}})};
  try {
    await assert.rejects(actions[kind](),MemoryApiError);
    assert.equal(setup.first.requests.length,1);assert.equal(setup.next.requests.length,0);
    assert.equal(setup.issuer.requests.filter(r=>r.url.startsWith('/project')).length,2);
    await client.ingest({content:new Uint8Array([1]),filename:'second.md'});
    assert.equal(setup.next.requests.length,1);
    assert.equal(setup.next.requests[0].headers.authorization,`Bearer ${setup.key}`);
    assert.equal(new URL(setup.issuer.requests.at(-1).url,setup.issuer.url).searchParams.get('project'),'p1');
  }finally{client.close();await setup.close();}
});

for(const firstOutcome of ['421','404','network'])test(`read-only POST replays once after ${firstOutcome} only at changed mapping`,async()=>{
  const setup=await moving({firstOutcome,successfulValue:fixtures.query});const client=new Client({apiKey:setup.key});
  try {
    assert.deepEqual(await client.querySql({sql:'SELECT 1'}),fixtures.query);
    assert.equal(setup.first.requests.length,1);assert.equal(setup.next.requests.length,1);
    assert.equal(setup.next.requests[0].method,'POST');assert.equal(JSON.parse(setup.next.requests[0].body).sql,'SELECT 1');
  }finally{client.close();await setup.close();}
});

test('engine-shaped 404 and timeout never refresh or replay',async()=>{
  for(const firstOutcome of ['engine-404','timeout']) {
    const setup=await moving({firstOutcome});const client=new Client({apiKey:setup.key,timeoutMs:500});
    try {
      await assert.rejects(client.listOperations(),firstOutcome==='timeout'?RequestTimeoutError:MemoryApiError);
      assert.equal(setup.first.requests.length,1);assert.equal(setup.next.requests.length,0);
      assert.equal(setup.issuer.requests.filter(r=>r.url.startsWith('/project')).length,1);
    }finally{client.close();await setup.close();}
  }
});

test('a reserved error on 421 prevents signed read rediscovery', async () => {
  for (const firstBody of [outageFixture.response, outageFixture.nonfinite_readiness.body]) {
    const setup = await moving({firstOutcome: '421', successfulValue: [], firstBody});
    const client = new Client({apiKey: setup.key});
    try {
      await assert.rejects(client.listOperations(), error => {
        assert.equal(error.constructor, MemoryApiError);
        assert.equal(error.statusCode, 421);
        assert.equal(error.detail, outageFixture.nonfinite_readiness.expected_detail);
        assert.equal(error.code, undefined);
        assert.equal(error.retryable, undefined);
        return true;
      });
      assert.equal(setup.first.requests.length, 1);
      assert.equal(setup.next.requests.length, 0);
      assert.equal(setup.issuer.requests.filter(r => r.url.startsWith('/project')).length, 1);
    } finally {
      client.close();
      await setup.close();
    }
  }
});

test('engine redirects are refused and do not send a bearer to their target',async()=>{
  const trap=await server({handler:({response})=>json({response,value:[]})});
  const engine=await server({handler:({response})=>{response.writeHead(307,{location:trap.url+'/operations'});response.end();}});
  const client=new Client({apiKey:'shared-fixture',baseUrl:engine.url});
  try{await assert.rejects(client.listOperations(),error=>error.statusCode===307);assert.equal(trap.requests.length,0);}
  finally{client.close();await Promise.all([trap.close(),engine.close()]);}
});

test('numeric precision, malformed lists and admission errors retain public types',async()=>{
  let responseKind='precision';const engine=await server({handler:({response})=>{
    if(responseKind==='precision'){response.writeHead(200,{'content-type':'application/json'});response.end('{"unsafe":9007199254740993}');}
    else if(responseKind==='list')json({response,value:[{kind:'view',name:'fixture',score:1,purpose:'fixture',tags:[]},{kind:'view'}]});
    else json({response,status:429,headers:{'retry-after':'7'},value:{detail:{code:'concurrency_limited',message:'limited'}}});
  }});
  const client=new Client({apiKey:'fixture',baseUrl:engine.url});
  try {
    await assert.rejects(client.describeQuerySpace(),NumericPrecisionError);
    responseKind='list';await assert.rejects(client.searchQuerySpace({query:'fixture'}),MemoryApiError);
    responseKind='admission';await assert.rejects(client.listOperations(),error=>error instanceof RateLimited&&error.retryAfter===7&&error.code==='concurrency_limited');
    assert.equal(engine.requests.length,3);
  }finally{client.close();await engine.close();}
});

test('processing layers travel as repeated query parameters and layer_unavailable maps to LayerUnavailable',async()=>{
  const engine=await server({handler:({recorded,response})=>{
    if(recorded.url==='/processing-layers')json({response,value:{claims:'backfilling',facts:'disabled'}});
    else json({response,status:409,value:{detail:{code:'layer_unavailable',layer:'facts',status:'disabled',message:'facts layer is disabled'}}});
  }});
  const client=new Client({apiKey:'fixture',baseUrl:engine.url});
  try {
    assert.deepEqual(await client.processingLayers(),{claims:'backfilling',facts:'disabled'});
    await assert.rejects(client.combinedContext({query:'fixture',layers:['sources','facts']}),error=>{
      assert(error instanceof LayerUnavailable&&error instanceof MemoryApiError);
      assert.equal(error.statusCode,409);assert.equal(error.code,'layer_unavailable');assert.equal(error.layer,'facts');assert.equal(error.detail,'facts layer is disabled');
      return true;
    });
    assert.equal(engine.requests[1].url,'/operations/combined_context?layers=sources&layers=facts');
  }finally{client.close();await engine.close();}
});

test('a layers selection the read cannot honour keeps its invalid_parameter code',async()=>{
  const engine=await server({handler:({response})=>json({response,status:422,value:{detail:{code:'invalid_parameter',message:'this request needs the facts layer, which the layers selection excludes'}}})});
  const client=new Client({apiKey:'fixture',baseUrl:engine.url});
  try {
    await assert.rejects(client.runOperation({name:'facts_context',arguments:{query:'fixture'},layers:['sources']}),error=>{
      assert(error instanceof MemoryApiError&&!(error instanceof LayerUnavailable));
      assert.equal(error.statusCode,422);assert.equal(error.code,'invalid_parameter');
      assert.equal(error.detail,'this request needs the facts layer, which the layers selection excludes');
      return true;
    });
  }finally{client.close();await engine.close();}
});

test('an empty layers selection is refused before any request',async()=>{
  const engine=await server({handler:({response})=>json({response,status:500,value:{}})});
  const client=new Client({apiKey:'fixture',baseUrl:engine.url});
  try {
    for(const call of [
      ()=>client.runOperation({name:'combined_context',arguments:{query:'fixture'},layers:[]}),
      ()=>client.combinedContext({query:'fixture',layers:[]}),
      ()=>client.querySql({sql:'SELECT 1',layers:[]}),
      ()=>client.explainSql({sql:'SELECT 1',layers:[]}),
      ()=>client.runSavedQuery({namespace:'ops',name:'recent',layers:[]}),
    ])await assert.rejects(call(),error=>error instanceof InputValidationError&&/at least one of sources, claims, facts/.test(error.message));
    assert.equal(engine.requests.length,0);
  }finally{client.close();await engine.close();}
});

test('account paths and redirects stay within the issuer origin',async()=>{
  clearMetadataCache();const trap=await server({handler:({response})=>json({response,value:{}})});let issuer;
  issuer=await server({handler:({recorded,response})=>{
    if(recorded.url.startsWith('/.well-known'))json({response,value:{issuer:issuer.url,remember_account_endpoint:issuer.url+'/account'}});
    else if(recorded.url==='/account/v1/keys/self'){response.writeHead(307,{location:'/account/final'});response.end();}
    else if(recorded.url==='/account/final')json({response,value:{key_id:'fixture'}});
    else {response.writeHead(307,{location:trap.url+'/stolen'});response.end();}
  }});
  const client=Client.fromEnv({apiKey:signedKey({issuer:issuer.url})});const account=client.account;
  try {
    assert.deepEqual(await account.whoami(),{key_id:'fixture'});
    for(const path of ['https://example.com','//other','../other','/one/%2e%2e/other','/one/%252e%252e/other','/one/%5cother','/one/../../other'])await assert.rejects(account.get({path}),InputValidationError);
    await assert.rejects(account.get({path:'/redirect'}));assert.equal(trap.requests.length,0);
    for(const request of issuer.requests.filter(r=>!r.url.startsWith('/.well-known')))assert(request.headers.authorization.startsWith('Bearer '));
    client.close();await assert.rejects(account.whoami(),AbortError);
  }finally{client.close();await Promise.all([issuer.close(),trap.close()]);}
});

test('close cancels ignored-signal adapters; per-client state stays independent',async()=>{
  let called;const started=new Promise(resolve=>{called=resolve;});
  const one=new MemoryClient({client:{request:async()=>{called();return new Promise(()=>{});}}});
  const two=new MemoryClient({client:{request:async()=>Response.json([])}});
  const pending=one.listOperations();await started;one.close();await assert.rejects(pending,AbortError);
  assert.deepEqual(await two.listOperations(),[]);await assert.rejects(one.listOperations(),AbortError);two[Symbol.dispose]();
  assert.throws(()=>new MemoryClient({client:{request:async()=>Response.json([])},baseUrl:'http://localhost'}),InputValidationError);
});

test('closed and pre-aborted file ingest refuses before opening a nonexistent file',async()=>{
  let calls=0;
  const client=new Client({client:{request:async()=>{calls++;return Response.json(fixtures.ingest);}}});
  const filePath=join(tmpdir(),`remember-nonexistent-${process.pid}`,'missing.md');
  const controller=new AbortController();const cause=new Error('caller cancelled');controller.abort(cause);
  try {
    await assert.rejects(client.ingestFile({filePath,signal:controller.signal}),error=>error instanceof AbortError&&error.cause===cause);
    client.close();await assert.rejects(client.ingestFile({filePath}),AbortError);
    assert.equal(calls,0);
  }finally{client.close();}
});

/** Construct one readiness fixture with a chosen pipeline stage status. */
function report({status,ready=false}) {return {...fixtures.readiness,ready,versions:[{version_id:id,ready,stages:[{stage:'claims',status,component_version:'fixture',finished_at:null,defer_reason:null}]}]};}
test('readiness checks immediately, continues failed, and stops on dead letters',async()=>{
  let reports=[report({status:'failed'}),report({status:'succeeded',ready:true})];
  const client=new MemoryClient({client:{request:async()=>Response.json(reports.shift())}});
  try {
    const result=await client.waitForReadiness({versionIds:[id],pollIntervalMs:1,timeoutMs:1000});assert(result.ready);
    reports=[report({status:'dead_letter'})];await assert.rejects(client.waitForReadiness({versionIds:[id]}),error=>error instanceof PipelineDeadLettered&&error.deadLettered[0][1]==='claims'&&error.report.versions.length===1);
  }finally{client.close();}
});

test('readiness deadline retains the last report while cancelling a poll',async()=>{
  const last=report({status:'running'});let calls=0;
  const client=new MemoryClient({client:{request:async()=>{calls++;return calls===1?Response.json(last):new Promise(()=>{});}}});
  try{await assert.rejects(client.waitForReadiness({versionIds:[id],pollIntervalMs:1,timeoutMs:20}),error=>error instanceof TimeoutError&&error.report.versions[0].stages[0].status==='running');}
  finally{client.close();}
});

test('account discovery outages retain IssuerError',async()=>{
  clearMetadataCache();
  const issuer=await server({handler:({response})=>json({response,value:{detail:'synthetic unavailable'},status:503})});
  const {IssuerError}=await import('../dist/index.js');
  const client=new Client({apiKey:signedKey({issuer:issuer.url})});
  try{await assert.rejects(client.account.whoami(),IssuerError);}finally{client.close();await issuer.close();}
});

test('a delayed read retries at the new host when another request already repinned',async()=>{
  clearMetadataCache();clearHostCache();let moved=false,release,arrived;
  const held=new Promise(resolve=>{release=resolve;});const started=new Promise(resolve=>{arrived=resolve;});
  const next=await server({handler:({response})=>json({response,value:[]})});
  const first=await server({handler:async({recorded,response})=>{
    if(recorded.method==='GET'){arrived();await held;}
    else moved=true;
    json({response,value:{message:'moved'},status:421});
  }});
  let issuer;issuer=await server({handler:({recorded,response})=>json({response,value:recorded.url.startsWith('/.well-known')?{issuer:issuer.url,remember_project_endpoint:issuer.url+'/project'}:{project:'p1',name:'fixture',api_url:moved?next.url:first.url}})});
  const client=new Client({apiKey:signedKey({issuer:issuer.url})});
  try{
    const read=client.listOperations();await started;
    await assert.rejects(client.ingest({content:Buffer.from('fixture'),filename:'note.md'}),error=>error.statusCode===421);
    release();assert.deepEqual(await read,[]);
    assert.equal(first.requests.length,2);assert.equal(next.requests.length,1);assert.equal(next.requests[0].method,'GET');
  }finally{release();client.close();await Promise.all([issuer.close(),first.close(),next.close()]);}
});

test('finite positive request/readiness deadlines refuse before sending',async()=>{
  let calls=0;const adapter={request:async()=>{calls++;return Response.json(fixtures.readiness);}};
  for(const invalid of [0,-1,NaN,Infinity,2147483648]){
    assert.throws(()=>new Client({client:adapter,timeoutMs:invalid}),InputValidationError);
    const client=new Client({client:adapter});
    try{
      await assert.rejects(client.waitForReadiness({versionIds:[id],timeoutMs:invalid}),InputValidationError);
      await assert.rejects(client.waitForReadiness({versionIds:[id],pollIntervalMs:invalid}),InputValidationError);
    }finally{client.close();}
  }
  assert.equal(calls,0);
});


test('maximum Node timer is accepted for request and readiness deadlines',async()=>{
  let calls=0;const client=new Client({timeoutMs:2147483647,client:{request:async()=>{calls++;return Response.json(fixtures.readiness);}}});
  try{assert((await client.waitForReadiness({versionIds:[id],timeoutMs:2147483647,pollIntervalMs:2147483647})).ready);assert.equal(calls,1);}
  finally{client.close();}
});

test('borrowed account transport failures preserve API status zero and original cause',async()=>{
  clearMetadataCache();const issuer='https://account-network-fixture.invalid';const cause=new Error('synthetic refusal');
  const client=new Client({apiKey:signedKey({issuer}),baseUrl:'https://engine-fixture.invalid',transport:{request:async request=>{
    if(request.url.includes('/.well-known'))return Response.json({issuer,remember_account_endpoint:issuer+'/account'});
    throw cause;
  }}});
  try{await assert.rejects(client.account.whoami(),error=>error instanceof MemoryApiError&&error.statusCode===0&&error.cause===cause);}finally{client.close();}
});

test('typed request timestamps require offsets before HTTP',async()=>{
  let calls=0;const client=new Client({client:{request:async()=>{calls++;return Response.json(fixtures.envelope);}}});
  try{
    const validAt='2026-10-02T12:00:00';
    await assert.rejects(client.lookupRelations({validAt}),/validAt must be timezone-aware/);
    await assert.rejects(client.graphNeighborhood({entityId:id,validAt}),InputValidationError);
    await assert.rejects(client.graphPath({fromEntityId:id,toEntityId:id,validAt}),InputValidationError);
    await assert.rejects(client.ingest({content:Buffer.from('note'),filename:'note.md',sourceKind:'git',sourceRef:'note.md',sourceModifiedAt:validAt}),/sourceModifiedAt must be timezone-aware/);
    await assert.rejects(client.searchDocuments({filters:{modified_from:validAt}}),/modified_from must be timezone-aware/);
    await assert.rejects(client.searchDocuments({time:{mode:'at',at:validAt}}),/at must be timezone-aware/);
    assert.equal(calls,0);
  }finally{client.close();}
});

test('lookup clocks preserve source precision while converting to UTC',async()=>{
  const instants=[];
  const client=new Client({client:{request:async request=>{
    instants.push(new Map(request.query).get('valid_at'));
    return Response.json(fixtures.envelope);
  }}});
  try{
    await client.lookupRelations({validAt:'2026-01-01T00:00:00.123456+0530'});
    await client.lookupRelations({validAt:'2025-12-31T19:00:00-05'});
    await client.lookupRelations({validAt:new Date('2026-01-01T00:00:00.123Z')});
    assert.deepEqual(instants,[
      '2025-12-31T18:30:00.123456+00:00',
      '2026-01-01T00:00:00+00:00',
      '2026-01-01T00:00:00.123000+00:00',
    ]);
  }finally{client.close();}
});

test('citation path edges keep each reference binding and source label',async()=>{
  const [a,b,c]=['20000000-0000-0000-0000-00000000000a','20000000-0000-0000-0000-00000000000b','20000000-0000-0000-0000-00000000000c'];
  /** One citation edge as the engine hydrates it. */
  const edge=({relation,subject,object,bindings,labels})=>({relation_id:relation,subject_id:subject,object_id:object,predicate:'cites',fact:null,evidence_count:0,valid_from:null,valid_until:null,ingested_at:null,invalidated_at:null,bindings,source_labels:labels});
  const edges=[edge({relation:'30000000-0000-0000-0000-000000000001',subject:a,object:b,bindings:['pinned'],labels:[]}),edge({relation:'30000000-0000-0000-0000-000000000002',subject:b,object:c,bindings:['floating'],labels:['wording-unresolved']})];
  const nodes=[a,b,c].map((doc,hops)=>({entity_id:doc,name:doc,hops}));
  let answer={...fixtures.envelope,grain:'fact',nodes,paths:[{length:2,nodes,edges}],edges};
  const client=new Client({client:{request:async()=>Response.json(answer)}});
  try{
    const envelope=await client.graphCitationPath({fromDocId:a,toDocId:c});
    assert.deepEqual(envelope.paths[0].edges.map(item=>[item.bindings,item.source_labels]),[[['pinned'],[]],[['floating'],['wording-unresolved']]]);
    // A merged edge keeps every value; an older payload without the fields reads as empty.
    const merged={...edges[0],bindings:['floating','pinned'],source_labels:['cz:static','wording-unresolved']};
    const {bindings:_b,source_labels:_l,...legacy}=edges[1];
    answer={...answer,paths:[{length:2,nodes,edges:[merged,legacy]}],edges:[merged,legacy]};
    const mixed=await client.graphCitationPath({fromDocId:a,toDocId:c});
    for(const list of [mixed.edges,mixed.paths[0].edges])assert.deepEqual(list.map(item=>[item.bindings,item.source_labels]),[[['floating','pinned'],['cz:static','wording-unresolved']],[[],[]]]);
    answer={...answer,edges:[{...edges[0],bindings:['dynamic']}]};
    await assert.rejects(client.graphCitationPath({fromDocId:a,toDocId:c}),MemoryApiError);
  }finally{client.close();}
});

test('unsafe integer query parameters refuse before HTTP',async()=>{
  let calls=0;const client=new Client({client:{request:async()=>{calls++;return Response.json(fixtures.envelope);}}});
  try{await assert.rejects(client.lookupRelations({limit:2**53}),error=>error instanceof InputValidationError&&error.code==='numeric.precision');assert.equal(calls,0);}finally{client.close();}
});

for(const kind of ['references','periods','clear-time'])test(`${kind} connection refusal sends once and leaves the refreshed target for a later call`,async()=>{
  clearHostCache();clearMetadataCache();let resolutions=0;
  const closed=await server({handler:({response})=>json({response,value:{}})});
  const value=kind==='references'?fixtures.references_set:kind==='periods'?fixtures.effective_periods:fixtures.effective_cleared;
  const next=await server({handler:({response})=>json({response,value})});let issuer;
  issuer=await server({handler:({recorded,response})=>json({response,value:recorded.url.startsWith('/.well-known')?{issuer:issuer.url,remember_project_endpoint:issuer.url+'/project'}:{project:'p1',name:'fixture',api_url:++resolutions===1?closed.url:next.url}})});
  await closed.close();
  const {Agent}=await import('node:http');const attempts=[];
  /** Observe the default Node adapter without replacing its request behavior. */
  class RecordingAgent extends Agent {
    /** Count actual native requests by destination, excluding issuer discovery. */
    addRequest(request,options){attempts.push({method:request.method,port:String(options.port)});super.addRequest(request,options);}
  }
  const agent=new RecordingAgent({keepAlive:true});const client=new Client({apiKey:signedKey({issuer:issuer.url}),agents:{http:agent}});
  const action=kind==='references'?()=>client.setReferences({docId:id,versionId:id,references:[]}):kind==='periods'?()=>client.setEffectivePeriods({docId:id,versionId:id,periods:[]}):()=>client.clearEffectiveTime({docId:id});
  try{
    await assert.rejects(action(),error=>error instanceof MemoryApiError&&error.statusCode===0);
    assert.equal(attempts.filter(entry=>entry.port===new URL(closed.url).port).length,1);assert.equal(next.requests.length,0);assert.equal(resolutions,2);
    await action();assert.equal(next.requests.length,1);
  }finally{client.close();agent.destroy();await Promise.all([next.close(),issuer.close()]);}
});

test('reserved object-store errors are validated before route fallbacks', async () => {
  const outage = {code: 'object_store_unavailable', message: 'object store temporarily unavailable', retryable: true};
  let status = 503;
  let value = {detail: outage};
  const engine = await server({handler: ({response}) => json({response, status, value})});
  const client = new Client({apiKey: 'fixture', baseUrl: engine.url});
  try {
    for (const [statusCode, body, valid] of [
      [503, {detail: outage}, true],
      ...[200, 400, 429, 500].map(code => [code, {detail: outage}, false]),
      [503, {detail: {...outage, retryable: false}}, true],
      [503, {detail: {...outage, retryable: 'true'}}, false],
      [503, {detail: {...outage, retryable: 2 ** 53}}, false],
      [503, {detail: {...outage, retryable: undefined}}, false],
      [503, {detail: {...outage, message: ''}}, false],
      [503, {detail: {...outage, message: undefined}}, false],
      [503, {detail: {...outage, request_id: 'opaque-request'}}, true],
      [503, {detail: {...outage, request_id: ''}}, true],
      [503, {detail: {...outage, request_id: null}}, false],
      [503, {detail: {...outage, request_id: 42}}, false],
      [503, {detail: {...outage, unexpected: true}}, false],
      [503, {detail: outage, unexpected: true}, false],
      [429, outage, false],
    ]) {
      status = statusCode;
      value = body;
      for (const call of [
        () => client.ingest({content: new TextEncoder().encode('hello'), filename: 'note.md'}),
        () => client.querySql({sql: 'SELECT 1'}),
        () => client.pipelineReadiness({versionIds: [id], require: {pipeline: true, p1: false, live_graph: false, p3: false}}),
      ]) {
        const before = engine.requests.length;
        await assert.rejects(call(), error => {
          assert.equal(error.constructor, MemoryApiError);
          assert.equal(error.statusCode, statusCode);
          assert.equal(error.code, valid ? outage.code : undefined);
          assert.equal(error.retryable, valid ? body.detail.retryable : undefined);
          assert.equal(error.requestId, valid ? body.detail.request_id : undefined);
          assert.equal(error.response?.status, statusCode);
          assert.equal(error.detail, valid ? outage.message : 'deployment API returned a malformed structured error');
          return true;
        });
        assert.equal(engine.requests.length - before, 1);
      }
    }
  } finally {
    client.close();
    await engine.close();
  }
});

test('reserved outage errors withhold keys recoverable by decoding (shared fixture)', async () => {
  const fixture = outageFixture;
  for (const canary of fixture.decoded_canaries) {
    const detail = {...fixture.response.detail, request_id: canary.request_id};
    const engine = await server({handler: ({response}) => json({response, status: fixture.status_code, value: {detail}})});
    const client = new Client({apiKey: fixture.api_key, baseUrl: engine.url});
    try {
      await assert.rejects(client.ingest({content: new Uint8Array([1]), filename: 'note.md'}), error => {
        assert.equal(error.requestId, canary.safe_request_id);
        assert.equal(mapError({error}).asDict().error.request_id, canary.safe_request_id);
        return true;
      });
    } finally {
      client.close();
      await engine.close();
    }
  }
});

test('reserved outage errors redact echoed credentials from diagnostics', async () => {
  const fixture = outageFixture;
  const engine = await server({handler: ({response}) => json({response, status: fixture.status_code, value: fixture.response})});
  const client = new Client({apiKey: fixture.api_key, baseUrl: engine.url});
  try {
    await assert.rejects(client.ingest({content: new Uint8Array([1]), filename: 'note.md'}), error => {
      assert.equal(error.constructor, MemoryApiError);
      assert.equal(error.code, fixture.response.detail.code);
      assert.equal(error.detail, fixture.safe_message);
      assert.equal(error.requestId, fixture.safe_request_id);
      const toolError = mapError({error}).asDict().error;
      assert.equal(toolError.detail, fixture.safe_message);
      assert.equal(toolError.request_id, fixture.safe_request_id);
      return true;
    });
    assert.equal(engine.requests.length, 1);
    assert.equal(engine.requests[0].headers.authorization, `Bearer ${fixture.api_key}`);
  } finally {
    client.close();
    await engine.close();
  }
});
