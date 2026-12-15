"""Wire response types for the remember.dev account API."""

from typing import Literal
from typing import NotRequired
from typing import TypedDict

from pydantic import JsonValue

BillingCurrency = Literal["eur", "usd"]


BillingState = Literal["AWAITING_PAYMENT", "ACTIVE", "SUSPENDED"]


ProcessingQuoteState = Literal[
    "awaiting_continuation", "continued", "funded", "refused", "expired"
]


class Organisation(TypedDict):
    id: str
    kind: str
    name: str | None
    slug: str


class BillingPortalSession(TypedDict):
    url: str


class AutoTopUpSettings(TypedDict):
    can_enable: bool
    currency: BillingCurrency | None
    has_payment_method: bool
    is_enabled: bool
    monthly_ceiling_cash: str | None
    org_id: str
    settings_version: int
    threshold_credits: str
    top_up_amount_credits: str
    consecutive_failure_count: NotRequired[int]
    disable_reason: NotRequired[str | None]
    last_attempt_at: NotRequired[str | None]
    last_top_up_at: NotRequired[str | None]
    stripe_payment_method_id: NotRequired[str | None]


class BillingStatus(TypedDict):
    balance_credits: str
    billing_state: BillingState
    currency: BillingCurrency | None
    org_id: str
    free_trial_ends_at: NotRequired[str | None]
    monthly_cap_credits: NotRequired[str | None]
    stripe_customer_id: NotRequired[str | None]


class CreditGrant(TypedDict):
    created_at: str
    currency: BillingCurrency
    grant_id: str
    granted_amount: str
    status: str
    stripe_checkout_session_id: NotRequired[str | None]


class StatementSummary(TypedDict):
    closing_balance: str
    currency: BillingCurrency | None
    period_end: str
    period_start: str
    published_at: str
    statement_id: str
    statement_version: int


class StatementDetail(StatementSummary):
    credit_entry_ids: list[str]
    line_items: list[dict[str, JsonValue]]
    org_id: str


class SpendGate(TypedDict):
    decision: str
    has_active_key: bool
    has_policy: bool
    headroom_mode: Literal["estimate_primary"]
    is_parked: bool
    reason_code: str
    ceiling_usd: NotRequired[str | None]
    estimate_spent_usd: NotRequired[str | None]
    settled_usd: NotRequired[str | None]
    spent_usd: NotRequired[str | None]


class LedgerEntry(TypedDict):
    amount: str
    balance_after: str
    balance_before: str
    created_at: str
    credit_entry_id: str
    description: str
    entry_type: str
    ledger_position: int


class MountSession(TypedDict):
    created_at: str
    expires_at: str
    project_id: str
    revoked_at: str | None
    session_id: str


class MountSessionReplay(TypedDict):
    expires_at: str
    session_id: str


class MountSessionCreated(MountSessionReplay):
    ticket: str


class QuotedProviderCostTerms(TypedDict):
    """Cost-plus operands frozen in a hosted processing quote."""

    processing_profile_id: str
    provider_cost_multiplier: str
    usd_to_credit: str
    cnb_fixing_date: str | None


class ProcessingQuote(TypedDict):
    cost_class: Literal["doc-text", "doc-scan"]
    currency: str
    deployment_id: str
    expires_at: str
    issued_at: str
    max_processing_credits: str
    org_id: str
    project_id: str
    quote_digest: str
    quote_id: str
    rate_version_id: str
    state: ProcessingQuoteState
    storage_estimate_credits: str
    admission_reason: NotRequired[str | None]
    max_tokens: NotRequired[int | None]
    measured_tokens: NotRequired[int | None]
    provider_cost_terms: NotRequired[QuotedProviderCostTerms | None]
    source_quantity: NotRequired[int | None]
    source_unit: NotRequired[Literal["page"] | None]


class PurchaseOptions(TypedDict):
    activation_credits: int
    currency: BillingCurrency
    currency_locked: bool
    maximum_credits: int
    minimum_credits: int
    recommended_credits: int
    suggested_credits: list[int]
    wallet_minimum_credits: int
    credits_per_currency_unit: NotRequired[int]
    sandbox_checkout_operator_required: NotRequired[bool]


class SettlementAdjustment(TypedDict):
    adjustment_id: str
    applied_at: str
    cost_usd: str
    occurred_at: str
    settlement_id: str
    source: str


class ProcessingQuoteList(TypedDict):
    quotes: list[ProcessingQuote]


class SearchDay(TypedDict):
    """Recorded searches on one UTC date."""

    day: str
    searches: int


class MemorySearchStats(TypedDict):
    """Aggregate searches in the inclusive date window."""

    start: str
    end: str
    searches: int
    with_results: int
    last_search_at: str | None
    days: list[SearchDay]


class SpendUsage(TypedDict):
    adjustment_usd: str
    adjustments: list[SettlementAdjustment]
    deployment_id: str
    estimate_spent_usd: str
    headroom_mode: Literal["estimate_primary"]
    org_id: str
    settled_usd: str
    work_usd: str
    note: NotRequired[str]


MountSessionStart = MountSessionCreated | MountSessionReplay
