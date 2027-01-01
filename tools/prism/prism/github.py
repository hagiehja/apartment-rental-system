"""Read-only, anonymous GitHub.com imports. Remote data never supplies a URL."""
import base64
import hashlib
import http.client
import json
import re
from datetime import datetime
from typing import NamedTuple, Tuple
from urllib.parse import quote

from . import config_review
from .database import Conflict
from .diffing import MAX_BYTES, MAX_FILES, _git_paths, _path, parse_diff


_REPO = re.compile(r"(?:https://github\.com/)?([a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?)/"
                   r"([a-z0-9_.-]{1,104})/?", re.IGNORECASE | re.ASCII)
_SHA = re.compile("[0-9a-f]{40}")
_NUMBER = re.compile("[1-9][0-9]{0,11}")
_BAD_REPLY = "GitHub 返回的仓库数据不完整，请重新同步。"
_PAGE = 20
_LARGE_LIMIT = 8 * MAX_BYTES
_MAX_INDEX = 2000
CONTEXT_LIMIT = 256 * 1024


class GitHubError(RuntimeError):
    """Present only a known message to the user, never GitHub response text."""
    def __init__(self, message=_BAD_REPLY, status=502):
        self.status = status
        super().__init__(message)


class ImportedDiff(NamedTuple):
    text: str
    converted: Tuple[str, ...] = ()
    total_files: int = 0


def validate_selection(paths):
    if (not isinstance(paths, list) or not 1 <= len(paths) <= MAX_FILES
            or not all(isinstance(x, str) and 0 < len(x) <= 1024 for x in paths)
            or len(set(paths)) != len(paths)):
        raise ValueError("请从列表中选择 1 到 128 个不同的文件。")


def _file_ranges(raw):
    """Index [start, end) offsets in the response without copying file bodies."""
    prefix = b"diff --git "
    if not raw.startswith(prefix):
        raise ValueError("GitHub 未返回可导入的文件差异。")
    parts = {}
    start = 0
    while start < len(raw):
        if len(parts) >= _MAX_INDEX:
            raise ValueError("变更超过 2000 个文件，请拆分后导入。")
        # Hunk lines start with a space, + or -, never a bare Git header.
        boundary = raw.find(b"\n" + prefix, start)
        end = len(raw) if boundary < 0 else boundary + 1
        newline = raw.find(b"\n", start, end)
        header = raw[start + len(prefix):end if newline < 0 else newline]
        try:
            _, name = _git_paths(header.decode("utf-8"))
        except UnicodeError:
            raise ValueError("文件路径需要使用 UTF-8 编码。") from None
        if name in parts:
            raise ValueError("变更中有重复的文件路径。")
        parts[name] = (start, end)
        start = end
    return parts


def _line_counts(raw, parts):
    """Count changed lines in the full PR, without decoding unselected files."""
    added = removed = 0
    for start, end in parts.values():
        # Start at the first hunk so ---/+++ file headers and metadata don't count.
        hunk = raw.find(b"\n@@ ", start, end)
        if hunk >= 0:
            added += raw.count(b"\n+", hunk, end)
            removed += raw.count(b"\n-", hunk, end)
    return added, removed


def _legacy_text(chunk):
    # Keep paths and metadata in UTF-8. Determine one encoding per side of the
    # file, since a valid GB18030 line can also be valid UTF-8 with different text.
    header, marker, body = chunk.partition(b"\n@@ ")
    old, new = _git_paths(header.split(b"\n", 1)[0][11:].decode("utf-8"))
    if not marker or not all(name.lower().endswith(".txt") for name in (old, new)):
        raise ValueError("变更含非 UTF-8 源文件，请转换编码后再导入。")
    rows = body.split(b"\n")
    legacy = set()
    for row in rows[1:]:
        try:
            row.decode("utf-8")
        except UnicodeDecodeError:
            if row[:1] not in (b" ", b"+", b"-"):
                raise ValueError("差异元数据需要使用 UTF-8 编码。") from None
            legacy.update((b"+", b"-") if row.startswith(b" ") else (row[:1],))
    decoded = []
    for i, row in enumerate(rows):
        encoding = "gb18030" if i and (row[:1] in legacy or row.startswith(b" ")) else "utf-8"
        text = row.decode(encoding)
        if text.encode(encoding) != row:
            raise ValueError("文本转码后无法还原原内容，请转换为 UTF-8 后再导入。")
        decoded.append(text)
    return header.decode("utf-8") + "\n@@ " + "\n".join(decoded)


