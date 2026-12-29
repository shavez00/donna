"""Run the G playbook on a saved drive, or ask interactive follow-ups."""
import datetime
import json
import os
from pathlib import Path
import socket

from donna_chat import Snapshot, local, notes_for, options
from donna_g import interview_turn, PROMPT
from donna_replay import display
from run_experiment_e import MODELS, server
from run_experiment_f import QUESTIONS, compare, reference


def run(db, ask, folder, notes, interactive=False, *, experiment="G",
        questions=QUESTIONS, turn=interview_turn, review=None):
    records = []
    path = folder / "pocket.jsonl"
    with path.open("x") as log:
        for key, question in questions:
            print(key, question, flush=True)
            record = turn(db, key, question, records, ask, notes)
            record["run_model"] = "pocket"
            records.append(record)
            print(json.dumps(record), file=log, flush=True)
            print(record["status"], record["answer"], flush=True)
            display(record["metrics"])
    # No reference data is ever sent to the model.
    truth = reference(db)
    report = compare({"pocket": path}, truth, questions)["pocket"]
    report["rounds_finished"] = report.pop("completed")
    report["sql_executed"] = report.pop("valid_queries")
    report["statuses"] = {r["key"]: r["status"] for r in records}
    report["answers"] = sum(r["status"] == "answered" for r in records)
    report["rejections"] = sum("rejected" in c for r in records for c in r["calls"])
    if review:
        report.update(review(records, truth))
    with (folder/"comparison.json").open("x") as out:
        json.dump(dict(experiment=experiment, session=db.session, prompt=PROMPT, notes_used=bool(notes),
                       reference=truth, results={"pocket":report}), out, indent=2)
    print("Numeric checks only. Review conclusions and SQL manually.", folder)
    print(json.dumps(report, indent=2), flush=True)
    if interactive:
        print("Follow-up mode. /quit exits, /reset clears interview memory.")
        while True:
            try:
                question = input("Mark > ").strip()
            except (KeyboardInterrupt, EOFError):
                break
            if question == "/quit":
                break
            if question == "/reset":
                records.clear()
            elif question:
                record = interview_turn(db, "chat", question, records, ask, notes)
                records.append(record)
                print(record["answer"])
                display(record["metrics"])


def main(experiment="G", **settings):
    parser = options()
    parser.add_argument("--check", action="store_true", help="Offline preflight, no inference")
    parser.add_argument("--interactive", action="store_true", help="Keep Pocket running for follow-ups")
    parser.add_argument("--expect-samples", type=int)
    args = parser.parse_args()
    if experiment == "H" and (args.history_file or args.interactive):
        parser.error("H uses a fixed blind interview without owner notes or interactive follow-ups")
    db = Snapshot(args.db, args.session)
    notes = notes_for(args)
    print("Session", db.session, len(db.selected), "samples;", db.sessions, "recordings")
    if args.expect_samples is not None and args.expect_samples != len(db.selected):
        parser.error("Selected drive sample count differs from expected")
    for table, data in (("samples",db.selected), ("history",db.rows)):
        if db.query(f"SELECT COUNT(id) FROM {table}")["rows"][0][0] != len(data):
            raise RuntimeError("Snapshot mismatch")
    ai = Path.home()/"ai"
    binary = ai/"llama.cpp/build/bin/llama-server"
    model = ai/"models"/MODELS["pocket"]
    for file in (binary, model):
        if not file.is_file():
            parser.error(f"Missing {file}")
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", args.port))
        except OSError as exc:
            parser.error(f"Port unavailable. Stop prior Donna server or use --port: {exc}")
    if args.check:
        print("Pocket files and read-only snapshot checked. No inference.")
        return
    folder = Path.home()/".local/state/donna"/datetime.datetime.now().strftime("%Y%m%d-%H%M%S-" + experiment)
    folder.mkdir(parents=True)
    print("Private logs", folder, flush=True)
    with server(binary, model, args.port):
        run(db, local(args.port), folder, notes, args.interactive, experiment=experiment, **settings)


if __name__ == "__main__":
    os.umask(0o077)
    main()
