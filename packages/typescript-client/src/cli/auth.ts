import { setTimeout as sleep } from 'node:timers/promises';
import { AccountApi } from '../client';
import { environmentIssuer, resolveConnection, resolveProject } from '../connection';
import { loadCredentials, SecretString, type StoredCredentials } from '../credentials';
import { CredentialError, InputValidationError, IssuerError, MemoryApiError, RequestTimeoutError } from '../errors';
import type { OutputDeviceAuthorization, OutputPendingRevocation, OutputTokenResponse } from '../generated';
import { bounded, nodeHttp, redactDiagnostic, responseJson, type HttpTransport } from '../http';
import { fetchIssuerMetadata, normalizeIssuer, requireSecureUrl, sendSameOrigin, signedKeyClaims, type IssuerMetadata } from '../issuer';
import { validateModel } from '../validation';
import type { Arguments } from './arguments';
import {
  confirmCredentialsDurable, DurabilityUnconfirmed, forgetJournalledKey, journalKey, locked,
  readJournal, removeCredentials, writeCredentials,
} from './credential-files';
import { failure, json, warn } from './output';

const DEFAULT_ISSUER = 'https://remember.dev';
const CLIENT_ID = 'remember-cli';
const DEVICE_GRANT_TYPE = 'urn:ietf:params:oauth:grant-type:device_code';

function grantFailure(detail: string) {
  return failure('device_grant_failed', detail, 'Run `remember login` again and approve the request in the browser.');
}

function transientNetworkError(error: unknown): boolean {
  return error instanceof MemoryApiError && !(error instanceof IssuerError)
    && error.statusCode === 0 && error.retryable === true;
}

function expiry(value: string | null): string | null {
  return value?.replace(/\.000Z$/, '+00:00').replace(/(\.\d{3})Z$/, '$1000+00:00') ?? null;
}

function form(
  http: HttpTransport,
  url: string,
  fields: Record<string, string>,
  signal: AbortSignal,
): Promise<Response> {
  return sendSameOrigin({
    http,
    request: {
      method: 'POST', url, signal, body: new URLSearchParams({ client_id: CLIENT_ID, ...fields }).toString(),
      headers: { Accept: 'application/json', 'Content-Type': 'application/x-www-form-urlencoded' },
    },
  });
}

async function startDevice(http: HttpTransport, metadata: IssuerMetadata): Promise<OutputDeviceAuthorization> {
  const url = metadata.endpoint({ name: 'device_authorization_endpoint' });
  try {
    return await bounded({ timeoutMs: 30000, work: async signal => {
      const response = await form(http, url, {}, signal);
      if (response.status !== 200) {
        await response.body?.cancel();
        throw grantFailure(`device authorization failed with HTTP ${response.status}`);
      }
      try {
        const device = validateModel<OutputDeviceAuthorization>({ name: 'DeviceAuthorization', value: await responseJson({ response }) });
        for (const uri of [device.verification_uri, device.verification_uri_complete]) {
          if (uri) requireSecureUrl({ url: uri, what: 'verification URL' });
        }
        return device;
      } catch {
        throw grantFailure('the issuer returned an unusable device authorization');
      }
    } });
  } catch (error) {
    if (transientNetworkError(error)) throw grantFailure('device authorization failed: network request failed');
    throw error;
  }
}

async function tokenReply(http: HttpTransport, url: string, deviceCode: string, timeoutMs: number) {
  return bounded({ timeoutMs, work: async signal => {
    const response = await form(http, url, { grant_type: DEVICE_GRANT_TYPE, device_code: deviceCode }, signal);
    const value = await responseJson({ response }).catch(() => undefined);
    const code = value && typeof value === 'object' && 'error' in value ? value.error : undefined;
    return { status: response.status, retryAfter: response.headers.get('retry-after'), value, code };
  } });
}

