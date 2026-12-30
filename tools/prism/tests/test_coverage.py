"""Exercise the real planner, independent evidence verification and final verdict."""
import json
import unittest
from unittest.mock import patch

from prism import analysis, java_review
from prism.runtime import Runtime, make_spec


def plus(path, *rows):
    return "--- /dev/null\n+++ b/{}\n@@ -0,0 +1,{} @@\n".format(path, len(rows)) + "".join(
        "+" + row + "\n" for row in rows)


def minus(path, *rows):
    return "--- a/{}\n+++ /dev/null\n@@ -1,{} +0,0 @@\n".format(path, len(rows)) + "".join(
        "-" + row + "\n" for row in rows)


DELETED = minus("tests/test_jobs.py", "import unittest", "", "class Jobs(unittest.TestCase):",
                "    def test_save(self):", "        self.assertTrue(save())",
                "    async def test_read(self):", "        await read()")
CONFIG = ("--- a/.gitignore\n+++ b/.gitignore\n@@ -20,2 +20,3 @@\n # local\n cache/\n+**/cache/\n"
          "--- a/.env.app.example\n+++ b/.env.app.example\n@@ -10 +10 @@\n"
          "-DB_HOST=service\n+DB_HOST=127.0.0.1\n")


class CoverageTests(unittest.TestCase):
    def review(self, diff):
        run = Runtime().run(make_spec(diff))
        self.assertEqual(run.status, "completed", run.state.get("error"))
        return run.state

    def test_tracks_both_sides_metadata_and_deleted_binary(self):
        text = ("--- a/a.txt\n+++ b/b.txt\n@@ -9,3 +11,3 @@\n ctx\n-one\n+two\n tail\n"
                "diff --git a/old.pyc b/old.pyc\ndeleted file mode 100644\n"
                "Binary files a/old.pyc and /dev/null differ\n"
                "diff --git a/new b/new\nnew file mode 100644\n")
        parsed = analysis.parse_diff(text)
        rename, binary, new = parsed["files"]
        self.assertEqual(rename["hunks"][0]["deleted"], [[10, "one"]])
        self.assertEqual([f["change"] for f in parsed["files"]], ["renamed", "deleted", "added"])
        self.assertTrue(binary["binary"])
        self.assertEqual(json.loads(json.dumps(parsed)), parsed)

    def test_real_configuration_checks_and_low_severity_survive_critique(self):
        state = self.review(CONFIG)
        self.assertEqual(state["roles"], ["reliability"])
        self.assertEqual(state["counts"], {"high": 0, "medium": 0, "low": 1})
        hit, = state["findings"]
        self.assertEqual((hit["rule"], hit["line"], hit["snippet"]), ("CFG001", 22, "**/cache/"))
        self.assertEqual(hit["evidence"]["side"], "new")
        self.assertIn("21", hit["evidence"]["detail"])
        self.assertTrue(all(hit["gates"].values()))
        self.assertEqual(state["warnings"], [])
        self.assertEqual([x["status"] for x in state["coverage"]], ["checked", "checked"])
        self.assertTrue(all(x["checks"] and x["details"] for x in state["coverage"]))
        self.assertFalse(state["repair"]["verified"])

    def test_env_values_stay_out_of_finding_trace_and_model_context(self):
        diff = plus("env/.env.example", "API_KEY=hide_1", "API_KEY=hide_2 # hide_3", "WEB_PORT=99999")
        parsed = analysis.parse_diff(diff)
        events = []
        task = Runtime().run(make_spec(diff), checkpoint=lambda state, log, status: events.extend(log))
        self.assertEqual([f["rule"] for f in task.state["findings"]], ["CFG002", "CFG003"])
        for text in (analysis.risk_context(parsed, 4096), json.dumps(events), json.dumps(task.state)):
            self.assertNotIn("hide_", text)
            self.assertNotIn("99999", text)

    def test_deleted_test_is_verified_using_the_old_side_only(self):
        state = self.review(DELETED)
        self.assertEqual(state["roles"], ["reliability"])
        hit, = state["findings"]
        self.assertEqual((hit["rule"], hit["line"], hit["column"]), ("CHG001", 4, 5))
        self.assertEqual((hit["evidence"]["side"], hit["evidence"]["kind"]), ("old", "ast"))
        self.assertIn("2", hit["evidence"]["detail"])
        self.assertEqual(state["coverage"][0]["change"], "deleted")
        self.assertEqual(state["counts"]["medium"], 1)
        parsed = analysis.parse_diff(DELETED)
        self.assertTrue(analysis.critique(parsed, hit, {})["passed"])
        altered = dict(hit, evidence=dict(hit["evidence"], side="new"))
        self.assertFalse(analysis.critique(parsed, altered, {})["passed"])
        parsed["files"][0]["hunks"][0]["deleted"][3][1] = "    def replaced(self):"
        self.assertFalse(analysis.critique(parsed, hit, {})["passed"])

    def test_configuration_with_a_language_suffix_keeps_its_values_private(self):
        diff = plus(".env.py", "WEB_PORT=99999", "SAMPLE='hide_me'", "def bad(arg=[]): pass")
        state = self.review(diff)
        self.assertEqual([x["rule"] for x in state["findings"]], ["CFG003"])
        self.assertNotIn("hide_me", json.dumps(state))

    def test_new_browser_snapshot_reports_only_a_text_file_added_to_source_control(self):
        path = ".playwright-cli/page-2026-01-12T08-00-00-000Z.yml"
        hit, = self.review(plus(path, "- heading"))["findings"]
        self.assertEqual((hit["rule"], hit["line"]), ("CHG003", 1))
        self.assertEqual(self.review(plus("test.yml", "- heading"))["findings"], [])

    def test_relocated_tests_or_only_comments_do_not_trigger_deleted_test(self):
        moved = plus("tests/test_new.py", "def test_save(): pass", "async def test_read(): pass")
        self.assertEqual(self.review(DELETED + moved)["findings"], [])
        for diff in (minus("test_x.py", "# def test_example(): pass"),
                     minus("app.py", "def test_example(): pass"),
                     minus("test_x.py", "def test_example("),
                     minus("test_x.py", "def helper():", "    def test_nested(): pass")):
            with self.subTest(diff=diff):
                self.assertEqual(self.review(diff)["findings"], [])
        self.assertEqual(self.review(minus("test_x.py", "def test_example("))["verdict"], "review")

    def test_removal_of_generated_artifacts_is_visible_and_honest(self):
        diff = (minus(".playwright-cli/page-2025.yml", "- heading") +
                minus("sub/check_result.txt", "report", "end") +
                "diff --git a/cache.pyc b/cache.pyc\ndeleted file mode 100644\n"
                "Binary files a/cache.pyc and /dev/null differ\n")
        state = self.review(diff)
        self.assertEqual(state["roles"], ["reliability"])
        self.assertEqual(state["findings"], [])
        self.assertEqual([x["change"] for x in state["coverage"]], ["deleted"] * 3)
        self.assertTrue(all(x["checks"] and x["details"] for x in state["coverage"]))
        self.assertIn("2", " ".join(state["coverage"][1]["details"]))
        self.assertNotEqual(state["coverage"][2]["status"], "checked")

    def test_unknown_text_has_only_basic_checks_and_detects_whole_conflicts(self):
        plain = plus("src/app.ts", "export const limit = 4", "// =======")
        clean = self.review(plain)
        self.assertEqual(clean["findings"], [])
        self.assertEqual(clean["verdict"], "review")
        self.assertEqual(clean["coverage"][0]["status"], "partial")
        raw = plus("src/app.ts", "<<<<<<< HEAD", "first", "=======", "other", ">>>>>>> topic")
        hit, = self.review(raw)["findings"]
        self.assertEqual((hit["rule"], hit["line"]), ("CHG002", 1))
        for diff in (plus("a.txt", "<<<<<<< demo", "======="),
                     plus("data.txt", "=======", ">>>>>>> topic"),
                     "--- a/f.txt\n+++ b/f.txt\n@@ -1,3 +1,4 @@\n <<<<<<< a\n =======\n >>>>>>> b\n+line\n"):
            self.assertEqual(self.review(diff)["findings"], [])

    def test_unavailable_or_unparseable_checkers_cannot_be_marked_checked(self):
        with patch.object(java_review, "_invoke", side_effect=OSError()):
            state = self.review(plus("Example.java", "try {} catch (Exception ex) {}")
                                + plus("broken.py", "def bad(") + plus("good.py", "def ok(): pass")
                                + "diff --git a/logo.png b/logo.png\nBinary files a/logo.png and b/logo.png differ\n")
        self.assertEqual([f["status"] for f in state["coverage"]], ["partial", "partial", "checked", "skipped"])
        self.assertIn("JDK", " ".join(state["coverage"][0]["details"]))
        self.assertEqual(state["verdict"], "review")

    def test_mixed_unchecked_deletion_never_turns_into_a_pass(self):
        state = self.review(plus("good.py", "x = 1") + minus("legacy.py", "work()"))
        self.assertEqual(state["verdict"], "review")
        self.assertNotEqual(state["coverage"][1]["status"], "checked")

    def test_deleting_a_test_in_a_modified_file_uses_the_original_definition(self):
        diff = ("--- a/test_math.py\n+++ b/test_math.py\n@@ -10,4 +14,3 @@\n"
                " # suite\n-def test_double():\n-    assert double(2) == 4\n+# retired\n def test_sum(): pass\n")
        state = self.review(diff)
        hit, = state["findings"]
        self.assertEqual((hit["rule"], hit["line"], hit["evidence"]["side"]), ("CHG001", 11, "old"))
        self.assertEqual(state["coverage"][0]["status"], "partial")
        self.assertEqual(state["verdict"], "review")
        self.assertNotIn("删除的文件", hit["evidence"]["detail"])

    def test_body_edits_and_same_name_replacements_do_not_claim_deleted_tests(self):
        diff = ("--- a/test_math.py\n+++ b/test_math.py\n@@ -12,2 +12,2 @@\n"
                " def test_double():\n-    assert double(2) == 4\n+    assert double(4) == 8\n")
        self.assertFalse(self.review(diff)["findings"])
        self.assertFalse(self.review(diff.replace(" def test_double():", "-def test_double():\n+def test_double():"))["findings"])

    def test_only_removed_tests_in_an_existing_file_are_reviewed(self):
        diff = ("--- a/test_math.py\n+++ b/test_math.py\n@@ -22,2 +21,0 @@\n"
                "-def test_double():\n-    assert double(2) == 4\n")
        state = self.review(diff)
        hit, = state["findings"]
        self.assertEqual((hit["rule"], hit["line"]), ("CHG001", 22))
        self.assertEqual(state["coverage"][0]["change"], "modified")

    def test_unittest_default_prefix_and_standard_tests_module(self):
        diff = minus("orders/tests.py", "import unittest", "class Payment(unittest.TestCase):",
                     "    def testJob(self): pass")
        hit, = self.review(diff)["findings"]
        self.assertEqual((hit["rule"], hit["line"]), ("CHG001", 3))
