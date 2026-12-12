"""Database engine/session setup (SQLAlchemy 2.0).

SQLite by default (zero setup for in-house use); any SQLAlchemy URL works, e.g.
CONTRACTOR_OPS_DATABASE_URL=postgresql+psycopg://user:pass@host/contractor_ops
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

ROOT = Path(__file__).resolve().parent.parent


class Base(DeclarativeBase):
    pass


def data_dir() -> Path:
    return Path(os.environ.get("CONTRACTOR_OPS_DATA_DIR", str(ROOT / "data")))


def uploads_dir() -> Path:
    p = data_dir() / "uploads"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _normalize_db_url(url: str) -> str:
    url = url.strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def database_url() -> str:
    raw = os.environ.get("CONTRACTOR_OPS_DATABASE_URL") or os.environ.get("DATABASE_URL")
    return _normalize_db_url(raw) if raw else f"sqlite:///{data_dir() / 'contractor_ops.db'}"


_engine: Optional[Engine] = None
SessionLocal = sessionmaker(autoflush=False, expire_on_commit=False)


def init_engine(url: Optional[str] = None, create_tables: bool = True) -> Engine:
    """(Re)create the global engine. Safe to call more than once (tests do)."""
    global _engine
    url = url or database_url()
    if _engine is not None:
        _engine.dispose()
    kwargs: dict = {}
    url = _normalize_db_url(url)
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":///" in url and ":memory:" not in url:
            Path(url.split(":///", 1)[1]).parent.mkdir(parents=True, exist_ok=True)
    else:
        kwargs["pool_pre_ping"] = True
    _engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(_engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()
    SessionLocal.configure(bind=_engine)
    if create_tables:
        from . import models  # noqa: F401  (register tables)
        Base.metadata.create_all(_engine)
        add_missing_columns(_engine)
    return _engine


def add_missing_columns(engine: Engine) -> list[str]:
    """Tiny forward-only migration: add NEW nullable columns to existing tables (keeps real data when
    upgrading from an older version). Anything more complex should move to Alembic."""
    from sqlalchemy import inspect, text
    insp = inspect(engine)
    added = []
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        have = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name not in have and col.nullable:
                ddl = f"ALTER TABLE {table.name} ADD COLUMN {col.name} {col.type.compile(engine.dialect)}"
                with engine.begin() as conn:
                    conn.execute(text(ddl))
                added.append(f"{table.name}.{col.name}")
    return added


def get_engine() -> Engine:
    return _engine if _engine is not None else init_engine()


@contextmanager
def session_scope() -> Iterator[Session]:
    get_engine()
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
