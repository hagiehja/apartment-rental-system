"""Feedback → declarative candidate → isolated evaluation → atomic activation."""
import threading
from collections import Counter

from . import benchmark
from .analysis import SKILLS
from .database import Conflict
from .policy import guidance, propose
from .runtime import Runtime


def _evaluate_pair(review, skills):
    metrics = {split: benchmark.evaluate(review, skills, split) for split in ("validation", "holdout")}
    for report in metrics.values():
        report.pop("errors", None)
    return metrics


def _clusters(rows):
    counts = Counter((error["kind"], error["rule"]) for error in rows)
    return [dict(kind=pair[0], rule=pair[1], count=n) for pair, n in sorted(counts.items())]


class Evolution:
    def __init__(self, catalog, tenant):
        self.catalog = catalog
        self.tenant = tenant
        self._evaluation_lock = threading.Lock()

    def evolution(self, message=""):
        current = self.catalog.active(self.tenant)
        versions = self.catalog.versions(self.tenant)
        clusters = self.catalog.clusters(self.tenant)
        return dict(version=current["version"], can_rollback=bool(current["rollback_to"]),
                    rollback_to=current["rollback_to"], versions=versions,
                    feedback_count=sum(c["count"] for c in clusters), clusters=clusters,
                    trace_clusters=self.catalog.trace_clusters(self.tenant),
                    dataset=dict(Counter(c["split"] for c in benchmark.cases())),
                    report=self.catalog.latest_report(self.tenant), message=message, skills=SKILLS)

    def rollback(self):
        previous = self.catalog.rollback(self.tenant)
        return self.evolution("已回滚至 {}，历史报告保留原版本。".format(previous["version"]))

    def evaluate(self):
        return self._compare(learn=False, train=False)

    def evolve(self, train=False):
        if type(train) is not bool:
            raise ValueError("train 必须为布尔值。")
        return self._compare(learn=True, train=train)

    def _compare(self, learn, train):
        if not self._evaluation_lock.acquire(blocking=False):
            raise Conflict("已有评测正在进行，请等待结果。")
        try:
            # No customer memory, model outputs or held-out labels enter candidate generation.
            current = self.catalog.active(self.tenant)
            review = Runtime().review
            skills = current["skills"]
            training = benchmark.evaluate(review, skills, "train") if train else None
            failures = _clusters(training.pop("errors")) if training else []
            human = self.catalog.clusters(self.tenant) if learn else []
            proposal = propose(skills, human + failures) if learn else None
            if learn and skills == proposal:
                return self.evolution("未产生新的可用规则，当前策略保持不变。")
            baseline = _evaluate_pair(review, skills)
            report = dict(version=current["version"], baseline=baseline, candidate=None,
                          passed=None, reasons=[], train=training, failure_clusters=failures,
                          human_clusters=human, proposed_skills=proposal)
            if learn:
                report["candidate_guidance"] = {
                    role: guidance(proposal, role) for role in ("security", "reliability")}
                candidate = _evaluate_pair(review, proposal)
                decision = benchmark.promotion(baseline, candidate)
                report.update(candidate=candidate, **decision)
                if decision["passed"]:
                    activated = self.catalog.promote(self.tenant, current, proposal, report)
                    return self.evolution("评测门禁通过，已启用 {}。".format(activated["version"]))
            self.catalog.record_report(self.tenant, report)
            message = "候选未通过门禁，保留原策略。" if learn else "已完成当前版本评测。"
            return self.evolution(message)
        finally:
            self._evaluation_lock.release()
