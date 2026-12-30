"""Redis Streams transport. Database leases are authoritative for at-least-once delivery."""
import re
import socket
import sys
import time
from uuid import uuid4

from .database import Conflict


class StreamQueue:
    group = "prism-workers"

    def __init__(self, client, tenant):
        self.client = client
        self.tenant = tenant
        self.stream = "prism:{" + tenant + "}:runs"
        self.dead = "prism:{" + tenant + "}:dead"
        self.consumer = socket.gethostname() + "-" + uuid4().hex[:10]
        self.cursor = "0-0"
        self.transient = (OSError,)

    @classmethod
    def connect(cls, uri, tenant):
        try:
            import redis
        except ImportError as exc:
            raise RuntimeError("Redis Streams 需要安装 requirements-services.txt。") from exc
        client = redis.Redis.from_url(uri, socket_timeout=5, socket_connect_timeout=5, decode_responses=True)
        queue = cls(client, tenant)
        queue.transient = (OSError, redis.exceptions.RedisError)
        queue.ensure_group()
        return queue

    def ensure_group(self):
        try:
            self.client.xgroup_create(self.stream, self.group, id="0-0", mkstream=True)
        except self.transient as exc:
            if not str(exc).startswith("BUSYGROUP"):
                raise

    def push(self, run_id):
        try:
            self.client.xadd(self.stream, {"run_id": run_id})
            return True
        except self.transient:
            # Submission is already durable. Periodic reconciliation republishes missing messages.
            print("Redis 暂不可用，任务已保存，等待补投。", file=sys.stderr)
            return False

    def reconcile(self, app):
        for run_id in app.store.recoverable(app.tenant, limit=100):
            # Duplicate delivery is safe. Bound extra messages if multiple workers reconcile.
            marker = self.stream + ":repair:" + run_id
            if self.client.set(marker, "1", nx=True, ex=60):
                self.push(run_id)

    def _next(self):
        claimed = self.client.xautoclaim(self.stream, self.group, self.consumer,
                                         min_idle_time=160000, start_id=self.cursor, count=1)
        self.cursor = claimed[0]
        if claimed[1]:
            return claimed[1][0]
        items = self.client.xreadgroup(self.group, self.consumer, {self.stream: ">"}, count=1, block=1000)
        return items[0][1][0] if items else None

    def once(self, app):
        if app.tenant != self.tenant:
            raise ValueError("消费者租户与消息流不匹配。")
        entry = self._next()
        if not entry:
            return False
        message, fields = entry
        run_id = fields.get("run_id", "")
        dead = None
        if re.fullmatch("[0-9a-f]{32}", run_id):
            try:
                result = app.process(run_id)
            except (Conflict, KeyError):
                # Already processed, held by a worker or outside this tenant.
                pass
            else:
                if result.status == "dead":
                    failure = result.state["failure"]
                    dead = dict(run_id=run_id, phase=failure["phase"], exception=failure["exception"])
        transaction = self.client.pipeline(transaction=True)
        if dead:
            transaction.xadd(self.dead, dead, maxlen=2000)
        transaction.xack(self.stream, self.group, message)
        transaction.xdel(self.stream, message)
        transaction.execute()
        return True

    def work(self, app):
        print("Prism Redis Streams worker ready", flush=True)
        delay, reconcile_at, collect_at = 1, time.monotonic() + 10, 0
        while True:
            try:
                now = time.monotonic()
                if now >= reconcile_at:
                    self.ensure_group()
                    self.reconcile(app)
                    reconcile_at = now + 30
                if now >= collect_at:
                    app.store.memory.gc(self.tenant)
                    collect_at = now + 3600
                self.once(app)
                delay = 1
            except Exception as exc:
                # An infrastructure error leaves the message pending. Never ACK a failed DB write.
                print("队列操作失败，等待重试 " + type(exc).__name__, file=sys.stderr, flush=True)
                time.sleep(delay)
                delay = min(delay * 2, 30)
