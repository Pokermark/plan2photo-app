from decimal import Decimal

import pytest

from backend.services.tax import (MS_CONTRACTORS_TAX_MULTIPLIER, MS_STATUTORY_RATE, calculate_ms_contractors_tax,
                                  money)


def test_multiplier_is_3_5_percent_including_tax_on_tax():
    assert MS_CONTRACTORS_TAX_MULTIPLIER == Decimal("1.0362694")
    grossed_up = MS_STATUTORY_RATE / (1 - MS_STATUTORY_RATE)          # 0.03626943...
    assert abs(grossed_up - Decimal("0.0362694")) < Decimal("0.0000001")


def test_commercial_over_10k_exact():
    r = calculate_ms_contractors_tax("486500.00", "commercial")
    assert r.taxable
    assert r.total_with_tax == Decimal("504145.06")            # 486,500 x 1.0362694 = 504,145.0631
    assert r.ms_contractors_tax == Decimal("17645.06")
    assert r.total_with_tax == money(Decimal("486500") * Decimal("1.0362694"))


def test_commercial_just_over_10k():
    r = calculate_ms_contractors_tax("10000.01", "commercial")
    assert r.taxable and r.total_with_tax == Decimal("10362.70") and r.ms_contractors_tax == Decimal("362.69")


def test_commercial_exactly_10k_is_zero():
    r = calculate_ms_contractors_tax(10000, "commercial")
    assert not r.taxable and r.ms_contractors_tax == Decimal("0.00") and r.total_with_tax == Decimal("10000.00")


def test_commercial_under_10k_is_zero():
    r = calculate_ms_contractors_tax("9999.99", "commercial")
    assert r.ms_contractors_tax == 0 and r.total_with_tax == Decimal("9999.99")


def test_residential_over_10k_is_zero():
    r = calculate_ms_contractors_tax("412000", "residential")
    assert not r.taxable and r.ms_contractors_tax == 0 and r.total_with_tax == Decimal("412000.00")


@pytest.mark.parametrize("amount", ["10000.02", "25000", "123456.78", "1000000", "15000.5"])
def test_commercial_formula_holds(amount):
    r = calculate_ms_contractors_tax(amount, "commercial")
    assert r.total_with_tax == money(Decimal(amount) * Decimal("1.0362694"))
    assert r.ms_contractors_tax == r.total_with_tax - money(amount)


def test_bad_inputs():
    with pytest.raises(ValueError):
        calculate_ms_contractors_tax(-1, "commercial")
    with pytest.raises(ValueError):
        calculate_ms_contractors_tax(50000, "industrial")
    with pytest.raises(ValueError):
        calculate_ms_contractors_tax("abc", "commercial")


def test_job_tax_recalculates_on_type_change(seeded):
    from backend.database import session_scope
    from backend.services import operations as ops
    with session_scope() as s:
        cid, jid = seeded["company_id"], seeded["biloxi_job_id"]
        job = ops.get_job(s, cid, jid)
        assert job.ms_contractors_tax == Decimal("17645.06")
        ops.update_job(s, cid, jid, {"project_type": "residential"})
        assert job.ms_contractors_tax == 0 and job.total_contract_amount == Decimal("486500.00")
        ops.update_job(s, cid, jid, {"project_type": "commercial", "pre_tax_contract_amount": "10000"})
        assert job.ms_contractors_tax == 0
