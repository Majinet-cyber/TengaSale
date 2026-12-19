# Tenga HQ 2.0 — Institutional fintech transformation (received 2026-12-19)

Condensed record of the owner's directive. It supersedes the ORDER of
TENGA_HQ_CONTROL_CENTRE_DIRECTIVE.md; requirements there still apply. The four
design reference images arrived later the same day; what they show is recorded
under "Design reference" below.

## Six deliverables
1. Premium institutional HQ. 2. Upya operational on our authorised production account.
3. Automated underwriting with a 0–100% routing slider. 4. Rebuilt underwriter experience.
5. Merchant supervisors and commission transparency. 6. No legacy admin pages left.

## Phases (mandatory order)
1. Audit integration and financial data; verify Upya connectivity; safe read-only reconciliation.
2. Supported Upya synchronisation and the integration centre.
3. Versioned credit policy, automated assessment, 70% shadow routing, HQ controls.
4. Shared premium HQ design system and navigation.
5. Underwriting, contract, device, people and commission workspaces.
6. Analytics, QA, Beam.
7. Regression, security, integration and visual tests.
"Do not skip production integration work in favour of cosmetic improvements."

## Hard constraints
- Keep the existing Tenga logo. Do not copy Yellow, Upya, Airtel or other interfaces.
- Amounts, names, dates, AUC etc. in the reference images are illustrative: never use them as data.
- Upya: use the real API documentation and account capabilities; never invent endpoints; reuse the existing client;
  never expose credentials; never report Connected/Healthy without real verification; find the exact cause of failures.
- Reconciliation starts read-only; explicit source of truth per field; no duplicate or contradictory records; never
  manufacture transactions to make balances agree; discrepancies resolved through audited workflows.
- Payments idempotent; sent is not successful; reversed/failed never counted as revenue.
- An Upya outage must not delete contracts, duplicate payments, alter balances or block unrelated features.
- Automation never forces approval of an unqualified applicant; missing evidence → human review. Deterministic routing
  (refresh/retry/resubmit cannot change it). No guessed credit thresholds. No protected characteristics or appearance.
  No invented income verification, calls or guarantor checks. No fake underwriter; attribute to the automated service.
  No human underwriter commission for automated decisions. Auto approval never bypasses signature, consent, deposit, enrolment.
- Live automation needs a validated policy, authorisation and readiness. Verify lending, privacy and automated-decision
  requirements first. Adverse/uncertain automated outcomes go to a human; no automatic rejection.
- No working-capital lending: phones and solar only.
- Devices: provider-confirmed status only; no live locking switched on by deployment; authorised test device only.
- No third-party customer documents or identifiers in fixtures or commits.
- Non-destructive migrations; preserve contracts, payments, customers, devices, users, commissions, audit.

## Information architecture
Overview (dashboard, live operations, Beam, alerts) · Credit (applications, queue, automation, policies, QA) ·
Portfolio (contracts, customers, collections, risk, recoveries) · Finance (transactions, reconciliation, commissions,
payouts, reports) · People (merchants, supervisors, underwriters, underwriting supervisors, teams, roles) ·
Devices (registry, enrolment, lock/unlock requests, activity, issues) · Integrations (Upya, Airtel Money, KnoxGuard,
others, webhooks and sync health) · Settings (products and pricing, security, business configuration, audit, technical).

## Requirements by area
- Dashboard: collected, gone live, portfolio health, attention. Filters Today/Yesterday/7d/30d/This month/Custom. Trends,
  credit pipeline, recent contracts, automation status, attention queue. Drill-down on every figure.
- Upya audit: clients, auth, credentials, customer/contract/device/payment sync, webhooks, jobs, adapters, errors, tests;
  production address, auth requirements, validity, permissions, endpoints, network.
- Upya reconciliation (~12 live devices): Tenga only / Upya only / both; persistent external IDs; customers, models, IMEIs,
  contracts, deposits, financed amounts, schedules, status, balances, collections, device status. Exception report: missing
  mappings, balance mismatches, duplicates, unmatched transactions, unverified devices, missing permissions.
- Upya payments: confirmed, pending, failed, reversed, references, delayed/duplicate webhooks, failed sync.
- Integration centre: connection, auth, last sync, counts synced, pending, failed, discrepancies; test connection, sync,
  reconcile, inspect, retry. Plain language; diagnostics for technical admins only.
