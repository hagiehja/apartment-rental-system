"""审查新增 Python 语法节点。输入始终作为数据，不导入、不执行。"""

import ast
import hashlib
import io
import re
import textwrap
import tokenize
from dataclasses import dataclass

from . import config_review


RULES = {
    "SEC001": "动态执行 Python 表达式或语句",
    "SEC002": "HTTP 请求关闭 TLS 证书校验",
    "REL001": "HTTP 请求缺少超时限制",
    "REL002": "函数使用可变默认参数",
    "REL003": "宽泛异常被静默忽略",
    "REL004": "异步函数阻塞事件循环",
}

SKILLS = {
    "httpx_tls": {"action": "enable", "rule": "SEC002",
                  "description": "检查 httpx 模块请求中显式关闭证书校验的参数"},
    "factory_defaults": {"action": "enable", "rule": "REL002",
                         "description": "检查函数默认值中的 list、dict 和 set 构造调用"},
    "bare_sleep": {"action": "enable", "rule": "REL004",
                   "description": "跟踪从 time 导入的 sleep 和别名"},
    "loopback_timeout": {"action": "suppress", "rule": "REL001",
                         "description": "将常量 localhost 和 127.0.0.1 URL 视为本机超时例外"},
    "literal_eval": {"action": "suppress", "rule": "SEC001",
                     "description": "仅忽略单个短常量字符串且内容是纯字面量的 eval 调用"},
}

GUIDANCE = {
    "SEC001": ("改用明确的数据格式和解析器，限制可接受的字段与类型。",
               "分别提交合法数据与不属于数据格式的表达式，确认后者被拒绝。"),
    "SEC002": ("恢复证书校验，内部服务可显式配置受信任的 CA。",
               "使用测试证书验证合法连接成功，过期或不受信任的证书被拒绝。"),
    "REL001": ("根据依赖的响应预算设置连接和读取超时，并处理超时异常。",
               "让模拟服务延迟响应，检查请求按预算超时且上层能收到失败结果。"),
    "REL002": ("默认传入 None，在函数体内为每次调用创建独立容器。",
               "连续两次省略该参数调用函数，检查第二次调用无法看到第一次写入的数据。"),
    "REL003": ("只捕获可恢复的具体异常，记录失败原因或继续向上抛出。",
               "触发被捕获的异常，确认调用方能识别失败且有诊断信息。"),
    "REL004": ("在协程中使用 await asyncio.sleep(...)，让出事件循环。",
               "并发运行等待任务与心跳协程，确认等待期间心跳仍能按时执行。"),
}

METHODS = {"get", "post", "put", "patch", "head", "delete", "options", "request"}
LOOPBACK = re.compile(r"https?://(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?(?:[/?#][^\s\\]*)?", re.I | re.ASCII)


def _parse_source(block):
    source = "\n".join(block["lines"])
    if block.get("whole_file"):
        return source[1:] if source.startswith("\ufeff") else source
    return textwrap.dedent(source)


def tree_for(block):
    """只解析完整可见的语法结构。边界缺失或过于复杂时显式报告未覆盖。"""
    lines = block["lines"]
    if not lines:
        return None
    if len(lines) > 10000 or any(len(line) > 8192 for line in lines):
        return None
    source = _parse_source(block)
    if len(source) > 262144:
        return None
    try:
        # 按逻辑行限制复杂度，同时覆盖括号内换行和反斜杠续行。
        if len(source) > 512:
            count = 0
            for token in tokenize.generate_tokens(io.StringIO(source).readline):
                if token.type == tokenize.NEWLINE:
                    count = 0
                elif token.type not in (tokenize.NL, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT):
                    count += 1
                    if count > 512 or (token.type == tokenize.NUMBER and len(token.string) > 1024):
                        return None
        tree = ast.parse(source)
        stack = [(tree, 0)]
        while stack:
            node, depth = stack.pop()
            if depth > 100:
                return None
            stack.extend((child, depth + 1) for child in ast.iter_child_nodes(node))
        return tree
    except (SyntaxError, ValueError, RecursionError, MemoryError, OverflowError, tokenize.TokenError):
        return None


def _edge_row(row, open_assignment=False):
    """不把词法错误、悬空赋值或未配对的边界当作普通上下文。"""
    last = None
    try:
        for token in tokenize.generate_tokens(io.StringIO(row.strip()).readline):
            if token.type == tokenize.ERRORTOKEN or token.string == "!":
                return False
            if token.type not in (tokenize.COMMENT, tokenize.ENDMARKER, tokenize.NL, tokenize.NEWLINE):
                last = token.string
    except tokenize.TokenError as exc:
        return open_assignment and exc.args[0] == "EOF in multi-line statement"
    except SyntaxError:
        return False
    return not open_assignment and last not in ("=", ".", ":=")


