"""CSI MasterFormat divisions (the ONLY cost-code system in this app)."""
from __future__ import annotations

import re

CSI_DIVISIONS: list[tuple[str, str]] = [
    ("01", "General Requirements"),
    ("02", "Existing Conditions"),
    ("03", "Concrete"),
    ("04", "Masonry"),
    ("05", "Metals"),
    ("06", "Wood, Plastics, and Composites"),
    ("07", "Thermal and Moisture Protection"),
    ("08", "Openings"),
    ("09", "Finishes"),
    ("10", "Specialties"),
    ("11", "Equipment"),
    ("12", "Furnishings"),
    ("13", "Special Construction"),
    ("14", "Conveying Equipment"),
    ("21", "Fire Suppression"),
    ("22", "Plumbing"),
    ("23", "Heating, Ventilating, and Air Conditioning (HVAC)"),
    ("25", "Integrated Automation"),
    ("26", "Electrical"),
    ("27", "Communications"),
    ("28", "Electronic Safety and Security"),
    ("31", "Earthwork"),
    ("32", "Exterior Improvements"),
    ("33", "Utilities"),
]
CSI_TITLES = dict(CSI_DIVISIONS)

_LEADING = re.compile(r"^\s*(?:div(?:ision)?\s*[.#:\-]?\s*)?(\d+)", re.IGNORECASE)


def normalize_csi_code(raw: object) -> str:
    """'9', '09', '09 Finishes', 'Division 09', '09 29 00', '092900', '09-2900' -> '09'."""
    s = str(raw if raw is not None else "").strip()
    m = _LEADING.match(s)
    if not m:
        raise ValueError(f"Could not read a CSI MasterFormat division from {raw!r}")
    digits = m.group(1)
    if len(digits) <= 2:
        code = digits.zfill(2)
    elif len(digits) in (4, 5, 6, 8):
        code = digits[:2]
    else:
        raise ValueError(f"Could not read a CSI MasterFormat division from {raw!r}")
    if code not in CSI_TITLES:
        raise ValueError(f"Division {code} is not a CSI MasterFormat division in this app "
                         f"(valid: {', '.join(CSI_TITLES)})")
    return code
