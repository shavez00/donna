"""Experiment G: bounded interview memory and evidence checks."""
import json
import math
import re
import sqlite3
import time

from donna_chat import SYSTEM, extract
from donna_replay import metrics

PROMPT = SYSTEM + """
Each question requires a fresh query. samples already selects this drive.
Never use a placeholder ID. history covers every recording. Use the previous
interview only for context. Verify claims against this question's SQL results.
A missing reading is not a negative finding. Only cite IDs returned by SQL.
When asked to review broadly, choose your own investigation."""
PLAYBOOK = {
    "triage": "Review the selected drive independently. Consider ranges, not just the final row.",
    "codes": "Inspect DISTINCT stored, pending and permanent together. Code age is not a code.",
    "drive_peak": "Use samples. Order by rpm descending and include id and sec in the same row.",
    "history_peak": "Use history across all sessions. Sort by rpm descending and include id.",
    "trims": "Compute both AVG values in one query over samples, without grouping by measurement.",
    "coolant": "Use MAX(coolant_F) over samples. Do not add an ID unless you retrieved it.",
    "dip": "Sort non-null pcm_volts in ascending order. Include id and sec.",
    "coincidence": "Use the sample from the preceding answer or independently find the minimum again.",
    "after": "Use the prior event time. Select sec, rpm and pcm_volts from samples from the event through five seconds later in time order.",
    "judgment": "Look at evidence for and against your hypothesis, including the event and surrounding measurements. Do not claim a confirmed fault.",
}

# Generic data requirements, never expected numeric answers.
REQUIRED = {
    "codes": ("stored", "pending", "permanent"),
    "drive_peak": ("rpm", "id", "sec"), "history_peak": ("rpm", "id"),
    "trims": ("short_trim_B1_pct", "short_trim_B2_pct"),
    "coolant": ("coolant_F",), "dip": ("pcm_volts", "id", "sec"),
    "coincidence": ("rpm", "id"), "after": ("sec", "rpm", "pcm_volts"),
    "judgment": ("pcm_volts",),
}


def memory(records, budget=1700):
    # Keep every standard turn represented. Spend extra space on recent turns.
    if not records:
        return ""
    selected = []
    for i, r in enumerate(reversed(records)):
        label = r["key"] if r["key"] in PLAYBOOK else r["question"][:80]
        text = " ".join(r["answer"].split())
        remaining = len(records) - i - 1
        room = min(len(text), budget - len(label) - 5 - min(remaining, 9)*105)
        if room <= 0:
            break
        if len(text) > room:
            text = text[:max(0,room-3)] + "..."
        line = label + ": " + text
        selected.append(line)
        budget -= len(line) + 1
    return "\n".join(reversed(selected))


def validate(key, sql, result):
    rows = result["rows"]
    if not rows:
        return "Empty result. Remove placeholder filters or correct your scope."
    def present(v):
        return v is not None and (not isinstance(v, str) or v.strip().lower() not in ("", "null", "unknown")) and (
            not isinstance(v, float) or math.isfinite(v))
    if not any(present(v) for row in rows for v in row):
        return "No usable measurements. NULL or unknown is not a negative finding."
    source = "history" if key == "history_peak" else "samples"
    if key in PLAYBOOK and not re.search(r'\bFROM\s+["`\[]?' + source + r'\b', sql, re.I):
        return f"Use FROM {source} for this question."
    extrema = {"drive_peak": ("rpm", "max"), "history_peak": ("rpm", "max"),
               "coolant": ("coolant_F", "max"), "dip": ("pcm_volts", "min")}
    if key in extrema:
        field, fn = extrema[key]
        direction = "desc" if fn == "max" else "asc"
        normalized = re.sub(r'["`\[\]]', "", sql.lower())
        column = rf"(?:\w+\.)?{field.lower()}\b"
        order = re.search(rf"\border\s+by\s+{column}\s*(asc|desc)?", normalized)
        if not (re.search(rf"\b{fn}\s*\(\s*{column}", normalized)
                or (order and (order[1] or "asc") == direction)):
            return f"Use {fn.upper()}({field}) or ORDER BY {field} {direction.upper()}."
    for field in REQUIRED.get(key, ()):
        if not re.search(r"\b" + field + r"\b", sql, re.I) and not re.search(r"SELECT\s+\*", sql, re.I):
            return f"Query the required column {field}."
    if key in REQUIRED and not any(all(present(v) for v in row) for row in rows):
        return "Missing fields. Query non-null values or report insufficient evidence."
    if key == "after":
        if len(rows) < 2:
            return "Need at least two samples to describe a change."
        if not re.search(r"\b(where|join)\b", sql, re.I):
            return "Select the event and the following five seconds using a time filter."
    return None


def interview_turn(db, key, question, records, ask, notes="", capacity=4096):
    started = time.monotonic()
    past = memory(records)
    system = PROMPT + ("\nOwner notes: " + notes if notes else "")
    instruction = PLAYBOOK.get(key, "Investigate the question using the appropriate table.")
    user = (("Previous interview (possibly abbreviated):\n" + past + "\n") if past else "")
    user += f"Current question: {question}\n{instruction}\nFirst reply with one SELECT only."
    messages = [dict(role="system", content=system), dict(role="user", content=user)]
    record = dict(key=key, session=db.session, question=question, memory=past,
                  instruction=instruction, calls=[], answer="INCOMPLETE", status="incomplete")
    seen = set()
    accepted = 0
    for turn in range(3):
        answer, finish, model, usage, timing = ask(messages, 200 if turn == 0 else 256)
        call = dict(answer=answer, finish=finish, model=model, usage=usage, timings=timing)
        record["calls"].append(call)
        sql = extract(answer)
        if accepted and not sql and finish == "stop" and answer.strip():
            if answer.strip().upper().startswith("UNKNOWN"):
                record.update(answer="UNKNOWN", status="unknown")
            else:
                record.update(answer=answer, status="answered")
            break
        if turn == 2:
            break
        call["sql"] = sql
        try:
            if not sql or finish != "stop":
                raise ValueError("Need one complete SELECT.")
            if sql in seen:
                raise ValueError("Do not repeat an unsuccessful query.")
            seen.add(sql)
            result = db.query(sql)
            call["result"] = result
            error = validate(key, sql, result)
        except (ValueError, sqlite3.Error, OverflowError) as exc:
            error = str(exc)[:150]
        if error:
            call["rejected"] = error
            if turn and not accepted:
                record.update(answer="UNKNOWN", status="no_evidence")
                break
            feedback = "Query rejected: " + error
        else:
            accepted += 1
            feedback = json.dumps(result, separators=(",", ":"))
        if turn:
            feedback += " Answer now using only accepted results. No SQL. If insufficient, say UNKNOWN."
        elif accepted:
            feedback += " Answer now or send a second SELECT for additional evidence."
        else:
            feedback += " Retry with a corrected SELECT only."
        messages.extend([dict(role="assistant", content=sql or answer[:100]),
                         dict(role="user", content=feedback)])
    record["accepted_queries"] = accepted
    record["metrics"] = metrics(record["calls"], capacity, time.monotonic()-started)
    return record
