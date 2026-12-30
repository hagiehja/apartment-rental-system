"""Prism CLI. Run from the repository root with python -m prism."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from . import desktop, source
from .database import Conflict
from .policy import LocalAdvisor
from .service import Service, demo
from .store import Store


def parser():
    cli = argparse.ArgumentParser(prog="prism", description="Prism 棱镜 · 本地 PR 审查与策略演进")
    cli.add_argument("--db", default=os.getenv("PRISM_DB", ".prism/prism.sqlite3"),
                     help="SQLite 文件，PostgreSQL 建议用 PRISM_DB 环境变量")
    cli.add_argument("--tenant", default=os.getenv("PRISM_TENANT", "local"), help="租户命名空间")
    actions = cli.add_subparsers(dest="command", required=True, title="命令")
    serve = actions.add_parser("serve", help="启动本地工作台")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--no-demo", action="store_true", help="首次启动不预运行示例")
    serve.add_argument("--open", action="store_true", help="用默认浏览器打开")
    stop = actions.add_parser("stop", help="停止当前目录的 SQLite 工作台")
    stop.add_argument("--port", type=int, default=8765)
    review = actions.add_parser("review", help="审查 Diff 文件、标准输入或可信本地 Git 目录")
    review.add_argument("diff", nargs="?", help="文件路径或 - 表示从标准输入读取")
    review.add_argument("--git", metavar="PATH", help="读取 Git 工作区的未暂存变更")
    review.add_argument("--base", help="基准提交，单独指定时与工作区比较")
    review.add_argument("--head", help="与基准取合并基点后比较目标提交")
    review.add_argument("--staged", action="store_true", help="只检查已暂存内容")
    review.add_argument("--demo", action="store_true", help="运行随附订单样例")
    review.add_argument("--repo", help="用于隔离记忆的仓库名称")
    review.add_argument("--title", help="审查标题")
    review.add_argument("--max-steps", type=int, default=80)
    review.add_argument("--timeout", type=int, default=30)
    review.add_argument("--token-budget", type=int, default=4096)
    review.add_argument("--report", type=Path, help="新建 JSON 报告文件")
    review.add_argument("--patch", type=Path, help="新建已验证的补丁文件")
    review.add_argument("--fail-on", choices=["high", "any", "none"], default="none")
    review.add_argument("--json", action="store_true", help="将 JSON 报告写入标准输出")
    for name, help_text in (
        ("show", "查看完整审查报告"), ("replay", "按顺序回放审查事件"),
        ("reproduce", "使用原策略重新运行并比对结果"), ("resume", "继续暂停、失联或死信任务"),
        ("rerun", "用当前策略重新审查已保存的差异，保留原报告"),
        ("archive", "从历史列表归档完成的任务"),
    ):
        cmd = actions.add_parser(name, help=help_text)
        cmd.add_argument("id")
    feedback = actions.add_parser("feedback", help="记录误报或漏报")
    feedback.add_argument("id")
    kind = feedback.add_mutually_exclusive_group(required=True)
    kind.add_argument("--fp", metavar="FINDING_ID")
    kind.add_argument("--fn", metavar="RULE_ID")
    feedback.add_argument("--note", default="")
    for name, help_text in (
        ("list", "列出最近的任务"), ("dead", "查看死信队列"), ("gc", "清理过期记忆"),
        ("evaluate", "评测当前版本"), ("evolution", "查看反馈和版本"),
        ("rollback", "回滚已启用的策略"), ("worker", "启动 Redis Streams 消费进程"),
    ):
        actions.add_parser(name, help=help_text)
    evolve = actions.add_parser("evolve", help="根据反馈生成并评测候选规则")
    evolve.add_argument("--train", action="store_true", help="同时使用受控训练样本的反馈")
    return cli


def _dump(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)


def _save(path, text):
    with path.open("xb") as stream:
        stream.write(text.encode("utf-8"))


def _review(args, app):
    if sum(bool(x) for x in (args.git, args.diff, args.demo)) != 1:
        raise ValueError("请指定一个差异来源，支持文件、-、--demo 或 --git。")
    if (args.base or args.head or args.staged) and not args.git:
        raise ValueError("提交范围参数仅适用于 --git。")
    data = demo() if args.demo else {}
    if args.git:
        data["diff"] = source.from_git(args.git, args.base, args.head, args.staged)
    if args.diff:
        data["diff"] = source.from_file(args.diff)
    if args.repo:
        data["repo"] = args.repo
    if args.title:
        data["title"] = args.title
    data.update(max_steps=args.max_steps, token_budget=args.token_budget, timeout=args.timeout)
    task = app.submit(data)
    if args.report:
        _save(args.report, _dump(task) + "\n")
    if args.patch and task["repair"]["verified"]:
        _save(args.patch, task["repair"]["patch"])
    if args.json:
        print(_dump(task))
    else:
        print("{}  {}  {}  {}".format(task["id"], task["repo"], task["version"], task["verdict"]))
        for f in task["findings"]:
            print("  [{severity}] {rule}  {path}:{line}  {title}  ({id})".format(**f))
            print("    " + f["fix"])
        for warning in task["warnings"]:
            print("  注意 " + warning)
        print(task["error"] or task["repair"]["summary"])
    if task["status"] != "completed":
        return 2
    return int((args.fail_on == "high" and task["counts"]["high"] > 0)
               or (args.fail_on == "any" and task["verdict"] != "pass"))


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command in ("serve", "stop") and not 1 <= args.port <= 65535:
        raise ValueError("端口必须为 1 到 65535。")
    if args.command == "stop":
        if args.db.startswith(("postgres://", "postgresql://")):
            raise ValueError("容器服务请使用 docker compose stop。")
        desktop.stop(args.db, args.port)
        return 0
    store = Store(args.db)
    model = os.getenv("PRISM_MODEL")
    advisor = LocalAdvisor(os.getenv("PRISM_MODEL_URL", "http://127.0.0.1:11434/v1/chat/completions"),
                           model) if model else None
    app = Service(store, args.tenant, advisor=advisor)
    cmd = args.command
    if cmd in ("serve", "worker"):
        uri = os.getenv("PRISM_REDIS_URL")
        if uri:
            from .queueing import StreamQueue
            app.queue = StreamQueue.connect(uri, args.tenant)
        if cmd == "worker":
            if not app.queue:
                raise ValueError("worker 需要配置 PRISM_REDIS_URL。")
            app.queue.work(app)
        else:
            desktop.serve(app, args, container=os.getenv("PRISM_CONTAINER") == "1")
        return 0
    if cmd == "review":
        return _review(args, app)
    if cmd == "list":
        result = store.history(args.tenant)[0]
    elif cmd == "dead":
        result = store.dead_letters(args.tenant)
    elif cmd == "gc":
        result = {"expired": store.memory.gc(args.tenant)}
    elif cmd == "archive":
        store.archive(args.tenant, args.id)
        result = {"archived": args.id}
    elif cmd in ("show", "replay"):
        task = app.get(args.id)
        result = task["trace"] if cmd == "replay" else task
    elif cmd == "reproduce":
        result = app.reproduce(args.id)
    elif cmd == "resume":
        result = app.resume(args.id)
    elif cmd == "rerun":
        result = app.rerun(args.id)
    elif cmd == "feedback":
        result = app.feedback(dict(run_id=args.id, note=args.note, kind="fp" if args.fp else "fn",
                                   finding_id=args.fp, rule=args.fn))
    elif cmd == "evolve":
        result = app.evolve(args.train)
    else:
        result = {"evaluate": app.evaluate, "rollback": app.rollback, "evolution": app.evolution}[cmd]()
    print(_dump(result))
    if cmd == "reproduce":
        return int(not result["matches"])
    if cmd in ("resume", "rerun") and result["status"] != "completed":
        return 2
    return 0


def entrypoint():
    for output in (sys.stdout, sys.stderr):
        if output and hasattr(output, "reconfigure"):
            output.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        return main()
    except KeyboardInterrupt:
        return 130
    except KeyError:
        print("未找到审查记录。", file=sys.stderr)
    except (ValueError, Conflict, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        print("Prism  " + str(exc), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(entrypoint())
