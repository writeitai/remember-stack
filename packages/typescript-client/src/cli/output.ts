import { environment, loadCredentials } from '../credentials';
import {
  AccountApiUnavailable, AgentPermissionDisabled, CredentialError, InputValidationError,
  IssuerError, MemoryApiError, StoredKeyRefused,
} from '../errors';
import { redactDiagnostic } from '../http';
import { mapError, ToolError, type ToolErrorFields } from '../tool-errors';
import { UsageError } from './arguments';
import { DurabilityUnconfirmed } from './credential-files';

export class CommandFailure extends Error {
  constructor(readonly diagnostic: ToolErrorFields, readonly exitCode = 1) {
    super(diagnostic.detail);
  }
}

export function failure(code: string, detail: string, agentAction: string, exitCode = 1): CommandFailure {
  return new CommandFailure({ code, detail, status_code: null, retryable: false, agent_action: agentAction }, exitCode);
}

export function interrupted(): CommandFailure {
  return failure('interrupted', 'Command interrupted.', "Check the operation's outcome before rerunning it.", 130);
}

export function json(value: unknown, indent?: number): void {
  process.stdout.write(JSON.stringify(value, null, indent) + '\n');
}

export function warn(message: string): void {
  process.stderr.write(`warning: ${message}\n`);
}

function diagnostic(error: unknown): CommandFailure {
  if (error instanceof CommandFailure) return error;
  if (error instanceof UsageError) {
    return failure('invalid_arguments', error.message, 'Fix the command arguments and rerun. See remember --help.', 2);
  }
  if (error instanceof StoredKeyRefused) {
    return failure('stored_key_refused', error.detail, "Pass the destination's key explicitly with REMEMBER_API_KEY or --api-key.", 2);
  }
  if (error instanceof CredentialError) {
    return failure('credentials_unusable', error.message, 'Check the credential file or run `remember login`.');
  }
  if (error instanceof DurabilityUnconfirmed) {
    return failure('durability_unconfirmed', error.message, 'Check the credential directory and disk, then inspect the current sign-in state.');
  }
  if (error instanceof IssuerError) {
    return failure('issuer_error', error.detail, 'Check the issuer URL and network and retry.');
  }
  if (error instanceof AccountApiUnavailable) {
    return failure('account_api_unavailable', error.detail, 'Run `remember login` or supply a signed account key from the issuer.');
  }
  if (error instanceof AgentPermissionDisabled) {
    const action = error.action || 'Ask an owner to review Settings → Agent permissions.';
    return new CommandFailure({
      ...mapError({ error }),
      code: 'agent_permission_disabled',
      agent_action: error.settingsUrl ? `${action}\n${error.settingsUrl}` : action,
    });
  }
  if (error instanceof MemoryApiError) {
    const mapped = mapError({ error });
    if (error.statusCode === 403 && error.code === 'owner_only') {
      return new CommandFailure({ ...mapped, code: 'owner_only', agent_action: 'Ask an organisation owner to run this command.' });
    }
    return new CommandFailure(mapped);
  }
  if (error instanceof InputValidationError) {
    return failure('invalid_arguments', error.message, 'Check the command arguments and connection settings and rerun.');
  }
  if (error instanceof Error && typeof (error as NodeJS.ErrnoException).code === 'string') {
    return failure('local_io_error', error.message, 'Check the local files, permissions and available disk space.');
  }
  return failure('internal_error', 'An unexpected command failure occurred.', 'Report the command and Remember version, omitting credentials.');
}

export function report(error: unknown, machine: boolean, explicitKey?: string): number {
  const { diagnostic: fields, exitCode } = diagnostic(error);
  let storedKey: string | undefined;
  try {
    storedKey = loadCredentials()?.key?.getSecretValue();
  } catch {
    // An unreadable credential file is already reported through its own error.
  }
  const redact = (value: string) => [explicitKey, environment().apiKey, storedKey]
    .reduce<string>((safe, authorization) => redactDiagnostic({ value: safe, authorization: authorization ?? '' }), value);
  const safe = new ToolError({
    ...fields,
    detail: redact(fields.detail),
    reason_code: fields.reason_code ? redact(fields.reason_code) : undefined,
    request_id: fields.request_id ? redact(fields.request_id) : undefined,
    agent_action: redact(fields.agent_action),
  });
  const status = safe.status_code === null ? '' : `API ${safe.status_code}: `;
  process.stderr.write(machine
    ? JSON.stringify(safe.asDict()) + '\n'
    : `error: ${status}${safe.detail} [${safe.code}, retryable=${safe.retryable}]\nNext action: ${safe.agent_action}\n`);
  return exitCode;
}