async function pollDevice(
  http: HttpTransport,
  metadata: IssuerMetadata,
  device: OutputDeviceAuthorization,
): Promise<OutputTokenResponse> {
  const url = metadata.endpoint({ name: 'token_endpoint' });
  const deadline = performance.now() + device.expires_in * 1000;
  let delay = Math.min(device.interval, 30);
  while (performance.now() < deadline) {
    await sleep(Math.min(delay * 1000, deadline - performance.now()));
    const remaining = deadline - performance.now();
    if (remaining <= 0) break;

    let response;
    try {
      response = await tokenReply(http, url, device.device_code, Math.min(30000, remaining));
    } catch (error) {
      if (error instanceof RequestTimeoutError) {
        delay = Math.min(delay + 5, 30);
        continue;
      }
      if (transientNetworkError(error)) continue;
      throw error;
    }
    if (response.status === 200) {
      let token: OutputTokenResponse;
      try {
        token = validateModel({ name: 'TokenResponse', value: response.value });
      } catch {
        throw grantFailure('the issuer returned an unusable token response');
      }
      if (token.token_type.toLowerCase() !== 'bearer') throw grantFailure('the issuer returned an unsupported token type');
      return token;
    }
    if (response.code === 'access_denied') throw grantFailure('the sign-in was denied');
    if (response.code === 'expired_token') break;
    if (response.code === 'slow_down') delay += 5;
    else if (response.code !== 'authorization_pending' && ![429, 503].includes(response.status)) {
      throw grantFailure(`token polling failed with HTTP ${response.status}`);
    }
    const retry = response.retryAfter?.trim() ?? '';
    delay = Math.min(30, Math.max(delay, /^\d+$/.test(retry) ? Number(retry) : 1));
  }
  throw grantFailure('the device code expired before approval');
}

async function revoke(http: HttpTransport, entry: OutputPendingRevocation, timeoutMs = 10000): Promise<boolean> {
  try {
    const metadata = await fetchIssuerMetadata({ issuer: entry.issuer, http, timeoutMs });
    const url = metadata.endpoint({ name: 'revocation_endpoint' });
    return await bounded({ timeoutMs, work: async signal => {
      const response = await form(http, url, { token: entry.key, token_type_hint: 'access_token' }, signal);
      await response.body?.cancel();
      return response.ok || [401, 404].includes(response.status);
    } });
  } catch {
    return false;
  }
}

async function settleJournal(http: HttpTransport): Promise<void> {
  const entries = readJournal();
  if (!entries.length) return;
  let currentKey: string | undefined;
  try {
    currentKey = loadCredentials()?.key?.getSecretValue();
  } catch (error) {
    if (!(error instanceof CredentialError)) throw error;
    warn('the credential file is unreadable, so journalled revocations were left alone (one of them may be the key still in use)');
    return;
  }
  if (entries.some(entry => entry.key !== currentKey)) {
    try {
      await confirmCredentialsDurable();
    } catch (error) {
      if (!(error instanceof DurabilityUnconfirmed)) throw error;
      warn(`${error.message} Replaced keys stay live until the file is durable.`);
      return;
    }
  }
  for (const entry of entries) {
    const label = entry.key_id || 'unknown id';
    if (entry.key === currentKey) await forgetJournalledKey(entry.key);
    else if (await revoke(http, entry, 5000)) {
      await forgetJournalledKey(entry.key);
      process.stderr.write(`revoked replaced key ${label} at ${entry.issuer}\n`);
    } else warn(`replaced key ${label} is still live at ${entry.issuer} and could not be revoked; the next \`remember\` command will retry`);
  }
}

export async function recoverSignIn(): Promise<void> {
  try {
    if (!readJournal().length) return;
    const transport = nodeHttp();
    try {
      await locked(() => settleJournal(transport.transport));
    } finally {
      transport.close();
    }
  } catch (error) {
    if (error instanceof CredentialError || error instanceof DurabilityUnconfirmed) warn(error.message);
    else warn('Could not inspect pending key revocations; check the credential directory and available disk space.');
  }
}

