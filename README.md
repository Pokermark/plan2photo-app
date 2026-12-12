# Contractor Ops — Phase 1 (v1)

In-house contractor management software, built for our own company first and designed for multiple companies from day one.

**v1 modules:** Live Job Costing · Field Receipt Capture · Crew Timesheets · Estimate Import · JobTread / QuickBooks exports, all by **CSI MasterFormat division** (01–33). Same API for the web screens, REST clients, and AI assistants (Grok and Claude via MCP).

> Status: working local build with SAMPLE data. **Proprietary.** See `LICENSE` (placeholder pending attorney review).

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
  database.py  models.py  schemas.py  seed.py
  services/  tax.py  csi.py  costing.py  operations.py   <- shared service layer (API + MCP)
  integrations/  jobtread.py  quickbooks.py  estimate_import.py
  api/main.py                                            <- FastAPI app (REST + serves frontend/)
frontend/  index.html  styles.css  app.js                <- mobile-first vanilla UI, no build step
mcp_server/server.py                                     <- MCP server (stdio + Streamable HTTP)
tests/                                                   <- pytest suite
examples/  estimate-sample.json  estimate-sample.csv  mcp-client-config.json
docs/screenshots/
```

## Run it locally
```bash
cd /workspace/contractor-ops-app
uv venv .venv && uv pip install --python .venv/bin/python -r requirements-dev.txt   # or: python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m backend.seed                       # load SAMPLE data (2 Gulf Coast jobs)
.venv/bin/uvicorn backend.api.main:app --host 0.0.0.0 --port 8000
# Web UI:   http://localhost:8000/        API docs: http://localhost:8000/docs
```
Start fresh with real jobs (this wipes the SAMPLE data):
```bash
.venv/bin/python -m backend.seed --reset-empty --company-name "Your Company LLC"
```
The seeder refuses to wipe a database that has non-sample jobs unless you pass `--force`.

Configuration lives in `.env.example`: database URL (SQLite by default, Postgres-ready), data/receipt-photo folder, optional API key, and default company.

**Docker:** `docker compose up --build` starts the API/UI on :8000 and the MCP HTTP server on :8766, with a shared `ops-data` volume. *(Not tested yet: this box has no Docker.)*

## REST API (all under `/v1`, optional `X-API-Key`)
| Endpoint | Purpose |
|---|---|
| `GET /health` | health check (open) |
| `GET/POST /v1/companies` | companies (new company gets CSI divisions automatically) |
| `GET /v1/cost-codes` | CSI MasterFormat divisions |
| `GET/POST /v1/employees`, `PATCH /v1/employees/{id}` | crew: role, burdened rate, OT multiplier (default 1.5) |
| `GET/POST /v1/jobs`, `GET/PATCH /v1/jobs/{id}`, `GET /v1/jobs/overview` | jobs (tax auto-calculated) |
| `GET/POST /v1/jobs/{id}/budget-lines` | manual budget lines |
| `GET /v1/jobs/{id}/costing` | live budget vs actual per division with alerts |
| `POST /v1/jobs/{id}/import-estimate` | JSON, CSV body, or file upload; `mode=replace/append`, `set_contract_from_total`, `contract_amount` |
| `GET/POST /v1/receipts` (multipart + photo), `GET /v1/receipts/{id}/file` | field receipts |
| `POST/PATCH /v1/receipts/{id}/status` | approve / flag / back to pending |
| `GET/POST /v1/timesheets`, `POST/PATCH /v1/timesheets/{id}/status` | crew hours |
| `GET /v1/approvals/pending` | combined approval queue |
| `GET/POST /v1/tax/ms-contractors` | tax calculator |
| `GET /v1/exports/jobtread/{job_id}?format=csv/json&include_pending=` | JobTread budget vs actual |
| `GET /v1/exports/quickbooks/{job_id}?kind=expenses/timesheets` | QuickBooks-ready CSV |
| `GET /v1/audit-log` | audit trail |

**Costing conventions:** actual = approved + pending, so field submissions show up live; approved-only numbers are also returned. Flagged items are left out until resolved. Alerts: **ok** under 85%, **warning** 85–100%, **over_budget** over 100% (or spending on a division with no budget). Labor = regular hrs × burdened rate + OT hrs × rate × OT multiplier. The rate is saved with each entry, so a later raise doesn't change past costs. Exports use **approved items only** unless `include_pending=true`.

## MCP server (Grok / Claude)
Tools: `list_jobs`, `get_job_costing`, `log_receipt`, `approve_receipt`, `log_timesheet`, `approve_timesheet`, `list_pending_approvals`, `list_cost_codes_and_crew`, `calculate_ms_contractors_tax`, `import_estimate`, `export_jobtread_report`, `export_quickbooks_csv`.
```bash
.venv/bin/python -m mcp_server.server                       # stdio (Claude Desktop / Grok / Cursor)
.venv/bin/python -m mcp_server.server --http --port 8766    # Streamable HTTP -> http://HOST:8766/mcp
```
For a stdio client config, see `examples/mcp-client-config.json`. It must point at the same database as the API. Set `CONTRACTOR_OPS_MCP_ACTOR=Claude` (or Grok) so the audit log shows which assistant acted. Before exposing the HTTP transport beyond this machine, put it behind auth or a VPN.

## Tests
```bash
.venv/bin/python -m pytest
```
Covers: multi-company isolation, exact MS tax math, CSI seeding and normalization, receipt upload → approve/flag → live costing, regular + OT burdened labor, estimate import (JSON/CSV/file), JobTread/QuickBooks exports, the web UI, every REST endpoint, API-key auth, and the MCP server (in-process, a real stdio subprocess, and the HTTP app).

## Not verified yet
- **JobTread and QuickBooks column layouts** are clean, generic formats. They have not been checked against JobTread's import templates or API schema, or against your QuickBooks import mapping. Do one test import first. `JobTreadClient` is a stub that builds the payload but makes no network calls (it needs `JOBTREAD_API_KEY`).
- SAMPLE employees, rates, vendors, and amounts are illustrative, not market pricing.
- Receipt photos are stored and attached, but there is no OCR yet: vendor, amount, and date are typed by hand.
