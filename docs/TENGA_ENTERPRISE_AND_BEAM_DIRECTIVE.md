# Tenga enterprise scalability and Tenga Beam — directive (received 2026-12-18)

Queued after the merchant/underwriter polish and the remaining 1.x directive items; before offline-first.

## Sections
1. Enterprise roles: Founder, Board, CEO, CFO, COO, CTO, Risk Mgr, Finance Mgr, Accountant, Internal Auditor,
   Compliance, Country/Regional/District Mgr, Merchant Network Mgr, Underwriting Mgr, Underwriter, QC Officer,
   Collections Mgr/Officer, Customer Support, Fraud Investigation, Merchant Admin, Merchant Agent, Technical Support,
   Inventory Mgr, Investor (read-only). Real permissions per role; custom roles and permission groups without code changes.
2. Personalised workspaces per job; backend-enforced permissions; multiple roles + role switching; regional/branch/merchant
   scopes; approval limits; temporary delegation; onboarding/offboarding; instant suspension; full audit history.
3. Multi-country config: currency, time zone, payment providers, regulation, national ID validation, products, regions,
   tax, reporting periods, language. Malawi only active; do not activate unsupported countries.
4. HQ rebuild: premium, one design system, restrained orange, good charts, search, filters, empty states.
5. Tenga Beam command centre: desktop + full-screen TV mode, dark + light, auto refresh, configurable KPIs,
   date/country selection, privacy-safe presentation.
6. Finance: cash collected today/week/month, capital deployed, outstanding balance, available capital, gross/net profit
   (net only where reliable), opex, yield, commissions, expected vs actual collections, efficiency, cash-flow projection.
   Label actual/expected/projected. Repayments are never profit. Never invent data.
7. Contracts: applications today, awaiting underwriting, approved/rejected/activated today, active, completed,
   approval rate, underwriting turnaround, average contract value, targets, hourly trends.
8. Portfolio and risk: PAR 7/30/90, overdue balances, default trends, first-payment default, collection and recovery
   performance, lock status, geography, product and merchant quality. Document each formula.
9. Live ops: merchants/underwriters online, queue, wait time, payment/Upya/SMS/DB health, offline sync backlog,
   security alerts. Show last successful update; show stale/disconnected state.
10. TV mode (43–85"): rotating screens (executive, collections, contracts, risk, merchants, tech health); pause/select;
    no customer names/IDs/phones/documents; restricted read-only access; no admin actions or permanent tokens.
11. Performance: indexes, no N+1, pagination, server-side filters, caching, background work, precomputed aggregates,
    idempotency, rate limits, backups/DR. Beam must not run portfolio-wide queries every few seconds. No costly infra
    unless justified.
12. Route/template audit: remove legacy/ugly/duplicate pages while keeping business logic.
13. Governance: MFA, invitations, sessions, least privilege, tenant isolation, approval hierarchies, separation of duties,
    audit logs, re-auth for sensitive actions. Release notes stay HQ-only.
14. Tests: checks, regressions, permission matrix, cross-tenant isolation, reconciliation, concurrency, load (synthetic),
    browser mobile/desktop, Beam at TV resolution. Claim scale only from measured results; report limits and benchmarks.
