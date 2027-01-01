"""Planner → independent tool loops → blinded critique → targeted rework → verification."""
import copy
import http.client
import time

from . import analysis
from .loop import Action, Loop
from .policy import compose_context, guidance, validate_skills
from .store import empty_counts


MAX_CANDIDATES = 60
MAX_REWORK = 2
BLIND_FIELDS = ("rule", "title", "severity", "confidence", "path", "line", "column",
                "snippet", "evidence", "fix", "test")
TOOLS = "scan 查找变更，inspect 提取证据，critique 核对原文，refine 补充异常测试。"


def make_spec(diff, *, repo="local/project", title="本地审查", version="v1", skills=None,
              max_steps=80, timeout=30, token_budget=4096):
    return dict(diff=diff, repo=repo, title=title, version=version,
                skills=validate_skills({} if skills is None else skills),
                max_steps=max_steps, timeout=timeout, token_budget=token_budget)


def location(finding):
    return {k: finding[k] for k in ("rule", "path", "line", "column")}


def priority(finding):
    return ({"high": 0, "medium": 1, "low": 2}.get(finding["severity"], 3),
            finding["path"], finding["line"], finding["column"], finding["rule"])


class Runtime:
    """Stateless driver. Benchmarks use the same actions without durable checkpoints."""

    def __init__(self, advisor=None, sleep=time.sleep, clock=time.monotonic):
        self.advisor, self.sleep, self.clock = advisor, sleep, clock

    def run(self, spec, state=None, checkpoint=None, memories=(), automatic=False):
        resumed = bool(state)
        if resumed:
            state = copy.deepcopy(state)
            state.pop("failure", None)
            state["error"] = ""
        else:
            state = dict(phase="plan", steps=0, rounds=0, jobs={}, findings=[], rejected=[],
                         verdict="pending", error="", warnings=[], observations=[], feedback=[])
        loop = Loop(spec, state, checkpoint, self.sleep, self.clock, automatic)
        if resumed:
            loop.log("runtime", "resume", "从已保存的阶段继续，保留已完成的工具结果。",
                     {"phase": state["phase"], "charged_steps": state["steps"],
                      "automatic": automatic, "remaining_steps": loop.remaining,
                      "remaining_ms": state["attempt"]["remaining_ms"]})
        task = _Review(spec, state, loop, self.advisor, memories)
        return loop.drive(task.decide)

    def review(self, diff, skills):
        result = self.run(make_spec(diff, skills=skills))
        if result.status != "completed":
            raise RuntimeError(result.state["error"])
        return result.state["findings"]


