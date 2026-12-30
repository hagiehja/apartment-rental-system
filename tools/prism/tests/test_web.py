import http.client
import io
import json
from email.message import Message
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from prism.service import Service, demo
from prism.store import Store
from prism.web import Handler, server


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = Service(Store(Path(cls.tmp.name) / "test.db"))
        cls.server = server(cls.app, port=0)
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.worker.join()
        cls.tmp.cleanup()

    def request(self, path, data=None, code=200, headers=None, raw=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        try:
            body = raw if raw is not None else json.dumps(data).encode("utf-8") if data is not None else None
            connection.request("POST" if body is not None else "GET", path, body,
                               {"Content-Type": "application/json", **(headers or {})})
            r = connection.getresponse()
            content = r.read().decode("utf-8")
            self.assertEqual(r.status, code, content[:250])
            self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
            if "application/json" in r.getheader("Content-Type"):
                return json.loads(content)
            return content
        finally:
            connection.close()

    def test_assets_scope_and_health(self):
        self.assertIn("Prism", self.request("/"))
        self.assertIn("import", self.request("/static/app.js"))
        self.assertIn("<svg", self.request("/static/prism.svg"))
        for path in ("/static/../store.py", "/static/%2e%2e/service.py", "/.git/config", "/api/no"):
            self.request(path, code=404)
        self.assertIn("prism_runs", self.request("/metrics"))
        self.assertEqual(self.request("/healthz")["status"], "ok")

    def test_csrf_host_and_input_checks(self):
        self.request("/api/runs", demo(), 403, {"Origin": "https://untrusted.example"})
        self.request("/api/state", code=403, headers={"Host": "malicious.test:8100"})
        self.request("/api/runs", demo(), 415, {"Content-Type": "text/plain"})
        self.request("/api/runs", raw=b"[", code=400)
        self.request("/api/runs", raw=b"[]", code=400)
        self.request("/api/runs", {"diff": "\0"}, 400)
        self.request("/api/runs", {"diff": None}, 400)
        self.request("/api/runs", {"diff": "x" * (1024 * 1024 + 1)}, 400)
        self.request("/api/runs?limit=-1", code=400)
        self.request("/api/runs?offset=100000000000000000000000", code=400)
        self.request("/api/evolve", {"train": "yes"}, 400)
        self.request("/api/rollback", {"tenant": "evil"}, 400)

    def test_early_rejection_drains_small_known_body_without_parsing_or_dispatch(self):
        for size, expected in [(1000, 1000), (40000, 40000), (8000000, 0)]:
            handler = object.__new__(Handler)
            handler.command, handler.path = "POST", "/api/runs"
            handler.headers = Message()
            handler.headers["Host"] = "127.0.0.1"
            handler.headers["Origin"] = "https://untrusted.example"
            handler.headers["Content-Length"] = str(size)
            handler.rfile = io.BytesIO(b"!" * min(size, 40000))
            handler.connection = Mock()
            handler._send, handler._post = Mock(), Mock()
            handler._dispatch()
            self.assertEqual(handler._send.call_args.args[0], 403)
            handler._post.assert_not_called()
            self.assertEqual(handler.rfile.tell(), expected)

    def test_rerun_cannot_replace_original_diff_and_requires_a_finished_review(self):
        run = self.request("/api/runs", dict(demo(), max_steps=1), 201)
        old = "/api/runs/" + run["id"]
        path = old + "/rerun"
        self.request(path, code=404)
        self.request(path, {}, 409)
        saved = self.request(old + "/resume", {})
        self.request(path, {"diff": "change"}, 400)
        self.request("/api/runs", dict(demo(), rerun_of=run["id"]), 400)
        rerun = self.request(path, {}, 201)
        self.assertNotEqual(rerun["id"], run["id"])
        self.assertEqual(rerun["status"], "completed")
        self.assertEqual(rerun["rerun_of"], run["id"])
        self.assertEqual(rerun["diff"], saved["diff"])
        self.assertEqual(self.request(old), dict(saved, latest_rerun_id=rerun["id"]))
        self.assertEqual(self.request("/api/runs/" + rerun["id"] + "/report"), rerun)

    def test_review_report_download_feedback_and_resume(self):
        task = self.request("/api/runs", dict(demo(), max_steps=2), 201)
        path = "/api/runs/" + task["id"]
        self.assertEqual(task["status"], "paused")
        self.request(path + "/patch", code=404)
        resumed = self.request(path + "/resume", {})
        self.assertEqual(resumed["status"], "completed")
        self.request(path + "/resume", {}, 409)
        self.assertEqual(self.request(path + "/report"), resumed)
        self.assertIn("--- a/", self.request(path + "/patch"))
        feedback = {"run_id": task["id"], "kind": "fp", "finding_id": resumed["findings"][0]["id"]}
        self.assertTrue(self.request("/api/feedback", feedback)["created"])
        self.assertEqual(len(self.request(path)["feedback"]), 1)
        self.assertEqual(self.request("/api/runs?offset=0&limit=1")["runs"][0]["id"], task["id"])

    def test_evolution_api(self):
        self.assertEqual(self.request("/api/state")["version"], "v1")
        self.assertIsNone(self.request("/api/evaluate", {})["report"]["candidate"])
        self.assertTrue(self.request("/api/evolve", {"train": True})["report"]["passed"])
        self.assertEqual(self.request("/api/evolution")["version"], "v2")
        self.assertEqual(self.request("/api/rollback", {})["version"], "v1")
