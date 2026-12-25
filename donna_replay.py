"""Chronological SQL-assisted Donna replay, independent of live collection."""
import argparse
import datetime
import http.client
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from donna_sql import COLUMNS, drive, query_database

PROMPT = """You are Donna reviewing a 2014 Ford F-150 5.0L V8 drive.
Investigate the current interval for anything unusual. Decide independently.
You can query SQLite table samples with numeric columns: %s.
id is the sample number, sec is seconds from start. Only this drive through
the interval end is visible. NULL means missing. Up to 12 result rows.
Use one raw SELECT per request. No markdown. You choose what to investigate.
Final answer: NORMAL, WATCH or FLAG followed by evidence (id or sec,
measurement and value). Be brief. Say UNKNOWN if evidence is inadequate.""" % ", ".join(COLUMNS)

INVESTIGATIVE = PROMPT + """
You are an investigative automotive analyst. You have two SQL calls.
First measure the full interval. Return a single compact SELECT with MIN
and MAX for each of the eight sensors, from rpm through long_trim_B2_pct.
Use WHERE sec>=the numeric start. The table already stops at the end.
No aliases, GROUP BY, raw rows or explanation in this first query.
Then choose the most interesting variation yourself. Use a different SELECT
to inspect the relevant samples, including sec, related measurements and
the interval AVG for the chosen sensor in a scalar subquery. Use SQL for
arithmetic. Never repeat a query. A result with more=true is partial.
Verify changes against time-ordered values. Never assume separate extrema
occurred together. Do not treat sec or id as sensor values.
Start your final answer with NORMAL, WATCH, FLAG or UNKNOWN. Cite actual
values and times. Distinguish an observation from a possible cause."""


def chat(port, messages, limit):
    body = json.dumps(dict(model="local", messages=messages, temperature=0,
                           max_tokens=limit, seed=42))
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=180)) as conn:
        conn.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json"})
        resp = conn.getresponse()
        if resp.status != 200:
            raise RuntimeError(f"llama-server HTTP {resp.status}: {resp.read(250)!r}")
        data = json.load(resp)
        choice = data["choices"][0]
        return choice["message"]["content"].strip(), choice.get("finish_reason"), data.get("model")


def windows(rows):
    start = 0
    pos = 0
    while pos < len(rows):
        before = pos
        while pos < len(rows) and rows[pos][1] < start + 60:
            pos += 1
        if pos > before:
            yield start, rows[:pos]
        start += 60


def investigate(start, rows, ask, experiment="A"):
    prompt = {"A": PROMPT, "B": INVESTIGATIVE}[experiment]
    messages = [dict(role="system", content=prompt), dict(role="user", content=(
        f"Review sec >= {start} through {rows[-1][1]}. First return only a SELECT for this interval."))]
    record = dict(start=start, end=rows[-1][1], calls=[], valid_queries=0,
                  experiment=experiment, system_prompt=prompt)
    for turn in range(3):
        answer, finish, model = ask(messages, 160)
        call = dict(answer=answer, finish=finish, model=model)
        record["calls"].append(call)
        sql = answer.removeprefix("```sql").removeprefix("```").removesuffix("```").strip()
        if turn and not sql.upper().startswith("SELECT") and record["valid_queries"]:
            if finish == "stop" and answer.split() and answer.split()[0].strip("*:.,-").upper() in (
                    "NORMAL", "WATCH", "FLAG", "UNKNOWN"):
                record["assessment"] = answer
            break
        if turn == 2:
            break
        try:
            if finish != "stop":
                raise ValueError("Incomplete response")
            result = query_database(rows, sql)
            record["valid_queries"] += 1
        except (sqlite3.Error, ValueError, OverflowError) as e:
            result = {"error": str(e)[:120]}
        call["result"] = result
        instruction = ("Give your final assessment now." if turn else
                       "Return another SELECT or your final assessment." if record["valid_queries"]
                       else "Retry with one raw SELECT.")
        messages.extend([dict(role="assistant", content=answer),
                         dict(role="user", content=json.dumps(result, separators=(",", ":"))+" "+instruction)])
    return record


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", default="donna_f150.sqlite")
    p.add_argument("--session", default="", help="Unique prefix, default latest")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--experiment", type=str.upper, choices=("A", "B"), default="A",
                   help="A: original prompt (default), B: investigate ranges then follow up")
    p.add_argument("--check", action="store_true", help="Check data and SQL only, no model")
    args = p.parse_args()
    session, rows = drive(args.db, args.session)
    print("Experiment", args.experiment, session, len(rows), "samples", rows[-1][1], "seconds")
    if args.check:
        count = 0
        for start, visible in windows(rows):
            result = query_database(visible, f"SELECT count(*) FROM samples WHERE sec >= {start}")
            count += result["rows"][0][0]
        if count != len(rows):
            raise RuntimeError("Window coverage mismatch")
        print(count, "samples checked. No model called.")
        return
    folder = Path.home()/".local"/"state"/"donna"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (datetime.datetime.now().strftime("%Y%m%d-%H%M%S")+f"-{args.experiment}.jsonl")
    print("Private replay log", path, flush=True)
    with path.open("x") as log:
        for start, visible in windows(rows):
            print(f"Reviewing from {start}s...", flush=True)
            result = investigate(start, visible, lambda m, n: chat(args.port, m, n), args.experiment)
            result["session"] = session
            print(json.dumps(result), file=log, flush=True)
            print(result["valid_queries"], "queries |", result.get("assessment", "INCOMPLETE"), flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, RuntimeError, ValueError, sqlite3.Error, http.client.HTTPException) as e:
        sys.exit(f"Replay stopped: {e}")

