"""TEMPORARY one-off (Dec 13, 2026): give Bethany's owner login id 7 (calhouncodevelopment@gmail.com)
the same password as her login id 14 (bethany@calhounco.net) by copying ONLY the password hash.
Removed right after it runs.
Runs only when CONTRACTOR_OPS_ONEOFF_BETHANY_PASSWORD=scan|apply. Prints a report to the deploy logs.
Never prints, logs or returns a password or hash; only booleans such as "match: true"."""
import os

from sqlalchemy import text

ENV = "CONTRACTOR_OPS_ONEOFF_BETHANY_PASSWORD"
TARGET_ID, TARGET_USER = 7, "calhouncodevelopment@gmail.com"
SOURCE_ID, SOURCE_USER = 14, "bethany@calhounco.net"

# every column except password_hash, compared before/after to prove nothing else changed
OTHER_COLS = "id, company_id, username, display_name, role, employee_id, active, is_demo, clock_pin_hash, jobtread_user_id, created_at, last_login_at"


def _p(msg):
    print("[ONEOFF-PW] " + msg, flush=True)


def _match(c):
    v = c.execute(text(
        "select (select password_hash from user_accounts where id = :t) = "
        "(select password_hash from user_accounts where id = :s)"), {"t": TARGET_ID, "s": SOURCE_ID}).scalar()
    return bool(v)


def run():
    mode = (os.environ.get(ENV) or "").strip().lower()
    if mode not in ("scan", "apply"):
        return
    try:
        _run(mode)
    except Exception as e:  # never let the one-off take the app down; never echo SQL/params
        _p("error type=" + type(e).__name__)


def _run(mode):
    from .database import get_engine
    engine = get_engine()
    _p(f"mode={mode} dialect={engine.dialect.name}")
    with engine.begin() as c:
        rows = c.execute(text(
            "select id, username, display_name, role, active from user_accounts where id in (:t, :s) order by id"),
            {"t": TARGET_ID, "s": SOURCE_ID}).all()
        for r in rows:
            _p(f"user id={r[0]} username={r[1]} name={r[2]} role={r[3]} active={r[4]}")
        by_id = {r[0]: r for r in rows}
        ok_t = TARGET_ID in by_id and (by_id[TARGET_ID][1] or "").strip().lower() == TARGET_USER
        ok_s = SOURCE_ID in by_id and (by_id[SOURCE_ID][1] or "").strip().lower() == SOURCE_USER
        src_ok = bool(c.execute(text(
            "select coalesce(password_hash, '') <> '' from user_accounts where id = :s"), {"s": SOURCE_ID}).scalar())
        _p(f"identities_ok={ok_t and ok_s} source_hash_present={src_ok}")
        _p("match: " + str(_match(c)).lower())
        if mode != "apply":
            return
        if not (ok_t and ok_s and src_ok):
            _p("aborted: identity or source check failed; nothing changed")
            return
        before_t = c.execute(text(f"select {OTHER_COLS} from user_accounts where id = :t"), {"t": TARGET_ID}).all()
        before_s = c.execute(text(f"select {OTHER_COLS} from user_accounts where id = :s"), {"s": SOURCE_ID}).all()
        src_hash_before = c.execute(text("select password_hash from user_accounts where id = :s"), {"s": SOURCE_ID}).scalar()
        res = c.execute(text(
            "update user_accounts set password_hash = (select password_hash from user_accounts where id = :s) "
            "where id = :t"), {"t": TARGET_ID, "s": SOURCE_ID})
        after_t = c.execute(text(f"select {OTHER_COLS} from user_accounts where id = :t"), {"t": TARGET_ID}).all()
        after_s = c.execute(text(f"select {OTHER_COLS} from user_accounts where id = :s"), {"s": SOURCE_ID}).all()
        src_hash_after = c.execute(text("select password_hash from user_accounts where id = :s"), {"s": SOURCE_ID}).scalar()
        _p(f"updated rows={res.rowcount}")
        _p(f"target_other_fields_unchanged={before_t == after_t} source_other_fields_unchanged={before_s == after_s} "
           f"source_hash_unchanged={src_hash_before == src_hash_after}")
        _p("match: " + str(_match(c)).lower())
