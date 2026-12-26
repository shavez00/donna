"""Chronological SQL-assisted Donna replay, independent of live collection."""
import argparse
import datetime
import http.client
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

from donna_sql import COLUMNS, drive, query_database
from donna_context import summarize, narrate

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


ENRICHED = PROMPT + """
Python calculated the statistics. Interpret the relationships across sensors
and time. Check for brief changes even if the endpoints are similar.
Use the same sampled row to establish coincidence. Never assume a cause.
You can answer immediately or use up to two SELECTs for verification.
Use short queries with few columns. Start the final answer with the status
and cite the actual readings and sample time. Do not repeat the table."""


def compact_result(result):
    # Bound extra context per SQL turn without altering the saved results.
    if "rows" not in result:
        return result
    brief = dict(result, rows=list(result["rows"]))
    while len(json.dumps(brief, separators=(",", ":"))) > 560:
        if not brief["rows"]:
            return {"error": "Too many columns. Request fewer columns."}
        brief["rows"].pop()
        brief["more"] = True
    return brief


def chat(port, messages, limit, timeout=600, thinking="auto"):
    payload = dict(model="local", messages=messages, temperature=0,
                   max_tokens=limit, seed=42)
    if thinking == "off":
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    body = json.dumps(payload)
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)) as conn:
        conn.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json"})
        resp = conn.getresponse()
        if resp.status != 200:
            raise RuntimeError(f"llama-server HTTP {resp.status}: {resp.read(250)!r}")
        data = json.load(resp)
        choice = data["choices"][0]
        message = choice["message"]
        usage = dict(data.get("usage") or {})
        details = usage.get("completion_tokens_details") or {}
        if "reasoning_tokens" in details:
            usage["reasoning_tokens"] = details["reasoning_tokens"]
        # Track presence without saving or printing separate reasoning text.
        usage["has_reasoning_field_content"] = bool(message.get("reasoning_content")
                                                    or message.get("reasoning"))
        return ((message.get("content") or "").strip(), choice.get("finish_reason"),
                data.get("model"), usage, data.get("timings") or {})


def context_size(port):
    """Use the server's per-slot capacity when exposed."""
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
            conn.request("GET", "/props")
            response = conn.getresponse()
            if response.status == 200:
                size = json.load(response)["default_generation_settings"]["n_ctx"]
                if isinstance(size, int) and size > 0:
                    return size
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
        pass
    return None


def metrics(calls, capacity, elapsed):
    # Count repeated input on every call. Context occupancy is per request.
    def combine(values, operation=sum):
        return operation(values) if values and None not in values else None

    inputs = [c["usage"].get("prompt_tokens") for c in calls]
    outputs = [c["usage"].get("completion_tokens") for c in calls]
    reasoning = [c["usage"].get("reasoning_tokens") for c in calls]
    totals = [c["usage"].get("total_tokens") or combine([a, b])
              for c, a, b in zip(calls, inputs, outputs)]
    peak = combine(totals, max)
    ms = combine([c["timings"].get("predicted_ms") for c in calls])
    tokens = combine(outputs)
    return dict(requests=len(calls), prompt_tokens=combine(inputs), completion_tokens=tokens,
                reasoning_tokens=combine(reasoning),
                reasoning_fields=sum(bool(c["usage"].get("has_reasoning_field_content")) for c in calls),
                total_tokens=combine(totals), peak_tokens=peak, context_capacity=capacity,
                peak_pct=round(100*peak/capacity, 2) if capacity and peak is not None else None,
                generation_tps=round(tokens*1000/ms, 2) if ms and tokens is not None else None,
                length_stops=sum(c["finish"] == "length" for c in calls),
                elapsed_s=round(elapsed, 3))


def display(stats):
    values = {k: v if v is not None else "n/a" for k, v in stats.items()}
    percent = "" if stats["peak_pct"] is None else f" ({stats['peak_pct']}%)"
    print(("Tokens in {prompt_tokens} | out {completion_tokens} | total {total_tokens}"
           " | peak {peak_tokens}/{context_capacity}" + percent +
           " | generation {generation_tps} tok/s | elapsed {elapsed_s}s"
           " | reasoning tokens {reasoning_tokens} | reasoning fields {reasoning_fields}/{requests}"
           " | length stops {length_stops}").format(**values), flush=True)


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


