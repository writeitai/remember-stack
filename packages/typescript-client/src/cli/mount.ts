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
import { mapError, ToolError } from '../tool-errors';
import type { Arguments } from './arguments';
import { warnIfExpiring } from './memory';
import { CommandFailure, failure, interrupted, json } from './output';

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
  // npm and uv do not carry mountable's Windows beta yet.
  return invalid(windows
    ? 'mountable was not found on PATH; on Windows, set it up as https://github.com/writeitai/mountable#windows-beta describes'
    : 'mountable was not found on PATH; install it with `npm install --global --ignore-scripts mountable-cli` or `uv tool install mountable`');
}

async function localPath(path: string): Promise<string> {
  // Absolute, with symlinks resolved, as mountable reports a mountpoint.
  try {
    return await realpath(path);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return resolve(path);
    throw error;
  }
}

/** An issued session: its ID, the URL that closes it, and the response body. */
interface Session { session_id: string; url: string; secret: string; body: Record<string, unknown> }

const sessionId = /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/;
const invalidSession = 'remember.dev returned an invalid mount session';

const sessionHints: Record<number, string> = {
  401: 'API key refused; run `remember login`',
  403: 'the key needs memory:read on this project',
  404: 'organisation or project not found, or mounts are unavailable',
};

/**
 * Keep the control plane's error code, such as project.offboarding; never echo other response text.
 * Retryability and the next action follow the HTTP status alone, so a 503 stays retryable.
 */
async function sessionError(response: Response): Promise<CommandFailure> {
  let code: unknown;
  try {
    const body = await responseJson({ response });
    const detail = object(body) ? body.detail : undefined;
    code = object(detail) ? detail.code : undefined;
  } catch {
    // A body that is not the error envelope adds nothing.
  }
  const mapped = mapError({ error: new MemoryApiError({
    statusCode: response.status,
    detail: `remember.dev mount session failed: ${sessionHints[response.status] ?? 'could not create a mount session'}`,
  }) });
  return new CommandFailure(typeof code === 'string' && /^[a-z][a-z0-9_.]{0,63}$/.test(code) ? new ToolError({ ...mapped, code }) : mapped);
}

async function session(a: Arguments, http: HttpTransport, life: Lifecycle): Promise<Session> {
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
  if (life.signal) throw interrupted(); // Interrupted before any session exists.
  return bounded({ timeoutMs: 30000, work: async signal => {
    const response = await http.request({
      method: 'POST', url: sessions, signal,
      body: JSON.stringify({ project_id: projectId, idempotency_key: randomUUID() }),
      headers: { Authorization: `Bearer ${secret}`, Accept: 'application/json', 'Content-Type': 'application/json' },
    });
    if (![200, 201].includes(response.status)) throw await sessionError(response);
    let body: unknown;
    try {
      // Plain JSON, so that an invalid field elsewhere cannot hide a valid session ID.
      body = JSON.parse(await response.text());
    } catch {
      // Reported as an invalid session below.
    }
    if (!object(body) || typeof body.session_id !== 'string' || !sessionId.test(body.session_id)) return invalid(invalidSession);
    return { session_id: body.session_id, url: `${sessions}/${body.session_id}`, secret, body };
  } });
}

/** The single-line one-time ticket of a newly created session; an idempotent replay (200) has none. */
function ticketOf(body: Record<string, unknown>): string {
  const { ticket } = body;
  if (typeof ticket !== 'string' || !ticket || ticket !== ticket.trim() || /[\r\n]/.test(ticket)) return invalid(invalidSession);
  try {
    utcTimestamp({ value: body.expires_at, field: 'expires_at' });
  } catch {
    return invalid(invalidSession);
  }
  return ticket;
}

