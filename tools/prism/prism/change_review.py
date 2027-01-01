"""Check visible changes on either side of a diff without importing the target project."""
import ast
import hashlib
import re

from . import config_review, java_review
from .checks import context_block, tree_for


RULES = {
    **config_review.RULES,
    "CHG001": "删除回归测试，需确认替代覆盖",
    "CHG002": "变更中保留了完整的合并冲突标记",
    "CHG003": "新增浏览器工具生成的页面快照",
}
SEVERITY = {**config_review.SEVERITY, "CHG001": "medium", "CHG002": "medium", "CHG003": "low"}
_SNAPSHOT = re.compile(r"(?:^|/)\.playwright-cli/page-\d{4}-\d\d-\d\dT[\d:.-]+Z?\.ya?ml$")
_TEST = re.compile(r"(?:^|/)(?:tests?|test_[^/]+|[^/]+_test)\.py$")
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def is_env(path):
    return config_review.supports(path) and path.rsplit("/", 1)[-1] != ".gitignore"


def _artifact(path):
    if _SNAPSHOT.search(path):
        return "浏览器工具页面快照"
    if path.endswith((".pyc", ".pyo")) or "__pycache__" in path.split("/"):
        return "Python 字节码缓存"
    if re.search(r"(?:^|/|_)check_result\.txt$", path):
        return "可能由检查工具生成的结果文件"
    return None


def needs_review(parsed):
    for file in parsed["files"]:
        path = file["path"]
        if file["added"] and (config_review.supports(path) or _SNAPSHOT.search(path)):
            return True
        if file["removed"] and _TEST.search(path) and not is_env(path):
            return True
        if file["change"] == "deleted" and _artifact(path):
            return True
        if any(line.startswith("<<<<<<< ") for h in file["hunks"] for line in h["lines"]):
            return True
    return False


def _finding(file, rule, line, column, snippet, detail, fix, test, side="new", kind="line"):
    path = file["path"]
    if is_env(path):
        snippet = (snippet.split("=", 1)[0].strip() + "=…" if rule.startswith("CFG") else "配置内容已隐藏")
    position = "{}:{}:{}:{}:{}:{}".format(path, side, line, column, rule, snippet)
    return dict(id="f-" + hashlib.sha256(position.encode("utf-8")).hexdigest()[:16],
                path=path, line=line, column=column, snippet=snippet, rule=rule,
                title=RULES[rule], role="reliability", severity=SEVERITY[rule],
                confidence=0.94, evidence=dict(kind=kind, side=side, detail=detail), fix=fix, test=test)


def _conflicts(file):
    # All three markers must be visible together, and at least one marker must be new.
    for block in file["hunks"]:
        start = middle = None
        added = set(block["added"])
        for number, text in enumerate(block["lines"], block["start"]):
            if text.startswith("<<<<<<< "):
                start, middle = number, None
            elif start and text.rstrip() == "=======":
                middle = number
            elif text.startswith(">>>>>>> "):
                if start and middle:
                    anchor = next((n for n in (start, middle, number) if n in added), None)
                    if anchor:
                        yield _finding(
                            file, "CHG002", anchor, 1, block["lines"][anchor - block["start"]],
                            "同一片段第 {}、{}、{} 行组成一组冲突标记。".format(start, middle, number),
                            "核对两侧内容，完成合并后删除标记。若这是刻意保留的样本，请确认用途。",
                            "重新检查合并后的文件，并运行涉及两侧改动的测试。")
                start = middle = None


def _test_defs(tree):
    # Nested helpers inside functions are not independently collected as tests.
    for node in tree.body:
        if isinstance(node, _FUNCTION) and node.name.startswith("test_"):
            yield node
        elif isinstance(node, ast.ClassDef):
            unittest_class = any(getattr(base, "id", getattr(base, "attr", ""))
                                 in ("TestCase", "IsolatedAsyncioTestCase") for base in node.bases)
            if not node.name.startswith("Test") and not unittest_class:
                continue
            for method in node.body:
                if isinstance(method, _FUNCTION) and method.name.startswith("test" if unittest_class else "test_"):
                    yield method