def _decode_patch(raw, parts):
    chunks, converted = [], []
    for path, (start, end) in parts.items():
        chunk = raw[start:end]
        try:
            chunks.append(chunk.decode("utf-8"))
        except UnicodeDecodeError:
            try:
                chunks.append(_legacy_text(chunk))
            except UnicodeError:
                raise ValueError("文本编码无法识别，请转换为 UTF-8 后再导入。") from None
            converted.append(path)
    return ImportedDiff("".join(chunks), tuple(converted))


def repository(value):
    match = _REPO.fullmatch(value.strip()) if isinstance(value, str) else None
    if not match:
        raise ValueError("请输入公开仓库的 GitHub 主页链接或 owner/repo。")
    owner, name = match.groups()
    if name.lower().endswith(".git"):
        name = name[:-4]
    result = owner + "/" + name
    if not name or name in {".", ".."} or name.lower().endswith(".git") or len(result) > 100:
        raise ValueError("仓库名无效，含所有者在内最长 100 个字符。")
    return result


def _text(value, limit=120):
    if not isinstance(value, str):
        raise GitHubError()
    line = " ".join(value.partition("\n")[0].split())
    line = "".join(c for c in line if c.isprintable())[:limit]
    return line


def _sha(value):
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise GitHubError()
    return value


