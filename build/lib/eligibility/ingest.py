"""Read employer census files and carrier rosters into canonical Enrollment rows.

Every employer sends a slightly different spreadsheet, so headers are matched
against an alias list instead of fixed positions. Adding a new employer layout
usually means adding one alias, not writing new code.
"""

from __future__ import annotations

import csv
import hashlib
import logging
from pathlib import Path

from . import normalize as n
from .models import Enrollment, Issue, Severity

log = logging.getLogger(__name__)

CENSUS_ALIASES: dict[str, tuple[str, ...]] = {
    "member_id": ("member id", "employee id", "emp id", "member_id", "id"),
    "subscriber_id": ("subscriber id", "subscriber_id", "sub id", "employee id (subscriber)"),
    "relationship": ("rel", "relationship", "relation", "rel code"),
    "first_name": ("first name", "first", "fname", "first_name"),
    "last_name": ("last name", "last", "lname", "last_name"),
    "ssn": ("ssn", "social", "social security number", "ssn/tin"),
    "dob": ("birth date", "dob", "date of birth", "birthdate"),
    "gender": ("sex", "gender"),
    "plan_code": ("plan", "plan code", "benefit plan", "plan_code"),
    "tier": ("tier", "coverage tier", "coverage level", "cov level"),
    "effective_date": ("coverage start", "effective date", "eff date", "start date"),
    "termination_date": ("coverage end", "term date", "termination date", "end date"),
    "zip_code": ("zip", "zip code", "postal code", "zipcode"),
}

CARRIER_ALIASES: dict[str, tuple[str, ...]] = {
    "member_id": ("member_id",),
    "subscriber_id": ("sub_id",),
    "relationship": ("rel_cd",),
    "first_name": ("fname",),
    "last_name": ("lname",),
    "dob": ("dob",),
    "gender": ("gender",),
    "plan_code": ("plan_id",),
    "tier": ("cov_level",),
    "effective_date": ("eff_dt",),
    "termination_date": ("term_dt",),
    "premium": ("premium",),
}


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _map_headers(headers: list[str], aliases: dict[str, tuple[str, ...]]) -> dict[str, str]:
    norm = {h.strip().lower().lstrip("﻿"): h for h in headers}
    mapping: dict[str, str] = {}
    for canon, options in aliases.items():
        for opt in options:
            if opt in norm:
                mapping[canon] = norm[opt]
                break
    return mapping


def _getter(raw: dict[str, str], mapping: dict[str, str]):
    def get(canon: str) -> str | None:
        return raw.get(mapping[canon]) if canon in mapping else None
    return get


def _fix(issues: list[Issue], row: int, mid: str | None, fld: str, raw: str | None, new) -> None:
    shown = "9 digits, no dashes" if fld == "ssn" else repr(new)  # never echo an SSN
    issues.append(Issue(row, mid, "AUTO_FIX", Severity.FIX, fld, f"normalized to {shown}", raw))


def read_census(path: Path) -> tuple[list[Enrollment], list[Issue]]:
    """Parse a census CSV. Normalization fixes are returned as FIX-severity issues."""
    issues: list[Issue] = []
    rows: list[Enrollment] = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        mapping = _map_headers(reader.fieldnames or [], CENSUS_ALIASES)
        missing = [c for c in ("member_id", "plan_code", "tier") if c not in mapping]
        if missing:
            raise ValueError(f"{path.name}: cannot find required columns {missing}")
        log.info("census header map: %s", mapping)

        for i, raw in enumerate(reader, start=2):  # row 1 is the header
            if not any((v or "").strip() for v in raw.values()):
                continue  # trailing blank lines from Excel
            get = _getter(raw, mapping)
            mid = n.clean_str(get("member_id"))
            e = Enrollment(row_num=i, member_id=mid, raw={k: v or "" for k, v in raw.items()})
            e.subscriber_id = n.clean_str(get("subscriber_id")) or (mid.split("-")[0] if mid else None)

            for fld, fn in (
                ("first_name", n.name), ("last_name", n.name), ("ssn", n.ssn),
                ("gender", n.gender), ("tier", n.tier), ("relationship", n.relationship),
                ("zip_code", n.zip_code), ("plan_code", n.plan_code),
            ):
                rv = get(fld)
                val, fixed = fn(rv)
                setattr(e, fld, val)
                if fixed and fld not in ("first_name", "last_name"):
                    _fix(issues, i, mid, fld, rv, val)

            for fld in ("dob", "effective_date", "termination_date"):
                rv = get(fld)
                val, fixed, ok = n.parse_date(rv, past_only=(fld == "dob"))
                setattr(e, fld, val)
                if not ok:
                    e.bad_fields.add(fld)
                    issues.append(Issue(i, mid, "DATE_UNPARSEABLE", Severity.ERROR, fld,
                                        f"could not read {fld} as a date", rv))
            rows.append(e)
    log.info("read %d census rows from %s", len(rows), path.name)
    return rows, issues


def read_carrier_roster(path: Path, carrier_to_plan: dict[str, str]) -> list[Enrollment]:
    """Parse a carrier roster/bill CSV and translate carrier plan IDs to our plan codes."""
    rows: list[Enrollment] = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        mapping = _map_headers(reader.fieldnames or [], CARRIER_ALIASES)
        for i, raw in enumerate(reader, start=2):
            get = _getter(raw, mapping)
            carrier_plan = n.clean_str(get("plan_code"))
            e = Enrollment(
                row_num=i,
                member_id=n.clean_str(get("member_id")),
                subscriber_id=n.clean_str(get("subscriber_id")),
                relationship=n.relationship(get("relationship"))[0],
                first_name=n.name(get("first_name"))[0],
                last_name=n.name(get("last_name"))[0],
                dob=n.parse_date(get("dob"), past_only=True)[0],
                gender=n.gender(get("gender"))[0],
                plan_code=carrier_to_plan.get(carrier_plan or "", carrier_plan),
                tier=n.tier(get("tier"))[0],
                effective_date=n.parse_date(get("effective_date"))[0],
                termination_date=n.parse_date(get("termination_date"))[0],
                premium=float(get("premium")) if n.clean_str(get("premium")) else None,
                raw={k: v or "" for k, v in raw.items()},
            )
            rows.append(e)
    log.info("read %d carrier rows from %s", len(rows), path.name)
    return rows
