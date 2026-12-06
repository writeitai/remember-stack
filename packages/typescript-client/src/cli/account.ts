import { AccountApi } from '../client';
import { resolveConnection } from '../connection';
import { MemoryApiError } from '../errors';
import type { HttpTransport } from '../http';
import type { Arguments } from './arguments';
import { failure, json } from './output';

type AccountCommand = (client: AccountApi, args: Arguments, machine: boolean) => Promise<void>;

/** Print the Project and any activation payment returned by its issuer. */
function projectResult({ result, machine, requirePayment }: {
  result: Awaited<ReturnType<AccountApi['createProject']>>;
  machine: boolean;
  requirePayment: boolean;
}): void {
  if (machine) {
    json(result);
    return;
  }
  const { project, payment, checkout, requires_human_action: action } = result;
  if (!project || typeof project.id !== 'string' || typeof project.name !== 'string') {
    throw new MemoryApiError({ statusCode: 200, detail: 'Account API returned an invalid project' });
  }
  const heading = `Project: ${project.name} (${project.id})`;
  if (!requirePayment && !('payment' in result || 'requires_human_action' in result || 'checkout' in result)) {
    process.stdout.write(`${heading}\n`);
    return;
  }
  let message: string;
  if (action === true) {
    if (typeof checkout?.url !== 'string' || !checkout.url) {
      throw new MemoryApiError({ statusCode: 200, detail: 'Account API returned an invalid project Checkout' });
    }
    message = `Checkout: ${checkout.url}\nA human must complete payment at this URL.`;
  } else {
    if (action !== false || (payment !== 'credits' && payment !== 'saved_card')) {
      throw new MemoryApiError({ statusCode: 200, detail: 'Account API returned an invalid project activation payment' });
    }
    message = `Project activated. Paid ${payment === 'credits' ? "from the organisation's credit balance" : "with the organisation's saved card"}.`;
  }
  process.stdout.write(`${heading}\n${message}\n`);
}

export const accountCommands: Readonly<Record<string, AccountCommand>> = {
  'projects list': async (c, _a, machine) => json(await c.listProjects(), machine ? undefined : 2),
  'projects show': async (c, a, machine) => json(await c.getProject({ projectId: a.get('project_id') }), machine ? undefined : 2),
  'projects create': async (c, a, machine) => projectResult({
    result: await c.createProject({
      name: a.get('name'), monthlySubcapCredits: a.get('monthly_cap'), idempotencyKey: a.get('idempotency_key'),
    }), machine, requirePayment: false,
  }),
  'projects set-cap': async (c, a, machine) => json(await c.setProjectSpendCap({
    projectId: a.get('project_id'), monthlySubcapCredits: a.get('monthly_cap') ?? null,
  }), machine ? undefined : 2),
  'projects activate': async (c, a, machine) => projectResult({
    result: await c.startActivationCheckout({
      projectId: a.get('project_id'), idempotencyKey: a.get('idempotency_key'),
    }), machine, requirePayment: true,
  }),
  'projects quotes': async (c, a, machine) => json(await c.listProcessingQuotes({
    projectId: a.get('project_id'), quoteId: a.get('quote_id'),
  }), machine ? undefined : 2),
  'projects continue-quote': async (c, a, machine) => json(await c.continueProcessingQuote({
    projectId: a.get('project_id'), quoteId: a.get('quote_id'), quoteDigest: a.get('quote_digest'),
  }), machine ? undefined : 2),
  'keys list': async (c, _a, machine) => json(await c.listKeys(), machine ? undefined : 2),
  'keys create': async (c, a, machine) => {
    const created = await c.createKey({
      name: a.get('name'), permissions: a.get('permission'), projects: a.get('projects'),
      defaultProjectId: a.get('default_project'), lifetimeDays: a.get('lifetime_days'),
    });
    if (typeof created.key !== 'string' || !created.key) {
      throw new MemoryApiError({ statusCode: 201, detail: 'Account API returned no new key secret' });
    }
    if (machine) json(created);
    else process.stdout.write(created.key + '\n');
  },
  'keys revoke': async (c, a, machine) => json(await c.revokeKey({ keyId: a.get('key_id') }), machine ? undefined : 2),
  'keys revoke-self': async (c, _a, machine) => {
    await c.revokeSelf();
    json({ revoked: true }, machine ? undefined : 2);
  },
  organisation: async (c, _a, machine) => json(await c.getOrganisation(), machine ? undefined : 2),
  'billing status': async (c, _a, machine) => json(await c.getBillingStatus(), machine ? undefined : 2),
  'billing auto-top-up': async (c, _a, machine) => json(await c.getAutoTopUp(), machine ? undefined : 2),
  'billing grants': async (c, _a, machine) => json(await c.listCreditGrants(), machine ? undefined : 2),
  'billing ledger': async (c, a, machine) => json(await c.listLedgerEntries({
    limit: a.get('limit'),
  }), machine ? undefined : 2),
  'billing purchase-options': async (c, a, machine) => json(await c.getPurchaseOptions({
    currency: a.get('currency'),
  }), machine ? undefined : 2),
  'billing statements': async (c, _a, machine) => json(await c.listStatements(), machine ? undefined : 2),
  'billing statement': async (c, a, machine) => json(await c.getStatement({
    statementId: a.get('statement_id'),
  }), machine ? undefined : 2),
  'spend gate': async (c, a, machine) => json(await c.getSpendGate({
    deploymentId: a.get('deployment_id'),
  }), machine ? undefined : 2),
  'spend usage': async (c, a, machine) => json(await c.getSpendUsage({
    deploymentId: a.get('deployment_id'),
  }), machine ? undefined : 2),
  'mount-sessions create': async (c, a, machine) => json(await c.createMountSession({
    projectId: a.get('project_id'), idempotencyKey: a.get('idempotency_key'),
  }), machine ? undefined : 2),
  'mount-sessions show': async (c, a, machine) => json(await c.getMountSession({
    sessionId: a.get('session_id'),
  }), machine ? undefined : 2),
  'mount-sessions close': async (c, a, machine) => json(await c.closeMountSession({
    sessionId: a.get('session_id'),
  }), machine ? undefined : 2),
};

export async function runAccountCommand(a: Arguments, http: HttpTransport, machine: boolean): Promise<void> {
  const connection = resolveConnection({ apiKey: a.get('api_key') });
  if (!connection.key) throw failure('missing_credentials', 'This command needs a signed account key.', 'Run `remember login` or set REMEMBER_API_KEY.');
  const account = new AccountApi({ connection, http, timeoutMs: 30000 });
  await accountCommands[a.command]!(account, a, machine);
}
