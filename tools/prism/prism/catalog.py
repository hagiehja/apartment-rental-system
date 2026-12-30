"""Tenant policy registry. Version changes use a monotonic epoch to reject stale evaluations."""
import json
from uuid import uuid4

from .database import Conflict, encode, stamp
from .memory import Memory
from .policy import validate_skills


class Catalog:
    def __init__(self, db):
        self.db = db

    def _ensure(self, sql, tenant):
        sql("INSERT INTO pr_heads VALUES(?,1,0) ON CONFLICT(tenant) DO NOTHING", (tenant,))
        sql("INSERT INTO pr_versions VALUES(?,1,NULL,?,?) ON CONFLICT(tenant,version) DO NOTHING",
            (tenant, encode({"enable": [], "suppress": []}), stamp(self.db.clock())))
        sql("INSERT INTO pr_activations VALUES(?,0,1,NULL,?) ON CONFLICT(tenant,epoch) DO NOTHING",
            (tenant, stamp(self.db.clock())))

    @staticmethod
    def _version(row):
        return dict(version="v" + str(row["version"]),
                    parent="v" + str(row["parent"]) if row["parent"] else None,
                    skills=json.loads(row["skills"]), created_at=row["created_at"])

    def _active(self, sql, tenant, lock=False):
        row = sql("SELECT v.*, h.epoch FROM pr_heads h JOIN pr_versions v "
                  "ON h.tenant=v.tenant AND h.active=v.version WHERE h.tenant=?" +
                  (self.db.lock if lock else ""), (tenant,)).fetchone()
        if row is None:
            return None
        previous = self._previous(sql, tenant, row["epoch"])
        return dict(self._version(row), epoch=row["epoch"],
                    rollback_to="v" + str(previous["version"]) if previous else None)

    @staticmethod
    def _previous(sql, tenant, epoch):
        return sql("SELECT prev.version,prev.previous_epoch FROM pr_activations cur "
                   "JOIN pr_activations prev ON cur.tenant=prev.tenant AND cur.previous_epoch=prev.epoch "
                   "WHERE cur.tenant=? AND cur.epoch=?", (tenant, epoch)).fetchone()

    def _activate(self, sql, tenant, epoch, number, previous):
        sql("INSERT INTO pr_activations VALUES(?,?,?,?,?)",
            (tenant, epoch + 1, number, previous, stamp(self.db.clock())))
        sql("UPDATE pr_heads SET active=?, epoch=epoch+1 WHERE tenant=?", (number, tenant))

    def active(self, tenant):
        with self.db.transaction() as sql:
            policy = self._active(sql, tenant)
            if policy:
                return policy
        with self.db.transaction(write=True) as sql:
            self._ensure(sql, tenant)
            return self._active(sql, tenant)

    def versions(self, tenant):
        self.active(tenant)
        with self.db.transaction() as sql:
            return [self._version(row) for row in
                    sql("SELECT * FROM pr_versions WHERE tenant=? ORDER BY version DESC", (tenant,))]

    def promote(self, tenant, base, skills, report=None):
        skills = validate_skills(skills)
        body = encode(skills)
        with self.db.transaction(write=True) as sql:
            current = self._active(sql, tenant, lock=True)
            if not current or current["epoch"] != base["epoch"] or current["version"] != base["version"]:
                raise Conflict("评测期间策略已变更，请重新评测。")
            if current["skills"] == skills:
                raise Conflict("当前版本已包含这些规则。")
            prior = sql("SELECT version FROM pr_versions WHERE tenant=? AND skills=?",
                        (tenant, body)).fetchone()
            if prior:
                number = prior["version"]
            else:
                number = sql("SELECT MAX(version) AS n FROM pr_versions WHERE tenant=?",
                             (tenant,)).fetchone()["n"] + 1
                sql("INSERT INTO pr_versions VALUES(?,?,?,?,?)",
                    (tenant, number, int(current["version"][1:]), body, stamp(self.db.clock())))
            self._activate(sql, tenant, current["epoch"], number, current["epoch"])
            if report is not None:
                self._record_report(sql, tenant, dict(report, activated="v" + str(number)))
            return self._active(sql, tenant)

    def rollback(self, tenant):
        with self.db.transaction(write=True) as sql:
            current = self._active(sql, tenant, lock=True)
            if not current or not current["rollback_to"]:
                raise Conflict("当前策略没有可回滚的父版本。")
            previous = self._previous(sql, tenant, current["epoch"])
            self._activate(sql, tenant, current["epoch"], previous["version"], previous["previous_epoch"])
            return self._active(sql, tenant)

    def feedback(self, tenant, record, memory_hint=None):
        with self.db.transaction(write=True) as sql:
            row = sql("SELECT id,repo FROM pr_runs WHERE id=? AND tenant=?",
                      (record["run_id"], tenant)).fetchone()
            if not row:
                raise KeyError("未找到审查记录。")
            created = sql("INSERT INTO pr_feedback VALUES(?,?,?,?,?,?,?) "
                          "ON CONFLICT(tenant,run_id,kind,rule,finding_id) DO NOTHING",
                          (tenant, record["run_id"], record["kind"], record["rule"],
                           record["finding_id"], record["note"], stamp(self.db.clock()))).rowcount == 1
            if created and memory_hint:
                Memory(self.db)._put(sql, tenant, row["repo"], record["run_id"], "semantic",
                                     memory_hint, 90 * 86400)
            if created and "stage" in record:
                sql("INSERT INTO pr_feedback_stages VALUES(?,?,?,?,?,?)",
                    (tenant, record["run_id"], record["kind"], record["rule"],
                     record["finding_id"], record["stage"]))
            return created

    def trace_clusters(self, tenant):
        with self.db.transaction() as sql:
            return [dict(row) for row in sql(
                "SELECT kind,rule,stage,COUNT(*) AS count FROM pr_feedback_stages WHERE tenant=? "
                "GROUP BY kind,rule,stage ORDER BY count DESC,rule,kind,stage", (tenant,))]

    def feedback_for(self, tenant, run_id):
        with self.db.transaction() as sql:
            return [dict(row) for row in sql(
                "SELECT kind,rule,finding_id,note,created_at FROM pr_feedback "
                "WHERE tenant=? AND run_id=? ORDER BY created_at", (tenant, run_id))]

    def clusters(self, tenant):
        with self.db.transaction() as sql:
            return [dict(row) for row in sql(
                "SELECT kind,rule,COUNT(*) AS count FROM pr_feedback WHERE tenant=? "
                "GROUP BY kind,rule ORDER BY count DESC,rule,kind", (tenant,))]

    def _record_report(self, sql, tenant, report):
        now = self.db.clock()
        sql("INSERT INTO pr_reports VALUES(?,?,?,?)",
            (uuid4().hex, tenant, now, encode(dict(report, created_at=stamp(now)))))

    def record_report(self, tenant, report):
        with self.db.transaction(write=True) as sql:
            self._record_report(sql, tenant, report)

    def latest_report(self, tenant):
        with self.db.transaction() as sql:
            row = sql("SELECT body FROM pr_reports WHERE tenant=? ORDER BY created DESC LIMIT 1",
                      (tenant,)).fetchone()
            return json.loads(row["body"]) if row else None
