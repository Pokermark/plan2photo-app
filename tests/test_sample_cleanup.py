"""Sample-data purge: removes ONLY the SAMPLE-... jobs (and their dependent rows) in one transaction."""
from decimal import Decimal

from sqlalchemy import func, select

from backend import models as m
from backend.database import SessionLocal
from backend.services import sample_cleanup


def test_purge_removes_only_sample_jobs(seeded):
    cid = seeded["company_id"] if "company_id" in seeded else 1
    with SessionLocal() as s:
        cid = s.scalar(select(m.Company.id))
        real = m.Job(company_id=cid, job_number="5001", name="Ozerden Residence (#5001)", client_name="Ozerden",
                     project_type="residential", status="active", jobtread_job_id="22PhuigQjXgK")
        s.add(real)
        s.flush()
        s.add(m.JobBudgetLine(company_id=cid, job_id=real.id, csi_code="03", description="real", budget_amount=Decimal("100"),
                              source="jobtread", external_ref="jobtread:x:03:material"))
        s.add(m.Receipt(company_id=cid, job_id=real.id, csi_code="03", submitted_by="JobTread sync", vendor="V",
                        receipt_date=__import__("datetime").date(2026, 12, 1), amount=Decimal("50"),
                        payment_method="vendor_account", description="real bill", status="approved"))
        s.commit()
        real_id = real.id
        n_users = s.scalar(select(func.count(m.UserAccount.id)))
        n_codes = s.scalar(select(func.count(m.CostCode.id)))
        n_emps = s.scalar(select(func.count(m.Employee.id)))

        dry = sample_cleanup.purge(s, cid, dry_run=True)
        s.rollback()
        assert {j["job_number"] for j in dry["jobs"]} == {"SAMPLE-2601", "SAMPLE-2602"}
        assert dry["deleted"]["jobs"] == 2 and dry["deleted"].get("receipts", 0) > 0
        assert s.scalar(select(func.count(m.Job.id))) == 3            # dry run changed nothing

        out = sample_cleanup.purge(s, cid, dry_run=False)
        s.commit()
        assert out["deleted"]["jobs"] == 2
        assert [j.job_number for j in s.scalars(select(m.Job))] == ["5001"]
        assert s.scalar(select(func.count(m.Receipt.id)).where(m.Receipt.job_id == real_id)) == 1
        assert s.scalar(select(func.count(m.JobBudgetLine.id)).where(m.JobBudgetLine.job_id == real_id)) == 1
        assert s.scalar(select(func.count(m.Receipt.id)).where(m.Receipt.job_id != real_id)) == 0
        assert s.scalar(select(func.count(m.UserAccount.id))) == n_users
        assert s.scalar(select(func.count(m.CostCode.id))) == n_codes
        assert s.scalar(select(func.count(m.Employee.id))) == n_emps
        assert sample_cleanup.purge(s, cid, dry_run=False)["jobs"] == []     # idempotent
