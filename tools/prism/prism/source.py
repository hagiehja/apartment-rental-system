"""Read explicit UTF-8 Diff inputs or a local Git comparison, never check out a branch."""
import re
import subprocess
import sys
from pathlib import Path

from .diffing import MAX_BYTES


def _decode(data):
    if len(data) > MAX_BYTES:
        raise ValueError("差异超过 1 MiB，请缩小审查范围。")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError as exc:
        raise ValueError("Diff 需要使用 UTF-8 编码。") from exc
    if not text.strip():
        raise ValueError("没有检测到变更，请确认已跟踪文件、暂存区或提交范围。")
    return text


def from_file(name):
    if name == "-":
        return _decode(sys.stdin.buffer.read(MAX_BYTES + 1))
    with Path(name).open("rb") as stream:
        return _decode(stream.read(MAX_BYTES + 1))


def from_git(directory, base=None, head=None, staged=False):
    if head and (not base or staged):
        raise ValueError("--head 需要 --base，且不能和 --staged 同用。")

    def git(*args):
        command = ["git", "--no-pager", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false",
                   "-C", str(Path(directory).resolve()), *args]
        result = subprocess.run(command, capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
        if result.returncode:
            raise ValueError("无法读取 Git 差异，请确认目录为可信仓库且提交存在。")
        return result.stdout

    def commit(ref):
        if ref.startswith("-") or len(ref) > 256 or any(ch.isspace() for ch in ref):
            raise ValueError("无效的 Git 版本。")
        digest = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode("ascii").strip()
        if not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", digest):
            raise ValueError("无法确认提交编号。")
        return digest

    options = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--ignore-submodules=all",
               "--src-prefix=a/", "--dst-prefix=b/", "--unified=12"]
    if staged:
        options.append("--cached")
    if base:
        ref = commit(base)
        options.append(ref + "..." + commit(head) if head else ref)
    return _decode(git(*options, "--"))
