"""Database backends. The URL scheme picks one:

    postgresql://user:pass@host:5432/db       PostgreSQL (default, psycopg 3)
    mssql://user:pass@host:1433/db            Microsoft SQL Server 2019+ (pymssql)

Both expose the same functions (migrate, already_processed, start_run, fail_run,
save_results) and write the same tables, so reports and SQL tooling built on
etl/core/recon work against either.
"""

from __future__ import annotations

import hashlib
import os

from ..models import mask_ssn

POSTGRES = "postgresql"
MSSQL = "mssql"


def dialect_of(url: str) -> str:
    scheme = url.split("://", 1)[0].lower()
    if scheme in ("postgresql", "postgres", "postgresql+psycopg"):
        return POSTGRES
    if scheme in ("mssql", "sqlserver", "mssql+pymssql"):
        return MSSQL
    raise ValueError(f"unsupported database URL scheme {scheme!r}; use postgresql:// or mssql://")


def ssn_hash(ssn: str) -> str:
    salt = os.environ.get("ELIG_SSN_SALT", "dev-only-salt-change-me")
    return hashlib.sha256((salt + ssn).encode()).hexdigest()


def masked_raw(raw: dict[str, str]) -> dict[str, str]:
    return {k: (mask_ssn(v) if "ssn" in k.lower() or "social" in k.lower() else v)
            for k, v in raw.items()}
