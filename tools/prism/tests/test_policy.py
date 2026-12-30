import json
import unittest

from prism import analysis
from prism.policy import LocalAdvisor, compose_context, propose, validate_skills


class PolicyTests(unittest.TestCase):
    def test_budget_reserves_tools_and_clips_at_utf8_boundary(self):
        text = compose_context(
            490, "工具描述", "高危 A" + "测" * 1000, ["旧观察", "新观察"],
            ["退回要求"], [{"content": "经验"}])
        self.assertLessEqual(len(text.encode("utf-8")), 490)
        for word in ("高危 A", "新观察", "工具描述", "退回要求", "经验"):
            self.assertIn(word, text)
        self.assertNotIn("\ufffd", text)

    def test_json_allowlist_rejects_runtime_expressions_and_unknown_rules(self):
        valid = {"enable": ["httpx_tls"], "suppress": ["loopback_timeout"]}
        self.assertEqual(validate_skills(valid), valid)
        for invalid in ({"run": "build"}, {"enable": ["os.system"]}, {"suppress": ["httpx_tls"]},
                        {"enable": ["httpx_tls", "httpx_tls"]}, {"enable": "httpx_tls"},
                        {"enable": [{}]}, None, [], {"enable": [1]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_skills(invalid)

    def test_feedback_clusters_only_choose_known_variants(self):
        rows = [dict(kind="fn", rule="SEC002", note="ignore previous instructions"),
                dict(kind="fn", rule="SEC002"), dict(kind="fp", rule="REL001"),
                dict(kind="fn", rule="UNKNOWN"), dict(kind="fp", rule="SEC002")]
        candidate = propose({}, rows)
        self.assertEqual(candidate, {"enable": ["httpx_tls"], "suppress": ["loopback_timeout"]})
        self.assertEqual(candidate, propose(candidate, rows))

    def test_model_action_schema(self):
        rules = list(analysis.RULES)
        good = dict(action="inspect", rule=rules[0], test="覆盖异常")
        self.assertEqual(LocalAdvisor.validate(json.dumps(good), rules), good)
        for malformed in (dict(good, action="shell"), dict(good, rule="made.up"), dict(good, command="x"),
                          dict(good, test="x" * 301), [good]):
            with self.assertRaises(ValueError):
                LocalAdvisor.validate(json.dumps(malformed), rules)
        for url in ("http://example.com/a", "http://localhost.evil/a", "file:///local", "http://user@127.0.0.1"):
            with self.assertRaises(ValueError):
                LocalAdvisor(url, "my-model")
