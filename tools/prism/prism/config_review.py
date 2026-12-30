"""按差异段检查配置。只返回行号和数量，环境变量值留在原始输入中。"""
import re


RULES = {
    "CFG001": "Git 忽略目录规则重复",
    "CFG002": "环境变量重复赋值",
    "CFG003": "环境变量中的端口超出范围",
}
SEVERITY = {"CFG001": "low", "CFG002": "medium", "CFG003": "medium"}
_DIRECTORY = re.compile(r"(?:\*\*/)?([\w.-]+)/ *")
_ASSIGN = re.compile(r"[ \t]*(?:export[ \t]+)?([A-Za-z_][A-Za-z_0-9]*)[ \t]*=[ \t]*")
_DECIMAL = re.compile(r"[+-]?[0-9]+")


def supports(path):
    name = path.rsplit("/", 1)[-1]
    return name == ".gitignore" or name.startswith(".env.") or name.endswith(".env")


def _duplicates(groups, added, rule):
    # 优先保留原有行。如果全部为新增，保留第一行。每个重复的新增位置只报告一次。
    for group in groups.values():
        if len(group) < 2:
            continue
        keep = next((line for line, _ in group if line not in added), group[0][0])
        for line, column in group:
            if line == keep or line not in added:
                continue
            if rule == "CFG001":
                detail = ("第 {} 行和第 {} 行匹配相同的目录。单个目录名后接斜杠已覆盖各级子目录，"
                          "前置 **/ 不会扩大匹配范围。").format(keep, line)
                fix = "保留第 {} 行，移除第 {} 行多余的目录规则。".format(keep, line)
                test = "用 git check-ignore --no-index 对照修改前后根目录、嵌套目录和相近名称的匹配结果。"
            else:
                detail = "第 {} 行和第 {} 行为同一个环境变量赋值，读取结果可能依赖加载顺序。".format(keep, line)
                fix = "核对目标环境后合并同名配置，每个变量只保留一次赋值。"
                test = "用示例配置加载应用，确认该变量只出现一次且实际配置符合预期。"
            yield dict(rule=rule, line=line, column=column, detail=detail, fix=fix, test=test)


def _ignore(file):
    hits = []
    count = patterns = 0
    for block in file["hunks"]:
        added = set(block["added"])
        groups = {}
        for line, text in enumerate(block["lines"], block["start"]):
            if line in added and text.strip() and not text.startswith("#"):
                patterns += 1
            if text.startswith("!"):
                hits.extend(_duplicates(groups, added, "CFG001"))
                groups.clear()
                continue
            match = _DIRECTORY.fullmatch(text)
            if match and match[1] not in (".", ".."):
                groups.setdefault(match[1], []).append((line, 1))
                count += line in added
        hits.extend(_duplicates(groups, added, "CFG001"))
    detail = "核对了 {} 条新增的简单目录规则，发现 {} 条重复。仅比较同一差异段中未被反向规则隔开的目录。"
    details = [detail.format(count, len(hits))]
    if patterns > count:
        details.append("另有 {} 条文件模式、复杂路径或反向规则，未判断它们之间是否等价。".format(patterns - count))
    return dict(hits=hits, checks=[RULES["CFG001"]], details=details, partial=bool(patterns and not count))


def _closing_quote(text, quote):
    escaped = False
    for index, char in enumerate(text):
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == quote:
            return index
    return -1


def _out_of_range(value):
    # 对长数字也只比较有效位数和字典序，避免转换任意长度的整数。
    digits = value.lstrip("+-0")
    return bool(digits) and (value.startswith("-") or len(digits) > 5
                             or (len(digits) == 5 and digits > "65535"))


def _possible_continuation(block):
    # A closing quote with no visible opener can end a multiline value whose
    # beginning is hidden before this hunk. Never report its contents as keys.
    if block["start"] == 1:
        return False
    for text in block["lines"]:
        if text.lstrip().startswith("#") or _ASSIGN.match(text):
            continue
        if any(text.count(mark) % 2 and re.search(mark + r"\s*(?:#.*)?$", text) for mark in ("'", '"')):
            return True
    return False


def _env(file):
    hits = []
    count = ports = 0
    partial = False
    quote = None
    for block in file["hunks"]:
        if not quote and _possible_continuation(block):
            partial = True
            continue
        added = set(block["added"])
        groups = {}
        for line, text in enumerate(block["lines"], block["start"]):
            if quote:
                if _closing_quote(text, quote) >= 0:
                    quote = None
                continue
            match = _ASSIGN.match(text)
            if not match:
                if line in added and text.strip() and not text.lstrip().startswith("#"):
                    partial = True
                continue
            key, column = match[1], match.start(1) + 1
            groups.setdefault(key, []).append((line, column))
            count += line in added
            value = text[match.end():]
            if value.startswith(("'", '"')):
                closing = _closing_quote(value[1:], value[0])
                if closing < 0:
                    quote = value[0]
                    partial = True
                    continue
                suffix = value[closing + 2:].strip()
                if suffix and not suffix.startswith("#"):
                    continue
                value = value[1:closing + 1]
            else:
                # 未加引号且紧接 # 的文本在不同加载器中含义不一。
                before, marker, _ = value.partition("#")
                if marker and not before.endswith((" ", "\t")):
                    continue
                value = before.rstrip()
            if line not in added or not (key == "PORT" or key.endswith("_PORT")):
                continue
            if not _DECIMAL.fullmatch(value):
                continue
            ports += 1
            if _out_of_range(value):
                hits.append(dict(rule="CFG003", line=line, column=column,
                                 detail="第 {} 行的十进制端口数值超出 0 到 65535 的范围。".format(line),
                                 fix="改为可用的端口号。仅在应用支持自动分配时使用 0。",
                                 test="使用该配置启动测试实例，验证端口绑定和连接均成功。"))
        hits.extend(_duplicates(groups, added, "CFG002"))
    details = ["核对了 {} 项新增赋值和 {} 个显式十进制端口。仅在同一差异段内比较变量名。".format(count, ports)]
    if partial:
        details.append("存在跨行或未识别的配置，请人工核对该部分。")
    return dict(hits=hits, checks=[RULES["CFG002"], RULES["CFG003"]], details=details, partial=partial)


def analyze(file):
    if not file["added"] or not supports(file["path"]):
        return None
    result = _ignore(file) if file["path"].rsplit("/", 1)[-1] == ".gitignore" else _env(file)
    result["hits"].sort(key=lambda h: (h["line"], h["column"], h["rule"]))
    return result