function journalEntry(stored: StoredCredentials | null): OutputPendingRevocation | null {
  return stored?.issuer && stored.key
    ? { issuer: stored.issuer, key: stored.key.getSecretValue(), key_id: stored.key_id }
    : null;
}

export async function signIn(http: HttpTransport, requestedIssuer: string | undefined, machine: boolean): Promise<StoredCredentials> {
  let issuer: string | null;
  try {
    issuer = resolveConnection({ issuer: requestedIssuer }).issuer;
  } catch (error) {
    if (!(error instanceof InputValidationError)) throw error;
    issuer = requestedIssuer || environmentIssuer();
  }
  const normalizedIssuer = normalizeIssuer({ issuer: issuer ?? DEFAULT_ISSUER });
  return locked(async () => {
    await settleJournal(http);
    const metadata = await fetchIssuerMetadata({ issuer: normalizedIssuer, http });
    let existing: StoredCredentials | null = null;
    try {
      existing = loadCredentials();
    } catch (error) {
      if (!(error instanceof CredentialError)) throw error;
      warn(`${error.message}; it will be replaced`);
    }
    const old = journalEntry(existing);
    if (old) await journalKey(old);
    else if (existing) warn(`replacing the self-hosted entry for ${existing.api_url}`);

    let token: OutputTokenResponse;
    try {
      const device = await startDevice(http, metadata);
      const progress = machine ? process.stderr : process.stdout;
      progress.write(`Open ${device.verification_uri} and enter the code:\n  ${device.user_code}\n`);
      if (device.verification_uri_complete) progress.write(`Or open ${device.verification_uri_complete}\n`);
      progress.write('Waiting for approval...\n');
      token = await pollDevice(http, metadata, device);
    } catch (error) {
      if (old) await forgetJournalledKey(old.key);
      throw error;
    }

    let stored: StoredCredentials;
    let durable = true;
    let keyId = token.key_id;
    try {
      const claims = signedKeyClaims({ key: token.access_token });
      if (!claims || claims.iss.replace(/\/+$/, '') !== normalizedIssuer) {
        throw grantFailure(`the issuer returned a key that is not a signed key issued by ${normalizedIssuer}`);
      }
      keyId ||= claims.jti;
      const expiresAt = claims.expiresAt ?? (token.expires_in === null ? null : new Date(Date.now() + token.expires_in * 1000).toISOString());
      stored = {
        version: 2, issuer: normalizedIssuer, api_url: null, key: new SecretString({ value: token.access_token }),
        key_id: keyId, expires_at: expiry(expiresAt), default_project: token.default_project,
      };
      try {
        await writeCredentials(stored);
      } catch (error) {
        if (!(error instanceof DurabilityUnconfirmed)) throw error;
        durable = false;
        warn(`${error.message} The previous key stays live for now.`);
      }
    } catch (error) {
      const unrecorded = { issuer: normalizedIssuer, key: token.access_token, key_id: keyId };
      if (!await revoke(http, unrecorded)) {
        try {
          await journalKey(unrecorded);
        } catch {
          warn(`a new key (${keyId || 'unknown id'}) could be neither stored nor revoked; revoke it with ${normalizedIssuer}`);
        }
      }
      if (old) await forgetJournalledKey(old.key);
      throw error;
    }
    if (old && durable) {
      if (await revoke(http, old)) await forgetJournalledKey(old.key);
      else warn(`the previous key ${old.key_id || ''} could not be revoked yet; it stays journalled and the next \`remember\` command retries`);
    }
    return stored;
  });
}

async function logout(http: HttpTransport): Promise<boolean> {
  return locked(async () => {
    await settleJournal(http);
    const stored = loadCredentials();
    if (!stored) return false;
    const entry = journalEntry(stored);
    if (entry && !await revoke(http, entry)) {
      throw failure('revocation_unconfirmed', 'The issuer did not confirm the revocation; the key was kept.',
        'Check the issuer and network, then rerun `remember logout`.');
    }
    await removeCredentials();
    return true;
  });
}