- Background: webhook verification, idempotency, backoff, rate limits, checkpoints, recovery, scheduled reconciliation.
- Automation: Manual / Shadow / Live; default enabled, Shadow, 70%. Toggle, large %, slider, number field, observed vs
  configured rate, publish, emergency pause, policy version, last modified; presets 0/25/50/70/90/100. No redeploy to switch.
- Credit policy: identity, verified income, cash flow, obligations, affordability, exposure, amount, deposit, documents,
  verified fraud indicators, Tenga repayment history; HQ publishes thresholds and eligible products.
- Risk controls: daily approval limit, daily commitments, per-customer and automated portfolio exposure, eligible products,
  affordability; concurrency-safe; emergency stop affects queued work; every change logged with who/when/why/before/after.
- Credit intelligence: manual vs automated volumes, rates, turnaround, activation, first payment, collections, PAR,
  recoveries, exceptions; drill-down; sample sizes and maturity shown.
- Underwriter: overview → identity and evidence → affordability → additional verification → decision. One task at a time,
  progress, autosaved drafts. Approve / request information / recommend revised financing / refer or decline with reason.
- QA: evidence vs attestation, pass, clarification, coaching, violation, escalation, configurable score; original kept.
- Contract workspace: one page with customer, device, money, schedule, progress, statuses, merchant, decision source, Upya
  status, payment timeline, activation, communications, recoveries, device activity, commission, audit.
- Devices, supervisors, commissions ("How you earn"), finance workspace, Beam: as in the Control Centre directive.
- Investigate why HQ showed zero active contracts while devices were live.
- Tests: Upya auth, mapping, duplicates, reversals, outages, retries; automation at 0/50/70/100%, shadow, referral, policy
  versions, emergency stop, concurrent exposure; commissions; QA; supervisor scope; isolation; device confirmation; 2FA.
  Visual checks at 320/360/390/430/tablet/desktop.
- Deliver: summary, route inventory, screenshots, migrations, test results, Upya evidence, provider blockers (with the exact
  support request), automation configuration, live activation procedure, rollback procedure.

## Design reference (from the owner's images: "just an idea, go above and beyond ... premium is the goal")
Direction to follow, not to trace. Keep Tenga's real logo, not the ones drawn in the images.
- Shell: deep navy sidebar (about #0f1a2b) with the light logo, line icons, 8 items (Overview, Credit, Portfolio, Finance,
  People, Devices, Integrations, Settings); active item is a warm orange-brown tint with a thin orange edge.
- Canvas: warm off-white (about #fdfaf6); white cards, 1px warm border, radius about 12px, almost no shadow.
- Colour: orange for the primary action, the key figure and chart ink. Green/amber/red/blue only in small status pills,
  always with an icon or dot and a word.
- Type: large tight page title with one line under it; key figures 30-44px bold, tabular; labels small and grey.
- Overview: wide "Collections today" card with sparkline and change vs yesterday; three count cards (activated today,
  active, awaiting review); collections trend with labelled last point; credit pipeline bars (submitted, approved,
  activated); "Attention needed" list with chevrons; one strip for automatic underwriting; recent contracts table.
  Period selector and system connection status at top right (green only when really verified).
- Contract workspace: device tile, reference, status, customer, device, then actions (record payment, update device, more);
  one row of figures (value, paid, progress bar, outstanding, daily payment); device status beside Upya status; payment
  timeline beside event timeline.
- Upya: status banner first; Customers/Contracts/Devices/Payments each with a state; Test connection and Reconcile;
  recent sync activity table; plain-language failures; verification checklist; last successful sync.
- Credit automation: huge percentage, slider with ticks, automated/manual split bar, Manual/Shadow/Live segmented control,
  Publish and Pause, policy checks list, automatic vs manual comparison ("Awaiting mature data"), recent decision audit.
- Phone: navy header with title and one line; white sheet with rounded top; "Step 3 of 5" progress; cards for customer,
  product and repayment, evidence, payment commitment; one full-width orange action and one outlined; bottom bar with an
  orange underline. Supervisor: My merchants, Team, Targets, Earnings, Account.
- Not to carry over: working-capital loan, AUC 0.96, automatic declines, and every number, name and date in the images.
