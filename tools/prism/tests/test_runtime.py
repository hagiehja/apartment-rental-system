import copy
import json
import threading
import time
import unittest
from unittest.mock import patch

from prism import analysis
from prism.runtime import Runtime, make_spec


DIFF = """--- /dev/null
+++ b/gateway.py
@@ -0,0 +1,6 @@
+import requests
+try:
+    payload = requests.get(url, verify=False)
+    save(payload)
+except Exception:
+    pass
"""


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.spec = make_spec(DIFF)
        self.runner = Runtime()

    def test_two_roles_overlap_in_time_and_critic_is_blind(self):
        barrier = threading.Barrier(2)
        original, check = analysis.scan, analysis.critique
        inspected = []

        def scan(*args):
            barrier.wait(timeout=2)
            return original(*args)

        def blind(parsed, candidate, skills):
            inspected.append(candidate.copy())
            return check(parsed, candidate, skills)

        with patch.object(analysis, "scan", scan), patch.object(analysis, "critique", blind):
            result = self.runner.run(self.spec)
        self.assertEqual(result.status, "completed", result.state.get("error"))
        self.assertEqual(result.state["verdict"], "block")
        self.assertEqual(result.state["counts"], {"high": 1, "medium": 2, "low": 0})
        self.assertTrue(all("role" not in c and "id" not in c for c in inspected))
        self.assertGreaterEqual(len(inspected), 4)
        self.assertEqual(result.state["rounds"], 1)
        self.assertTrue(all(all(f["gates"].values()) for f in result.state["findings"]))
        self.assertTrue(result.state["repair"]["verified"])
        self.assertEqual(len(result.state["repair"]["fixed"]), 2)
        self.assertTrue(any(e["agent"] == "reflection" for e in result.events))

    def test_fail_closed_after_two_rounds(self):
        denial = dict(passed=False, reason="错误依据", gates={"evidence": False})
        with patch.object(analysis, "critique", return_value=denial):
            result = self.runner.run(self.spec)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.state["rounds"], 2)
        self.assertEqual(len(result.state["rejected"]), 3)
        self.assertEqual(result.state["findings"], [])
        self.assertEqual(result.state["verdict"], "review")
        self.assertFalse(result.state["repair"]["patch"])

    def test_step_budget_preserves_completed_tools_across_resume(self):
        snapshots = []
        result = self.runner.run(dict(self.spec, max_steps=2),
                                 checkpoint=lambda state, events, status: snapshots.append(copy.deepcopy(state)))
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.state["steps"], 2)
        self.assertEqual(result.state["verdict"], "pending")
        self.assertIn("步数", result.state["error"])
        self.assertTrue(snapshots[-1]["jobs"]["security"]["raw"])
        # A resumed attempt is reconstructed from JSON, not in-process references.
        resumed = self.runner.run(self.spec, json.loads(json.dumps(snapshots[-1])))
        self.assertEqual(resumed.status, "completed")
        self.assertFalse(any(e["agent"] == "planner" for e in resumed.events))
        self.assertFalse(any(e["agent"] == "security" and e["action"] == "scan" for e in resumed.events))

    def test_wall_timeout_returns_without_waiting_for_stuck_tool(self):
        release = threading.Event()
        start = time.monotonic()
        try:
            with patch.object(analysis, "scan", side_effect=lambda *args: release.wait(3)):
                result = self.runner.run(dict(self.spec, timeout=0.15))
            self.assertEqual(result.status, "paused")
            self.assertIn("时间", result.state["error"])
            self.assertLess(time.monotonic() - start, 1.5)
        finally:
            release.set()

    def test_retry_exponential_backoff_then_dead_letter_and_resume(self):
        delays = []
        runtime = Runtime(sleep=delays.append)
        actual = analysis.scan

        def fail_one(parsed, role, skills):
            if role == "security":
                raise OSError("sensitive-private-key")
            return actual(parsed, role, skills)

        with patch.object(analysis, "scan", side_effect=fail_one):
            result = runtime.run(self.spec)
        self.assertEqual(result.status, "dead")
        self.assertEqual(delays, [0.05, 0.1])
        self.assertEqual(result.state["failure"]["agent"], "security")
        self.assertNotIn("sensitive-private-key", json.dumps(result.events))
        self.assertEqual(sum(e["action"] == "retry" for e in result.events), 2)
        next_run = runtime.run(self.spec, result.state)
        self.assertEqual(next_run.status, "completed")
        self.assertEqual(next_run.state["verdict"], "block")
        self.assertNotIn("failure", next_run.state)

    def test_unsupported_input_is_never_a_clean_result(self):
        r = self.runner.run(make_spec("--- /dev/null\n+++ b/a.java\n@@ -0,0 +1 @@\n+class A {}\n"))
        self.assertEqual(r.status, "completed")
        self.assertEqual(r.state["roles"], [])
        self.assertTrue(r.state["warnings"])
        self.assertEqual(r.state["verdict"], "review")

    def test_clean_and_oversized_candidate_list(self):
        clean = self.runner.run(make_spec("--- /dev/null\n+++ b/x.py\n@@ -0,0 +1 @@\n+a = 2\n"))
        self.assertEqual(clean.state["verdict"], "pass")
        many = "--- /dev/null\n+++ b/net.py\n@@ -0,0 +1,63 @@\n" + "+requests.get(url)\n" * 63
        r = self.runner.run(make_spec(many))
        self.assertEqual(r.status, "completed")
        self.assertEqual(len(r.state["findings"]), 60)
        self.assertTrue(r.state["warnings"])
        self.assertEqual(r.state["verdict"], "review")

    def test_optional_model_cannot_drop_candidates(self):
        class Guide:
            def choose(self, role, rules, context, timeout):
                return {"action": "inspect", "rule": rules[-1], "test": "补充超时边界用例"}
        result = Runtime(advisor=Guide()).run(self.spec)
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(result.state["findings"]), 3)
        self.assertEqual(sum(e["action"] == "prioritize" for e in result.events), 2)
        self.assertTrue(any("model_test" in f for f in result.state["findings"]))

    def test_model_failure_keeps_deterministic_results_with_warning(self):
        class Broken:
            def choose(self, *args):
                raise ValueError("bad model")
        r = Runtime(advisor=Broken()).run(self.spec)
        self.assertEqual(r.status, "completed")
        self.assertEqual(len(r.state["findings"]), 3)
        self.assertTrue(any("模型" in w for w in r.state["warnings"]))