def _context_prefix(lines, cut):
    """只跨过旧代码明确退缩进的位置，不在括号或续行中间切开。"""
    first = next((row for row in lines[cut:] if row.strip()), "")
    margin = first[:len(first) - len(first.lstrip())]
    removed = [row for row in lines[:cut] if row.strip()]
    if not first or not removed or not all(row.startswith(margin + " ") for row in removed):
        return False
    return all(_edge_row(row) and not re.match(r"(?:from|import)\b|\w+\s*(?:=|:\s*\w)", row.lstrip())
               for row in removed)


def _context_suffix(lines, stop):
    """只排除末尾无主体的语句头、孤立分支或尚未闭合的赋值。"""
    tail = [row.strip() for row in lines[stop:] if row.strip() and not row.lstrip().startswith("#")]
    if not tail:
        return False
    if re.match(r"(?:except|finally|else|elif)\b.*:\s*(?:#.*)?$", tail[0]):
        return all(_edge_row(row) for row in tail)
    if len(tail) != 1:
        return False
    if re.match(r"(?:async\s+)?(?:def|class|if|try|for|while|with|match|case)\b.*:\s*(?:#.*)?$", tail[0]):
        return _edge_row(tail[0])
    if re.match(r"\w+\s*=\s*[\[({]", tail[0]):
        return _edge_row(tail[0], open_assignment=True)
    return False


def review_tree(block):
    """整段优先。仅对短片段尝试去掉两端各至多三行上下文，绝不删新增行。"""
    tree = tree_for(block)
    lines, added = block["lines"], block["added"]
    if tree is not None or block.get("whole_file") or not added or len(lines) > 160 or sum(map(len, lines)) > 16384:
        return tree, block
    if any('"""' in row or "'''" in row or row.endswith("\\") or "\t" in row for row in lines):
        return None, block
    start = block["start"]
    left = [0]
    right = [len(lines)]
    if start > 1:
        left += [n for n in range(1, min(3, min(added) - start) + 1) if _context_prefix(lines, n)]
    if not block.get("no_newline"):
        right += [n for n in range(max(len(lines) - 3, max(added) - start + 1), len(lines))
                  if _context_suffix(lines, n)]
    # 多种切法可用时保留最多的原文。裁剪视图与原始差异分开，行号始终按新文件计。
    pairs = sorted(((i, j) for i in left for j in right if i or j < len(lines)), key=lambda ij: ij[0] - ij[1])
    for i, j in pairs:
        view = dict(block, lines=lines[i:j], start=start + i)
        tree = tree_for(view)
        if tree is not None:
            return tree, view
    return None, block


def context_block(file):
    """对照每一个原始新侧片段。语法树可读完整文件，证据锚点仍仅限原新增行。"""
    text = file["python_source"].replace("\r\n", "\n")
    lines = text.split("\n")
    if text.endswith("\n"):
        lines.pop()
    if "\x00" in text or "\r" in text or not lines:
        raise ValueError("{} 必须是有效的 UTF-8 源文件。".format(file["path"]))
    added = []
    for hunk in file["hunks"]:
        start = hunk["start"] - 1
        part = hunk["lines"]
        end = start + len(part)
        if part and (start < 0 or lines[start:end] != part or
                     bool(hunk.get("no_newline")) != (end == len(lines) and not text.endswith("\n"))):
            raise ValueError("{} 与原差异的内容或行号不一致，请核对原提交。".format(file["path"]))
        added.extend(hunk["added"])
    return dict(start=1, lines=lines, added=added, no_newline=not text.endswith("\n"), whole_file=True)


def _literal_only(call):
    if len(call.args) != 1 or call.keywords:
        return False
    arg = call.args[0]
    if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str) or len(arg.value) > 256:
        return False
    try:
        expression = ast.parse(arg.value.strip(), mode="eval")
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        return False
    allowed = (ast.Expression, ast.Constant, ast.List, ast.Tuple, ast.Set, ast.Dict, ast.Load)
    return all(isinstance(node, allowed) and not (isinstance(node, ast.Dict) and None in node.keys)
               for node in ast.walk(expression))


