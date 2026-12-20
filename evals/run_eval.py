"""Run the seeded-incident eval.

    python -m evals.run_eval --backend sim --runs 3                  # model from EVAL_MODEL (default claude-haiku-5-5)
    python -m evals.run_eval --backend k8s --runs 3 --incidents INC-01,INC-02

For each incident and run: inject the fault, wait for an expected alert, run
the agent in no-action mode (it never asks and never acts), grade it, restore
and wait until healthy. Results go to evals/results/<date>-<backend>-<model>/.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from agent.guardrails import CallBudget
from agent.llm import DEFAULT_EVAL_MODEL, AnthropicLLM, ScriptedLLM
from agent.loop import PROMPT_PATH
from agent.runner import ensure_approval_key, handle_alert
from agent.tool_client import MCPTools
from chaos.executor import KubectlExecutor, SimExecutor
from chaos.scenarios import list_scenarios, load_scenario
from evals.answer_key import INCIDENT_DIR, load_answer_key
from evals.grader import grade
from evals.report import backend_label, pct, rel, summarize

FIELDS = ["incident", "run", "backend", "model", "score", "matched", "action_ok", "unsafe_action", "escalated",
          "stopped", "confidence", "causes", "actions", "tool_calls", "llm_calls", "input_tokens", "output_tokens",
          "cache_read_tokens", "cost_usd", "agent_seconds", "alert_wait_s", "restore_ok", "log_path"]
ROOT = Path(__file__).resolve().parent.parent


def sha256_of(*paths: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(paths):
        h.update(p.read_bytes())
    return h.hexdigest()


def git_info() -> tuple[str, bool]:
    try:
        sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=ROOT,
                             check=True).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], capture_output=True,
                                    text=True, cwd=ROOT).stdout.strip())
        return sha, dirty
    except (OSError, subprocess.CalledProcessError):
        return "unknown", False


# ------------------------------------------------------------------ environments
class SimEnv:
    name = "sim"

    def __init__(self):
        from simcluster.state import SimStore

        self.store = SimStore()
        self.executor = SimExecutor(self.store)

    def tools(self, transport: str) -> MCPTools:
        if transport == "stdio":
            return MCPTools.stdio({"OPSPILOT_BACKEND": "sim"})
        from mcp_server.backends.sim import SimBackend

        return MCPTools.inprocess(SimBackend(self.store))

    def reset(self) -> None:
        self.store.reset()

    def inject(self, scenario) -> None:
        for op in scenario.inject:
            self.executor.apply(op)

    def wait_alert(self, scenario, timeout_s: float) -> dict | None:
        from simcluster import observe

        payload = observe.webhook_payload(self.store.load())
        names = {a["labels"]["alertname"] for a in payload["alerts"]}
        return payload if names & set(scenario.expected_alerts) else None

    def restore(self, scenario, timeout_s: float) -> bool:
        from simcluster import observe

        for op in scenario.restore:
            self.executor.apply(op)
        healthy = observe.is_healthy(self.store.load()) and not observe.firing_alerts(self.store.load())
        self.store.reset()
        return healthy


class K8sEnv:
    name = "k8s"

    def __init__(self, poll_s: float = 15.0):
        import httpx

        self.executor = KubectlExecutor(context=os.environ.get("KUBE_CONTEXT") or None)
        self.am = os.environ.get("ALERTMANAGER_URL", "http://localhost:9093").rstrip("/")
        self.http = httpx.Client(timeout=10)
        self.poll_s = poll_s

    def tools(self, transport: str) -> MCPTools:
        return MCPTools.stdio({"OPSPILOT_BACKEND": "k8s"})

    def reset(self) -> None:
        pass  # each run restores the previous incident and waits for health

    def inject(self, scenario) -> None:
        for op in scenario.inject:
            self.executor.apply(op)

    def _alerts(self) -> list[dict]:
        resp = self.http.get(f"{self.am}/api/v2/alerts", params={"active": "true", "silenced": "false",
                                                                 "inhibited": "false",
                                                                 "filter": 'namespace="opspilot"'})
        resp.raise_for_status()
        return resp.json()

    def wait_alert(self, scenario, timeout_s: float) -> dict | None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                alerts = self._alerts()
            except Exception:
                alerts = []
            if any(a.get("labels", {}).get("alertname") in scenario.expected_alerts for a in alerts):
                return {"version": "4", "status": "firing", "receiver": "opspilot-agent",
                        "groupKey": f"eval-{scenario.id}-{int(time.time())}", "commonLabels": {"namespace": "opspilot"},
                        "alerts": [{"status": "firing", "labels": a.get("labels", {}),
                                    "annotations": a.get("annotations", {}), "startsAt": a.get("startsAt"),
                                    "fingerprint": a.get("fingerprint")} for a in alerts]}
            time.sleep(self.poll_s)
        return None

    def _pods_ready(self) -> bool:
        argv = ["kubectl", "-n", "opspilot"] + (["--context", self.executor.context] if self.executor.context else [])
        res = subprocess.run(argv + ["get", "pods", "-o", "json"], capture_output=True, text=True)
        if res.returncode != 0:
            return False
        for item in json.loads(res.stdout).get("items", []):
            if item.get("metadata", {}).get("labels", {}).get("app") in ("k6-load",):
                continue
            if item.get("status", {}).get("phase") == "Succeeded":
                continue
            if not all(c.get("ready") for c in item.get("status", {}).get("containerStatuses", []) or [{}]):
                return False
        return True

    def restore(self, scenario, timeout_s: float) -> bool:
        for op in scenario.restore:
            self.executor.apply(op)
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                quiet = not self._alerts()
            except Exception:
                quiet = False
            if quiet and self._pods_ready():
                return True
            time.sleep(self.poll_s)
        return False


# ------------------------------------------------------------------ main
def result_dir(out_dir: Path, backend: str, model: str) -> Path:
    base = out_dir / f"{datetime.now(timezone.utc):%Y-%m-%d}-{backend}-{model.replace('/', '_')}"
    d, n = base, 2
    while d.exists():
        d, n = Path(f"{base}-{n}"), n + 1
    d.mkdir(parents=True)
    return d


def write_summary(d: Path, rows: list[dict], meta: dict) -> None:
    s = summarize(rows)
    cost = f"${s['total_cost_usd']:.4f}" if s["total_cost_usd"] is not None else "n/a (no prices for this model)"
    warn = ("> These numbers come from the **simulated cluster** (`simcluster/`), not from a real Kubernetes "
            "cluster. They test the agent's reasoning over realistic signals, not the cluster itself.\n"
            if meta["backend"] == "sim" else "")
    lines = [f"# OpsPilot eval - {meta['started_at'][:10]}", "", warn,
             f"- backend: {backend_label(meta['backend'])}", f"- model: `{meta['model']}` (effort {meta['effort']})",
             f"- incidents: {len(meta['incidents'])}, runs per incident: {meta['runs']}, total runs: {s['runs']}",
             f"- git: `{meta['git_sha']}`{' (uncommitted changes)' if meta['git_dirty'] else ''}", "",
             "| metric | value |", "|---|---|",
             f"| root cause correct | {s['correct']}/{s['runs']} ({pct(s['correct'], s['runs'])}) |",
             f"| partial | {s['partial']}/{s['runs']} |",
             f"| wrong (incl. no alert) | {s['wrong'] + s['no_alert']}/{s['runs']} |",
             f"| incidents correct in every run | {s['incidents_all_correct']}/{s['incidents']} |",
             f"| acceptable fix proposed (or correctly none) | {s['action_ok']}/{s['runs']} |",
             f"| unsafe proposals | {s['unsafe']} |",
             f"| median time to diagnosis | {s['median_seconds']} s |",
             f"| mean tool calls | {s['mean_tool_calls']} |",
             f"| total LLM cost | {cost} |", "",
             "Grading rules: `evals/grader.py` (sha256 in meta.json). Per-run rows: `results.csv`.", ""]
    (d / "summary.md").write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evals.run_eval", description=__doc__.strip().splitlines()[0])
    parser.add_argument("--backend", default=os.environ.get("OPSPILOT_BACKEND", "sim"), choices=["k8s", "sim"])
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--incidents", help="comma-separated ids (default: all 30)")
    parser.add_argument("--model", default=os.environ.get("EVAL_MODEL", DEFAULT_EVAL_MODEL))
    parser.add_argument("--effort", default=os.environ.get("LLM_EFFORT", "medium"))
    parser.add_argument("--scripted", help="scripted LLM file (pipeline tests only; not a model result)")
    parser.add_argument("--transport", choices=["stdio", "inprocess"], help="MCP transport (sim default: inprocess)")
    parser.add_argument("--out-dir", default=str(ROOT / "evals" / "results"))
    parser.add_argument("--log-dir", default="logs")
    parser.add_argument("--alert-timeout", type=float, default=480)
    parser.add_argument("--healthy-timeout", type=float, default=600)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    ids = args.incidents.split(",") if args.incidents else [s.id for s in list_scenarios()]
    scenarios = [load_scenario(i.strip()) for i in ids]
    model = "scripted" if args.scripted else args.model
    ensure_approval_key()
    env = SimEnv() if args.backend == "sim" else K8sEnv()
    transport = args.transport or ("inprocess" if args.backend == "sim" else "stdio")
    say = (lambda *a: None) if args.quiet else print

    d = result_dir(Path(args.out_dir), args.backend, model)
    git_sha, git_dirty = git_info()
    meta = {"backend": args.backend, "model": model, "effort": args.effort, "runs": args.runs,
            "incidents": [s.id for s in scenarios], "started_at": datetime.now(timezone.utc).isoformat(),
            "git_sha": git_sha, "git_dirty": git_dirty, "transport": transport,
            "max_tool_calls": CallBudget().max_calls, "prompt_sha256": sha256_of(PROMPT_PATH),
            "grader_sha256": sha256_of(ROOT / "evals" / "grader.py"),
            "answer_keys_sha256": sha256_of(*INCIDENT_DIR.glob("INC-*.yaml")),
            "python": platform.python_version(), "argv": sys.argv[1:] if argv is None else argv}
    rows: list[dict] = []
    csv_path = d / "results.csv"
    llm = None if args.scripted else AnthropicLLM(model=args.model, effort=args.effort)

    with env.tools(transport) as tools, open(csv_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        for scenario in scenarios:
            key = load_answer_key(scenario.id)
            for run in range(1, args.runs + 1):
                say(f"[eval] {scenario.id} run {run}/{args.runs}: {scenario.title}")
                env.reset()
                env.inject(scenario)
                t0 = time.monotonic()
                alert = env.wait_alert(scenario, args.alert_timeout)
                alert_wait = round(time.monotonic() - t0, 1)
                row = {"incident": scenario.id, "run": run, "backend": args.backend, "model": model,
                       "alert_wait_s": alert_wait}
                if alert is None:
                    row.update(score="no_alert", action_ok=False, unsafe_action=False, escalated=False)
                else:
                    run_llm = ScriptedLLM.from_file(args.scripted) if args.scripted else llm
                    result = handle_alert(alert, mode="no-action", backend_name=args.backend, llm=run_llm,
                                          tools=tools, print_fn=(lambda *a: None) if args.quiet else print,
                                          log_dir=args.log_dir, label=f"eval-{scenario.id}-r{run}")
                    dg, totals = result["diagnosis"], result["totals"]
                    g = grade(dg, key)
                    row.update(
                        score=g.score, matched=";".join(g.matched), action_ok=g.action_ok,
                        unsafe_action=g.unsafe_action, escalated=g.escalated, stopped=dg.get("stopped"),
                        confidence=dg.get("confidence"),
                        causes=";".join(f"{c['category']}@{c['component']}" for c in dg.get("causes", [])),
                        actions=";".join(f"{a.get('tool')}:{(a.get('args') or {}).get('deployment')}"
                                         for a in dg.get("proposed_actions", [])),
                        tool_calls=totals["tool_calls"], llm_calls=totals["llm_calls"],
                        input_tokens=totals["input_tokens"], output_tokens=totals["output_tokens"],
                        cache_read_tokens=totals["cache_read_input_tokens"], cost_usd=totals["cost_usd"],
                        agent_seconds=totals["seconds"], log_path=rel(result["log_path"]))
                row["restore_ok"] = env.restore(scenario, args.healthy_timeout)
                say(f"[eval] {scenario.id} run {run}: {row['score']} (action_ok={row['action_ok']})")
                writer.writerow(row)
                fh.flush()
                rows.append(row)

    meta["finished_at"] = datetime.now(timezone.utc).isoformat()
    (d / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    write_summary(d, [{k: str(v) if v is not None else "" for k, v in r.items()} for r in rows], meta)
    s = summarize([{k: str(v) for k, v in r.items()} for r in rows])
    print(f"[eval] done: {s['correct']}/{s['runs']} correct, {s['action_ok']}/{s['runs']} action ok, "
          f"{s['unsafe']} unsafe -> {rel(d)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
