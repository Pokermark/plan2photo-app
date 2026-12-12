"""Phase 14 (v7.6.0): public, unauthenticated legal pages required for the Intuit Developer production app.

GET /eula     - End-User License Agreement for Calhoun & Co Ops / Contractor Ops
GET /privacy  - Privacy Policy (QuickBooks Online data handling)

Both are standalone, self-contained HTML (no login, no external assets) served with 200 OK. They are registered
as normal FastAPI routes *before* the SPA / static-file mount in main.py so the static mount never shadows them.
"""
from __future__ import annotations

from html import escape
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

COMPANY = "Calhoun & Co"
PRODUCT = "Calhoun & Co Ops (Contractor Ops)"
EFFECTIVE = "December 12, 2026"

_LOGO_FILE = Path(__file__).resolve().parent.parent.parent / "frontend" / "calhoun-logo.svg"


def _logo_svg() -> str:
    try:
        svg = _LOGO_FILE.read_text(encoding="utf-8")
        return svg[svg.index("<svg"):].replace("<svg ", '<svg class="plaque" ', 1)
    except Exception:  # pragma: no cover - the page must still render without the logo asset
        return '<strong class="wordmark">CALHOUN &amp; CO</strong>'


_CSS = """
:root{color-scheme:light}*{box-sizing:border-box}
body{margin:0;background:#F6F2EA;color:#1B2433;font:17px/1.6 Georgia,'Times New Roman',serif}
header{background:#002366;border-bottom:4px solid #A6977F;padding:16px 20px}
.bar{max-width:820px;margin:0 auto;display:flex;align-items:center;gap:16px;color:#F6F2EA}
.plaque{height:64px;width:auto;border-radius:10px;box-shadow:0 0 0 1px rgba(166,151,127,.6)}
.bar .t{font:600 15px/1.3 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;letter-spacing:.02em;color:#D8D0BC}
.bar .t b{display:block;font-size:19px;color:#F6F2EA;font-weight:700}
main{max-width:820px;margin:24px auto 48px;padding:0 16px}
article{background:#fff;border:1px solid #E4DDD1;border-radius:14px;padding:28px 28px 20px;box-shadow:0 2px 10px rgba(20,30,50,.06)}
h1{margin:0 0 4px;font-size:30px;color:#002366;line-height:1.2}
.meta{color:#5C6472;font:14px system-ui,sans-serif;margin:0 0 22px}
h2{font-size:20px;color:#002366;margin:26px 0 6px;padding-top:10px;border-top:1px solid #E4DDD1}
p,li{margin:8px 0}ul{padding-left:22px}
a{color:#1B3F8F}.note{background:#F1EBDD;border:1px solid #CFC3A8;border-radius:10px;padding:10px 14px;font-size:16px}
footer{max-width:820px;margin:0 auto 40px;padding:0 16px;color:#5C6472;font:14px system-ui,sans-serif;text-align:center}
footer a{margin:0 8px}
@media(max-width:560px){article{padding:20px 16px}h1{font-size:25px}.plaque{height:52px}}
"""


def _page(title: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="robots" content="index,follow"><meta name="theme-color" content="#002366">'
        f"<title>{escape(title)} &mdash; {escape(COMPANY)}</title><style>{_CSS}</style></head><body>"
        f'<header><div class="bar">{_logo_svg()}<div class="t"><b>{escape(COMPANY)} Ops</b>Contractor Ops &middot; {escape(title)}</div></div></header>'
        f"<main><article>{body}</article></main>"
        f'<footer>&copy; {escape(COMPANY)} &middot; <a href="/eula">End-User License Agreement</a> &middot; <a href="/privacy">Privacy Policy</a></footer>'
        "</body></html>"
    )


