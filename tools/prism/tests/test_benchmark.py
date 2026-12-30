"""评测数据、逐条计分和晋级条件的独立验证。"""

import ast
import collections
import copy
import json
import unittest
from unittest.mock import patch

from prism import benchmark, diffing


def finding(rule="SEC002", severity="high", path="client.py", line=3):
    return {"rule": rule, "severity": severity, "path": path, "line": line}


def sample(split):
    return [
        {"id": split + "-1", "repo": split, "split": split,
         "diff": "two issues", "summary": "调整请求",
         "expected": [finding(), finding("REL001", "medium")]},
        {"id": split + "-2", "repo": split, "split": split,
         "diff": "clean", "summary": "整理路径", "expected": []},
        {"id": split + "-3", "repo": split, "split": split,
         "diff": "also clean", "summary": "补充说明", "expected": []},
    ]


def structural_signature(row):
    """忽略路径、函数名、常见变量名、数字和字符串，检查重复套用的模板。"""
    signatures = []
    for file in diffing.parse_diff(row["diff"])["files"]:
        tree = ast.parse("\n".join(file["hunks"][0]["lines"]))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                node.name = "_"
            elif isinstance(node, ast.Constant) and type(node.value) in (float, int, str):
                node.value = type(node.value).__name__
            elif isinstance(node, ast.Name) and node.id not in ("eval", "exec", "dict", "set", "list"):
                node.id = "_"
            elif isinstance(node, ast.arg):
                node.arg = "_"
        signatures.append(ast.dump(tree))
    return tuple(sorted(signatures))


class ScoringTests(unittest.TestCase):
    def setUp(self):
        data = sample("train") + sample("validation") + sample("holdout")
        source = patch.object(benchmark, "cases", return_value=data)
        source.start()
        self.addCleanup(source.stop)

    def test_only_selected_split_and_isolated_skills_reach_reviewer(self):
        calls = []
        skills = {"enable": ["x"], "suppress": []}

        def review(diff, supplied):
            self.assertEqual(supplied, {"enable": ["x"], "suppress": []})
            supplied["enable"].append("mutation")
            calls.append(diff)
            return []

        report = benchmark.evaluate(review, skills)
        self.assertEqual(calls, ["two issues", "clean", "also clean"])
        self.assertEqual(skills["enable"], ["x"])
        self.assertEqual(report["count"], 3)
        self.assertEqual({error["case_id"] for error in report["errors"]}, {"holdout-1"})
        self.assertEqual(report["precision"], 0.0)
        self.assertEqual(report["recall"], 0.0)
        self.assertEqual(report["f1"], 0.0)
        self.assertEqual(report["clean_accuracy"], 1.0)
        self.assertEqual(report["high_recall"], 0.0)
        self.assertEqual(benchmark.evaluate(review, skills, "train")["split"], "train")

    def test_each_exact_match_consumes_one_label(self):
        def review(diff, _):
            if diff == "two issues":
                return [finding(), dict(finding(), snippet="private"), finding(line=4)]
            if diff == "clean":
                return [finding(), finding("REL001", "medium")]
            return []

        report = benchmark.evaluate(review, {}, "validation")
        self.assertEqual((report["tp"], report["fp"], report["fn"]), (1, 4, 1))
        self.assertEqual((report["high_tp"], report["high_count"]), (1, 1))
        self.assertEqual((report["clean_correct"], report["clean_count"]), (1, 2))
        self.assertEqual(report["precision"], 1 / 5)
        self.assertEqual(report["recall"], 1 / 2)
        self.assertAlmostEqual(report["f1"], 2 / 7)
        self.assertEqual(report["high_recall"], 1)
        self.assertEqual(report["clean_accuracy"], 1 / 2)
        errors = report["errors"]
        self.assertEqual(collections.Counter(e["kind"] for e in errors), {"fp": 4, "fn": 1})
        for error in errors:
            self.assertTrue({"case_id", "kind", "rule", "severity", "repo", "path", "line",
                             "summary"} <= set(error))
            self.assertNotIn("diff", error)
        self.assertNotIn("private", json.dumps(report))

    def test_wrong_rule_severity_path_or_line_is_not_a_hit(self):
        for change in ({"rule": "SEC001"}, {"severity": "low"}, {"path": "other.py"}, {"line": 4}):
            with self.subTest(change=change):
                report = benchmark.evaluate(
                    lambda diff, _: [dict(finding(), **change)] if diff == "two issues" else [], {})
                self.assertEqual((report["tp"], report["fp"], report["fn"]), (0, 1, 2))
                self.assertEqual(report["high_recall"], 0)

    def test_bad_split_or_broken_reviewer_cannot_silently_score(self):
        with self.assertRaises(ValueError):
            benchmark.evaluate(lambda *_: [], {}, "all")
        with patch.object(benchmark, "cases", return_value=[]), self.assertRaises(ValueError):
            benchmark.evaluate(lambda *_: [], {})
        with self.assertRaises(ValueError):
            benchmark.evaluate(lambda *_: [], None)
        for result in (None, {}, [{}], [finding(line=True)], [finding(line=0)],
                       [finding(rule="")], [finding(severity=None)]):
            with self.subTest(result=result), self.assertRaises(ValueError):
                benchmark.evaluate(lambda *_: result, {})
        def fail_review(*_):
            raise RuntimeError("中断")

        with self.assertRaisesRegex(RuntimeError, "中断"):
            benchmark.evaluate(fail_review, {})


