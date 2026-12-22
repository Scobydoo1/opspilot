"""evals/k6_baseline.py: the in-cluster k6 run that gives the README its p95."""

import json

import pytest

from chaos.executor import KubectlExecutor
from evals import k6_baseline


def test_manifest_runs_k6_then_prints_the_summary_after_a_marker():
    job = k6_baseline.manifest(KubectlExecutor(context="kind-opspilot"), rate=20, duration="2m")
    assert job["metadata"]["name"] == k6_baseline.JOB != "k6-load"  # never the chaos load job
    c = job["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e["value"] for e in c["env"]}
    assert env["RATE"] == "20" and env["DURATION"] == "2m" and env["TARGET"] == "http://gateway:8000"
    assert c["command"][:2] == ["sh", "-c"]
    script = c["command"][2]
    assert script.index("k6 run") < script.index(k6_baseline.MARKER) < script.index(f"cat {env['SUMMARY_FILE']}")
    assert job["spec"]["template"]["spec"]["securityContext"]["runAsNonRoot"] is True


def test_extract_summary_reads_the_json_after_the_marker():
    summary = {"metrics": {"http_req_duration": {"values": {"p(95)": 41.2}}}}
    logs = ("running (2m00s), 00/40 VUs\np95=41ms rate=20.0/s failed=0.00%\n"
            f"{k6_baseline.MARKER}\n{json.dumps(summary, indent=1)}\n")
    assert k6_baseline.extract_summary(logs) == summary


@pytest.mark.parametrize("logs", ["no marker at all\n", f"{k6_baseline.MARKER}\nnot json\n"])
def test_extract_summary_refuses_logs_without_a_summary(logs):
    with pytest.raises(ValueError):
        k6_baseline.extract_summary(logs)
