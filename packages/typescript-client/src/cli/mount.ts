import { spawn, type ChildProcess } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { constants } from 'node:fs';
import { access, readFile, realpath, stat } from 'node:fs/promises';
import { delimiter, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { createInterface } from 'node:readline';
import { resolveConnection, resolveProject } from '../connection';
import { InputValidationError, MemoryApiError } from '../errors';
import { bounded, responseJson, type HttpTransport } from '../http';
import { fetchIssuerMetadata, sameOrigin } from '../issuer';
import { utcTimestamp } from '../timestamps';
import type { Arguments } from './arguments';
import { warnIfExpiring } from './memory';
import { failure, interrupted, json } from './output';

function invalid(detail: string): never {
  throw new InputValidationError({ detail });
}

interface Launcher {
  executable: string;
  prefix: string[];
}

async function regularFile(path: string, mode: number): Promise<boolean> {
  try {
    await access(path, mode);
    return (await stat(path)).isFile();
  } catch {
    return false;
  }
}

async function npmBin(directory: string): Promise<string | null> {
  try {
    const root = await realpath(directory);
    const manifest: unknown = JSON.parse(await readFile(join(root, 'package.json'), 'utf8'));
    if (!object(manifest) || manifest.name !== 'mountable-cli' || !object(manifest.bin)
      || typeof manifest.bin.mountable !== 'string') return null;
    const bin = await realpath(resolve(root, manifest.bin.mountable));
    const fromRoot = relative(root, bin);
    if (!fromRoot || fromRoot === '..' || fromRoot.startsWith('..' + sep) || isAbsolute(fromRoot)) return null;
    return await regularFile(bin, constants.R_OK) ? bin : null;
  } catch {
    return null;
  }
}

async function mountable(): Promise<Launcher> {
  const windows = process.platform === 'win32';
  for (const directory of (process.env.PATH ?? '').split(delimiter).filter(Boolean)) {
    const executable = resolve(directory, windows ? 'mountable.exe' : 'mountable');
    if (await regularFile(executable, constants.X_OK)) return { executable, prefix: [] };
    if (windows && await regularFile(join(directory, 'mountable.cmd'), constants.R_OK)) {
      // npm wraps this JavaScript bin with cmd.exe. Launch the bin directly so
      // Windows cannot interpret the mount directory as shell syntax.
      for (const root of [join(directory, 'node_modules/mountable-cli'), resolve(directory, '../mountable-cli')]) {
        const bin = await npmBin(root);
        if (bin) return { executable: process.execPath, prefix: [bin] };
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

interface Session { ticket: string; session_id: string; sessions: string; secret: string }

const sessionHints: Record<number, string> = {
  401: 'API key refused; run `remember login`',
  403: 'the key needs memory:read on this project',
  404: 'organisation or project not found, or mounts are unavailable',
};

/** Keep the control plane's error code, such as project.offboarding; never echo other response text. */
async function sessionError(response: Response): Promise<MemoryApiError> {
  let code: unknown;
  try {
    const body = await responseJson({ response });
    const detail = object(body) ? body.detail : undefined;
    code = object(detail) ? detail.code : undefined;
  } catch {
    // A body that is not the error envelope adds nothing.
  }
  return new MemoryApiError({
    statusCode: response.status,
    detail: `remember.dev mount session failed: ${sessionHints[response.status] ?? 'could not create a mount session'}`,
    code: typeof code === 'string' && /^[a-z][a-z0-9_.]{0,63}$/.test(code) ? code : undefined,
  });
}

async function session(a: Arguments, http: HttpTransport): Promise<Session> {
  const { claims, key, project } = resolveConnection({ apiKey: a.get('api_key'), project: a.get('project') });
  if (!claims?.org || !key) return invalid('remember mount needs a remember.dev signed key with an organisation; run `remember login` (self-host: use any read-only S3 FUSE tool)');
  const metadata = await fetchIssuerMetadata({ issuer: claims.iss, http });
  const base = metadata.endpoint({ name: 'remember_account_endpoint' }).replace(/\/+$/, '');
  if (!sameOrigin({ left: claims.iss, right: base }) || /[/\\%]/.test(claims.org) || ['.', '..'].includes(claims.org)) {
    return invalid('remember.dev advertised an invalid mount endpoint');
  }
  const secret = key.getSecretValue();
  const sessions = `${base}/v1/orgs/${encodeURIComponent(claims.org)}/mount-sessions`;
  const projectId = project && /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(project) ? project.toLowerCase()
    : (await resolveProject({ key: secret, claims, project, http })).project;
  return bounded({ timeoutMs: 30000, work: async signal => {
    const response = await http.request({
      method: 'POST', url: sessions, signal,
      body: JSON.stringify({ project_id: projectId, idempotency_key: randomUUID() }),
      headers: { Authorization: `Bearer ${secret}`, Accept: 'application/json', 'Content-Type': 'application/json' },
    });
    if (![200, 201].includes(response.status)) throw await sessionError(response);
    try {
      const value = await responseJson({ response });
      if (!object(value) || typeof value.session_id !== 'string' || !value.session_id ||
        typeof value.ticket !== 'string' || !value.ticket || value.ticket !== value.ticket.trim() || /[\r\n]/.test(value.ticket)) {
        throw new Error('invalid mount session');
      }
      utcTimestamp({ value: value.expires_at, field: 'expires_at' });
      return { session_id: value.session_id, ticket: value.ticket, sessions, secret };
    } catch {
      return invalid('remember.dev returned an invalid mount session');
    }
  } });
}

/** End the remote session with its mount; it still expires if this fails. */
async function closeSession({ sessions, session_id, secret }: Session, http: HttpTransport): Promise<void> {
  try {
    const closed = await bounded({ timeoutMs: 10000, work: async signal => {
      const response = await http.request({
        method: 'DELETE', url: `${sessions}/${encodeURIComponent(session_id)}`, signal,
        headers: { Authorization: `Bearer ${secret}`, Accept: 'application/json' },
      });
      await response.body?.cancel();
      return response.ok;
    } });
    if (closed) return;
  } catch {
    // Report below; the session still ends at its expiry.
  }
  process.stderr.write(`remember: could not close mount session ${session_id}; run \`remember mount-sessions close ${session_id}\`\n`);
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

let stopMountChild: (() => void) | undefined;

/** Give an active mount time to unmount and drain its output after Ctrl-C. */
export function interruptMount(): boolean {
  if (!stopMountChild) return false;
  stopMountChild();
  return true;
}

async function mount(a: Arguments, http: HttpTransport): Promise<void> {
  warnIfExpiring();
  const { executable, prefix } = await mountable();
  const directory = await localPath(a.get('directory'));
  const started = await session(a, http);
  const { session_id, ticket } = started;
  const child = spawn(executable, [...prefix, 'mount', '--ticket-stdin', '--json', directory], { stdio: 'pipe' });
  let forcedExit: ReturnType<typeof setTimeout> | undefined;
  stopMountChild = () => {
    if (forcedExit) return;
    child.kill('SIGINT');
    forcedExit = setTimeout(() => child.kill('SIGKILL'), 10000);
  };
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
    if (forcedExit) throw interrupted();
    if (code) throw failure('mount_failed', `mountable exited with status ${code}.`, 'Check the mount diagnostics and local mountpoint before retrying.', code);
    if (!mounted) throw failure('mount_failed', `mountable exited without a mounted event for ${directory}.`, 'Check the local mountpoint and mount diagnostics before retrying.');
  } finally {
    output.close();
    try {
      if (child.exitCode === null && child.signalCode === null) {
        if (!forcedExit) {
          child.kill();
          forcedExit = setTimeout(() => child.kill('SIGKILL'), 10000);
        }
        await exited.catch(() => undefined);
      }
    } finally {
      clearTimeout(forcedExit);
      stopMountChild = undefined;
      diagnostics.close();
      // The remote session ends with the mount, so a failed mount leaves none open.
      await closeSession(started, http);
    }
  }
}

async function unmount(a: Arguments, _http: HttpTransport, machine: boolean): Promise<void> {
  const { executable, prefix } = await mountable();
  const child = spawn(executable, [...prefix, 'unmount', await localPath(a.get('directory'))],
    { stdio: ['ignore', machine ? 'ignore' : 'inherit', 'inherit'] });
  const code = await childExit(child);
  if (code) throw failure('unmount_failed', `mountable exited with status ${code}.`, 'Check that the directory is a mountpoint and rerun unmount.', code);
  if (machine) json({ unmounted: true });
}

export const mountCommands = { mount, unmount };
