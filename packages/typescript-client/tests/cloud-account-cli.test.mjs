import assert from 'node:assert/strict';
import {execFile} from 'node:child_process';
import {readFileSync} from 'node:fs';
import {mkdtemp, rm} from 'node:fs/promises';
import {createServer} from 'node:http';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import test from 'node:test';
import {fileURLToPath} from 'node:url';
import {promisify} from 'node:util';

const exec = promisify(execFile);
const cli = fileURLToPath(new URL('../dist/cli.js', import.meta.url));
const {accountCases} = JSON.parse(readFileSync(new URL('./fixtures/python-methods.json', import.meta.url)));

async function runCase(t, scenario, refusal) {
  const calls = [];
  const originalClaims = JSON.parse(Buffer.from(scenario.key.split('.')[1], 'base64url'));
  const server = createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const body = Buffer.concat(chunks).toString();
    calls.push({
      method: request.method,
      path: request.url,
      authorization: request.headers.authorization,
      contentType: request.headers['content-type'] ?? null,
      idempotencyKey: request.headers['idempotency-key'] ?? null,
      body: body ? JSON.parse(body) : null,
    });
    if (request.url === '/.well-known/oauth-authorization-server') {
      response.setHeader('content-type', 'application/json');
      return response.end(JSON.stringify({issuer, remember_account_endpoint: issuer + '/app/api'}));
    }
    response.statusCode = refusal?.status ?? scenario.status;
    if (response.statusCode === 204) return response.end();
    response.setHeader('content-type', 'application/json');
    response.end(JSON.stringify(refusal ? refusal.reply : scenario.reply));
  });
  const dir = await mkdtemp(join(tmpdir(), 'remember-cloud-cli-'));
  t.after(() => rm(dir, {recursive: true, force: true}));
  t.after(() => new Promise(resolve => server.close(resolve)));
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const issuer = `http://127.0.0.1:${server.address().port}`;
  const claims = Buffer.from(JSON.stringify({...originalClaims, iss: issuer})).toString('base64url');
  const key = `rmb_eyJhbGciOiJFUzI1NiJ9.${claims}.fixture`;
  const invoke = () => exec(process.execPath, [cli, ...scenario.argv, '--json'], {
    env: {...process.env, REMEMBER_CONFIG_DIR: dir, REMEMBER_API_KEY: key},
    timeout: 10000,
  });
  if (refusal) {
    await assert.rejects(invoke, error => {
      assert.equal(error.code, 1);
      assert.equal(error.stdout, '');
      const failure = JSON.parse(error.stderr);
      assert.equal(failure.error.code, refusal.reply.detail.code);
      assert.ok(!error.stderr.includes(key));
      return true;
    });
  } else {
    const {stdout, stderr} = await invoke();
    assert.equal(stderr, '');
    assert.deepEqual(JSON.parse(stdout), scenario.status === 204 ? {revoked: true} : scenario.result);
  }
  assert.equal(calls.length, 2);
  assert.equal(calls[0].path, '/.well-known/oauth-authorization-server');
  assert.equal(calls[0].authorization, undefined);
  const target = new URL(scenario.wire.url);
  assert.deepEqual(calls[1], {
    method: scenario.wire.method, path: target.pathname + target.search,
    authorization: `Bearer ${key}`, contentType: scenario.wire.contentType,
    idempotencyKey: scenario.wire.idempotencyKey, body: scenario.wire.body,
  });
}

for (const scenario of accountCases.filter(row => row.argv)) {
  test(`remember ${scenario.argv.join(' ')} (HTTP ${scenario.status})`, t => runCase(t, scenario));
}

test('remember projects continue-quote preserves a conflict on stderr', t => runCase(
  t, accountCases.find(row => row.method === 'continue_processing_quote'),
  {status: 409, reply: {detail: {code: 'quote_changed'}}},
));
