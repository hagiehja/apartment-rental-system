"""使用提交后的 Python 片段验证审查、证据和策略开关。"""

import ast
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from unittest.mock import patch

from prism import analysis


def changes(source, path="app.py"):
    lines = source.splitlines()
    text = "--- /dev/null\n+++ b/{}\n@@ -0,0 +1,{} @@\n".format(path, len(lines))
    return analysis.parse_diff(text + "".join("+" + line + "\n" for line in lines))


def candidates(parsed, skills=None):
    return [hit for role in analysis.roles(parsed) for hit in analysis.scan(parsed, role, skills or {})]


def blind(item):
    return {k: v for k, v in item.items() if k not in ("role", "id")}


class ScanTests(unittest.TestCase):
    def test_roles_and_evidence(self):
        parsed = changes(
            "import requests as r\n"
            "import time as clock\n"
            "async def sync(raw, items=[]):\n"
            "    try:\n"
            "        clock.sleep(1)\n"
            "        r.post(url, json=eval(raw), verify=False)\n"
            "    except Exception:\n"
            "        pass\n"
        )
        self.assertEqual(analysis.roles(parsed), ["security", "reliability"])
        hits = candidates(parsed)
        self.assertEqual(sorted((h["rule"], h["line"]) for h in hits), [
            ("REL001", 6), ("REL002", 3), ("REL003", 7), ("REL004", 5),
            ("SEC001", 6), ("SEC002", 6)])
        self.assertEqual(len(set(h["id"] for h in hits)), 6)
        for hit in hits:
            finding = analysis.enrich(parsed, hit, {})
            self.assertEqual(finding["evidence"]["kind"], "ast")
            self.assertIn(finding["severity"], ("high", "medium"))
            self.assertEqual(finding["severity"] == "high", hit["role"] == "security")
            self.assertEqual(finding["title"], analysis.RULES[hit["rule"]])
            self.assertEqual(json.loads(json.dumps(finding)), finding)
        self.assertEqual(candidates(json.loads(json.dumps(parsed))), hits)

    def test_only_visible_changed_python_code(self):
        parsed = analysis.parse_diff(
            "--- a/app.py\n+++ b/app.py\n@@ -30,4 +30,5 @@\n"
            "     requests.get(url)\n-    eval(raw)\n+    # eval(raw)\n"
            "+    message = 'requests.get(url, verify=False)'\n"
            "     if cache:\n-        pass\n+        return cache\n"
        )
        self.assertEqual(candidates(parsed), [])
        self.assertEqual(analysis.roles(changes("eval(raw)", "readme.txt")), [])
        self.assertEqual(analysis.roles(changes("x = 1")), ["reliability"])
        self.assertEqual(analysis.roles(analysis.parse_diff(
            "--- a/app.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-eval(raw)\n")), [])

    def test_per_call_column_and_line_in_multiline_change(self):
        parsed = analysis.parse_diff(
            "--- a/api.py\n+++ b/api.py\n@@ -41,3 +41,4 @@\n"
            " result = requests.get(\n     endpoint,\n+    verify=False,\n )\n"
            "@@ -60 +61 @@\n-pass\n+eval(x); eval(y)\n"
        )
        hits = candidates(parsed)
        self.assertIn(("SEC002", 43), [(h["rule"], h["line"]) for h in hits])
        dynamic = [h for h in hits if h["rule"] == "SEC001"]
        self.assertEqual([h["line"] for h in dynamic], [61, 61])
        self.assertEqual(len({h["column"] for h in dynamic}), 2)
        self.assertEqual(len({h["id"] for h in dynamic}), 2)

    def test_rebound_names_nested_scopes_and_kwargs(self):
        parsed = changes(
            "import time\n"
            "async def wait(requests, eval):\n"
            "    eval(arg)\n"
            "    requests.get(url, verify=False)\n"
            "    def inner():\n"
            "        time.sleep(1)\n"
            "    return inner\n"
            "requests.get(url, **opts)\n"
            "requests.get(url, timeout=(1, 5))\n"
            "not_requests.get(url, verify=False)\n"
            "client.eval(raw)\n"
            "try:\n    run()\nexcept KeyError:\n    pass\n"
        )
        self.assertEqual(candidates(parsed), [])

    def test_definition_time_expressions_and_scope_do_not_leak(self):
        parsed = changes(
            "import time\n"
            "async def task(delay=time.sleep(1)):\n"
            "    deferred = lambda: time.sleep(2)\n"
            "    def callback(warmup=time.sleep(3)):\n"
            "        return True\n"
            "class Fixture:\n"
            "    requests = dummy\n"
            "requests = requests.get(url, verify=False, timeout=5)\n"
            "requests.get(url, verify=False)\n"
            "parse = lambda eval: eval(raw)\n"
        )
        self.assertEqual(sorted((h["rule"], h["line"]) for h in candidates(parsed)),
                         [("REL004", 4), ("SEC002", 8)])

    def test_policy_expansions_and_qualified_aliases(self):
        parsed = changes(
            "from httpx import get as fetch\n"
            "from time import sleep as pause\n"
            "async def task(*, history=list()):\n"
            "    pause(1)\n"
            "    return fetch(endpoint, verify=False)\n"
        )
        self.assertEqual(candidates(parsed), [])
        for switch, rule in (("httpx_tls", "SEC002"), ("bare_sleep", "REL004"), ("factory_defaults", "REL002")):
            with self.subTest(switch=switch):
                self.assertEqual(analysis.SKILLS[switch]["action"], "enable")
                self.assertEqual(analysis.SKILLS[switch]["rule"], rule)
                self.assertEqual([h["rule"] for h in candidates(parsed, {"enable": [switch]})], [rule])
                self.assertEqual(candidates(parsed, {"suppress": [switch]}), [])

    def test_policy_suppressions_do_not_cover_dynamic_values(self):
        parsed = changes(
            "from requests import get as download\n"
            "download('http://localhost:8080/ping')\n"
            "download(url='https://127.0.0.1')\n"
            "download('http://localhost.example.test')\n"
            "download('http://localhost@other.test/path')\n"
            "download(url)\n"
            "eval('[1, 2]')\n"
            "eval('lookup()')\n"
            "eval('2 + 2')\n"
            "eval(raw)\n"
            "eval('42', context)\n"
            "exec('42')\n"
        )
        self.assertEqual(len(candidates(parsed)), 11)
        skills = {"suppress": ["loopback_timeout", "literal_eval"]}
        self.assertEqual(sorted(h["line"] for h in candidates(parsed, skills)), [4, 5, 6, 8, 9, 10, 11, 12])
        self.assertEqual(len(candidates(parsed, {"suppress": ["SEC001", "REL001"]})), 11)

    def test_narrow_exception_and_valid_calls_in_partial_context(self):
        partial = analysis.parse_diff("--- a/app.py\n+++ b/app.py\n@@ -25 +25 @@\n-        old()\n+        eval(raw)\n")
        self.assertEqual(candidates(partial)[0]["line"], 25)
        broken = changes("def bad(:\n    eval(raw)")
        self.assertTrue(broken["warnings"])
        self.assertEqual(candidates(broken), [])

    def test_overly_complex_input_is_reported_not_executed(self):
        parsed = changes("res = (" + "x + " * 5000 + "y)")
        self.assertTrue(parsed["warnings"])
        self.assertEqual(candidates(parsed), [])
        with patch("prism.checks.ast.parse", wraps=ast.parse) as parse:
            deep = changes("value = (\n" + "    x +\n" * 1200 + "    y)")
            self.assertTrue(deep["warnings"])
            self.assertEqual(parse.call_count, 0)

    def test_risk_budget_prioritizes_relevant_added_lines(self):
        parsed = changes("# 看这里\n" * 120 + "url = setting\nrequests.get(url, verify=False)")
        result = analysis.risk_context(parsed, 60)
        self.assertIn("verify=False", result)
        self.assertIn("app.py:122", result)
        for budget in (0, 1, 12, 60, 100):
            self.assertLessEqual(len(analysis.risk_context(parsed, budget)), budget)
        long = changes("requests.get('https://example.test/" + "x" * 100 + "', verify=False)",
                       "orders/" * 12 + "api.py")
        compact = analysis.risk_context(long, 54)
        self.assertLessEqual(len(compact), 54)
        self.assertIn("api.py:1", compact)
        self.assertIn("verify=False", compact)


