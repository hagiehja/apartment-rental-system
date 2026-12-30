"""Local-only lifecycle. The CLI can stop its own instance without terminating any other process."""
import http.client
import json
from pathlib import Path
import re
import webbrowser


def _marker(database, port, instance):
    folder = Path(database).resolve().parent
    return folder / "prism-{}-{}.control".format(port, instance)


def _existing(database, port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/healthz")
        response = conn.getresponse()
        if response.status != 200:
            return None
        body = json.loads(response.read(4096))
        instance = body.get("instance") if isinstance(body, dict) else None
        if not isinstance(instance, str) or not re.fullmatch("[0-9a-f]{32}", instance):
            return None
        path = _marker(database, port, instance)
        if path.is_file() and not path.is_symlink() and path.read_bytes() == instance.encode("ascii"):
            return path
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        conn.close()


def stop(database, port):
    marker = _existing(database, port)
    if not marker:
        raise ValueError("未找到此目录启动的本地 Prism 服务。")
    marker.unlink()
    print("已请求停止本地工作台，审查历史将保留。")


def serve(app, args, container=False):
    from .web import server
    desktop = not container and not app.store.db.postgres
    url = "http://127.0.0.1:{}/".format(args.port)
    try:
        httpd = server(app, args.port, container=container)
    except OSError:
        if args.open and desktop and _existing(args.db, args.port):
            webbrowser.open(url)
            return
        raise
    with httpd:
        app.store.memory.gc(app.tenant)
        if not args.no_demo:
            app.ensure_demo()
        marker = None
        if desktop:
            marker = _marker(args.db, args.port, httpd.instance)
            with marker.open("xb") as f:
                f.write(httpd.instance.encode("ascii"))
        try:
            print("Prism 棱镜  " + url + "  按 Ctrl+C 停止", flush=True)
            if args.open:
                webbrowser.open(url)
            if not desktop:
                httpd.serve_forever()
                return
            httpd.timeout = 0.5
            httpd.daemon_threads = False
            while marker.exists():
                httpd.handle_request()
        finally:
            if marker:
                marker.unlink(missing_ok=True)
