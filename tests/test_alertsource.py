import httpx

from agent.alertsource import wait_for_alerts

FIRING = [{"labels": {"alertname": "HighErrorRate", "service": "orders", "namespace": "opspilot"},
           "annotations": {"summary": "5xx"}, "startsAt": "2026-12-21T10:00:00Z", "fingerprint": "abc"}]


def client(responses):
    calls = []

    def handler(request):
        calls.append(request)
        # only OpsPilot's own rules, not kube-prometheus-stack's defaults for pods in the namespace (P1)
        assert request.url.params.get_list("filter") == ['namespace="opspilot"', 'opspilot="true"']
        return httpx.Response(200, json=responses[min(len(calls) - 1, len(responses) - 1)])

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


def test_returns_payload_when_alert_fires():
    http, calls = client([[], FIRING])
    payload = wait_for_alerts("http://am", ["HighErrorRate"], timeout_s=60, http=http, sleep=lambda s: None)
    assert payload["status"] == "firing" and payload["alerts"][0]["labels"]["service"] == "orders"
    assert len(calls) == 2


def test_ignores_other_alerts_and_times_out():
    other = [{**FIRING[0], "labels": {"alertname": "PodRestartLoop"}}]
    http, _ = client([other])
    t = iter(range(0, 1000, 10))
    assert wait_for_alerts("http://am", ["HighErrorRate"], timeout_s=30, http=http, sleep=lambda s: None,
                           clock=lambda: next(t)) is None
