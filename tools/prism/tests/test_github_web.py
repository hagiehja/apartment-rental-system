"""Offline GitHub lifecycle through the loopback HTTP API and SQLite."""
import http.client
import json
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path

from prism.database import Conflict
from prism.github import ImportedDiff
from prism.service import Service, demo
from prism.store import Store
from prism.web import server


CLIPPED = "--- a/jobs.py\n+++ b/jobs.py\n@@ -5,2 +5,2 @@\n-    items=None,\n+    items=[],\n ):\n"
CONTEXT = ("def preexisting(values=[]):\n    return values\n# OUTSIDE_THE_DIFF\n"
           "def save(\n    items=[],\n):\n    return items\n")


class OfflineGitHub:
    def __init__(self):
        self.head = "a" * 40
        self.commit = "b" * 40
        self.snapshots = []
        self.diffs = []

    def branches(self, repo):
        return {"main": self.commit, "work/topic": "c" * 40}

    def snapshot(self, repo, branch=None):
        self.snapshots.append(repo)
        pull = dict(id="17", sha=self.head, base_sha=self.commit, title="调整订单处理",
                    author="alice", date="2026-01-03T12:00:00Z")
        if branch and branch not in self.branches(repo):
            raise Conflict("目标分支不存在")
        head = self.branches(repo)[branch or "main"]
        commit = dict(id=head, sha=head, title="增加页面脚本",
                      author="bob", date="2026-01-02T12:00:00Z")
        return dict(repo=repo, repo_id="123", branch="main", commit_branch=branch or "main", language="Python",
                    pulls=[pull], commits=[commit])

    def files(self, repo, kind, item):
        return [dict(path="page.js", bytes=110, hunks=1, binary=False),
                dict(path="more.txt", bytes=118, hunks=1, binary=False)]

    def diff(self, repo, kind, item, files=None):
        self.diffs.append((repo, kind, item["id"], item["sha"]))
        if kind == "commit":
            return ImportedDiff("--- /dev/null\n+++ b/page.js\n@@ -0,0 +1 @@\n+const title = 'Prism';\n",
                                total_files=2 if files else 1)
        return ImportedDiff(demo()["diff"])