def _added_tests(parsed):
    names = set()
    for file in parsed["files"]:
        if file["added"] and _TEST.search(file["path"]) and not is_env(file["path"]):
            blocks = [context_block(file)] if "python_source" in file else file["hunks"]
            for block in blocks:
                tree = tree_for(block)
                added = set(block["added"])
                if tree:
                    names.update(node.name for node in _test_defs(tree)
                                 if block["start"] + node.lineno - 1 in added)
    return names


def _old_lines(block):
    """Interleave the unchanged lines with deletions using their pre-change numbers."""
    added = set(block["added"])
    unchanged = iter(row for n, row in enumerate(block["lines"], block["start"]) if n not in added)
    deleted = dict(block["deleted"])
    start = block["old_start"]
    length = len(block["lines"]) - len(added) + len(deleted)
    return [deleted[n] if n in deleted else next(unchanged) for n in range(start, start + length)]


def _deleted_tests(file, additions, entry):
    entry["checks"].append("删除的 Python 测试与同批新增测试对照")
    tests, incomplete = [], False
    for block in file["hunks"]:
        if not block["deleted"]:
            continue
        deleted = dict(block["deleted"])
        tree = tree_for({"lines": _old_lines(block)})
        if tree is None:
            incomplete = True
            continue
        for node in _test_defs(tree):
            number = block["old_start"] + node.lineno - 1
            if number in deleted:
                tests.append((number, deleted[number], node.name))
    if incomplete:
        entry["details"].append("部分删除片段不完整或无法解析，请核对原测试文件。")
    absent = [row for row in tests if row[2] not in additions]
    prefix = "删除的文件含" if file["change"] == "deleted" and not incomplete else "在删除行中识别到"
    detail = ("{} {} 个测试定义，其中 {} 个在本次可解析的新增测试中没有同名定义。"
              "请确认是否已改名、迁移或由其他测试覆盖。").format(prefix, len(tests), len(absent))
    entry["details"].append(detail)
    if not absent:
        return []
    line, snippet, _ = absent[0]
    return [_finding(file, "CHG001", line, len(snippet) - len(snippet.lstrip()) + 1,
                     snippet, detail, "核对测试是否已迁移。若相关功能仍保留，请恢复测试或补充等价用例。",
                     "对照删除前后的测试收集清单，在相同环境运行相关场景，确认关键断言仍生效。",
                     side="old", kind="ast")]


def _deletion(file, additions, entry):
    path = file["path"]
    if file["removed"] and _TEST.search(path) and not is_env(path) and not file["binary"]:
        return _deleted_tests(file, additions, entry)
    artifact = _artifact(path) if file["change"] == "deleted" else None
    if artifact:
        entry["checks"].append("生成文件清理与删除范围")
        detail = ("删除了{}，共 {} 行。".format(artifact, file["removed"]) if file["removed"]
                  else "按路径识别为{}，没有可供核对的删除文本。".format(artifact))
        entry["details"].append(detail + "请确认没有脚本或测试依赖此文件。")
    else:
        entry["checks"].append("删除范围")
        entry["details"].append("删除 {} 行，未检查引用关系及删除后的业务行为。".format(file["removed"]))
    return []


