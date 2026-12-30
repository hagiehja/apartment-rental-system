"""无状态评测入口应只用训练误漏决定候选策略。"""

import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from prism import benchmark
from tests.test_benchmark import finding, sample


class ReproductionTests(unittest.TestCase):
    def test_only_training_feedback_selects_candidate_before_scoring(self):
        from benchmarks.__main__ import compare

        rows = sample("train") + sample("validation") + sample("holdout")
        rows[0]["expected"] = [finding()]
        for row in rows:
            row["diff"] = row["id"]
        calls = []

        def review(diff, skills):
            calls.append((diff, skills))
            if diff.startswith("train"):
                return []
            if diff.endswith("-1") and skills.get("enable"):
                return [finding()]
            # 这个仅在评测阶段出现的误报不得再参与候选策略的生成。
            return [finding("SEC001")] if diff.endswith("-2") else []

        with patch.object(benchmark, "cases", return_value=rows):
            report = compare(review)
        self.assertEqual(report["candidate_skills"], {"enable": ["httpx_tls"], "suppress": []})
        self.assertEqual([key for key, _ in calls[:3]], ["train-1", "train-2", "train-3"])
        self.assertEqual(len(calls), 3 + 2 * 6)
        self.assertTrue(report["passed"])
        self.assertNotIn("errors", json.dumps(report))

    def test_cli_emits_runtime_report_and_does_not_activate_candidate(self):
        from benchmarks.__main__ import main

        captured = io.StringIO()
        with redirect_stdout(captured):
            main()
        report = json.loads(captured.getvalue())
        self.assertEqual(report["train"]["count"], 60)
        self.assertTrue(report["passed"], report["reasons"])
        self.assertNotIn("activated", report)
        for split in ("validation", "holdout"):
            self.assertEqual(report["baseline"][split]["count"], 20)
            self.assertEqual(report["candidate"][split]["dataset_id"],
                             report["baseline"][split]["dataset_id"])
            self.assertGreaterEqual(report["candidate"][split]["f1"],
                                    report["baseline"][split]["f1"])
