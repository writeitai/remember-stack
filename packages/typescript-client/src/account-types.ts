/** Wire response types for the remember.dev account API. */
import type { JsonValue } from './public-types.generated';

export interface Organisation {
  id: string;
  kind: string;
  name: string | null;
  slug: string;
}

export interface BillingPortalSession {
  url: string;
}

export interface AutoTopUpSettings {
  can_enable: boolean;
  currency: BillingCurrency | null;
  has_payment_method: boolean;
  is_enabled: boolean;
  monthly_ceiling_cash: string | null;
  org_id: string;
  settings_version: number;
  threshold_credits: string;
  top_up_amount_credits: string;
  consecutive_failure_count?: number;
  disable_reason?: string | null;
  last_attempt_at?: string | null;
  last_top_up_at?: string | null;
  stripe_payment_method_id?: string | null;
}

export type BillingCurrency = "eur" | "usd";

export type BillingState = "AWAITING_PAYMENT" | "ACTIVE" | "SUSPENDED";

export interface BillingStatus {
  balance_credits: string;
  billing_state: BillingState;
  currency: BillingCurrency | null;
  org_id: string;
  free_trial_ends_at?: string | null;
  monthly_cap_credits?: string | null;
  stripe_customer_id?: string | null;
}

export interface CreditGrant {
  created_at: string;
  currency: BillingCurrency;
  grant_id: string;
  granted_amount: string;
  status: string;
  stripe_checkout_session_id?: string | null;
}

export interface StatementSummary {
  closing_balance: string;
  currency: BillingCurrency | null;
  period_end: string;
  period_start: string;
  published_at: string;
  statement_id: string;
  statement_version: number;
}

export interface StatementDetail extends StatementSummary {
  credit_entry_ids: Array<string>;
  line_items: Array<Record<string, JsonValue>>;
  org_id: string;
}

export interface SpendGate {
  decision: string;
  has_active_key: boolean;
  has_policy: boolean;
  headroom_mode: "estimate_primary";
  is_parked: boolean;
  reason_code: string;
  ceiling_usd?: string | null;
  estimate_spent_usd?: string | null;
  settled_usd?: string | null;
  spent_usd?: string | null;
}

export interface LedgerEntry {
  amount: string;
  balance_after: string;
  balance_before: string;
  created_at: string;
  credit_entry_id: string;
  description: string;
  entry_type: string;
  ledger_position: number;
}

export interface MountSession {
  created_at: string;
  expires_at: string;
  project_id: string;
  revoked_at: string | null;
  session_id: string;
}

export interface MountSessionReplay {
  expires_at: string;
  session_id: string;
}

export interface MountSessionCreated extends MountSessionReplay {
  ticket: string;
}

export interface ProcessingQuoteList {
  quotes: Array<ProcessingQuote>;
}

/** Cost-plus operands frozen in a hosted processing quote. */
export interface QuotedProviderCostTerms {
  processing_profile_id: string;
  provider_cost_multiplier: string;
  usd_to_credit: string;
  cnb_fixing_date: string | null;
}

export interface ProcessingQuote {
  cost_class: "doc-text" | "doc-scan";
  currency: string;
  deployment_id: string;
  expires_at: string;
  issued_at: string;
  max_processing_credits: string;
  org_id: string;
  project_id: string;
  quote_digest: string;
  quote_id: string;
  rate_version_id: string;
  state: ProcessingQuoteState;
  storage_estimate_credits: string;
  admission_reason?: string | null;
  max_tokens?: number | null;
  measured_tokens?: number | null;
  provider_cost_terms?: QuotedProviderCostTerms | null;
  source_quantity?: number | null;
  source_unit?: "page" | null;
}

export type ProcessingQuoteState = "awaiting_continuation" | "continued" | "funded" | "refused" | "expired";

export interface PurchaseOptions {
  activation_credits: number;
  currency: BillingCurrency;
  currency_locked: boolean;
  maximum_credits: number;
  minimum_credits: number;
  recommended_credits: number;
  suggested_credits: Array<number>;
  wallet_minimum_credits: number;
  credits_per_currency_unit?: number;
  sandbox_checkout_operator_required?: boolean;
}

export interface SettlementAdjustment {
  adjustment_id: string;
  applied_at: string;
  cost_usd: string;
  occurred_at: string;
  settlement_id: string;
  source: string;
}

export interface MemorySearchStats {
  start: string;
  end: string;
  searches: number;
  with_results: number;
  last_search_at: string | null;
  days: {day: string; searches: number}[];
}

export interface SpendUsage {
  adjustment_usd: string;
  adjustments: Array<SettlementAdjustment>;
  deployment_id: string;
  estimate_spent_usd: string;
  headroom_mode: "estimate_primary";
  org_id: string;
  settled_usd: string;
  work_usd: string;
  note?: string;
}

export type MountSessionStart = MountSessionCreated | MountSessionReplay;
