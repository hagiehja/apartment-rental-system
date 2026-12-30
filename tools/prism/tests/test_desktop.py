import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest


class DesktopTests(unittest.TestCase):
    def test_desktop_run_stop_and_restart_preserves_history(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "my desk.sqlite3"
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            base = [sys.executable, "-X", "utf8", "-m", "prism", "--db", str(db)]
            env = {k: v for k, v in os.environ.items() if not k.startswith("PRISM_")}
            original = None
            for _ in range(2):
                process = subprocess.Popen(base + ["serve", "--port", str(port)],
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
                try:
                    for _ in range(60):
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                        try:
                            conn.request("GET", "/api/state")
                            body = json.loads(conn.getresponse().read())
                            break
                        except OSError:
                            time.sleep(0.1)
                        finally:
                            conn.close()
                    else:
                        self.fail("工作台启动失败。")
                    self.assertEqual(len(body["runs"]), 1)
                    current = body["runs"][0]["id"]
                    if original:
                        self.assertEqual(current, original)
                    original = current
                    command = subprocess.run(base + ["stop", "--port", str(port)], env=env, capture_output=True, timeout=8)
                    self.assertEqual(command.returncode, 0, command.stderr.decode("utf-8", "replace"))
                    process.wait(5)
                    self.assertEqual(process.returncode, 0)
                finally:
                    if process.poll() is None:
                        process.terminate()
                    process.communicate(timeout=5)
            self.assertFalse(list(db.parent.glob("*.control")))
