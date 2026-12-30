"""Small transaction boundary shared by the SQLite and PostgreSQL stores."""
import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


class Conflict(RuntimeError):
    """A run lease or policy revision changed while this caller was working."""


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)


def stamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS pr_runs (
        id TEXT PRIMARY KEY, tenant TEXT NOT NULL, repo TEXT NOT NULL, created TEXT NOT NULL,
        spec TEXT NOT NULL, snapshot TEXT NOT NULL, summary TEXT NOT NULL,
        status TEXT NOT NULL, seq INTEGER NOT NULL DEFAULT 0, owner TEXT,
        expiry DOUBLE PRECISION NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS pr_timeline ON pr_runs(tenant, archived, created DESC)",
    "CREATE INDEX IF NOT EXISTS pr_claims ON pr_runs(tenant, status, expiry)",
    """CREATE TABLE IF NOT EXISTS pr_reruns (
        tenant TEXT NOT NULL, parent_id TEXT NOT NULL REFERENCES pr_runs(id),
        run_id TEXT NOT NULL REFERENCES pr_runs(id), PRIMARY KEY(tenant, parent_id)
    )""",
    """CREATE TABLE IF NOT EXISTS pr_github (
        tenant TEXT PRIMARY KEY, repo TEXT NOT NULL, revision TEXT NOT NULL, body TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS pr_github_results (
        tenant TEXT NOT NULL, repo_id TEXT NOT NULL, target TEXT NOT NULL,
        run_id TEXT NOT NULL REFERENCES pr_runs(id), PRIMARY KEY(tenant, repo_id, target)
    )""",
    """CREATE TABLE IF NOT EXISTS pr_events (
        run_id TEXT REFERENCES pr_runs(id), seq INTEGER NOT NULL, event TEXT NOT NULL,
        PRIMARY KEY (run_id, seq)
    )""",
    """CREATE TABLE IF NOT EXISTS pr_memory (
        id TEXT PRIMARY KEY, tenant TEXT NOT NULL, repo TEXT NOT NULL, run_id TEXT NOT NULL,
        layer TEXT NOT NULL, content TEXT NOT NULL, created DOUBLE PRECISION NOT NULL,
        expiry DOUBLE PRECISION NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS pr_memory_scope ON pr_memory(tenant, repo, layer, created DESC)",
    """CREATE TABLE IF NOT EXISTS pr_feedback (
        tenant TEXT NOT NULL, run_id TEXT REFERENCES pr_runs(id), kind TEXT NOT NULL,
        rule TEXT NOT NULL, finding_id TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY (tenant, run_id, kind, rule, finding_id)
    )""",
    """CREATE TABLE IF NOT EXISTS pr_feedback_stages (
        tenant TEXT NOT NULL, run_id TEXT NOT NULL, kind TEXT NOT NULL,
        rule TEXT NOT NULL, finding_id TEXT NOT NULL, stage TEXT NOT NULL,
        PRIMARY KEY (tenant, run_id, kind, rule, finding_id),
        FOREIGN KEY (tenant, run_id, kind, rule, finding_id)
        REFERENCES pr_feedback(tenant, run_id, kind, rule, finding_id)
    )""",
    """CREATE TABLE IF NOT EXISTS pr_heads (
        tenant TEXT PRIMARY KEY, active INTEGER NOT NULL, epoch INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS pr_activations (
        tenant TEXT NOT NULL, epoch INTEGER NOT NULL, version INTEGER NOT NULL,
        previous_epoch INTEGER, created_at TEXT NOT NULL,
        PRIMARY KEY (tenant, epoch)
    )""",
    """CREATE TABLE IF NOT EXISTS pr_versions (
        tenant TEXT NOT NULL, version INTEGER NOT NULL, parent INTEGER, skills TEXT NOT NULL,
        created_at TEXT NOT NULL, PRIMARY KEY (tenant, version), UNIQUE (tenant, skills)
    )""",
    """CREATE TABLE IF NOT EXISTS pr_reports (
        id TEXT PRIMARY KEY, tenant TEXT NOT NULL, created DOUBLE PRECISION NOT NULL,
        body TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS pr_reports_scope ON pr_reports(tenant, created DESC)",
)


class Database:
    """One connection per short transaction. Never hold it during tool calls."""

    def __init__(self, location, clock=time.time):
        self.clock = clock
        self.location = str(location)
        self.postgres = self.location.startswith(("postgresql://", "postgres://"))
        self.backend = "postgres" if self.postgres else "sqlite"
        self.lock = " FOR UPDATE" if self.postgres else ""
        if not self.postgres:
            if self.location == ":memory:":
                raise ValueError("检查点需要磁盘数据库。")
            Path(self.location).parent.mkdir(exist_ok=True, parents=True)
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            finally:
                conn.close()
        with self.transaction(write=True) as sql:
            if self.postgres:
                sql("SELECT pg_advisory_xact_lock(178342791)")  # Serialize schema setup on worker start.
            for statement in SCHEMA:
                sql(statement)

    def _connect(self):
        if self.postgres:
            try:
                import psycopg
                from psycopg.rows import dict_row
            except ImportError as exc:
                raise RuntimeError("PostgreSQL 需要安装 requirements-services.txt。") from exc
            return psycopg.connect(self.location, row_factory=dict_row, connect_timeout=8)
        conn = sqlite3.connect(self.location, timeout=12, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def transaction(self, write=False):
        conn = self._connect()
        try:
            if not self.postgres:
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")

            def sql(statement, params=()):
                # Only application-owned, parameterized SQL uses this adapter.
                if self.postgres:
                    statement = statement.replace("?", "%s")
                return conn.execute(statement, params)

            yield sql
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
