# Contractor Ops user guide (for the Ask AI assistant and for people)

How to read this guide: every section starts with the screen it is on (Tab > Sub-tab) and a marker like [tab:dashboard]
or [sub:cash-rec] that the build check uses to make sure every screen is covered. When the assistant answers from this
guide it names the screen. If something is not in this guide, the README feature notes or the architecture map, the
assistant says it does not know instead of guessing.

## Signing in, roles and languages [tab:setup] [sub:users] [sub:groups] [sub:menus]
Screen: sign-in page; Setup > User Logins & Roles; Setup > Security (Security Groups, User List, Window & Menu Access).
- Everyone signs in with email and password. Roles: Owner, Project Manager (PM), Bookkeeper, Superintendent, Field, Subcontractor.
- What each person can see and do comes from Security Groups (Sage 100 Contractor style). A screen you can't use is hidden;
  the server refuses it too. The Ask AI assistant uses exactly the same rights.
- "Field App Only" logins can only use the Calhoun Field phone app.
- English / Español buttons in the top bar switch the whole app (and the assistant's answers) between English and Spanish.
- Common mistakes: sharing a login (every approval records the signed-in name); asking the assistant for something your
  role can't do (it will tell you who can).

## Job Costing dashboard [tab:dashboard]
Screen: Job Costing (first tab). Pick the job in the job picker at the top.
- Cards: contract, approved change orders, revised contract, MS contractor's tax, actual cost, committed cost, projected
  cost and projected gross profit (money cards only for roles that may see them).
- Budget vs Actual by CSI Division table: budget, actual, % spent with OK (<85%), Warning (85-100%) and Over Budget dots.
- Budget alerts panel (v8.28.0): cost codes at 90% or more of budget INCLUDING committed cost (actual + open POs /
  subcontracts). Red = 100% or more, amber = 90-99%. The full list for every job is Reports > Budget alerts.
- Tap an underlined number to drill down to the records behind it (receipts, bills, pay apps, labor).
- Why is a number what it is: actual = approved receipts / bills + approved or paid sub pay apps (gross) + approved labor
  (burdened). Committed = POs + subcontracts + their approved change orders. Projected = the larger of revised budget and
  actual + open commitments.

## Receipts and vendor bills [tab:receipts]
Screen: Receipts.
1. Snap or upload the receipt photo (or PDF). The app reads vendor, date and total (OCR) - check them.
2. Pick the job. The CSI division is filled in from the description and vendor - change it if wrong.
3. Save. It is Pending until someone with the approve right approves or flags it on the approval queue.
- Ask AI > "Read receipts & bills" reads many photos / PDFs / emailed bills at once into a review list; nothing posts until
  you approve the rows.
- Common mistakes: wrong job; leaving a receipt pending (it isn't in actual cost); coding fuel or rentals to a trade
  division (they are 01 General Requirements unless they are for one trade's work).

## Timesheets and the time clock [tab:timesheets]
Screen: Timesheets (office) and Calhoun Field (crew phones).
- Crews clock in / out on Calhoun Field with the job, what they are working on and GPS. Each punch becomes a pending
  timesheet line coded to a CSI division.
- The office approves or flags hours. Punches outside the job's geofence with an excuse note wait for review.
- Labor cost = hours x the burdened rate saved when the hours were logged (overtime x the OT multiplier).
- Common mistakes: approving hours with the wrong cost code (fix the code before approving); editing a rate and
  expecting old hours to change (they keep the old rate).

## Job Photos [tab:photos]
Screen: Job Photos. Photos from the office or Calhoun Field, by job and type. Photos also show on the day's daily log.

## Schedule & Daily Logs [tab:fieldops] [sub:logs] [sub:schedule]
Screen: Schedule & Logs > Daily Field Logs / Job Schedule.
- One daily log per job per day: weather, high temperature, weather delay, crew count, sub count, work completed,
  deliveries, delays, safety, visitors, and the day's photos. Weekly report PDF for the owner.
- Crews can now fill the daily log from Calhoun Field (v8.28.0): their words are added as stamped lines, so two people
  never overwrite each other.
- Job Schedule: tasks with start / end, % complete, milestones and finish-to-start predecessors; late tasks are flagged.

## RFIs, Submittals and Punch Lists [tab:closeout] [sub:rfis] [sub:submittals] [sub:punch]
Screen: RFIs & Punch. Numbered RFIs (question, answer, due date), submittals (with resubmittals) and punch items
(assignable to subs, signed off). Printable logs and PDFs.

## Plan Room [tab:plans]
Screen: Plan Room. Plan sheets and revisions by job. (Drawings are not created by the assistant.)

## Bids [tab:bids]
Screen: Bids (estimating rights).
- Each bid: project / job name, owner or GC, due date and time (Central), linked estimate and amount, commercial or residential.
- Invite subs on a bid and track each one: invited, bidding, declined, quote received (with the amount).
- Outcome: pending, won, lost or no-bid. Bids due within 72 hours are highlighted; past-due bids are flagged.
- A won bid shows 'Turn into a job' - through its estimate when one is linked (budget lines and MS tax by contract type), otherwise a new job.
- Ask AI can do all of this too: list_bids, create_bid, update_bid, add_bid_invite, update_bid_invite, convert_bid_to_job.

## Estimating and proposals [tab:estimating] [sub:estimates] [sub:import]
Screen: Estimating > Estimates & Proposals / Import Estimate.
- Build an estimate from CSI lines (quantity x unit cost, markup), see the MS contractor's tax, print the branded proposal.
- Import Estimate: AI JSON, CSV, PlanSwift CSV or DXF takeoff - new estimate or append to one.
- Convert to Job: makes (or updates) the job and loads the estimate as the job budget by CSI division.
- Ask AI can import an attached estimate file and convert an estimate to a job after you confirm.

## Rendering [tab:rendering]
Screen: Rendering. Draft and final house / commercial renderings from the render service. Ask AI can start a draft only;
a person approves the final on the tab. v8.29.1: type changes in plain words under a draft ("Changes to make", EN or ES),
tap Preview changes, then Confirm for a new draft revision (1280x720); "Go back to this draft" brings back any earlier one.
See "Changing a draft rendering in plain words".

## On-Screen Takeoff [tab:takeoff]
Screen: Takeoff. Measure PDF plans (linear, area, count, wall), assemblies, then Send to Estimate.

## Change orders and subcontracts [tab:cos]
Screen: COs & Subs.
- Owner change orders: CO-001... per job, draft -> submitted -> approved / rejected. Revised contract = original + approved
  COs; MS contractor's tax is refigured on the revised total (commercial over $10,000 only, x 1.0362694). PDF for the owner
  to sign.
- Subcontracts: sub, CSI division, scope, contract, retainage % (10% commercial default). PDF for the sub to sign.
- Sub Change Orders (SCO-001...): add or deduct, pending until approved; approve adds to the sub's contract; void takes an
  approved one back out. Refused below what is already billed.
- Sub draws / pay apps: gross, retainage held = gross x %, net payable. Pending -> approved -> paid, or flagged. A draw over
  the remaining balance is refused (issue a sub change order first). Lien waivers / COI holds can block approval.

## Accounting: Job Cost Ledger [tab:accounting] [sub:ledger]
Screen: Accounting > Job Cost Ledger. Every cost record of a job by CSI division and cost type (material, labor,
equipment, subcontract, other) with filters and CSV. Budget, committed, actual, pending, open commitments, projected
final cost and variance per division, and sub-code rows.

## Accounting: Commitments (POs & Subs) and PO change orders [sub:commitments]
Screen: Accounting > Commitments (POs & Subs).
- A commitment is a purchase order or subcontract: original amount, approved changes, revised amount, billed, paid,
  retainage held, remaining.
- PO change orders (v8.28.0): tap "+ Change" on a commitment to log PCO-001, PCO-002... (add or deduct, pending until
  approved). Approve adds it to the commitment's approved changes; Void takes an approved one back out. Once a commitment
  has a change log, its approved-changes number is locked (calculated from the log) so job cost vs budget can't drift.
  Amounts typed before v8.28.0 stay and show as "typed before the log".
- PDF button prints the PO / subcontract for signature.

## Accounting: Progress Billing & WIP [sub:billing]
Screen: Accounting > Progress Billing & WIP. Owner invoices (draws): gross, retainage %, retainage withheld, net due;
draft -> sent -> paid. WIP schedule: percent complete (cost to date / estimated cost), earned revenue, over / under billing.

## Accounting: CSI Sub-Codes [sub:subcodes]
Screen: Accounting > CSI Sub-Codes. Finer codes inside a CSI division for a job (e.g. 09-100 Drywall hang). Optional.

## Accounting: Compliance & Waivers [sub:compliance]
Screen: Accounting > Compliance & Waivers. COIs, W-9s, MS licenses with expirations; lien waivers per draw. Missing items
can put a payment hold on sub draws (owners may override with a reason, logged).

## Accounting: AIA Pay Apps & Aging [sub:aia]
Screen: Accounting > AIA Pay Apps & Aging. AIA G702 / G703 style pay applications per job: schedule of values lines,
work completed this period, stored materials, retainage on work and stored, previous certificates, current payment due;
draft -> submitted -> approved -> paid; PDF. AR and AP aging (current, 1-30, 31-60, 61-90, over 90).

## Accounting: Chart of Accounts, Trial Balance, GL Inquiry, Journal [sub:gl-coa] [sub:gl-tb] [sub:gl-inq] [sub:gl-je]
Screen: Accounting > Chart of Accounts / Trial Balance / GL Inquiry / Journal.
- Sage-style 4-digit accounts: 1000 cash, 1110 AR, 2000 AP, 4000 contract income, 5100-5500 direct job cost by cost type,
  7000s overhead, 8000s admin (8900 Bank Charges), 9100 Interest Income.
- Journal: balanced journal transactions (debits = credits), open periods only; dedicated accounts (AR / AP) only take
  postings from invoices; direct-expense lines need a job. Void makes a reversing entry - nothing is deleted.
- Receipts, bills, invoices, pay apps and payroll post to the GL automatically.

## Accounting: Vendor Payments & Checks, Check Register [sub:cash-pay] [sub:cash-reg]
Screen: Accounting > Vendor Payments & Checks / Check Register.
- Pick open bills / pay apps to pay, then print checks (or EFT / hand-written). Checks wait in the register until printed.
- Void a printed check with a void date (a reversing entry). A check that cleared on a finished bank rec can't be voided.

## Accounting: Bank Reconciliation and bank statement import [sub:cash-rec]
Screen: Accounting > Bank Reconciliation.
How to import a bank statement:
1. On your bank's website open the account, choose Download / Export transactions, pick the statement dates, and choose
   CSV (Excel), OFX, QFX (Quicken) or QBO (QuickBooks Web Connect). Most banks (Hancock Whitney, Regions, Trustmark, The
   First, Chase, BankPlus...) offer at least CSV.
2. In Bank Reconciliation pick the cash account and type the statement date (the last day on the statement).
3. Tap "Import bank statement" and pick the file. Nothing is saved yet.
4. Read the results: Matched = same check number and amount, or same amount within a few days (safe to tick).
   Check these = more than one possible match or far apart in date - look before you tick. Not in the books = on the
   bank but not in Contractor Ops (bank fees, interest, a deposit nobody entered).
5. Tap "Tick the matched items", then "Use the bank ending balance".
6. For each Not in the books line that is a fee or interest, tap "Enter it" (v8.28.0): it suggests 8900 Bank Charges for
   money out and 9100 Interest Income for money in (you can pick another account), posts the journal entry and ticks it.
7. When Difference is $0.00 tap Finish Reconciliation. Use Save (trial) to stop part-way and come back later.
- Save vs Finish: Save keeps your ticks as a draft; Finish locks the statement (only the latest finished one can be reopened).
- Ask AI can do the same: attach the statement in the assistant, it matches, enters fees after you confirm, and shows
  the totals and difference before it finishes (you confirm).
- Common mistakes: wrong statement date (lines after it are left out); ticking "Check these" lines without looking;
  finishing with a difference (the app refuses).

## Accounting: Vendors & 1099s [sub:cash-1099]
Screen: Accounting > Vendors & 1099s. Vendor list with 1099 setup (federal ID, box), 1099 report, CSV and PDF.

## Accounting: Payroll [sub:payroll]
Screen: Accounting > Payroll.
- Payroll cycle: New payroll (period, check date) -> it pulls approved hours -> review each paycheck (federal, FICA,
  Medicare, Mississippi withholding) -> Recalculate -> Finish (posts and creates paychecks) -> print checks / direct deposit
  file. Void a paycheck makes a reversing entry.
- Reports and worksheets: register, 941, 940, MS withholding, MS unemployment, W-2 data; PDF worksheets for 941, W-2 and
  the Mississippi annual reconciliation (Form 89-140) - worksheets to transcribe or check, not official forms; nothing is
  e-filed.

## Reports [tab:reports]
Screen: Reports. Sage-style numbered menu: trial balance, balance sheet, income statement, GL detail, AR / AP aging,
vendor payments, 1099 summary, job cost summary, job cost by division, WIP schedule, payroll register, budget alerts.
Print / PDF / CSV need the Print right. Ask AI shows the same reports as cards with PDF / CSV links.

## Team Chat [tab:chat]
Screen: Team Chat. Channels and direct messages, with translation between English and Spanish.

## Exports [tab:tools]
Screen: Exports. CSV exports for JobTread and QuickBooks (generic layouts - test an import first).

## My Jobs (subcontractor portal) [tab:myjobs]
Screen: My Jobs (subcontractor logins only). A sub sees their own jobs, uploads COIs / W-9s / invoices / photos and punch items.

## Setup [tab:setup]
Screen: Setup. Company, jobs and budgets, crew and burdened rates, user logins, integrations (JobTread sync, QuickBooks),
labor burden, compliance settings, themes. Owners also see Assistant activity (every Ask AI action: who, when, what was
asked, what was done, record ids).

## Calhoun Field phone app
Screen: /field on the phone (Add to Home Screen). Clock in / out with job, cost code and GPS; receipts with photo; job
photos; notes; daily log (weather, crew count, work done, notes, photos); "My hours this week". Works offline: entries
wait on the phone and send when there is signal. Ask AI is in Calhoun Field too (hours, daily log, help).

## Using the Ask AI assistant
Screen: Ask AI button (top bar on every screen; full-screen button inside the drawer; also in Calhoun Field).
- Ask in plain English or Spanish. It answers from this guide and from live data your role may see, and names the screen.
- Every change shows a preview card (what, which job, amounts) and runs only after you tap Confirm. Voids need a second
  Confirm. Finishing a bank rec, payroll run or pay app shows the totals first and needs your Confirm.
- Nothing is ever deleted by the assistant; it voids or reverses through the normal void paths.
- Attach files with the file button (the page icon next to the message box): bank statements (CSV / OFX / QFX / QBO), receipts and bills (photos / PDF), estimates
  (CSV / JSON / DXF). Results and PDFs show in the chat with download links.
- Guided flows: "do month-end", "run payroll", "reconcile the bank", "close out a job", "set up a new job".
- Every assistant action is in Setup > Assistant activity (owners).

## Concepts: MS contractor's tax
Mississippi contractor's tax: commercial contracts over $10,000 only. Multiply the pre-tax total by 1.0362694 (3.5% of
the total including the tax itself = 3.62694% of pre-tax). Residential, or $10,000 and under: no contractor's tax. Each
change order's tax is the difference it makes to the revised total, frozen at approval.

## Concepts: retainage
Retainage is the part of each billing held back until the job is finished (often 10% on commercial). On owner billing it
is a receivable you collect at completion; on sub pay apps it is a payable (2010 Retainage Payable) you pay the sub at the
end. Net payable = gross - retainage.

## Concepts: committed cost and job cost vs budget
Committed cost = what you have agreed to pay (POs, subcontracts and their approved change orders) whether billed or not.
Open commitment = committed - billed. Exposure for alerts = actual + open commitments. A cost code is "near" at 90% of its
revised budget and "over" at 100%.

## Concepts: WIP (work in progress) schedule
Percent complete = cost to date / estimated total cost. Earned revenue = percent complete x revised contract. Over billed
(billings in excess of costs, 2300) when billed > earned; under billed (costs in excess of billings, 1310) when earned > billed.

## Concepts: AIA G702 / G703
G703 is the continuation sheet: schedule of values lines with work completed previously and this period, stored
materials, % complete, balance to finish, retainage. G702 is the summary: original contract, net change orders,
contract sum to date, total completed and stored, retainage, previous certificates, current payment due.

## Concepts: payroll taxes, 941, W-2, Mississippi
941 (quarterly): wages, federal income tax withheld, social security (12.4% on wages up to the wage base) and Medicare
(2.9%, plus 0.9% additional over $200,000). W-2 (yearly, per employee): boxes 1-6 federal, 15-17 state. Mississippi:
state withholding returns during the year and the annual reconciliation (Form 89-140) that ties W-2 totals to what was
withheld. MS unemployment (SUTA) uses the rate MDES assigns. Contractor Ops makes worksheets; your payroll service or MS
TAP / IRS filing does the filing.

## Concepts: cost types
Material (1), Labor (2), Equipment (3), Subcontract (4), Other (5). GL 5100-5500 are the direct-cost accounts by cost type.

## Guided flow: month-end close
1. Approvals: clear pending receipts, bills, timesheets, punches waiting for review and sub draws.
2. Bills and pay apps: enter missing vendor bills; approve sub pay apps (check lien waivers / COIs).
3. Owner billing: create the month's progress invoices / AIA pay apps; mark payments received.
4. Bank: reconcile every cash account through the month-end statement (import the statement, enter fees / interest,
   finish at $0.00 difference).
5. Payroll: every payroll run for the month finished; payroll liabilities match the GL.
6. Job cost: review budget alerts and possible miscoded entries; reclass with confirmation.
7. WIP: run the WIP schedule; book over / under billing if your accountant wants it.
8. Reports: trial balance, income statement, balance sheet, AP / AR aging, job cost summary (PDF).

## Guided flow: payroll cycle
1. Make sure hours for the period are approved (Timesheets). 2. New payroll run (period, check date). 3. Review paychecks
and notes (missing W-4 / rate). 4. Recalculate if you change anything. 5. Finish (assistant shows gross, taxes, net, count
and asks you to confirm). 6. Print checks / direct deposit file. 7. Quarter end: 941 and MS withholding worksheets; year
end: W-2 and 89-140 worksheets.

## Guided flow: new job setup
Create the job (number, name, client, commercial or residential, contract amount) -> budget (convert the estimate, or add
budget lines by CSI division) -> subcontracts and POs (commitments) -> schedule -> compliance documents for subs.

## Guided flow: job closeout
Final pay apps and owner billing; release retainage (owner and subs, after lien waivers); punch list signed off; final
daily log; job status = completed; final job cost and WIP review.
