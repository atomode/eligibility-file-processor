"""Database facade. Callers use these functions; the backend is chosen from the URL
when connecting and from the connection object afterwards."""

from __future__ import annotations

from types import ModuleType

from .backends import MSSQL, POSTGRES, dialect_of, ssn_hash  # noqa: F401  (re-exported)


def _module(dialect: str) -> ModuleType:
    if dialect == MSSQL:
        from .backends import mssql
        return mssql
    from .backends import postgres
    return postgres


def _for(conn) -> ModuleType:
    return _module(MSSQL if type(conn).__module__.startswith("pymssql") else POSTGRES)


def connect(url: str):
    return _module(dialect_of(url)).connect(url)


def migrate(conn, cfg) -> None:
    _for(conn).migrate(conn, cfg)


def already_processed(conn, census_sha, carrier_sha):
    return _for(conn).already_processed(conn, census_sha, carrier_sha)


def start_run(conn, *args) -> int:
    return _for(conn).start_run(conn, *args)


def fail_run(conn, run_id, message) -> None:
    _for(conn).fail_run(conn, run_id, message)


def save_results(conn, *args) -> None:
    _for(conn).save_results(conn, *args)
