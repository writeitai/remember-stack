"""Synthetic account responses and CLI arguments for the cloud client audit."""

from typing import Any

ORG_ID = "10000000-0000-0000-0000-000000000001"
PROJECT_ID = "10000000-0000-0000-0000-000000000002"
RECORD_ID = "10000000-0000-0000-0000-000000000003"
DEPLOYMENT_ID = "10000000-0000-0000-0000-000000000004"
COST_QUOTE_ID = "10000000-0000-0000-0000-000000000005"
STAMP = "2026-10-02T12:00:00Z"
EXPIRES = "2026-10-03T12:00:00Z"
DIGEST = "a" * 64


def cloud_account_cases() -> list[tuple[str, dict[str, Any], Any, int, str]]:
    """Supply representative receipts, including no-content and idempotent replay."""
    quote = {
        "org_id": ORG_ID,
        "project_id": PROJECT_ID,
        "deployment_id": DEPLOYMENT_ID,
        "quote_id": RECORD_ID,
        "cost_class": "doc-text",
        "currency": "USD",
        "rate_version_id": "test-rate",
        "measured_tokens": 125,
        "max_processing_credits": "0.00125",
        "storage_estimate_credits": "0.00001",
        "quote_digest": DIGEST,
        "issued_at": STAMP,
        "expires_at": EXPIRES,
        "state": "awaiting_continuation",
    }
    cost_quote = {
        **quote,
        "quote_id": COST_QUOTE_ID,
        "cost_class": "doc-scan",
        "currency": "eur",
        "measured_tokens": None,
        "source_unit": "page",
        "source_quantity": 2,
        "max_tokens": 64,
        "max_processing_credits": "0.03549",
        "state": "continued",
        "provider_cost_terms": {
            "processing_profile_id": "doc-scan-fixture",
            "provider_cost_multiplier": "1.30",
            "usd_to_credit": "0.91",
            "cnb_fixing_date": "2026-10-01",
        },
    }
    receipt = {"session_id": RECORD_ID, "expires_at": EXPIRES}
    session = {
        **receipt,
        "project_id": PROJECT_ID,
        "created_at": STAMP,
        "revoked_at": None,
    }
    ledger = [
        {
            "credit_entry_id": RECORD_ID,
            "ledger_position": 3,
            "entry_type": "purchase",
            "amount": "10.000000",
            "balance_before": "0",
            "balance_after": "10.000000",
            "description": "Wallet purchase",
            "created_at": STAMP,
        }
    ]
    statements = [
        {
            "statement_id": RECORD_ID,
            "statement_version": 1,
            "currency": "usd",
            "period_start": STAMP,
            "period_end": EXPIRES,
            "closing_balance": "10.000000",
            "published_at": EXPIRES,
        }
    ]
    options = {
        "currency_locked": False,
        "activation_credits": 75,
        "minimum_credits": 10,
        "wallet_minimum_credits": 10,
        "maximum_credits": 1000,
        "recommended_credits": 50,
        "suggested_credits": [10, 50, 100],
    }
    project = {
        "id": PROJECT_ID,
        "org_id": ORG_ID,
        "kind": "STANDARD",
        "memory_mode": "full",
        "slug": "research",
        "name": "Research",
        "created_at": STAMP,
        "monthly_subcap_credits": "25.00",
    }
    mount_args = {"project_id": PROJECT_ID, "idempotency_key": "mount-attempt"}

    return [
        (
            "create_project",
            {
                "name": "Research",
                "monthly_subcap_credits": "25.00",
                "idempotency_key": "metadata-attempt",
            },
            {"project": project},
            200,
            "projects create --name Research --monthly-cap 25.00 --idempotency-key metadata-attempt",
        ),
        (
            "create_project",
            {
                "name": "Research",
                "monthly_subcap_credits": "25.00",
                "memory_mode": "sources",
                "idempotency_key": "sources-attempt",
            },
            {"project": {**project, "memory_mode": "sources"}},
            200,
            "projects create --name Research --monthly-cap 25.00 --memory-mode sources --idempotency-key sources-attempt",
        ),
        (
            "create_project",
            {
                "name": "Research",
                "monthly_subcap_credits": "25.00",
                "memory_mode": "files_only",
                "idempotency_key": "files-only-attempt",
            },
            {"project": {**project, "memory_mode": "files_only"}},
            200,
            "projects create --name Research --monthly-cap 25.00 --memory-mode files_only --idempotency-key files-only-attempt",
        ),
        (
            "request_project_provisioning",
            {"project_id": PROJECT_ID, "idempotency_key": "setup-attempt"},
            {"deployment_id": DEPLOYMENT_ID, "request_id": RECORD_ID},
            202,
            f"projects provision {PROJECT_ID} --idempotency-key setup-attempt",
        ),
        (
            "get_organisation",
            {},
            {"id": ORG_ID, "slug": "fixture", "name": None, "kind": "personal"},
            200,
            "organisation",
        ),
        (
            "get_billing_status",
            {},
            {
                "org_id": ORG_ID,
                "billing_state": "ACTIVE",
                "currency": "usd",
                "balance_credits": "10.000000",
                "monthly_cap_credits": None,
            },
            200,
            "billing status",
        ),
        (
            "create_billing_portal_session",
            {},
            {"url": "https://billing.stripe.test/session"},
            200,
            "billing portal",
        ),
        (
            "get_auto_top_up",
            {},
            {
                "org_id": ORG_ID,
                "currency": "usd",
                "is_enabled": False,
                "threshold_credits": "1.00",
                "top_up_amount_credits": "10.00",
                "monthly_ceiling_cash": None,
                "has_payment_method": True,
                "settings_version": 1,
                "can_enable": True,
            },
            200,
            "billing auto-top-up",
        ),
        (
            "list_credit_grants",
            {},
            [
                {
                    "grant_id": RECORD_ID,
                    "granted_amount": "10.00",
                    "currency": "usd",
                    "status": "succeeded",
                    "created_at": STAMP,
                }
            ],
            200,
            "billing grants",
        ),
        ("list_ledger_entries", {}, ledger, 200, "billing ledger"),
        ("list_ledger_entries", {"limit": 7}, ledger, 200, "billing ledger --limit 7"),
        (
            "get_purchase_options",
            {},
            {**options, "currency": "usd"},
            200,
            "billing purchase-options",
        ),
        ("list_statements", {}, statements, 200, "billing statements"),
        (
            "get_statement",
            {"statement_id": RECORD_ID},
            {
                **statements[0],
                "org_id": ORG_ID,
                "credit_entry_ids": [RECORD_ID],
                "line_items": [{"entry_type": "purchase", "amount": "10.000000"}],
            },
            200,
            f"billing statement {RECORD_ID}",
        ),
        (
            "get_memory_search_stats",
            {"project_id": PROJECT_ID, "month": "2026-10-01"},
            {
                "start": "2026-10-01",
                "end": "2026-10-02",
                "searches": 3,
                "with_results": 2,
                "last_search_at": STAMP,
                "days": [{"day": "2026-10-02", "searches": 3}],
            },
            200,
            f"billing searches --project-id {PROJECT_ID} --month 2026-10-01",
        ),
        (
            "get_spend_gate",
            {"deployment_id": DEPLOYMENT_ID},
            {
                "decision": "allow",
                "reason_code": "within_ceiling",
                "has_policy": True,
                "has_active_key": True,
                "is_parked": False,
                "headroom_mode": "estimate_primary",
                "ceiling_usd": "20.00",
                "estimate_spent_usd": "1.00",
            },
            200,
            f"spend gate {DEPLOYMENT_ID}",
        ),
        (
            "get_spend_usage",
            {"deployment_id": DEPLOYMENT_ID},
            {
                "org_id": ORG_ID,
                "deployment_id": DEPLOYMENT_ID,
                "headroom_mode": "estimate_primary",
                "estimate_spent_usd": "1.00",
                "settled_usd": "0.80",
                "work_usd": "0.70",
                "adjustment_usd": "0.10",
                "adjustments": [
                    {
                        "settlement_id": RECORD_ID,
                        "adjustment_id": "adjustment",
                        "source": "fixture",
                        "cost_usd": "0.10",
                        "occurred_at": STAMP,
                        "applied_at": STAMP,
                    }
                ],
            },
            200,
            f"spend usage {DEPLOYMENT_ID}",
        ),
        (
            "list_processing_quotes",
            {"project_id": PROJECT_ID},
            {"quotes": [quote]},
            200,
            f"projects quotes {PROJECT_ID}",
        ),
        (
            "list_processing_quotes",
            {"project_id": PROJECT_ID, "quote_id": RECORD_ID.replace("-", "")},
            {"quotes": [{**quote, "quote_id": DEPLOYMENT_ID}, quote]},
            200,
            f"projects quotes {PROJECT_ID} --quote-id {RECORD_ID.replace('-', '')}",
        ),
        (
            "list_processing_quotes",
            {"project_id": PROJECT_ID, "quote_id": COST_QUOTE_ID},
            {"quotes": [quote]},
            200,
            f"projects quotes {PROJECT_ID} --quote-id {COST_QUOTE_ID}",
        ),
        (
            "continue_processing_quote",
            {
                "project_id": PROJECT_ID,
                "quote_id": COST_QUOTE_ID,
                "quote_digest": DIGEST,
            },
            cost_quote,
            200,
            f"projects continue-quote {PROJECT_ID} {COST_QUOTE_ID} --quote-digest {DIGEST}",
        ),
        (
            "create_mount_session",
            mount_args,
            {**receipt, "ticket": "synthetic-ticket"},
            201,
            f"mount-sessions create {PROJECT_ID} --idempotency-key mount-attempt",
        ),
        (
            "create_mount_session",
            mount_args,
            receipt,
            200,
            f"mount-sessions create {PROJECT_ID} --idempotency-key mount-attempt",
        ),
        (
            "get_mount_session",
            {"session_id": RECORD_ID},
            session,
            200,
            f"mount-sessions show {RECORD_ID}",
        ),
        (
            "close_mount_session",
            {"session_id": RECORD_ID},
            {**session, "revoked_at": STAMP},
            200,
            f"mount-sessions close {RECORD_ID}",
        ),
        ("revoke_self", {}, None, 204, "keys revoke-self"),
    ]