def inspect(parsed, java_warnings=(), parsed_blocks=None):
    """Return reviewable items and a per-file account of what the checks could establish."""
    findings, coverage = [], []
    additions = _added_tests(parsed) if any(f["removed"] and _TEST.search(f["path"])
                                            for f in parsed["files"]) else set()
    for file in parsed["files"]:
        path = file["path"]
        entry = dict(path=path, change=file["change"], status="partial", checks=[], details=[])
        coverage.append(entry)
        checks, details = entry["checks"], entry["details"]
        if file["change"] == "deleted" or (not file["added"] and file["removed"]):
            findings.extend(_deletion(file, additions, entry))
            if file["binary"]:
                details.append("二进制内容未解析。")
            continue
        if file["binary"] or not file["hunks"]:
            entry["status"] = "skipped"
            details.append("二进制内容未解析。" if file["binary"] else "仅有文件元数据，未提供可检查的差异段。")
            continue
        checks.append("合并冲突标记")
        findings.extend(_conflicts(file))
        config = config_review.analyze(file)
        if config:
            checks.extend(config["checks"])
            details.extend(config["details"])
            entry["status"] = "partial" if config["partial"] else "checked"
            lines = {i: row for block in file["hunks"]
                     for i, row in enumerate(block["lines"], block["start"])}
            findings.extend(_finding(file, snippet=lines[h["line"]], **h) for h in config["hits"])
        elif path.endswith(".py"):
            checks.append("Python 新增代码语法树与可靠性规则")
            blocks = [h for h in file["hunks"] if h["added"]]
            results = [(parsed_blocks or {}).get((path, h["start"])) for h in blocks]
            full, recovered = results.count("full"), results.count("recovered")
            context = results.count("context")
            entry["python_hunks"] = dict(full=full, recovered=recovered, failed=results.count(None))
            if context:
                entry["python_hunks"]["context"] = context
                details.append("已对照完整文件解析 {} 个片段，仅检查原差异的 {} 行新增代码。该文件不生成自动补丁。".format(
                    context, file["added"]))
            else:
                details.append("新增 {} 行，整段解析 {} / {} 个含新增行的片段。".format(
                    file["added"], full, len(blocks)))
            if recovered:
                details.append("排除边缘旧上下文后，另恢复解析 {} 个片段，保留全部新增行。请对照完整文件复核。".format(recovered))
            if full + context == len(blocks):
                entry["status"] = "checked"
            elif entry["python_hunks"]["failed"]:
                details.append("片段不完整、语法不兼容或过于复杂，请补充上下文后复核。")
            if file["removed"] and _TEST.search(path):
                entry["status"] = "partial"
                findings.extend(_deleted_tests(file, additions, entry))
        elif path.endswith(".java"):
            scopes = [list(java_review.targets(block)) for block in file["hunks"]]
            total = sum(bool(group) for group in scopes)
            checks.append("Java 新增语句筛选")
            details.append("共 {} 个含新增行的片段，{} 个匹配语法检查条件。".format(
                sum(bool(h["added"]) for h in file["hunks"]), total))
            if total:
                checks.extend(dict.fromkeys(name for group in scopes for name in group))
                details.extend(w for w in java_warnings if w.startswith(path + ":") or w.startswith("Java "))
            details.append(java_review.SCOPE)
        elif _SNAPSHOT.search(path) and file["change"] == "added":
            checks.append("生成文件入库")
            details.append("新增浏览器页面快照，需确认是否为项目测试基线。")
            first = next(((i, b["lines"][i - b["start"]]) for b in file["hunks"]
                          for i in b["added"] if b["lines"][i - b["start"]].strip()), None)
            if first:
                findings.append(_finding(file, "CHG003", first[0], 1, first[1],
                    "新增文件符合浏览器工具自动生成的页面快照路径，可能包含不稳定的页面状态。",
                    "确认快照用途。仅用于本地调试时，从本次提交移出并配置忽略规则。",
                    "在干净工作区重新运行相关测试，确认不依赖本地快照。"))
        else:
            details.append("核对了 {} 行新增文本的冲突标记，未覆盖该文件的业务逻辑。".format(file["added"]))
        # A successful check of additions cannot cover a separate deletion-only hunk.
        deleted_only = [h["deleted"] for h in file["hunks"] if h["deleted"] and not h["added"]]
        if deleted_only:
            first_line, _ = deleted_only[0][0]
            entry["status"] = "partial"
            checks.append("删除范围")
            details.append("另有 {} 个纯删除片段，共删除 {} 行，首处位于原文件第 {} 行。请复核删除后的行为。".format(
                len(deleted_only), sum(map(len, deleted_only)), first_line))
    return findings, coverage
