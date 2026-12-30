import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from prism.store import Conflict, Store


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.getenv("PRISM_TEST_DSN") or Path(self.tmp.name) / "history.db"
        self.now = 1000.0
        self.store = Store(self.path, clock=lambda: self.now)
        self.tenant = uuid4().hex[:12]
        self.spec = dict(repo="org/project", title="演示", diff="line 1",
                         version="v1", skills={}, max_steps=40, timeout=10, token_budget=4096)
        self.id = self.store.create(self.tenant, self.spec)

    def test_checkpoint_and_trace_survive_restart(self):
        token = self.store.claim(self.tenant, self.id)
        state = {"phase": "inspect", "steps": 1, "duration_ms": 2}
        self.store.save(self.tenant, self.id, token, state, [
            dict(agent="planner", action="plan", message="规划", data={"roles": ["security"]})
        ])
        restored = Store(self.path, clock=lambda: self.now).load(self.tenant, self.id)
        self.assertEqual(restored["state"], state)
        self.assertEqual(restored["spec"], self.spec)
        self.assertEqual(restored["trace"][0]["seq"], 1)
        self.assertEqual(restored["trace"][0]["data"]["roles"], ["security"])
        with self.assertRaises(KeyError):
            self.store.load("stranger", self.id)
        self.assertEqual(self.store.history("stranger")[1], 0)
        with self.assertRaises(KeyError):
            self.store.claim("stranger", self.id)

    def test_exclusive_lease_with_expiration_and_fencing(self):
        barrier = threading.Barrier(2)

        def race():
            barrier.wait(timeout=5)
            try:
                return self.store.claim(self.tenant, self.id, lease=5)
            except Conflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(lambda _: race(), range(2)))
        self.assertEqual(len(list(filter(bool, attempts))), 1)
        self.assertEqual(self.store.recoverable(self.tenant), [])
        self.now += 6
        self.assertEqual(self.store.recoverable(self.tenant), [self.id])
        token = self.store.claim(self.tenant, self.id)
        with self.assertRaises(Conflict):
            self.store.save(self.tenant, self.id, next(filter(bool, attempts)), {}, [])
        self.store.save(self.tenant, self.id, token, {}, [], status="completed")
        with self.assertRaises(Conflict):
            self.store.claim(self.tenant, self.id, resume=True)

    def test_failure_dead_letter_redrive_archive(self):
        token = self.store.claim(self.tenant, self.id)
        state = dict(phase="review", steps=3, error="超时", duration_ms=2000)
        self.store.save(self.tenant, self.id, token, state, [], status="dead")
        self.assertEqual(self.store.dead_letters(self.tenant)[0]["phase"], "review")
        self.assertEqual(self.store.dead_letters("other"), [])
        with self.assertRaises(Conflict):
            self.store.claim(self.tenant, self.id)
        token = self.store.claim(self.tenant, self.id, resume=True)
        self.assertEqual(self.store.load(self.tenant, self.id)["state"]["steps"], 3)
        self.store.save(self.tenant, self.id, token, dict(verdict="pass"), [], status="completed")
        self.assertFalse(self.store.dead_letters(self.tenant))
        rows, count = self.store.history(self.tenant)
        self.assertEqual(count, 1)
        self.assertEqual(rows[0]["verdict"], "pass")
        self.assertNotIn("diff", rows[0])
        self.store.archive(self.tenant, self.id)
        self.assertEqual(self.store.history(self.tenant)[1], 0)
        self.assertEqual(self.store.load(self.tenant, self.id)["status"], "completed")

    def test_invalid_event_rolls_back_snapshot_and_all_events(self):
        token = self.store.claim(self.tenant, self.id)
        events = [dict(agent="review", action="read", message="检查"),
                  dict(agent="review", action="end", data=object(), message="结束")]
        with self.assertRaises(TypeError):
            self.store.save(self.tenant, self.id, token, {"steps": 3}, events)
        restored = self.store.load(self.tenant, self.id)
        self.assertEqual(restored["state"], {})
        self.assertEqual(restored["trace"], [])

    def test_working_episodic_semantic_memory_isolation_and_ttl(self):
        mem = self.store.memory
        def remember(layer, content, run_id=None, repo="org/project"):
            mem.put(self.tenant, repo, run_id or self.id, layer, content, ttl=10)
        remember("working", "TLS 证据")
        remember("working", "新的进度")
        remember("working", "其他任务", "else")
        remember("episodic", "TLS、网络请求和超时", "older")
        remember("semantic", "请求的证书校验", "old")
        remember("semantic", "TLS 隔离", "evil", "other")
        found = mem.recall(self.tenant, "org/project", self.id, "TLS")
        self.assertEqual(len(found), 3)
        self.assertEqual(found[0]["content"], "新的进度")
        self.assertFalse(mem.recall("other", "org/project", self.id, "TLS"))
        self.assertEqual(mem.recall(self.tenant, "org/project", self.id, "证书", limit=2)[1]["layer"], "semantic")
        self.now += 11
        self.assertEqual(mem.recall(self.tenant, "org/project", self.id, "TLS"), [])
        self.assertGreaterEqual(mem.gc(self.tenant), 5)

    def test_feedback_idempotent_and_version_compare_and_swap(self):
        catalog = self.store.catalog
        record = dict(run_id=self.id, rule="R1", kind="fn", finding_id="", note="中文")
        self.assertTrue(catalog.feedback(self.tenant, record))
        self.assertFalse(catalog.feedback(self.tenant, dict(record, note="重复")))
        with self.assertRaises(KeyError):
            catalog.feedback("other", record)
        self.assertEqual(catalog.feedback_for(self.tenant, self.id)[0]["note"], "中文")
        self.assertEqual(catalog.clusters(self.tenant), [{"kind": "fn", "rule": "R1", "count": 1}])
        base = catalog.active(self.tenant)
        self.assertEqual(base["version"], "v1")
        self.assertIsNone(base["parent"])
        candidate = {"enable": ["httpx_tls"], "suppress": []}
        v2 = catalog.promote(self.tenant, base, candidate)
        self.assertEqual(v2["version"], "v2")
        self.assertEqual(v2["parent"], "v1")
        with self.assertRaises(Conflict):
            catalog.promote(self.tenant, base, candidate)
        reverted = catalog.rollback(self.tenant)
        self.assertEqual(reverted["version"], "v1")
        with self.assertRaises(Conflict):
            catalog.promote(self.tenant, base, candidate)
        self.assertEqual(catalog.promote(self.tenant, reverted, candidate)["version"], "v2")
        self.assertEqual(len(catalog.versions(self.tenant)), 2)
        self.assertEqual(catalog.active("other")["version"], "v1")

    def test_protected_snapshot_and_summaries(self):
        self.assertEqual(self.store.recoverable(self.tenant), [self.id])
        token = self.store.claim(self.tenant, self.id)
        with self.assertRaises(Conflict):
            self.store.archive(self.tenant, self.id)
        self.store.save(self.tenant, self.id, token,
                        {"counts": {"high": 1}, "duration_ms": 10, "verdict": "block"},
                        [], status="completed")
        self.assertEqual(self.store.history(self.tenant)[0][0]["counts"]["high"], 1)
        report = {"version": "v1", "baseline": {"validation": {"f1": 0.5}}}
        self.store.catalog.record_report(self.tenant, report)
        self.assertEqual(self.store.catalog.latest_report(self.tenant)["baseline"], report["baseline"])
        self.assertIsNone(self.store.catalog.latest_report("stranger"))
