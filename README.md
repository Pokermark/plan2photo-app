# Contractor Ops — Phases 1–3

In-house contractor management software, built for our own company first and designed for multiple companies from day one.

**Modules:** Live Job Costing · Field Receipt Capture with **automatic photo OCR** · Crew Timesheets · **Setup screens for jobs, budgets, and crew** · **Logins with roles** · **Change Orders & Subcontracts** · **Installable PWA with offline sync** · Estimate Import · JobTread / QuickBooks exports, all by **CSI MasterFormat division** (01–33). Same API for the web screens, REST clients, and AI assistants (Grok via MCP).

> Status: working local build with SAMPLE data. **Proprietary.** See `LICENSE` (placeholder pending attorney review).

## v8.71.0 - Free try opens the full Plan2Photo app in preview mode (Dec 16, 2026)

- /try now opens the same Plan2Photo app invited accounts use, for a hidden guest login tied to the visitor's device (no account needed): Rendering with every option and paint-brand colors, plan / sketch / PDF upload, Plan from photos, Compare colors, plain-language edits and revisions, and Photo mode with its color picker.
- Free safeguards for guests: every 3D render is made at 960x540 / 12 samples and Photo mode at up to 960 px on the long side; every picture a guest can open is watermarked on the server; download links are served inline and saving is refused; full-resolution finals and custom render requests handled by our team are not part of the free preview.
- Each new preview, including a plan upload or a reference upload, counts toward 20 a day per visitor and the 300-a-day global cap; Compare colors counts each picture it makes. One preview at a time, a short rate limit, and uploads up to 15 MB per request.
- Guest logins and their work are deleted about 24 hours after the guest was created. Guest logins are not shown in the staff account list.
- The notice on /try (banner) and on /try/simple now says visitors can try every feature of the full app.

## v8.70.0 - Free preview transparency notice (Dec 16, 2026)

- The Plan2Photo /try page shows a clear notice near the top and under the "Make my free preview" button in both the 3D scene and photo forms: free previews offer a simpler set of choices than the full app, are lower resolution (960x540 for 3D scenes, up to 960 pixels on the long side for photos; full-resolution 3D finals in the app are 1920x1080), are watermarked, have no download or save button, and are deleted after 24 hours, with a link to the waiting list for release.

## v8.69.0 - Plan2Photo "Try it free" (Dec 16, 2026)

