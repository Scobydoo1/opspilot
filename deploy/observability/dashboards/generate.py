"""Generate the Grafana dashboards shipped by the opspilot Helm chart.

Pure Python, no dependencies. Run from anywhere:
    python deploy/observability/dashboards/generate.py
Writes gateway.json, orders.json, payments.json into
deploy/helm/opspilot/dashboards/.
"""
import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "helm" / "opspilot" / "dashboards"
SERVICES = ["gateway", "orders", "payments"]
PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}


def ts_panel(pid, title, expr, unit, x, y, legend="{{service}}"):
    return {
        "id": pid, "type": "timeseries", "title": title, "datasource": PROM,
        "gridPos": {"h": 8, "w": 12, "x": x, "y": y},
        "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
        "targets": [{"refId": "A", "expr": expr, "legendFormat": legend, "datasource": PROM}],
    }


def logs_panel(pid, svc, y):
    return {
        "id": pid, "type": "logs", "title": f"{svc} logs", "datasource": LOKI,
        "gridPos": {"h": 10, "w": 24, "x": 0, "y": y},
        "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending"},
        "targets": [{"refId": "A", "expr": f'{{app="{svc}"}}', "datasource": LOKI}],
    }


def dashboard(svc):
    sel = f'namespace="opspilot",service="{svc}"'
    pod = f'namespace="opspilot",pod=~"{svc}-.*"'
    panels = [
        ts_panel(1, "Request rate", f"sum by (path) (rate(http_requests_total{{{sel}}}[2m]))", "reqps", 0, 0, "{{path}}"),
        # "or ... * 0": 0 instead of "No data" while the service has sent no 5xx
        ts_panel(2, "5xx ratio",
                 f'(sum(rate(http_requests_total{{{sel},status=~"5.."}}[2m])) or sum(rate(http_requests_total{{{sel}}}[2m])) * 0)'
                 f' / sum(rate(http_requests_total{{{sel}}}[2m]))',
                 "percentunit", 12, 0, "5xx ratio"),
        ts_panel(3, "p95 latency",
                 f"histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{{{sel}}}[5m])))",
                 "s", 0, 8, "p95"),
        ts_panel(4, "Container restarts", f"sum by (pod) (kube_pod_container_status_restarts_total{{{pod}}})",
                 "short", 12, 8, "{{pod}}"),
        ts_panel(5, "Memory working set",
                 f'sum by (pod) (container_memory_working_set_bytes{{{pod},container="{svc}"}})',
                 "bytes", 0, 16, "{{pod}}"),
        logs_panel(6, svc, 24),
    ]
    return {
        "uid": f"opspilot-{svc}", "title": f"OpsPilot - {svc}", "tags": ["opspilot"],
        "schemaVersion": 39, "version": 1, "editable": True, "refresh": "30s",
        "time": {"from": "now-1h", "to": "now"}, "panels": panels,
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for svc in SERVICES:
        path = OUT / f"{svc}.json"
        path.write_text(json.dumps(dashboard(svc), indent=2) + "\n", encoding="utf-8")
        print("wrote", path)


if __name__ == "__main__":
    main()
