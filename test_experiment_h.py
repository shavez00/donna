import json
from pathlib import Path
import unittest
from unittest.mock import patch

import run_experiment_h as h
import test_experiment_g as g


class TestH(unittest.TestCase):
    def setUp(self):
        g.TestG.setUp(self)

    def test_blind_order(self):
        self.assertEqual(h.QUESTIONS[:1] + h.QUESTIONS[4:], h.BASE)
        for key, q in h.QUESTIONS[:4]:
            self.assertNotRegex(q.lower(), "volt|charg|alternator|2910|12[.]899|946")
            self.assertIn(key, h.BLIND)

    def test_no_hints(self):
        with self.assertRaises(ValueError):
            h.turn(self.db, "triage", "?", [], None, "owner notes")
        with self.assertRaises(ValueError):
            h.DriveOnly(self.db).query('SELECT max(rpm) FROM "HISTORY"')

    def test_missing_voltage(self):
        self.assertEqual(h.review([], {"dip": None})["reference_timeline"], [])

    def test_full_interview(self):
        for file in ["llama.cpp/build/bin/llama-server","models/"+g.MODELS["pocket"]]:
            target = self.root/"ai"/file
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch()
        queries = [
            "SELECT avg(rpm) FROM samples",
            "SELECT id,sec,rpm FROM samples ORDER BY rpm LIMIT 1",
            "SELECT id,sec,rpm FROM samples ORDER BY sec",
            "SELECT count(*) FROM samples WHERE rpm=500",
            "SELECT DISTINCT stored,pending,permanent FROM samples",
            "SELECT rpm,id,sec FROM samples ORDER BY rpm DESC LIMIT 1",
            "SELECT max(rpm),id FROM history",
            "SELECT avg(short_trim_B1_pct),avg(short_trim_B2_pct) FROM samples",
            "SELECT max(coolant_F) FROM samples",
            "SELECT min(pcm_volts),id,sec FROM samples",
            "SELECT rpm,id FROM samples WHERE id=3",
            "SELECT sec,rpm,pcm_volts FROM samples WHERE sec BETWEEN 1 AND 6",
            "SELECT avg(pcm_volts) FROM samples"]
        replies = g.scripted(*(v for i,q in enumerate(queries) for v in (q, f"answer_{i}.")))
        with patch.object(Path, "home", return_value=self.root), patch("run_experiment_g.server"), \
                patch("run_experiment_g.local", return_value=replies), \
                patch("sys.argv", ["H","--db",str(self.path),"--port","0","--expect-samples","3"]):
            h.main()
        folder = next(self.root.rglob("*-H"))
        rows = [json.loads(line) for line in (folder/"pocket.jsonl").read_text().splitlines()]
        self.assertEqual(rows[0]["memory"], "")
        self.assertIn("answer_1.", rows[3]["memory"])
        self.assertEqual(rows[4]["memory"], "triage: answer_0.")
        report = json.loads((folder/"comparison.json").read_text())
        self.assertEqual(report["experiment"], "H")
        scores = report["results"]["pocket"]
        self.assertEqual(scores["answers"], 13)
        self.assertTrue(scores["history_peak"]["retrieved_exact_value"])
        self.assertEqual(set(scores["blind_review"]), h.BLIND)
        self.assertEqual([r["relative_s"] for r in scores["reference_timeline"]], [-1,0,1])
