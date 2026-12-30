"""Durable run queue, fenced leases, per-stage checkpoints and ordered event log."""
import json
import time
from uuid import uuid4

from .binding import link_run
from .catalog import Catalog
from .database import Conflict, Database, encode, stamp
from .memory import Memory


def empty_counts():
    return {"high": 0, "medium": 0, "low": 0}


def _summary(run_id, spec, created):
    summary = dict(id=run_id, repo=spec["repo"], title=spec["title"], created_at=created,
                   version=spec["version"], status="queued", verdict="pending", duration_ms=0,
                   added=0, removed=0, file_count=0, counts=empty_counts())
    total = spec.get("source", {}).get("total_files")
    if total:
        summary["total_files"] = total
    return summary


class Store:
    def __init__(self, location, clock=time.time):
        self.db = Database(location, clock)
        self.memory = Memory(self.db)
        self.catalog = Catalog(self.db)
        self.clock = clock

    def create(self, tenant, spec, *, github_revision=None):
        run_id = uuid4().hex
        now = stamp(self.clock())
        with self.db.transaction(write=True) as sql:
            sql("INSERT INTO pr_runs(id, tenant, repo, created, spec, snapshot, summary, status) "
                "VALUES(?,?,?,?,?,'{}',?,'queued')",
                (run_id, tenant, spec["repo"], now, encode(spec), encode(_summary(run_id, spec, now))))
            if "rerun_of" in spec:
                parent = spec["rerun_of"]
                self._row(sql, tenant, parent, "id")
                sql("INSERT INTO pr_reruns(tenant,parent_id,run_id) VALUES(?,?,?) "
                    "ON CONFLICT(tenant,parent_id) DO UPDATE SET run_id=excluded.run_id",
                    (tenant, parent, run_id))
            if "source" in spec and ("rerun_of" not in spec or github_revision is not None):
                link_run(sql, self.db.lock, tenant, github_revision, spec["source"], run_id)
        return run_id

    def latest_rerun(self, tenant, run_id):
        with self.db.transaction() as sql:
            # Every edge points to a newly allocated run. Traverse through archived
            # intermediates but only offer a visible report as the destination.
            row = sql("WITH RECURSIVE chain(run_id,depth) AS ("
                      "SELECT run_id,1 FROM pr_reruns WHERE tenant=? AND parent_id=? "
                      "UNION ALL SELECT l.run_id,c.depth+1 FROM pr_reruns l "
                      "JOIN chain c ON c.run_id=l.parent_id WHERE l.tenant=?) "
                      "SELECT c.run_id FROM chain c JOIN pr_runs r ON r.id=c.run_id "
                      "WHERE r.tenant=? AND r.archived=0 ORDER BY c.depth DESC LIMIT 1",
                      (tenant, run_id, tenant, tenant)).fetchone()
            return row["run_id"] if row else None

    def _row(self, sql, tenant, run_id, fields="*", lock=False):
        row = sql("SELECT " + fields + " FROM pr_runs WHERE tenant=? AND id=?" +
                  (self.db.lock if lock else ""), (tenant, run_id)).fetchone()
        if not row:
            raise KeyError("未找到审查记录。")
        return row

    def load(self, tenant, run_id, trace=True):
        with self.db.transaction() as sql:
            row = self._row(sql, tenant, run_id)
            events = []
            if trace:
                events = [json.loads(e["event"]) for e in sql(
                    "SELECT event FROM pr_events WHERE run_id=? AND seq<=? ORDER BY seq",
                    (run_id, row["seq"]))]
            return dict(id=run_id, spec=json.loads(row["spec"]), state=json.loads(row["snapshot"]),
                        summary=json.loads(row["summary"]), status=row["status"], trace=events,
                        expired=row["status"] == "running" and row["expiry"] <= self.clock(),
                        archived=bool(row["archived"]))

    def history(self, tenant, limit=50, offset=0):
        with self.db.transaction() as sql:
            total = sql("SELECT COUNT(*) AS n FROM pr_runs WHERE tenant=? AND archived=0",
                        (tenant,)).fetchone()["n"]
            rows = sql("SELECT summary,expiry FROM pr_runs WHERE tenant=? AND archived=0 "
                       "ORDER BY created DESC, id DESC LIMIT ? OFFSET ?", (tenant, limit, offset))
            items = []
            for row in rows:
                summary = json.loads(row["summary"])
                if summary["status"] == "running" and row["expiry"] <= self.clock():
                    summary["status"] = "paused"
                items.append(summary)
            return items, total

    def claim(self, tenant, run_id, resume=False, lease=150):
        with self.db.transaction(write=True) as sql:
            row = self._row(sql, tenant, run_id, "status,expiry,summary", lock=True)
            ready = row["status"] == "queued" and not resume
            interrupted = row["status"] == "running" and row["expiry"] <= self.clock()
            retry = resume and row["status"] in ("paused", "dead")
            if not (ready or interrupted or retry):
                raise Conflict("审查正在运行或已完成，无法重复领取。")
            token = uuid4().hex
            summary = dict(json.loads(row["summary"]), status="running")
            sql("UPDATE pr_runs SET owner=?, expiry=?, status='running', summary=? WHERE id=?",
                (token, self.clock() + lease, encode(summary), run_id))
            return token

    def save(self, tenant, run_id, token, state, events, status="running", lease=150):
        if status not in {"running", "completed", "paused", "dead"}:
            raise ValueError("无效的运行状态。")
        with self.db.transaction(write=True) as sql:
            row = self._row(sql, tenant, run_id, "owner,seq,repo,summary,expiry", lock=True)
            if not token or row["owner"] != token or row["expiry"] <= self.clock():
                raise Conflict("任务租约已过期，请重新领取。")
            seq = row["seq"]
            for event in events:
                seq += 1
                data = dict({"data": {}, "at": stamp(self.clock()), "elapsed_ms": state.get("duration_ms", 0)},
                            **event)
                data["seq"] = seq
                sql("INSERT INTO pr_events VALUES(?,?,?)", (run_id, seq, encode(data)))
            summary = json.loads(row["summary"])
            for key in ("verdict", "duration_ms", "counts", "added", "removed", "file_count"):
                if key in state:
                    summary[key] = state[key]
            summary["status"] = status
            active = status == "running"
            sql("UPDATE pr_runs SET snapshot=?,summary=?,status=?,seq=?,owner=?,expiry=? WHERE id=?",
                (encode(state), encode(summary), status, seq, token if active else None,
                 self.clock() + lease if active else 0, run_id))
            scope = (tenant, row["repo"], run_id)
            if status == "completed":
                self.memory.clear_working(sql, *scope)
                rules = sorted({f["rule"] for f in state.get("findings", [])})
                content = "审查结论 {}，命中规则 {}。".format(summary["verdict"], "、".join(rules) or "无")
                self.memory._put(sql, *scope, "episodic", content, 30 * 86400)
            else:
                content = "阶段 {}，已执行 {} 步。".format(state.get("phase"), state.get("steps", 0))
                self.memory._put(sql, *scope, "working", content, 86400)

    def recoverable(self, tenant, limit=100):
        with self.db.transaction() as sql:
            return [row["id"] for row in sql(
                "SELECT id FROM pr_runs WHERE tenant=? AND (status='queued' OR "
                "(status='running' AND expiry<=?)) ORDER BY created LIMIT ?",
                (tenant, self.clock(), limit))]

    def dead_letters(self, tenant):
        with self.db.transaction() as sql:
            rows = sql("SELECT id,snapshot FROM pr_runs WHERE tenant=? AND status='dead' "
                       "ORDER BY created DESC LIMIT 200", (tenant,))
            items = []
            for row in rows:
                state = json.loads(row["snapshot"])
                items.append(dict(id=row["id"], phase=state.get("phase"), error=state.get("error"),
                                  steps=state.get("steps", 0)))
            return items

    def archive(self, tenant, run_id):
        with self.db.transaction(write=True) as sql:
            row = self._row(sql, tenant, run_id, "status", lock=True)
            if row["status"] != "completed":
                raise Conflict("仅可归档已完成的任务。")
            sql("UPDATE pr_runs SET archived=1 WHERE id=?", (run_id,))

    def statistics(self, tenant):
        with self.db.transaction() as sql:
            rows = sql("SELECT status, COUNT(*) AS n, SUM(seq) AS events FROM ("
                       "SELECT CASE WHEN status='running' AND expiry<=? THEN 'paused' ELSE status END AS status, "
                       "seq FROM pr_runs WHERE tenant=?) AS effective GROUP BY status", (self.clock(), tenant))
            return {row["status"]: dict(count=row["n"], events=row["events"]) for row in rows}
