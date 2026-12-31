"""Races and recovery for GitHub import, with no external network."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from uuid import uuid4

from prism.database import Conflict
from prism.github import GitHubError, ImportedDiff
from prism.service import Service, demo
from prism.store import Store


REPO = "owner/work"
SHA = "e" * 40


def snapshot(repo_id="928", base="b" * 40):
    meta = dict(sha=SHA, title="任务" * 60, author="dev", date="2026-12-27T00:00:00Z")
    return dict(repo=REPO, repo_id=repo_id, branch="main", language="Python", pulls_enabled=True,
                pulls=[dict(meta, id="2", base_sha=base)], commits=[dict(meta, id=SHA)])


class BindingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Store(os.getenv("PRISM_TEST_DSN") or Path(tmp.name) / "local.db")
        self.client = Mock()
        self.client.snapshot.return_value = snapshot()
        self.client.diff.return_value = ImportedDiff(demo()["diff"])
        self.tenant = uuid4().hex
        self.app = Service(self.db, self.tenant, github_client=self.client)
        self.github = self.app.github
        self.bound = self.github.bind(REPO)
        self.rev = self.bound["revision"]

    def test_unreachable_and_replaced_repository_leave_existing_snapshot(self):
        self.client.snapshot.side_effect = GitHubError("暂时无法获取")
        with self.assertRaises(GitHubError):
            self.github.sync(self.rev)
        self.client.snapshot.side_effect = None
        self.client.snapshot.return_value = snapshot(repo_id="929")
        with self.assertRaises(Conflict):
            self.github.sync(self.rev)
        self.assertEqual(self.github.current(), self.bound)
        self.assertEqual(self.app.state()["github"]["repo"], REPO)
        self.assertEqual(self.client.snapshot.call_count, 3)

    def test_refresh_cannot_resurrect_unbound_repository(self):
        def fetch(repo):
            self.github.unbind(self.rev)
            return snapshot()

        self.client.snapshot.side_effect = fetch
        with self.assertRaises(Conflict):
            self.github.sync(self.rev)
        self.assertIsNone(self.github.current())

    def test_branch_listing_rechecks_binding_and_preserves_scope_on_error(self):
        def fetch(repo):
            self.github.unbind(self.rev)
            return {"main": SHA}
        self.client.branches.side_effect = fetch
        with self.assertRaises(Conflict):
            self.github.branches(self.rev)
        self.assertIsNone(self.github.current())

    def test_explicit_old_default_is_not_silently_replaced_after_rename(self):
        def updated(repo, branch=None):
            if branch == "main":
                raise Conflict("原默认分支已经删除")
            return dict(snapshot(), branch="trunk", commit_branch=branch or "trunk")

        self.client.snapshot.side_effect = updated
        with self.assertRaises(Conflict):
            self.github.sync(self.rev, branch="main")
        self.assertEqual(self.github.current(), self.bound)
        self.assertEqual(self.github.sync(self.rev)["commit_branch"], "trunk")

    def test_explicit_old_default_is_preserved_when_both_branches_still_exist(self):
        def updated(repo, branch=None):
            return dict(snapshot(), branch="trunk", commit_branch=branch or "trunk")

        self.client.snapshot.side_effect = updated
        selected = self.github.sync(self.rev, branch="main")
        self.assertEqual((selected["branch"],selected["commit_branch"]), ("trunk","main"))

    def test_import_rechecks_current_binding_when_recording_the_task(self):
        def fetch(repo, kind, item, files=None):
            self.github.unbind(self.rev)
            return ImportedDiff(demo()["diff"])

        self.client.diff.side_effect = fetch
        with self.assertRaises(Conflict):
            self.app.review_github(self.rev, "commit", SHA)
        self.assertEqual(self.db.history(self.tenant)[1], 0)
        self.assertIsNone(self.github.current())

    def test_revision_pins_results_until_target_changes_or_task_is_archived(self):
        run = self.app.review_github(self.rev, "pull", "2")
        self.assertEqual(run["source"]["base_sha"], "b" * 40)
        self.assertLessEqual(len(run["title"]), 120)
        same = self.github.sync(self.rev)
        self.assertEqual(same["pulls"][0]["run_id"], run["id"])
        self.client.snapshot.return_value = snapshot(base="c" * 40)
        changed = self.github.sync(same["revision"])
        self.assertIsNone(changed["pulls"][0]["run_id"])
        commit = self.app.review_github(changed["revision"], "commit", SHA)
        self.db.archive(self.tenant, commit["id"])
        self.assertIsNone(self.github.current()["commits"][0]["run_id"])

    def test_rerun_pins_original_scope_and_links_only_the_matching_binding(self):
        from tests.test_coverage import CONFIG
        self.client.diff.return_value = ImportedDiff(CONFIG, total_files=5)
        original = self.app.review_github(self.rev, "commit", SHA)
        self.client.diff.side_effect = AssertionError("本地复审不应该访问远端")
        self.client.snapshot.side_effect = AssertionError("本地复审不应该刷新绑定")
        new = self.app.rerun(original["id"])
        self.assertEqual(new["diff"], CONFIG)
        self.assertEqual(new["source"], original["source"])
        self.assertEqual(new["source"]["total_files"], 5)
        self.assertEqual(new["rerun_of"], original["id"])
        self.assertEqual(new["findings"][0]["rule"], "CFG001")
        self.assertEqual(self.github.current()["commits"][0]["run_id"], new["id"])
        self.assertTrue(self.app.reproduce(new["id"])["matches"])
        self.github.unbind(self.rev)
        offline = self.app.rerun(original["id"])
        self.assertIsNone(self.github.current())
        self.assertEqual(offline["source"], original["source"])
        self.assertEqual(self.app.get(original["id"])["latest_rerun_id"], offline["id"])
        with self.assertRaises(KeyError):
            Service(self.db, uuid4().hex).rerun(original["id"])
        self.client.snapshot.side_effect = None
        self.client.snapshot.return_value = snapshot(repo_id="929")
        self.github.bind(REPO)
        self.app.rerun(original["id"])
        self.assertIsNone(self.github.current()["commits"][0]["run_id"])

    def test_latest_rerun_follows_successive_reviews_and_skips_archived_children(self):
        first = self.app.review_github(self.rev, "commit", SHA)
        second = self.app.rerun(first["id"])
        third = self.app.rerun(second["id"])
        self.assertEqual(self.app.get(first["id"])["latest_rerun_id"], third["id"])
        self.assertEqual(self.app.get(second["id"])["latest_rerun_id"], third["id"])
        self.assertEqual(third["rerun_of"], second["id"])
        self.assertEqual(self.github.current()["commits"][0]["run_id"], third["id"])
        self.db.archive(self.tenant, third["id"])
        self.assertEqual(self.app.get(first["id"])["latest_rerun_id"], second["id"])

    def test_queue_processes_frozen_diff_without_github(self):
        self.app.queue = Mock()
        task = self.app.review_github(self.rev, "commit", SHA)
        self.assertEqual(task["status"], "queued")
        self.app.queue.push.assert_called_once_with(task["id"])
        self.github.unbind(self.rev)
        worker = Service(self.db, self.tenant)
        worker.process(task["id"])
        record = worker.get(task["id"])
        self.assertEqual(record["source"]["sha"], SHA)
        self.assertEqual(record["diff"], demo()["diff"])
        self.assertTrue(worker.reproduce(record["id"])["matches"])
        self.assertEqual(self.client.diff.call_count, 1)

    def test_concurrent_bind_is_never_overwritten(self):
        second = Service(self.db, self.tenant, github_client=Mock())
        second.github.client.snapshot.return_value = snapshot()
        self.github.unbind(self.rev)

        def fetch(repo):
            second.github.bind(REPO)
            return snapshot(repo_id="930")

        self.client.snapshot.side_effect = fetch
        with self.assertRaises(Conflict):
            self.github.bind(REPO)
        self.assertEqual(self.github.current()["repo_id"], "928")

    def test_partial_and_transcoded_scope_is_in_report_and_reproduction(self):
        txt = "--- a/note.txt\n+++ b/note.txt\n@@ -1 +1,0 @@\n-说明\n"
        self.client.diff.return_value = ImportedDiff(txt, ("note.txt",), 180)
        result = self.app.review_github(self.rev, "commit", SHA, ["note.txt"])
        self.assertEqual(result["verdict"], "review")
        self.assertEqual(result["source"]["total_files"], 180)
        self.assertEqual(result["source"]["converted"], ["note.txt"])
        self.assertIn("180", " ".join(result["warnings"]))
        self.assertIn("GB18030", " ".join(result["warnings"]))
        summary = self.github.current()["commits"][0]["review"]
        self.assertEqual((summary["file_count"], summary["total_files"]), (1, 180))
        self.assertEqual(summary["verdict"], "review")
        self.assertEqual(summary["counts"], result["counts"])
        self.assertEqual(summary["status"], "completed")
        self.assertFalse(set(summary) & {"diff", "spec", "feedback", "trace", "findings"})
        self.assertTrue(self.app.reproduce(result["id"])["matches"])