def _date(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise GitHubError()
    datetime.fromisoformat(value[:-1] + "+00:00")
    return value


def _pull(row, repo_id):
    number = row["number"]
    if type(number) is not int or not _NUMBER.fullmatch(str(number)) or row["state"] != "open":
        raise GitHubError()
    if row["base"]["repo"]["id"] != repo_id:
        raise Conflict("PR 目标仓库发生变化，请核对后重新绑定。")
    return dict(id=str(number), title=_text(row["title"]) or "无标题", sha=_sha(row["head"]["sha"]),
                base_sha=_sha(row["base"]["sha"]), date=_date(row["updated_at"]),
                author=_text((row.get("user") or {}).get("login") or "未知作者", 80))


def _commit(row):
    sha = _sha(row["sha"])
    data = row["commit"]
    author = (row.get("author") or {}).get("login") or (data.get("author") or {}).get("name")
    return dict(id=sha, sha=sha, title=_text(data["message"]) or "无提交说明",
                author=_text(author or "未知作者", 80), date=_date(data["committer"]["date"]))


def _items(rows, convert):
    if not isinstance(rows, list) or len(rows) > _PAGE:
        raise GitHubError()
    result = [convert(row) for row in rows]
    if len({item["id"] for item in result}) != len(result):
        raise GitHubError()
    return result


class GitHubClient:
    def __init__(self, connection_factory=http.client.HTTPSConnection):
        self.connect = connection_factory

    def _get(self, repo, suffix="", *, as_diff=False, empty_repo=False, expanded=False):
        # HTTPConnection accepts only a path here. Never follow redirects, send credentials,
        # launch git or use remote-provided download URLs.
        path = "/repos/" + repository(repo) + suffix
        headers = {"User-Agent": "Prism-Workbench/1.0", "X-GitHub-Api-Version": "2022-11-28",
                   "Accept": "application/vnd.github.diff" if as_diff else "application/vnd.github+json"}
        limit = (_LARGE_LIMIT if expanded else MAX_BYTES) if as_diff else 4 * MAX_BYTES
        conn = self.connect("api.github.com", timeout=12)
        try:
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            status = response.status
            if status == 409 and empty_repo:
                return []
            if status in (403, 429):
                raise GitHubError("GitHub 暂时限制公开访问，请稍后再试。", 429)
            if status in (401, 404):
                raise GitHubError("无法访问该仓库或变更，请确认仓库公开且地址正确。", 404)
            if 300 <= status < 400:
                raise GitHubError("GitHub 地址已变更，请用当前仓库的主页链接重新绑定。")
            if status != 200:
                raise GitHubError("GitHub 暂时无法提供这项数据，请稍后重试。")
            size = response.getheader("Content-Length")
            if size is not None and not re.fullmatch(r"[0-9]{1,12}", size):
                raise GitHubError()
            raw = response.read(limit + 1) if size is None or int(size) <= limit else None
            if raw is None or len(raw) > limit:
                if as_diff:
                    if expanded:
                        raise ValueError("远端差异超过 8 MiB，请拆分变更后手动导入。")
                    raise ValueError("差异超过 1 MiB，请点击“选择文件”缩小本次审查范围。")
                raise GitHubError("仓库列表数据过大，请稍后再试。")
            if size is not None and len(raw) != int(size):
                raise GitHubError()
        except (OSError, http.client.HTTPException) as exc:
            raise GitHubError("无法连接 GitHub，请检查本机网络后重试。") from exc
        finally:
            conn.close()
        if as_diff:
            return raw
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            raise GitHubError() from exc

    def python_file(self, repo, sha, path):
        """只按原始提交读取单个普通文件，不跟随响应中的下载地址。"""
        if (not isinstance(path, str) or not path.endswith(".py") or config_review.supports(path)
                or _path(path) != path):
            raise ValueError("只能补全原差异中的 Python 源文件。")
        data = self._get(repo, "/contents/" + quote(path, safe="/") + "?ref=" + _sha(sha))
        if (not isinstance(data, dict) or data.get("type") != "file" or data.get("path") != path
                or data.get("submodule_git_url") or data.get("target") or data.get("encoding") != "base64"
                or type(data.get("size")) is not int or not 0 < data["size"] <= CONTEXT_LIMIT
                or not isinstance(data.get("content"), str) or len(data["content"]) > 2 * CONTEXT_LIMIT):
            raise GitHubError("无法读取不超过 256 KiB 的普通 Python 源文件，请核对选择。")
        try:
            raw = base64.b64decode(data["content"].replace("\n", "").replace("\r", ""), validate=True)
            blob = hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()
            if len(raw) != data["size"] or blob != _sha(data.get("sha")):
                raise GitHubError("文件内容与 GitHub 返回的文件标识不符，请重试。")
            return raw.decode("utf-8")
        except (UnicodeError, ValueError) as exc:
            raise GitHubError("GitHub 文件内容无效或不是 UTF-8 文本。") from exc

    def branches(self, repo):
        rows = self._get(repo, "/branches?per_page=100", empty_repo=True)
        if not isinstance(rows, list) or len(rows) > 100:
            raise GitHubError()
        heads = {}
        try:
            for row in rows:
                name = row["name"]
                if (not isinstance(name, str) or not 1 <= len(name) <= 255 or not name.isprintable()
                        or any(c.isspace() for c in name) or name in heads):
                    raise GitHubError()
                heads[name] = _sha(row["commit"]["sha"])
        except (TypeError, KeyError) as exc:
            raise GitHubError() from exc
        return heads

    def snapshot(self, repo, branch=None):
        requested = repository(repo)
        meta = self._get(requested)
        try:
            canonical = repository(meta["full_name"])
            if (canonical.lower() != requested.lower() or meta["private"] is not False
                    or type(meta["id"]) is not int or meta["id"] <= 0):
                raise GitHubError()
            default = _text(meta["default_branch"], 255)
            if not default:
                raise GitHubError()
            selected = branch or default
            head = None
            if selected != default:
                # Only send a verified commit ID to /commits. Branch names remain labels.
                head = self.branches(canonical).get(selected)
                if not head:
                    raise Conflict("该分支已删除或不在当前列表中，请切换其他分支。")
            pulls_enabled = meta.get("has_pull_requests", True)
            if not isinstance(pulls_enabled, bool):
                raise GitHubError()
            # Repositories with PRs disabled return 404 on /pulls. Do not mask other 404s.
            pull_path = "/pulls?state=open&sort=updated&direction=desc&per_page=" + str(_PAGE)
            pulls = _items(self._get(canonical, pull_path),
                           lambda row: _pull(row, meta["id"])) if pulls_enabled else []
            path = "/commits?per_page=" + str(_PAGE) + ("&sha=" + head if head else "")
            commits = _items(self._get(canonical, path, empty_repo=True), _commit)
            if head and (not commits or commits[0]["sha"] != head):
                raise Conflict("分支提交与当前列表不一致，请重新同步。")
            return dict(repo=canonical, repo_id=str(meta["id"]), branch=default, commit_branch=selected,
                        language=_text(meta.get("language") or "", 50),
                        pulls_enabled=pulls_enabled, pulls=pulls, commits=commits)
        except (KeyError, TypeError, AttributeError, ValueError, OverflowError) as exc:
            raise GitHubError() from exc

    def _check_pull(self, repo, item, path, expanded):
        row = self._get(repo, path)
        try:
            if (row["state"] != "open" or str(row["number"]) != item["id"]
                    or row["head"]["sha"] != item["sha"] or row["base"]["sha"] != item["base_sha"]):
                raise Conflict("PR 已更新或关闭，请同步仓库后重新选择。")
            if "repo_id" in item and str(row["base"]["repo"]["id"]) != item["repo_id"]:
                raise Conflict("PR 目标仓库发生变化，请核对后重新绑定。")
            count = row["changed_files"]
            totals = (row["additions"], row["deletions"])
            if any(type(n) is not int or n < 0 for n in (count, *totals)):
                raise GitHubError()
        except (TypeError, KeyError) as exc:
            raise GitHubError() from exc
        if count > _MAX_INDEX:
            raise ValueError("PR 超过 2000 个文件，请拆分后导入。")
        if count > MAX_FILES and not expanded:
            raise ValueError("PR 超过 128 个文件，请点击“选择文件”缩小本次审查范围。")
        return count, totals

    def _download(self, repo, kind, item, expanded):
        key = item.get("id")
        if (kind == "commit" and isinstance(key, str) and _SHA.fullmatch(key)
                and key == item.get("sha")):
            path = "/commits/" + key
        elif kind == "pull" and isinstance(key, str) and _NUMBER.fullmatch(key):
            path = "/pulls/" + key
            count, totals = self._check_pull(repo, item, path, expanded)
        else:
            raise ValueError("请选择列表中的 PR 或提交。")
        raw = self._get(repo, path, as_diff=True, expanded=expanded)
        parts = _file_ranges(raw)
        if kind == "pull":
            latest, latest_totals = self._check_pull(repo, item, path, expanded)
            if count != latest or len(parts) != count:
                raise ValueError("PR 的文件数量与差异不一致，请同步后重试。")
            if totals != latest_totals or _line_counts(raw, parts) != totals:
                raise ValueError("PR 的新增或删除行数与差异不一致，请同步后重试。")
        return raw, parts

    def files(self, repo, kind, item):
        raw, parts = self._download(repo, kind, item, True)
        return [dict(path=path, bytes=end - start, hunks=raw.count(b"\n@@ ", start, end),
                     binary=raw.find(b"\nBinary files ", start, end) >= 0
                     or raw.find(b"\nGIT binary patch", start, end) >= 0)
                for path, (start, end) in parts.items()]

    def diff(self, repo, kind, item, files=None):
        if files is not None:
            validate_selection(files)
        raw, parts = self._download(repo, kind, item, files is not None)
        if files is None and len(parts) > MAX_FILES:
            raise ValueError("变更超过 128 个文件，请点击“选择文件”缩小本次审查范围。")
        selected = set(parts) if files is None else set(files)
        if not selected.issubset(parts):
            raise ValueError("所选路径不在该变更中，请重新选择文件。")
        chosen = {name: bounds for name, bounds in parts.items() if name in selected}
        if sum(end - start for start, end in chosen.values()) > MAX_BYTES:
            raise ValueError("所选文件合计超过 1 MiB，请减少选择。")
        data = _decode_patch(raw, chosen)
        parsed = parse_diff(data.text)
        if selected != {file["path"] for file in parsed["files"]}:
            raise ValueError("导入路径与所选文件不一致，请重新同步。")
        return ImportedDiff(data.text, data.converted, len(parts))