function storedClaims(key: string) {
  try {
    const claims = signedKeyClaims({ key });
    if (claims) return claims;
  } catch (error) {
    if (!(error instanceof InputValidationError)) throw error;
  }
  throw new CredentialError({ detail: 'the stored key is not a signed key' });
}

async function switchProject(a: Arguments, http: HttpTransport, machine: boolean): Promise<void> {
  await locked(async () => {
    const stored = loadCredentials();
    if (!stored?.key || !stored.issuer) throw failure('missing_credentials', '`remember switch` needs a signed key.', 'Run `remember login`, then select a project.');
    const key = stored.key.getSecretValue();
    const resolved = await resolveProject({ key, claims: storedClaims(key), project: a.get('project'), http, refresh: true });
    try {
      await writeCredentials({ ...stored, default_project: resolved.project });
    } catch (error) {
      if (!(error instanceof DurabilityUnconfirmed)) throw error;
      warn(error.message);
    }
    if (machine) json({ project: resolved.project, name: resolved.name });
    else process.stdout.write(`Default project: ${resolved.name} (${resolved.project})\n`);
  });
}

async function whoami(http: HttpTransport, machine: boolean): Promise<void> {
  const stored = loadCredentials();
  if (!stored) throw failure('missing_credentials', 'No stored credentials. Run `remember login`.',
    'Run `remember login` for a hosted key or configure a self-hosted engine.');
  if (!stored.issuer || !stored.key) {
    if (machine) json({ api_url: stored.api_url });
    else process.stdout.write(`Self-hosted engine: ${stored.api_url}\n`);
    return;
  }
  const key = stored.key.getSecretValue();
  const claims = storedClaims(key);
  const identity = {
    issuer: stored.issuer, key_id: stored.key_id || claims.jti, expires_at: expiry(claims.expiresAt) ?? stored.expires_at,
    projects: claims.projects, permissions: claims.permissions, default_project: stored.default_project,
  };
  if (!machine) {
    const projects = Array.isArray(claims.projects) ? claims.projects.join(', ') : claims.projects;
    process.stdout.write([
      `Issuer: ${identity.issuer}`, `Key: ${identity.key_id || 'unknown'}`, `Expires: ${identity.expires_at || 'unknown'}`,
      `Projects: ${projects || 'none'}`, `Permissions: ${claims.permissions.join(', ') || 'none'}`,
      `Default project: ${stored.default_project || '(issuer default)'}`,
    ].join('\n') + '\n');
  }
  let account;
  if (claims.permissions.includes('account:read')) {
    try {
      const metadata = await fetchIssuerMetadata({ issuer: stored.issuer, http });
      if (metadata.remember_account_endpoint) {
        account = await new AccountApi({ connection: resolveConnection({ apiKey: key }), http, timeoutMs: 30000 }).whoami();
      }
    } catch (error) {
      if (!(error instanceof MemoryApiError)) throw error;
      warn(`the issuer's account view is unavailable: ${redactDiagnostic({ value: error.message, authorization: key })}`);
    }
  }
  if (machine) json({ ...identity, ...(account === undefined ? {} : { account }) });
  else if (account !== undefined) {
    process.stdout.write('Account:\n');
    json(account, 2);
  }
}

export const authCommands = {
  login: async (a: Arguments, http: HttpTransport, machine: boolean) => {
    const stored = await signIn(http, a.get('issuer'), machine);
    if (machine) json({ issuer: stored.issuer, key_id: stored.key_id, expires_at: stored.expires_at });
    else process.stdout.write(`Signed in to ${stored.issuer}. Key ${stored.key_id || ''} expires ${stored.expires_at || 'unknown'}.\n`);
  },
  logout: async (_a: Arguments, http: HttpTransport, machine: boolean) => {
    const removed = await logout(http);
    if (machine) json({ removed });
  },
  switch: switchProject,
  whoami: async (_a: Arguments, http: HttpTransport, machine: boolean) => whoami(http, machine),
};
