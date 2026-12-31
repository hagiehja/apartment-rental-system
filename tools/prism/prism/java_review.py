"""Bounded Java syntax checks. Only Prism's own helper is launched."""
import base64
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess

from . import config_review


RULES = {
    "REL005": "Java 异常捕获块为空",
    "REL006": "Java 线程中断未恢复或传递",
    "REL007": "使用引用比较判断 Java 字符串",
    "REL008": "finally 中直接返回可能掩盖异常",
}
GUIDANCE = {
    "REL005": (
        "catch 块中没有可执行的处理语句，调用者可能无法察觉操作失败。",
        "按业务语义恢复、记录或向上抛出异常。若确实可以忽略，请说明依据。",
        "模拟被捕获的异常，确认调用方能识别失败或得到约定的降级结果。",
    ),
    "REL006": (
        "捕获 InterruptedException 后，当前简单处理分支没有恢复线程中断标志或传递异常。",
        "优先向上抛出 InterruptedException。不能抛出时，可恢复 Thread.currentThread().interrupt() 并及时退出。",
        "等待任务进入阻塞状态后中断工作线程，验证任务及时结束，且上层能观察到异常或中断标志。",
    ),
    "REL007": (
        "比较的一侧是字符串字面量。== 和 != 比较对象引用，内容相同的不同实例可能得到意外结果。",
        "如果业务要求比较文本内容，使用字符串常量的 equals 方法或 Objects.equals，并保留原有正反逻辑。",
        "分别使用内容相同的不同 String 实例、不同内容和 null，核对各分支的行为。",
    ),
    "REL008": (
        "return 直接位于 finally 代码块中，执行时会覆盖之前的返回值或待抛出的异常。",
        "将返回逻辑移到 try 或 catch，finally 只负责必要的资源清理。",
        "分别模拟正常返回和抛出异常，验证清理都能执行，且原返回值和异常不会被覆盖。",
    ),
}
SCOPE = "Java 检查新增的空 catch、中断处理、字符串字面量引用比较及 finally 直接返回，其他逻辑请人工复核。"
UNAVAILABLE = "Java 语法分析未完成，请检查执行端的 JDK 11+、资源或超时限制，并人工复核变更。"
CATCH = re.compile(r"\bcatch\b")
COMPARISON = re.compile(r"==|!=")
RETURN = re.compile(r"\breturn\b")
FINALLY = re.compile(r"\bfinally\b")
ANCHORS = {"REL005": (CATCH, "CatchTree"), "REL006": (CATCH, "CatchTree"),
           "REL007": (COMPARISON, "BinaryTree"), "REL008": (RETURN, "ReturnTree")}
HELPER = Path(__file__).resolve().with_name("PrismJava.java")
MAX_BLOCKS = 96
MAX_CHARS = 262144


def _java():
    name = "java.exe" if os.name == "nt" else "java"
    compiler = "javac.exe" if os.name == "nt" else "javac"
    home = os.getenv("JAVA_HOME")
    if home:
        folder = Path(home) / "bin"
        if folder.is_absolute() and (folder / name).is_file() and (folder / compiler).is_file():
            return str(folder / name)
    binary = shutil.which(name)
    if not binary or not shutil.which(compiler):
        return None
    if os.name == "nt" and "javapath" in binary.lower():
        # Prefer the full local JDK to a Windows launcher shim.
        root = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Java"
        versions = [(int(p.name[4:].split(".")[0]), p) for p in root.glob("jdk-*")
                    if re.fullmatch(r"jdk-[0-9]+(?:\.[0-9]+)*", p.name)
                    and (p / "bin" / compiler).is_file() and (p / "bin" / name).is_file()]
        if versions:
            return str(max(versions)[1] / "bin" / name)
    return str(Path(binary).absolute())


def available():
    return _java() is not None and HELPER.is_file()


