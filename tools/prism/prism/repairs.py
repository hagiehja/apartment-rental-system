"""仅为可精确定位的新增 HTTP 调用生成内存补丁。"""

from collections import Counter, defaultdict
from copy import deepcopy
from itertools import groupby

from .checks import column, inspect_changes, tree_for
from .diffing import NO_NEWLINE, parse_diff


def _edit(hit):
    """返回原始片段内的行、字符起止位置与替换文本。"""
    node, block, rule = hit.node, hit.block, hit.finding["rule"]
    params = {kw.arg: kw.value for kw in node.keywords}
    if rule == "SEC002" or "timeout" in params:
        value = params["verify" if rule == "SEC002" else "timeout"]
        if value.lineno != value.end_lineno:
            return None
        row = value.lineno
        start = column(block, row, value.col_offset)
        end = column(block, row, value.end_col_offset)
        replacement = "True" if rule == "SEC002" else "5"
    else:
        # 在最后一个实参后插入，保留末尾逗号、注释与原换行方式。
        values = node.args + list(params.values())
        if not values:
            return None
        last = max(values, key=lambda arg: (arg.end_lineno, arg.end_col_offset))
        row = last.end_lineno
        end = column(block, row, last.end_col_offset)
        closing = column(block, node.end_lineno, node.end_col_offset) - 1
        if row == node.end_lineno and end > closing:
            return None
        # AST 不计入实参外的分组括号。只检查实参末尾到调用右括号之间的分隔符。
        for number in range(row, node.end_lineno + 1):
            line = block["lines"][number - 1]
            left = end if number == last.end_lineno else 0
            right = closing if number == node.end_lineno else len(line)
            suffix = line[left:right].partition("#")[0]
            if any(c not in " \t),\\" for c in suffix):
                return None
            if ")" in suffix:
                row, end = number, left + suffix.rfind(")") + 1
        start = end
        replacement = ", timeout=5"
    if block["start"] + row - 1 not in block["added"]:
        return None
    return row - 1, start, end, replacement


def _render(block, edits):
    """输出原、新两侧行数相等的 unified hunk，兼容文件末尾无换行的情况。"""
    original = block["lines"]
    changed = original[:]
    for row, start, end, replacement in sorted(edits, reverse=True):
        line = changed[row]
        changed[row] = line[:start] + replacement + line[end:]
    start, size = block["start"], len(original)
    out = ["@@ -{0},{1} +{0},{1} @@".format(start, size)]
    for differs, group in groupby(range(size), key=lambda i: original[i] != changed[i]):
        rows = list(group)
        versions = [("-", original), ("+", changed)] if differs else [(" ", original)]
        for sign, lines in versions:
            for i in rows:
                out.append(sign + lines[i])
                if block["no_newline"] and i == size - 1:
                    out.append(NO_NEWLINE)
    return out


def _patch(parsed, edits):
    out = []
    for file in parsed["files"]:
        path = file["path"]
        if path not in edits:
            continue
        out.extend(["--- a/" + path, "+++ b/" + path])
        for block in file["hunks"]:
            changes = edits[path].get(block["start"])
            if changes:
                out.extend(_render(block, changes))
    return "\n".join(out) + "\n"


def _location(hit):
    finding = hit.finding
    return finding["path"], finding["line"], finding["rule"]


def _verify(parsed, patch, expected, skills):
    """从最终补丁重新取出变更后内容，保留原 PR 的上下文与新增行范围复扫。"""
    try:
        reparsed = parse_diff(patch)
    except ValueError:
        return False
    updated = deepcopy(dict(parsed))
    targets = {(f["path"], h["start"]): h for f in updated["files"] for h in f["hunks"]}
    for file in reparsed["files"]:
        for block in file["hunks"]:
            original = targets.get((file["path"], block["start"]))
            if not original or len(block["lines"]) != len(original["lines"]) or tree_for(block) is None:
                return False
            original["lines"] = block["lines"]
    after = Counter(_location(hit) for hit in inspect_changes(updated, skills))
    return after == +expected


def _empty(summary):
    return {"patch": "", "verified": False, "fixed": [], "summary": summary}


def repair(parsed: dict, findings: list, skills: dict) -> dict:
    if not findings:
        return _empty("没有需要生成补丁的审查发现。")
    chosen = {f["id"]: f for f in findings if isinstance(f, dict) and isinstance(f.get("id"), str)}
    edits = defaultdict(lambda: defaultdict(list))
    expected, fixed = Counter(), []
    for hit in inspect_changes(parsed, skills):
        expected[_location(hit)] += 1
        finding = hit.finding
        selected = chosen.get(finding["id"])
        if hit.needs_context or not selected or finding["rule"] not in ("SEC002", "REL001"):
            continue
        if any(selected.get(k) != v for k, v in finding.items()):
            continue
        edit = _edit(hit)
        if edit is not None:
            edits[finding["path"]][hit.block["start"]].append(edit)
            fixed.append(finding["id"])
            expected[_location(hit)] -= 1
    if not fixed:
        return _empty("这些发现需要人工判断，请按相应的修复建议和测试方案处理。")
    patch = _patch(parsed, edits)
    if not _verify(parsed, patch, expected, skills):
        return _empty("补丁重新解析或语法树复扫未通过，已撤回补丁，请人工处理。")
    remaining = len(findings) - len(fixed)
    summary = "内存复扫确认已消除 {} 项发现，未执行项目测试。".format(len(fixed))
    if remaining:
        summary += "另有 {} 项需人工处理。".format(remaining)
    return {"patch": patch, "verified": True, "fixed": fixed, "summary": summary}
