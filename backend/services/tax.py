"""Mississippi contractor's tax.

Rule (company policy): applies ONLY to commercial (non-residential) contracts whose pre-tax
total of all line items is OVER $10,000. Tax is figured by multiplying the pre-tax total by
1.0362694 (i.e. +3.62694%), which covers the state's 3.5% on the total including tax on the tax
(0.035 / (1 - 0.035) = 0.0362694...). Residential contracts and commercial contracts of
$10,000.00 or less carry $0.00 MS contractor's tax.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Union

MS_CONTRACTORS_TAX_MULTIPLIER = Decimal("1.0362694")
MS_CONTRACTORS_TAX_RATE = MS_CONTRACTORS_TAX_MULTIPLIER - 1          # 0.0362694 = 3.62694 %
MS_STATUTORY_RATE = Decimal("0.035")
COMMERCIAL_THRESHOLD = Decimal("10000.00")                            # tax applies when amount > this
CENT = Decimal("0.01")

Number = Union[int, float, str, Decimal]


def money(value: Number) -> Decimal:
    """Round to cents, half-up (accounting convention). floats go through str() to avoid binary noise."""
    try:
        d = value if isinstance(value, Decimal) else Decimal(str(value).replace("$", "").replace(",", "").strip())
    except InvalidOperation as exc:
        raise ValueError(f"Not a valid amount: {value!r}") from exc
    return d.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class MSTaxResult:
    pre_tax_amount: Decimal
    project_type: str
    taxable: bool
    ms_contractors_tax: Decimal
    total_with_tax: Decimal
    reason: str

    def as_dict(self) -> dict:
        return {
            "pre_tax_amount": float(self.pre_tax_amount),
            "project_type": self.project_type,
            "taxable": self.taxable,
            "multiplier": str(MS_CONTRACTORS_TAX_MULTIPLIER) if self.taxable else "1",
            "rate_percent": "3.62694" if self.taxable else "0",
            "ms_contractors_tax": float(self.ms_contractors_tax),
            "total_with_tax": float(self.total_with_tax),
            "reason": self.reason,
        }


def calculate_ms_contractors_tax(pre_tax_amount: Number, project_type: str) -> MSTaxResult:
    pt = (project_type or "").strip().lower()
    if pt not in ("commercial", "residential"):
        raise ValueError("project_type must be 'commercial' or 'residential'")
    pre = money(pre_tax_amount)
    if pre < 0:
        raise ValueError("pre_tax_amount cannot be negative")
    if pt == "residential":
        return MSTaxResult(pre, pt, False, Decimal("0.00"), pre, "Residential contract - MS contractor's tax does not apply.")
    if pre <= COMMERCIAL_THRESHOLD:
        return MSTaxResult(pre, pt, False, Decimal("0.00"), pre,
                           "Commercial contract of $10,000.00 or less - MS contractor's tax does not apply.")
    total = money(pre * MS_CONTRACTORS_TAX_MULTIPLIER)
    return MSTaxResult(pre, pt, True, total - pre, total,
                       "Commercial contract over $10,000 - pre-tax total x 1.0362694 (3.5% incl. tax on the tax).")
