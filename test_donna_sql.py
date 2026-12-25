import sqlite3
import unittest
from donna_sql import query_database
from donna_replay import windows, investigate

ROWS = [(i, i, *([i]*8)) for i in range(150)]


class TestReplay(unittest.TestCase):
    def test_visibility(self):
        for start, rows in windows(ROWS):
            self.assertEqual(query_database(rows, "SELECT max(sec) FROM samples")["rows"],
                             [(min(start+59, 149),)])
            self.assertTrue(query_database(rows, "SELECT id FROM samples")["more"])

    def test_rejected(self):
        for sql in ["UPDATE samples SET rpm=0", "PRAGMA database_list",
                    "ATTACH 'x' AS x", "SELECT * FROM reviews", "SELECT * FROM sqlite_master",
                    "SELECT load_extension('x')", "SELECT readfile('x')",
                    "SELECT * FROM samples; DELETE FROM samples", "SELECT randomblob(1000000)",
                    "SELECT count(*) FROM samples a,samples b,samples c,samples d"]:
            with self.subTest(sql=sql), self.assertRaises((sqlite3.Error, ValueError)):
                query_database(ROWS, sql)

    def test_dialog(self):
        replies = iter(["SELECT bogus FROM samples", "SELECT max(rpm) FROM samples", "WATCH id 149"])
        def ask(messages, limit):
            return next(replies), "stop", "mock"
        report = investigate(120, ROWS, ask)
        self.assertEqual(report["valid_queries"], 1)
        self.assertEqual(report["assessment"], "WATCH id 149")

    def test_invalid(self):
        for reply in ["NORMAL", "DELETE FROM samples"]:
            self.assertNotIn("assessment", investigate(120, ROWS, lambda m,n: (reply,"stop","mock")))
        replies = iter([("SELECT id FROM samples","stop","mock"),("NORMAL","length","mock")])
        self.assertNotIn("assessment", investigate(120, ROWS, lambda m,n: next(replies)))

