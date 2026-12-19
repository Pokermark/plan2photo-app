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
        from . import photo_models  # noqa: F401  (v8.31.0 Photo mode table)
        from . import plan_models  # noqa: F401  (v8.43.0 Plan from photos table)
        from . import try_models  # noqa: F401  (v8.69.0 Plan2Photo Try it free tables)
        from . import try_guest_models  # noqa: F401  (v8.71.0 Plan2Photo free-try guest logins)
        from . import p2p_assistant_models  # noqa: F401  (Plan2Photo AI assistant usage limits)
        from . import p2p_curation_models  # noqa: F401  (Plan2Photo favorites and room boards)
        Base.metadata.create_all(_engine)
        run_startup_migrations(_engine)
        add_missing_columns(_engine)
    return _engine


# ----------------------------------------------------------------------------- startup column migrations
# create_all() only creates MISSING TABLES - it never adds columns to a table that already exists (e.g. the live
# Railway PostgreSQL database that already has jobs / time_punches from earlier phases). Every column added after
# a release goes in this list so existing PostgreSQL and SQLite databases upgrade themselves on startup.
# (table, column, SQLAlchemy type, SQL DEFAULT or None)  -  all additive, nullable, idempotent.
from sqlalchemy import JSON, Boolean, Date, DateTime, Float, Integer, LargeBinary, String, Text  # noqa: E402

STARTUP_COLUMNS: tuple[tuple[str, str, object, Optional[str]], ...] = (
    # v8.65.0: rolling-window tester limits (nullable; None means the default 6 finals / 30 drafts in 5 hours)
    ("tester_profiles", "window_final_cap", Integer(), None),
    ("tester_profiles", "window_draft_cap", Integer(), None),
    ("tester_profiles", "window_hours", Integer(), None),
    # v8.62.0: bid leveling on bid invites
    # v8.64.0: bid proposal settings
    ("bids", "proposal_json", Text(), None),
    ("bid_invites", "scope", String(120), None),
    ("bid_invites", "inclusions", Text(), None),
    ("bid_invites", "exclusions", Text(), None),
    ("bid_invites", "selected", Boolean(), "false"),
    # Phase 7: jobsite geofence + punch distances
    ("jobs", "site_lat", Float(), None),
    ("jobs", "site_lng", Float(), None),
    ("jobs", "geofence_radius_ft", Integer(), "500"),
    ("time_punches", "clock_in_distance_ft", Float(), None),
    ("time_punches", "clock_in_geofence_status", String(20), None),
    ("time_punches", "clock_out_distance_ft", Float(), None),
    ("time_punches", "clock_out_geofence_status", String(20), None),
    # Phase 31: outside-geofence excuse + office review flag on field-app punches
    ("time_punches", "clock_in_excuse", Text(), None),
    ("time_punches", "clock_out_excuse", Text(), None),
    ("time_punches", "needs_review", Boolean(), None),
    # Phase 36: estimate lines sent by On-Screen Takeoff (re-send updates them instead of duplicating)
    ("estimate_lines", "takeoff_key", String(80), None),
    ("time_punches", "review_reason", String(500), None),
    ("time_punches", "reviewed_by", String(120), None),
    ("time_punches", "reviewed_at", DateTime(timezone=True), None),
    # Phase 9: JobTread read-only sync keys
    ("receipts", "jobtread_document_id", String(80), None),
    ("receipts", "external_ref", String(160), None),
    ("job_budget_lines", "external_ref", String(160), None),
    # Phase 10: clock PIN + required clock-in / clock-out photos
    ("user_accounts", "clock_pin_hash", String(200), None),
    ("time_punches", "clock_in_photo_bytes", LargeBinary(), None),
    ("time_punches", "clock_in_photo_mime", String(64), None),
    ("time_punches", "clock_out_photo_bytes", LargeBinary(), None),
    ("time_punches", "clock_out_photo_mime", String(64), None),
    # Phase 11: JobTread employee sync key
    ("user_accounts", "jobtread_user_id", String(64), None),
    # Phase 15 (v8.0.0): optional sub-code + cost type on receipts / JobTread vendor bills (nullable, no FK, additive)
    ("receipts", "subcode_id", Integer(), None),
    ("receipts", "cost_type", String(20), None),
    # Phase 27 (v8.11.0): Sage-style User List security groups (Group 1-5); NULL = default group for the login's role
    ("user_accounts", "security_group_ids", JSON(), None),
    # Phase 28 (v8.12.0): Field App Only (per security group, and a per-login override); NULL = default
    ("security_groups", "field_app_only", Boolean(), None),
    # Phase 32 (v8.16.0): Print right for reports (NULL = groups made before 8.16.0 keep printing)
    ("security_groups", "can_print_reports", Boolean(), None),
    ("user_accounts", "field_app_only", Boolean(), None),
    # Phase 29 (v8.13.0): GL posting options (labor burden, AIA pay apps, JobTread payments, contractor's tax)
    ("gl_settings", "options", JSON(), None),
    # Phase 34 (v8.18.0): AI bill reader - invoice number, due date, source review row on receipts / AP bills
    ("receipts", "invoice_number", String(80), None),
    ("receipts", "due_date", Date(), None),
    ("receipts", "ai_document_id", Integer(), None),
    # Photo mode round 2: quality checks (structure, openings, color) and how a full-res copy was made
    ("photo_edits", "checks", JSON(), None),
    ("photo_edits", "full_method", String(20), None),
)
# one-time-safe data fixes run after the columns exist (each is idempotent)
STARTUP_BACKFILLS: tuple[str, ...] = (
    "UPDATE jobs SET geofence_radius_ft = 500 WHERE geofence_radius_ft IS NULL",
    # Phase 9: idempotency keys for the JobTread sync (NULLs never collide on SQLite or PostgreSQL)
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_receipts_company_external_ref ON receipts (company_id, external_ref)",
    "CREATE INDEX IF NOT EXISTS ix_receipts_jobtread_document_id ON receipts (jobtread_document_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_job_budget_lines_company_external_ref ON job_budget_lines (company_id, external_ref)",
)


