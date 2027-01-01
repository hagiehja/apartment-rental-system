"""Loopback workbench. GitHub inputs are limited to public repository names and homepages."""
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from .database import Conflict, encode
from .github import GitHubError, validate_selection


STATIC = Path(__file__).resolve().parent / "static"
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}
RUN = re.compile(r"/api/runs/([a-f0-9]{32})(?:/(report|patch|resume|rerun|context))?")
MAX_REQUEST = 6 * 1024 * 1024 + 8192  # JSON can escape one character as six ASCII bytes.


class RequestError(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


class Handler(BaseHTTPRequestHandler):
    server_version = "Prism/1"
    sys_version = ""
    timeout = 15

    def log_message(self, *args):
        # Do not log query strings, Diff contents or user-controlled text.
        pass

    def _send(self, status, content, mime=None, filename=None):
        if mime is None:
            mime = "application/json"
            content = encode(content)
        raw = content if isinstance(content, bytes) else content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; object-src 'none'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'self'; connect-src 'self'")
        if filename:
            self.send_header("Content-Disposition", 'attachment; filename="' + filename + '"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _dispatch(self):
        self._read_payload = False
        try:
            url = urlsplit(self.path)
            if url.scheme or url.netloc:
                raise RequestError(400, "请使用相对路径。")
            hosts = self.headers.get_all("Host", [])
            if len(hosts) != 1:
                raise RequestError(403, "无效的主机地址。")
            host = hosts[0].lower()
            monitoring = url.path in {"/metrics", "/healthz"} and self.command in {"GET", "HEAD"}
            valid = re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?", host)
            if not valid and not (monitoring and re.fullmatch(r"app(?::[0-9]{1,5})?", host)):
                raise RequestError(403, "该主机地址未被允许。")
            if self.command == "POST":
                origin = self.headers.get("Origin")
                if (origin and origin.lower() != "http://" + host) or self.headers.get("Sec-Fetch-Site") == "cross-site":
                    raise RequestError(403, "不允许跨站写入。")
                if not self.server.slots.acquire(blocking=False):
                    raise RequestError(429, "已有多个任务正在执行，请稍后重试。")
                try:
                    return self._post(url.path, self._body())
                finally:
                    self.server.slots.release()
            return self._get(url.path, url.query)
        except (RequestError, GitHubError) as exc:
            self._send(exc.status, {"error": str(exc)})
            if self.command == "POST" and not self._read_payload:
                self._discard_small_body()
        except (KeyError, FileNotFoundError):
            self._send(404, {"error": "未找到审查记录或资源。"})
        except Conflict as exc:
            self._send(409, {"error": str(exc)})
        except (UnicodeError, json.JSONDecodeError, RecursionError):
            self._send(400, {"error": "需要有效的 UTF-8 JSON。"})
        except ValueError as exc:
            self._send(400, {"error": str(exc)[:300]})
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as exc:
            print("Prism HTTP error: " + type(exc).__name__, file=sys.stderr)
            self._send(500, {"error": "服务暂时不可用，请检查本地日志和数据库。"})

    do_GET = do_POST = do_HEAD = _dispatch

    def _discard_small_body(self):
        # Closing a socket with unread bytes can reset an already-sent 4xx on Windows.
        # Discard only unambiguous, small payloads. Never parse or dispatch them.
        sizes = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") or self.headers.get("Expect") or len(sizes) != 1
                or not re.fullmatch(r"[0-9]{1,5}", sizes[0]) or int(sizes[0]) > 65536):
            return
        try:
            self.connection.settimeout(0.25)
            self.rfile.read(int(sizes[0]))
        except OSError:
            pass
        finally:
            self.close_connection = True

    def _body(self):
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "仅支持 application/json。")
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"\d{1,10}", lengths[0]):
            raise RequestError(400, "缺少有效的内容长度。")
        size = int(lengths[0])
        if size > MAX_REQUEST:
            raise RequestError(413, "请求内容过大。")
        self._read_payload = True
        body = json.loads(self.rfile.read(size).decode("utf-8"))
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象。")
        return body

    def _get(self, path, query):
        app = self.server.app
        if path == "/healthz":
            app.store.statistics(app.tenant)
            return self._send(200, {"status": "ok", "storage": app.store.db.backend,
                                    "instance": self.server.instance})
        if path == "/metrics":
            return self._send(200, app.metrics(), "text/plain; version=0.0.4")
        if path == "/api/state":
            return self._send(200, app.state())
        if path == "/api/github":
            return self._send(200, {"binding": app.github.current()})
        if path == "/api/runs":
            params = parse_qs(query, max_num_fields=6)
            limit = int(params.get("limit", ["50"])[0])
            offset = int(params.get("offset", ["0"])[0])
            if not 1 <= limit <= 100 or not 0 <= offset <= 100000000:
                raise ValueError("分页范围无效。")
            rows, total = app.store.history(app.tenant, limit, offset)
            return self._send(200, dict(runs=rows, total=total))
        if path == "/api/evolution":
            return self._send(200, app.evolution())
        match = RUN.fullmatch(path)
        if match and match[2] not in ("resume", "rerun", "context"):
            task = app.get(match[1])
            if match[2] == "report":
                return self._send(200, task, filename="prism-" + match[1] + ".json")
            if match[2] == "patch":
                repair = task["repair"]
                if task["status"] != "completed" or not repair["verified"] or not repair["patch"]:
                    raise RequestError(404, "没有通过验证的补丁。")
                return self._send(200, repair["patch"], "text/x-diff", "prism-" + match[1] + ".patch")
            return self._send(200, task)
        if path == "/" or re.fullmatch(r"/static/[a-z][a-z0-9_-]*\.(?:js|css|svg)", path):
            file = STATIC / ("index.html" if path == "/" else path.split("/")[-1])
            return self._send(200, file.read_bytes(), TYPES[file.suffix])
        raise RequestError(404, "未找到资源。")

    def _post(self, path, body):
        app = self.server.app
        if path.startswith("/api/github/"):
            action = path[len("/api/github/"):]
            selection = {"revision", "kind", "id"}
            fields = {"bind": {"repo"}, "sync": {"revision"}, "unbind": {"revision"},
                      "branches": {"revision"}, "review": selection, "files": selection}
            if action not in fields:
                raise RequestError(404, "未找到此操作。")
            files = None
            if action == "review" and "files" in body:
                files = body.pop("files")
                validate_selection(files)
            if action == "sync" and "branch" in body:
                branch = body["branch"]
                if (not isinstance(branch, str) or not 1 <= len(branch) <= 255
                        or not branch.isprintable() or any(c.isspace() for c in branch)):
                    raise ValueError("请选择有效的提交分支。")
                fields["sync"].add("branch")
            if set(body) != fields[action] or not all(isinstance(v, str) and v for v in body.values()):
                raise ValueError("GitHub 操作参数无效。")
            if action == "files":
                listing = app.github.files(body["revision"], body["kind"], body["id"])
                return self._send(200, {"files": listing})
            if action == "branches":
                return self._send(200, {"branches": app.github.branches(body["revision"])})
            if action == "review":
                task = app.review_github(body["revision"], body["kind"], body["id"], files)
                return self._send(201, task)
            operation = {"bind": app.github.bind, "sync": app.github.sync, "unbind": app.github.unbind}
            return self._send(200, {"binding": operation[action](**body)})
        if path == "/api/runs":
            return self._send(201, app.submit(body))
        if path == "/api/feedback":
            return self._send(200, app.feedback(body))
        if path == "/api/evolve" and not set(body) - {"train"}:
            return self._send(200, app.evolve(body.get("train", False)))
        match = RUN.fullmatch(path)
        if match and match[2] == "context":
            if set(body) != {"files"}:
                raise ValueError("请选择要补全的文件。")
            validate_selection(body["files"])
            return self._send(201, app.rerun(match[1], context_files=body["files"]))
        if body:
            raise ValueError("该操作不接受这些参数。")
        if path == "/api/evaluate":
            return self._send(200, app.evaluate())
        if path == "/api/rollback":
            return self._send(200, app.rollback())
        if match and match[2] == "resume":
            return self._send(200, app.resume(match[1]))
        if match and match[2] == "rerun":
            return self._send(201, app.rerun(match[1]))
        raise RequestError(404, "未找到此操作。")


def server(app, port=8765, container=False):
    httpd = ThreadingHTTPServer(("0.0.0.0" if container else "127.0.0.1", port), Handler)
    httpd.app = app
    httpd.instance = uuid4().hex
    httpd.slots = threading.BoundedSemaphore(4)
    return httpd
