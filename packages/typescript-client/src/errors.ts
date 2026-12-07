import type { OutputPipelineReadinessReport } from './generated';

/** Details common to HTTP, validation and connection failures. */
export interface ApiErrorOptions {
  detail?: string;
  statusCode?: number;
  code?: string;
  response?: Response;
  retryable?: boolean;
  requestId?: string;
  cause?: unknown;
}

/** An HTTP error, or status 0 when no HTTP response arrived. */
export class MemoryApiError extends Error {
  readonly statusCode: number;
  readonly detail: string;
  readonly code?: string;
  readonly response?: Response;
  readonly retryable?: boolean;
  readonly requestId?: string;
  /** Keep structured fields without logging headers, URLs or request bodies. */
  constructor(options: ApiErrorOptions = {}) {
    const { detail = '', statusCode = 0, cause } = options;
    super(`API ${statusCode}: ${detail}`, { cause });
    this.name = new.target.name;
    this.statusCode = statusCode;
    this.detail = detail;
    this.code = options.code;
    this.response = options.response;
    this.retryable = options.retryable;
    this.requestId = options.requestId;
  }
}

/** Admission refusal with an advisory server delay in seconds; never auto-retried. */
export class RateLimited extends MemoryApiError {
  readonly retryAfter?: number;
  /** Bind the admission response and its Retry-After hint. */
  constructor(options: Omit<ApiErrorOptions, 'statusCode'> & { retryAfter?: number }) {
    super({ ...options, statusCode: 429 });
    this.retryAfter = options.retryAfter;
  }
}
/** The read needs a processing layer (claims or facts) the deployment does not serve; check processingLayers(). */
export class LayerUnavailable extends MemoryApiError {
  readonly layer: string;
  /** Bind the missing layer at its bound 409 status and layer_unavailable code. */
  constructor({ detail, layer }: { detail: string; layer: string }) {
    super({ detail, statusCode: 409, code: 'layer_unavailable' });
    this.layer = layer;
  }
}
/** The call named tags the deployment has not registered (D156); nothing was stored. */
export class UnknownTag extends MemoryApiError {
  readonly tags: readonly string[];
  /** Bind every unregistered tag as the call gave it, with code unknown_tag. */
  constructor({ tags, statusCode = 422 }: { tags: readonly string[]; statusCode?: number }) {
    super({ detail: 'unknown tags: ' + tags.join(', '), statusCode, code: 'unknown_tag' });
    this.tags = Object.freeze([...tags]);
  }
}
/** An identity operation was refused and changed nothing (D166); mergeIds lists, for already_merged, the merges one of which to unmerge first. */
export class IdentityRefused extends MemoryApiError {
  readonly mergeIds: readonly string[];
  /** Bind the refusal code and, for already_merged, its merge ids. */
  constructor({ detail, statusCode, code, mergeIds = [] }: { detail: string; statusCode: number; code: string; mergeIds?: readonly string[] }) {
    super({ detail, statusCode, code });
    this.mergeIds = Object.freeze([...mergeIds]);
  }
}
/** Project resolution failed; a signed key never falls back to localhost. */
export class ProjectResolutionError extends MemoryApiError {}
/** The recorded origin does not permit sending a file-loaded key here. */
export class StoredKeyRefused extends MemoryApiError {}
/** This issuer or self-hosted connection has no account API. */
export class AccountApiUnavailable extends MemoryApiError {}
/** An organisation owner's agent permission switch refused the account call. */
export class AgentPermissionDisabled extends MemoryApiError {
  readonly action?: string;
  readonly settingsUrl?: string;
  /** Carry the issuer's instructions and Settings link for the owner. */
  constructor({detail, action, settingsUrl}: {detail: string; action?: string; settingsUrl?: string}) {
    super({statusCode: 403, detail, code: 'agent_permission_disabled'});
    this.action = action;
    this.settingsUrl = settingsUrl;
  }
}
/** Issuer metadata, discovery or transport violated its contract. */
export class IssuerError extends MemoryApiError {}
/** A response number cannot be represented without integer precision loss. */
export class NumericPrecisionError extends MemoryApiError {}
/** The request deadline expired; no host refresh or replay is allowed. */
export class RequestTimeoutError extends MemoryApiError {
  /** Keep timeout distinct from caller cancellation and readiness deadlines. */
  constructor({cause}:{cause?:unknown}={}) { super({ detail: 'request timed out', statusCode: 0, retryable: true, cause }); }
}
/** A named input failed validation before HTTP. */
export class InputValidationError extends TypeError {
  readonly code: string;
  /** Bind a safe explanation without embedding customer input values. */
  constructor({ detail, code = 'invalid_parameter' }: { detail: string; code?: string }) {
    super(detail);
    this.name = new.target.name;
    this.code = code;
  }
}
/** A local credential file or key is invalid. */
export class CredentialError extends InputValidationError {}
/** A caller cancelled the operation; the caller's own reason is its cause. */
export class AbortError extends Error {
  /** Preserve cancellation identity even for an AbortSignal.timeout reason. */
  constructor({ cause }: { cause?: unknown } = {}) {
    super('operation aborted', { cause });
    this.name = 'AbortError';
  }
}
/** A waited-on pipeline stage exhausted its retries. */
export class PipelineDeadLettered extends Error {
  readonly deadLettered: ReadonlyArray<readonly [string, string, string]>;
  readonly report: OutputPipelineReadinessReport;
  /** Retain all failed stage identities and the last validated readiness report. */
  constructor({ deadLettered, report }: {
    deadLettered: ReadonlyArray<readonly [string, string, string]>;
    report: OutputPipelineReadinessReport;
  }) {
    super('pipeline processing stopped: a stage is dead_letter');
    this.name = 'PipelineDeadLettered';
    this.deadLettered = deadLettered;
    this.report = report;
  }
}
/** Readiness deadline with the latest successful report and retryable error, if any. */
export class TimeoutError extends Error {
  readonly report?: OutputPipelineReadinessReport;
  readonly lastError?: MemoryApiError;
  /** Distinguish readiness expiry from HTTP request and caller signal timeouts. */
  constructor({ report, lastError }: { report?: OutputPipelineReadinessReport; lastError?: MemoryApiError } = {}) {
    const message = 'timed out waiting for pipeline readiness';
    super(lastError ? `${message}. Last error: ${lastError.message}` : message, { cause: lastError });
    this.name = 'TimeoutError';
    this.report = report;
    this.lastError = lastError;
  }
}
/** Connector lookup failed; outside MemoryApiError as in Python. */
export class ConnectorNotFoundError extends Error { override name = 'ConnectorNotFoundError'; }