def migration_statements(dialect: str, existing: dict[str, set[str]]) -> list[str]:
    """ALTER TABLE statements needed given the columns each table already has (pure function, easy to test).
    PostgreSQL: ADD COLUMN IF NOT EXISTS (safe even if two app instances start at once).
    SQLite (no IF NOT EXISTS): only the columns PRAGMA table_info says are missing."""
    out = []
    pg = dialect.startswith("postgres")
    from sqlalchemy.dialects import postgresql, sqlite
    d = postgresql.dialect() if pg else sqlite.dialect()
    for table, col, typ, default in STARTUP_COLUMNS:
        if table not in existing:                 # table doesn't exist yet -> create_all makes it with the column
            continue
        if col in existing[table]:
            continue
        ddl = f"ALTER TABLE {table} ADD COLUMN " + ("IF NOT EXISTS " if pg else "") + f"{col} {typ.compile(dialect=d)}"
        if default is not None:
            ddl += f" DEFAULT {default}"
        out.append(ddl)
    return out


def run_startup_migrations(engine: Engine) -> list[str]:
    """Idempotent, zero-downtime column upgrades for existing databases. Returns the columns it added."""
    from sqlalchemy import inspect, text
    from sqlalchemy.exc import DBAPIError
    insp = inspect(engine)
    existing = {t: {c["name"] for c in insp.get_columns(t)} for t in {x[0] for x in STARTUP_COLUMNS} if insp.has_table(t)}
    added = [f"{t}.{c}" for t, c, _, _ in STARTUP_COLUMNS if t in existing and c not in existing[t]]
    for ddl in migration_statements(engine.dialect.name, existing):
        try:
            with engine.begin() as conn:
                conn.execute(text(ddl))
        except DBAPIError as exc:                 # another instance added it a split second earlier
            if "duplicate column" not in str(exc).lower() and "already exists" not in str(exc).lower():
                raise
    if existing:
        for stmt in STARTUP_BACKFILLS:
            with engine.begin() as conn:
                conn.execute(text(stmt))
    if ensure_role_check(engine):
        added.append("user_accounts.role CHECK (+subcontractor)")
    return added