def _invoke(sources):
    binary = _java()
    if not binary or not HELPER.is_file():
        raise FileNotFoundError("JDK")
    data = b"".join(base64.b64encode(s.encode("utf-8")) + b"\n" for s in sources)
    # No Git path, source text, class name or command-line option comes from the diff.
    allow = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allow}
    return subprocess.run(
        [binary, "-Xmx128m", "-Dfile.encoding=UTF-8", "--source", "11", str(HELPER)],
        cwd=str(HELPER.parent), env=env, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=10, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout


def targets(block):
    lines = block["lines"]
    added = [lines[line - block["start"]] for line in block["added"]]
    if any(CATCH.search(line) for line in added):
        yield "空 catch 与线程中断处理"
    if any(COMPARISON.search(line) for line in added) and any('"' in line for line in lines):
        yield "字符串字面量引用比较"
    if any(RETURN.search(line) for line in added) and any(FINALLY.search(line) for line in lines):
        yield "finally 直接返回"


def blocks(parsed):
    for file in parsed["files"]:
        if file["path"].endswith(".java") and not config_review.supports(file["path"]):
            for block in file["hunks"]:
                if any(targets(block)):
                    yield file["path"], block


def _read(raw, work):
    if len(raw) > 1024 * 1024:
        raise ValueError()
    current = -1
    findings, warnings = [], []
    active = False
    seen = set()
    for output in raw.decode("ascii").splitlines():
        parts = output.split("\t")
        index = int(parts[0])
        if len(parts) == 2 and parts[1] in {"OK", "SKIP", "ERROR"}:
            if index != current + 1 or index >= len(work):
                raise ValueError()
            current = index
            path, block = work[index]
            active = parts[1] == "OK"
            added = set(block["added"])
            if parts[1] == "ERROR":
                warnings.append("{}:{} Java 解析器异常，已跳过这一片段，请人工核对。".format(path, block["start"]))
            elif not active:
                warnings.append("{}:{} Java 片段无法完整解析，请补充上下文后复核。".format(path, block["start"]))
            continue
        if not active or index != current or len(parts) != 5 or parts[1] not in RULES:
            raise ValueError()
        rule = parts[1]
        row, col, end = map(int, parts[2:])
        if not 1 <= row <= end <= len(block["lines"]):
            raise ValueError()
        snippet = block["lines"][row - 1]
        anchor, node = ANCHORS[rule]
        if col < 1 or not anchor.match(snippet, col - 1) or (index, row, col) in seen:
            raise ValueError()
        seen.add((index, row, col))
        line = block["start"] + row - 1
        if line not in added:
            continue
        detail, fix, test = GUIDANCE[rule]
        position = "{}:{}:{}:{}:{}".format(path, line, col, rule, snippet)
        evidence = dict(kind="ast", detail=detail, node=node, end_line=block["start"] + end - 1)
        findings.append(dict(id="f-" + hashlib.sha256(position.encode("utf-8")).hexdigest()[:16],
                             path=path, line=line, column=col, snippet=snippet, rule=rule,
                             title=RULES[rule], role="reliability", severity="medium", confidence=0.91,
                             evidence=evidence, fix=fix, test=test))
    if current != len(work) - 1:
        raise ValueError()
    return findings, warnings


def inspect(parsed):
    work, sources, warnings = [], [], []
    for path, block in blocks(parsed):
        lines = block["lines"]
        if len(work) >= MAX_BLOCKS:
            warnings.append("Java 候选片段超过 96 段，请拆分变更后复核。")
            break
        if len(lines) > 10000 or any(len(line) > 8192 for line in lines) or sum(map(len, lines)) > MAX_CHARS:
            warnings.append("{}:{} Java 片段过大，已跳过，请拆分后复核。".format(path, block["start"]))
            continue
        work.append((path, block))
        sources.append("\n".join(lines))
    if not work:
        return [], warnings
    try:
        findings, skipped = _read(_invoke(sources), work)
        return findings, warnings + skipped
    except (OSError, subprocess.SubprocessError, ValueError, OverflowError):
        return [], warnings + [UNAVAILABLE]
