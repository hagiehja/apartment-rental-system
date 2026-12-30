"""只把差异和独立的策略副本交给审查器，真值留在计分端。"""

import json
from collections import Counter
from copy import deepcopy
from difflib import unified_diff
from hashlib import sha256
from pathlib import Path


_ROOT = Path(__file__).resolve().parents[1] / "benchmarks"
_SPLITS = {"train": 60, "validation": 20, "holdout": 20}
_KEY = ("rule", "severity", "path", "line")


def _diff(path, change):
    before = change.get("before", "").splitlines(keepends=True)
    after = change["after"].splitlines(keepends=True)
    header = "diff --git a/{0} b/{0}\n".format(path)
    if not before:
        header += "new file mode 100644\n"
    # 完整上下文使两端源码可独立解析。样本从未导入或运行。
    return header + "".join(unified_diff(
        before, after, "a/" + path if before else "/dev/null", "b/" + path,
        n=max(len(before), len(after))))


def cases() -> list:
    """从手工标注的源码前后版本构造稳定顺序的统一差异。"""
    rows = []
    owners = {}
    for split in _SPLITS:
        for source in sorted((_ROOT / split).glob("*.json")):
            if owners.setdefault(source.stem, split) != split:
                raise ValueError("同一评测仓库出现于多个切分")
            for sample in json.loads(source.read_text(encoding="utf-8")):
                files = sample["files"]
                rows.append({
                    "id": sample["id"], "repo": "synthetic/" + source.stem,
                    "split": split, "summary": sample["summary"],
                    "diff": "".join(_diff(path, change) for path, change in files.items()),
                    "expected": [dict(label, path=path) for path, change in files.items()
                                 for label in change["expected"]],
                })
    if (Counter(row["split"] for row in rows) != _SPLITS
            or len({row["id"] for row in rows}) != len(rows)):
        raise ValueError("评测样本数量不符或编号重复，请检查 benchmarks 目录")
    return rows


def _counts(items):
    if not isinstance(items, list):
        raise ValueError("审查结果必须为列表")
    counts = Counter()
    for item in items:
        if (not isinstance(item, dict)
                or any(not isinstance(item.get(k), str) or not item[k].strip() for k in _KEY[:3])
                or type(item.get("line")) is not int or item["line"] < 1):
            raise ValueError("发现须包含规则、严重度、路径和正整数行号")
        counts[tuple(item[k] for k in _KEY)] += 1
    return counts


def _metrics(report):
    tp, fp, fn = report["tp"], report["fp"], report["fn"]

    def ratio(numerator, denominator):
        return numerator / denominator if denominator else 0.0

    return {
        "precision": ratio(tp, tp + fp), "recall": ratio(tp, tp + fn),
        "f1": ratio(2 * tp, 2 * tp + fp + fn),
        "high_recall": ratio(report["high_tp"], report["high_count"]),
        "clean_accuracy": ratio(report["clean_correct"], report["clean_count"]),
    }


def evaluate(review, skills: dict, split: str = "holdout") -> dict:
    """按 PR 内的四元组多重集计分。审查中断会向上抛出，禁止当作无告警。"""
    if not isinstance(split, str) or split not in _SPLITS:
        raise ValueError("未知评测集")
    if not isinstance(skills, dict):
        raise ValueError("评测策略必须为字典")
    selected = [row for row in cases() if row["split"] == split]
    if not selected:
        raise ValueError("评测集为空")
    encoded = json.dumps(selected, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    report = {
        "split": split, "count": len(selected), "errors": [],
        "dataset_id": sha256(encoded.encode("utf-8")).hexdigest(),
        "tp": 0, "fp": 0, "fn": 0, "high_count": 0, "high_tp": 0,
        "clean_count": 0, "clean_correct": 0,
    }
    for row in selected:
        truth = _counts(row["expected"])
        actual = _counts(review(row["diff"], deepcopy(skills)))
        hits = truth & actual
        report["tp"] += sum(hits.values())
        report["high_count"] += sum(n for k, n in truth.items() if k[1] == "high")
        report["high_tp"] += sum(n for k, n in hits.items() if k[1] == "high")
        if not truth:
            report["clean_count"] += 1
            report["clean_correct"] += int(not actual)
        for kind, missing in (("fp", actual - truth), ("fn", truth - actual)):
            for key in missing.elements():
                report[kind] += 1
                report["errors"].append(dict(
                    zip(_KEY, key), case_id=row["id"], kind=kind, repo=row["repo"],
                    summary=row.get("summary", row["id"])))
    report.update(_metrics(report))
    return report


def _valid(report, split):
    if not isinstance(report, dict) or report.get("split") != split:
        return False
    digest = report.get("dataset_id")
    if (not isinstance(digest, str) or len(digest) != 64
            or any(c not in "0123456789abcdef" for c in digest)):
        return False
    fields = ("count", "tp", "fp", "fn", "high_count", "high_tp", "clean_count", "clean_correct")
    if any(type(report.get(k)) is not int or report[k] < 0 for k in fields):
        return False
    count, tp, fp, fn, high, high_tp, clean, correct = (report[k] for k in fields)
    if not (0 < clean < count and count - clean <= tp + fn and 0 < high <= tp + fn
            and high_tp <= tp and 0 <= high - high_tp <= fn
            and correct <= clean and clean - correct <= fp):
        return False
    if "errors" in report:
        errors = report["errors"]
        if (not isinstance(errors, list) or len(errors) != fp + fn
                or any(not isinstance(e, dict) or e.get("kind") not in ("fp", "fn") for e in errors)
                or sum(e["kind"] == "fp" for e in errors) != fp):
            return False
    return all(type(report.get(k)) in (int, float) and report[k] == value
               for k, value in _metrics(report).items())


def promotion(baseline: dict, candidate: dict) -> dict:
    """验证集 F1 严格提升，留出集 F1、高危召回和干净样本表现不退化。"""
    reasons = []
    for split, name in (("validation", "验证集"), ("holdout", "留出集")):
        if not all(isinstance(r, dict) and _valid(r.get(split), split)
                   for r in (baseline, candidate)):
            reasons.append(name + "报告缺失、指标矛盾或样本不足")
            continue
        old, new = baseline[split], candidate[split]
        if (any(old[k] != new[k] for k in ("dataset_id", "count", "high_count", "clean_count"))
                or old["tp"] + old["fn"] != new["tp"] + new["fn"]):
            reasons.append(name + "样本或标注不一致")
            continue
        if split == "validation" and new["f1"] <= old["f1"]:
            reasons.append("验证集 F1 未严格提升")
        if split == "holdout" and new["f1"] < old["f1"]:
            reasons.append("留出集 F1 下降")
        for key, title in (("high_recall", "高危召回率"), ("clean_accuracy", "干净 PR 准确率")):
            if new[key] < old[key]:
                reasons.append(name + title + "下降")
    return {"passed": not reasons, "reasons": reasons}
