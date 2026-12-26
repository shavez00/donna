import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from donna_context import narrate
from donna_replay import investigate
from run_experiment_e import main, MODELS

ROWS = [
    (1, 59, 400, 10, None, 50, 0, 0, 0, 0),
    (2, 60, 900, 14, None, 20, -3, 0, 0, 0),
    (3, 62, 650, 13, None, 22, -2, 0, 0, 0),
    (4, 69, 810, 14, None, 21, -1, 0, 0, 0),
    (5, 120, 300, 9, None, 12, 1, 0, 0, 0),
]


class ExperimentE(unittest.TestCase):
    def test_narrative(self):
        s = narrate(60, ROWS)
        self.assertIn("650 rpm and PCM voltage reached its minimum of 13 V", s)
        self.assertIn("At 69s, engine speed was 810 rpm and PCM voltage was 14 V", s)
        self.assertIn("rose from -3 to -1, a change of 2 percentage points", s)
        self.assertIn("No readings for coolant temperature", s)
        self.assertNotIn("sample 1)", s)
        self.assertNotIn("sample 5)", s)
        self.assertNotIn("threshold", s)
        self.assertNotIn("/s", narrate(120, ROWS))

    def test_optional_sql(self):
        replies = iter(["SELECT min(rpm) FROM samples WHERE sec>=60", "WATCH sample 3"])
        r = investigate(60, ROWS[:-1], lambda m,n: (next(replies), "stop", "mock"), "E")
        self.assertEqual(r["valid_queries"], 1)
        self.assertEqual(r["assessment"], "WATCH sample 3")

    def test_runner(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch("run_experiment_e.server") as server, patch("run_experiment_e.drive", return_value=("abc", ROWS)), \
                patch("sys.argv", ["run_experiment_e.py", "--session", "abc", "--port", "0"]), \
                patch("donna_replay.chat", return_value=("UNKNOWN", "stop", "mock")) as chat:
            for file in ["llama.cpp/build/bin/llama-server", *["models/"+v for v in MODELS.values()]]:
                target = Path(tmp)/"ai"/file
                target.parent.mkdir(parents=True, exist_ok=True)
                target.touch()
            main()
            self.assertEqual(server.call_count, 2)
            self.assertEqual(chat.call_count, 6)
            for call in chat.call_args_list:
                self.assertEqual(call.args[2:], (768, 600, "off"))
            paths = list(Path(tmp).rglob("*.jsonl"))
            self.assertEqual(len(paths), 2)
            self.assertEqual({json.loads(p.read_text().splitlines()[0])["run_model"] for p in paths},
                             {"pocket", "qwen"})
