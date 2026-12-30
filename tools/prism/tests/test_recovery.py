import http.client
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from prism import analysis
from prism.memory import Memory
from prism.policy import LocalAdvisor
from prism.runtime import make_spec
from prism.service import Service, demo
from prism.store import Conflict, Store


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 0
        self.store = Store(Path(self.tmp.name) / "local.sqlite", clock=lambda: self.now)
        self.app = Service(self.store)
        self.app.runtime.clock = lambda: self.now

    def test_late_verification_must_be_repeated_before_publication(self):
        repair = analysis.repair

        def late(*args):
            self.now += 1.5
            return repair(*args)

        with patch.object(analysis, "repair", side_effect=late):
            run = self.app.submit(dict(demo(), timeout=1))
        self.assertEqual(run["status"], "paused")
        self.assertEqual(run["verdict"], "pending")
        self.assertFalse(run["repair"]["patch"])
        recovered = self.app.resume(run["id"])
        self.assertEqual(recovered["status"], "completed")
        self.assertEqual(recovered["verdict"], "block")
        self.assertTrue(recovered["repair"]["verified"])
        self.assertTrue(self.app.reproduce(run["id"])["matches"])

    def test_worker_takeover_never_grants_more_steps_or_time(self):
        run_id = self.store.create("local", make_spec(demo()["diff"], max_steps=2, timeout=1))
        original_save = self.store.save
        def interrupted(*args):
            original_save(*args)
            if args[3].get("phase") == "review":
                raise InterruptedError("进程退出")
        with patch.object(self.store, "save", side_effect=interrupted):
            with self.assertRaises(InterruptedError):
                self.app.process(run_id)
        self.now += 151
        self.assertEqual(self.app.state()["runs"][0]["status"], "paused")
        self.assertEqual(self.store.statistics("local")["paused"]["count"], 1)
        self.assertEqual(self.app.process(run_id).status, "paused")
        self.assertEqual(self.app.get(run_id)["steps"], 2)
        renewed = self.app.resume(run_id)
        self.assertEqual(renewed["status"], "completed")
        self.assertLessEqual(renewed["steps"], renewed["max_steps"])
        self.assertEqual(renewed["timeout"], 30)

    def test_queued_run_cannot_be_resumed_by_user(self):
        run_id = self.store.create("local", make_spec(demo()["diff"]))
        with self.assertRaises(Conflict):
            self.app.resume(run_id)

    def test_broken_http_protocol_falls_back_without_losing_evidence(self):
        self.app.runtime.advisor = LocalAdvisor("http://127.0.0.1:12500/v1/chat/completions", "local")
        with patch.object(http.client.HTTPConnection, "request"), \
                patch.object(http.client.HTTPConnection, "getresponse", side_effect=http.client.BadStatusLine("x")):
            task = self.app.submit(demo())
        self.assertEqual(task["status"], "completed")
        self.assertTrue(task["warnings"])
        self.assertEqual(task["verdict"], "block")

    def test_feedback_and_semantic_memory_commit_atomically(self):
        task = self.app.submit(demo())
        item = dict(run_id=task["id"], kind="fn", rule="REL002")
        with patch.object(Memory, "_put", side_effect=RuntimeError("故障")):
            with self.assertRaises(RuntimeError):
                self.app.feedback(item)
        self.assertFalse(self.app.get(task["id"])["feedback"])
        self.assertTrue(self.app.feedback(item)["created"])

    def test_deduplicated_policy_rolls_back_to_last_activation(self):
        catalog = self.store.catalog
        v1 = catalog.active("local")
        full = {"enable": ["bare_sleep", "httpx_tls"], "suppress": []}
        v2 = catalog.promote("local", v1, full)
        v1b = catalog.rollback("local")
        v3 = catalog.promote("local", v1b, {"enable": ["httpx_tls"], "suppress": []})
        repeated = catalog.promote("local", v3, full)
        self.assertEqual(repeated["version"], v2["version"])
        self.assertEqual(catalog.rollback("local")["version"], v3["version"])
        self.assertEqual(catalog.rollback("local")["version"], "v1")
        self.assertEqual(len(catalog.versions("local")), 3)
        with self.assertRaises(ValueError):
            catalog.promote("local", catalog.active("local"), {"enable": ["random_tool"]})

    def test_no_leakage_of_holdout_labels_in_reports(self):
        result = self.app.evolve(train=True)
        self.assertTrue(result["report"]["passed"])
        for report in (result["report"], self.store.catalog.latest_report("local")):
            self.assertNotIn("case_id", json.dumps(report))
            self.assertNotIn("errors", report["baseline"]["holdout"])
            self.assertTrue(report["failure_clusters"])
