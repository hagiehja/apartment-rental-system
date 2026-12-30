"""用合成的统一差异检查配置审查的证据范围和脱敏。"""

import json
import unittest
from importlib.util import find_spec

from prism.diffing import parse_diff


def _file(path, body):
    return parse_diff("--- a/{0}\n+++ b/{0}\n{1}".format(path, body))["files"][0]


def _added(path, *lines):
    body = "@@ -0,0 +1,{} @@\n".format(len(lines))
    return _file(path, body + "".join("+" + line + "\n" for line in lines))


class ConfigReviewTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec("prism.config_review"), "缺少配置文件检查器")
        from prism import config_review
        self.review = config_review

    def test_contract_and_supported_files(self):
        for path, rules in (("src/.gitignore", ["CFG001"]), (".env", ["CFG002", "CFG003"]),
                            ("ci/.env.app.example", ["CFG002", "CFG003"]),
                            ("dev/site.env", ["CFG002", "CFG003"])):
            with self.subTest(path=path):
                self.assertTrue(self.review.supports(path))
                result = self.review.analyze(_added(path, "# 说明"))
                self.assertEqual(set(result), {"hits", "checks", "details", "partial"})
                self.assertIs(result["partial"], False)
                self.assertEqual(result["hits"], [])
                self.assertEqual(result["checks"], [self.review.RULES[rule] for rule in rules])
                self.assertIn("0", " ".join(result["details"]))
        self.assertEqual(self.review.SEVERITY["CFG001"], "low")
        self.assertEqual(set(self.review.SEVERITY), set(self.review.RULES))
        for path in ("gitignore", ".gitignore.backup", "config.env.txt", ".environment", "test.py"):
            self.assertFalse(self.review.supports(path))
            self.assertIsNone(self.review.analyze(_added(path, "TEST_PORT=99999")))
        self.assertIsNone(self.review.analyze(_file(".env", "@@ -1 +0,0 @@\n-TEST_PORT=99999\n")))

    def test_directory_repetition_uses_added_absolute_line_and_both_numbers(self):
        file = _file("nested/.gitignore", "@@ -24,3 +24,5 @@\n cache/\n-!cache/\n"
                     "+# 只剩下正向规则\n logs/\n+\n+**/cache/   \n")
        result = self.review.analyze(file)
        hit, = result["hits"]
        self.assertEqual(set(hit), {"rule", "line", "column", "detail", "fix", "test"})
        self.assertEqual((hit["rule"], hit["line"], hit["column"]), ("CFG001", 28, 1))
        self.assertIn("24", hit["detail"])
        self.assertIn("28", hit["detail"])
        self.assertIn("1", " ".join(result["details"]))

    def test_directory_before_context_or_all_added_never_blames_old_lines(self):
        file = _file(".gitignore", "@@ -1,3 +1,7 @@\n+**/bin/\n bin/\n"
                     " stale/\n stale/\n+out/\n+**/out/\n+out/\n")
        hits = self.review.analyze(file)["hits"]
        self.assertEqual([hit["line"] for hit in hits], [1, 6, 7])
        self.assertIn("2", hits[0]["detail"])

    def test_directory_anchors_escapes_comments_and_negations(self):
        for patterns in (("cache/", "/cache/"), ("cache/", "cache"), ("cache/", " cache/"),
                         ("cache/", "!cache/", "**/cache/"), ("cache/", "!*/", "cache/"),
                         ("a/cache/", "**/a/cache/"), (r"\!cache/", "!cache/"),
                         (r"\#cache/", "#cache/"), (r"\*\*/cache/", "cache/")):
            with self.subTest(patterns=patterns):
                self.assertEqual(self.review.analyze(_added(".gitignore", *patterns))["hits"], [])
        result = self.review.analyze(_added(".gitignore", "cache/", r"\!keep/", "**/cache/",
                                            "!cache/", "cache/", "cache/"))
        self.assertEqual([hit["line"] for hit in result["hits"]], [3, 6])

    def test_directory_no_inference_across_hunks(self):
        file = _file(".gitignore", "@@ -1 +1 @@\n-old/\n+build/\n@@ -45 +45 @@\n-x/\n+**/build/\n")
        self.assertEqual(self.review.analyze(file)["hits"], [])

    def test_env_duplicates_handle_export_comments_and_context_without_values(self):
        file = _file(".env.app.example", "@@ -7,3 +7,5 @@\n API_TOKEN=private-one\n"
                     "+  export API_TOKEN = 'private-two#value' # private-comment\n"
                     "-APP_PORT=98765\n+APP_PORT=8080\n+NAME=private-three\n NAME=private-four\n")
        result = self.review.analyze(file)
        self.assertEqual([(h["rule"], h["line"], h["column"]) for h in result["hits"]],
                         [("CFG002", 8, 10), ("CFG002", 10, 1)])
        for hit, numbers in zip(result["hits"], [(7, 8), (10, 11)]):
            for number in numbers:
                self.assertIn(str(number), hit["detail"])
        self.assertIn("3", " ".join(result["details"]))
        self.assertIn("1", " ".join(result["details"]))
        self.assertNotIn("private-", json.dumps(result))
        self.assertNotIn("8080", json.dumps(result))

    def test_env_rejects_only_explicit_out_of_range_port_literals(self):
        file = _added(".env", "HTTP_PORT=65535", "HTTPS_PORT='65536' # 超出范围",
                      'export DB_PORT = "-10"', "TEST_PORT=0", "A_PORT=00001", "C_PORT=1",
                      "TOP_PORT=00065536", "OTHER_PORT=" + "9" * 5000, "MAX_PORTS=70001",
                      "D_PORT=$" "{DEFAULT_PORT:-70000}", "E_PORT=$(read-port)", "F_PORT=<port>",
                      "G_PORT='70000#example'", "H_PORT=", "# I_PORT=70000", "J_PORT=+71000")
        result = self.review.analyze(file)
        self.assertEqual([(h["rule"], h["line"]) for h in result["hits"]],
                         [("CFG003", n) for n in (2, 3, 7, 8, 16)])
        for value in ("65536", "-10", "71000", "99999"):
            self.assertNotIn(value, json.dumps(result))

    def test_env_ignores_old_duplicates_comments_and_multiline_contents(self):
        file = _file("run.env", "@@ -1,3 +1,9 @@\n OLD_PORT=85000\n NAME=first\n NAME=second\n"
                     "+# NAME=comment\n+name=lower\n+TEXT=\"line one\n+X_PORT=85000\n"
                     "+NAME=still-inside\n+last line\"\n")
        result = self.review.analyze(file)
        self.assertEqual(result["hits"], [])
        self.assertTrue(result["partial"])

    def test_env_no_comparison_between_hunks_and_explicit_port_only(self):
        file = _file("run.env", "@@ -1 +1 @@\n-APP=old\n+APP=updated\n"
                     "@@ -82 +82,7 @@\n APP=base\n+PORT=000000 # auto\n"
                     "+A_PORT=-0\n+B_PORT=90000#suffix\n+C_PORT=99000 # outside\n"
                     "+D_PORT='99000'suffix\n+E_PORT=\"100000\" # outside\n")
        result = self.review.analyze(file)
        self.assertEqual([(x["rule"], x["line"]) for x in result["hits"]],
                         [("CFG003", 86), ("CFG003", 88)])

    def test_env_unrecognized_new_lines_and_repeated_names_across_quotes(self):
        file = _added("run.env", "A=one", "export NOT_AN_ASSIGNMENT", 'BLOCK="start',
                      r'hold \" still inside', "PORT=-1", 'end"', "A=updated", "PORT=1234")
        result = self.review.analyze(file)
        self.assertTrue(result["partial"])
        self.assertEqual([(x["rule"], x["line"]) for x in result["hits"]], [("CFG002", 7)])

    def test_cross_hunk_multiline_value_never_becomes_a_port_or_a_duplicate(self):
        tail = '@@ -20,2 +20,4 @@\n literal\n+PORT=90000\n+PORT=8080\n end"\n'
        for head in ('', '@@ -1 +1 @@\n-TEXT=old\n+TEXT="begin\n'):
            result = self.review.analyze(_file(".env", head + tail))
            self.assertTrue(result["partial"])
            self.assertEqual(result["hits"], [])

    def test_pattern_outside_simple_directories_has_a_visible_limit(self):
        result = self.review.analyze(_added(".gitignore", "*.log", "!sample.log"))
        self.assertTrue(result["partial"])
        self.assertEqual(result["hits"], [])
