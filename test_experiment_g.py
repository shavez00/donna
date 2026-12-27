import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from donna_chat import Snapshot
from donna_g import interview_turn, memory, validate, PLAYBOOK
from run_experiment_f import QUESTIONS
from run_experiment_g import main, MODELS


def scripted(*answers):
    it = iter(answers)
    return lambda msgs, limit: (next(it), "stop", "mock", {}, {})


class TestG(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root/"test.sqlite"
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE samples(session,t,data)")
        for index, rpm in enumerate([3000, 800, 500, 700]):
            data = dict(rpm=rpm, pcm_volts=[13,14,12,14][index], coolant_F=190,
                        short_trim_B1_pct=1, short_trim_B2_pct=2,
                        codes=dict(stored="none", pending="none", permanent="none"))
            conn.execute("INSERT INTO samples VALUES(?,?,?)", ("old" if not index else "new",
                         index, json.dumps(data)))
        conn.commit()
        conn.close()
        self.db = Snapshot(self.path)

    def test_retry_empty_and_null(self):
        ask = scripted("SELECT rpm FROM samples WHERE id=-1",
                       "SELECT min(pcm_volts),id,sec FROM samples WHERE id=-1")
        r = interview_turn(self.db, "dip", "test", [], ask)
        self.assertEqual(r["answer"], "UNKNOWN")
        self.assertEqual(r["status"], "no_evidence")
        self.assertEqual(r["accepted_queries"], 0)

    def test_retry_scope(self):
        ask = scripted("SELECT max(rpm),id FROM samples", "SELECT max(rpm),id FROM history",
                       "3000 rpm at id 1")
        r = interview_turn(self.db, "history_peak", "test", [], ask)
        self.assertIn("rejected",r["calls"][0])
        self.assertEqual(r["accepted_queries"],1)
        self.assertEqual(r["status"],"answered")

    def test_memory_bound(self):
        records = [dict(key=k,question=q,answer="x"*900) for k,q in QUESTIONS]
        previous = memory(records)
        self.assertLessEqual(len(previous),1700)
        for key in PLAYBOOK:
            self.assertIn(key+":", previous)

    def test_bad_peak(self):
        sql = "SELECT rpm,id,sec FROM samples ORDER BY sec DESC LIMIT 1"
        self.assertIsNotNone(validate("drive_peak", sql, self.db.query(sql)))

    def test_full_run(self):
        for file in ["llama.cpp/build/bin/llama-server","models/"+MODELS["pocket"]]:
            target = self.root/"ai"/file
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch()
        queries = ["SELECT avg(rpm) FROM samples",
                   "SELECT DISTINCT stored,pending,permanent FROM samples",
                   "SELECT rpm,id,sec FROM samples ORDER BY rpm DESC LIMIT 1",
                   "SELECT max(rpm),id FROM history",
                   "SELECT avg(short_trim_B1_pct),avg(short_trim_B2_pct) FROM samples",
                   "SELECT max(coolant_F) FROM samples",
                   "SELECT min(pcm_volts),id,sec FROM samples",
                   "SELECT rpm,id FROM samples WHERE id=3",
                   "SELECT sec,rpm,pcm_volts FROM samples WHERE sec BETWEEN 1 AND 6",
                   "SELECT avg(pcm_volts) FROM samples"]
        replies = [item for i,sql in enumerate(queries) for item in (sql, f"result {i}")]
        with patch.object(Path,"home",return_value=self.root), patch("run_experiment_g.server") as srv, \
                patch("run_experiment_g.local",return_value=scripted(*replies)), \
                patch("sys.argv",["G","--db",str(self.path),"--port","0","--expect-samples","3"]):
            main()
        self.assertEqual(srv.call_count,1)
        records = [json.loads(line) for line in next(self.root.rglob("pocket.jsonl")).read_text().splitlines()]
        self.assertEqual(records[0]["memory"],"")
        self.assertNotIn("voltage", records[0]["instruction"])
        self.assertIn("dip: result 6",records[8]["memory"])
        self.assertIn("coincidence: result 7",records[9]["memory"])
        self.assertEqual(sum(r["accepted_queries"] for r in records),10)
        self.assertEqual(json.loads(next(self.root.rglob("comparison.json")).read_text())
                         ["results"]["pocket"]["answers"],10)
