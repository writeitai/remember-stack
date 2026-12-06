import { randomUUID } from 'node:crypto';
import { constants } from 'node:fs';
import { chmod, lstat, mkdir, open, rename, unlink } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import {
  configDir, credentialsPath, readOwnerOnly, type StoredCredentials,
} from '../credentials';
import { CredentialError } from '../errors';
import type { OutputPendingRevocation, OutputPendingRevocations } from '../generated';
import { parseJson } from '../json';
import { validateModel } from '../validation';

const MAX_JOURNAL_ENTRIES = 20;
export class DurabilityUnconfirmed extends Error {}

function journalPath(): string {
  return join(configDir(), 'pending-revocation.json');
}

function errno(error: unknown): string | undefined {
  return (error as NodeJS.ErrnoException).code;
}

async function ensurePrivateDirectory(path: string): Promise<void> {
  await mkdir(path, { mode: 0o700, recursive: true });
  await chmod(path, 0o700);
}

async function rejectSymlink(path: string): Promise<void> {
  try {
    if ((await lstat(path)).isSymbolicLink()) throw new CredentialError({ detail: 'credential path is a symlink' });
  } catch (error) {
    if (errno(error) !== 'ENOENT') throw error;
  }
}

async function syncDirectory(directory: string): Promise<void> {
  try {
    const handle = await open(directory, constants.O_RDONLY | constants.O_DIRECTORY);
    try {
      await handle.sync();
    } finally {
      await handle.close();
    }
  } catch (error) {
    if (['EINVAL', 'ENOTSUP', 'EOPNOTSUPP'].includes(errno(error) ?? '')) return;
    throw new DurabilityUnconfirmed('The credential directory could not be synced; the file is written but a crash could undo it.');
  }
}

// Match the Python CLI's lock file and kernel lock, including automatic
// release when either CLI exits or crashes.
export async function locked<T>(work: () => Promise<T>): Promise<T> {
  if (process.platform === 'win32') {
    throw new CredentialError({ detail: 'automatic stored credentials are unavailable on Windows; pass explicit settings' });
  }
  let flock: typeof import('fs-ext-extra-prebuilt').flockSync;
  try {
    ({ flockSync: flock } = await import('fs-ext-extra-prebuilt'));
  } catch {
    throw new CredentialError({ detail: 'the credential lock is unavailable on this Node platform; pass explicit settings' });
  }
  const directory = configDir();
  await ensurePrivateDirectory(directory);
  const handle = await open(join(directory, '.lock'), constants.O_WRONLY | constants.O_CREAT | constants.O_NOFOLLOW | constants.O_NONBLOCK, 0o600);
  try {
    const info = await handle.stat();
    if (!info.isFile() || (info.mode & 0o077)) throw new CredentialError({ detail: 'the credential lock must be an owner-only regular file' });
    const deadline = performance.now() + 30_000;
    while (true) {
      try {
        flock(handle.fd, 'exnb');
        break;
      } catch (error) {
        if (!['EAGAIN', 'EWOULDBLOCK'].includes(errno(error) ?? '') || performance.now() >= deadline) {
          throw new CredentialError({ detail: 'the credential lock could not be taken; another remember login or logout may be running' });
        }
        await sleep(100);
      }
    }
    return await work();
  } finally {
    await handle.close();
  }
}

async function writeOwnerOnly(path: string, value: unknown): Promise<void> {
  await rejectSymlink(path);
  const directory = dirname(path);
  const temporary = join(directory, `.${randomUUID()}.tmp`);
  const handle = await open(temporary, 'wx', 0o600);
  try {
    try {
      await handle.writeFile(JSON.stringify(value));
      await handle.sync();
    } finally {
      await handle.close();
    }
    await rename(temporary, path);
  } catch (error) {
    await unlink(temporary).catch(() => undefined);
    throw error;
  }
  await syncDirectory(directory);
}

export async function writeCredentials(credentials: StoredCredentials): Promise<void> {
  await writeOwnerOnly(credentialsPath(), { ...credentials, key: credentials.key?.getSecretValue() ?? null });
}

export async function confirmCredentialsDurable(): Promise<void> {
  const path = credentialsPath();
  try {
    const handle = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    try {
      await handle.sync();
    } finally {
      await handle.close();
    }
  } catch (error) {
    if (errno(error) !== 'ENOENT') throw new DurabilityUnconfirmed('The credential file could not be synced.');
  }
  await syncDirectory(dirname(path));
}

async function remove(path: string): Promise<void> {
  await rejectSymlink(path);
  try {
    await unlink(path);
  } catch (error) {
    if (errno(error) === 'ENOENT') return;
    throw error;
  }
  await syncDirectory(dirname(path));
}

export async function removeCredentials(): Promise<void> {
  await remove(credentialsPath());
}

export function readJournal(): OutputPendingRevocation[] {
  const serialized = readOwnerOnly(journalPath());
  if (serialized === null) return [];
  try {
    return validateModel<OutputPendingRevocations>({
      name: 'PendingRevocations', value: parseJson({ text: serialized }),
    }).entries;
  } catch {
    throw new CredentialError({ detail: 'the pending-revocation file is unreadable; revoke the keys with your issuer before removing it' });
  }
}

export async function journalKey(entry: OutputPendingRevocation): Promise<void> {
  const entries = readJournal();
  if (entries.some(item => item.key === entry.key)) return;
  if (entries.length >= MAX_JOURNAL_ENTRIES) {
    throw new CredentialError({ detail: `${entries.length} keys are already awaiting revocation; revoke them with your issuer before logging in again` });
  }
  await writeOwnerOnly(journalPath(), { version: 2, entries: [...entries, entry] });
}

export async function forgetJournalledKey(key: string): Promise<void> {
  const prior = readJournal();
  const entries = prior.filter(item => item.key !== key);
  if (entries.length === prior.length) return;
  if (entries.length) await writeOwnerOnly(journalPath(), { version: 2, entries });
  else await remove(journalPath());
}
