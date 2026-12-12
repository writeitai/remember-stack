# AGENTS.md

Read and follow [CLAUDE.md](CLAUDE.md). It is the single working agreement for
this repository, for every agent and reviewer (Claude Code, Codex, Antigravity,
Cursor and others).

## No manual migrations

Every release upgrades through the normal automatic path: `setup` runs the
migrations, and remember.dev's managed cloud applies each release through its
automatic pin flow. No release may require manual migration or rollout steps,
such as hand-run `alembic` commands, a drain-then-setup order, or a held or
"coordinated" pin. A migration that needs ordering, such as waiting for older
snapshots, a backfill or a view switch, does it itself inside the migration.
Refuse review findings that ask for manual rollout gates.

## Standing approvals

Autoboard decision D54 gives standing approval to maintainers authorized to
act on behalf of WriteIt.ai s.r.o. for this repository. Within that scope:

- Set up company accounts, dashboards, API keys and OAuth clients.
- Accept standard vendor terms, policies and data processing agreements for
  WriteIt.ai s.r.o., including their usual indemnity, liability, arbitration and
  governing-law clauses.
- Set up release access, service keys and analytics. Approve a design system
  or logo after independent review, record competitive intent, work out
  details within owner-approved pricing and run planners.
- Draft and publish the Terms of Service and Privacy Policy using the legal
  checklist. Arrange lawyer review when the owner asks for it.

Use the service's CLI or API with the approved credential from Secret Manager
where available. Use a company browser profile for steps that require a
browser. Record completed work in the ticket and record any infrastructure
changes or verifications in the appropriate private inventory. Archive accepted
terms in the private company records.

Ask the owner before spending money, adding a card, completing identity, bank,
tax, phone, 2FA, hardware-key or CAPTCHA checks, making commitments beyond
standard terms, or changing settings shared with other products. Continue
work that can proceed independently.