EULA_BODY = f"""
<h1>End-User License Agreement</h1>
<p class="meta">{PRODUCT} &middot; Effective {EFFECTIVE}</p>
<p class="note"><b>Summary:</b> {PRODUCT} is private, internal construction-operations software of {COMPANY}. It is licensed only to {COMPANY}
owners, employees and the subcontractors or crew members {COMPANY} invites. Its QuickBooks Online connection moves {COMPANY}&rsquo;s own accounting data between
this app and {COMPANY}&rsquo;s own QuickBooks Online company, and nowhere else.</p>

<h2>1. Agreement</h2>
<p>This End-User License Agreement (&ldquo;Agreement&rdquo;) governs your use of {PRODUCT} (the &ldquo;Software&rdquo;), operated by {COMPANY}
(&ldquo;{COMPANY},&rdquo; &ldquo;we,&rdquo; &ldquo;us&rdquo;). By signing in to or using the Software you agree to this Agreement. If you do not agree, do not use the Software.</p>

<h2>2. License and permitted users</h2>
<p>{COMPANY} grants you a limited, non-exclusive, non-transferable, revocable license to use the Software solely for {COMPANY}&rsquo;s own construction
estimating, job costing, receipts, timesheets, photos, change orders, subcontractor and related business operations. Access is by invitation only and is
limited by role (owner, project manager, bookkeeper, superintendent, field, subcontractor). You may not share your login, resell or sublicense the Software,
or use it for any other business.</p>

<h2>3. QuickBooks Online integration</h2>
<ul>
<li>The Software can connect to <b>{COMPANY}&rsquo;s own QuickBooks Online company</b> using Intuit&rsquo;s OAuth 2.0 authorization. Only an authorized {COMPANY} administrator can start or end the connection.</li>
<li>When connected, the Software may create and update customers, vendors, bills/expenses (receipts), time activities, invoices and related accounting records in QuickBooks Online, and read back the account lists and sync status it needs.</li>
<li>Data moves only between the Software and {COMPANY}&rsquo;s QuickBooks Online company. It is not sent to any third party for any other purpose.</li>
<li>You are responsible for reviewing what is synced and for the accuracy of the underlying entries. The Software&rsquo;s tax and cost figures are estimating aids and do not replace your accountant&rsquo;s review.</li>
<li>Intuit and QuickBooks are trademarks of Intuit Inc. {COMPANY} is not affiliated with or endorsed by Intuit beyond using its published developer interfaces. Your use of QuickBooks Online is also subject to Intuit&rsquo;s own terms.</li>
<li>The connection can be revoked at any time (see Section 6 and our <a href="/privacy">Privacy Policy</a>).</li>
</ul>

<h2>4. Your responsibilities</h2>
<ul>
<li>Keep your password, one-time invite links, PINs and any API keys confidential, and tell {COMPANY} promptly if you suspect misuse.</li>
<li>Enter only accurate, lawful information. Do not upload content you have no right to share, and do not attempt to bypass role-based access limits.</li>
<li>Do not interfere with, reverse engineer, or attempt to gain unauthorized access to the Software or its data.</li>
</ul>

<h2>5. Data ownership</h2>
<p>{COMPANY}&rsquo;s business data in the Software and in QuickBooks Online remains the property of {COMPANY}. The Software, its design and the {COMPANY} name and logo are
the property of {COMPANY}. Nothing in this Agreement transfers ownership of either to you.</p>

<h2>6. Termination and disconnecting</h2>
<p>{COMPANY} may suspend or end your access at any time, including when your role or engagement ends. A {COMPANY} administrator may disconnect QuickBooks Online at any time from
<b>Setup &rarr; Integrations &rarr; QuickBooks</b> in the Software (which revokes the stored authorization) and may also remove {COMPANY}&rsquo;s access from within QuickBooks Online
(Apps &rarr; My Apps) or from Intuit&rsquo;s account settings. Disconnecting stops all further syncing; records already created in QuickBooks Online remain in QuickBooks Online.</p>

<h2>7. Disclaimer of warranties</h2>
<p>The Software is provided &ldquo;as is&rdquo; and &ldquo;as available&rdquo; without warranties of any kind, express or implied, including merchantability, fitness for a particular
purpose and non-infringement. We do not warrant that the Software will be uninterrupted or error-free, or that figures it calculates or syncs are free of error.</p>

<h2>8. Limitation of liability</h2>
<p>To the fullest extent permitted by law, {COMPANY} will not be liable for indirect, incidental, special, consequential or punitive damages, or for lost profits or data,
arising from your use of the Software. Our total liability for any claim relating to the Software is limited to the amount you paid to use it, which for internal users is zero.</p>

<h2>9. Changes and governing law</h2>
<p>We may update this Agreement; the effective date above will change and continued use means you accept the update. This Agreement is governed by the laws of the State of Mississippi,
without regard to conflict-of-law rules.</p>

<h2>10. Contact</h2>
<p>Questions about this Agreement: contact the {COMPANY} office administrator through your {COMPANY} Ops account, or the {COMPANY} owner who invited you.</p>
"""

