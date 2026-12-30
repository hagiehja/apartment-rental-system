"""解析 unified diff，分别保留变更后片段与带原行号的删除内容。"""

import re

from . import config_review


MAX_BYTES = 1024 * 1024
MAX_FILES = 128
MAX_HUNKS = 512
HUNK = re.compile(r"@@ -([0-9]{1,9})(?:,([0-9]{1,9}))? \+([0-9]{1,9})(?:,([0-9]{1,9}))? @@(?: .*)?")
NO_NEWLINE = r"\ No newline at end of file"
DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.I)
METADATA = ("index ", "new file mode ", "deleted file mode ", "old mode ", "new mode ",
            "similarity index ", "dissimilarity index ", "rename from ", "rename to ",
            "copy from ", "copy to ")


def _decode_path(raw):
    """Git 默认将非 ASCII 文件名写成双引号中的 UTF-8 八进制字节。"""
    if not raw.startswith('"'):
        return raw
    if len(raw) < 2 or not raw.endswith('"'):
        raise ValueError("Git 路径缺少结束引号")
    encoded = bytearray()
    i = 1
    while i < len(raw) - 1:
        if raw[i] == "\\":
            digits = raw[i + 1:i + 4]
            if not re.fullmatch("[0-3][0-7][0-7]", digits):
                raise ValueError("路径中含不支持的转义字符")
            encoded.append(int(digits, 8))
            i += 4
        else:
            encoded.extend(raw[i].encode("utf-8"))
            i += 1
    return encoded.decode("utf-8")


def _path(raw, prefix="", allow_null=False):
    raw = _decode_path(raw.split("\t", 1)[0])
    if allow_null and raw == "/dev/null":
        return None
    if prefix and raw.startswith(prefix):
        raw = raw[len(prefix):]
    if (len(raw) > 1024 or any(c in '<>:"\\|?*' or ord(c) < 32 or ord(c) == 127 for c in raw)
            or any(not part or part.endswith((".", " ")) or part.casefold() == ".git"
                   or DEVICE.fullmatch(part) for part in raw.split("/"))):
        raise ValueError("文件路径必须是安全的仓库相对路径")
    return raw


def _git_paths(header):
    if header.startswith('"'):
        end = header.find('" ', 1)
        if end < 0:
            raise ValueError("无效的 Git 路径")
        old, new = header[:end + 1], header[end + 2:]
    else:
        # 未加引号的路径可能有空格。Git 默认用 b/ 标记第二个路径。
        middle = len(header) // 2
        if header.startswith("a/") and header[middle:] == " b/" + header[2:middle]:
            end = middle
        else:
            end = header.find(" b/")
        if end < 0:
            end = header.find(' "b/')
        if end < 0:
            end = header.find(" ")
        if end < 0:
            raise ValueError("Git 差异缺少文件路径")
        old, new = header[:end], header[end + 1:]
    return _path(old, "a/"), _path(new, "b/")


def _hunk(rows, pos, previous):
    match = HUNK.fullmatch(rows[pos])
    if not match:
        raise ValueError("无效的 @@ 差异范围")
    old, n_old, new, n_new = [int(x) if x is not None else 1 for x in match.groups()]
    if (n_new and new == 0) or (n_old and old == 0):
        raise ValueError("非空差异的行号必须从 1 开始")
    # 长度为零时，起点表示前一行的行号。
    starts = (old + (not n_old), new + (not n_new))
    if any(start < last for start, last in zip(starts, previous)):
        raise ValueError("同一文件的差异段重叠或顺序错误")
    end = (starts[0] + n_old, starts[1] + n_new)
    block = {"start": starts[1], "old_start": starts[0], "lines": [], "added": [],
             "deleted": [], "no_newline": False}
    pos += 1
    removed = 0
    while n_old or n_new:
        if pos >= len(rows) or not rows[pos] or rows[pos][0] not in " +-":
            raise ValueError("差异段行数不足或缺少行前缀")
        sign, line = rows[pos][0], rows[pos][1:]
        pos += 1
        if sign != "+":
            if sign == "-":
                block["deleted"].append([end[0] - n_old, line])
            n_old -= 1
        if sign != "-":
            if block["no_newline"]:
                raise ValueError("文件末行标记后仍有内容")
            n_new -= 1
            if sign == "+":
                block["added"].append(new + len(block["lines"]))
            block["lines"].append(line)
        else:
            removed += 1
        if n_new < 0 or n_old < 0:
            raise ValueError("差异段行数超过声明范围")
        if pos < len(rows) and rows[pos] == NO_NEWLINE:
            if sign != "-":
                block["no_newline"] = True
            pos += 1
    if not block["added"] and not removed:
        raise ValueError("差异段没有新增或删除")
    return block, removed, end, pos


