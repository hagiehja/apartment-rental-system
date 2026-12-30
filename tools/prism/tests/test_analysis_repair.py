"""补丁需以变更后文件为基准，内存复核不能执行导入的代码。"""

import ast
import shutil
import subprocess
import tempfile
import unittest
import uuid
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from prism import analysis
from tests.test_analysis import candidates, changes


def findings(parsed, skills=None):
    return [analysis.refine(parsed, c, "复核", skills or {}) for c in candidates(parsed, skills)]


class RepairTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("git"), "验证本地补丁应用需要 Git")
    def test_git_check_and_apply_on_post_image_with_unicode_and_spaces(self):
        sample = (Path(__file__).parents[1] / "examples" / "demo.diff").read_text(encoding="utf-8")
        for path in ("orders/client.py", "订单 目录/客户 端.py", "orders b/client.py"):
            with self.subTest(path=path):
                # 继承父目录权限，兼容 Windows 受限令牌下的 Python 3.12。
                temp = Path(tempfile.gettempdir()) / ("prism-git-" + uuid.uuid4().hex)
                temp.mkdir()
                self.addCleanup(temp.rmdir)
                # 先从 PR 还原变更后文件，再只应用审查生成的补丁。
                text = sample.replace("orders/client.py", path)
                if path.startswith("订单"):
                    text += "\\ No newline at end of file\n"
                parsed = analysis.parse_diff(text)
                block = parsed["files"][0]["hunks"][0]
                source = "\n".join(block["lines"]) + ("" if block["no_newline"] else "\n")
                target = temp / path
                target.parent.mkdir()
                self.addCleanup(target.parent.rmdir)
                target.write_bytes(source.encode("utf-8"))
                self.addCleanup(target.unlink)
                result = analysis.repair(parsed, findings(parsed), {})
                self.assertTrue(result["verified"])
                for options in (["--check"], []):
                    # 局部关闭 Git for Windows 的检出转换，逐字节检查补丁本身。
                    applied = subprocess.run(["git", "-c", "core.autocrlf=false", "apply"] + options + ["-"], cwd=temp,
                                             input=result["patch"].encode("utf-8"),
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    self.assertEqual(applied.returncode, 0, applied.stderr.decode("utf-8", "replace"))
                expected = source.replace("verify=False", "verify=True, timeout=5")
                self.assertEqual(target.read_bytes(), expected.encode("utf-8"))

    def test_two_edits_on_one_line_and_one_manual_item(self):
        parsed = changes("import requests\n结果 = requests.get(url, verify=False)  # verify=False\neval(raw)")
        before = deepcopy(parsed)
        issues = findings(parsed)
        with patch("prism.checks.ast.parse", wraps=ast.parse) as parse:
            result = analysis.repair(parsed, issues, {})
            self.assertTrue(any("verify=True, timeout=5" in call.args[0] for call in parse.call_args_list))
        self.assertTrue(result["verified"])
        self.assertEqual(set(result["fixed"]), {h["id"] for h in issues if h["rule"] != "SEC001"})
        self.assertIn("人工", result["summary"])
        self.assertEqual(parsed, before)
        patch_text = result["patch"]
        self.assertIn("--- a/app.py\n+++ b/app.py\n", patch_text)
        self.assertIn("-结果 = requests.get(url, verify=False)  # verify=False", patch_text)
        self.assertIn("+结果 = requests.get(url, verify=True, timeout=5)  # verify=False", patch_text)
        self.assertEqual(candidates(analysis.parse_diff(patch_text)), [])

    def test_preserves_context_offsets_multiple_hunks_files_and_no_newline(self):
        parsed = analysis.parse_diff(
            "--- a/api.py\n+++ b/api.py\n@@ -14,2 +14,2 @@\n"
            "     import requests as r\n-    return old()\n+    return r.get(url, timeout=None)\n"
            "@@ -40,2 +40,2 @@\n def next_call():\n-    pass\n+    return r.put(url, data=data,)\n"
            "\\ No newline at end of file\n"
            "--- /dev/null\n+++ b/订单.py\n@@ -0,0 +1,5 @@\n+import requests\n"
            "+response = requests.post(\n+    endpoint,\n+    verify=False,  # 证书\n+)\n"
        )
        result = analysis.repair(parsed, findings(parsed), {})
        self.assertTrue(result["verified"])
        self.assertEqual(len(result["fixed"]), 4)
        self.assertIn("@@ -14,2 +14,2 @@", result["patch"])
        self.assertIn("@@ -40,2 +40,2 @@", result["patch"])
        self.assertIn("timeout=5", result["patch"])
        self.assertEqual(result["patch"].count("\\ No newline at end of file"), 2)
        reparsed = analysis.parse_diff(result["patch"])
        self.assertEqual(reparsed["warnings"], [])
        self.assertEqual(len(reparsed["files"]), 2)
        self.assertEqual(candidates(reparsed), [])

    def test_only_changes_supported_and_selected_findings(self):
        parsed = changes("a = requests.get(url, verify=False); b = requests.get(url)")
        items = findings(parsed)
        chosen = next(item for item in items if item["rule"] == "SEC002")
        result = analysis.repair(parsed, [chosen], {})
        self.assertTrue(result["verified"])
        self.assertEqual(result["fixed"], [chosen["id"]])
        self.assertNotIn("timeout=", result["patch"])
        for invalid in ([], [dict(chosen, line=42)], [dict(chosen, snippet="forged")],
                        [dict(chosen, id="forged")], [dict(chosen, evidence={})]):
            with self.subTest(invalid=invalid):
                result = analysis.repair(parsed, invalid, {})
                self.assertFalse(result["verified"])
                self.assertEqual(result["patch"], "")
                self.assertEqual(result["fixed"], [])

    def test_parenthesized_call_arguments_do_not_break_other_repairs(self):
        parsed = changes("requests.get((url))\nrequests.get(url, verify=(False))\n"
                         "requests.get(\n    (url),\n    verify=(False),  # CA\n)\n"
                         "requests.get(\n    (url\n    ),\n)\n")
        result = analysis.repair(parsed, findings(parsed), {})
        self.assertTrue(result["verified"])
        self.assertEqual(len(result["fixed"]), 6)
        self.assertIn("+requests.get((url), timeout=5)", result["patch"])
        self.assertIn("+requests.get(url, verify=(True), timeout=5)", result["patch"])
        self.assertIn("+    verify=(True), timeout=5,  # CA", result["patch"])

    def test_repair_refuses_to_rewrite_context_and_unsupported_rules(self):
        parsed = analysis.parse_diff("--- a/a.py\n+++ b/a.py\n@@ -1,3 +1,3 @@\n"
                                     "-a = old(\n+a = requests.get(\n     url, verify=False,\n )\n")
        self.assertFalse(analysis.repair(parsed, findings(parsed), {})["verified"])
        dynamic = changes("exec(source)")
        self.assertFalse(analysis.repair(dynamic, findings(dynamic), {})["verified"])

    def test_sample_has_two_roles_verified_repairs_and_manual_follow_up(self):
        text = (Path(__file__).parents[1] / "examples" / "demo.diff").read_text(encoding="utf-8")
        parsed = analysis.parse_diff(text)
        self.assertEqual(parsed["warnings"], [])
        self.assertEqual(analysis.roles(parsed), ["security", "reliability"])
        issues = findings(parsed)
        self.assertEqual(sorted(h["rule"] for h in issues), ["REL001", "REL003", "SEC002"])
        result = analysis.repair(parsed, issues, {})
        self.assertTrue(result["verified"])
        self.assertEqual(len(result["fixed"]), 2)


if __name__ == "__main__":
    unittest.main()
