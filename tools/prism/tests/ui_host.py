"""Disposable loopback server for tests/ui/live.cjs. Never opens the user's database."""
import sys
import tempfile
import threading
from pathlib import Path

from prism.service import Service
from prism.store import Store
from prism.web import server


def run():
    with tempfile.TemporaryDirectory() as root:
        app = Service(Store(Path(root) / "browser.sqlite3"))
        app.ensure_demo()
        with server(app, port=0) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            print("http://127.0.0.1:{}/".format(httpd.server_port), flush=True)
            try:
                sys.stdin.readline()
            finally:
                httpd.shutdown()
                thread.join()


if __name__ == "__main__":
    run()