class ReviewTests(unittest.TestCase):
    def test_request_scoped_index_is_thread_safe_and_blind_review_is_independent(self):
        parsed = changes("eval(data)\n" * 12)
        serialized = json.dumps(parsed)
        with patch("prism.checks.ast.parse", wraps=ast.parse) as parse:
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda role: analysis.scan(parsed, role, {}), analysis.roles(parsed)))
            for candidate in results[0]:
                item = analysis.enrich(parsed, candidate, {})
                self.assertTrue(analysis.critique(parsed, blind(item), {})["passed"])
            self.assertEqual(parse.call_count, 2)
            self.assertEqual(serialized, json.dumps(parsed))
        self.assertEqual(deepcopy(parsed), parsed)
        item["evidence"]["detail"] = "fake"
        self.assertFalse(analysis.critique(parsed, blind(item), {})["passed"])
        intact = analysis.enrich(parsed, results[0][0], {})
        parsed["files"][0]["hunks"][0]["lines"][0] = "safe(data)"
        self.assertFalse(analysis.critique(parsed, blind(intact), {})["passed"])
        self.assertEqual(len(candidates(parsed)), 11)

    def test_recheck_uses_actual_ast_without_agent_or_id(self):
        parsed = changes("eval(untrusted)")
        finding = blind(analysis.enrich(parsed, candidates(parsed)[0], {}))
        review = analysis.critique(parsed, finding, {})
        self.assertTrue(review["passed"])
        self.assertEqual(review["gates"], dict(format=True, evidence=True, confidence=True, release=True))
        for field, value, gate in [
                ("evidence", {"kind": "line", "detail": "true"}, "evidence"),
                ("evidence", {"kind": "ast", "detail": "fake"}, "evidence"),
                ("line", 99, "evidence"), ("snippet", "eval(other)", "evidence"),
                ("severity", "low", "format"), ("confidence", 0.25, "confidence"),
                ("confidence", float("nan"), "confidence"), ("confidence", True, "confidence"),
                ("test", "", "release"), ("fix", "", "release"), ("rule", "XYZ", "format")]:
            with self.subTest(field=field):
                result = analysis.critique(parsed, dict(finding, **{field: value}), {})
                self.assertFalse(result["passed"])
                self.assertFalse(result["gates"][gate])
                self.assertTrue(result["reason"])
        self.assertFalse(analysis.critique(changes("# eval(untrusted)"), finding, {})["passed"])
        self.assertFalse(analysis.critique(parsed, {}, {})["passed"])

    def test_refinement_identifies_multiple_failure_points(self):
        parsed = changes("try:\n    load()\n    send()\nexcept Exception:\n    pass")
        finding = analysis.enrich(parsed, candidates(parsed)[0], {})
        self.assertTrue(finding["test"])
        self.assertNotIn("send", finding["test"])
        review = analysis.critique(parsed, blind(finding), {})
        self.assertFalse(review["passed"])
        self.assertFalse(review["gates"]["release"])
        revised = analysis.refine(parsed, finding, review["reason"], {})
        self.assertIn("load", revised["test"])
        self.assertIn("send", revised["test"])
        self.assertTrue(analysis.critique(parsed, blind(revised), {})["passed"])


if __name__ == "__main__":
    unittest.main()
