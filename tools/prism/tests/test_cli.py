import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.db = str(self.path / "cli.db")

    def cli(self, *args, code=0, stdin=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PRISM_")}
        proc = subprocess.run([sys.executable, "-X", "utf8", "-m", "prism", "--db", self.db, *args],
                              capture_output=True, env=env, input=stdin, timeout=30)
        self.assertEqual(proc.returncode, code, proc.stderr.decode("utf-8", "replace")[:500])
        self.assertNotIn(b"Traceback", proc.stderr)
        return proc.stdout.decode("utf-8")

    def test_review_replay_patch_and_feedback(self):
        report = self.path / "report.json"
        patch = self.path / "fix.patch"
        result = self.cli("review", "--demo", "--report", str(report), "--patch", str(patch),
                          "--fail-on", "high", code=1)
        run = json.loads(report.read_text(encoding="utf-8"))
        self.assertIn(run["id"], result)
        self.assertIn(b"--- a/", patch.read_bytes())
        self.assertIn("planner", self.cli("replay", run["id"]))
        self.assertTrue(json.loads(self.cli("reproduce", run["id"]))["matches"])
        self.assertTrue(json.loads(self.cli("feedback", run["id"], "--fn", "REL003"))["created"])
        self.assertEqual(len(json.loads(self.cli("list"))), 1)
        self.cli("archive", run["id"])
        self.assertFalse(json.loads(self.cli("list")))

    def test_stdin_utf8_patch_and_invalid_inputs(self):
        text = "--- /dev/null\n+++ b/中文.py\n@@ -0,0 +1 @@\n+message = '示例'\n"
        run = json.loads(self.cli("review", "-", "--json", stdin=text.encode()))
        self.assertEqual(run["verdict"], "pass")
        self.assertEqual(run["files"][0]["path"], "中文.py")
        self.cli("review", "-", stdin=b"bad diff", code=2)
        self.cli("review", "--demo", "--max-steps", "1", code=2)
        self.cli("review", "--git", ".", "--head", "dummy", code=2)

    def test_rerun_uses_original_diff_and_current_rules(self):
        text = "--- /dev/null\n+++ b/.gitignore\n@@ -0,0 +1,2 @@\n+cache/\n+**/cache/\n"
        run = json.loads(self.cli("review", "-", "--json", stdin=text.encode()))
        latest = json.loads(self.cli("rerun", run["id"]))
        self.assertEqual(latest["rerun_of"], run["id"])
        self.assertEqual(latest["findings"][0]["line"], 2)
        self.assertEqual(latest["diff"], text)
        self.assertEqual(json.loads(self.cli("show", run["id"]))["latest_rerun_id"], latest["id"])

    @unittest.skipUnless(shutil.which("git"), "需要 Git")
    def test_real_git_worktree_staged_and_refs(self):
        project = self.path / "演示 project"
        project.mkdir()
        def git(*args):
            subprocess.run(["git", "-c", "user.name=PrismTest", "-c", "user.email=prism@example.invalid",
                            "-c", "core.autocrlf=false", "-C", str(project), *args],
                           check=True, capture_output=True, timeout=10)

        git("init")
        path = project / "api.py"
        path.write_text("import requests\n", encoding="utf-8")
        git("add", "api.py")
        git("commit", "-m", "base")
        path.write_text("import requests\nrequests.get(url, verify=False)\n", encoding="utf-8")

        def run(*opts):
            return json.loads(self.cli("review", "--git", str(project), "--json", *opts))

        self.assertEqual(run()["counts"]["high"], 1)
        git("add", "api.py")
        self.assertEqual(run("--staged")["counts"]["medium"], 1)
        git("commit", "-m", "change")
        self.assertEqual(run("--base", "HEAD~1", "--head", "HEAD")["verdict"], "block")
        self.cli("review", "--git", str(project), "--base=--output=evil", code=2)
        self.assertFalse((project / "evil").exists())