class PromotionTests(unittest.TestCase):
    def setUp(self):
        data = sample("validation") + sample("holdout")
        source = patch.object(benchmark, "cases", return_value=data)
        source.start()
        self.addCleanup(source.stop)
        self.baseline = self.reports([finding()])
        self.candidate = self.reports([finding(), finding("REL001", "medium")])

    @staticmethod
    def reports(positives, negatives=None):
        def review(diff, _):
            if diff == "two issues":
                return positives
            return negatives if diff == "clean" and negatives else []
        return {split: benchmark.evaluate(review, {}, split) for split in ("validation", "holdout")}

    def test_validation_must_improve_and_holdout_can_tie(self):
        self.candidate["holdout"] = self.baseline["holdout"]
        self.assertTrue(benchmark.promotion(self.baseline, self.candidate)["passed"])
        self.assertFalse(benchmark.promotion(self.candidate, self.candidate)["passed"])
        self.candidate["holdout"] = self.reports([])["holdout"]
        self.assertFalse(benchmark.promotion(self.baseline, self.candidate)["passed"])

    def test_equal_size_different_cases_cannot_be_compared(self):
        data = sample("validation") + sample("holdout")
        data[0]["repo"] = "elsewhere"
        with patch.object(benchmark, "cases", return_value=data):
            candidate = self.reports([finding(), finding("REL001", "medium")])
        self.assertFalse(benchmark.promotion(self.baseline, candidate)["passed"])

    def test_a_missing_population_cannot_qualify_despite_f1_improvement(self):
        for kind in ("no_high", "no_clean", "no_labels"):
            with self.subTest(kind=kind):
                data = sample("validation") + sample("holdout")
                if kind == "no_high":
                    for row in data:
                        row["expected"] = [x for x in row["expected"] if x["severity"] != "high"]
                elif kind == "no_clean":
                    data = [row for row in data if row["expected"]]
                else:
                    data = [row for row in data if not row["expected"]]
                with patch.object(benchmark, "cases", return_value=data):
                    baseline = self.reports([])
                    candidate = self.reports([finding("REL001", "medium")])
                    self.assertFalse(benchmark.promotion(baseline, candidate)["passed"])

    def test_f1_gain_does_not_excuse_high_or_clean_regressions(self):
        baseline = self.reports([finding(), finding(), finding()])
        for report in (self.reports([finding("REL001", "medium")]),
                       self.reports([finding(), finding("REL001", "medium")], [finding()])):
            for split in ("validation", "holdout"):
                with self.subTest(split=split, report=report):
                    self.assertGreater(report[split]["f1"], baseline[split]["f1"])
                    candidate = dict(self.candidate, **{split: report[split]})
                    decision = benchmark.promotion(baseline, candidate)
                    self.assertFalse(decision["passed"])
                    self.assertTrue(decision["reasons"])

    def test_incomplete_inconsistent_or_nonfinite_reports_fail_closed(self):
        for bad in ({}, None, [], {"validation": {}, "holdout": {}}):
            with self.subTest(bad=bad):
                self.assertFalse(benchmark.promotion(bad, self.candidate)["passed"])
                self.assertFalse(benchmark.promotion(self.baseline, bad)["passed"])
        for change in ({"count": 0}, {"count": 4}, {"tp": True}, {"fp": -1}, {"fn": 1},
                       {"high_tp": 0}, {"clean_count": 0}, {"split": "train"},
                       {"errors": [None]}, {"errors": "ok"},
                       {"precision": -0.1}, {"f1": 0.99}, {"f1": float("nan")},
                       {"recall": float("inf")}, {"high_recall": "1"}, {"clean_accuracy": 2}):
            with self.subTest(change=change):
                bad = copy.deepcopy(self.candidate)
                bad["holdout"].update(change)
                self.assertFalse(benchmark.promotion(self.baseline, bad)["passed"])


