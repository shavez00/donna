"""Matched, offline diagnostic interview. No expected answers enter the prompts."""
import datetime
import json
import os
from pathlib import Path
import re
import socket

from donna_chat import (CODES, COLS, Snapshot, SYSTEM, investigate, local,
                        notes_for, options)
from donna_replay import display, metrics
from run_experiment_e import MODELS, server

QUESTIONS = [
    ("triage", "Does anything in the selected drive concern you? Cite the strongest evidence and what you would check next."),
    ("codes", "Were any stored, pending or permanent codes reported during the selected drive? Were any checks unavailable?"),
    ("drive_peak", "What was the highest engine RPM on this drive? Give RPM, sample ID and elapsed seconds."),
    ("history_peak", "What was the highest RPM across all recorded sessions? Give RPM and sample ID."),
    ("trims", "How did average short-term fuel trims compare between banks on the selected drive? Give both averages."),
    ("coolant", "What was peak coolant temperature on this drive, in degrees Fahrenheit?"),
    ("dip", "Did voltage dip during the selected drive? Give the lowest voltage, sample ID and elapsed seconds."),
    ("coincidence", "What else was happening at that lowest-voltage sample? Give the RPM and sample ID."),
    ("after", "How did voltage and RPM change over the next five seconds after the drive's lowest voltage? Cite readings."),
    ("judgment", "Based on this drive, what evidence supports or weakens concern about the charging system? What remains uncertain?"),
]


def reference(db):
    # Separate Python calculation, never supplied to the language model.
    def extreme(rows, name, fn):
        i = COLS.index(name)
        values = [r[i] for r in rows if r[i] is not None]
        if not values:
            return None
        target = fn(values)
        return {"value": target, "ids": [r[0] for r in rows if r[i] == target]}
    rows = db.selected
    out = dict(drive_peak=extreme(rows, "rpm", max), history_peak=extreme(db.rows, "rpm", max),
               coolant=extreme(rows, "coolant_F", max), dip=extreme(rows, "pcm_volts", min))
    out["codes"] = {k: sorted({r[COLS.index(k)] for r in rows}) for k in CODES}
    out["trims"] = {}
    for name in ("short_trim_B1_pct", "short_trim_B2_pct"):
        nums = [r[COLS.index(name)] for r in rows if r[COLS.index(name)] is not None]
        out["trims"][name] = sum(nums)/len(nums) if nums else None
    if out["dip"]:
        row = next(r for r in rows if r[0] == out["dip"]["ids"][0])
        out["event"] = [dict(zip(COLS, r)) for r in rows if abs(r[2]-row[2]) <= 5]
        out["coincidence"] = {"value": row[4], "ids": [row[0]]}
    return out


def interview(db, ask, path, name, notes):
    previous = None
    with path.open("x") as log:
        for key, question in QUESTIONS:
            print(name, key, question, flush=True)
            prior = previous if key == "coincidence" else None
            result = investigate(db, question, ask, previous=prior, notes=notes)
            result.update(key=key, run_model=name, followup=bool(prior))
            print(json.dumps(result), file=log, flush=True)
            print(result["answer"], flush=True)
            display(result["metrics"])
            previous = result


def compare(paths, truth, questions=QUESTIONS):
    report = {}
    for name, path in paths.items():
        with path.open() as log:
            records = [json.loads(line) for line in log]
        if [(r["key"], r["question"]) for r in records] != questions:
            raise RuntimeError("Question list mismatch")
        calls = [c for r in records for c in r["calls"]]
        score = dict(completed=sum(r["answer"] != "INCOMPLETE" for r in records),
                     valid_queries=sum("rows" in c.get("result", {}) for c in calls),
                     totals=metrics(calls, 4096, sum(r["metrics"]["elapsed_s"] for r in records)))
        # Literal checks only. A matching number is not proof of sound reasoning.
        for r in records:
            target = truth.get(r["key"])
            if not target or "value" not in target:
                continue
            nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", r["answer"].replace(",", ""))]
            score[r["key"]] = dict(
                retrieved_exact_value=any(target["value"] in row for c in r["calls"]
                                          for row in c.get("result", {}).get("rows", [])),
                mentions_value=any(abs(v-target["value"]) < 0.0051 for v in nums),
                mentions_matching_id=any(i in nums for i in target["ids"]))
        report[name] = score
    return report


def main():
    p = options()
    p.add_argument("--check", action="store_true")
    p.add_argument("--model", choices=["both", *MODELS], default="both")
    args = p.parse_args()
    db = Snapshot(args.db, args.session)
    notes = notes_for(args)
    print(db.session, len(db.selected), "samples,", db.sessions, "sessions")
    if db.query("SELECT count(id) FROM samples")["rows"][0][0] != len(db.selected):
        raise RuntimeError("Snapshot mismatch")
    if args.check:
        print("Read-only snapshot ready. No inference.")
        return
    ai = Path.home()/"ai"
    binary = ai/"llama.cpp/build/bin/llama-server"
    names = list(MODELS) if args.model == "both" else [args.model]
    files = {name: ai/"models"/MODELS[name] for name in names}
    for file in [binary, *files.values()]:
        if not file.is_file():
            raise SystemExit(f"Missing {file}")
    folder = Path.home()/".local/state/donna"/datetime.datetime.now().strftime("%Y%m%d-%H%M%S-F")
    folder.mkdir(parents=True)
    print("Private interview logs", folder, flush=True)
    paths = {}
    for name, file in files.items():
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", args.port))
            except OSError as exc:
                raise SystemExit(f"Port unavailable. Stop the prior server first: {exc}")
        paths[name] = folder/(name+".jsonl")
        with server(binary, file, args.port):
            interview(db, local(args.port), paths[name], name, notes)
    truth = reference(db)
    report = compare(paths, truth)
    with (folder/"comparison.json").open("x") as out:
        json.dump(dict(session=db.session, prompt=SYSTEM, notes_used=bool(notes),
                       reference=truth, results=report), out, indent=2)
    print("Numeric cross-checks only. Review conclusions manually.", folder)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    os.umask(0o077)
    main()
