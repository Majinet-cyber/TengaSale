# Tenga master brief — completion checklist

Sources, in priority order (later overrides earlier):
1. `Tenga_Claude_Master_Prompt.md` (2026-12-12)
2. `Tenga_Landing_Claude_Followup.md` + `Tenga_Motion_Reference.html` (landing corrections)
3. `Tenga_Claude_HQ_and_All_Roles.md` (one design across HQ and every role)

Branch `hardening/upya-truth-money-safety`. Render deploys only `feature/tengasale-mvp`, so pushing this branch does not deploy.
Status values: **Passed (local)** · **Failed** · **Blocked externally** · **Not run** · **In progress** · **Not started**.

## Public landing

| Item | Code | Local evidence | Status |
|---|---|---|---|
| Hero: “Phones and power, paid over time.”, equal Explore phones / Explore solar | `templates/website/landing.html` | `website/test_landing_regressions.py` | Passed (local) |
| Why Tenga after hero, brief copy, sourced facts (GSMA 2025/26, World Bank May 2026); salary boxes removed | `landing.html`, `website/views.py` `WHY_FACTS` | regression tests | Passed (local) |
| Solar: no “coming soon” anywhere; live quote enquiry (`solar_quote` category, phone required, optional `TENGA_SOLAR_ENQUIRY_EMAIL` inbox) | `website/forms.py`, `website/views.py`, `landing.html` | `test_solar_quote_goes_to_the_solar_inbox_and_requires_a_phone` | Passed (local) |
| Solar photography | — | No approved solar-kit photo in the repo; cartoon house removed; text-only until one is supplied | **Blocked externally** (needs approved photo + verified packages) |
| Brand row always itel · TECNO · Samsung on light backplates; empty brand → “Ask about itel” | `website/views.py` `_public_brands`, JS `brandEmpty` | rendered test; browser | Passed (local) |
| itel missing — root cause | see below | — | Explained; HQ action needed |
| TECNO Spark 50 upright photo; srcset widths now true | `deals/device_media.py`, `static/img/devices/tecno-spark-50-*.webp` | browser | Passed (local) |
| Phone cards share rows (subgrid), container-based columns, Payments + Final payment rows, no clipping | landing CSS/JS | browser at 860 px: every row top identical, 0 clipped; 320 px: 0 overflow | Passed (local); Cypress spec written, **Not run** (Electron GPU crash in this sandbox) |
| Automatic lock demo (16 s, one pause icon, offscreen stop, sessionStorage pause, reduced motion still) | `partials/paygo_phone.html`, JS “Lock / unlock demo” | full untouched cycle observed: use → reminder → overdue → paying → confirmed → restored; offscreen stop measured | Passed (local) |
| Automatic regional map (World Bank 2024 IT.NET.USER.ZS / EG.ELC.ACCS.ZS, Malawi first, 6.5 s stops, travelling line, bars, hold on select) | `partials/region_map.svg` (Natural Earth outlines from the motion reference), `website/views.py` `MARKETS` | observed Malawi → Zambia with values; select holds | Passed (local) |
| FAQ / disclosures dark in every state, one icon | landing CSS (resets `website.css` light `.faq-item` rules) | regression test | Passed (local) |

### itel root cause
The catalogue only publishes offers that are sellable (`deals/catalog.py` `sellable()`). In the local copy of the data the only itel offer, **itel P80 4+128**, has two different stored cash prices (`cash_price` 770,000 and `default_cash_price` 77,000). `publication_blockers()` returns “Two different cash prices are stored”, so it is withheld from the public site and the brand row lost its itel tab (the row was built from published offers). Fix applied: the brand row is now fixed (itel, TECNO, Samsung) and shows “Ask about itel” when nothing is on sale. **HQ action:** open Products → itel P80, confirm the real cash price and Save & publish. No price was invented. Production data could not be read from this session; A100C and CITY 200 have no records in the local data.

## Staff (earlier briefs)

| Item | Status |
|---|---|
| HQ price editor: drafts on live offers, filtered return, policy-bound deposit | Passed (local) |
| Staff mobile nav (HQ / Merchant / Underwriter four-tab bars), HQ Today glance | Passed (local) |
| Landscape ID capture pipeline (EXIF, shape checks, re-encode, stale-save guard) | Passed (local) — real Android device **Not run** |
| USSD `*384*34#`, SMS outbox | Passed (local); live Pay **Blocked externally** (Upya request-to-pay) |

## All-roles brief (`Tenga_Claude_HQ_and_All_Roles.md`) — added 2026-12-12

| Item | Status |
|---|---|
| Phone-pair visual acceptance at 850–875 px (alignment, no clipping, fixture values) | Passed (local) |
| HQ Home: Collected today → two counts → Needs attention → + Add user | In progress (HQ Today glance done; Add user entry point not started) |
| Add user form (who / what / sign-in / summary), People directory with filters | Not started |
| Role model reconciliation (`HQUserForm` 12 roles vs helpers resolving 5; technician never “Unassigned”/Merchant on edit; blank password keeps hash) | Not started |
| Every role's first screen + handoffs (Merchant Admin, Tech Support, recommerce intake → assessment → repair → QA → inventory, supervisors) | Not started |
| Public shell on Careers, job details, Support, payment entry, sign-in, legal, errors | Not started |
| Screenshot sweep 320–1440 across all routes; role-by-role report | Not started |

## Notes
- Customers do not self-apply in Tenga; applications are started by merchants. “Ask about this phone” carries `?offer=<id>&v=<version>` into the enquiry and the server restates current terms.
- `hq_reconciliation` “mark_reconciled” sets `status="paid"` without verification or allocation — flagged for review, not changed.
- Emajinet wording handoff (do not change Emajinet code here): “Explore smartphone and solar financing with Tenga”, linking to `https://tenga.emajinet.africa/#phones` and `/#solar`.
