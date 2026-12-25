# Donna

Local F-150 telemetry triage. The live recorder (donna_triage.py) is unchanged.
SQL investigation is opt-in through the offline replay command.

## Blind replay

Experiment C uses the same SQL tool and automatically summarizes each
minute. Run the check to validate local sample coverage and summary generation
without inference. Character counts are not token counts.

    python3 donna_replay.py --session f4304 --experiment C --check
    python3 donna_replay.py --session f4304 --experiment C

Keep the same model and 4096-token context as A/B. C permits a direct
assessment or up to two SELECTs. Each reply has a 384-token ceiling.
The private C log includes summary, full tool result and shown_result
(limited to 560 JSON characters), plus usage and timing when available.
The original A and B modes keep their 160-token ceiling.

Statistics exclude missing readings. Each extreme uses the first matching
sample with the other sensors from that row. Sensors are polled in sequence.
Change magnitude, direction, percentage and average rate use the first
and last valid readings. Percent uses the absolute starting value and is
unavailable for a zero baseline. Standard deviation is population SD.
No thresholds or diagnostic rules are applied.

Use Python 3.11+ and start your local llama-server on 127.0.0.1:8080 with
a 4096-token context. No truck connection or additional packages required.

    python3 -m unittest -v test_donna_sql
    python3 donna_replay.py --check
    python3 donna_replay.py

Defaults to the newest recording in donna_f150.sqlite. Add --db PATH,
--session UNIQUE_PREFIX or --port PORT as needed. The check verifies
coverage without calling a model. Run from the directory with the database.

Each minute gets a fresh conversation. In A and B, Donna writes a SELECT, can follow up
or correct a mistake once, and returns a preliminary assessment. Only the
numeric samples from this session through that minute are visible. The
original file opens read-only. SQL runs on a disposable in-memory table
with limited functions, execution budget and output. No previous replies,
maintenance notes or event labels enter the prompt. No live actions.

Logs in ~/.local/state/donna/ contain SQL, results and answers. Keep these
private. INCOMPLETE means no usable assessment. Check the log to distinguish
a missed query from a missed interpretation. Score only explicit observations
with matching evidence, and check false alarms in other intervals. A NORMAL
response cannot establish vehicle health. This is a retrospective test,
not a measure of real-time alert speed.
