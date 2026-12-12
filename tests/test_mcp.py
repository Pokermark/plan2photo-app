import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters

ROOT = Path(__file__).resolve().parent.parent
REQUIRED = {"list_jobs", "get_job_costing", "log_receipt", "approve_receipt", "log_timesheet",
            "calculate_ms_contractors_tax", "export_jobtread_report"}
EXTRA = {"approve_timesheet", "import_estimate", "export_quickbooks_csv", "list_pending_approvals",
         "list_cost_codes_and_crew"}


def payload(res) -> dict:
    d = res.model_dump(mode="json", by_alias=True)
    assert not d.get("isError"), d
    sc = d.get("structuredContent")
    if sc:
        return sc["result"] if set(sc) == {"result"} else sc
    return json.loads(d["content"][0]["text"])


def test_in_process_tools(seeded):
    from mcp_server import server

    async def run():
        async with Client(server.mcp) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            assert REQUIRED | EXTRA <= set(tools)
            for t in tools.values():
                assert t.description and t.input_schema["type"] == "object"
            jobs = payload(await c.call_tool("list_jobs", {}))["jobs"]
            assert len(jobs) == 2
            jid = seeded["biloxi_job_id"]
            r = payload(await c.call_tool("log_receipt", {"job_id": jid, "csi_code": "10", "vendor": "Sign shop",
                                                          "amount": 812.5, "receipt_date": "2026-12-10",
                                                          "description": "ADA signage", "submitted_by": "Claude"}))
            assert r["status"] == "pending"
            cost = payload(await c.call_tool("get_job_costing", {"job_id": jid}))
            d10 = next(d for d in cost["divisions"] if d["csi_code"] == "10")
            assert d10["actual_materials"]["pending"] == 812.5
            a = payload(await c.call_tool("approve_receipt", {"receipt_id": r["id"], "status": "approved",
                                                              "reviewed_by": "Grok"}))
            assert a["approved_by"] == "Grok"
            t = payload(await c.call_tool("log_timesheet", {"job_id": jid, "csi_code": "10",
                                                            "employee_id": seeded["employee_ids"]["Jamal Carter"],
                                                            "work_date": "2026-12-10", "regular_hours": 8,
                                                            "overtime_hours": 1}))
            assert t["labor_cost"] == 8 * 34 + 1 * 34 * 1.5
            at = payload(await c.call_tool("approve_timesheet", {"entry_id": t["id"]}))
            assert at["status"] == "approved"
            imp = payload(await c.call_tool("import_estimate", {"job_id": jid, "mode": "append",
                                                                "line_items": [{"csi_code": "11", "amount": 2500}]}))
            assert imp["lines_imported"] == 1
            jt = payload(await c.call_tool("export_jobtread_report", {"job_id": jid, "format": "csv"}))
            assert jt["csv"].startswith("Job Number,")
            qb = payload(await c.call_tool("export_quickbooks_csv", {"job_id": jid, "kind": "timesheets"}))
            assert "Labor Cost" in qb["csv"]
            bad = (await c.call_tool("log_receipt", {"job_id": 999, "csi_code": "03", "vendor": "x", "amount": 1,
                                                     "receipt_date": "2026-12-10"})).model_dump(by_alias=True)
            assert bad["isError"]
        from backend.database import session_scope
        from backend.services import operations as ops
        with session_scope() as s:
            log = ops.list_audit_log(s, seeded["company_id"])
            assert any(x["channel"] == "mcp" and x["action"] == "receipt.approved" for x in log)
    asyncio.run(run())


def test_stdio_server_lists_and_runs_tools(seeded, env):
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "mcp_server.server"], cwd=str(ROOT),
        env={"CONTRACTOR_OPS_DATABASE_URL": os.environ["CONTRACTOR_OPS_DATABASE_URL"],
             "CONTRACTOR_OPS_DATA_DIR": str(env), "PYTHONPATH": str(ROOT)})

    async def run():
        async with Client(params) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert REQUIRED <= names
            cost = payload(await c.call_tool("get_job_costing", {"job_id": seeded["biloxi_job_id"]}))
            assert cost["job"]["ms_contractors_tax"] == 17645.06
            assert {d["csi_code"]: d["alert"] for d in cost["divisions"]}["02"] == "over_budget"
            tax = payload(await c.call_tool("calculate_ms_contractors_tax",
                                            {"pre_tax_amount": 486500, "project_type": "commercial"}))
            assert tax["ms_contractors_tax"] == 17645.06 and tax["total_with_tax"] == 504145.06
            res = payload(await c.call_tool("calculate_ms_contractors_tax",
                                            {"pre_tax_amount": 412000, "project_type": "residential"}))
            assert res["ms_contractors_tax"] == 0
    asyncio.run(run())


def test_streamable_http_app_builds():
    from mcp_server import server
    app = server.mcp.streamable_http_app()
    assert any(getattr(r, "path", "") == "/mcp" for r in app.routes)
