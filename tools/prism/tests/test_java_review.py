"""Changed-line ownership, independent AST verification and safe degradation."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from prism import analysis
from prism.runtime import Runtime, make_spec
from prism.service import Service, java_demo
from prism.store import Store


LINE = "    try { work(); } catch (Exception ex) {}"
COL = LINE.index("catch") + 1
ONE = ("0\tOK\n0\tREL005\t1\t%d\t1\n" % COL).encode()
SINGLE = "--- a/A.java\n+++ b/A.java\n@@ -10 +10 @@\n-    work();\n+" + LINE + "\n"


class JavaReviewTests(unittest.TestCase):
    def test_helper_failure_is_local_to_one_fragment_and_not_an_empty_catch(self):
        other = SINGLE.replace("A.java","B.java")
        response = ("0\tERROR\n1\tOK\n1\tREL005\t1\t%d\t1\n" % COL).encode()
        with patch("prism.java_review._invoke", return_value=response):
            run = Runtime().run(make_spec(SINGLE + other))
        self.assertEqual(run.status, "completed")
        self.assertEqual([f["path"] for f in run.state["findings"]], ["B.java"])
        first, second = run.state["coverage"]
        self.assertIn("解析器异常", " ".join(first["details"]))
        self.assertNotIn("解析器异常", " ".join(second["details"]))
        self.assertNotIn("检查执行端的 JDK", " ".join(run.state["warnings"]))

    def test_literal_string_comparison_and_finally_return_are_bound_to_new_tokens(self):
        text = ['if (state != "READY") { work(); }', 'try { store(); } finally { return; }']
        diff = ("--- a/Order.java\n+++ b/Order.java\n@@ -50 +50,2 @@\n-    previous();\n" +
                "".join("+" + line + "\n" for line in text))
        output = ("0\tOK\n0\tREL007\t1\t{}\t1\n0\tREL008\t2\t{}\t2\n".format(
            text[0].index("!=") + 1, text[1].index("return") + 1)).encode()
        with patch("prism.java_review._invoke", return_value=output) as invoke:
            state = Runtime().run(make_spec(diff)).state
        self.assertEqual([f["rule"] for f in state["findings"]], ["REL007", "REL008"])
        self.assertEqual([f["evidence"]["node"] for f in state["findings"]], ["BinaryTree", "ReturnTree"])
        self.assertEqual([f["line"] for f in state["findings"]], [50, 51])
        self.assertEqual(invoke.call_count, 2)
        self.assertEqual(state["coverage"][0]["status"], "partial")
        self.assertIn("字符串", " ".join(state["coverage"][0]["checks"]))
        for malformed in (b"0\tOK\n0\tREL007\t1\t1\t1\n", b"0\tOK\n0\tREL008\t1\t11\t1\n"):
            with patch("prism.java_review._invoke", return_value=malformed):
                self.assertEqual(Runtime().run(make_spec(diff)).state["findings"], [])

    def test_java_comparison_context_and_plain_returns_do_not_trigger_subprocess(self):
        diff = ('--- a/Order.java\n+++ b/Order.java\n@@ -4,2 +4,2 @@\n if (state == "READY") {\n'
                '-    run();\n+    return;\n')
        with patch("prism.java_review._invoke") as invoke:
            self.assertEqual(Runtime().run(make_spec(diff)).state["findings"], [])
        invoke.assert_not_called()

    def test_demo_and_rules_are_exposed_without_starting_a_process(self):
        with tempfile.TemporaryDirectory() as root, patch("subprocess.run") as spawn:
            state = Service(Store(Path(root)/"test.sqlite")).state()
            self.assertEqual(state["java_demo"], java_demo())
            self.assertIsInstance(state["java_available"], bool)
            self.assertEqual(state["java_demo"]["repo"], "demo/java")
            self.assertEqual(analysis.roles(analysis.parse_diff(java_demo()["diff"])), ["reliability"])
            self.assertIn("REL005", state["rules"])
            self.assertIn("REL006", state["rules"])
            spawn.assert_not_called()

    def test_candidate_mapping_independent_critique_and_no_guessed_patch(self):
        with patch("prism.java_review._invoke", return_value=ONE) as invoke:
            parsed = analysis.parse_diff(SINGLE)
            raw = analysis.scan(parsed, "reliability", {})
            self.assertEqual(len(raw), 1)
            self.assertNotIn("evidence", raw[0])
            hit = analysis.enrich(parsed, raw[0], {})
            self.assertEqual((hit["line"], hit["column"], hit["snippet"]), (10, COL, LINE))
            self.assertEqual(hit["evidence"]["kind"], "ast")
            self.assertIn("catch", hit["evidence"]["detail"])
            self.assertEqual(hit["rule"], "REL005")
            self.assertEqual(hit["severity"], "medium")
            self.assertEqual(hit["role"], "reliability")
            blind = {k:v for k,v in hit.items() if k not in ("role","id")}
            self.assertTrue(analysis.critique(parsed, blind, {})["passed"])
            self.assertFalse(analysis.critique(parsed, dict(blind,evidence={"kind":"ast","detail":"假"}), {})["passed"])
            self.assertEqual(invoke.call_count, 2)
            self.assertFalse(analysis.repair(parsed,[hit],{})["verified"])
            parsed["files"][0]["hunks"][0]["lines"][0] = "    work();"
            self.assertFalse(analysis.critique(parsed, blind, {})["passed"])

    def test_intact_context_and_non_java_paths_cannot_trigger_a_java_finding(self):
        plain = "--- a/A.java\n+++ b/A.java\n@@ -10 +10,2 @@\n " + LINE + "\n+    work();\n"
        for diff in (plain, SINGLE.replace("A.java","file.txt"), SINGLE.replace("A.java","file.javac")):
            with self.subTest(diff=diff), patch("prism.java_review._invoke", return_value=ONE):
                self.assertFalse(analysis.scan(analysis.parse_diff(diff),"reliability",{}))

    def test_only_added_catch_anchors_spend_the_java_batch_budget(self):
        parts = ["--- a/A.java\n+++ b/A.java\n"]
        for n in range(96):
            parts.append("@@ -{} +{},2 @@\n {}\n+    work();\n".format(1+3*n, 1+4*n, LINE))
        parts.append("@@ -300 +400 @@\n-    work();\n+" + LINE + "\n")
        with patch("prism.java_review._invoke", return_value=ONE) as invoke:
            parsed = analysis.parse_diff("".join(parts))
            results = analysis.scan(parsed, "reliability", {})
            self.assertEqual([hit["line"] for hit in results], [400])
            invoke.assert_called_once_with([LINE])

    def test_mixed_languages_do_not_block_python_repair(self):
        py = "--- /dev/null\n+++ b/client.py\n@@ -0,0 +1 @@\n+requests.get(url, verify=False)\n"
        with patch("prism.java_review._invoke", return_value=ONE) as invoke:
            result = Runtime().run(make_spec(SINGLE + py))
        self.assertEqual(result.status,"completed")
        state = result.state
        self.assertEqual(state["roles"], ["security","reliability"])
        self.assertEqual({f["rule"] for f in state["findings"]}, {"SEC002","REL001","REL005"})
        self.assertTrue(state["repair"]["verified"])
        self.assertNotIn("A.java",state["repair"]["patch"])
        self.assertEqual(invoke.call_count,2)

    def test_only_known_well_formed_positions_can_be_published(self):
        for value in [b"0\tSKIP\n", b"0\tOK\n1\tREL005\t1\t1\t1\n", b"0\tREL005\t1\t1\t1\n",
                      b"0\tOK\n0\tREL005\t1\t2\t1\n", b"0\tOK\n0\tREL005\t1\t21\t100\n",
                      b"0\tOK\n0\tSEC002\t1\t21\t1\n", b"bad output\n", b"\xff", b""]:
            with self.subTest(out=value), patch("prism.java_review._invoke", return_value=value):
                result = Runtime().run(make_spec(SINGLE))
                self.assertEqual(result.status, "completed")
                self.assertEqual(result.state["verdict"], "review")
                self.assertFalse(result.state["findings"])
                self.assertGreaterEqual(len(result.state["warnings"]), 2)

    def test_jdk_missing_or_timed_out_never_returns_pass_or_process_error_text(self):
        for exc in (FileNotFoundError("secret"), subprocess.TimeoutExpired("secret",10),
                    subprocess.CalledProcessError(2,"secret")):
            with self.subTest(exc=type(exc)), patch("prism.java_review._invoke", side_effect=exc):
                result = Runtime().run(make_spec(SINGLE))
                self.assertEqual(result.status,"completed")
                self.assertEqual(result.state["verdict"], "review")
                self.assertFalse(result.state["findings"])
                self.assertIn("JDK", " ".join(result.state["warnings"]))
                self.assertNotIn("secret",json.dumps(result.state))

    def test_single_batch_transports_only_data_and_strips_java_injection_options(self):
        from prism import java_review
        with patch.dict(os.environ, {"JAVA_TOOL_OPTIONS":"forbidden", "CLASSPATH":"forbidden",
                                     "_JAVA_OPTIONS":"forbidden", "JDK_JAVA_OPTIONS":"forbidden"}), \
                patch("prism.java_review._java", return_value="java"), \
                patch("prism.java_review.subprocess.run") as invoke:
            invoke.return_value.stdout = ONE
            java_review._invoke([LINE])
            cmd = invoke.call_args.args[0]
            options = invoke.call_args.kwargs
            self.assertNotIn(LINE," ".join(cmd))
            self.assertEqual(Path(cmd[-1]).name, "PrismJava.java")
            self.assertEqual(base64.b64decode(options["input"]), LINE.encode("utf-8"))
            self.assertLessEqual(options["timeout"],12)
            self.assertFalse(options.get("shell", False))
            self.assertFalse(set(options["env"]) & {"CLASSPATH","_JAVA_OPTIONS","JAVA_TOOL_OPTIONS","JDK_JAVA_OPTIONS"})

    def test_cli_runtime_handles_missing_toolchain_and_oversized_hunks(self):
        with patch("prism.java_review._java", return_value=None):
            result = Runtime().run(make_spec(java_demo()["diff"]))
            self.assertIn("JDK", " ".join(result.state["warnings"]))
            self.assertFalse(result.state["findings"])
        with patch("prism.java_review._invoke") as invoke:
            result = Runtime().run(make_spec(SINGLE.replace(LINE, LINE + "x" * 10000)))
            invoke.assert_not_called()
            self.assertIn("过大", " ".join(result.state["warnings"]))

    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"), "需要完整 JDK")
    def test_actual_jdk_demo_trace_feedback_and_reproduce(self):
        with tempfile.TemporaryDirectory() as root:
            app = Service(Store(Path(root) / "actual.db"))
            run = app.submit(java_demo())
            self.assertEqual(run["status"], "completed", run.get("error"))
            self.assertEqual(run["verdict"], "review")
            self.assertEqual(run["counts"], {"high":0,"medium":2,"low":0}, run["warnings"])
            self.assertEqual([f["rule"] for f in run["findings"]], ["REL005","REL006"])
            self.assertTrue(all(all(f["gates"].values()) for f in run["findings"]))
            self.assertFalse(run["repair"]["verified"])
            self.assertTrue(app.feedback({"kind":"fp","run_id":run["id"],"finding_id":run["findings"][0]["id"]})["created"])
            self.assertTrue(app.reproduce(run["id"])["matches"])
