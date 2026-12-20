import json
import urllib.request

from agent.webhook import AlertQueue, start_server

PAYLOAD = {"version": "4", "groupKey": "{}:{alertname=\"HighErrorRate\"}", "status": "firing",
           "alerts": [{"status": "firing", "labels": {"alertname": "HighErrorRate", "service": "orders"}}]}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_dedupe_by_group_key():
    clock = Clock()
    q = AlertQueue(dedupe_s=600, clock=clock)
    assert q.offer(PAYLOAD) == "queued"
    assert q.offer(PAYLOAD) == "duplicate"
    clock.t += 601
    assert q.offer(PAYLOAD) == "queued"
    assert q.size() == 2


def test_resolved_and_malformed_ignored():
    q = AlertQueue()
    assert q.offer({**PAYLOAD, "status": "resolved"}) == "ignored"
    assert q.offer({"nope": 1}) == "ignored"
    assert q.size() == 0


def test_other_namespace_ignored():
    q = AlertQueue()
    other = {**PAYLOAD, "groupKey": "x", "commonLabels": {"namespace": "kube-system"}}
    assert q.offer(other) == "ignored"


def test_http_post_queues_alert():
    q = AlertQueue()
    server, thread = start_server(0, q, host="127.0.0.1")
    try:
        port = server.server_address[1]
        req = urllib.request.Request(f"http://127.0.0.1:{port}/alerts", data=json.dumps(PAYLOAD).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 202 and json.loads(resp.read())["result"] == "queued"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
            assert resp.status == 200
        assert q.get(timeout=1)["groupKey"] == PAYLOAD["groupKey"]
        bad = urllib.request.Request(f"http://127.0.0.1:{port}/alerts", data=b"{not json", method="POST")
        try:
            urllib.request.urlopen(bad, timeout=5)
            raise AssertionError("expected 400")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
    finally:
        server.shutdown()
