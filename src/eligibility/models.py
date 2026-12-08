"""Canonical record and issue types shared by every stage of the pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum


class Severity(str, Enum):
    ERROR = "ERROR"      # row is quarantined: not loaded, not sent to carrier
    WARNING = "WARNING"  # row is loaded but flagged for a human
    FIX = "FIX"          # pipeline repaired the value automatically; logged for audit


RELATIONSHIPS = {"EE", "SP", "CH"}
TIERS = {"EE", "ES", "EC", "FAM"}


@dataclass
class Issue:
    row_num: int
    member_id: str | None
    rule: str
    severity: Severity
    field: str | None
    message: str
    raw_value: str | None = None


@dataclass
class Enrollment:
    """One member on one plan. This is the grain of a census row and of an 834 HD loop."""

    row_num: int
    member_id: str | None = None
    subscriber_id: str | None = None
    relationship: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    ssn: str | None = None
    dob: date | None = None
    gender: str | None = None
    plan_code: str | None = None
    tier: str | None = None
    effective_date: date | None = None
    termination_date: date | None = None
    zip_code: str | None = None
    premium: float | None = None  # only populated from carrier rosters
    bad_fields: set[str] = field(default_factory=set, repr=False)  # present but unparseable
    raw: dict[str, str] = field(default_factory=dict, repr=False)

    @property
    def key(self) -> tuple[str | None, str | None]:
        return (self.member_id, self.plan_code)

    def is_active(self, as_of: date) -> bool:
        if self.effective_date is None:
            return False
        if self.effective_date > as_of:
            return True  # future-dated adds are still "on the file"
        return self.termination_date is None or self.termination_date >= as_of


def mask_ssn(v: str | None) -> str | None:
    """Never write a full SSN to logs, reports or audit tables."""
    if not v:
        return v
    digits = "".join(c for c in v if c.isdigit())
    return f"***-**-{digits[-4:]}" if len(digits) >= 4 else "***"
