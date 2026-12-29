"""Pocket Mechanic chooses and investigates one observation before directed questions."""
import re
import os

from donna_g import interview_turn
from run_experiment_f import QUESTIONS as BASE
from run_experiment_g import main as launch

PROBES = [
    ("choose", "Choose the most unusual observation you found in this drive. "
     "Locate it in samples. Cite its measurement, value, id and sec and explain your choice."),
    ("surroundings", "Investigate that same observation in samples. Compare readings immediately "
     "before, during and after it in time order. Cite id and sec separately and describe "
     "what changed together. If timing is unclear say UNKNOWN."),
    ("recurrence", "Search the entire selected drive in samples for similar occurrences. "
     "State your comparison criterion and evidence. Was your observation isolated, recurring "
     "or sustained? Distinguish adjacent readings from separate episodes. Say UNKNOWN if unsure."),
]
QUESTIONS = BASE[:1] + PROBES + BASE[1:]
BLIND = {key for key, _ in QUESTIONS[:4]}


class DriveOnly:
    def __init__(self, db):
        self.session = db.session
        self.db = db

    def query(self, sql):
        if re.search(r"\bhistory\b", sql, re.I):
            raise ValueError("Only samples is available for this drive review.")
        return self.db.query(sql)


def turn(db, key, question, records, ask, notes):
    if notes:
        raise ValueError("No owner hints in H")
    if key in BLIND:
        # Even a history query cannot leak a different session into discovery.
        db = DriveOnly(db)
    else:
        # Preserve G's original follow-up context and memory budget.
        records = [r for r in records if r["key"] not in BLIND - {"triage"}]
    record = interview_turn(db, key, question, records, ask)
    record["phase"] = "blind" if key in BLIND else "directed"
    return record


def review(records, truth):
    # Post-run evidence only. A literal mention is not an independent diagnosis.
    blind = {r["key"]: dict(answer=r["answer"], status=r["status"],
                            queries=[c["sql"] for c in r["calls"]
                                     if "result" in c and "rejected" not in c])
             for r in records if r["phase"] == "blind"}
    timeline = []
    if truth.get("dip"):
        event = truth["event"]
        origin = next(r["sec"] for r in event if r["id"] == truth["dip"]["ids"][0])
        timeline = [dict(id=r["id"], sec=r["sec"], relative_s=round(r["sec"]-origin, 3),
                         rpm=r["rpm"], pcm_volts=r["pcm_volts"]) for r in event]
    return dict(blind_review=blind, reference_timeline=timeline)


def main():
    launch(experiment="H", questions=QUESTIONS, turn=turn, review=review)


if __name__ == "__main__":
    os.umask(0o077)
    main()