class _Review:
    def __init__(self, spec, state, loop, advisor, memories):
        self.spec = spec
        self.skills = validate_skills(spec["skills"])
        self.state, self.loop, self.advisor = state, loop, advisor
        self.parsed = analysis.parse_diff(spec["diff"], spec.get("python_sources"))
        self.risk = analysis.risk_context(self.parsed, spec["token_budget"])
        self.memories = memories

    def _context(self, role=None):
        instructions = TOOLS + ("\n" + guidance(self.skills, role) if role else "")
        return compose_context(self.spec["token_budget"], instructions, self.risk,
                               self.state["observations"], self.state["feedback"], self.memories)

    def decide(self):
        state = self.state
        phase = state["phase"]
        if phase == "plan":
            return [Action("planner", "plan", "解析变更并按风险选派审查角色。",
                           lambda: analysis.roles(self.parsed), self._plan)]
        if phase == "review":
            actions = [self._tool(role, state["jobs"][role]) for role in state["roles"]
                       if state["jobs"][role]["next"] != "done"]
            if actions:
                return actions
            entries = [f for job in state["jobs"].values() for f in job["ready"]]
            unique = {f["id"]: f for f in entries}
            if len(unique) > MAX_CANDIDATES:
                self._warn_large()
            state["pending"] = sorted(unique.values(), key=priority)[:MAX_CANDIDATES]
            state["jobs"] = {}
            state["phase"] = phase = "critic"
        if phase == "critic":
            return [Action("critic", "critique", "隐藏来源，逐项核对格式、证据、置信度与发布条件。",
                           self._blind_review, self._triage)]
        if phase == "reflect":
            return [Action("reflection", "refine", "根据退回原因补充证据或测试方案。",
                           self._refine, self._recheck)]
        if phase == "repair":
            return [Action("verifier", "verify", "生成可支持的修复并在内存中重新检查。",
                           lambda: analysis.repair(self.parsed, state["findings"], self.skills), self._finish)]
        raise RuntimeError("未知的运行阶段。")

    def _plan(self, roles):
        files = [{k: f[k] for k in ("path", "added", "removed")} for f in self.parsed["files"]]
        source = self.spec.get("source", {})
        warnings = []
        total = source.get("total_files", len(files))
        if len(files) < total:
            warnings.append("本次仅审查 {} 个文件，原变更共 {} 个文件。其余文件需要另行复核。".format(len(files), total))
        for name in source.get("converted", []):
            warnings.append(name + " 的非 UTF-8 文本已按 GB18030 转码，请对照原文确认。")
        jobs = {role: dict(next="scan", raw=[], ready=[]) for role in roles}
        self.state.update(phase="review", roles=roles, jobs=jobs, files=files,
                          file_count=len(files), added=self.parsed["added"], removed=self.parsed["removed"],
                          warnings=warnings + self.parsed["warnings"])
        if not roles:
            self.state["coverage"] = analysis.coverage(self.parsed)
        return {"roles": roles, "files": len(files), "warnings": self.state["warnings"][:],
                "context_bytes": len(self._context().encode("utf-8")), "memory_hits": len(self.memories),
                "version": self.spec["version"], "skills": self.skills,
                "guidance": {role: guidance(self.skills, role) for role in roles}}

    def _warn_large(self):
        message = "候选超过 {} 项，仅发布优先级最高的结果，请拆分变更后复核。".format(MAX_CANDIDATES)
        if message not in self.state["warnings"]:
            self.state["warnings"].append(message)

    def _tool(self, role, job):
        if job["next"] == "scan":
            def receive(raw):
                if role == "reliability":
                    self._add_java_warnings()
                    self.state["coverage"] = analysis.coverage(self.parsed)
                if len(raw) > MAX_CANDIDATES:
                    self._warn_large()
                job["raw"] = sorted(raw, key=priority)[:MAX_CANDIDATES]
                job["next"] = ("prioritize" if self.advisor else "inspect") if raw else "done"
                self.state["observations"].append("{} 候选 {}".format(role, len(raw)))
                return {"count": len(raw), "candidates": list(map(location, job["raw"]))}

            return Action(role, "scan", "检查代码、配置及删除影响，标记有证据的位置。",
                          lambda: analysis.scan(self.parsed, role, self.skills), receive)
        if job["next"] == "prioritize":
            rules = sorted({item["rule"] for item in job["raw"]})
            context = self._context(role)

            def advise():
                if not self.advisor:
                    return None
                try:
                    return self.advisor.choose(role, rules, context, self.loop.seconds_left() * 0.7)
                except (OSError, ValueError, KeyError, TypeError, IndexError, http.client.HTTPException, RecursionError):
                    return None

            def prioritize(answer):
                job["next"] = "inspect"
                if not answer:
                    self.state["warnings"].append("本地模型未能给出有效动作，已使用离线证据检查。")
                    return {"fallback": True}
                job["suggestion"] = answer
                job["raw"].sort(key=lambda f: f["rule"] != answer["rule"])
                return answer

            return Action(role, "prioritize", "选择优先检查项并记录补充测试建议。", advise, prioritize)

        # A bounded batch is one tool call. Remaining work stays in the JSON checkpoint.
        batch = job["raw"][:8]

        def inspect():
            return [analysis.enrich(self.parsed, candidate, self.skills) for candidate in batch]

        def record(enriched):
            for item in enriched:
                suggestion = job.get("suggestion")
                if suggestion and suggestion["rule"] == item["rule"]:
                    item["model_test"] = suggestion["test"]
            job["ready"].extend(enriched)
            del job["raw"][:len(batch)]
            job["next"] = "inspect" if job["raw"] else "done"
            self.state["observations"].append("{} 补充 {} 条依据".format(role, len(enriched)))
            return {"count": len(enriched), "remaining": len(job["raw"]),
                    "evidence": [{**location(f), "evidence": f.get("evidence")} for f in enriched]}

        return Action(role, "inspect", "核对原文位置，整理证据、修复和测试建议。", inspect, record)

    def _blind_review(self):
        return [analysis.critique(self.parsed, {k: f.get(k) for k in BLIND_FIELDS}, self.skills)
                for f in self.state["pending"]]

    def _add_java_warnings(self):
        for message in self.parsed.java_warnings:
            if message not in self.state["warnings"]:
                self.state["warnings"].append(message)

    def _triage(self, decisions):
        self._add_java_warnings()
        state = self.state
        returns = []
        reviews = []
        for finding, decision in zip(state["pending"], decisions):
            reviews.append({**location(finding), **decision})
            if decision["passed"]:
                state["findings"].append(dict(finding, gates=decision["gates"]))
            else:
                returns.append({"candidate": finding, "reason": decision["reason"]})
        state["pending"] = []
        state["feedback"] = [entry["reason"] for entry in returns]
        if returns and state["rounds"] < MAX_REWORK:
            state.update(phase="reflect", returns=returns)
        else:
            state.update(phase="repair", returns=[], rejected=[
                {**location(entry["candidate"]), "reason": entry["reason"]} for entry in returns])
        return {"round": state["rounds"], "accepted": len(decisions) - len(returns),
                "returned": len(returns), "decisions": reviews}

    def _refine(self):
        updates = []
        for item in self.state["returns"]:
            original = item["candidate"]
            changed = analysis.refine(self.parsed, original, item["reason"], self.skills)
            if "model_test" in original:
                changed["model_test"] = original["model_test"]
            updates.append(changed)
        return updates

    def _recheck(self, refinements):
        self.state.update(phase="critic", returns=[], pending=refinements, rounds=self.state["rounds"] + 1)
        return {"round": self.state["rounds"], "targets": list(map(location, refinements)),
                "instructions": self.state["feedback"], "context_bytes": len(self._context().encode("utf-8"))}

    def _finish(self, repair):
        state = self.state
        counts = empty_counts()
        state["findings"].sort(key=priority)
        for finding in state["findings"]:
            counts[finding["severity"]] += 1
        if counts["high"]:
            verdict = "block"
        elif (state["findings"] or state["rejected"] or state["warnings"] or not state["roles"]
              or any(item["status"] != "checked" for item in state.get("coverage", ()))):
            verdict = "review"
        else:
            verdict = "pass"
        state.update(phase="done", counts=counts, verdict=verdict, repair=repair)
        return dict(counts=counts, verdict=verdict, verified=repair["verified"],
                    fixed=repair["fixed"], summary=repair["summary"])
