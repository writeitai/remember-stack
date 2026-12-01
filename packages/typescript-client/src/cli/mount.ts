import { spawn, type ChildProcess } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { constants } from 'node:fs';
import { access, realpath, stat } from 'node:fs/promises';
import { delimiter, join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { resolveConnection, resolveProject } from '../connection';
import { InputValidationError } from '../errors';
import { bounded, responseJson, type HttpTransport } from '../http';
import { fetchIssuerMetadata, sameOrigin } from '../issuer';
import { utcTimestamp } from '../timestamps';
import type { Arguments } from './arguments';
import { warnIfExpiring } from './memory';
import { failure, json } from './output';

function invalid(detail: string): never {
  throw new InputValidationError({ detail });
}

async function mountable(): Promise<string> {
  const filenames = process.platform === 'win32' ? ['mountable.exe'] : ['mountable'];
  for (const directory of (process.env.PATH ?? '').split(delimiter).filter(Boolean)) {
    for (const name of filenames) {
      const file = resolve(directory, name);
      try {
        await access(file, constants.X_OK);
        if ((await stat(file)).isFile()) return file;
      } catch {
        // Search the next entry.
      }
    }
  }
  return invalid('mountable was not found on PATH; install it with `npm install --global --ignore-scripts mountable-cli` or `uv tool install mountable`');
}

async function localPath(path: string): Promise<string> {
  // Resolve symlinks for mountable's mounted-event path check.
  try {
    return await realpath(path);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return resolve(path);
    throw error;
  }
}

async function session(a: Arguments, http: HttpTransport): Promise<{ ticket: string; session_id: string }> {
  const { claims, key, project } = resolveConnection({ apiKey: a.get('api_key'), project: a.get('project') });
  if (!claims?.org || !key) return invalid('remember mount needs a remember.dev signed key with an organisation; run `remember login` (self-host: use any read-only S3 FUSE tool)');
  const metadata = await fetchIssuerMetadata({ issuer: claims.iss, http });
  const base = metadata.endpoint({ name: 'remember_account_endpoint' }).replace(/\/+$/, '');
  if (!sameOrigin({ left: claims.iss, right: base }) || /[/\\%]/.test(claims.org) || ['.', '..'].includes(claims.org)) {
    return invalid('remember.dev advertised an invalid mount endpoint');
  }
  const secret = key.getSecretValue();
  const projectId = project && /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(project) ? project.toLowerCase()
    : (await resolveProject({ key: secret, claims, project, http })).project;
  return bounded({ timeoutMs: 30000, work: async signal => {
    const response = await http.request({
      method: 'POST', url: `${base}/v1/orgs/${encodeURIComponent(claims.org!)}/mount-sessions`, signal,
      body: JSON.stringify({ project_id: projectId, idempotency_key: randomUUID() }),
      headers: { Authorization: `Bearer ${secret}`, Accept: 'application/json', 'Content-Type': 'application/json' },
    });
    if (![200, 201].includes(response.status)) {
      await response.body?.cancel();
      const hints: Record<number, string> = {
        401: 'API key refused; run `remember login`',
        403: 'the key needs memory:read on this project',
        404: 'organisation or project not found, or mounts are unavailable',
      };
      return invalid(`remember.dev mount session failed (HTTP ${response.status}): ${hints[response.status] ?? 'could not create a mount session'}`);
    }
    try {
      const value = await responseJson({ response });
      if (!object(value) || typeof value.session_id !== 'string' || !value.session_id ||
        typeof value.ticket !== 'string' || !value.ticket || value.ticket !== value.ticket.trim() || /[\r\n]/.test(value.ticket)) {
        throw new Error('invalid mount session');
      }
      utcTimestamp({ value: value.expires_at, field: 'expires_at' });
      return { session_id: value.session_id, ticket: value.ticket };
    } catch {
      return invalid('remember.dev returned an invalid mount session');
    }
  } });
}

function object(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function childExit(child: ChildProcess): Promise<number> {
  return new Promise((accept, reject) => {
    child.once('error', reject);
    child.once('close', (code, signal) => accept(code ?? (signal === 'SIGINT' ? 130 : 143)));
  });
}

function safeLine(line: string, ticket: string): string {
  const encoded = JSON.stringify(ticket).slice(1, -1);
  try {
    line = JSON.stringify(JSON.parse(line));
  } catch {
    // Non-JSON diagnostics can still contain the literal ticket.
  }
  return line.replaceAll(ticket, '[redacted]').replaceAll(encoded, '[redacted]');
}

async function mount(a: Arguments, http: HttpTransport): Promise<void> {
  warnIfExpiring();
  const executable = await mountable();
  const directory = await localPath(a.get('directory'));
  const { session_id, ticket } = await session(a, http);
  const child = spawn(executable, ['mount', '--ticket-stdin', '--json', directory], { stdio: 'pipe' });
  const forwardInterrupt = () => child.kill('SIGINT');
  process.prependListener('SIGINT', forwardInterrupt);
  const exited = childExit(child);
  // A spawn failure can arrive while the output streams are still being read.
  void exited.catch(() => undefined);
  const diagnostics = createInterface({ input: child.stderr });
  diagnostics.on('line', line => process.stderr.write(safeLine(line, ticket) + '\n'));
  child.stdin.on('error', () => { /* The child's status and stderr report an early exit. */ });
  child.stdin.end(ticket + '\n');
  const output = createInterface({ input: child.stdout });
  let mounted = false;
  try {
    for await (const line of output) {
      if (!line.trim()) continue;
      let event: unknown;
      try {
        event = JSON.parse(line);
        if (!object(event)) throw new Error('expected an object');
      } catch {
        throw failure('mount_failed', 'mountable returned an invalid JSON event.', 'Check the installed mountable version and local mountpoint.');
      }
      if (event.event === 'mounted') {
        if (event.path !== directory) continue;
        mounted = true;
        event.session_id = session_id;
      }
      process.stdout.write(safeLine(JSON.stringify(event), ticket) + '\n');
    }
    const code = await exited;
    if (code) throw failure('mount_failed', `mountable exited with status ${code}.`, 'Check the mount diagnostics and local mountpoint before retrying.', code);
    if (!mounted) throw failure('mount_failed', `mountable exited without a mounted event for ${directory}.`, 'Check the local mountpoint and mount diagnostics before retrying.');
  } finally {
    process.off('SIGINT', forwardInterrupt);
    output.close();
    if (child.exitCode === null && child.signalCode === null) {
      child.kill();
      const timer = setTimeout(() => child.kill('SIGKILL'), 10000);
      try {
        await exited.catch(() => undefined);
      } finally {
        clearTimeout(timer);
      }
    }
    diagnostics.close();
  }
}

async function unmount(a: Arguments, _http: HttpTransport, machine: boolean): Promise<void> {
  const child = spawn(await mountable(), ['unmount', await localPath(a.get('directory'))],
    { stdio: ['ignore', machine ? 'ignore' : 'inherit', 'inherit'] });
  const code = await childExit(child);
  if (code) throw failure('unmount_failed', `mountable exited with status ${code}.`, 'Check that the directory is a mountpoint and rerun unmount.', code);
  if (machine) json({ unmounted: true });
}

export const mountCommands = { mount, unmount };
