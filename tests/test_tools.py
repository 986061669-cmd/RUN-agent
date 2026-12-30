# -*- coding: utf-8 -*-
import json
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.web_search import web_search
from tools.web_fetch import web_fetch
from tools.calculator import calculator
from tools.datetime_tool import get_datetime
from tools.wikipedia import wikipedia
from tools.translate import translate
from tools.registry import TOOLS, execute_tool


class TestTools(unittest.TestCase):

    def test_registry_has_seven_tools(self):
        self.assertEqual(len(TOOLS), 7)
        names = {t["function"]["name"] for t in TOOLS}
        self.assertEqual(names, {
            "web_search", "trending", "web_fetch", "calculator",
            "get_datetime", "wikipedia", "translate",
        })

    def test_calculator(self):
        r = json.loads(calculator("(123*456)/7"))
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(r["result"], 123 * 456 / 7, places=6)

    def test_calculator_math(self):
        r = json.loads(calculator("sqrt(16)+2^3"))
        self.assertTrue(r["ok"])
        self.assertEqual(r["result"], 12.0)

    def test_calculator_error(self):
        r = json.loads(calculator("1/0"))
        self.assertFalse(r["ok"])

    def test_datetime(self):
        r = json.loads(get_datetime("beijing"))
        self.assertTrue(r["ok"])
        self.assertIn("date", r)
        self.assertIn("weekday", r)
        self.assertEqual(r["timezone"], "beijing")

    def test_web_fetch(self):
        r = json.loads(web_fetch("https://www.python.org/"))
        if not r["ok"]:
            r = json.loads(web_fetch("https://www.python.org/"))
        self.assertTrue(r["ok"])
        self.assertTrue(len(r["content"]) > 100)

    def test_web_search(self):
        r = json.loads(web_search("Python programming"))
        if not r["ok"]:
            r = json.loads(web_search("Python programming"))
        self.assertTrue(r["ok"])
        self.assertGreater(len(r["results"]), 0)

    def test_wikipedia(self):
        r = json.loads(wikipedia("Python", language="zh"))
        self.assertTrue(r["ok"])
        self.assertIn("summary", r)
        self.assertGreater(len(r["summary"]), 20)

    def test_translate(self):
        r = json.loads(translate("hello", target_lang="zh-CN"))
        self.assertTrue(r["ok"])
        self.assertIn("translated", r)

    def test_dispatch_unknown(self):
        r = json.loads(execute_tool("no_such_tool", {}))
        self.assertFalse(r["ok"])


if __name__ == "__main__":
    unittest.main()
