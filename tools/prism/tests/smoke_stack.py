"""Black-box verification for an isolated, running Compose stack."""
import argparse
import http.client
import json
import time


def request(port, path, data=None):
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=12)
    try:
        payload = json.dumps(data).encode() if data is not None else None
        client.request("POST" if payload else "GET", path, payload, {"Content-Type": "application/json"})
        response = client.getresponse()
        raw = response.read()
        if response.status >= 400:
            raise RuntimeError("HTTP {} {}".format(response.status, path))
        return json.loads(raw)
    finally:
        client.close()


def verify(port, prometheus):
    initial = request(port, "/api/state")
    if initial["storage"] != "postgres":
        raise RuntimeError("请在独立的 Compose 测试栈运行该用例。")
    pending = request(port, "/api/runs", initial["demo"])
    print("POST", pending["id"], pending["status"], flush=True)
    for _ in range(80):
        run = request(port, "/api/runs/" + pending["id"])
        if run["status"] not in ("running", "queued"):
            break
        time.sleep(0.25)
    if (run["status"] != "completed" or run["verdict"] != "block" or not run["repair"]["verified"]
            or len(run["findings"]) != 3 or run["rounds"] != 1):
        raise AssertionError("订单审查未正常完成。")
    print(run["status"], run["verdict"], run["counts"], "events", len(run["trace"]), flush=True)
    for _ in range(25):
        targets = request(prometheus, "/api/v1/targets")["data"]["activeTargets"]
        ok = any(r["labels"]["job"] == "prism" and r["health"] == "up" for r in targets)
        metrics = request(prometheus, "/api/v1/query?query=prism_trace_events_total")["data"]["result"]
        if ok and any(float(row["value"][1]) >= len(run["trace"]) for row in metrics):
            print("Prometheus up", metrics)
            return
        time.sleep(1)
    raise AssertionError("未能从 Prometheus 查到工作台指标。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--prometheus", type=int, default=19090)
    args = parser.parse_args()
    verify(args.port, args.prometheus)