def parse_diff(text: str) -> dict:
    if not isinstance(text, str) or not text or "\x00" in text:
        raise ValueError("需要非空的 UTF-8 文本差异")
    if len(text) > MAX_BYTES or len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("差异超过 1 MiB 限制")
    rows = text.lstrip("\ufeff").replace("\r\n", "\n").split("\n")
    files, warnings, seen = [], [], set()
    pos = count = 0
    while pos < len(rows):
        if not rows[pos]:
            pos += 1
            continue
        if len(files) >= MAX_FILES:
            raise ValueError("差异超过 128 个文件")
        git = rows[pos].startswith("diff --git ")
        metadata = False
        binary = False
        mode = None
        if git:
            old, new = _git_paths(rows[pos][11:])
            pos += 1
            while pos < len(rows) and rows[pos].startswith(METADATA):
                row = rows[pos]
                if row.startswith(("rename ", "copy ")):
                    _path(row.split(" ", 2)[-1])
                if row.startswith("deleted file mode "):
                    mode = "deleted"
                elif row.startswith("new file mode "):
                    mode = "added"
                elif row.startswith("rename from "):
                    mode = "renamed"
                elif row.startswith("copy from "):
                    mode = "copied"
                metadata = True
                pos += 1
            if pos < len(rows) and rows[pos].startswith(("Binary files ", "GIT binary patch")):
                binary = True
                pos += 1
                while pos < len(rows) and not rows[pos].startswith(("diff --git ", "--- ")):
                    pos += 1
        has_headers = not binary and pos < len(rows) and rows[pos].startswith("--- ")
        if has_headers:
            if pos + 1 >= len(rows) or not rows[pos + 1].startswith("+++ "):
                raise ValueError("缺少 +++ 文件路径")
            old_header = _path(rows[pos][4:], "a/", True)
            new_header = _path(rows[pos + 1][4:], "b/", True)
            if git and ((old_header and old_header != old) or (new_header and new_header != new)):
                raise ValueError("Git 和统一差异文件名不一致")
            old, new = old_header, new_header
            if ((mode == "added" and old is not None) or (mode == "deleted" and new is not None)
                    or (mode in ("renamed", "copied") and (not old or not new))):
                raise ValueError("Git 文件操作与差异中的新旧路径不一致")
            if old is None or new is None:
                mode = "added" if old is None else "deleted"
            pos += 2
        elif not git:
            raise ValueError("需要带文件路径的统一差异（--- / +++ 或 diff --git）")
        path = new or old
        if not path or path in seen:
            raise ValueError("差异的目标路径缺失或重复")
        seen.add(path)
        file = {"path": path, "added": 0, "removed": 0, "hunks": [], "binary": binary}
        previous = (1, 1)
        while not binary and pos < len(rows) and rows[pos].startswith("@@"):
            count += 1
            if count > MAX_HUNKS:
                raise ValueError("差异超过 512 个差异段")
            if file["hunks"] and file["hunks"][-1]["no_newline"]:
                raise ValueError("文件末行标记后仍有差异段")
            block, removed, previous, pos = _hunk(rows, pos, previous)
            has_context = len(block["lines"]) != len(block["added"])
            if (mode == "added" and (removed or has_context)) or (mode == "deleted" and block["lines"]):
                raise ValueError("新增或删除文件的差异内容与路径不符")
            file["added"] += len(block["added"])
            file["removed"] += removed
            file["hunks"].append(block)
        if not mode and old != new:
            mode = "renamed"
        file["change"] = mode or ("binary" if binary else "modified" if file["hunks"] else "metadata")
        if binary:
            warnings.append(path + " 为二进制文件，未执行静态审查")
        elif not file["hunks"]:
            if has_headers or not metadata:
                raise ValueError("文件缺少 @@ 差异范围")
            warnings.append(path + " 只有元数据，未提供可分析的文本")
        elif file["added"] and not path.endswith((".py", ".java")) and not config_review.supports(path):
            warnings.append(path + " 仅检查文本变更，未覆盖该文件的业务逻辑。")
        files.append(file)
    if not files:
        raise ValueError("差异中没有文件")
    return {"files": files, "added": sum(f["added"] for f in files),
            "removed": sum(f["removed"] for f in files), "warnings": warnings}
