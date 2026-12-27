import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from donna_chat import Snapshot, investigate
from run_experiment_f import compare, interview, reference, QUESTIONS, main, MODELS


class TestF(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root/"test.sqlite"
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE samples(session,t,data)")
        db.execute("CREATE TABLE reviews(secret)")
        for i, rpm in enumerate([3000, 800, 500, 700]):
            data = dict(rpm=rpm, pcm_volts=[13,14,12,14][i],
                        codes={"pending":"P0001" if i == 2 else "none"})
            db.execute("INSERT INTO samples VALUES(?,?,?)", ("old" if not i else "new", i, json.dumps(data)))
        db.commit()
        db.close()
        self.db = Snapshot(self.path)

    def test_scope(self):
        self.assertEqual(self.db.query("SELECT max(rpm) FROM history")["rows"], [(3000,)])
        self.assertEqual(self.db.query("SELECT max(rpm) FROM samples")["rows"], [(800,)])
        self.assertEqual(self.db.query("SELECT count(*) FROM samples")["rows"], [(3,)])
        self.assertEqual(self.db.query("SELECT pending,stored FROM samples WHERE id=3")["rows"],
                         [("P0001","unknown")])
        self.assertEqual(reference(self.db)["coincidence"], {"value":500,"ids":[3]})

    def test_isolation(self):
        for q in ["DELETE FROM samples", "SELECT * FROM reviews", "SELECT * FROM sqlite_master",
                  "SELECT * FROM history; DELETE FROM samples", "SELECT load_extension('x')"]:
            with self.assertRaises((ValueError, sqlite3.Error)):
                self.db.query(q)

    def test_appended_sql(self):
        replies = iter(["Let me check.\nSELECT min(pcm_volts) FROM samples;", "12 V"])
        r = investigate(self.db,"minimum?",lambda m,n:(next(replies),"stop","stub",{},{}))
        self.assertEqual(r["calls"][0]["result"]["rows"], [(12,)])
        self.assertEqual(r["answer"], "12 V")

    def test_no_sql(self):
        r = investigate(self.db,"minimum?",lambda m,n:("12 V","stop","stub",{},{}))
        self.assertEqual(r["answer"], "INCOMPLETE")

    def test_benchmark(self):
        for file in ["llama.cpp/build/bin/llama-server", *["models/"+v for v in MODELS.values()]]:
            target = self.root/"ai"/file
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch()
        def ask(m, limit):
            if limit == 200:
                self.assertEqual(len(m), 4 if m[-1]["content"]==QUESTIONS[7][1] else 2)
                return "SELECT min(pcm_volts) FROM samples","stop","stub",{},{}
            return "12 V sample 3","stop","stub",{},{}
        with patch.object(Path,"home",return_value=self.root), patch("run_experiment_f.server") as srv, \
                patch("run_experiment_f.local",return_value=ask), \
                patch("sys.argv",["F","--db",str(self.path),"--port","0"]):
            main()
        self.assertEqual(srv.call_count,2)
        report=json.loads(next(self.root.rglob("comparison.json")).read_text())
        for name in MODELS:
            r=report["results"][name]
            self.assertEqual(r["completed"],10)
            self.assertTrue(all(r["dip"].values()))
            self.assertFalse(r["drive_peak"]["mentions_value"])
