"""在内存中比较空策略和仅由训练集反馈产生的候选策略。"""

import json

from prism.benchmark import evaluate, promotion
from prism.policy import propose
from prism.runtime import Runtime


def compare(review):
    train = evaluate(review, {}, "train")
    skills = propose({}, train.pop("errors"))

    def measure(policy):
        return {split: evaluate(review, policy, split) for split in ("validation", "holdout")}

    baseline = measure({})
    candidate = measure(skills)
    decision = promotion(baseline, candidate)
    for reports in (baseline, candidate):
        for metrics in reports.values():
            del metrics["errors"]
    return dict(decision, train=train, candidate_skills=skills,
                baseline=baseline, candidate=candidate)


def main():
    print(json.dumps(compare(Runtime().review), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
