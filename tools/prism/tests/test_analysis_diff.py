"""统一 diff、输入边界和行号映射。"""

import json
import unittest

from prism import diffing


class ParseDiffTests(unittest.TestCase):
    def test_file_mode_conflicts_cannot_treat_original_lines_as_additions(self):
        for mode in ("new file mode 100644", "deleted file mode 100644"):
            diff = ("diff --git a/file.yml b/file.yml\n" + mode +
                    "\n--- a/file.yml\n+++ b/file.yml\n@@ -1 +1,2 @@\n original\n+extra\n")
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                diffing.parse_diff(diff)

    def test_copy_is_not_a_rename(self):
        diff = "diff --git a/a.py b/b.py\nsimilarity index 100%\ncopy from a.py\ncopy to b.py\n"
        self.assertEqual(diffing.parse_diff(diff)["files"][0]["change"], "copied")

    def test_multiple_hunks_preserve_post_image_offsets(self):
        text = """diff --git a/app.py b/app.py
index 1b12345..4a12345 100644
--- a/app.py
+++ b/app.py
@@ -4,2 +4,3 @@ def sync():
     import requests
-    pass
+    fetch(items)
+    save(items)
@@ -20 +21 @@
-queue = []
+queue = {}
--- a/old.py
+++ /dev/null
@@ -1 +0,0 @@
-discard()
\\ No newline at end of file
"""
        parsed = diffing.parse_diff(text.replace("\n", "\r\n"))
        self.assertEqual((parsed["added"], parsed["removed"]), (3, 3))
        self.assertEqual(len(parsed["files"]), 2)
        self.assertEqual(parsed["files"][1]["path"], "old.py")
        app = parsed["files"][0]
        self.assertEqual((app["path"], app["added"], app["removed"]), ("app.py", 3, 2))
        self.assertEqual(app["hunks"][0]["lines"], ["    import requests", "    fetch(items)", "    save(items)"])
        self.assertEqual(app["hunks"][0]["added"], [5, 6])
        self.assertEqual(app["hunks"][1]["added"], [21])
        self.assertEqual(json.loads(json.dumps(parsed)), parsed)

    def test_added_lines_that_look_like_headers(self):
        parsed = diffing.parse_diff("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n--- old\n+++ new\n")
        self.assertEqual(parsed["files"][0]["hunks"][0]["lines"], ["++ new"])

    def test_new_file_spaces_and_quoted_git_paths(self):
        text = ('--- /dev/null\n+++ "b/src/\\345\\256\\242\\346\\210\\267 client.py"\n'
                '@@ -0,0 +1 @@\n+run()\n\\ No newline at end of file\n')
        parsed = diffing.parse_diff(text)
        self.assertEqual(parsed["files"][0]["path"], "src/客户 client.py")
        self.assertTrue(parsed["files"][0]["hunks"][0]["no_newline"])
        git = 'diff --git a/src/a b.py b/src/a b.py\n@@ -0,0 +1 @@\n+x = 1\n'
        self.assertEqual(diffing.parse_diff(git)["files"][0]["path"], "src/a b.py")

    def test_warns_about_non_python_and_binary(self):
        text = ("diff --git a/icon.png b/icon.png\nBinary files a/icon.png and b/icon.png differ\n"
                "--- a/doc.md\n+++ b/doc.md\n@@ -0,0 +1 @@\n+hello\n")
        parsed = diffing.parse_diff(text)
        self.assertEqual(len(parsed["files"]), 2)
        warnings = " ".join(parsed["warnings"])
        self.assertIn("icon.png", warnings)
        self.assertIn("doc.md", warnings)

    def test_invalid_paths_rejected_even_on_old_header_and_git_metadata(self):
        for bad in ("../app.py", "data/../app.py", r"..\app.py", "/root/app.py",
                    ".git/config", ".Git/hooks/pre-commit", "C:/app.py", "app.py:ads",
                    "/dev/null/x", "./app.py", "con.py", "dir./app.py", "app.py\x00", "a//app.py"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    diffing.parse_diff("--- a/app.py\n+++ b/" + bad + "\n@@ -1 +1 @@\n-x\n+y\n")
        for header in ("--- a/../app.py\n+++ b/ok.py",
                       "--- a/ok.py\n+++ \"b/\\056\\056/evil.py\"",
                       "diff --git a/../x b/ok.py\n--- a/ok.py\n+++ b/ok.py"):
            with self.subTest(header=header), self.assertRaises(ValueError):
                diffing.parse_diff(header + "\n@@ -1 +1 @@\n-x\n+y\n")

    def test_rejects_incomplete_overlapping_or_inconsistent_hunks(self):
        headers = "--- a/main.py\n+++ b/main.py\n"
        for malformed in ("", "a = 1", "@@ -1 +1 @@\n-x\n+y", headers, headers + "@@ bad\n",
                          "--- /dev/null\n+++ b/main.py\n@@ -1 +1,2 @@\n keep\n+added\n",
                          headers + "@@ -1 +1,2 @@\n-x\n+y\n",
                          headers + "@@ -1 +1 @@\n-x\n+y\n+z\n",
                          headers + "@@ -1 +1 @@\n-x\n+y\n@@ -2 +1 @@\n-z\n+t\n",
                          headers + "@@ -0 +0 @@\n-x\n+y\n",
                          headers + "@@ -1 +1 @@\n x\n", headers + "@@ -1 +1 @@\nx\n"):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                diffing.parse_diff(malformed)

    def test_input_limits_are_enforced_before_analysis(self):
        with self.assertRaises(ValueError):
            diffing.parse_diff("--- /dev/null\n+++ b/x.py\n@@ -0,0 +1 @@\n+" + "中" * 360000)
        with self.assertRaises(ValueError):
            diffing.parse_diff("".join("--- /dev/null\n+++ b/%s.py\n@@ -0,0 +1 @@\n+x\n" % i for i in range(129)))
        with self.assertRaises(ValueError):
            diffing.parse_diff("--- a/x.py\n+++ b/x.py\n" + "".join(
                "@@ -{0} +{0} @@\n-x\n+y\n".format(i) for i in range(1, 514)))


if __name__ == "__main__":
    unittest.main()
