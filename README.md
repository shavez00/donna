# Donna

Local F-150 telemetry triage. The live recorder (donna_triage.py) is unchanged.
SQL investigation is opt-in through the offline replay command.

## Blind replay

Use Python 3.11+ and start your local llama-server on 127.0.0.1:8080 with
a 4096-token context. No truck connection or additional packages required.

    python3 -m unittest -v test_donna_sql
    python3 donna_replay.py --check
    python3 donna_replay.py

Defaults to the newest recording in donna_f150.sqlite. Add --db PATH,
--session UNIQUE_PREFIX or --port PORT as needed. The check verifies
coverage without calling a model. Run from the directory with the database.

Each minute gets a fresh conversation. Donna writes a SELECT, can follow up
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
