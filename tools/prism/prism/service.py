"""Application boundary shared by CLI, HTTP and the Redis worker."""
import re
from pathlib import Path

from . import analysis, java_review
from .binding import GitHubBinding
from .database import Conflict
from .evolution import Evolution
from .policy import trace_stage
from .runtime import Runtime, make_spec


def demo():
    path = Path(__file__).resolve().parents[1] / "examples" / "demo.diff"
    return dict(title="调整订单同步逻辑与异常处理", repo="demo/orders", diff=path.read_text(encoding="utf-8"))


def java_demo():
    path = Path(__file__).resolve().parents[1] / "examples" / "java.diff"
    return dict(title="检查任务取消与异常处理", repo="demo/java", diff=path.read_text(encoding="utf-8"))


def checked_text(value, name, limit, required=True):
    if (not isinstance(value, str) or len(value) > limit or (required and not value.strip())
            or any(ord(c) < 32 and c not in "\n\t\r" for c in value)):
        raise ValueError("{}格式无效，最多 {} 个字符。".format(name, limit))
    value.encode("utf-8")
    return value.strip()


def _scope(name, repo=False):
    if not isinstance(name, str) or not 1 <= len(name) <= (100 if repo else 64):
        raise ValueError("仓库或租户名称长度无效。")
    parts = name.split("/") if repo else [name]
    if any(part in (".", "..") or not re.fullmatch(r"[\w.-]+", part) for part in parts):
        raise ValueError("名称仅支持文字、数字、点、连字符与下划线，仓库可以用 / 分层。")
    return name


def _limits(data):
    limits = {}
    for key, low, high in (("max_steps", 1, 500), ("token_budget", 256, 32768), ("timeout", 1, 120)):
        if key in data:
            value = data[key]
            if type(value) is not int or not low <= value <= high:
                raise ValueError("{} 必须是 {} 到 {} 之间的整数。".format(key, low, high))
            limits[key] = value
    return limits


def _context_paths(record):
    spec = record["spec"]
    if record["status"] != "completed" or spec.get("source", {}).get("provider") != "github":
        return []
    return [row["path"] for row in record["state"].get("coverage", [])
            if row["path"] not in spec.get("python_sources", {})
            and any(row.get("python_hunks", {}).get(k) for k in ("failed", "recovered"))]


def _validate(data, python_sources=None):
    fields = {"repo", "title", "diff", "max_steps", "token_budget", "timeout"}
    if not isinstance(data, dict) or set(data) - fields or "diff" not in data:
        raise ValueError("请提供 Diff，且不要添加未授权的字段。")
    title = checked_text(data.get("title", "本地审查"), "标题", 120)
    if any(c in title for c in "\n\r\t"):
        raise ValueError("标题必须是单行文本。")
    repo = _scope(data.get("repo", "local/project"), repo=True)
    # Validate syntax before committing a task, including when the worker is offline.
    analysis.parse_diff(data["diff"], python_sources)
    return dict(title=title, repo=repo, diff=data["diff"], **_limits(data))