/** End the remote session with its mount; it still expires if this fails. */
async function closeSession({ url, session_id, secret }: Session, http: HttpTransport): Promise<void> {
  try {
    const closed = await bounded({ timeoutMs: 10000, work: async signal => {
      const response = await http.request({
        method: 'DELETE', url, signal,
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

/** mountable needs no remember.dev key: the ticket on stdin is enough. */
function childEnvironment(): NodeJS.ProcessEnv {
  return Object.fromEntries(Object.entries(process.env).filter(([name]) => name.toUpperCase() !== 'REMEMBER_API_KEY'));
}

/** What ends a mount early; run() sets stop() while mountable runs. */
interface Lifecycle { signal?: 'SIGINT' | 'SIGTERM'; outputClosed: boolean; stop: (signal?: NodeJS.Signals) => void }

let stopMountChild: (() => void) | undefined;

/**
 * A closed diagnostics reader loses diagnostics, never the mount or its exit
 * status. The listener stays for the process: EPIPE can arrive after the mount.
 */
function ignoreClosedStderr(): void {}

/** From the session request until its close, record Ctrl-C (and SIGTERM) and let mountable unmount first. */
export function interruptMount(): boolean {
  if (!stopMountChild) return false;
  stopMountChild();
  return true;
}

async function mount(a: Arguments, http: HttpTransport): Promise<void> {
  warnIfExpiring();
  const launcher = await mountable();
  const directory = await localPath(a.get('directory'));
  const life: Lifecycle = { outputClosed: false, stop: () => undefined };
  const received = (signal: 'SIGINT' | 'SIGTERM'): void => {
    life.signal ??= signal;
    // mountable takes this copy of a signal that also reached it, such as a
    // terminal's Ctrl-C, as the same request. On Windows the console delivers
    // Ctrl-C itself, and kill() would end mountable at once.
    life.stop(process.platform === 'win32' ? undefined : signal);
  };
  stopMountChild = () => received('SIGINT');
  // A supervisor's SIGTERM also ends the mount through the session close.
  const terminate = (): void => received('SIGTERM');
  process.on('SIGTERM', terminate);
  // A closed output reader (EPIPE) ends the mount instead of the process.
  const outputError = (): void => {
    life.outputClosed = true;
    life.stop('SIGINT');
  };
  process.stdout.on('error', outputError);
  if (!process.stderr.listeners('error').includes(ignoreClosedStderr)) process.stderr.on('error', ignoreClosedStderr);
  try {
    const started = await session(a, http, life);
    try {
      // Interrupted while requesting: close the session without mounting.
      if (!life.signal) await run(launcher, directory, started, life);
    } finally {
      // The remote session ends with the mount, so a failed mount leaves none open.
      await closeSession(started, http);
    }
  } finally {
    stopMountChild = undefined;
    process.off('SIGTERM', terminate);
    process.stdout.off('error', outputError);
    // A recorded signal decides the exit status, even after another failure.
    if (life.signal === 'SIGINT') throw interrupted();
    if (life.signal === 'SIGTERM') throw failure('terminated', 'Command terminated.', "Check the operation's outcome before rerunning it.", 143);
  }
}

async function run({ executable, prefix }: Launcher, directory: string, started: Session, life: Lifecycle): Promise<void> {
  const ticket = ticketOf(started.body);
  const child = spawn(executable, [...prefix, 'mount', '--ticket-stdin', '--json', directory],
    { stdio: 'pipe', env: childEnvironment() });
  let forcedExit: ReturnType<typeof setTimeout> | undefined;
  life.stop = signal => {
    if (forcedExit) return;
    if (signal) child.kill(signal);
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
  // A descendant that outlived mountable, such as the binary behind a killed
  // npm launcher, can hold the pipes open: read them for two seconds at most.
  let drain: ReturnType<typeof setTimeout> | undefined;
  child.once('exit', () => {
    drain = setTimeout(() => {
      output.close();
      child.stdout.destroy();
      child.stderr.destroy();
    }, 2000);
  });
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
        // mountable reports DIR canonically (links, case, Windows drive
        // roots), so its path is not compared with ours.
        mounted = true;
        event.session_id = started.session_id;
      }
      if (!life.outputClosed) process.stdout.write(safeLine(JSON.stringify(event), ticket) + '\n');
    }
    const code = await exited;
    if (life.signal) return;
    if (life.outputClosed) throw failure('mount_failed', 'The output reader closed, so the mount was stopped.', 'Keep reading the command output until the mount ends.');
    if (code) throw failure('mount_failed', `mountable exited with status ${code}.`, 'Check the mount diagnostics and local mountpoint before retrying.', code);
    if (!mounted) throw failure('mount_failed', `mountable exited without a mounted event for ${directory}.`, 'Check the local mountpoint and mount diagnostics before retrying.');
  } finally {
    output.close();
    try {
      if (child.exitCode === null && child.signalCode === null) {
        life.stop('SIGTERM');
        await exited.catch(() => undefined);
      }
    } finally {
      clearTimeout(forcedExit);
      clearTimeout(drain);
      life.stop = () => undefined;
      diagnostics.close();
      // A descendant may still hold the pipes; nothing more is read from them.
      child.stdout.destroy();
      child.stderr.destroy();
    }
  }
}

async function unmount(a: Arguments, _http: HttpTransport, machine: boolean): Promise<void> {
  const { executable, prefix } = await mountable();
  const child = spawn(executable, [...prefix, 'unmount', await localPath(a.get('directory'))],
    { stdio: ['ignore', machine ? 'ignore' : 'inherit', 'inherit'], env: childEnvironment() });
  const code = await childExit(child);
  if (code) throw failure('unmount_failed', `mountable exited with status ${code}.`, 'Check that the directory is a mountpoint and rerun unmount.', code);
  if (machine) json({ unmounted: true });
}

export const mountCommands = { mount, unmount };
