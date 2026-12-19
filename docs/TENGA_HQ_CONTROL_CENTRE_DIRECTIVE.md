# Tenga — HQ Institutional Control Centre directive (received 2026-12-19)

Owner's directive, recorded so it survives context resets. Every requirement and
constraint is kept; wording is condensed. Execution task: real frontend, backend,
models, permissions, workflows, tests, migrations. No mockups or demo pages.

## Hard constraints
- Never copy Yellow's (or any competitor's) designs, text or code.
- Preserve working backend logic and features; replace presentation, not capabilities.
- No invented figures, growth percentages or balances. Zero, unavailable and stale shown differently.
- Pending contracts are never deployed capital. 0% PAR/default with a zero denominator is not "excellent".
- No hardcoded commission amount; approved application alone never creates payable commission unless HQ configures it.
- Decimal arithmetic for money. Commission calculation idempotent (retries/duplicate webhooks never double pay).
- Plan changes never rewrite history; corrections are adjustments/reversals with reason, admin, time, old/new, reference.
- Never mark external payments paid without confirmation. No real payouts or device actions during tests.
- Never report a device locked/unlocked without provider confirmation. Requested / Pending / Confirmed / Failed.
- Never switch production device locking on automatically; never simulate provider success in production.
- No unrestricted bulk locking. Sensitive actions need reason + confirmation.
- No covert recording. Call duration/recordings only from a legitimate consent-aware integration.
- Do not pretend a call happened because an application was opened. Distinguish attested / system-verified / unavailable.
- Preserve original underwriting decisions; QA/overrides are new attributed events. Never silently alter executed contracts.
- Merchants never see other merchants' earnings; underwriters never see others' pay unless a scoped supervisory role.
- Supervisors get no underwriting approval, device locking, commission change or payment authority by default.
- One permission system (no parallel systems). Server-side role and object-level checks. No self-escalation.
- Preserve 2FA, CSRF, rate limiting, audit logs, webhook verification. Mask customer data by default.
- No secrets/env names/debug output in normal UI. Release notes HQ/technical only.
- Offline never counts financial adjustments, permission changes, payouts or device control as successful.
- No production DB reset/reseed; backwards-compatible migrations; deploy only after checks pass; give rollback steps.
- Do not replace the product/deal system yet, but don't couple commissions to static packages (future flexible financing).