class CorpusTests(unittest.TestCase):
    def test_distinct_repository_splits_and_diverse_body_content(self):
        cases = benchmark.cases()
        self.assertEqual(len(cases), 100)
        self.assertEqual(len({row["id"] for row in cases}), 100)
        owner = {}
        normalized = set()
        for row in cases:
            self.assertEqual(owner.setdefault(row["repo"], row["split"]), row["split"])
            normalized.add(structural_signature(row))
        self.assertEqual(len(normalized), 100)
        self.assertEqual(collections.Counter(row["split"] for row in cases),
                         {"train": 60, "validation": 20, "holdout": 20})
        for split in set(owner.values()):
            rows = [row for row in cases if row["split"] == split]
            self.assertGreaterEqual(len({row["repo"] for row in rows}), 2)
            self.assertGreaterEqual(sum(not row["expected"] for row in rows), len(rows) // 4)
            self.assertTrue(any(len(row["expected"]) > 1 for row in rows))
            self.assertTrue(any(row["diff"].count("diff --git ") > 1 for row in rows))
            self.assertEqual({entry["rule"] for row in rows for entry in row["expected"]},
                             {"SEC001", "SEC002", "REL001", "REL002", "REL003", "REL004"})

    def test_all_labels_land_on_additions_in_parseable_python(self):
        for row in benchmark.cases():
            with self.subTest(case=row["id"]):
                additions = set()
                for section in row["diff"].split("diff --git ")[1:]:
                    lines = section.splitlines()
                    path = lines[0].split(" b/", 1)[1]
                    self.assertTrue(path.endswith(".py"))
                    start = next(i for i, line in enumerate(lines) if line.startswith("@@ "))
                    body = lines[start + 1:]
                    for prefix in ("-", "+"):
                        source = [line[1:] for line in body if line[0] in (" ", prefix)]
                        ast.parse("\n".join(source))
                        self.assertIn(prefix + ("1" if source else "0") +
                                      ("," + str(len(source)) if len(source) != 1 else ""),
                                      lines[start])
                    number = 0
                    for line in body:
                        if not line.startswith("-"):
                            number += 1
                        if line.startswith("+"):
                            additions.add((path, number))
                self.assertTrue(additions)
                for item in row["expected"]:
                    self.assertIn((item["path"], item["line"]), additions)
                    self.assertEqual(item["severity"],
                                     "high" if item["rule"].startswith("SEC") else "medium")

    def test_partial_corpus_load_fails_before_review(self):
        with patch.object(benchmark, "_ROOT", benchmark._ROOT / "missing"), self.assertRaises(ValueError):
            benchmark.cases()

    def test_fresh_copies_are_repeatable(self):
        data = benchmark.cases()
        snapshot = copy.deepcopy(data)
        data[0]["expected"].append(finding())
        self.assertEqual(benchmark.cases(), snapshot)
