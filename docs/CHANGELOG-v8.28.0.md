# Contractor Ops v8.28.0 (Dec 15, 2026)

Rollback target: v8.27.0 (commit dd7153f). All database changes are additive (3 new tables, no column changes, no data rewrites).

## The six ranked items
1. **PO / commitment change-order log**: numbered PCO-001... per commitment, pending / approved / void. Approving adds the change to committed cost and voiding takes it back out. Committed cost is now calculated from the log instead of being typed. Amounts typed before the log are kept and shown as "typed before the log". Approved PCOs lock the commitment's typed CO amount, and nothing can be deleted. (Accounting > Commitments: "+ Change", Approve, Void.)
2. **One-tap bank fee / interest entry** from "Not in the books" lines on an imported statement. "Enter it" lets you pick the GL account (defaults 8900 Bank Charges / 9100 Interest Income), makes the journal entry and ticks the line cleared on the draft rec.
3. **Payroll worksheet PDFs**: 941 (quarter), W-2 (year) and MS 89-140 (year). Each is marked WORKSHEET - NOT AN OFFICIAL FORM. Full SSNs appear only for payroll.setup users.
4. **Job cost vs budget alerts** at 90% (near) and 100% (over), counting actual cost plus open commitments. They show on the Job Costing dashboard (this job / all jobs) and as Reports 4.4 Budget Alerts.
5. **Calhoun Field daily log**: weather, weather delay, crew and sub counts, high temperature, work done, delays, safety and deliveries. Text is added as name- and time-stamped lines, so people never overwrite each other. Photos taken with the Photo button show on the log. It works offline: the entry is queued on the phone and sent when there is signal, and a re-send of the same entry is ignored.
6. **Spanish for data-driven labels**: the GL default chart names, MasterFormat division titles, statuses and every new screen string, with English as the fallback. Combined "NN Title" cost-code labels stay in English by design (existing test).

## Bank statement import help
- An EN/ES "How to import a bank statement" panel on the Bank Rec screen.
- Ask AI knows the import. It can open Bank Rec, match an attached statement, explain every unmatched line, enter fees and interest, save the rec, and finish it only when the difference is $0.00 and you confirm.
- The guide "Using the Contractor Ops assistant", which has a bank import section.

## Ask AI does the whole program
- 90 tools in total. 46 of them make changes, and each change shows a plain-language preview card and runs only after you confirm.
- 7 voids/reversals need a **second confirmation**. 4 closing steps (finish bank rec, finalize payroll, pay app / invoice status) show the totals first.
- **No delete tools.** Role permissions are checked by the server on every call through the same services as the screens; there is no raw SQL.
- Every action is written to a new audit table (user, time, prompt, tool, result, record ids). Owners see it under Setup > Assistant activity, which reads GET /v1/ai/activity.
- File button in the chat: bank statements (CSV/OFX/QFX/QBO) and estimates (CSV/JSON/DXF). Receipt and bill photos or PDFs go to the review list. Links and PDFs appear inline, and "Show me the screen" opens the right page. Full-screen mode is available and the chat works on phones.
- The assistant is in Calhoun Field as **Ask**, limited to the phone tools: daily log, my hours, receipts, cost codes and how-to.
- It answers in the user's language (EN/ES).
- Task inventory: 59 tasks. 43 are end to end, 8 partial and 8 not possible by design (see EXCLUDED in backend/services/ai_ops.py).

## Knowledge base (backend/knowledge/)
- guide.md is the feature guide. glossary.md is the EN/ES glossary.
- architecture.md, costcodes.md and readme_features.md are generated from code with `python -m backend.knowledge.build`.
- Retrieval is BM25 with Spanish normalization. Answers cite the screen, and the assistant says when it doesn't know.
- A test fails if a tab is missing from the guide or the generated files are stale.

## Cost coding (standard CSI MasterFormat only)
- Suggestions come with a reason, alternatives and a low-confidence flag. The app's configured cost-code list is the source of truth.
- Miscode review per job.
- Reclass works through confirm-and-log, and the app learns vendor defaults from approvals and reclasses.
- The old custom "MasterCodes" files are not used.

## Database (additive only)
New tables: commitment_change_orders, ai_action_log, vendor_code_defaults. Existing tables and data are untouched.