def _role_check_sql() -> str:
    from .models import USER_ROLES
    return "role IN (" + ", ".join(f"'{r}'" for r in USER_ROLES) + ")"


def ensure_role_check(engine: Engine) -> bool:
    """Existing databases were created with CHECK (role IN (...5 roles...)) on user_accounts; Phase 8 adds
    'subcontractor'. create_all() never changes an existing constraint, so widen it here (idempotent).
    PostgreSQL: drop + re-add the named constraint in one transaction.
    SQLite: rewrite only the CHECK text in the stored schema (sqlite.org/lang_altertable.html#otheralter: allowed for
    changes that don't touch stored data, e.g. loosening a CHECK), then bump schema_version. Returns True if changed."""
    import re
    from sqlalchemy import inspect, text
    from .models import USER_ROLES
    if not inspect(engine).has_table("user_accounts"):
        return False
    name = "ck_user_accounts_role"
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            cur = conn.execute(text("SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid "
                                    "WHERE t.relname = 'user_accounts' AND c.conname = :n"), {"n": name}).scalar()
            if cur is not None and all(f"'{r}'" in cur for r in USER_ROLES):
                return False
            conn.execute(text(f"ALTER TABLE user_accounts DROP CONSTRAINT IF EXISTS {name}"))
            conn.execute(text(f"ALTER TABLE user_accounts ADD CONSTRAINT {name} CHECK ({_role_check_sql()})"))
        return True
    if engine.dialect.name != "sqlite":
        return False
    with engine.begin() as conn:
        sql = conn.exec_driver_sql("SELECT sql FROM sqlite_master WHERE type='table' AND name='user_accounts'").scalar() or ""
        if all(f"'{r}'" in sql for r in USER_ROLES):
            return False
        pat = re.compile(r"(CONSTRAINT\s+" + name + r"\s+CHECK\s*\()\s*role\s+IN\s*\([^)]*\)\s*(\))", re.I)
        if not pat.search(sql):
            return False                                    # unknown shape: leave it alone
        new_sql = pat.sub(lambda mm: mm.group(1) + _role_check_sql() + mm.group(2), sql, count=1)
        ver = conn.exec_driver_sql("PRAGMA schema_version").scalar()
        conn.exec_driver_sql("PRAGMA writable_schema=ON")
        conn.exec_driver_sql("UPDATE sqlite_master SET sql=? WHERE type='table' AND name='user_accounts'", (new_sql,))
        conn.exec_driver_sql(f"PRAGMA schema_version={int(ver) + 1}")
        conn.exec_driver_sql("PRAGMA writable_schema=OFF")
    engine.dispose()                                        # fresh connections re-read the schema
    with engine.connect() as conn:
        ok = conn.exec_driver_sql("PRAGMA integrity_check").scalar()
    if ok != "ok":                                          # pragma: no cover - defensive
        raise RuntimeError(f"SQLite integrity check failed after widening the role CHECK: {ok}")
    return True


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
                ddl = (f"ALTER TABLE {table.name} ADD COLUMN " + ("IF NOT EXISTS " if engine.dialect.name == "postgresql" else "")
                       + f"{col.name} {col.type.compile(engine.dialect)}")
                try:
                    with engine.begin() as conn:
                        conn.execute(text(ddl))
                except Exception as exc:               # noqa: BLE001 - another instance won the race
                    if "duplicate column" not in str(exc).lower() and "already exists" not in str(exc).lower():
                        raise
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
