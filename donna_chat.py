"""Experiment F: local question-driven investigations of a read-only snapshot."""
import argparse
from contextlib import closing
import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from donna_sql import FIELDS, restricted_select
from donna_replay import chat, metrics, display, context_size

CODES = ["stored", "pending", "permanent"]
COLS = ["id", "session", "sec", "local_time", *FIELDS, *CODES, "code_age_s"]
SYSTEM = """You are Donna, a preliminary diagnostic investigator for one 2014 F-150 5.0L.
SQLite table samples is the selected drive. Table history includes all sessions.
Both have columns: """ + ", ".join(COLS) + """.
sec is elapsed seconds per session. id identifies a sample. Codes are text:
'none' means checked and absent, 'unknown' means unavailable. Repeated rows
may share a code check. NULL is missing. No speed, cam or misfire counters.
Start with one plain SELECT. You have at most two queries. Results show up
to 12 rows. Use aggregates or ORDER BY and LIMIT. No markdown. Use another
SELECT only if needed. Final answer in up to 70 words with evidence, units,
sample IDs or times. Distinguish observations from diagnoses. If evidence
is insufficient say UNKNOWN. Never invent measurements or causes."""


class Snapshot:
    def __init__(self, path, prefix=""):
        self.rows = []
        starts = {}
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as src:
            src.execute("PRAGMA trusted_schema=OFF")
            for i, key, t, raw in src.execute("SELECT rowid,session,t,data FROM samples ORDER BY t,rowid"):
                data = json.loads(raw)
                sec = round(t - starts.setdefault(key, t), 3)
                stamp = datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec="milliseconds")
                vals = [data.get(k) for k in FIELDS]
                codes = [str((data.get("codes") or {}).get(k) or "unknown") for k in CODES]
                self.rows.append((i, key, sec, stamp, *vals, *codes, data.get("code_age_s")))
        matches = [k for k in starts if k.startswith(prefix)]
        if not matches or (prefix and len(matches) != 1):
            raise ValueError("Empty database or session prefix not unique")
        self.session = matches[0] if prefix else self.rows[-1][1]
        self.selected = [r for r in self.rows if r[1] == self.session]
        self.sessions = len(starts)

    def query(self, sql):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("PRAGMA temp_store=MEMORY")
            for table, rows in (("samples", self.selected), ("history", self.rows)):
                db.execute(f"CREATE TABLE {table} (" + ",".join(COLS) + ")")
                db.executemany(f"INSERT INTO {table} VALUES(" + ",".join("?"*len(COLS)) + ")", rows)
            return restricted_select(db, sql)


def extract(answer):
    # Allow a standalone SELECT following prose. SQLite still rejects multiple statements.
    clean = re.sub(r"```(?:sql)?", "\n", answer, flags=re.I)
    match = re.search(r"(?im)^\s*(SELECT\b[\s\S]*)", clean)
    return match[1].strip() if match else None


def investigate(db, question, ask, previous=None, notes="", capacity=4096):
    start = time.monotonic()
    messages = [dict(role="system", content=SYSTEM)]
    if notes:
        messages[0]["content"] += "\nOwner history for context only: " + notes
    if previous:
        messages.extend([dict(role="user", content=previous["question"][:300]),
                         dict(role="assistant", content=previous["answer"][:450])])
    messages.append(dict(role="user", content=question))
    record = dict(question=question, session=db.session, calls=[], answer="INCOMPLETE")
    seen = set()
    supported = False
    for turn in range(3):
        answer, finish, model, usage, timings = ask(messages, 200 if not turn else 256)
        call = dict(answer=answer, finish=finish, model=model, usage=usage, timings=timings)
        record["calls"].append(call)
        sql = extract(answer)
        if finish == "stop" and not sql and supported and answer:
            record["answer"] = answer
            break
        if turn == 2:
            break
        try:
            if not sql or finish != "stop":
                raise ValueError("Provide a complete SELECT only")
            if sql in seen:
                raise ValueError("Repeated query")
            seen.add(sql)
            result = db.query(sql)
            supported = True
        except (sqlite3.Error, ValueError, OverflowError) as exc:
            result = {"error": str(exc)[:150]}
        call.update(sql=sql, result=result)
        instruction = ("Give the final answer now. No SQL." if turn else
                       "Answer or request another SELECT." if supported else "Retry with a SELECT.")
        messages.extend([dict(role="assistant", content=sql or answer[:120]),
                         dict(role="user", content=json.dumps(result, separators=(",", ":"))+" "+instruction)])
    record["metrics"] = metrics(record["calls"], capacity, time.monotonic()-start)
    return record


def options():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", default="donna_f150.sqlite")
    p.add_argument("--session", default="")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--history-file", type=Path, help="Optional private owner notes, up to 600 characters")
    return p


def notes_for(args):
    text = args.history_file.read_text().strip() if args.history_file else ""
    if len(text) > 600:
        raise ValueError("Please shorten owner notes to 600 characters")
    return text


def local(port):
    return lambda messages, limit: chat(port, messages, limit, 600, "off")


def main():
    args = options().parse_args()
    notes = notes_for(args)
    db = Snapshot(args.db, args.session)
    print(db.sessions, "sessions. Selected", db.session, len(db.selected), "samples.")
    print("Frozen snapshot. /reset clears the previous exchange. /quit exits.")
    prev = None
    capacity = context_size(args.port)
    while True:
        try:
            question = input("Mark > ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if question == "/quit":
            break
        if question == "/reset":
            prev = None
        elif question:
            result = investigate(db, question, local(args.port), prev, notes, capacity)
            for call in result["calls"]:
                if "result" in call:
                    print(call["sql"], call["result"])
            print("Donna >", result["answer"])
            display(result["metrics"])
            if result["answer"] != "INCOMPLETE":
                prev = result


if __name__ == "__main__":
    os.umask(0o077)
    main()