class GitHubWebTests(unittest.TestCase):
    def test_context_rejects_invalid_top_level_indent_and_accepts_utf8_bom(self):
        self.github.diff = lambda *args: ImportedDiff(
            "--- a/jobs.py\n+++ b/jobs.py\n@@ -2,2 +2,2 @@\n-        items=None,\n+        items=(),\n     ):\n")
        with self.workbench():
            task = self.review(self.bind(), "commit", self.github.commit)
            endpoint = "/api/runs/" + task["id"] + "/context"
            self.github.python_file = lambda *args: "    def save(\n        items=(),\n    ):\n        return items\n"
            error = self.request(endpoint, {"files": ["jobs.py"]}, 400)
            self.assertIn("jobs.py", error["error"])
            self.github.python_file = lambda *args: "\ufeffdef save(\n        items=(),\n    ):\n        return items\n"
            result = self.request(endpoint, {"files": ["jobs.py"]}, 201)
            self.assertEqual(result["coverage"][0]["python_hunks"]["context"], 1)

    def test_pinned_context_preserves_diff_only_reports_additions_and_survives_offline(self):
        calls = []
        self.github.diff = lambda *args: ImportedDiff(CLIPPED)
        self.github.python_file = lambda *args: calls.append(args) or CONTEXT
        with self.workbench() as app:
            original = self.review(self.bind(), "pull", "17")
            self.assertFalse(original["findings"])
            self.assertEqual(original["context_paths"], ["jobs.py"])
            path = "/api/runs/" + original["id"]
            self.request(path + "/context", {"files": ["unknown.py"]}, 400)
            self.request(path + "/context", {"files": ["jobs.py"], "sha": "0" * 40}, 400)
            self.request(path + "/context", {"files": []}, 400)
            self.request(path + "/context", code=404)
            self.assertEqual(calls, [])
            self.github.head = "f" * 40
            result = self.request(path + "/context", {"files": ["jobs.py"]}, 201)
            self.assertEqual(calls, [("org/name", "a" * 40, "jobs.py")])
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["diff"], CLIPPED)
            self.assertEqual(result["source"]["context_files"], ["jobs.py"])
            self.assertEqual(result["source"]["sha"], original["source"]["sha"])
            self.assertFalse(result.get("context_paths"))
            self.assertEqual(result["rerun_of"], original["id"])
            self.assertEqual(self.request(path)["latest_rerun_id"], result["id"])
            self.assertFalse(self.request(path)["findings"])
            finding, = result["findings"]
            self.assertEqual((finding["rule"], finding["line"], finding["column"]), ("REL002", 5, 11))
            self.assertTrue(all(finding["gates"].values()))
            self.assertEqual(result["coverage"][0]["python_hunks"]["context"], 1)
            self.assertNotIn("OUTSIDE_THE_DIFF", json.dumps(result))
            self.assertTrue(app.reproduce(result["id"])["matches"])
        with self.workbench():
            again = self.request("/api/runs/" + result["id"] + "/rerun", {}, 201)
            self.assertEqual(again["findings"], result["findings"])
            self.assertEqual(again["source"], result["source"])
            self.assertEqual(len(calls), 1)

    def test_context_mismatch_or_binding_change_never_overwrites_last_review(self):
        self.github.diff = lambda *args: ImportedDiff(CLIPPED)
        with self.workbench() as app:
            binding = self.bind()
            original = self.review(binding, "commit", self.github.commit)
            url = "/api/runs/" + original["id"] + "/context"
            for invalid in (CONTEXT.replace("items=[]", "items=None"), CONTEXT[:12],
                            CONTEXT + "?:bad\n", CONTEXT + "x" * 262145):
                self.github.python_file = lambda *args: invalid
                error = self.request(url, {"files": ["jobs.py"]}, 400)
                self.assertIn("jobs.py", error["error"])
                self.assertEqual(self.request("/api/github")["binding"]["commits"][0]["run_id"], original["id"])
                self.assertEqual(self.request("/api/runs")["total"], 1)
            def unbind(*args):
                app.github.unbind(binding["revision"])
                return CONTEXT
            self.github.python_file = unbind
            self.request(url, {"files": ["jobs.py"]}, 409)
            self.assertFalse(self.request("/api/runs/" + original["id"]).get("context_paths"))
            self.request(url, {"files": ["jobs.py"]}, 409)
            self.assertEqual(self.request("/api/runs")["total"], 1)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "runs.sqlite3"
        self.github = OfflineGitHub()

    @contextmanager
    def workbench(self, tenant="local"):
        app = Service(Store(self.db), tenant=tenant, github_client=self.github)
        with server(app, port=0) as httpd:
            self.address = httpd.server_address
            worker = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
            worker.start()
            try:
                yield app
            finally:
                httpd.shutdown()
                worker.join()

    def request(self, path, data=None, code=200):
        connection = http.client.HTTPConnection(*self.address, timeout=10)
        try:
            body = None if data is None else json.dumps(data).encode("utf-8")
            connection.request("GET" if data is None else "POST", path, body,
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, code, (path, result))
            if code >= 400:
                self.assertTrue(result["error"])
            return result
        finally:
            connection.close()

    def bind(self, repo="org/name"):
        return self.request("/api/github/bind", {"repo": repo})["binding"]

    def review(self, binding, kind, item_id):
        payload = dict(revision=binding["revision"], kind=kind, id=item_id)
        task = self.request("/api/github/review", payload, 201)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["repo"], binding["repo"])
        self.assertEqual(task["source"]["provider"], "github")
        self.assertEqual(task["source"]["kind"], kind)
        self.assertEqual(task["source"]["id"], item_id)
        return task

    def test_binding_and_review_survive_restart_and_unbind_keeps_history(self):
        with self.workbench():
            self.assertEqual(self.request("/api/github"), {"binding": None})
            self.assertIsNone(self.request("/api/state")["github"])
            local = self.request("/api/runs", demo(), 201)
            binding = self.bind("https://github.com/org/name")
            self.assertEqual(self.request("/api/github"), {"binding": binding})
            self.assertEqual(self.request("/api/state")["github"], {"repo": "org/name"})
            self.assertEqual(binding["repo"], "org/name")
            self.assertEqual(binding["branch"], "main")
            self.assertEqual(binding["language"], "Python")
            self.assertTrue(binding["synced_at"])
            self.assertIsInstance(binding["revision"], str)
            self.assertTrue(binding["revision"])
            self.assertEqual(binding["pulls"][0]["id"], "17")
            self.assertFalse(binding["pulls"][0]["run_id"])
            self.assertFalse(binding["commits"][0]["run_id"])
            task = self.review(binding, "pull", "17")
            self.assertEqual(task["source"]["sha"], self.github.head)
            self.assertEqual(task["diff"], demo()["diff"])
            self.assertTrue(task["findings"])
            linked = self.request("/api/github")["binding"]
            self.assertEqual(linked["pulls"][0]["run_id"], task["id"])

        with self.workbench():
            self.assertEqual(self.request("/api/github"), {"binding": linked})
            result = self.request("/api/github/unbind", {"revision": linked["revision"]})
            self.assertEqual(result, {"binding": None})

        with self.workbench() as app:
            self.assertIsNone(self.request("/api/state")["github"])
            self.assertEqual(self.request("/api/github"), {"binding": None})
            ids = {item["id"] for item in self.request("/api/runs")["runs"]}
            self.assertEqual(ids, {local["id"], task["id"]})
            for run in (local, task):
                self.assertEqual(self.request("/api/runs/" + run["id"] + "/report"), run)
                self.assertTrue(app.reproduce(run["id"])["matches"])
        self.assertEqual(self.github.snapshots, ["org/name"])
        self.assertEqual(self.github.diffs, [("org/name", "pull", "17", self.github.head)])

    def test_sync_invalidates_old_selection_and_review_when_pull_changes(self):
        with self.workbench():
            binding = self.bind()
            first = self.review(binding, "pull", "17")
            old = {"revision": self.request("/api/github")["binding"]["revision"]}
            self.github.head = "c" * 40
            current = self.request("/api/github/sync", old)["binding"]
            self.assertNotEqual(current["revision"], old["revision"])
            self.assertEqual(current["pulls"][0]["sha"], self.github.head)
            self.assertFalse(current["pulls"][0]["run_id"])
            self.request("/api/github/sync", old, 409)
            self.request("/api/github/review", dict(old, kind="pull", id="17"), 409)
            self.request("/api/github/unbind", old, 409)
            self.assertEqual(self.request("/api/github"), {"binding": current})
            self.assertEqual(self.request("/api/runs")["total"], 1)
            self.assertEqual(len(self.github.diffs), 1)
            second = self.review(current, "pull", "17")
            self.assertEqual(second["source"]["sha"], self.github.head)
            self.assertNotEqual(first["id"], second["id"])
            self.assertEqual(self.request("/api/runs/" + first["id"]), first)

    def test_non_python_commit_requires_manual_review(self):
        with self.workbench():
            binding = self.bind()
            sha = self.github.commit
            task = self.review(binding, "commit", sha)
            self.assertEqual(task["source"]["sha"], sha)
            self.assertEqual(task["verdict"], "review")
            self.assertIn("page.js", " ".join(task["warnings"]))
            current = self.request("/api/github")["binding"]
            self.assertEqual(current["commits"][0]["run_id"], task["id"])
            self.assertFalse(current["pulls"][0]["run_id"])
            self.assertEqual(self.github.diffs, [("org/name", "commit", sha, sha)])

    def test_list_and_switch_commit_branch_without_replacing_default_or_history(self):
        with self.workbench():
            binding = self.bind()
            main_run = self.review(binding, "commit", self.github.commit)
            old = {"revision": binding["revision"]}
            choices = self.request("/api/github/branches", old)
            self.assertEqual(choices["branches"], ["main", "work/topic"])
            self.request("/api/github/branches", dict(old, repo="wrong/repo"), 400)
            self.request("/api/github/sync", dict(old, branch=[]), 400)
            self.request("/api/github/sync", dict(old, branch="gone"), 409)
            self.assertEqual(self.request("/api/github")["binding"]["revision"], binding["revision"])
            topic = self.request("/api/github/sync", dict(old, branch="work/topic"))["binding"]
            self.assertEqual((topic["branch"], topic["commit_branch"]), ("main", "work/topic"))
            self.assertIsNone(topic["commits"][0]["run_id"])
            self.request("/api/github/branches", old, 409)
            self.request("/api/github/review", dict(old, kind="commit", id=self.github.commit), 409)
            topic_run = self.review(topic, "commit", "c"*40)
            self.assertEqual(topic_run["source"]["branch"], "work/topic")
            self.assertEqual(topic_run["source"]["sha"], "c"*40)
            refreshed = self.request("/api/github/sync", {"revision": topic["revision"]})["binding"]
            self.assertEqual(refreshed["commit_branch"], "work/topic")
            self.assertEqual(refreshed["commits"][0]["run_id"], topic_run["id"])
        with self.workbench():
            self.assertEqual(self.request("/api/github")["binding"], refreshed)
            restored = self.request("/api/github/sync", {"revision":refreshed["revision"], "branch":"main"})["binding"]
            self.assertEqual(restored["commits"][0]["run_id"], main_run["id"])
            self.assertEqual(self.request("/api/runs/" + topic_run["id"]), topic_run)

    def test_rejects_forged_source_and_selections_outside_bound_snapshot(self):
        with self.workbench():
            self.request("/api/github/bind", {"repo": "org/name", "token": "fake"}, 400)
            self.assertFalse(self.github.snapshots)
            binding = self.bind()
            self.request("/api/github/bind", {"repo": "other/name"}, 409)
            revision = binding["revision"]
            selection = dict(revision=revision, kind="pull", id="17")
            for change in (dict(id=17), dict(id="18"), dict(kind="issue"),
                           dict(kind="commit", id="f" * 40), dict(repo="other/name"),
                           dict(sha="d" * 40), dict(diff=demo()["diff"])):
                with self.subTest(change=change):
                    self.request("/api/github/review", dict(selection, **change), 400)
            for action in ("sync", "unbind"):
                self.request("/api/github/" + action, dict(revision=revision, tenant="other"), 400)
            source = dict(provider="github", kind="pull", id="17", sha=self.github.head)
            self.request("/api/runs", dict(demo(), repo="org/name", source=source), 400)
            self.assertFalse(self.github.diffs)
            self.assertEqual(self.request("/api/runs")["total"], 0)
            self.assertEqual(self.request("/api/github"), {"binding": binding})

    def test_another_tenant_cannot_read_or_mutate_binding_and_runs(self):
        with self.workbench("alpha"):
            task = self.review(self.bind(), "pull", "17")
            original = self.request("/api/github")["binding"]
        with self.workbench("beta"):
            self.assertIsNone(self.request("/api/state")["github"])
            self.assertEqual(self.request("/api/github"), {"binding": None})
            self.request("/api/runs/" + task["id"], code=404)
            revision = {"revision": original["revision"]}
            self.request("/api/github/sync", revision, 409)
            self.request("/api/github/unbind", revision, 409)
            self.request("/api/github/review", dict(revision, kind="pull", id="17"), 409)
            own = self.bind()
            self.assertFalse(own["pulls"][0]["run_id"])
            self.assertEqual(self.request("/api/runs")["total"], 0)
            self.request("/api/github/unbind", {"revision": own["revision"]})
        with self.workbench("alpha"):
            self.assertEqual(self.request("/api/github"), {"binding": original})
            self.assertEqual(self.request("/api/runs/" + task["id"]), task)

    def test_manifest_scoped_to_revision_before_selection_and_review(self):
        with self.workbench():
            selection = dict(revision=self.bind()["revision"], kind="commit", id=self.github.commit)
            info = self.request("/api/github/files", selection)
            self.assertEqual(len(info["files"]), 2)
            self.assertNotIn("diff", info)
            self.assertEqual(self.request("/api/runs")["total"], 0)
            for files in [None, "page.js", [], ["page.js", "page.js"], [{}]]:
                self.request("/api/github/review", dict(selection, files=files), 400)
            task = self.request("/api/github/review", dict(selection, files=["page.js"]), 201)
            self.assertEqual(task["source"]["total_files"], 2)
            self.assertIn("2", " ".join(task["warnings"]))
            self.request("/api/github/sync", {"revision": selection["revision"]})
            self.request("/api/github/files", selection, 409)
