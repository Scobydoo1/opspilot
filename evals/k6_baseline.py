"""Baseline load test on the cluster, for the README's p95.

k6 runs inside kind as a Job (so no port-forward sits in the request path),
sends POST /orders to the gateway Service at a constant rate, with no fault
injected, then prints its JSON summary after a marker line. This script
collects that summary and writes it, with a meta.json, to
evals/results/<date>-k8s-k6-<rate>rps/:

    python -m evals.k6_baseline --context kind-opspilot --rate 20 --duration 2m
    python -m evals.report <results.csv ...> --readme README.md --k6-summary evals/results/<dir>/summary.json

The in-cluster traffic generator keeps running alongside, as in the eval.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from chaos.executor import K6_IMAGE, LOAD_CONFIGMAP, KubectlExecutor

ROOT = Path(__file__).resolve().parents[1]
JOB = "k6-baseline"
MARKER = "-----OPSPILOT-K6-SUMMARY-----"
SUMMARY_FILE = "/tmp/k6-summary.json"


def manifest(executor: KubectlExecutor, rate: int, duration: str) -> dict:
    """The chaos load Job, renamed, with a fixed duration, printing the summary at the end."""
    job = executor.job_manifest(rate)
    job["metadata"]["name"] = JOB
    labels = {"app": JOB, "app.kubernetes.io/part-of": "opspilot"}
    job["metadata"]["labels"] = labels
    job["spec"]["template"]["metadata"]["labels"] = labels
    c = job["spec"]["template"]["spec"]["containers"][0]
    c["env"] = [{"name": "RATE", "value": str(rate)}, {"name": "DURATION", "value": duration},
                {"name": "TARGET", "value": "http://gateway:8000"}, {"name": "SUMMARY_FILE", "value": SUMMARY_FILE}]
    c.pop("args", None)
    c["command"] = ["sh", "-c", f"k6 run /scripts/orders.js; status=$?; echo '{MARKER}'; cat {SUMMARY_FILE}; exit $status"]
    return job


def extract_summary(logs: str) -> dict:
    if MARKER not in logs:
        raise ValueError("no k6 summary in the job logs (did k6 start?)")
    try:
        return json.loads(logs.split(MARKER, 1)[1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"the k6 summary after the marker is not JSON: {exc}") from None


def _git() -> tuple[str, bool]:
    sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], capture_output=True,
                                text=True, cwd=ROOT).stdout.strip())
    return sha or "unknown", dirty


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--context", default=os.environ.get("KUBE_CONTEXT") or None)
    ap.add_argument("--rate", type=int, default=20, help="requests per second (default 20)")
    ap.add_argument("--duration", default="2m", help="k6 duration (default 2m)")
    ap.add_argument("--out", help="output directory (default evals/results/<date>-k8s-k6-<rate>rps)")
    args = ap.parse_args(argv)

    ex = KubectlExecutor(context=args.context)
    started = datetime.now(timezone.utc)
    out = Path(args.out or ROOT / "evals" / "results" / f"{started:%Y-%m-%d}-k8s-k6-{args.rate}rps")
    sha, dirty = _git()
    ex._must("delete", "job", JOB, "--ignore-not-found", "--wait=true")
    cm = ex._must("create", "configmap", LOAD_CONFIGMAP, f"--from-file=orders.js={ex.loadtest_script}",
                  "--dry-run=client", "-o", "yaml")
    ex._must("apply", "-f", "-", input=cm)
    ex._must("apply", "-f", "-", input=json.dumps(manifest(ex, args.rate, args.duration)))
    print(f"[k6] {JOB} started: {args.rate} rps for {args.duration} against http://gateway:8000", flush=True)
    res = ex._run(ex._argv("wait", f"job/{JOB}", "--for=condition=complete", "--timeout=30m"))
    logs = ex._must("logs", f"job/{JOB}")
    try:
        summary = extract_summary(logs)
    except ValueError as exc:
        print(f"[k6] {exc}\n{logs[-2000:]}", file=sys.stderr)
        return 1
    finally:
        ex._run(ex._argv("delete", "job", JOB, "--ignore-not-found", "--wait=false"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    values = summary["metrics"]["http_req_duration"]["values"]
    meta = {
        "kind": "k6 load test", "backend": "k8s", "model": None, "status": "complete" if res and res.returncode == 0
        else "k6 thresholds or checks failed", "rate_rps": args.rate, "duration": args.duration,
        "target": "http://gateway:8000 (in-cluster Service, no port-forward)", "fault_injected": None,
        "k6_image": K6_IMAGE, "script": "loadtest/orders.js", "git_sha": sha, "git_dirty": dirty,
        "started_at": started.isoformat(), "finished_at": datetime.now(timezone.utc).isoformat(),
        "produced_by": "python -m evals.k6_baseline",
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    failed = summary["metrics"]["http_req_failed"]["values"]["rate"]
    print(f"[k6] p95 {values['p(95)']:.0f} ms, p99 {values['p(99)']:.0f} ms, "
          f"{summary['metrics']['http_reqs']['values']['rate']:.1f} req/s, failed {100 * failed:.2f}% -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
