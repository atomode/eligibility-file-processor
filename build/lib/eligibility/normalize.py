"""Pure functions that turn messy spreadsheet values into canonical ones.

Each returns (value, fixed) where `fixed` is True when the input had to be
repaired, so the pipeline can log an audit trail of every automatic change.
"""

from __future__ import annotations

import re
from datetime import date, datetime

_DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y%m%d", "%m-%d-%Y", "%d-%b-%Y")

_GENDER = {"m": "M", "male": "M", "f": "F", "female": "F", "u": "U", "x": "U", "unknown": "U"}

_TIER = {
    "ee": "EE", "employee": "EE", "employee only": "EE", "emp": "EE",
    "es": "ES", "employee + spouse": "ES", "employee+spouse": "ES", "ee+sp": "ES",
    "ec": "EC", "employee + child(ren)": "EC", "employee + children": "EC", "ee+ch": "EC",
    "fam": "FAM", "family": "FAM", "employee + family": "FAM",
}

_REL = {
    "ee": "EE", "employee": "EE", "self": "EE", "subscriber": "EE", "18": "EE",
    "sp": "SP", "spouse": "SP", "01": "SP",
    "ch": "CH", "child": "CH", "dependent": "CH", "19": "CH",
}


def clean_str(v: str | None) -> str | None:
    if v is None:
        return None
    v = re.sub(r"\s+", " ", v).strip()
    return v or None


def name(v: str | None) -> tuple[str | None, bool]:
    s = clean_str(v)
    if s is None:
        return None, False
    if s.isupper() or s.islower():
        fixed = "-".join(p.capitalize() for p in s.split("-"))
        fixed = " ".join(w[:1].upper() + w[1:] for w in fixed.split(" "))
        # keep O'Brien / McDonald style names readable
        fixed = re.sub(r"\b(O'|Mc)([a-z])", lambda m: m.group(1) + m.group(2).upper(), fixed)
        return fixed, fixed != v
    return s, s != v


def parse_date(v: str | None, past_only: bool = False) -> tuple[date | None, bool, bool]:
    """Return (date, fixed, ok). ok=False means the value was present but unparseable.

    `past_only` is for birth dates: a 2-digit year that lands in the future is
    pushed back a century ('58 means 1958, not 2058).
    """
    s = clean_str(v)
    if s is None:
        return None, False, True
    for i, fmt in enumerate(_DATE_FORMATS):
        try:
            d = datetime.strptime(s, fmt).date()
        except ValueError:
            continue
        if past_only and fmt == "%m/%d/%y" and d > date.today():
            d = d.replace(year=d.year - 100)
        return d, i != 0, True
    return None, False, False


def ssn(v: str | None) -> tuple[str | None, bool]:
    s = clean_str(v)
    if s is None:
        return None, False
    digits = re.sub(r"\D", "", s)
    if len(digits) == 8:  # Excel ate the leading zero
        digits = "0" + digits
    return digits, digits != s


def gender(v: str | None) -> tuple[str | None, bool]:
    s = clean_str(v)
    if s is None:
        return None, False
    g = _GENDER.get(s.lower())
    return (g, g != s) if g else (s, False)


def tier(v: str | None) -> tuple[str | None, bool]:
    s = clean_str(v)
    if s is None:
        return None, False
    t = _TIER.get(s.lower())
    return (t, t != s) if t else (s.upper(), False)


def relationship(v: str | None) -> tuple[str | None, bool]:
    s = clean_str(v)
    if s is None:
        return None, False
    r = _REL.get(s.lower())
    return (r, r != s) if r else (s.upper(), False)


def zip_code(v: str | None) -> tuple[str | None, bool]:
    s = clean_str(v)
    if s is None:
        return None, False
    digits = re.sub(r"\D", "", s)
    if len(digits) in (3, 4, 7, 8):  # Excel stripped leading zeros from a NJ/MA/CT zip
        digits = digits.zfill(5 if len(digits) <= 5 else 9)
    out = digits[:5]
    return out, out != s


def plan_code(v: str | None) -> tuple[str | None, bool]:
    s = clean_str(v)
    if s is None:
        return None, False
    out = re.sub(r"[\s_]+", "-", s.upper())
    return out, out != s
