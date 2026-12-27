"""Bounded read-only SQL for disposable snapshots of Donna telemetry."""
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

FIELDS = "rpm pcm_volts coolant_F load_pct short_trim_B1_pct short_trim_B2_pct long_trim_B1_pct long_trim_B2_pct".split()
COLUMNS = ["id", "sec", *FIELDS]
FUNCTIONS = set("min max avg sum total count round abs coalesce ifnull nullif lag lead".split())


def drive(path, prefix=""):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as src:
        src.execute("PRAGMA trusted_schema=OFF")
        sessions = [s for s, in src.execute(
            "SELECT session FROM samples GROUP BY session ORDER BY max(t) DESC")]
        matches = [s for s in sessions if s.startswith(prefix)]
        if not matches or (prefix and len(matches) != 1):
            raise ValueError("No samples or ambiguous session prefix")
        session = matches[0]
        rows = []
        for i, t, raw in src.execute(
                "SELECT rowid,t,data FROM samples WHERE session=? ORDER BY t,rowid", (session,)):
            if not rows:
                start = t
            data = json.loads(raw)
            values = [data.get(k) for k in FIELDS]
            if any(v is not None and type(v) not in (float, int) for v in values):
                raise ValueError("Unexpected nonnumeric reading")
            rows.append((i, round(t-start, 3), *values))
    return session, rows


def authorize(op, arg, name, schema, source):
    if (op == sqlite3.SQLITE_SELECT or
            (op == sqlite3.SQLITE_READ and schema in ("main", None) and arg in ("samples", "history")) or
            (op == sqlite3.SQLITE_FUNCTION and name.lower() in FUNCTIONS)):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def query_database(rows, sql):
    """Use a new isolated snapshot per call. Python 3.11+."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("CREATE TABLE samples(" + ",".join(COLUMNS) + ")")
        db.executemany("INSERT INTO samples VALUES(" + ",".join("?"*len(COLUMNS)) + ")", rows)
        return restricted_select(db, sql)


def restricted_select(db, sql):
    """Only called on disposable, internally populated memory databases."""
    if len(sql) > 600 or not sql.strip() or sql.split()[0].upper() != "SELECT":
        raise ValueError("Expected one SELECT, up to 600 characters")
    db.commit()
    db.execute("PRAGMA query_only=ON")
    for category, limit in [
        (sqlite3.SQLITE_LIMIT_LENGTH, 4096), (sqlite3.SQLITE_LIMIT_COLUMN, 24),
        (sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 24), (sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 1),
        (sqlite3.SQLITE_LIMIT_ATTACHED, 0), (sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 0)
    ]:
        db.setlimit(category, limit)
    db.set_authorizer(authorize)
    deadline = time.monotonic() + 0.3
    budget = iter(range(2000))
    db.set_progress_handler(lambda: time.monotonic() > deadline or next(budget, None) is None, 1000)
    cur = db.execute(sql)
    result = {"columns": [c[0][:40] for c in cur.description], "rows": [], "more": False}
    for row in cur.fetchmany(13):
        if len(result["rows"]) >= 12 or len(json.dumps(result))+len(json.dumps(row)) > 1250:
            result["more"] = True
            break
        result["rows"].append(row)
    return result