class Service(Evolution):
    def __init__(self, store, tenant="local", advisor=None, queue=None, github_client=None):
        super().__init__(store.catalog, _scope(tenant))
        self.store = store
        self.runtime = Runtime(advisor=advisor)
        self.queue = queue
        self.github = GitHubBinding(store.db, self.tenant, github_client)

    def state(self):
        return dict(runs=self.store.history(self.tenant)[0], version=self.catalog.active(self.tenant)["version"],
                    mode="model" if self.runtime.advisor else "offline", storage=self.store.db.backend,
                    rules=analysis.RULES, tenant=self.tenant, demo=demo(), github=self.github.brief(),
                    java_demo=java_demo(), java_available=java_review.available())

    def ensure_demo(self):
        if not self.store.statistics(self.tenant):
            self.submit(demo())

    def submit(self, data):
        return self._start(data)

    def review_github(self, revision, kind, key, files=None):
        data, source = self.github.prepare(revision, kind, key, files)
        return self._start(data, source, revision)

    def rerun(self, run_id, *, context_files=None):
        record = self.store.load(self.tenant, run_id, trace=False)
        if record["status"] != "completed":
            raise Conflict("仅已完成的审查可以重新审查。暂停或失败的任务请先恢复。")
        spec = record["spec"]
        data = {k: spec[k] for k in ("title", "repo", "diff", "token_budget")}
        data.update(max_steps=max(80, spec["max_steps"]), timeout=max(30, spec["timeout"]))
        source = spec.get("source")
        binding = self.github.current() if source else None
        revision = None
        if binding and binding["repo_id"] == source["repo_id"]:
            revision = binding["revision"]
        sources = spec.get("python_sources", {})
        if context_files is not None:
            if not revision or source.get("provider") != "github":
                raise Conflict("只能为当前绑定仓库的 GitHub 报告补全上下文。")
            if not set(context_files).issubset(_context_paths(record)):
                raise ValueError("只能选择本次报告中缺少上下文的 Python 文件。")
            sources = self.github.python_sources(revision, source, context_files, sources)
            source = dict(source, context_files=list(sources))
        return self._start(data, source, revision, rerun_of=run_id, python_sources=sources)

    def _start(self, data, source=None, revision=None, rerun_of=None, python_sources=None):
        checked = _validate(data, python_sources)
        strategy = self.catalog.active(self.tenant)
        spec = make_spec(**checked, version=strategy["version"], skills=strategy["skills"])
        if source is not None:
            spec["source"] = source
        if python_sources:
            spec["python_sources"] = python_sources
        if rerun_of:
            spec["rerun_of"] = rerun_of
        run_id = self.store.create(self.tenant, spec, github_revision=revision)
        if self.queue:
            self.queue.push(run_id)
        else:
            self.process(run_id)
        return self.get(run_id)

    def get(self, run_id):
        record = self.store.load(self.tenant, run_id)
        state, spec = record["state"], record["spec"]
        result = dict(record["summary"], diff=spec["diff"], trace=record["trace"],
                      feedback=self.catalog.feedback_for(self.tenant, run_id),
                      max_steps=spec["max_steps"], timeout=spec["timeout"], token_budget=spec["token_budget"],
                      roles=[], steps=0, rounds=0, findings=[], rejected=[], warnings=[], files=[], error="",
                      repair={"patch": "", "verified": False, "fixed": [], "summary": ""})
        for key in ("roles", "steps", "rounds", "findings", "rejected", "warnings",
                    "files", "coverage", "error", "repair", "failure"):
            if key in state:
                result[key] = state[key]
        if "source" in spec:
            result["source"] = spec["source"]
            paths = _context_paths(record)
            binding = self.github.current() if paths else None
            if binding and binding["repo_id"] == spec["source"]["repo_id"]:
                result["context_paths"] = paths
        if "rerun_of" in spec:
            result["rerun_of"] = spec["rerun_of"]
        latest = self.store.latest_rerun(self.tenant, run_id)
        if latest:
            result["latest_rerun_id"] = latest
        if record["expired"]:
            result.update(status="paused", error="工作进程租约过期，可从检查点继续。")
        if "attempt" in state:
            attempt = state["attempt"]
            result.update(attempt=attempt, timeout=attempt["timeout"],
                          max_steps=attempt["start_steps"] + attempt["max_steps"])
        return result

    def process(self, run_id, resume=False):
        token = self.store.claim(self.tenant, run_id, resume=resume)
        record = self.store.load(self.tenant, run_id, trace=False)
        spec = record["spec"]
        if resume:
            # Explicit resumption renews the attempt budget. Cumulative steps remain visible.
            spec = dict(spec, max_steps=max(80, spec["max_steps"]), timeout=max(30, spec["timeout"]))
        memories = self.store.memory.recall(self.tenant, spec["repo"], run_id, spec["diff"])

        def persist(state, events, status):
            self.store.save(self.tenant, run_id, token, state, events, status)

        return self.runtime.run(spec, record["state"], persist, memories, automatic=not resume)

    def resume(self, run_id):
        self.process(run_id, resume=True)
        return self.get(run_id)

    def reproduce(self, run_id):
        record = self.store.load(self.tenant, run_id, trace=False)
        if record["status"] != "completed":
            raise Conflict("仅已完成的审查可以复现。")
        spec = dict(record["spec"], max_steps=500, timeout=120)
        replay = Runtime().run(spec)

        def comparable(state):
            return [{k: v for k, v in f.items() if k != "model_test"} for f in state["findings"]]

        match = (replay.status == "completed" and replay.state["verdict"] == record["state"]["verdict"]
                 and comparable(replay.state) == comparable(record["state"])
                 and replay.state["repair"] == record["state"]["repair"])
        return dict(id=run_id, version=spec["version"], matches=match, status=replay.status,
                    counts=replay.state.get("counts", {}))

    def feedback(self, data):
        if not isinstance(data, dict) or set(data) - {"run_id", "kind", "finding_id", "note", "rule"}:
            raise ValueError("反馈字段不合法。")
        run_id = checked_text(data.get("run_id"), "审查编号", 64)
        detail = self.get(run_id)
        if detail["status"] != "completed":
            raise Conflict("审查完成后才可以提交反馈。")
        kind = data.get("kind")
        finding_id = ""
        if kind == "fp":
            finding_id = data.get("finding_id")
            hit = next((f for f in detail["findings"] if f["id"] == finding_id), None)
            if hit is None:
                raise ValueError("无法在该审查中定位误报。")
            rule = hit["rule"]
        elif kind == "fn":
            rule = data.get("rule")
            if not isinstance(rule, str) or rule not in analysis.RULES:
                raise ValueError("漏报必须选择已注册的规则。")
        else:
            raise ValueError("反馈类型必须是 fp 或 fn。")
        note = checked_text(data.get("note", ""), "备注", 500, required=False)
        item = dict(run_id=run_id, kind=kind, rule=rule, finding_id=finding_id, note=note,
                    stage=trace_stage(detail, kind, rule))
        # Free-form notes stay in the feedback table. Only registered facts enter memory.
        content = "{} {} {}".format("误报" if kind == "fp" else "漏报", rule, analysis.RULES[rule])
        created = self.catalog.feedback(self.tenant, item, memory_hint=content)
        return {"created": created}

    def metrics(self):
        stats = self.store.statistics(self.tenant)
        lines = ["# HELP prism_runs Stored reviews by state.", "# TYPE prism_runs gauge"]
        for status in ("queued", "running", "paused", "dead", "completed"):
            lines.append('prism_runs{status="' + status + '"} ' + str(stats.get(status, {}).get("count", 0)))
        lines.extend(["# HELP prism_trace_events_total Persisted trace events.",
                      "# TYPE prism_trace_events_total counter",
                      "prism_trace_events_total " + str(sum(row["events"] for row in stats.values())),
                      "# HELP prism_feedback_total Recorded feedback items.",
                      "# TYPE prism_feedback_total counter",
                      "prism_feedback_total " + str(sum(c["count"] for c in self.catalog.clusters(self.tenant)))])
        return "\n".join(lines) + "\n"
