"""供规划、审查和盲审角色调用的无副作用接口。"""

import re
from collections import namedtuple
from copy import deepcopy
from threading import Lock

from . import change_review, diffing, java_review
from .checks import RULES as PYTHON_RULES, SKILLS, context_block, inspect_changes, review_tree, tree_for
from .repairs import repair


RULES = {**PYTHON_RULES, **java_review.RULES, **change_review.RULES}
SECURITY_HINT = re.compile(r"\b(?:verify|eval|exec|builtins|httpx|requests)\b")
HIGH_HINT = re.compile(r"\b(?:eval|exec)\s*\(|\bverify\s*=\s*False\b")
RELIABILITY_HINT = re.compile(r"\b(?:requests|except|sleep|timeout|async|def|catch|InterruptedException)\b")
_Entry = namedtuple("_Entry", "finding deferred")


class _ParsedDiff(dict):
    """以单次请求为作用域，索引和锁不写入 JSON、检查点或其他请求。"""

    def __init__(self, data):
        super().__init__(data)
        self.lock = Lock()
        self.indexes = {}
        self.java_warnings = []
        self.coverage = None

    def __deepcopy__(self, memo):
        return _ParsedDiff(deepcopy(dict(self), memo))


def _position(candidate):
    return tuple(candidate.get(k) for k in ("path", "line", "column", "rule"))


def _index(parsed, skills, blind=False):
    def build():
        parsed_blocks = {}
        result = {_position(h.finding): _Entry(h.finding, h.deferred)
                  for h in inspect_changes(parsed, skills, detailed=blind, parsed_blocks=parsed_blocks)}
        java, warnings = java_review.inspect(parsed)
        changes, covered = change_review.inspect(parsed, warnings, parsed_blocks)
        if isinstance(parsed, _ParsedDiff):
            parsed.java_warnings = warnings
            if not blind:
                parsed.coverage = covered
        result.update({_position(f): _Entry(f, False) for f in java + changes})
        return result

    if not isinstance(parsed, _ParsedDiff):
        return build()
    # 比较不可变行引用和策略快照，使调用方编辑源数据后旧证据立即失效。
    source = tuple((f["path"], f["added"], f["removed"], f["change"], f["binary"], f.get("python_source"), tuple(
        (b["start"], b["old_start"], b.get("no_newline", False),
         tuple(b["lines"]), tuple(b["added"]), tuple(map(tuple, b["deleted"])))
        for b in f["hunks"]
    )) for f in parsed["files"])
    flags = tuple(k for k, v in SKILLS.items() if k in skills.get(v["action"], ()))
    key = (source, flags)
    with parsed.lock:
        saved = parsed.indexes.get(blind)
        if saved is None or saved[0] != key:
            saved = parsed.indexes[blind] = (key, build())
        return saved[1]


def parse_diff(text: str, python_sources=None) -> dict:
    parsed = diffing.parse_diff(text)
    sources = dict(python_sources or {})
    if any(f["added"] and f["path"].endswith(".java") and not change_review.is_env(f["path"])
           for f in parsed["files"]):
        parsed["warnings"].append(java_review.SCOPE)
    for file in parsed["files"]:
        if not file["path"].endswith(".py") or change_review.is_env(file["path"]):
            continue
        if file["path"] in sources and file["added"]:
            file["python_source"] = sources.pop(file["path"])
            if tree_for(context_block(file)) is None:
                raise ValueError("无法解析 {}，原报告已保留。请检查语法版本与文件大小。".format(file["path"]))
            continue
        for block in file["hunks"]:
            if not block["added"]:
                continue
            tree, view = review_tree(block)
            if tree is None:
                parsed["warnings"].append(
                    "{}:{} 片段不完整、语法不兼容或过于复杂，未能生成语法树，请人工核对。".format(
                        file["path"], block["start"]))
            elif view is not block:
                parsed["warnings"].append(
                    "{}:{} 已排除边缘不完整的旧上下文，保留全部新增行解析第 {}–{} 行，请核对完整文件。".format(
                        file["path"], block["start"], view["start"], view["start"] + len(view["lines"]) - 1))
    if sources:
        raise ValueError("补全文件必须在本次可审查的 Python 变更中。")
    return _ParsedDiff(parsed)


def roles(parsed: dict) -> list:
    python = [f for f in parsed["files"] if f["path"].endswith(".py") and f["added"]
              and not change_review.is_env(f["path"])]
    if not python and not any(java_review.blocks(parsed)) and not change_review.needs_review(parsed):
        return []
    # 补全文件可能在片段外定义别名。角色分派不需要把整份源码放入模型上下文。
    if (any("python_source" in f for f in python)
            or any(SECURITY_HINT.search(line) for f in python for h in f["hunks"] for line in h["lines"])):
        return ["security", "reliability"]
    return ["reliability"]