## Scope
1. Vision: institution-grade HQ, mobile-first, founder runs it from a phone without Django admin. ~12 live devices today; design for thousands of merchants and 100k+ contracts.
2. Audit and remove legacy presentation on ALL reachable HQ pages (devices, portfolio, contracts, applications, audits, customers, recoveries, merchants, underwriters, products, users, messages/USSD, integrations, reports, settings). Kill giant one-contract cards, oversized KPIs, emojis as icons, meaningless chart scales, blue/orange mix, Add User everywhere, developer messages.
3. Design system: Tenga orange actions, navy/charcoal text, warm neutral surfaces, line icons, compact rows (customer, device, reference, amount, status, action) with detail screen/bottom sheet. Works at 320/360/390/430/tablet/desktop. Accessible contrast, touch targets, keyboard, loading states.
4. Navigation: mobile Home · Cases · Portfolio · People · More (Finance & commissions, Products, Devices, Recoveries, Reports, Integrations, Security, Settings, Audit). Collapsible desktop sidebar. Global search (contracts, customers, applications, devices, merchants, staff). Add User lives in People.
5. Executive Home: money moving, portfolio performance, what needs attention. KPIs: collected today, due today, collection performance, activated today, awaiting review, active contracts, capital deployed, outstanding principal (where available), contractual receivables, overdue, PAR, commission liabilities, available capital (only with an authoritative ledger). Date filters Today/Yesterday/7d/30d/This month/Custom with previous-period comparison. Every KPI clickable to filtered records. Attention centre: SLA breaches, awaiting activation, failed reconciliations, device actions, commission approvals, high-risk cases, integration failures.
6. Financial reconciliation: investigate inconsistent figures (0 active, 0 deposits, nonzero avg deposit %, amounts on pending). Authoritative source per metric. Distinguish applications, approved, pending activation, activated, completed, cancelled, written off, deposits, principal, contractual value, confirmed collections, reversals, receivables. Actual vs quoted deposit %. Fix chart axes (integer counts, MWK formatting, no repeated ticks, no missing months; separate charts where needed). Explain remaining discrepancies.
7. Commission engine: plans for underwriters, merchants, agents, supervisors, other roles. Versioned; fixed MWK, percentage (explicit basis: selling price / principal / contractual value / confirmed collections), product, contract-type, deposit-band, milestones, merchant- and underwriter-specific, supervisor team incentives, effective dates, eligibility, vesting, payout schedules. Configurable events (verified activation, collection milestones, repayment performance, QA completion). Preview/simulation. Publish before it applies.
8. Immutable ledger: entries linked to beneficiary, contract, plan version; states estimated/pending/earned/payable/paid/on hold/reversed; terms snapshotted; adjustments audited; idempotent. Payout batches with reconciliation, totals, approval, references, paid/failed, exportable statements, audit history.
9. "How you earn" page for merchants and underwriters: plain-language plan generated from rules; structure, calculation, eligibility, payable timing, estimated/earned/pending/payable/paid, next payout; history by contract/date/device/amount/status; each entry explains its status; historical statements after plan changes; download. No plan → say so.
10. Underwriting Quality Centre: reviewed, approved/rejected, turnaround, returned, incomplete verification, QA scores, policy exceptions, cohort performance; filters and drill-down; full per-application inspection (application, KYC, verification, guarantor/references, affordability, obligations, notes, terms, rationale, exceptions, change timeline).
11. Application audit workspace (summary, customer & affordability, checklist, decision, evidence & notes, timeline, QA). Actions: pass, request clarification, flag incomplete verification, policy violation, request re-underwriting, escalate, coaching feedback, QA score. Configurable rubric (KYC, affordability, guarantor, documentation, consistency, policy). Manual and sampled QA.
12. Underwriter performance: reviews today, daily/monthly targets, queue, SLA, volumes, QA scores, returns, verified earnings, repayment by vintage. HQ-configurable targets. Matured comparable cohorts, show cohort sizes, no strong conclusions on tiny samples; approval rate is not quality.
13. Merchant supervisor role end to end: create, assign merchants, districts/regions/teams, reassign, targets, commissions, suspend/revoke, activity review. Dashboard of assigned merchants only (activations, activity, submissions, conversion, pending, performance, repayment quality, targets, own earnings, issues). May support onboarding, review incomplete merchant applications, follow up, message assigned merchants, escalate.
14. People workspace: roles HQ administrator, finance officer, credit manager, underwriting supervisor, underwriter, merchant supervisor, merchant, recovery officer, customer support, read-only auditor (reuse/migrate existing). Invite, assign role, team/district/merchant, permitted actions, suspend/restore, last activity, account security, role-change history. Extra verification for sensitive operations.
15. Devices workspace rebuilt: no env names, dev instructions, emojis, A/B/C/D labels, zero-state walls. Integration availability, status summaries, action queues, searchable registry (IMEI, contract, customer, model), filters (enrolled, active, locked, pending, needs enrolment, failed, released). Detail: device/customer, contract, balance, payment status, provider-confirmed status, last sync, pending commands, history. Actions: sync, request lock/unlock, release where eligible, safe retry; respect reconciliation, terms, grace, disputes, exceptions.
16. Provider integration honesty: reuse Upya/KnoxGuard adapters; show "Device control is currently unavailable" or "Test mode — real device actions are disabled". Diagnostics only for technical admins.
17. Portfolio workspace: Overview, Contracts, Collections, Credit risk, Recoveries. Active portfolio, receivables, principal outstanding (if accurate), confirmed payments, scheduled vs actual, PAR 1/7/30, buckets, vintages, by merchant/underwriter/model, completed/written off. Documented definitions and denominators; no profit from value minus cost. Drill-down and repayment timelines; investor reports and CSV without unnecessary customer data.
18. Beam: confirmed collections today, activations, awaiting review, target progress, portfolio health, alerts, non-sensitive activity; large numbers, restrained motion, real data, last refresh time, no names/IDs/full IMEIs/phones/individual pay; authenticated.
19. Scale: server-side pagination, indexes, efficient aggregates, no N+1, caching with invalidation, background work for expensive tasks, idempotent events, transaction-safe commissions, no whole-portfolio loading in the browser.
20. Security and privacy (see constraints). Update prompt stays working; ordinary users get a plain notice.
21. Future flexible financing ("tell us the phone you want"): keep commission/underwriting/portfolio logic independent of fixed deals.
22. Tests: plan creation/publication; fixed and % calculation; eligibility and vesting; historical terms after plan change; duplicate activation/webhook; adjustments and audit; payout authorisation and reconciliation; both How you earn pages; supervisor scoping; cross-merchant denial; unauthorised financial actions denied; QA creation/scoring; original decision preserved; metric accuracy; pending vs activated; payment reversal; device actions with integration unavailable; provider failure without fake success; 2FA regression; release-note restrictions; existing merchant/underwriting flows. Visual checks of every redesigned page at mobile and desktop.
23. Safe delivery: clean branch, migration checks, coherent commits, established deploy, rollback procedure.
24. Done when: consistent premium HQ; real commission plans; How you earn with real earnings; history can't vanish; underwriting QA; scoped supervisors; professional honest Devices; reconciled metrics; server-side permissions; critical flows intact; tests and visual checks pass; no hardcoded metrics or mock functionality; evidence, migrations, test results and remaining integration limits reported.

## How it fits with earlier directives
- Sections 4, 14 and the role list merge into the enterprise role system in `accounts/roles.py`
  (StaffRole + RoleAssignment, enforced by `HQRoleGuardMiddleware`). One permission system.
- Section 18 extends Beam from 1.12.0 (`dashboard/beam.py`).
- Order: enterprise roles (1.13) → HQ nav/People/design system → commission engine + ledger + How you earn
  → underwriting QA + performance → merchant supervisors → Devices → portfolio reconciliation → offline-first last.
