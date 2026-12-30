import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from prism import analysis
from prism.queueing import StreamQueue
from prism.runtime import make_spec
from prism.service import Service, demo
from prism.store import Store


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(os.getenv("PRISM_TEST_DSN") or Path(self.tmp.name) / "queue.db")
        self.tenant = "q_" + uuid4().hex[:10]
        self.redis = Mock()
        self.redis.xautoclaim.return_value = ["0-0", [], []]
        self.queue = StreamQueue(self.redis, self.tenant)
        self.app = Service(self.store, self.tenant, queue=self.queue)

    def deliver(self, run_id, message="1-1"):
        self.redis.xreadgroup.return_value = [(self.queue.stream, [(message, {"run_id": run_id})])]
        self.assertTrue(self.queue.once(self.app))

    def test_id_only_enqueue_ack_and_duplicate_delivery(self):
        task = self.app.submit(demo())
        self.assertEqual(task["status"], "queued")
        self.redis.xadd.assert_called_once_with(self.queue.stream, {"run_id": task["id"]})
        self.deliver(task["id"])
        result = self.app.get(task["id"])
        self.assertEqual(result["status"], "completed")
        self.deliver(task["id"], "1-2")
        self.assertEqual(result, self.app.get(task["id"]))
        self.assertEqual(self.redis.pipeline.return_value.xack.call_count, 2)
        self.assertEqual(self.redis.pipeline.return_value.execute.call_count, 2)

    def test_reclaim_pending_and_transfer_dead(self):
        task = self.app.submit(demo())
        self.redis.xautoclaim.return_value = ["0-0", [("2-1", {"run_id": task["id"]})], []]
        with patch.object(analysis, "repair", side_effect=ValueError("oops")):
            self.assertTrue(self.queue.once(self.app))
        self.assertEqual(self.app.get(task["id"])["status"], "dead")
        self.redis.xreadgroup.assert_not_called()
        args = self.redis.pipeline.return_value.xadd.call_args.args
        self.assertEqual(args[0], self.queue.dead)
        self.assertNotIn("oops", str(args))
        self.assertNotIn("diff", str(args))

    def test_unknown_and_other_tenant_messages_do_not_run(self):
        other = Service(self.store, "another", queue=self.queue)
        victim = other.submit(demo())
        self.deliver(victim["id"])
        self.assertEqual(other.get(victim["id"])["status"], "queued")
        self.deliver("bad")
        self.assertEqual(self.redis.pipeline.return_value.xack.call_count, 2)

    def test_lost_message_is_recoverable_and_storage_failure_not_acked(self):
        run_id = self.store.create(self.tenant, make_spec(demo()["diff"]))
        self.queue.reconcile(self.app)
        self.redis.xadd.assert_called_with(self.queue.stream, {"run_id": run_id})
        with patch.object(self.app, "process", side_effect=OSError("storage unavailable")):
            with self.assertRaises(OSError):
                self.deliver(run_id)
        self.redis.pipeline.return_value.xack.assert_not_called()

    @unittest.skipUnless(os.getenv("PRISM_TEST_REDIS"), "未配置临时 Redis Streams")
    def test_real_stream(self):
        queue = StreamQueue.connect(os.environ["PRISM_TEST_REDIS"], self.tenant)
        self.addCleanup(queue.client.close)
        self.addCleanup(queue.client.delete, queue.stream, queue.dead)
        self.app.queue = queue
        run = self.app.submit(demo())
        self.assertTrue(queue.once(self.app))
        self.assertEqual(self.app.get(run["id"])["verdict"], "block")
        self.assertEqual(queue.client.xpending(queue.stream, queue.group)["pending"], 0)
        self.assertEqual(queue.client.xlen(queue.stream), 0)
        broken = self.app.submit(demo())
        with patch.object(analysis, "repair", side_effect=ValueError("failure")):
            self.assertTrue(queue.once(self.app))
        self.assertEqual(queue.client.xlen(queue.dead), 1)
        self.assertEqual(self.app.resume(broken["id"])["status"], "completed")