def coverage(parsed):
    if isinstance(parsed, _ParsedDiff) and parsed.coverage is not None:
        return parsed.coverage
    return change_review.inspect(parsed)[1]


def risk_context(parsed: dict, budget: int) -> str:
    if budget <= 0:
        return ""
    groups = [[], [], [], []]
    remaining = [budget] * len(groups)
    for file in parsed["files"]:
        path = file["path"]
        if change_review.is_env(path):
            continue
        if len(path) > max(12, budget // 3):
            path = "…" + path[-max(12, budget // 3):]
        for block in file["hunks"]:
            added = set(block["added"])
            for number, line in enumerate(block["lines"], block["start"]):
                if not line.strip():
                    continue
                active = number in added and file["path"].endswith((".py", ".java"))
                high = HIGH_HINT.search(line) if active and file["path"].endswith(".py") else None
                if not active:
                    priority = 3
                elif high:
                    priority = 0
                elif SECURITY_HINT.search(line) or RELIABILITY_HINT.search(line):
                    priority = 1
                else:
                    priority = 2
                # 只保留各优先级能进入预算的前缀，避免大量重复长路径。
                room = remaining[priority]
                if room <= 0:
                    continue
                prefix = "{}:{} {}".format(path, number, "+" if number in added else " ")
                if high and len(prefix) + high.end() > room:
                    if len(prefix) + len(high.group()) + 1 > room:
                        prefix = ""
                    offset = max(0, high.end() - room + len(prefix) + 1)
                    line = "…" + line[offset:]
                row = (prefix + line)[:room]
                groups[priority].append(row)
                remaining[priority] -= len(row) + 1
                if remaining[0] <= 0:
                    return "\n".join(groups[0])
    return "\n".join(line for group in groups for line in group)[:budget]


def scan(parsed: dict, role: str, skills: dict) -> list:
    if role not in ("security", "reliability"):
        raise ValueError("未知的审查角色")
    return [{k: v for k, v in hit.finding.items() if k not in ("evidence", "fix", "test")}
            for hit in _index(parsed, skills).values() if hit.finding["role"] == role]


def _lookup(parsed, candidate, skills, blind=False):
    """只按代码位置匹配，盲审独立重建索引，忽略审查者身份和候选编号。"""
    key = _position(candidate)
    if not all(type(value) in (int, str) for value in key):
        return None
    return _index(parsed, skills, blind).get(key)


def enrich(parsed: dict, candidate: dict, skills: dict) -> dict:
    hit = _lookup(parsed, candidate, skills)
    return deepcopy(hit.finding) if hit else dict(candidate)


def critique(parsed: dict, candidate_without_role: dict, skills: dict) -> dict:
    c = candidate_without_role if isinstance(candidate_without_role, dict) else {}
    rule = c.get("rule")
    security = isinstance(rule, str) and rule.startswith("SEC")
    valid = (isinstance(rule, str) and rule in RULES and c.get("title") == RULES[rule]
             and c.get("severity") == change_review.SEVERITY.get(rule, "high" if security else "medium")
             and all(isinstance(c.get(k), str) and c[k].strip() for k in ("path", "snippet"))
             and all(type(c.get(k)) is int and c[k] > 0 for k in ("line", "column")))
    hit = _lookup(parsed, c, skills, blind=True) if valid else None
    evidence = c.get("evidence")
    grounded = (hit is not None and isinstance(evidence, dict)
                and (not security or evidence.get("kind") in ("ast", "call_chain"))
                and evidence == hit.finding["evidence"] and c["snippet"] == hit.finding["snippet"])
    score = c.get("confidence")
    confident = type(score) in (int, float) and (0.85 if security else 0.70) <= score <= 1
    release = hit is not None and all(c.get(k) == hit.finding[k] and c[k].strip() for k in ("fix", "test"))
    gates = dict(format=valid, evidence=grounded, confidence=confident, release=release)
    reasons = {
        "format": "字段、规则或严重程度不符合约定",
        "evidence": "无法从变更原文复核片段、位置和证据",
        "confidence": "置信度无效或低于发布阈值",
        "release": ("请定位 try 内各调用并逐项补充异常测试" if hit and hit.deferred
                    else "请提供与此处代码一致的修复建议和验证用例"),
    }
    return {"passed": all(gates.values()), "gates": gates,
            "reason": "，".join(reasons[k] for k, passed in gates.items() if not passed)}


def refine(parsed: dict, candidate: dict, reason: str, skills: dict) -> dict:
    # 退回原因是说明性数据，所有补充内容都从原始片段重新定位。
    hit = _lookup(parsed, candidate, skills, blind=True)
    return deepcopy(hit.finding) if hit else dict(candidate)