PRIVACY_BODY = f"""
<h1>Privacy Policy</h1>
<p class="meta">{PRODUCT} &middot; Effective {EFFECTIVE}</p>
<p class="note"><b>In short:</b> {COMPANY} uses this software only to run its own construction business. We do <b>not</b> sell or share your data. QuickBooks Online
data is synced only between {PRODUCT} and {COMPANY}&rsquo;s own QuickBooks Online company, and the OAuth tokens that allow it are stored encrypted.</p>

<h2>1. Who we are</h2>
<p>{PRODUCT} is internal software operated by {COMPANY}, a construction contractor on the Mississippi Gulf Coast. This policy explains what information the Software handles,
how it is used and protected, and your choices. It also covers the Software&rsquo;s connection to QuickBooks Online, provided by Intuit Inc.</p>

<h2>2. Information the Software handles</h2>
<ul>
<li><b>Account information:</b> names, email addresses, roles and hashed passwords of {COMPANY} staff and invited subcontractors.</li>
<li><b>Operations data:</b> jobs, estimates and budgets, cost codes, receipts (including photos), timesheets and clock-in/out records (with optional location and photo verification), job photos, change orders, subcontract draws and chat messages.</li>
<li><b>QuickBooks Online data (when connected):</b> the QuickBooks company identifier (realm ID), account/chart-of-accounts lists, and the customers, vendors, expenses/bills, time activities and invoices that the Software creates or updates, together with the record IDs and sync status needed to avoid duplicates.</li>
<li><b>QuickBooks authorization tokens:</b> the OAuth 2.0 access and refresh tokens Intuit issues when an administrator connects QuickBooks Online.</li>
</ul>

<h2>3. How we use it</h2>
<p>Only to operate {COMPANY}&rsquo;s business: job costing, approvals, payroll and timesheet preparation, bookkeeping, and keeping {COMPANY}&rsquo;s own books in QuickBooks Online up to date.
We do not use the data for advertising, profiling or any unrelated purpose.</p>

<h2>4. QuickBooks Online data handling</h2>
<ul>
<li>QuickBooks data is exchanged <b>solely between {PRODUCT} and {COMPANY}&rsquo;s own QuickBooks Online company</b>.</li>
<li>OAuth tokens are <b>stored encrypted</b> in the Software&rsquo;s database (authenticated encryption keyed from a server-side secret) and are never shown in the user interface, API responses or logs.</li>
<li>Connections use HTTPS. We request only the access needed to sync accounting, time and expense data.</li>
<li>We do not store your Intuit password; sign-in to Intuit happens on Intuit&rsquo;s own site.</li>
</ul>

<h2>5. No selling or sharing</h2>
<p>We <b>do not sell, rent or trade</b> personal or business data, and we <b>do not share</b> QuickBooks data with third parties. Limited disclosure happens only (a) to service providers that host or operate
the Software on our behalf under confidentiality obligations (for example cloud hosting), (b) to the {COMPANY} accountant or other advisers on {COMPANY}&rsquo;s instruction, or (c) when required by law.
Optional features that call an outside service (such as receipt text recognition or AI assistance) are controlled by {COMPANY}&rsquo;s administrators and are not given QuickBooks authorization tokens.</p>

<h2>6. Security and retention</h2>
<p>Access is role-based and requires sign-in; sessions use signed, HTTP-only cookies. We keep records for as long as {COMPANY} needs them for business, tax and legal purposes, or until
{COMPANY} deletes them. Synced QuickBooks records remain in QuickBooks Online under {COMPANY}&rsquo;s control. No system is perfectly secure; report suspected problems to your {COMPANY} administrator right away.</p>

<h2>7. Disconnecting, revocation and your rights</h2>
<ul>
<li>A {COMPANY} administrator can <b>disconnect QuickBooks Online at any time</b> from <b>Setup &rarr; Integrations &rarr; QuickBooks</b>; this asks Intuit to revoke the authorization and deletes the stored tokens from our database. Syncing stops immediately.</li>
<li>Authorization can also be revoked from within QuickBooks Online (Apps &rarr; My Apps) or from your Intuit account&rsquo;s connected-apps settings.</li>
<li>Staff and subcontractors may ask the {COMPANY} administrator to access, correct or delete their personal information in the Software, subject to records {COMPANY} must keep by law.</li>
</ul>

<h2>8. Children</h2>
<p>The Software is for business use by adults and is not directed to children.</p>

<h2>9. Changes</h2>
<p>We may update this policy; the effective date above will change when we do. See also our <a href="/eula">End-User License Agreement</a>.</p>

<h2>10. Contact</h2>
<p>Questions or requests: contact the {COMPANY} office administrator through your {COMPANY} Ops account, or the {COMPANY} owner who invited you.</p>
"""

router = APIRouter()
_HEADERS = {"Cache-Control": "public, max-age=300"}


@router.get("/eula", response_class=HTMLResponse, include_in_schema=False)
def eula_page() -> HTMLResponse:
    return HTMLResponse(_page("End-User License Agreement", EULA_BODY), headers=_HEADERS)


@router.get("/privacy", response_class=HTMLResponse, include_in_schema=False)
def privacy_page() -> HTMLResponse:
    return HTMLResponse(_page("Privacy Policy", PRIVACY_BODY), headers=_HEADERS)