- Plan2Photo has a public page at /try (no account needed). A visitor picks a 3D scene (and an optional color scheme) or uploads a photo of a room or house (virtual staging, remodel or exterior), and gets one preview picture.
- Previews are 960x540 at 12 samples for 3D scenes (below the 1280x720 / 16-sample draft) and 960 px on the long side for photos. A "Plan2Photo(TM) preview" watermark (diagonal repeating text plus a corner badge) is burned into the pixels on the server. Only the watermarked picture is stored or sent; there is no download button, no clean copy and no full-resolution copy, and right-click saving is discouraged.
- Previews are deleted about 24 hours after they are made. Visitors are tracked only as salted hashes of the IP address and a device cookie.
- Limits: 20 previews a day per visitor (per IP and per device), one preview at a time, a short rate limit, and a global daily cap (300 by default). Friendly messages say when to come back, with a link to the waiting list. A hidden honeypot field stops simple bots; uploads are checked for size (10 MB) and type (JPG, PNG, WEBP).
- After each preview: "Love it? Join the waiting list for release and get the full-quality, unwatermarked version first." with a link to the waiting list.
- Counts for Mark: previews, unique visitors, cap hits and average render time per day, shown on the Plan2Photo accounts panel in Contractor Ops Setup.
- Settings (Railway variables on the plan2photo service, all optional): TRY_ENABLED (true), TRY_DAILY_CAP (300), TRY_PER_VISITOR_DAY (20), TRY_WAITLIST_URL (https://plan2photo.com/pricing#waitlist), TRY_PHOTO_ENABLED (true), TRY_HASH_SALT (built-in). Invite-only accounts and closed sign-ups are unchanged.

## v8.68.0 - Compare paint colors (Dec 16, 2026)

- The Rendering tab has a "Compare paint colors" panel under Make Draft. Pick 2 or 3 paint colors for the walls (brand codes or names like "SW 7029 Agreeable Gray", "BM HC-172", "Behr N520-1", or #RRGGBB), with optional trim colors.
- The app drafts the same view in each color at morning, noon and sunset light (the render service's morning, midday and golden hour presets) and shows a labeled grid: rows are the colors, columns are the times of day, and each picture is labeled like "SW 7029 Agreeable Gray, sunset". "Download the grid" saves the whole comparison as one picture.
- "Which way does the front of the house face?" (N, NE, E, SE, S, SW, W, NW or Not sure) adds a sun note to each column, worked out from the real sun path at the job site (or the Mississippi Gulf Coast) for today's date, for example "Sun from the west-southwest, 4 degrees up; sun on the front". The render's own sun still uses the render service's standard light for that time of day, because the service has no sun-direction setting yet.
- Comparisons are drafts only, so they count against the draft limit and never use finals. When a tester's comparison needs more drafts than are left in the 5-hour window, the app says so kindly and offers smaller comparisons that fit (fewer times of day first, then fewer colors) instead of blocking.
- Works on house and storefront outside views (Exterior - Gulf Coast home, Exterior - Commercial building). Other views show a short note.
- A note under the panel and the grid says: "Screen colors are close but not exact. Always check a real paint chip before you buy."
- New endpoints: POST /v1/paint-compare/plan, POST /v1/paint-compare, GET /v1/paint-compare/{group} and GET /v1/paint-compare/{group}/grid.png.

## v8.67.0 - Paint brand colors (Dec 16, 2026)

- Color fields and plain-language render requests accept paint brand colors: "Sherwin-Williams 7029", "SW 7029", "sherwin williams #5705", "SW Agreeable Gray", "Benjamin Moore HC-172", "BM Revere Pewter", "Behr N520-1". The render uses that color's hex.
- The Rendering tab's color fields and Photo mode's color picker have a search box for paint colors. Results show a swatch, the color name and the brand code. A small note says: "Screen colors are close but not exact. Always check a real paint chip."
- The brand label (for example "SW 7029 Agreeable Gray") is kept with the draft's options, so it shows again when the draft is reused.
- An unknown brand color gets a friendly "I couldn't find that color" message instead of a guess.
- The color lists are a static file (backend/assets/paint_colors.json): Sherwin-Williams 1,526, Benjamin Moore 3,907, Behr 4,658. Sources and licenses are in backend/assets/PAINT_COLORS_README.md.

## v8.66.0 - Bid proposal from a leveled bid, bid leveling polish on phones (Dec 16, 2026)

- Bid leveling on phones (up to 759 px wide): the Pick and Sub / supplier columns stay fixed while the quote columns scroll sideways, and a "Scroll sideways for more columns" hint shows above each table.
- Inviting a sub: the invite form has an optional Scope field, so the scope can be set when the sub is invited.
- Spanish: the Bids heading reads "Ofertas" at 760 px (rechecked).
- Bid proposal (owner-facing price) on the Bids tab, built from the leveled bid: each scope uses the picked sub's quote (or the low quote when none is picked, marked as such), plus self-performed line items by CSI division. Add overhead, markup and fee percentages (applied in turn), general conditions, and an optional contingency percentage.
- Mississippi contractor's tax: applied only when the bid is commercial (non-residential) and the pre-tax total is over $10,000. The pre-tax total is multiplied by 1.0362694 and the tax shows as its own line, "MS contractor's tax (3.5%, incl. tax on tax)". Residential bids, and bids with no contract type chosen, get no contractor's tax.
- "Proposal PDF" with Calhoun & Co branding: cover letter, division summary, combined inclusions and exclusions from leveling, alternates, validity days and signature lines.
- Ask AI: bid_proposal reads the proposal; update_bid_proposal proposes changes to the percentages, general conditions, self-performed items, alternates, validity, cover letter and extra inclusions / exclusions, and waits for Confirm. Estimating rights only.

## v8.65.0 - Plan2Photo tester limits become a rolling window, self-serve bonus renders (Dec 16, 2026)

- Tester and Plan2Photo accounts: the monthly render cap is no longer enforced (the monthly_cap column is kept). Each tester now has a rolling window: 6 final renders and 30 drafts, revisions and quick previews in any 5 hours by default. Finals and drafts are counted separately.
- Staff and the owner can change each tester's finals per window, drafts per window and window hours in Render testers.
- When a tester reaches a limit, the message is warm: "Thanks for putting Plan2Photo through its paces! Your next final frees up at 3:42 PM, or tap 'Need more?' for 3 bonus finals and 10 bonus drafts now."
- "Need more?" instantly grants 3 bonus finals and 10 bonus drafts, once per 24 hours per tester. Each grant (tester, time, what was granted) shows in the staff tester view and the summary. No email is sent.
- The usage meter reads "X of 6 finals used in the last 5 hours". The welcome card install tip shows the three-dot menu as a small icon instead of an empty box.

## v8.62.0 - Bid leveling on the Bids tab (Dec 16, 2026)

- Bids tab: each bid has a "Level quotes" view that compares the invited subs' quotes side by side, grouped by CSI MasterFormat division and scope. Each group shows the low quote and the spread (highest minus lowest quote), and each sub's status, quote, amount over the low quote, inclusions and exclusions. Pick one sub per scope; picking one unpicks the others in that group. Totals show the sum of low quotes and the sum with picked subs.
- "Bid leveling sheet" PDF with Calhoun & Co branding (landscape), same comparison.
- Ask AI: bid_leveling reads the comparison; update_bid_leveling proposes scope, inclusions, exclusions or the picked sub and waits for Confirm. Estimating rights only.
- Spanish: the Bids tab and the leveling view are translated. Checked at phone width (390 px) and at 480-760 px: no page overflow.
- README: added entries for 8.57.0, 8.59.0 and 8.60.0.

## v8.60.0 - Timesheets layout on tablets, Spanish on the time clock and Field app, steadier logo tests (Dec 16, 2026)

- Timesheets: on tablets (about 760-1100 px wide) the Time Clock card and the right-hand panels ran off the right edge, because the crew pin table (min-width 520 px) kept the left column wide. The two columns can now shrink, and the pin table scrolls inside its own box. The Crew Map is kept within its panel on phone and desktop.
- Spanish: example text inside text boxes (textarea placeholders) is now translated, including the Field app daily log, note, clock-location excuse and Ask boxes. The Crew Map note ("0 on the clock ...") is now fully in Spanish, plus "Showing your own punches." and "outside a geofence".
- Tests: the Calhoun logo browser tests wait for the page instead of fixed delays, use their own Chrome profile, and retry once if Chrome fails to start.

## v8.59.0 - Staff-only Plan2Photo invites in Contractor Ops (Dec 16, 2026)

- Staff can invite people to Plan2Photo from Contractor Ops: email, tester or customer, and a monthly cap, confirmed before it is sent. The one-time set-password link is shown to staff (it is not emailed).
- Plan2Photo account list for staff, with deactivate and new-link actions.
- Server-to-server routes are guarded by PLAN2PHOTO_INTERNAL_SECRET. Plan2Photo health reports its app name.

## v8.57.0 - Plan2Photo app mode (Dec 16, 2026)

- Plan2Photo runs as a separate service (app mode, all off unless APP_MODE=plan2photo), built on 8.56.0.
- Public sign-ups are closed by default (invite-only until Mark decides); the sign-in page hides the Create an account link while sign-ups are closed.
- Customer accounts are labelled Customer, and staff get an account list.

## v8.56.0 - Bids, and pay-rate changes from Ask AI (Dec 16, 2026)

- New Bids tab (estimating rights): each bid has the project, owner / GC, due date and time (Central), linked estimate and amount, the subs invited (invited, bidding, declined, quote received with amount) and the outcome (pending, won, lost, no-bid). Bids due within 72 hours are highlighted, past-due ones flagged. A won bid offers 'Turn into a job' - through its estimate when one is linked (budget lines and MS tax by contract type), otherwise a new job with the chosen job number and commercial / residential type.
- Ask AI: list_bids, create_bid, update_bid, add_bid_invite, update_bid_invite, convert_bid_to_job (confirm cards).
- Ask AI: change_pay_rate - the card shows the old rate, the new rate and the effective date and runs only after Confirm; payroll-setup rights only (owner, bookkeeper); every change is written to the audit trail (payroll.rate_change). SSNs, tax settings and bank details stay on the Payroll setup screen. Future-dated changes are not supported yet.

## v8.55.0 - Contract type required, staff-only API docs, more Ask AI office tools (Dec 16, 2026)

- Estimates: the contract type (commercial or residential) must be chosen - a blank type is never treated as commercial. New estimates can't be saved without one; an imported estimate without a type is kept but shows no tax and can't be approved, turned into a proposal PDF or converted to a job until a type is chosen. The Estimating screen no longer pre-selects Commercial.
- /docs, /redoc and /openapi.json now need an office staff sign-in (owner, PM, bookkeeper, superintendent) or the API key.
- Ask AI: record_customer_payment (payments and deposits on a sent invoice, partial payments allowed; the card shows the invoice net, received to date, this payment and the balance after; posts Dr cash / Cr AR; the invoice is marked paid at $0) and list_invoice_payments. AR aging subtracts partial payments.
- Ask AI: list_bill_review_rows and post_reviewed_bills (bills / receipts read from photos, posted after Confirm; incomplete rows are refused).
- Ask AI: request_lien_waiver and log_compliance_doc (the file itself is still attached on the Compliance screen).
- Ask AI: create / update RFIs, submittals and punch items.
- Every change is a preview card that runs only after Confirm, with the same permissions and validations as the screens.
- Timesheets crew map is clipped to its box on every browser (max-width, contain: paint).

## v8.54.0 - Ask AI office tools: schedules, compliance, vendors (Dec 16, 2026)

Ask AI can now read and change job schedules (list_schedule, add_schedule_task, update_schedule_task), report subcontractor compliance (subs on payment hold, expired or expiring COIs / W-9s / MS licenses, pending lien waivers - read only) and add vendors (create_vendor; the tax ID is never taken in chat - it goes on the Vendors & 1099s screen). Every change is a preview card that runs only after Confirm, with the same permissions, validations and audit trail as the screens. The assistant task list shows the new coverage. Tests: tests/test_v854_ai_office_tools.py.

## v8.29.1 - Render edits in plain words (Dec 15, 2026)

Under a draft rendering (or in Ask AI), type changes in English or Spanish - several at once - and tap Preview changes: the card lists every change plus Mark's standing render rules (muhly about 2/3 buried, furniture on the deck, matte pool edges, no string lights, chaises face the pool, 1280x720 drafts). Confirm makes a new draft revision; "Go back to this draft" brings back any earlier one. What can change is read from the render service at run time (GET /v1/edit/manifest, arch-render-plugin v0.15.0) and the edit runs there (POST /v1/scenes/edit). Model / generator rebuilds are listed as not possible - Chief of Staff handles those. Details: docs/CHANGELOG-v8.29.1.md.

## v8.28.0 - Ask AI does the whole program (Dec 15, 2026)

PO change-order log (calculated committed cost), one-tap bank fee/interest entry from an imported statement, 941 / W-2 / MS 89-140 worksheet PDFs, 90% / 100% budget alerts (incl. committed), the Calhoun Field daily log (offline), and Spanish for GL / CSI labels. Ask AI can now do every task through the same permission-checked services: every change is a preview card plus Confirm, voids need two confirmations, nothing is deleted, and every action is logged (Setup > Assistant activity). Knowledge base in backend/knowledge/ (regenerate with `python -m backend.knowledge.build`). Details: docs/CHANGELOG-v8.28.0.md.

## Rules built in
| Rule | Where |
|---|---|
| Cost codes are **CSI MasterFormat divisions only** (01–14, 21–23, 25–28, 31–33), seeded per company. Inputs like `9`, `09 Finishes`, `09 29 00` normalize to `09`. | `backend/services/csi.py` |
| **MS contractor's tax** applies only to **commercial contracts over $10,000**: pre-tax total × **1.0362694** (3.5% including tax on the tax). Commercial ≤ $10,000 and all residential jobs = $0.00. Recalculated automatically whenever contract amount or project type changes. | `backend/services/tax.py` |
| **Multi-company:** every core table has `company_id`. Each request is scoped by `X-Company-Id`, and other companies' records come back as 404. | `backend/models.py` |
| **Audit log:** every create, approve, or flag records who did it and from where (web, API, MCP, seed). | `GET /v1/audit-log` |

## Layout
```
backend/
  database.py  models.py  schemas.py  seed.py  auth.py   <- auth.py: logins, sessions, role permissions
  services/  tax.py  csi.py  costing.py  ocr.py  operations.py  contracts.py  ai_assistant.py   <- shared service layer (API + MCP)
  integrations/  jobtread.py  quickbooks.py  estimate_import.py
  api/main.py                                            <- FastAPI app (REST + serves frontend/)
frontend/  index.html  styles.css  app.js  setup.js  cos_subs.js  offline.js  ai_drawer.js   <- mobile-first vanilla UI, no build step
           manifest.webmanifest  sw.js  icons/                  <- PWA (installable, offline shell + queue)
           tabbar.js                                            <- phone bottom tab bar: 4 most-used tabs + More (v8.12.0)
           field.html  field.css  field.js  field_i18n.js       <- the Calhoun Field app for crews at /field (v8.12.0)
           field-sw.js  field.webmanifest  icons/field-*.png    <- its own service worker, manifest and icon
mcp_server/server.py                                     <- MCP server (stdio + Streamable HTTP)
tests/                                                   <- pytest suite
examples/  estimate-sample.json  estimate-sample.csv  mcp-client-config.json
docs/screenshots/   (login-desktop, field-role-mobile, field-offline-sync-mobile, cos-subs-desktop, dashboard-desktop, receipts, receipts-ocr-mobile, timesheets, tools, setup-desktop, ask-ai-owner-desktop, ask-ai-field-mobile)
```

## Run it locally
```bash
cd /workspace/contractor-ops-app
sudo apt-get install -y tesseract-ocr            # local OCR engine (Docker image includes it)
uv venv .venv && uv pip install --python .venv/bin/python -r requirements-dev.txt   # or: python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m backend.seed                       # load SAMPLE data (2 Gulf Coast jobs)
.venv/bin/uvicorn backend.api.main:app --host 0.0.0.0 --port 8000
# Web UI:   http://localhost:8000/        API docs: http://localhost:8000/docs
```
Sign in with a demo login (below), for example `owner@demo.local» / `Demo-Owner-2026».
Start fresh with real jobs (this wipes the SAMPLE data):
```bash
.venv/bin/python -m backend.seed --reset-empty --company-name "Your Company LLC" --owner-email you@yourco.com
```
This prints a generated owner password. Sign in with it, then add your crew and logins under Setup.
The seeder refuses to wipe a database that has non-sample jobs unless you pass `--force`.

Configuration lives in `.env.example`: database URL (SQLite by default, Postgres-ready), data/receipt-photo folder, optional API key, and default company.

**Docker:** `docker compose up --build` starts the API/UI on :8000 and the MCP HTTP server on :8766, with a shared `ops-data` volume. *(Not tested yet: this box has no Docker.)*

## REST API (all under `/v1`; sign-in session or `X-API-Key`)
| Endpoint | Purpose |
|---|---|
| `GET /health` | health check (open) |
| `GET/POST /v1/companies` | companies (new company gets CSI divisions automatically) |
| `GET /v1/cost-codes` | CSI MasterFormat divisions |
| `GET/POST /v1/employees`, `PATCH /v1/employees/{id}` | crew: role, burdened rate, OT multiplier (default 1.5) |
| `GET/POST /v1/jobs`, `GET/PATCH /v1/jobs/{id}`, `GET /v1/jobs/overview` | jobs (tax auto-calculated) |
| `GET/POST /v1/jobs/{id}/budget-lines`, `PATCH/DELETE /v1/jobs/{id}/budget-lines/{line_id}` | CSI budget lines |
| `GET /v1/jobs/{id}/costing` | live budget vs actual per division with alerts |
| `POST /v1/jobs/{id}/import-estimate` | JSON, CSV body, or file upload; `mode=replace/append`, `set_contract_from_total`, `contract_amount` |
| `GET/POST /v1/receipts` (multipart + photo), `GET /v1/receipts/{id}/file` | field receipts |
| `POST /v1/receipts/scan` (multipart `file`) | OCR a receipt photo and return suggested fields. Saves nothing. |
| `POST/PATCH /v1/receipts/{id}/status` | approve / flag / back to pending |
| `GET/POST /v1/timesheets`, `POST/PATCH /v1/timesheets/{id}/status` | crew hours |
| `GET /v1/approvals/pending` | combined approval queue |
| `GET/POST /v1/tax/ms-contractors` | tax calculator |
| `GET /v1/exports/jobtread/{job_id}?format=csv/json&include_pending=` | JobTread budget vs actual |
| `GET /v1/integrations/jobtread/status` | JobTread connection (org, grant user, last sync) - never the key |
| `POST /v1/integrations/jobtread/preview` | Owner: read JobTread, show what a sync would import (nothing saved) |
| `POST /v1/integrations/jobtread/sync` | Owner: idempotent read-only import of jobs, vendors/customers, budgets, approved vendor bills |
| `GET /v1/exports/quickbooks/{job_id}?kind=expenses/timesheets` | QuickBooks-ready CSV |
| `GET /v1/audit-log` | audit trail |

**Costing conventions:** actual = approved + pending, so field submissions show up live; approved-only numbers are also returned. Flagged items are left out until resolved. Alerts: **ok** under 85%, **warning** 85–100%, **over_budget** over 100% (or spending on a division with no budget). Labor = regular hrs × burdened rate + OT hrs × rate × OT multiplier. The rate is saved with each entry, so a later raise doesn't change past costs. Exports use **approved items only** unless `include_pending=true`.

## MCP server (Grok or any MCP client)
Tools: `scan_receipt_photo` (local file path; `log_receipt` accepts `attach_file_path`), `list_jobs`, `get_job_costing`, `log_receipt`, `approve_receipt`, `log_timesheet`, `approve_timesheet`, `list_pending_approvals`, `list_cost_codes_and_crew`, `calculate_ms_contractors_tax`, `import_estimate`, `export_jobtread_report`, `export_quickbooks_csv`.
```bash
.venv/bin/python -m mcp_server.server                       # stdio (Grok / Cursor / other MCP clients)
.venv/bin/python -m mcp_server.server --http --port 8766    # Streamable HTTP -> http://HOST:8766/mcp
```
For a stdio client config, see `examples/mcp-client-config.json`. It must point at the same database as the API. Set `CONTRACTOR_OPS_MCP_ACTOR=Grok` so the audit log shows which assistant acted. Before exposing the HTTP transport beyond this machine, put it behind auth or a VPN.

## Receipt photo OCR (Phase 2)
- **Engine:** Tesseract 5 runs locally through `pytesseract` and Pillow. No API key is needed, and photos never leave the server. The image is rotated upright, converted to grayscale, resized, contrast-boosted, and sharpened. Up to three Tesseract page modes are tried, and the most complete read is kept.
- **`POST /v1/receipts/scan`** returns `vendor`, `receipt_date` (YYYY-MM-DD), `amount`, `subtotal`, `tax`, `description`, `line_items`, `suggested_csi_code`, `suggested_csi_name`, `csi_matched_keywords`, `confidence` (high/medium/low), `warnings`, `raw_text`, and `engine`. For the amount, it prefers Grand Total / Amount Due / Total over Subtotal or Tax, and it checks that subtotal + tax = total.
- **CSI suggestion:** keyword scoring on the item lines and vendor name, for example lumber/plywood/SYP/2x4 → 06, concrete/rebar → 03, drywall/paint/tile → 09, PEX/PVC/fittings → 22, Romex/breakers/EMT → 26, ductwork → 23, shingles/underlayment → 07, and fuel/rentals/tools → 01. If nothing matches, it uses 01.
- **Optional vision LLM:** set `CONTRACTOR_OPS_VISION_PROVIDER` (`openai` or `xai`), plus `CONTRACTOR_OPS_VISION_API_KEY` and `CONTRACTOR_OPS_VISION_MODEL`. If that call fails for any reason, the scan falls back to Tesseract and adds a warning. *The vision path is tested only with a mocked HTTP call so far. Test it once with a real key.*
- **In the app:** on the Receipts tab, snap or pick a photo. A thumbnail appears, "Scanning receipt…" shows while it reads, and then the Vendor, Amount, Date, Description, and CSI Division fields fill in. They are highlighted with an "Auto-filled from photo — verify before submitting" badge. Edit anything, then tap Submit; the photo is attached to the receipt.
- **Limits:** PDFs and iPhone HEIC files are not scanned. Use JPG/PNG/WEBP (Safari usually sends JPEG from the camera). Results are suggestions. Crumpled, faded, or thermal-paper photos will read worse than the test receipt.
- Test fixture: `tests/fixtures/gulf_coast_lumber_receipt.png`, regenerated with `tests/fixtures/make_receipt.py`.

## Setup tab (Phase 2)
- **Jobs & Budgets:** create a job with a Commercial/Residential toggle and a live MS contractor's tax preview (× 1.0362694 for commercial over $10,000; $0.00 otherwise). You can edit any job's number, name, client, location, type, contract amount, status, and JobTread ID. You can also add, edit, or delete CSI MasterFormat budget lines inline, with a running budget total and the margin against the pre-tax contract.
- **Crew & Burdened Rates:** add crew members (role, burdened rate, and OT multiplier, default 1.5). You can edit name, role, rate, and multiplier, and switch someone between active and inactive. **Rate changes affect new timesheets only.** Each entry keeps the rate and multiplier from when it was logged (tested). Inactive crew are hidden from timesheet entry and can't log new hours.
- Everything goes through the same REST endpoints, scoped to the company and recorded in the audit log with before/after values.

## Logins & roles (Phase 3)
Everyone signs in with an email and password. Passwords are stored as salted **scrypt** hashes. The session is a random token in an **HTTP-only, SameSite=Lax cookie** (`co_session`), or `Authorization: Bearer <token>` for scripts. Only a SHA-256 of the token is stored, and sign-out revokes it on the server. Five failed sign-ins in 10 minutes lock that email for 10 minutes (HTTP 429).

- `CONTRACTOR_OPS_AUTH_REQUIRED=true` is the default. Set it to `false` only on a dev laptop: requests then act as the owner with no login (ignored when an API key is set).
- **Automation / MCP:** `CONTRACTOR_OPS_API_KEY` still works (`X-API-Key` or Bearer). It acts as **owner** and picks the company with `X-Company-Id`. The MCP server talks to the database directly as a **trusted back-office service** with owner-level access, so only connect it for the owner or office.
- Endpoints: `POST /v1/auth/login`, `POST /v1/auth/logout`, `GET /v1/auth/me` (role and permission list), `GET /v1/auth/config` (public: shows demo logins), and `GET/POST /v1/auth/users` plus `PATCH /v1/auth/users/{id}` (owner/PM). There is also a **User Logins & Roles** panel on the Setup tab.
- A login belongs to one company. Sending another company's `X-Company-Id` returns 403. A signed-in person's name is always used on approvals, so it can't be spoofed with `X-Actor`.
- **First real login:** `python -m backend.seed --reset-empty --company-name "Your Co LLC" --owner-email you@yourco.com` prints a generated password. You can also run `python -m backend.auth create-user --email you@yourco.com --role owner`.

**Demo logins (SAMPLE data only, shown on the sign-in screen until the password is changed; turn off with `CONTRACTOR_OPS_SHOW_DEMO_LOGINS=false`):**

| Role | Email | Password | Linked crew member |
|---|---|---|---|
| Owner | owner@demo.local | Demo-Owner-2026 | Dana Whitfield |
| Project Manager | pm@demo.local | Demo-PM-2026 | Mike Broussard |
| Bookkeeper | bookkeeper@demo.local | Demo-Books-2026 | Karen Pierce |
| Superintendent | super@demo.local | Demo-Super-2026 | Ray Thibodeaux |
| Field | field@demo.local | Demo-Field-2026 | Luis Ortega |

**Role matrix** (enforced by the API; the web app hides what a role can't use):

| Can… | Owner | PM | Bookkeeper | Super | Field |
|---|:-:|:-:|:-:|:-:|:-:|
| Job costing with contract, revised contract, change orders, projected GP | ✓ | ✓ | ✓ (read) | – | – |
| Budgets, actuals and hours by division (no contract $ or margins) | ✓ | ✓ | ✓ | ✓ | – |
| Create/edit jobs, budget lines, import estimates | ✓ | ✓ | – | – | – |
| See employees and burdened pay rates (`/v1/employees`) | ✓ | ✓ | ✓ | – (names only via `/v1/crew`) | – |
| Manage crew and rates; manage user logins | ✓ | ✓ (not owner logins) | – | – | – |
| Submit receipts | ✓ | ✓ | ✓ | ✓ | own only |
| See receipts | all | all | all | all | own only |
| Approve or flag receipts | ✓ | ✓ | ✓ | – | – |
| Log hours | anyone | anyone | – | anyone | self only |
| See $ labor cost and rate snapshots on time entries | ✓ | ✓ | ✓ | – | – |
| Approve timesheets | ✓ | ✓ | – | – | – |
| Change orders: view | ✓ | ✓ | ✓ | – | – |
| Change orders: create, submit, approve, reject | ✓ | ✓ | – | – | – |
| Subcontracts and draws: view | ✓ | ✓ | ✓ | ✓ | – |
| Create sub POs | ✓ | ✓ | – | – | – |
| Log sub draws | ✓ | ✓ | ✓ | ✓ | – |
| Approve, flag, or mark paid sub draws | ✓ | ✓ | ✓ | – | – |
| JobTread / QuickBooks exports, approval queue | ✓ | ✓ | ✓ | – | – |
| Audit log | ✓ | ✓ | – | – | – |

Field users get **403** on `/v1/jobs/{id}/costing`, `/v1/employees`, `/v1/exports/*`, `/v1/change-orders`, `/v1/subcontracts` and `/v1/receipts/{id}/status`. They see only the Receipts and Timesheets tabs. The superintendent's division totals still include aggregated labor dollars, but never individual rates.

## Change orders & subcontracts (Phase 3)
**Change orders** (COs & Subs tab, or `/v1/change-orders`): CO-001, CO-002… are numbered per job. Each CO has a title, description, optional CSI division, a **pre-tax amount** (negative = deductive), and an optional **budget adjustment**.
- Flow: **draft → submitted → approved / rejected**. A draft can be approved directly. Approved and rejected COs are locked.
- **Revised contract = original pre-tax + approved COs.** MS contractor's tax is recalculated on the revised total: commercial over $10,000 uses × 1.0362694, and residential is always $0. Each CO's tax is the **difference** that CO makes, and it is frozen at approval, so original tax + every CO's tax delta = revised tax, to the penny. Crossing the $10,000 line makes the whole revised contract taxable (or untaxable).
  - Example (sample Biloxi job): $486,500 + $18,500 − $4,200 = $500,800, with tax $17,645.06 + $670.99 − $152.33 = **$18,163.72**.
- While you type, a live preview (`GET /v1/change-orders/preview`) shows the tax impact and the revised contract.
- On approval, a budget adjustment adds a budget line (`source=change_order`, "CO-001: title") to that division, so the revised budget shows on the dashboard.

**Subcontracts / sub POs:** job, CSI division, sub name, scope, contract amount, and **retainage %**. The default is 10% on commercial jobs and 0% on residential, and you can change it.

**Draws / pay apps** are numbered per subcontract. Retainage held = gross × retainage %, rounded to the cent, and net payable = gross − retainage. A draw that would bill more than the subcontract is refused (issue a sub change order first).
- Flow: pending → approved → paid, or flagged. Paid draws are locked.
- **Costing:** `actual_subs` (approved + paid, plus pending), at **gross**, by CSI division. `total_actual` = materials + labor + subs.
- `sub_committed`, `sub_unbilled` and **`projected_cost`** (actual + unbilled commitments) each get their own projected alert.
- The dashboard shows **Original + Approved COs = Revised Contract**, plus a Subs column and the PO committed amount.
- The JobTread export adds an "Actual Subs" column. QuickBooks adds `kind=sub_draws` (vendor bills with retainage).
- MCP tools: `list_change_orders`, `create_change_order`, `approve_change_order`, `list_subcontracts`, `create_subcontract`, `log_subcontractor_draw`, `approve_subcontractor_draw`.

## Install on a phone & offline use (Phase 3)
The web app is an installable PWA. It has `/manifest.webmanifest`, `/sw.js` (served with `Service-Worker-Allowed: /`), and icons.
- **iPhone (Safari):** open the app URL, tap **Share → Add to Home Screen → Add**, then open "ContractorOps" from the home screen.
- **Android (Chrome):** open the URL, tap **⋮ → Install app** (or **Add to Home screen**).
- **Offline:** the app shell and read-only lists (jobs, cost codes, crew/employees, your login) are cached. Receipts (with the photo) and hours entered with no signal go into an on-device **IndexedDB `offline_queue`**. The top bar shows **Offline**, and a **"Pending offline sync (N)" banner** has a **Sync Now** button.
  - When the phone comes back **online**, the queue sends automatically and the screen refreshes. An entry the server rejects (for example, a job that was closed) stays in the banner with the reason and a Discard button.
- **Service workers and install need HTTPS** (or `localhost`). Put the app behind HTTPS (for example Caddy, Cloudflare Tunnel, or Tailscale HTTPS) before phones use it. The session cookie is marked `Secure` automatically on HTTPS (`CONTRACTOR_OPS_COOKIE_SECURE` overrides this).
- You need to be signed in before going offline. Entries are sent under the login that's signed in when they sync.

## Ask AI button (Phase 4)
Every signed-in person gets an **Ask AI** button in the top bar. It opens a slide-over drawer (right side on desktop, full screen on a phone) where they chat with **Grok (xAI)**, the only AI provider since v8.26.1, about their jobs. Nobody types a key: the company keys live once in Railway.

| Provider | Railway variable (Variables tab) | Optional model variable (default) |
|---|---|---|
| Grok (xAI) | `XAI_API_KEY` | `XAI_MODEL` (`grok-4.3`) |

Add it, let Railway redeploy, and the drawer shows Grok as **(Ready)**. With no key the drawer shows a setup banner naming the variable. If Grok retires a model name, set the matching `*_MODEL` variable.

**The server decides what each role can do** (`backend/services/ai_assistant.py`, using the same permissions as `backend/auth.py`). The model is only sent its role's tools, and every tool call is re-checked on the server, so a made-up tool name from the model is refused.

| Role | Ask AI tools |
|---|---|
| Owner / PM | jobs, job costing, CSI + crew (with rates), pending approvals, MS tax, log receipt / hours, change orders (list, create), subcontracts (list, create), log sub draw, plus confirm-gated approvals |
| Bookkeeper | jobs, job costing, pending approvals, MS tax, list change orders / subcontracts, confirm-gated receipt approval and sub-draw status |
| Superintendent | jobs and costing **without** contract values / margins, CSI + crew names (no pay rates), log receipt / hours, list subcontracts, log sub draw |
| Field | job names, CSI divisions, own receipts and hours, log receipt / hours as themselves. No costing, rates, change orders, subcontracts or approvals |

**One-tap confirmation:** approving a receipt, timesheet or change order, or changing a sub-draw status, is never done by the AI directly. The assistant proposes it and the drawer shows a **Confirm / Cancel** card. The proposal is stored on the server for 15 minutes, tied to that user and company. `POST /v1/ai/confirm` only runs it for the same person, re-checks their permission, and records it in the audit log as channel `ai`, actor `<name> via Grok (xAI)`. Logging receipts and hours, and creating change orders or subcontracts, run immediately (still audited as channel `ai`; receipts and hours still land as pending for approval).

Endpoints (sign-in session or API key): `GET /v1/ai/providers`, `POST /v1/ai/chat` (`{provider, messages, job_id?}`), `POST /v1/ai/confirm` (`{action_id, approve}`). Up to 6 tool rounds per question; 60 questions per person per hour (`CONTRACTOR_OPS_AI_MAX_PER_HOUR`). Calls use only Python's standard library (no new dependency). Chat text goes to the provider you pick. Chat history is kept only in the open browser tab.

## Time clock + plain-English auto-CSI (Phase 5)

- **Auto-CSI** (`POST /v1/csi/classify`, any signed-in role): type what you are doing in English, Spanish or Spanglish
  ("framing interior walls", "enmarcando paredes", "colando la losa") and the app picks the CSI MasterFormat division.
  Rules run first (instant, offline-capable, accents ignored). Only when the rules are unsure and an AI key is set
  (`XAI_API_KEY`) is the provider asked (8 s timeout; any error falls back to the rules).
  `csi_code` is now optional on `POST /v1/receipts` and `POST /v1/timesheets`; owner/PM/bookkeeper can override it
  when approving (`csi_code` in the status payload, recorded in the audit log).
- **Time clock** (`/v1/timeclock/active|clock-in|clock-out|punches`): crew tap Clock In / Clock Out on their phone, optional GPS
  (6 s timeout, works without it). Clock-out creates a pending timesheet (burdened rate snapshot taken then; hours = elapsed minus break).
  Field users only ever see their own punches and never any pay data. Offline taps are stored with the exact device time and sync on reconnect.
  Office roles see GPS pins (Google Maps links) next to clocked-in timesheets in the approval queue.
- Ask AI: `list_active_time_punches` ("Who is clocked in right now?") for owner / PM / superintendent / bookkeeper (no GPS sent to the AI provider).
- Overtime is not auto-split by the clock: all clocked hours land as regular hours; the office adjusts overtime when approving payroll.

## Team Chat (Phase 6)

- **Team Chat tab** (every role, including field; needs a personal login): a **Company \u2014 All Hands** channel, one **Job** channel per active job
  (everyone can read and post), and private **Direct Messages** (`+ New DM`). Unread counts show on the tab badge and each channel.
- **Direct messages are private**: only the two people can read, post, open photos or translate - not even the owner.
- **Jobsite photos**: attach or take a photo (JPEG / PNG / WebP / GIF, max 5 MB). Photos are stored **in the database** (PostgreSQL on Railway),
  so they survive redeploys, and are served at `GET /v1/chat/messages/{id}/attachment` with the same access rules as the channel.
- **EN / ES translate**: one tap under a message. Uses `XAI_API_KEY` (Grok `grok-4.3`);
  the translation is saved on the message so it is only paid for once. Without a key the endpoint answers 503 with setup help.
  Limit: 120 translations per person per hour (`CONTRACTOR_OPS_CHAT_TRANSLATE_MAX_PER_HOUR`).
- Endpoints: `GET /v1/chat/channels`, `GET /v1/chat/unread`, `POST /v1/chat/dm`, `GET|POST /v1/chat/channels/{id}/messages` (JSON or multipart; `after_id` for polling),
  `GET /v1/chat/messages/{id}/attachment`, `POST /v1/chat/messages/{id}/translate`. The app polls every 5 s while the chat tab is open and refreshes the unread badge about every 18 s (paused when the phone screen/tab is hidden).
- Tables `chat_channels`, `chat_messages`, `chat_read_states` are created automatically on startup (PostgreSQL and SQLite).

## Jobsite geofence + Crew Map (Phase 7)

- **Geofence per job**: under Setup, Edit Job (or New Job) set the site latitude / longitude and radius (50 ft to 10 miles, default 500 ft). Standing on the jobsite? Tap **Use My Current Location**.
  API: `site_lat`, `site_lng`, `geofence_radius_ft` on `POST /v1/jobs` and `PATCH /v1/jobs/{id}` (send `site_lat` and `site_lng` both `null` to remove it).
- **Clock-in / clock-out are never blocked.** Each punch records its distance from the job site (exact Haversine, in feet) and a status: `inside`, `outside`,
  `no_geofence` (job has no site yet) or `no_gps` (the phone sent no location). Approvers see green **Inside geofence**, red **Outside geofence \u00b7 1,840 ft** (or `0.8 mi`) and amber **No GPS** badges
  in the approval queue, the time clock and the Crew Map. Existing punches from before Phase 7 simply have no geofence data.
- **Crew Map** (Timesheets tab; owner, PM, bookkeeper, superintendent): Leaflet + OpenStreetMap (no API key), blue geofence circles per job, green / red pins for crew on the clock and the last 12 h to 7 days of punches,
  popups with name, job, time and distance, a Refresh button and a pin table that still works offline. Field users never see other people's locations (`GET /v1/timeclock/map` returns only their own punches).
- **Safe database upgrade**: on startup the app adds the new columns to existing `jobs` and `time_punches` tables (PostgreSQL `ADD COLUMN IF NOT EXISTS`, SQLite `PRAGMA table_info` check), backfills the 500 ft default, and is safe to run on every start or from several instances at once (`backend/database.py: run_startup_migrations`). Add future columns to `STARTUP_COLUMNS` there.

## Invite links + Subcontractor portal (Phase 8)

- **Invite links (Settings > Users > Create Invite Link):** owner/PM (users.manage) creates a one-time link for any role. The person opens `/?invite=...`, sees "Welcome — Set Your Password", picks a password and is signed in exactly like /login. Links last 7 days, work once, and only the SHA-256 of the token is stored. A new link for the same email supersedes older unused ones; open links can be revoked.
- **Reset Link:** per-user button makes a one-time password-reset link; using it signs that user out everywhere. Only an owner can invite or reset an owner. Field invites must be linked to a crew member.
- **Subcontractor role:** outside portal only (My Jobs & Documents + Team Chat). Sees assigned jobs' name, code, city, state and status — never contract values, budgets, costs, pay rates or other subs' paperwork. start_date/target_end_date are returned as null (jobs have no date fields yet).
- **Uploads:** subs upload COI, W-9, invoice/pay app, progress photo or other (PDF/JPEG/PNG/WebP, magic-byte checked, max 10 MB) to assigned jobs; they see only their own uploads. Office users with subs.view (owner, PM, bookkeeper, superintendent) see them under "Subcontractor Uploads" on the job dashboard.
- **Chat:** subs get no All-Hands channel, only channels for assigned jobs, and DMs only with owner/PM/superintendent.
- **Hard boundary:** a router guard returns 403 to subcontractors on every /v1 path outside /v1/subportal/, /v1/chat/ and /v1/sub-docs/ (tests walk every route).
- Endpoints: POST/GET /v1/auth/invites, DELETE /v1/auth/invites/{id}, GET /v1/auth/invite-info (public), POST /v1/auth/accept-invite (public), GET /v1/subcontractors, POST /v1/subcontractors/{user_id}/jobs, DELETE /v1/subcontractors/{user_id}/jobs/{job_id}, GET /v1/jobs/{job_id}/sub-docs, GET /v1/sub-docs/{id}/file, GET /v1/subportal/jobs, GET/POST /v1/subportal/jobs/{job_id}/docs.
- Set CONTRACTOR_OPS_PUBLIC_URL to force the host used in links (otherwise taken from the request's forwarded headers).
- Startup migration creates the three new tables and widens the user_accounts role CHECK to allow subcontractor (PostgreSQL and SQLite).

## Tests
```bash
.venv/bin/python -m pytest
```
Covers Phase 3: scrypt hashing, login/logout/me, cookie flags, bearer tokens and revocation, lockout, API-key service access, company lock, RBAC 403s and field stripping for field, superintendent and bookkeeper users, user management, the CO lifecycle and penny-exact MS tax (commercial, residential, $10k threshold, deductive), subs/draws/retainage, the costing rollup, exports, PWA endpoints, the new MCP tools, and the column migration. Earlier phases: OCR on the sample lumber receipt and a generated electrical receipt, CSI keyword mapping, total/date/vendor parsing, the vision fallback and a mocked vision call, editing and deleting budget lines, job and crew setup, rate-snapshot preservation, MCP `scan_receipt_photo`, multi-company isolation, exact MS tax math, CSI seeding and normalization, receipt upload → approve/flag → live costing, regular + OT burdened labor, estimate import (JSON/CSV/file), JobTread/QuickBooks exports, the web UI, every REST endpoint, API-key auth, and the MCP server (in-process, a real stdio subprocess, and the HTTP app).

## Not verified yet
- **JobTread and QuickBooks column layouts** are clean, generic formats. They have not been checked against JobTread's import templates or API schema, or against your QuickBooks import mapping. Do one test import first. `JobTreadClient` is a stub that builds the payload but makes no network calls (it needs `JOBTREAD_API_KEY`).
- SAMPLE employees, rates, vendors, and amounts are illustrative, not market pricing.
- OCR has been tested only on synthetic receipt images. Check it with real phone photos from the field.
- **Auth hardening still to do before going off-box:** only HTTPS + SameSite=Lax cookies protect against CSRF today (no CSRF token), and the login lockout lives in memory (it resets on restart and isn't shared across workers). There is no password-reset email, so an owner or PM resets passwords in Setup.
- **Schema changes** use a small built-in "add missing nullable columns" step on startup (no Alembic yet). Back up `data/` before upgrading real data.
- **Offline sync** was tested in headless Chrome (offline → queued → back online → posted). Test it once on a real iPhone/Android over HTTPS. iOS can clear site storage for PWAs that go unused for weeks.


## Phase 9 (v7.1.0): live read-only JobTread sync

Set `JOBTREAD_GRANT_KEY` (JobTread > Settings > API > Grants; `JOBTREAD_API_KEY` still works) and optionally
`JOBTREAD_ORG_ID`. Owners get **Setup > Integrations - JobTread Sync** with *Preview Sync* and *Sync from JobTread*.

- **Strictly read-only**: the client only queries the currentGrant / organization / job roots of the Pave API and
  pages every connection ($.size + $.page from nextPage). The key is never logged or returned.
- **Jobs** are named "Customer (#number)" with the site address, status (created -> bidding, approved -> active,
  closed -> completed) and contract (approved customer order, else budget price); linked by `jobtread_job_id`.
  New jobs come in as Residential - switch commercial jobs to Commercial so MS contractor's tax applies.
- **Budgets** roll up by CSI division (first 2 digits; 00 / 41 / other MasterFormat divisions are auto-created as cost
  codes) x cost type (.01 labor, .02 subcontractor, .03 equipment, .05 material). If a JobTread budget has no costs
  entered, prices are used and the job is marked budget_basis = price.
- **Approved vendor bills** become approved receipts (one per bill x division, `receipts.jobtread_document_id`), so job
  costing shows real budget vs actual. Bills that stop being approved in JobTread are flagged (excluded from actuals).
- "Template" / "Jason test" style records are skipped by default. Re-running never creates duplicates.

v7.1.0 also locks crew timesheets down for the **field** role: field users only get their own Time Clock and their own
punches / hours. The Crew Timesheet form needs `timesheets.submit_any` and the Crew Map (`/v1/timeclock/map`) needs
`timeclock.view_all` (owner, PM, bookkeeper, superintendent).


## Phase 10 (v7.2.0): clock PIN + required photo

- Every clock-in AND clock-out needs a 4-digit PIN and a photo (JPEG/PNG/WebP/GIF, max 5 MB; the app shrinks phone photos to 1024 px JPEG).
- Owner/PM set PINs in Setup > Users > Set PIN (blank clears). PINs are stored only as salted PBKDF2-SHA256 hashes; the API exposes just has_clock_pin. Only an owner can set an owner's PIN. 5 wrong PINs lock clocking for 15 minutes.
- A manager clocking a crew member in/out may leave the PIN blank (override); the photo is still required.
- API: POST /v1/timeclock/clock-in and /clock-out accept JSON (pin, photo_base64, photo_mime) or multipart (form fields + file field "photo"). POST /v1/users/{id}/clock-pin sets a PIN. Photos: GET /v1/timeclock/punches/{id}/photo/in or /out (office roles any punch, field only their own, subcontractors never).
- Startup migration adds user_accounts.clock_pin_hash and the four time_punches photo columns with no data loss.


## Phase 11 (v7.3.0): read-only JobTread employee sync

- Setup > Integrations > JobTread Sync (Preview + Sync) now also reads the JobTread team (organization memberships: role + user name/email) - read-only, nothing is ever written to JobTread.
- Roles: Admin / Owner -> owner, Project Manager -> pm, Superintendent -> superintendent, Bookkeeper / Accountant / Accounting -> bookkeeper, Field Employee / Field / Crew / anything else -> field.
- New team members become active logins (lower-case email as username, JobTread name, mapped role, jobtread_user_id) with a random unguessable password (secrets.token_urlsafe(32), hashed). Nobody can sign in until the owner sets a password or 4-digit clock PIN in Setup > Users. Field logins are linked to a crew member (an existing one with the same name, or a new one at a $0 rate for the owner to set).
- Existing logins are matched by jobtread_user_id first, then case-insensitive email. A matching login keeps its password, clock PIN, active flag and role (an owner is never downgraded); only jobtread_user_id and the display name are filled in/updated. People without an email, and test records (when "Skip Template & test records" is on), are skipped.
- Re-running creates zero duplicates. A startup migration adds the nullable user_accounts.jobtread_user_id column (SQLite + PostgreSQL, no data loss).


## Phase 15 (v8.0.0): Accounting tab - deep job costing & construction accounting ledger
Owner, PM and Bookkeeper (permission accounting.manage; Superintendent, Field and Subcontractor logins are refused).
- Job Cost Ledger: GET /v1/jobs/{id}/accounting/ledger (filters csi_division, cost_type, source, q) and ledger.csv.
  Every approved receipt, JobTread vendor bill, sub pay app (gross + retainage), labor entry (hours x rate snapshot),
  commitment, subcontract and change order on the job, grouped by CSI division, with budget / committed / actual /
  remaining / projected and a Material / Labor / Subcontract / Equipment / Other split. Pending field entries are listed
  but kept out of actual; flagged items are excluded.
- Commitments (POs & Subs): /v1/jobs/{id}/commitments, /v1/commitments/{id}. Revised = original + approved COs;
  remaining = revised - billed; retainage held = billed x retainage % (10% subs / 0% POs by default) unless entered.
- Progress Billing: /v1/jobs/{id}/invoices, /v1/invoices/{id}. Retainage = gross x %, net = gross - retainage.
  Sent / paid draws push to QuickBooks Online as an Invoice for the job's customer (gross line + negative retainage line),
  with the same fail-open auto-sync, Preview Sync, Sync Now idempotency and paid-status pull as Phase 13.
- WIP: /v1/accounting/wip, /v1/accounting/wip.csv, /v1/jobs/{id}/accounting/wip. Projected final cost (per division)
  = max(revised budget, actual + open commitments); % complete = actual / projected (cost-to-cost); earned = revised
  pre-tax contract x % complete; over / (under) billed = billed to date - earned. MS contractor's tax (commercial over
  $10,000, x 1.0362694) is shown separately; revenue and margin are pre-tax.
- CSI Sub-Codes: /v1/jobs/{id}/subcodes, /v1/subcodes/{id} - line items such as 03-100 Footings with cost type and budget
  (job-specific or company-wide templates). Receipts gained optional subcode_id / cost_type columns.
- New tables cost_subcodes, commitments, customer_invoices are created on startup; new receipt columns are added with
  ADD COLUMN IF NOT EXISTS (PostgreSQL) / PRAGMA-checked ADD COLUMN (SQLite). Nothing is dropped or rewritten.



## Phase 16 (v8.1.0): interactive cost-code entries - add your own materials under any CSI division or sub-code
Owner, PM and Bookkeeper (accounting.manage); Superintendent, Field and Subcontractor get 403.
- Table cost_code_entries (created on startup, SQLite + PostgreSQL): job, 2-digit CSI division, optional sub-code, entry_kind
  (actual | budget), cost_type, description, quantity, unit, unit_cost, total_cost, vendor, invoice #, date, notes.
- API: GET/POST /v1/accounting/jobs/{job_id}/cost-entries (filters division_code, sub_code_id, entry_kind, cost_type),
  PATCH/DELETE /v1/accounting/cost-entries/{entry_id}. total_cost = round(quantity x unit_cost, 2) (half-up); send only
  total_cost (no unit_cost) for a lump sum.
- Budget / takeoff entries add to the division (and sub-code) budget on top of the JobTread / base budget lines and are listed
  as budget_items. Actual entries roll into actual, remaining, projected, % spent, the cost-type split, job + company WIP and
  the ledger CSV (source "manual_entry" with entry_id, quantity, unit, unit_cost, vendor_name, invoice_number, notes). Each
  division also returns sub_codes with Budget / Actual / Variance subtotals.
- UI (Accounting > Job Cost Ledger): + Add Material / Cost, + Add Item and + Sub-Code on every division row, sub-code cards,
  Budget / Takeoff Items and Actual Cost Entries with Edit / Delete, live Qty x Unit Cost total, Save & Add Another.


## Phase 17 (v8.2.0): Estimating & branded Calhoun & Co proposals
Top-level Estimating tab (next to Plan Room; moved out of Accounting in v8.8.0, see Phase 24 below). Originally Accounting > Estimates & Proposals.
- Tables estimates and estimate_lines (created on startup, SQLite + PostgreSQL). Estimates can be standalone prospect bids
  or linked to an existing job; numbers auto-generate as EST-1001, EST-1002, ...
- Lines: CSI division 01-33, optional sub-code, cost type (material, labor, subcontract, equipment, allowance, other),
  qty x unit cost (half-up to the cent) or a lump sum, allowance flag, vendor, notes, sort order.
- Pricing: direct cost; overhead = direct x OH%; profit = (direct + overhead) x profit%; contingency = direct x cont%;
  pre-tax total; Mississippi contractor's tax = pre-tax x 0.0362694 only on commercial bids over $10,000 (residential and
  commercial $10,000 or less = $0; can be turned off per estimate); grand total = pre-tax + tax.
- API: GET/POST /v1/estimates (seed_from_job_id imports a job's budget lines + takeoff entries), GET/PATCH/DELETE
  /v1/estimates/{id}, POST /v1/estimates/{id}/lines, PATCH/DELETE /v1/estimates/lines/{id},
  POST /v1/estimates/{id}/import-job/{job_id}, POST /v1/estimates/{id}/convert-to-job, GET /v1/estimates/{id}/proposal.pdf.
- Convert to Live Job Budget creates a job (or updates the linked job) with the pre-tax contract amount and writes every
  line as a budget cost-code entry (plus a Div 01 contingency line), so the Job Cost Ledger and WIP show the full bid.
- Branded PDF proposal (reportlab): Calhoun & Co plaque, estimate #, dates, commercial / residential badge, client and
  address, scope, CSI division breakdown with allowance badges, pricing summary, exclusions, payment terms, signatures.


## Phase 24 (v8.8.0): Estimating is now its own top-level tab
Estimates & Proposals and the Estimate Import panel moved out of Accounting into a first-class **Estimating** tab, right next to **Plan Room**
(sub-views: Estimates & Proposals, Import Estimate). One source of truth: nothing is left behind in Accounting.
- New permissions: estimates.manage (tab + every /v1/estimates endpoint except convert) and estimates.convert (POST /v1/estimates/{id}/convert-to-job).
- Estimating tab: owner, PM, superintendent, bookkeeper. Convert to Live Job Budget: owner, PM, bookkeeper (it creates / updates a job contract).
  Estimate Import (estimates.import): owner, PM, superintendent, bookkeeper. Field and Subcontractor: 403 everywhere.
- Accounting tab (accounting.manage) and QuickBooks stay owner / PM / bookkeeper only; superintendents never see or reach them.
- API paths are unchanged (/v1/estimates/..., /v1/accounting/estimates/import and /import-template), so existing clients keep working.
- Pricing, CSI lines, MS contractor's tax (x1.0362694, commercial over $10,000 only), proposal PDFs and CSV / JSON / DXF import are untouched.


## Phase 25 (v8.9.0): English / Spanish language mode
A clearly visible **EN | ES** toggle sits first in the top bar on every page (and in the top-right corner of the sign-in and invite / set-password screens, so it works before anyone is signed in, including on phones).
- The choice is stored per device in localStorage (co.lang), defaults to English, sets the page's html lang, and switches the whole app instantly with no reload (data is re-fetched so dates re-format; EN restores the exact English text).
- Engine: frontend/i18n.js (+ i18n_dict.js, i18n.css). i18n.t(key, params) reads the keyed en/es dictionary; a MutationObserver translates every label, button, placeholder, tooltip, toast, confirm / prompt message and backend error the app renders while Spanish is on, using the English-phrase dictionary plus regex patterns for sentences that carry numbers or names.
- Never translated: user-entered data (job names, vendors, notes, chat text), CSI codes / division names, dollar amounts. Dates and times use the es-US locale while Spanish is on.
- Spanish is Latin American construction Spanish (Marcar entrada / Marcar salida, obra, recibo, bitacora diaria, lista de pendientes). The tab bar uses short Spanish labels so it fits a phone.
- Coverage: sign-in / invite / PIN, time clock, Job Photos, Receipts, Timesheets, daily logs, schedule, RFIs / submittals / punch list, chat, settings, nav, common buttons, toasts and field-facing backend errors are complete; office / owner screens (estimating, accounting, AIA, compliance, JobTread / QuickBooks, setup) are translated for labels, forms, buttons and help text. Anything not in the dictionary simply stays English.
- To add or fix a phrase: edit frontend/i18n_dict.js (phrases = English text -> Spanish, patterns = regex -> template, en / es = keyed strings used with i18n.t). tests/test_phase25_spanish_language.py guards the contract (every en key has an es key, placeholders match, patterns compile, toggle on every page, engine runs under node).


## Phase 26 (v8.10.0): interactive reports - tap a number, see the records behind it
Every money number on **Job Costing** (the Budget vs Actual by CSI Division table, its Job Total row, and the summary cards) and on **Accounting** (job cost ledger table + KPI tiles, WIP) is underlined; tap or click it to open a sheet (full-screen on phones) listing exactly the records that make up that number, with date, vendor / person, description, status and amount, and a total that matches the cell. Tap a record to see its details and its source document.
- **Level 1** - GET /v1/jobs/{job_id}/drilldown?metric=...&csi_code=NN (csi_code omitted = whole job). Metrics: budget, materials, labor, subs, actual, variance, committed, projected, pending (Job Costing); contract, contract_pretax, contract_original, contract_cos (contract + approved COs + MS contractor's tax rows, tax logic untouched); l_budget, l_committed, l_actual, l_pending, l_remaining (Accounting ledger); billed, retainage_receivable, collected (WIP). The response carries total, cell_value and reconciled; flagged items are listed under "excluded" and never counted.
- **Level 2** - GET /v1/jobs/{job_id}/drilldown/record?type=...&id=... returns the record's fields plus attachments, each a link to an EXISTING authenticated file route (/v1/receipts/{id}/file, /v1/sub-docs/{id}/file, /v1/jobtread-files/{id}/download, /v1/timeclock/punches/{id}/photo/{side}). Records with no file say so plainly.
- **Documents**: receipts / JobTread vendor bills show their photo or PDF; timesheets show the clock-in / clock-out photos when there are some; subcontracts, sub draws and POs have no attachment column, so the subcontractor's uploads on that job (Subcontractor Uploads, matched by name) are offered and labelled "related", never as proof the file belongs to that exact record. Change orders, budget lines, cost entries and the contract have no stored document today.
- **Permissions**: Job Costing cells need costing.full / costing.budget plus the permission for what is inside (receipts.view_all, labor_cost.view, subs.view; contract values need costing.full); Accounting cells need accounting.manage. A number the signed-in role cannot open is simply not underlined. Subcontractor and field logins get 403.
- Spanish: keyed strings drill.* (en/es) plus phrases and patterns for the labels the server sends; tests/test_phase26_drilldown.py checks the sums, permissions and the dictionary.
- Not drillable yet: AIA pay apps / schedule of values, AR / AP aging buckets, WIP computed columns (earned revenue, over / under billed, margin) and the all-jobs WIP totals row, the Crew Hours card, Estimating totals.

## Phase 27 (v8.11.0): Sage 100 Contractor-style security + numbered general ledger

**Security (Setup > Security, owners / company administrators only)** follows Sage 100 Contractor's model:
- **Security Groups** (Sage 7-2-1): Group #, Group Name, and the Sage rights columns **Save, Delete, Void, Chg Period, Print Checks**, plus **GL Transaction Source Security** (JE, AR, CR, AP, CD, SC, PR) and Notes. A group with every right set to No is a read-only group.
- **User List** (Sage 7-2-2): each login belongs to **Group 1-5**. Leaving them unset = the default group for the login's role.
- **Window & Menu Access** (Sage F7 "Permit Access to"): every screen / command is a securable item; tick the groups allowed to open it. Like Sage, **no group ticked = every group has access**. A command that saves, deletes, voids, changes periods or prints checks also needs that right on one of the user's permitted groups.
- Default groups 1-6 (Owners / Administrators, Project Managers, Bookkeeping / Accounting, Superintendents, Field Crew, Subcontractor Portal) are built from the old roles, so every existing login keeps exactly the access it had. Changing a login's role re-applies the role's default group.
- Enforced on the server for every route. Owners always keep Users and Security, so the last owner can't be locked out. Subcontractor logins stay limited to the portal and chat.

**General ledger (Accounting > Chart of Accounts / Trial Balance / GL Inquiry / Journal)**:
- Whole-number accounts in Sage-style ranges (1000s cash/assets, 2000s liabilities, 3000s equity, 4000s operating income, 5000s direct job expense with Sage cost types 1 Material, 2 Labor, 3 Equipment, 4 Subcontract, 5 Other, 6000s equipment/shop, 7000s overhead, 8000s administrative, 9000s other). Ranges and accounts are editable; numbers lock after posting. AR (1110) and AP (2000) are dedicated controlling accounts (no direct journal entries).
- Double-entry journal with 12 posting periods + period 0 (starting balances), period close/reopen, void = reversing entry.
- Existing invoices (AR/CR), approved receipts and bills (AP/CD), subcontractor draws (SC/CD), approved timesheets (PR) and actual cost entries post automatically; a changed source is reversed and re-posted. Every journal line drills down to its source record. **The QuickBooks Online sync is unchanged.** Mississippi contractor's tax stays in tax.py (x1.0362694, commercial over $10K); from v8.13.0 the tax part of each taxable billing is credited to 2200.

**Sources**: help-sage100contractor.na.sage.com (About account ranges, Prebuilt chart of accounts, Ledger and subsidiary accounts, About controlling accounts, About security groups, Setting up window and menu-level security, About setting command security, Setting up user names and passwords); sage100contractorhelp.sagecre.com (1-8 General Ledger Setup, Setting up cost types, Setting up security groups, access rights for window/menu security); Sage 100 Contractor 19.5 User's Guide; Sage KB 223924550037507.

**Not confirmed / not built yet**: exact account numbers in Sage's prebuilt General Contractor chart (ours is a standard layout in Sage's ranges); exact Sage GL source codes; how Sage combines rights across several groups (we grant a right if any permitted group has it); job-level security, exclusive access and field-level security; trial balance ignores GL source security. (Labor burden, AIA pay apps and JobTread payments post from v8.13.0.)

## Phase 28 (v8.12.0): Calhoun Field app for crews + a readable phone tab bar

**Calhoun Field** is a separate, installable phone app for field crews, at **/field** (live: https://contractor-ops-app-production.up.railway.app/field). A crew member sees only four big buttons and their own recent entries; nothing else of Contractor Ops is reachable.
- **Clock In / Clock Out:** pick the job, 4-digit clock PIN, required photo, optional GPS (recorded, never blocking). Uses the existing /v1/timeclock/clock-in and clock-out, so the PIN, photo, geofence and approval rules are unchanged. The status card shows the current job and a running timer.
- **Receipt:** photo, then the existing OCR scan (/v1/receipts/scan) fills store, total and date; the crew member checks and sends (/v1/receipts, pending approval as usual).
- **Photo:** job photo with a caption (/v1/job-photos).
- **Note:** a short note on a job. It is saved as a FieldNote row and appended to that job's daily log for the day ("[time name] text"; the log is created if there isn't one). Retries are de-duplicated by a client id.
- **My recent entries:** read only list of the person's own punches, receipts, photos and notes (GET /v1/field/recent). Jobs come from GET /v1/field/jobs (number, name, city only; no money).
- **English | Espanol** toggle (same language setting as the main app), big glove / sun-glare friendly buttons, navy and cream.
- **Offline queue:** clocks, receipts, photos and notes taken with no signal are kept on the phone (IndexedDB "calhoun-field") with the device time and sent in order when the signal returns.
- **Install link:** the sign-in and home screens have an "Install Calhoun Field app" button (one-tap on Android Chrome when the browser offers it). Fallback text: Android Chrome menu > Install app / Add to Home screen; iPhone Safari Share > Add to Home Screen. Manifest name "Calhoun Field", short name "Field", start_url /field. Its own service worker (/field-sw.js, scope /field) is network-first and deletes old caches, so it updates itself like the main app.

**Field App Only (Setup > Security):**
- New column on every Security Group, **ON by default for Field Crew** (group 5), OFF for all other groups. Each login also has a "Field app" setting: Follow group / Always field app only / Full app. Owners and subcontractor logins can't be set field-only. Changing a login's role clears its override.
- A field-only login that opens the main app is sent to /field. On the server it is **refused (403) on every /v1 route except** the field list: /v1/field/jobs, /v1/field/recent, POST /v1/field/notes, GET /v1/timeclock/active, POST /v1/timeclock/clock-in and clock-out, POST /v1/receipts, POST /v1/receipts/scan, POST /v1/job-photos (plus sign-in, /v1/auth/me and sign-out). Its permissions are also trimmed to clock, receipts, photo upload / view and daily-log write. So costing, accounting, pay, the jobs list detail, change orders and exports are unreachable even with a hand-built request.
- Superintendents and above (and any login set to Full app) keep the full app and can open /field too.
- **Existing field logins become field-only on this deploy** (the Field Crew group defaults to Field App Only). The office sets each crew member's clock PIN in Setup > Users first; a login with no PIN can't clock in. To keep one person on the full app, set their Field app setting to Full app.

**Phone tab bar (main app):** under 760px the bottom bar shows at most **4 of the person's most-used tabs plus a More button** (priority: Costing, Receipts, Hours, Photos, then the rest), each with an icon and a short label (e.g. Costing, Hours, Punch, Exports; Spanish Costos, Horas, Lista, Exportar). **More** opens a sheet listing every other tab the login may open; the More button lights up when the open tab is inside it, and shows a dot when a hidden tab has a badge. Labels are sized so they never overlap or clip from 320 to 430px wide, in English and Spanish. 760px and up is unchanged (tabs wrap). A login with 5 or fewer tabs sees them all and no More.

**Tests:** tests/test_phase28_field_app.py (settings and overrides, the field-only route walk over the whole OpenAPI list, clock / receipt / photo / note flows, notes dedupe, own-entries isolation, pages / manifest / service worker, Spanish coverage, tab bar). Older suites keep the seeded demo field login on the full app (an explicit Field app = Full app override in tests/conftest.py) so their field-role checks still test the legacy role; the new suite tests the field-only behaviour.



## Phase 29 (v8.13.0): Sage-style cash - vendor payments, checks, bank reconciliation, 1099s + more GL postings

New Accounting sub-tabs (owner and bookkeeper by default; PMs keep AP view only). They are modeled on Sage 100 Contractor's windows (4-3 Vendor Payments, 1-1 Checks, 1-5 Bank Reconciliation, 4-4 Vendors). The window numbers are labels only; we have not checked them against a live copy of Sage.

- **Vendor Payments & Checks.** Lists everything still owed: approved bills and vendor-account receipts, reimbursable receipts (paid to the employee), approved sub pay apps (net) and, if you turn it on, retainage held. Tick items and change an amount to pay part of a bill. You get one payment per payee, paid by check (printed later), EFT or a hand-written check (you enter its number).
  - An item is marked paid only when it's paid in full. Sub pay apps then move to Paid through the normal approved-to-paid step, so QuickBooks and AP aging stay right.
  - **Write a Check (1-1)** records a check with lines to any non-controlling ledger account. Job-cost accounts need a job.
- **Checks to Print.** Checks get numbered per cash account (1000-1099) from that account's next check number. You can also type a starting number. Used and spoiled numbers are never reused. The PDF is laid out for standard top-check stock: check on top, then two stubs listing each bill, job, gross, retainage and amount.
  - **Check Setup** holds, per account: bank name, next number, company name and address, stub detail, print offsets, and whether to print the number.
  - The MICR line is not printed; use pre-printed bank stock.
- **Check Register.** Filter by account, date, status and payee. Each check offers a copy PDF, reprint on the same number, reprint on a new number (the old number is logged as spoiled), and void.
  - Voiding needs the new Void right (checks.void) and posts a reversing CD entry on the void date. The paid items open up again.
  - A check cleared on a finished reconciliation can't be voided or renumbered.
- **GL posting (CD).** A printed check, EFT or hand-written check posts Dr 2000 AP, 2040 Employee Reimbursements, 2010 Retainage Payable or the 1-1 lines, and Cr the cash account. Unprinted checks post nothing. When a payment covers an item, the old "marked paid" CD entry for that item is skipped, so nothing is paid twice.
- **Bank Reconciliation.** Pick a cash account, statement date and statement balance, then tick cleared transactions. Reversal pairs and voided checks that haven't cleared are hidden.
  - The screen shows beginning balance (the last finished statement's balance), cleared deposits and payments, cleared balance, difference, outstanding checks, deposits in transit and book balance.
  - **Save (trial)** keeps a draft. **Finish** works only at a zero difference and produces the report PDF. Only the latest finished statement can be reopened.
- **Vendors & 1099s.** Vendor records hold legal name, address, Federal Id# (masked everywhere except the CSV), EIN/SSN, and a 1099 flag. **Import vendor names** builds records from names already used on receipts, subcontracts and POs.
  - The 1099 report for a calendar year adds up:
    - printed and issued checks and EFTs to the vendor
    - pay apps and bills marked paid outside this screen
    - startup and adjustment amounts (enter payments made in QuickBooks earlier in the year)
  - Card payments are left out; they go on the 1099-K.
  - 1099-NEC threshold: $600 through tax year 2025, $2,000 from tax year 2026 (One Big Beautiful Bill Act; IRS Instructions for Forms 1099-MISC and 1099-NEC, irs.gov/instructions/i1099mec). Confirm with your tax preparer.
  - You get a PDF and a CSV for a filing service. The CSV needs Print Checks plus AP entry, and each export is logged. **No e-filing.**
- **New GL postings.** Each can be turned off in General Ledger Setup, under Posting Options.
  - Labor burden on approved labor: Dr 5250 by job, CSI and cost type 2; Cr 2170 Accrued Labor Burden, at the Phase 19 burden %. Payroll (8.14) moves actual employer taxes out of 2170.
  - AIA pay apps (submitted, approved, paid): AR Dr 1110 / Cr 4000 for each period's work and stored materials. When paid, CR Dr 1000 / Cr 1110 for the payment due. An app is skipped when a progress invoice on the same job has the same draw number.
  - MS contractor's tax: on taxable jobs (commercial over $10K, per tax.py), each billing's tax share (gross - gross / 1.0362694) is credited to 2200 MS Contractor's Tax Payable instead of 4000. **Have a CPA confirm this treatment.**
  - JobTread payments: post only the portion not already posted by a paid invoice or bill here. Payments with no matching document go to 1090 Startup Clearing for review.
- New accounts 2170 Accrued Labor Burden and 2190 Other Payroll Deductions are added to existing books automatically (only if the number is free), along with new posting accounts.
- New rights: checks.void (Void) and bankrec.manage (Save). The security items appear under "Cash & Checks" and "Payroll".
- Migrations are additive: new tables, plus gl_settings.options added at startup. **The QuickBooks sync is unchanged.**


## Phase 30 (v8.14.0): Sage-style payroll (replacing QuickBooks payroll)

There is a new **Payroll** tab under Accounting (owner and bookkeeper; PMs get none). It is modeled on Sage 100 Contractor's 5-1 Payroll Records, 5-2 Employees and 5-6 Payroll Setup. The window numbers are labels only and have not been checked against Sage.

**Employee payroll setup**
- Pay rate and type: actual hourly wage or salary per period.
- Pay frequency.
- Legal name, address and SSN. The SSN is masked everywhere except CSV exports, and only Payroll Setup users get those.
- Federal W-4 (2020 or later): filing status, Step 2 checkbox, Step 3, 4(a), 4(b), 4(c), exempt.
- Mississippi 89-350: status, dollar exemption, extra, exempt.
- One after-tax deduction.
- Direct deposit: routing (check digit validated) and account (masked).

**Payroll runs**
- **Start Payroll** picks a period, check date and frequency. It builds a draft paycheck for each employee who is on payroll at that frequency, using that employee's approved timesheet lines (time clock and timesheets) in the period, plus salaries.
- Each timesheet line can be paid once. Voiding a paycheck frees its lines.
- Employees who have time but no payroll setup are listed as skipped.
- On a draft you can:
  - add other pay with a memo
  - switch between check and direct deposit
  - override any tax amount
  - import amounts from a payroll service (CSV with employee plus fit, ss_ee, medicare_ee, ms_wh, other_deductions, ss_er, medicare_er, futa, suta)
- **Finish Payroll** refuses while any tax is missing, for example when there's no table for the year.
- **Print Paychecks** numbers checks from the payroll cash account (1002 by default) and prints direct-deposit advices as NON-NEGOTIABLE. Both go on top-check stock, with stubs showing hours, earnings, each tax, net, and year-to-date.
- Direct-deposit list (CSV) and **NACHA PPD file**: 94-character records blocked to 10, with your bank's routing, immediate origin and company ID entered in Payroll Setup. **Send a prenote / test file to your bank before using it live; it has not been tested with a bank.**

**Tax math** (from the seeded tables; each table keeps its source and is editable in Payroll Setup)
- **Federal:** IRS Pub 15-T Worksheet 1A, the annual percentage method for automated payroll (W-4 2020 or later).
  - Seeded for 2026 from Pub 15-T (2026) and for 2027 from Pub 15-T (2027), dated Dec 2, 2026 (irs.gov/pub/irs-pdf/p15t.pdf).
  - The tables were parsed from the PDFs and spot-checked.
- **Mississippi:** annual wages - standard deduction (Single 2,300 / Married 4,600 / Head of Family 3,400) - the 89-350 exemption; 0% on the first $10,000 and 4.0% above, divided by pay periods.
  - Source: DOR Pub 89-700-25-1 (Rev. 07/25), tax year 2026 (dor.ms.gov).
  - The DOR's printed tables are wage brackets, so the formula can differ by a few cents.
  - **The Mississippi 2027 table is not published yet.** Enter it under Payroll Setup > + Add withholding table, or import or override the amounts. A 2027 payroll can't be finished without one of those.
- **Social Security** 6.2% up to the wage base: 2026 $184,500, 2027 $192,300 (SSA, ssa.gov/oact/COLA/cbb.html).
- **Medicare** 1.45%, plus 0.9% withheld from the employee on year-to-date wages over $200,000.
- **FUTA** 0.6% on the first $7,000. This assumes the full state credit; confirm each year that Mississippi is not a credit-reduction state.
- **MS SUTA:** the rate MDES assigned you and the wage base. The default of 14,000 needs confirming. SUTA stays $0 until you enter the rate.
- **Not handled:** pre-tax deductions (401(k), health), garnishments, multiple states, tips, and fringe benefits.

**GL (source PR)** — one entry per final paycheck, dated the check date:
- Dr 2180 for what the timesheets accrued.
- Dr or Cr 5200 per job and CSI for the difference between the actual wage and the job-cost rate. Job cost ends up at actual pay.
- Dr 8100 for salary and other pay.
- Cr 2110 FIT, 2120 employee SS and Medicare, 2150 MS withholding, 2190 other deductions, and cash (1002) for net.
- Employer taxes: Dr 2170 Accrued Labor Burden; Cr 2120 (employer SS and Medicare), 2130 FUTA, 2140 SUTA. If the burden % posted on labor doesn't match actual employer taxes plus insurance, a balance builds up in 2170; true it up with a journal entry.
- A voided paycheck posts the reversal on its void date.
- Paychecks appear in the check register and in bank reconciliation. They can only be voided from Payroll; a cleared paycheck can't be voided.

**Reports (data only; nothing is e-filed)**
- payroll register
- 941 quarterly worksheet: lines 2, 3, 5a, 5c, 5d and 6, plus monthly liability
- 940 summary
- Mississippi withholding by month (for 89-105)
- Mississippi UI quarterly wage report data
- W-2 data: boxes 1-6 and 15-17

Each report can be viewed or downloaded as CSV.

**Rights:** payroll.view, payroll.enter, and the new payroll.setup (Save). Printing needs Print Checks; voiding needs Void.

v8.14.1: payroll screen polish - the report quarter defaults to the current quarter, 941/W-2 report fields show readable labels, the payroll title and filing statuses translate to Spanish.


## Phase 31 (v8.15.0): Calhoun Field app v2 - plain-words cost codes from the job budget, GPS required, outside-the-job excuse note

**Cost codes (Auto-CSI, from the job's budget).** Crews no longer pick a cost code. On Clock In they say what they are doing in plain English or Spanish ("hanging drywall", "colando losa"). The app shows the suggested cost code live (the existing Auto-CSI rules) and the person can change it with a drop-down that lists only that job's budget codes (no dollar amounts are sent to the phone).
- The code is always one of the job's budget codes. If Auto-CSI picks a division that is not in the budget, the budgeted division whose words match best is used (confidence "low", so the office sees the Auto-CSI tag); if nothing matches, 01 General Requirements when budgeted, else the biggest budget line.
- A job with no budget lines yet lists every active division, and the app says so.
- The same suggestion and override appear on the Receipt sheet. A suggested code that the worker keeps is saved tagged as Auto-CSI; a code the worker picks is saved as manual. Notes have no cost code (they go to the daily log).
- The full Contractor Ops time clock is unchanged: it still allows any division.
- New: GET /v1/field/csi-suggest?job_id=&text= (rules only, instant). GET /v1/field/jobs now also returns each job's site circle and its codes (still no money).

**GPS required.** Clock in and clock out need a location. The sheet asks for it as soon as it opens. If location is blocked it shows step-by-step instructions (iPhone and Android, English and Spanish) and a Try location again button, and the punch can't be sent. The server refuses a punch with no GPS from the field app (header X-Client: field-app) and from every Field App Only login, so a modified phone can't skip it. GPS is captured with the punch; a punch saved offline keeps its GPS, its exact time and its excuse note.

**Outside the job's geofence.** The phone compares the fix with the job's site circle (the job's saved coordinates and radius, cached for offline use). Outside it shows a warning with the distance and requires a short excuse note before the punch can be saved. The server enforces it too (HTTP 422 without a note). Those punches are flagged: the note is saved on the punch and written into the timesheet line, a "Location review" badge with the note shows in the timesheet approvals and the crew map table, GET /v1/timeclock/punches?needs_review=true lists them, and the office clears a flag with POST /v1/timeclock/punches/{id}/review (Mark reviewed button; needs timesheets.approve; audited). Jobs with no site coordinates have no circle: GPS is still recorded and required.

Database: six new nullable columns on time_punches (clock_in_excuse, clock_out_excuse, needs_review, review_reason, reviewed_by, reviewed_at), added safely at startup. Field app cache: co-field-v8.15.0; main app cache: co-shell-v8.15.0.

## Phase 32 (v8.16.0): Sage 100 Contractor-style Reports menu

A new **Reports** tab with a numbered menu grouped like Sage 100 Contractor's menus. **The numbers (1.1, 3.2, 4.3 ...) are this
app's labels only - they have not been checked against Sage's own report numbers.**

| # | Report | Filters | Drilldown |
|---|--------|---------|-----------|
| 1.1 | Trial Balance (same figures as Accounting > Trial Balance) | as of, show zero balances | account -> GL detail |
| 1.2 | Balance Sheet with a comparative date (default: prior fiscal year-end) and change | as of, compare with | account -> GL detail; current-year net income -> income statement |
| 1.3 | Income Statement: period + % of income, prior-year (or prior-period) period, YTD + %, prior YTD, YTD change | from, to, compare | each amount -> GL detail for that column's dates |
| 1.4 | General Ledger Detail (journal lines, running balance for one account) | dates, account, job, CSI division, cost type, source | line -> journal entry -> source record |
| 2.1 | AR Aging (by job, with retainage receivable) | as of | |
| 3.1 | AP Aging (by vendor, with retainage payable) | as of | |
| 3.2 | Vendor Payment History (by vendor, void checks optional) | dates, vendor, include void | check -> CD journal entry |
| 3.3 | 1099 Summary (TINs masked) | tax year | vendor -> payment history |
| 4.1 | Job Cost Summary by Job: contract, MS contractor's tax, budget, committed, actual, posted in period, projected, variance, % used, % complete | dates, active / completed / all | job -> 4.2; posted in period -> GL lines |
| 4.2 | Job Cost by CSI Division & Cost Type | job, dates | division / cost type -> GL lines |
| 4.3 | WIP Schedule (over / under billing); a back-dated as-of uses GL cost + billings through that date | as of, jobs | job -> 4.2; cost -> GL lines |
| 5.1 | Payroll Register; 5.2 links to the 941 / 940 / MS withholding / MS UI / W-2 reports | dates | |

Every report: print-friendly layout (print CSS), PDF (GET /v1/reports/{key}/pdf) and CSV (/csv), JSON at GET /v1/reports/{key},
menu at GET /v1/reports. Phone: each line becomes a small card with labelled amounts.

Security: four new window items under Reports in 7-2-1 Security Groups - reports.financial (owner, bookkeeper), reports.vendor and
reports.jobcost (owner, PM, bookkeeper) and reports.print - plus a new group right **Print** (security_groups.can_print_reports,
added at startup; groups made before 8.16.0 have NULL = allowed, new custom groups start with it off). Print, PDF and CSV need
reports.print + the Print right. Full financial statements need a group that sees every GL source; job-cost-only users can drill
into job cost (direct expense) lines for one job. The Print right is this app's right, not verified as a Sage right.

Mississippi contractor's tax: commercial contracts over $10,000 only, pre-tax x 1.0362694 (job cost and WIP reports); revenue,
earned revenue and over / under billing are pre-tax.

## v8.17.0: Calhoun Field - one big "Add to Home Screen" button, own manifest identity, new field icon

- Field manifest (/field/manifest.webmanifest): name "Calhoun Field", short_name "Time Clock", id "/field", start_url "/field",
  scope "/field". Icons: field-192.png and field-512.png (purpose any), field-maskable-512.png (purpose maskable).
  The main manifest and the main icons are unchanged.
- Field icon: built from the main Contractor Ops icon (dark background, orange rounded square, bold "CO" and underline) with a
  small clock badge at the bottom right. The maskable version shrinks the design so it sits inside the maskable safe zone
  (circle of radius 40%), so Android's circle crop no longer cuts the logo. apple-touch-icon: field-apple-touch.png (180x180).
- Big orange "Add to Home Screen" button on the field sign-in screen and home screen (English and Spanish).
  Android / Chrome: the tap opens the browser's Install dialog (saved beforeinstallprompt). If the browser offers no
  dialog, the tap shows the browser-menu instructions. iPhone / iPad Safari: the tap opens picture steps
  (Share, then Add to Home Screen, then Add). Other iPhone browsers: the steps also say to open the page in Safari.
  The button is hidden when the page already runs as an installed app, and after the app is installed.
- Known limit: the main app's manifest scope is "/". On Android Chrome versions that decide "already installed" by origin,
  or that treat scope "/" as covering every path, /field can still be reported as already installed while the main
  Contractor Ops app is installed. A manifest scope is one path prefix, and there is no shipped way to exclude /field from "/".
- Field app cache: co-field-v8.17.0; main app cache: co-shell-v8.17.0. Tests: tests/test_phase33_field_install.py.

## Phase 34 (v8.18.0): Ask AI runs the books for the bookkeeper

- Read receipts & bills (Ask AI > "Read receipts & bills"): upload photos, PDFs or saved emails (.eml, up to 10 at a time). The AI (Grok) reads vendor, date, invoice number, due date, line items, tax and total, matches the vendor, suggests the job (job number/name on the document, otherwise the vendor's last job), the CSI cost code (Auto-CSI inside the job's budget) and the GL account (the job-cost account for the cost type, same as GL posting). Everything lands on an editable review list; nothing posts until a person ticks rows and taps Approve & post. Flags: low confidence (< 70%), missing fields, subtotal + tax not equal to total, line items not equal to subtotal, new vendor, no job, odd dates, and possible duplicates (same vendor + invoice number + amount, in posted receipts/bills or an earlier review row), which need "Post anyway". Bills post as AP bills (needs the Save right on AP / ap.enter); receipts auto-approve only for logins with receipts.approve. Without an AI key the reader says which Railway variable to add and saves nothing. Grok reads PDFs only when pdftotext is installed on the server.
- Reports on request: the assistant runs any Reports-menu report (list_reports / run_report) with filters, shows a card with Open in Reports, and offers Print / PDF / CSV only when the login's Security Group has the Print right. Window access and GL source security are the same as the Reports menu.
- Money questions and drafts: find_vendors, vendor_balance ("what do we owe Home Depot"), list_open_bills ("which bills are due this week"), find_bills, find_gl_accounts; draft_vendor_payment / draft_check (needs Print Checks) and draft_journal_entry (needs GL Save) only create a "Waiting for your OK" card - nothing is saved until a person taps Confirm. Checks go to the register as "to be printed".
- Every AI read, edit, post, discard, tool call and confirm is written to the audit log (ai.doc_*, ai.tool, ai.confirm).
- MCP server: run_report and open_payables tools.
- Rendering hook: ai_assistant.register_tool lets a future render tool plug into Ask AI (see the "Rendering tab hook" comment).
- Bills now keep an invoice number and due date; AP aging uses the due date when entered.

## Phase 35 (v8.19.0): Rendering tab (no AI needed)

- New Rendering tab (Security Groups: "Renderings - see" for everyone who should look; "Renderings - Make Draft / Approve & make Final" needs the Save right). Owners and PMs can render; superintendents and bookkeepers can look; field crews can't see it.
- Pick the job and what to render (Gulf Coast home exterior, kitchen, bathroom or living room). Every dropdown and number range comes from the render service's own presets (GET /v1/presets on arch-render-plugin), so the tab only offers what the service accepts.
- Make Draft = fast 1280x720 / 16 samples (v8.29.1; was 800x450). Look at it, then Approve & make Final = 1920x1080 / 128 samples with the exact same options. The server refuses a final unless the draft finished, and allows one final per draft (Mark's rule, to save render cost).
- While a render runs the tab checks every 4 seconds (status: waiting in line / rendering / done / failed, elapsed time, and "usually about" once this company has finished renders). Pictures are kept in the database; finals are also saved to the job's Job Photos (type Other). Download links on every finished picture.
- Render log: who started, approved and finished each rendering and when (audit log entries render.draft / approve / final / done / failed / saved).
- Ask AI (optional): render_options and request_render_draft (Confirm card). The AI can't start a final.
- Railway: add ARCH_RENDER_API_KEY to contractor-ops-app (ARCH_RENDER_URL optional; defaults to https://arch-render-plugin-production.up.railway.app). Without the key the tab says so and nothing renders.
- The render service can't (so the tab doesn't): upload plans / drawings, render commercial buildings, cancel a running render, report a progress percentage or a cost.

## Phase 36 (v8.20.0): On-Screen Takeoff (PlanSwift-style)

New Takeoff tab (after Rendering). Open any PDF plan from the Plan Room or a PDF on the job's files; pages draw in the browser with pdf.js (vendored in frontend/vendor/pdfjs, loaded only when the tab opens; thumbnails render as they scroll into view).

- Scale per sheet: a standard architectural (1/16" to 3") or engineering (1" = 10' to 100') scale, or calibrate from a known dimension (pick 2 points, type feet and inches). The scale shows on the toolbar and on each page thumbnail. Changing a scale re-figures that page's measurements.
- Tools: Draw (linear polyline, area polygon, count markers, wall = length x wall height), Cut-out (holes in an area), Select (drag points), Pan, zoom (wheel, buttons, two-finger pinch), Snap to points, Ortho (or hold Shift), Undo / Redo, Delete. Mouse, pen and touch.
- Items / layers: name, color, show / hide, CSI division (blank = Auto-CSI rules), cost code, unit, waste %, wall height, unit cost. Costs are never invented: blank unless typed, or the same description + unit has a price on an earlier estimate line of the company (the source is shown).
- Assemblies: one measurement drives several items (quantity = measured LF / SF / EA x factor + waste %). Starter library: wood stud wall, 4 in. slab on grade, roofing, paint walls, flooring, doors, windows. Factors marked DEFAULT are plain starting points; the office edits the library. No prices are stored in assemblies.
- Send to Estimate: lines go to the job's estimate (the one that already has takeoff lines, else the newest draft, else a new one) with CSI division, quantity and unit. Re-sending updates the same lines (takeoff key) instead of duplicating, keeps a price typed on the estimate when the takeoff has none, and removes lines for deleted items. Mississippi contractor's tax stays with the estimate's own rules (commercial over $10,000 only).
- Export: CSV, and PDF (summary + each measured sheet with the takeoff drawn on it; rotated pages are included without markup).
- Rights: takeoff.view (owner, PM, superintendent, bookkeeper) and takeoff.edit (owner, PM; needs the Save right). Field crews don't see it. Send to Estimate also needs estimates.manage.
- API: /v1/takeoff, /v1/takeoff/sources, /v1/takeoff/source/{plan|file}/{id}/file, PUT /v1/takeoff/sheets, /v1/takeoff/items, /v1/takeoff/measures, /v1/takeoff/assemblies, POST /v1/takeoff/send-to-estimate, /v1/takeoff/export.csv, /v1/takeoff/export.pdf.

## v8.27.0 (Dec 15, 2026): bank statement import, printable CO / PO / subcontract documents, sub change orders, "My hours this week" in Calhoun Field

Why: an audit round against the QuickBooks-replacement plan and Sage 100 Contractor. No pages crashed, no slow pages (145 GET endpoints all under 1.5 s), and the phone layouts held at 390 px. The real problems were missing Spanish text and gaps against Sage. Everything below works in English and Spanish.

- Bank Rec: Import bank statement (Accounting > Bank Reconciliation). Download the statement from the bank's website as CSV, OFX, QFX or QuickBooks QBO and tap Import. The app matches each bank line to the uncleared book items: same check number and amount = Matched; same amount and direction within 5 days before or 60 days after the book date = Matched (closest wins); a tie or more than 10 days apart = Check it. Bank lines with no book item (bank fees, interest) show as Not in the books. Buttons tick the matches and fill the bank ending balance. Import is read-only: nothing is saved until Save or Finish. CSV handles bank preambles, Amount or Debit/Credit columns, (parentheses) and trailing minus, and "CHECK 1234" in the description. 2 MB limit. API: POST /v1/bankrec/import (bankrec.manage, audit bankrec.import_match).
- Printable documents (PDF on the Calhoun & Co letterhead): change orders (contract sum before this change, this change, new sum, Mississippi contractor's tax change on commercial contracts over $10,000, contract time, owner/contractor signatures), purchase orders and subcontracts from Commitments, and subcontracts (original, approved changes, retainage, key terms: PO number on invoices, COI / W-9 / MS license, lien waivers). API: GET /v1/change-orders/{id}/pdf, /v1/commitments/{id}/pdf, /v1/subcontracts/{id}/pdf.
- Sub Change Orders (COs & Subs tab): numbered SCO-001... per subcontract, add or deduct, pending until approved. Approve adds the amount to the sub's contract and keeps the amount before; Void takes an approved change back out. Refused when the contract would drop below what's already billed. Sub rows now show original + changes and pending changes, with a "+ Change" button. Nothing is deleted. New table subcontract_change_orders (additive). API: GET /v1/sub-change-orders, POST /v1/subcontracts/{id}/change-orders, POST /v1/sub-change-orders/{id}/approve and /void (change_orders.approve). Everything is in the audit log.
- Calhoun Field: "My hours this week" card on the home screen. Monday-Sunday in Gulf Coast time from the worker's own clock-ins, hours per day with the job, the week total, overtime over 40, approved vs waiting for approval, and arrows back up to 12 weeks. Works offline from the last copy. API: GET /v1/field/my-week?offset=0..-12.
- Spanish: about 80 missing phrases and 9 patterns added (drilldown hints, rendering placeholders, Procurement Risk, submittal and takeoff empty text, retainage, WIP and compliance KPIs, AIA, plus every new screen).
- Tests: tests/test_phase39_dec15_round.py (12 tests).