def investigate(start, rows, ask, experiment="A", capacity=None, max_tokens=None):
    started = time.monotonic()
    prompt = {"A": PROMPT, "B": INVESTIGATIVE, "C": ENRICHED, "E": ENRICHED}[experiment]
    messages = [dict(role="system", content=prompt), dict(role="user", content=(
        f"Review sec >= {start} through {rows[-1][1]}. First return only a SELECT for this interval."))]
    record = dict(start=start, end=rows[-1][1], calls=[], valid_queries=0,
                  experiment=experiment, system_prompt=prompt)
    enriched = experiment in ("C", "E")
    limit = max_tokens if max_tokens is not None else (768 if enriched else 160)
    record["max_tokens"] = limit
    if enriched:
        record["summary"] = (narrate if experiment == "E" else summarize)(start, rows)
        messages[1]["content"] = f"Review {start} through {rows[-1][1]} seconds.\n" + record["summary"]
    for turn in range(3):
        request_start = time.monotonic()
        answer, finish, model, *extra = ask(messages, limit)
        usage, timings = extra or ({}, {})
        call = dict(answer=answer, finish=finish, model=model, usage=usage, timings=timings,
                    elapsed_s=round(time.monotonic()-request_start, 3))
        record["calls"].append(call)
        sql = answer.removeprefix("```sql").removeprefix("```").removesuffix("```").strip()
        if not sql.upper().startswith("SELECT") and (enriched or (turn and record["valid_queries"])):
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
        if enriched:
            result = call["shown_result"] = compact_result(result)
        instruction = ("Give your final assessment now." if turn else
                       "Return another SELECT or your final assessment." if record["valid_queries"]
                       else "Retry with one raw SELECT.")
        messages.extend([dict(role="assistant", content=answer),
                         dict(role="user", content=json.dumps(result, separators=(",", ":"))+" "+instruction)])
    record["metrics"] = metrics(record["calls"], capacity, time.monotonic()-started)
    return record


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", default="donna_f150.sqlite")
    p.add_argument("--session", default="", help="Unique prefix, default latest")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--max-tokens", type=int, help="Output cap per reply (C/E 768, A/B 160)")
    p.add_argument("--timeout", type=int, default=600, help="Model socket timeout in seconds (600)")
    p.add_argument("--thinking", choices=("auto", "off"),
                   help="Request thinking off or leave server defaults (C/E off, A/B auto)")
    p.add_argument("--ctx", type=int, help="Override detected per-request context capacity")
    p.add_argument("--experiment", type=str.upper, choices=("A", "B", "C", "E"), default="A",
                   help="A: original, B: investigate ranges, C: statistics, E: narrative")
    p.add_argument("--check", action="store_true", help="Check data and SQL only, no model")
    args = p.parse_args()
    if args.timeout < 1 or (args.max_tokens is not None and args.max_tokens < 1):
        p.error("--timeout and --max-tokens must be positive")
    if args.ctx is not None and args.ctx < 1:
        p.error("--ctx must be positive")
    session, rows = drive(args.db, args.session)
    replay(args, session, rows)


def replay(args, session, rows, label=""):
    enriched = args.experiment in ("C", "E")
    thinking = args.thinking or ("off" if enriched else "auto")
    limit = args.max_tokens or (768 if enriched else 160)
    print("Experiment", args.experiment, session, len(rows), "samples", rows[-1][1], "seconds")
    if args.check:
        count = 0
        for start, visible in windows(rows):
            if enriched:
                summary = (narrate if args.experiment == "E" else summarize)(start, visible)
                print(start, "seconds |", len(summary), "summary characters")
            result = query_database(visible, f"SELECT count(*) FROM samples WHERE sec >= {start}")
            count += result["rows"][0][0]
        if count != len(rows):
            raise RuntimeError("Window coverage mismatch")
        print(count, "samples checked. No model called.")
        return
    folder = Path.home()/".local"/"state"/"donna"
    folder.mkdir(parents=True, exist_ok=True)
    suffix = f"-{label}" if label else ""
    path = folder / (datetime.datetime.now().strftime("%Y%m%d-%H%M%S")+f"-{args.experiment}{suffix}.jsonl")
    print("Private replay log", path, flush=True)
    capacity = args.ctx or context_size(args.port)
    print("Context per request", capacity or "unknown (set --ctx if known)")
    print(f"Output cap {limit} | timeout {args.timeout}s | thinking request {thinking}")
    calls = []
    started = time.monotonic()
    with path.open("x") as log:
        for start, visible in windows(rows):
            print(f"Reviewing from {start}s...", flush=True)
            result = investigate(start, visible,
                                 lambda m, n: chat(args.port, m, n, args.timeout, thinking),
                                 args.experiment, capacity, limit)
            result.update(timeout_s=args.timeout, thinking_requested=thinking)
            if label:
                result["run_model"] = label
            calls.extend({k: c[k] for k in ("usage", "timings", "finish")} for c in result["calls"])
            result["cumulative"] = metrics(calls, capacity, time.monotonic()-started)
            result["session"] = session
            print(json.dumps(result), file=log, flush=True)
            print(result["valid_queries"], "queries |", result.get("assessment", "INCOMPLETE"), flush=True)
            display(result["metrics"])
    print("Replay total")
    display(result["cumulative"])
    return path


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, RuntimeError, ValueError, sqlite3.Error, http.client.HTTPException) as e:
        sys.exit(f"Replay stopped: {e}")