def _is_loopback(call, method, keywords):
    offset = 1 if method == "request" else 0
    arg = keywords.get("url")
    if arg is None and len(call.args) > offset:
        arg = call.args[offset]
    return isinstance(arg, ast.Constant) and isinstance(arg.value, str) and LOOPBACK.fullmatch(arg.value)


def dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return dotted(node.value) + "." + node.attr
    return ""


def column(block, lineno, byte_offset, source_lines=None):
    """AST 列偏移按 UTF-8 字节计数，恢复原片段中的字符位置。"""
    original = block["lines"][lineno - 1]
    if source_lines is None:
        source_lines = _parse_source(block).split("\n")
    source_line = source_lines[lineno - 1]
    return len(original) - len(source_line) + len(source_line.encode("utf-8")[:byte_offset].decode("utf-8"))


@dataclass
class Hit:
    finding: dict
    block: dict
    node: ast.AST
    deferred: bool = False
    needs_context: bool = False


class Inspector(ast.NodeVisitor):
    def __init__(self, path, skills, detailed):
        self.path = path
        self.detailed = detailed
        self.skills = {key for key, config in SKILLS.items() if key in skills.get(config["action"], ())}
        self.aliases = {}
        self.in_async = False
        self.hits = []

    def inspect(self, original):
        tree, block = review_tree(original)
        self.partial = block is not original
        if tree is not None:
            self.block = block
            self.source_lines = _parse_source(block).split("\n")
            self.added = set(block["added"])
            self.start = block["start"] - 1
            aliases = self.aliases
            if self.partial:
                self.aliases = aliases.copy()
            self.visit(tree)
            if self.partial:
                # 不从局部视图推断后续导入，但不能忘记已观察到的同名变量或别名变化。
                for key, value in self.aliases.items():
                    if value != aliases.get(key, key):
                        aliases[key] = ""
            self.aliases = aliases
        return tree is not None

    def resolve(self, node):
        root, dot, tail = dotted(node).partition(".")
        return self.aliases.get(root, root) + dot + tail

    def emit(self, rule, node, detail, extra=None, calls=()):
        line = self.start + node.lineno
        anchor = node
        if line not in self.added:
            if extra is None or self.start + extra.lineno not in self.added:
                return
            line = self.start + extra.lineno
            anchor = extra
        col = 1 + column(self.block, anchor.lineno, anchor.col_offset, self.source_lines)
        snippet = self.block["lines"][line - self.start - 1]
        key = "{}:{}:{}:{}:{}".format(self.path, line, col, rule, snippet)
        security = rule.startswith("SEC")
        fix, test = GUIDANCE[rule]
        if self.partial:
            detail += " 已排除边缘不完整的旧上下文，请对照完整文件复核。"
        if len(calls) > 1:
            test = "分别模拟 {} 抛出异常，确认调用方能识别失败且有诊断信息。".format("、".join(calls))
        self.hits.append(Hit({
            "id": "f-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16],
            "path": self.path, "line": line, "column": col, "snippet": snippet,
            "rule": rule, "role": "security" if security else "reliability", "title": RULES[rule],
            "severity": "high" if security else "medium", "confidence": 0.97 if security else 0.91,
            "evidence": {"kind": "ast", "detail": detail}, "fix": fix, "test": test,
        }, self.block, node, len(calls) > 1))

    def visit_Import(self, node):
        for alias in node.names:
            root = alias.name.split(".")[0]
            self.aliases[alias.asname or root] = alias.name if alias.asname else root

    def visit_ImportFrom(self, node):
        for alias in node.names:
            self.aliases[alias.asname or alias.name] = "." * node.level + (node.module or "") + "." + alias.name

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Store):
            self.aliases[node.id] = ""

    def visit_Assign(self, node):
        self.visit(node.value)
        for target in node.targets:
            self.visit(target)

    def visit_ClassDef(self, node):
        parent = self.aliases
        self.aliases = parent.copy()
        self.generic_visit(node)
        self.aliases = parent
        self.aliases[node.name] = ""

    def visit_FunctionDef(self, node):
        args = node.args
        name = getattr(node, "name", "lambda")
        for default in args.defaults + args.kw_defaults:
            if default is None:
                continue
            mutable = isinstance(default, (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp))
            if (isinstance(default, ast.Call) and "factory_defaults" in self.skills
                    and self.resolve(default.func) in ("list", "dict", "set")):
                mutable = True
            if mutable:
                self.emit("REL002", default, "函数 {} 的默认容器在定义时创建，多次调用会共享该对象。".format(name))
        # 参数默认值与装饰器在定义处求值，函数体在新的作用域内执行。
        self.visit(args)
        if not isinstance(node, ast.Lambda):
            for decorator in node.decorator_list:
                self.visit(decorator)
            if node.returns:
                self.visit(node.returns)
            self.aliases[node.name] = ""
        parent, parent_async = self.aliases, self.in_async
        self.aliases = parent.copy()
        self.in_async = isinstance(node, ast.AsyncFunctionDef)
        for arg in args.posonlyargs + args.args + args.kwonlyargs + [args.vararg, args.kwarg]:
            if arg:
                self.aliases[arg.arg] = ""
        for statement in node.body if isinstance(node.body, list) else [node.body]:
            self.visit(statement)
        self.aliases, self.in_async = parent, parent_async

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef

    def visit_Try(self, node):
        for handler in node.handlers:
            name = self.resolve(handler.type) if handler.type else "裸 except"
            if name not in ("Exception", "BaseException", "裸 except"):
                continue
            if len(handler.body) == 1 and isinstance(handler.body[0], ast.Pass):
                # 裁剪后的最后一行可能只是异常处理的开头，不能据此断言仅有 pass。
                if self.partial and not any(row.strip() and not row.lstrip().startswith("#")
                                            for row in self.block["lines"][handler.end_lineno:]):
                    continue
                calls = []
                for statement in node.body if self.detailed else ():
                    for child in ast.walk(statement):
                        if isinstance(child, ast.Call):
                            target = dotted(child.func)
                            if target and target not in calls and len(calls) < 4:
                                calls.append(target)
                self.emit("REL003", handler, "{} 处理分支只有 pass，无法观察失败。".format(name),
                          handler.body[0], calls)
        self.generic_visit(node)

    def visit_Call(self, node):
        target = self.resolve(node.func)
        if target in ("eval", "exec", "builtins.eval", "builtins.exec") and node.args:
            if not (target in ("eval", "builtins.eval") and "literal_eval" in self.skills and _literal_only(node)):
                self.emit("SEC001", node, "检测到 {} 调用，首个实参会被当作 Python 代码处理。".format(target),
                          node.args[0])
        if self.in_async and target == "time.sleep":
            if isinstance(node.func, ast.Attribute) or "bare_sleep" in self.skills:
                self.emit("REL004", node, "异步函数内直接调用 time.sleep，等待期间当前线程被阻塞。")
        module, _, method = target.rpartition(".")
        if method in METHODS and (module == "requests" or (module == "httpx" and "httpx_tls" in self.skills)):
            keywords = {k.arg: k.value for k in node.keywords}
            verify = keywords.get("verify")
            if isinstance(verify, ast.Constant) and verify.value is False:
                self.emit("SEC002", node, "{} 的关键字实参 verify 为布尔常量 False。".format(target), verify)
            timeout = keywords.get("timeout")
            unlimited = isinstance(timeout, ast.Constant) and timeout.value is None
            missing = timeout is None and None not in keywords
            if module == "requests" and (unlimited or missing):
                if not ("loopback_timeout" in self.skills and _is_loopback(node, method, keywords)):
                    reason = "显式设置 timeout=None" if unlimited else "没有传入 timeout 参数"
                    self.emit("REL001", node, "{} {}。".format(target, reason), timeout)
        self.generic_visit(node)


def inspect_changes(parsed, skills, detailed=True, parsed_blocks=None):
    for file in parsed["files"]:
        if not file["path"].endswith(".py") or not file["added"] or config_review.supports(file["path"]):
            continue
        inspector = Inspector(file["path"], skills, detailed)
        if "python_source" in file:
            # 补充文件并不是原始差异，不能将其直接用作整段补丁。
            if not inspector.inspect(context_block(file)) or inspector.partial:
                raise ValueError("无法解析补全文件，请核对完整源码。")
            if parsed_blocks is not None:
                for block in file["hunks"]:
                    if block["added"]:
                        parsed_blocks[(file["path"], block["start"])] = "context"
            for hit in inspector.hits:
                hit.needs_context = True
                yield hit
            continue
        needs_context = False
        for block in file["hunks"]:
            if block["lines"]:
                valid = inspector.inspect(block)
                needs_context |= not valid or inspector.partial
                if valid and block["added"] and parsed_blocks is not None:
                    parsed_blocks[(file["path"], block["start"])] = "recovered" if inspector.partial else "full"
        for hit in inspector.hits:
            hit.needs_context = needs_context
            yield hit
