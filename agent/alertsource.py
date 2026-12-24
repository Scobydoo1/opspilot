"""Build an Alertmanager webhook (v4) payload by polling the Alertmanager API v2.

Used by `agent.cli --from-alertmanager` (make demo) and the k8s eval, so they
do not depend on the webhook route being reachable from inside kind.
"""

from __future__ import annotations

import os
import time

import httpx

from mcp_server.system import system

# Only alerts with the label from system.yaml count (the sample's rules carry opspilot="true");
# kube-prometheus-stack's default rules (KubePodCrashLooping, ...) also fire for pods in the
# namespace but are left out.


def active_alerts(http: httpx.Client, url: str) -> list[dict]:
    resp = http.get(f"{url.rstrip('/')}/api/v2/alerts",
                    params={"active": "true", "silenced": "false", "inhibited": "false",
                            "filter": system().alert_filters})
    resp.raise_for_status()
    return resp.json()


def to_payload(alerts: list[dict], group_key: str) -> dict:
    return {"version": "4", "status": "firing", "receiver": "opspilot-agent", "groupKey": group_key,
            "commonLabels": {"namespace": system().namespace}, "truncatedAlerts": 0,
            "alerts": [{"status": "firing", "labels": a.get("labels", {}), "annotations": a.get("annotations", {}),
                        "startsAt": a.get("startsAt"), "fingerprint": a.get("fingerprint")} for a in alerts]}


def wait_for_alerts(url: str | None = None, alertnames=None, timeout_s: float = 480, poll_s: float = 10,
                    http: httpx.Client | None = None, sleep=time.sleep, clock=time.monotonic,
                    print_fn=lambda *_: None) -> dict | None:
    """Poll until an alert (optionally one of `alertnames`) fires; return the payload or None on timeout."""
    url = url or os.environ.get("ALERTMANAGER_URL", "http://localhost:9093")
    http = http or httpx.Client(timeout=10)
    wanted = set(alertnames or [])
    deadline = clock() + timeout_s
    while True:
        try:
            alerts = active_alerts(http, url)
        except httpx.HTTPError as exc:
            print_fn(f"[opspilot] alertmanager not reachable yet ({exc}); is `make port-forward` running?")
            alerts = []
        if alerts and (not wanted or any(a.get("labels", {}).get("alertname") in wanted for a in alerts)):
            names = sorted({a.get("labels", {}).get("alertname", "?") for a in alerts})
            return to_payload(alerts, f"poll-{'-'.join(names)}-{int(time.time())}")
        if clock() >= deadline:
            return None
        print_fn(f"[opspilot] waiting for alerts{' ' + ', '.join(sorted(wanted)) if wanted else ''} ...")
        sleep(poll_s)
