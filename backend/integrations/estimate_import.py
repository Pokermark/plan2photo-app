"""Parse CSI MasterFormat estimate line items from JSON or CSV (e.g. an AI estimating tool such as Grok).

JSON accepted:
  [{"csi_code": "03", "description": "Slab on grade", "amount": 18500}, ...]
  {"line_items": [...], "mode": "replace", "set_contract_from_total": false, "contract_amount": 486500}
  Each item may use csi_code | division | cost_code | code, and amount | budget | budget_amount | total
  (or quantity x unit_cost).
CSV accepted: header row with the same column names (case-insensitive). '$' and ',' are allowed in amounts.
"""
from __future__ import annotations

import csv
import io
import json
from decimal import Decimal, InvalidOperation
from typing import Any

CODE_KEYS = ("csi_code", "csi", "division", "cost_code", "code", "csi_division", "masterformat")
DESC_KEYS = ("description", "desc", "item", "name", "scope")
AMOUNT_KEYS = ("amount", "budget_amount", "budget", "total", "extended", "line_total", "cost")
QTY_KEYS = ("quantity", "qty")
UNIT_KEYS = ("unit_cost", "unit_price", "rate")


class EstimateParseError(ValueError):
    pass


def _first(d: dict, keys) -> Any:
    for k in keys:
        if k in d and str(d[k]).strip() != "":
            return d[k]
    return None


def _dec(v: Any, label: str) -> Decimal:
    s = str(v).strip().replace("$", "").replace(",", "")
    try:
        return Decimal(s)
    except InvalidOperation:
        raise EstimateParseError(f"{label}: '{v}' is not a number")


def normalize_line(raw: dict, i: int) -> dict:
    d = {str(k).strip().lower().replace(" ", "_"): v for k, v in raw.items() if k is not None}
    code = _first(d, CODE_KEYS)
    if code is None:
        raise EstimateParseError(f"Line {i}: missing CSI division (csi_code)")
    amt = _first(d, AMOUNT_KEYS)
    if amt is None:
        q, u = _first(d, QTY_KEYS), _first(d, UNIT_KEYS)
        if q is None or u is None:
            raise EstimateParseError(f"Line {i}: missing amount")
        amount = _dec(q, f"Line {i} quantity") * _dec(u, f"Line {i} unit_cost")
    else:
        amount = _dec(amt, f"Line {i} amount")
    return {"csi_code": str(code).strip(), "description": str(_first(d, DESC_KEYS) or "").strip(), "amount": amount}


def parse_json_payload(payload: Any) -> tuple[list[dict], dict]:
    options: dict = {}
    if isinstance(payload, dict):
        items = payload.get("line_items") or payload.get("lines") or payload.get("items")
        for k in ("mode", "set_contract_from_total", "contract_amount"):
            if k in payload:
                options[k] = payload[k]
    else:
        items = payload
    if not isinstance(items, list) or not items:
        raise EstimateParseError("JSON estimate must be a list of line items or {\"line_items\": [...]}")
    return [normalize_line(x, i) for i, x in enumerate(items, start=1) if isinstance(x, dict)], options


def parse_json_text(text: str) -> tuple[list[dict], dict]:
    try:
        return parse_json_payload(json.loads(text))
    except json.JSONDecodeError as exc:
        raise EstimateParseError(f"Invalid JSON: {exc}")


def parse_csv_text(text: str) -> list[dict]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise EstimateParseError("CSV has no header row")
    lines = []
    for i, row in enumerate(reader, start=1):
        if not any(str(v or "").strip() for v in row.values()):
            continue
        lines.append(normalize_line(row, i))
    if not lines:
        raise EstimateParseError("CSV has no line items")
    return lines
