import json
import unittest
from unittest.mock import patch
from donna_context import summarize
from donna_replay import investigate, compact_result

ROWS = [
    (1, 59, 1000, 15, None, 70, 0, 0, 0, 0),
    (2, 60, 600, 14, None, 20, -5, 0, 0, 0),
    (3, 61, 500, 13, None, 22, -3, 1, 0, 0),
    (4, 62, 700, 14, None, 21, -4, 2, 0, 0),
]


class ContextTest(unittest.TestCase):
    def test_values(self):
        s = summarize(60, ROWS)
        self.assertIn("rpm 3 500@61 700@62 600 600 81.65 600 700 100 16.667 up 50", s)
        self.assertIn("3 61 500 13 NA 22 -3 1 0 0 rpm:min pcm_volts:min", s)
        self.assertIn("coolant_F 0 NA", s)
        self.assertIn("1 20 up 0.5", s)
        self.assertIn("2 NA up 1", s)
        self.assertNotIn("1000", s)
        self.assertEqual(s.count("pcm_volts:max"), 1)

    def test_short_window(self):
        self.assertIn("700 700 NA NA NA NA", summarize(62, ROWS))

    def test_direct(self):
        def ask(messages, limit):
            self.assertEqual(limit, 768)
            self.assertIn("rpm:min", messages[1]["content"])
            return "WATCH sample 3", "stop", "mock"
        r = investigate(60, ROWS, ask, "C")
        self.assertEqual(r["valid_queries"], 0)
        self.assertEqual(r["assessment"], "WATCH sample 3")

    def test_queries(self):
        answers = iter(["SELECT min(rpm) FROM samples", "SELECT max(rpm) FROM samples", "UNKNOWN"])
        r = investigate(60, ROWS, lambda m,n: (next(answers), "stop", "mock"), "C")
        self.assertEqual(r["valid_queries"], 2)
        self.assertEqual(r["calls"][0]["shown_result"]["rows"], [(500,)])
        self.assertEqual(r["assessment"], "UNKNOWN")

    @patch("donna_replay.http.client.HTTPConnection")
    def test_pocket_mechanic(self, connection):
        from donna_replay import chat
        conn = connection.return_value
        response = conn.getresponse.return_value
        response.status = 200
        for count in (None, 0, 22):
            details = {} if count is None else {"reasoning_tokens": count}
            message = {"content": None, "reasoning_content": "private"}
            response.read.return_value = json.dumps({
                "choices": [{"message": message, "finish_reason": "length"}],
                "usage": {"completion_tokens": 77, "prompt_tokens": 100,
                          "completion_tokens_details": details}})
            r = investigate(60, ROWS, lambda m,n: chat(8080, m, n, thinking="off"),
                            "C", max_tokens=77)
            connection.assert_called_with("127.0.0.1", 8080, timeout=600)
            payload = json.loads(conn.request.call_args.args[2])
            self.assertEqual(payload["max_tokens"], 77)
            self.assertIs(payload["chat_template_kwargs"]["enable_thinking"], False)
            self.assertEqual(r["metrics"]["reasoning_tokens"], count)
            self.assertEqual(r["metrics"]["total_tokens"], 177)
            self.assertEqual(r["metrics"]["reasoning_fields"], 1)
            self.assertNotIn("private", json.dumps(r))
            self.assertNotIn("assessment", r)

    def test_bounded_results(self):
        result = dict(rows=[[i]*30 for i in range(12)], columns=["x"], more=False)
        self.assertTrue(compact_result(result)["more"])
        self.assertEqual(len(result["rows"]), 12)
