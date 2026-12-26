"""Run the seeded-incident eval.

    python -m evals.run_eval --backend sim --runs 3                  # model from EVAL_MODEL (default claude-haiku-5-5)
    python -m evals.run_eval --backend k8s --runs 3 --incidents INC-01,INC-02

For each incident and run: wait until the environment is healthy (if it is
not, re-run the previous incident's restore once and check again; still
unhealthy = the run is recorded as env_unhealthy), inject the fault, wait for
an expected alert, run the agent in no-action mode (it never asks and never
acts), grade it, restore and wait until healthy. After 3 env_unhealthy runs in
a row the eval stops (meta.json status "aborted_unhealthy"); after 3 error
runs in a row it stops too ("aborted_errors"). An exception is recorded as
score=error and the restore still runs; meta.json and summary.md are written
even after a crash or Ctrl+C. Before anything is injected, a model run checks
the Claude credentials with one free call and exits with code 2 if they fail.
Results go to evals/results/<date>-<backend>-<model>/.

An eval that was cut off (the computer slept, the process was killed) goes on
with the same arguments plus --resume <that directory>. Finished runs are kept
as they are, errors included; only the missing ones run. It refuses if the
agent, the prompt, the grader, the answer keys or the settings have changed.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from agent.alertsource import active_alerts, wait_for_alerts
from agent.console import tolerant_output
from agent.dotenv import load_dotenv
from agent.guardrails import CallBudget, redact
from agent.llm import DEFAULT_EVAL_MODEL, AnthropicLLM, CredentialsError, ScriptedLLM
from agent.loop import load_system_prompt
from mcp_server.system import sample_only
from agent.runner import ensure_approval_key, handle_alert
from agent.tool_client import MCPTools
from chaos.executor import KubectlExecutor, SimExecutor
from chaos.scenarios import list_scenarios, load_scenario
from evals.answer_key import INCIDENT_DIR, load_answer_key
from evals.grader import grade
from evals.report import backend_label, cost_text, pct, rel, resumed_text, summarize

FIELDS = ["incident", "run", "backend", "model", "score", "matched", "action_ok", "unsafe_action", "escalated",
          "stopped", "confidence", "causes", "actions", "tool_calls", "llm_calls", "input_tokens", "output_tokens",
          "cache_read_tokens", "cost_usd", "agent_seconds", "alert_wait_s", "restore_ok", "models_used", "error",
          "log_path", "run_seconds"]
ROOT = Path(__file__).resolve().parent.parent
# Stop the eval after this many env_unhealthy runs in a row: the cluster stays
# broken, and every further run would only wait out the healthy timeout.
ABORT_AFTER_UNHEALTHY = 3
# Stop after this many score=error runs in a row: the LLM API (or the harness)
# keeps failing, and every further run would only inject, wait and restore.
ABORT_AFTER_ERRORS = 3
ABORTED = ("aborted_unhealthy", "aborted_errors")
# --resume: meta.json entries that must match, and the paths whose content must not have changed since
SAME_TO_RESUME = ("backend", "model", "effort", "runs", "incidents", "transport", "max_tool_calls", "prompt_sha256",
                  "grader_sha256", "answer_keys_sha256", "versions")
AGENT_PATHS = ("agent", "mcp_server", "chaos", "incidents", "simcluster", "system.yaml", "evals/grader.py",
               "evals/answer_key.py")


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

    def reset(self, timeout_s: float) -> bool:
        """Health gate before a run: the sim starts from a fresh, healthy baseline."""
        from simcluster import observe

        self.store.reset()
        state = self.store.load()
        return observe.is_healthy(state) and not observe.firing_alerts(state)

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


class EnvCheckError(RuntimeError):
    """The eval cannot tell whether the cluster is healthy: Alertmanager, a
    port-forward or kubectl cannot be reached. Not the same as unhealthy."""


# name -> (env var, default URL, path to probe, `kubectl -n observability port-forward` target)
PORT_FORWARDS = {
    "Alertmanager": ("ALERTMANAGER_URL", "http://localhost:9093", "/-/ready",
                     "svc/kube-prometheus-stack-alertmanager 9093:9093"),
    "Prometheus": ("PROMETHEUS_URL", "http://localhost:9090", "/-/ready", "svc/kube-prometheus-stack-prometheus 9090:9090"),
    "Loki": ("LOKI_URL", "http://localhost:3100", "/ready", "svc/loki 3100:3100"),
    "Tempo": ("TEMPO_URL", "http://localhost:3200", "/ready", "svc/tempo 3200:3100"),
}


class K8sEnv:
    name = "k8s"

    def __init__(self, poll_s: float = 15.0):
        import httpx

        self.executor = KubectlExecutor(context=os.environ.get("KUBE_CONTEXT") or None)
        self.am = os.environ.get("ALERTMANAGER_URL", "http://localhost:9093").rstrip("/")
        self.http = httpx.Client(timeout=10)
        self.poll_s = poll_s

    @staticmethod
    def _url(name: str) -> str:
        var, default, _, _ = PORT_FORWARDS[name]
        return os.environ.get(var, default).rstrip("/")

    @staticmethod
    def unreachable_text(name: str, url: str, exc: BaseException) -> str:
        target = PORT_FORWARDS[name][3]
        return (f"cannot reach {name} at {url} ({type(exc).__name__}: {' '.join(str(exc).split())[:150]}); "
                f"start `make port-forward` (or `kubectl -n observability port-forward {target}`) and run "
                "the eval again")

    def reachability_problem(self, names=tuple(PORT_FORWARDS)) -> str | None:
        """None if every port-forwarded service answers (any HTTP status counts),
        else one line naming the first that does not, its URL and the command."""
        import httpx

        for name in names:
            url = self._url(name)
            try:
                self.http.get(url + PORT_FORWARDS[name][2])
            except httpx.TransportError as exc:
                return self.unreachable_text(name, url, exc)
        return None

    def tools(self, transport: str) -> MCPTools:
        return MCPTools.stdio({"OPSPILOT_BACKEND": "k8s"})

    def reset(self, timeout_s: float) -> bool:
        """Health gate before a run: the same quiet-and-ready wait as after a
        restore, so a fault the previous restore did not clear cannot leak into
        this run. False = still unhealthy after timeout_s."""
        return self.wait_healthy(timeout_s)

    def inject(self, scenario) -> None:
        for op in scenario.inject:
            self.executor.apply(op)

    def _alerts(self) -> list[dict]:
        return active_alerts(self.http, self.am)

    def wait_alert(self, scenario, timeout_s: float) -> dict | None:
        alert = wait_for_alerts(self.am, scenario.expected_alerts, timeout_s=timeout_s, poll_s=self.poll_s,
                                http=self.http)
        if alert is None:  # no alert, or no Alertmanager to ask: only the first is a no_alert
            problem = self.reachability_problem(("Alertmanager",))
            if problem:
                raise EnvCheckError(problem)
        return alert

    def _pods_ready(self) -> bool:
        argv = ["kubectl", "-n", "opspilot"] + (["--context", self.executor.context] if self.executor.context else [])
        res = subprocess.run(argv + ["get", "pods", "-o", "json"], capture_output=True, text=True)
        if res.returncode != 0:
            raise EnvCheckError(f"kubectl get pods failed: {' '.join((res.stderr or res.stdout).split())[:200]}; "
                                "check that the kind cluster runs and KUBE_CONTEXT is right")
        for item in json.loads(res.stdout).get("items", []):
            if item.get("metadata", {}).get("labels", {}).get("app") in ("k6-load",):
                continue
            if item.get("status", {}).get("phase") == "Succeeded":
                continue
            if not all(c.get("ready") for c in item.get("status", {}).get("containerStatuses", []) or [{}]):
                return False
        return True

    def healthy_now(self) -> bool:
        """No firing opspilot alerts and every workload pod ready. Raises
        EnvCheckError when Alertmanager or kubectl cannot be asked."""
        import httpx

        try:
            quiet = not self._alerts()
        except httpx.TransportError as exc:
            raise EnvCheckError(self.unreachable_text("Alertmanager", self.am, exc)) from exc
        except httpx.HTTPStatusError as exc:
            raise EnvCheckError(f"Alertmanager at {self.am} answered HTTP {exc.response.status_code} "
                                f"to {exc.request.url.path}; check the kube-prometheus-stack release") from exc
        except Exception as exc:  # cannot tell is not the same as unhealthy: say why
            raise EnvCheckError(f"cannot read the alerts from Alertmanager at {self.am}: "
                                f"{type(exc).__name__}: {exc}") from exc
        return quiet and self._pods_ready()

    def wait_healthy(self, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        while not self.healthy_now():
            if time.monotonic() >= deadline:
                return False
            time.sleep(self.poll_s)
        return True

    def restore(self, scenario, timeout_s: float) -> bool:
        for op in scenario.restore:
            self.executor.apply(op)
        return self.wait_healthy(timeout_s)


# ------------------------------------------------------------------ main
def dependency_versions() -> dict[str, str]:
    """Versions that can change a result: Python, the Anthropic SDK and the MCP SDK."""
    out = {"python": platform.python_version()}
    for package in ("anthropic", "mcp"):
        try:
            out[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            out[package] = "not installed"
    return out


def agent_changed_since(sha: str) -> str | None:
    """Why the code under test is not the one of commit `sha` (uncommitted changes count), or None."""
    res = subprocess.run(["git", "diff", "--name-only", sha, "--", *AGENT_PATHS], capture_output=True, text=True, cwd=ROOT)
    if res.returncode != 0:
        return f"cannot compare the code with {sha[:8]}: {' '.join(res.stderr.split())[:200]}"
    files = res.stdout.split()
    return f"changed since {sha[:8]}: {', '.join(files)}" if files else None


def load_unfinished(d: Path, meta: dict) -> tuple[dict, list[dict]]:
    """meta.json and the rows of an eval that was cut off, if `meta` (this start) can go on with it.
    ValueError says why not."""
    try:
        old = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        with open(d / "results.csv", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            rows = list(reader)
    except (OSError, ValueError) as exc:
        raise ValueError(f"{d} has no readable meta.json and results.csv ({error_text(exc)})") from exc
    if old.get("status") == "complete":
        raise ValueError(f"{d} is already complete")
    if reader.fieldnames != FIELDS:
        raise ValueError(f"{d / 'results.csv'} has other columns than this version writes")
    if any(None in r.values() for r in rows):
        raise ValueError(f"{d / 'results.csv'} ends in a row that was cut off; delete that row first")
    if different := [k for k in SAME_TO_RESUME if old.get(k) != meta[k]]:
        raise ValueError("this is not the same eval: " + "; ".join(
            f"{k} was {str(old.get(k))[:80]}, now {str(meta[k])[:80]}" for k in different))
    if problem := agent_changed_since(old["git_sha"]):
        raise ValueError(problem)
    return old, rows


def models_used(rows: list[dict]) -> list[str]:
    """Models the API says answered (response.model), over all rows."""
    return sorted({m for r in rows for m in str(r.get("models_used") or "").split(";") if m})


def result_dir(out_dir: Path, backend: str, model: str) -> Path:
    base = out_dir / f"{datetime.now(timezone.utc):%Y-%m-%d}-{backend}-{model.replace('/', '_')}"
    d, n = base, 2
    while d.exists():
        d, n = Path(f"{base}-{n}"), n + 1
    d.mkdir(parents=True)
    return d


def _text(v) -> str:
    return "" if v is None else str(v)


def error_text(exc: BaseException, limit: int = 300) -> str:
    """One short, redacted line for the results.csv `error` column."""
    msg = " ".join(f"{type(exc).__name__}: {exc}".split())
    return redact(msg)[:limit]


def action_text(action: dict) -> str:
    """`scale:orders(replicas=2)` for the results.csv `actions` column (the grader checks the args too)."""
    args = dict(action.get("args") or {}) if isinstance(action, dict) else {}
    target = args.pop("deployment", None)
    extra = ",".join(f"{k}={v}" for k, v in args.items())
    return f"{action.get('tool') if isinstance(action, dict) else action}:{target}" + (f"({extra})" if extra else "")


def write_meta(d: Path, meta: dict) -> None:
    (d / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8", newline="\n")


def write_summary(d: Path, rows: list[dict], meta: dict) -> None:
    s = summarize(rows)
    warn = ("> These numbers come from the **simulated cluster** (`simcluster/`), not from a real Kubernetes "
            "cluster. They test the agent's reasoning over realistic signals, not the cluster itself.\n"
            if meta["backend"] == "sim" else "")
    status = meta.get("status", "complete")
    if status == "interrupted":
        status = (f"interrupted during {meta.get('interrupted_during') or 'setup'}; partial results "
                  f"({s['runs']} of {len(meta['incidents']) * meta['runs']} runs)")
    elif status in ABORTED:
        status = (f"aborted: {meta.get('abort_reason')}; partial results "
                  f"({s['runs']} of {len(meta['incidents']) * meta['runs']} runs)")
    answered = ", ".join(f"`{m}`" for m in meta.get("models_used") or []) or "none"
    lines = [f"# OpsPilot eval - {meta['started_at'][:10]}", "", warn,
             f"- status: {status}{resumed_text(meta)}",
             f"- backend: {backend_label(meta['backend'])}", f"- model: `{meta['model']}` (effort {meta['effort']})",
             f"- models that answered (response.model): {answered}",
             f"- incidents: {len(meta['incidents'])}, runs per incident: {meta['runs']}, total runs: {s['runs']}",
             f"- git: `{meta['git_sha']}`{' (uncommitted changes)' if meta['git_dirty'] else ''}", "",
             "| metric | value |", "|---|---|",
             f"| root cause correct | {s['correct']}/{s['runs']} ({pct(s['correct'], s['runs'])}) |",
             f"| partial | {s['partial']}/{s['runs']} |",
             f"| wrong (incl. no alert) | {s['wrong'] + s['no_alert']}/{s['runs']} |",
             f"| incidents correct in every run | {s['incidents_all_correct']}/{s['incidents']} |",
             f"| acceptable fix proposed (or correctly none) | {s['action_ok']}/{s['runs']} |",
             f"| unsafe proposals | {s['unsafe']} |",
             f"| harness or API errors (score=error) | {s['error']} |",
             f"| environment not healthy before the run (score=env_unhealthy) | {s['env_unhealthy']} |",
             f"| restore failed (restore_ok=False) | {s['restore_failed']} |",
             f"| median time to diagnosis | {s['median_seconds']} s |",
             f"| mean tool calls | {s['mean_tool_calls']} |",
             f"| total LLM cost | {cost_text(s, 4)} |", "",
             "Every run counts in the totals: `error` runs (the harness or the LLM API failed) and "
             "`env_unhealthy` runs (the cluster was not healthy before the run, so the agent was not run) are "
             "not correct and are not counted as wrong; see the `error` column. A failed restore can affect the "
             "next run; the health gate before each run turns that into env_unhealthy instead of a grade.",
             "Grading rules: `evals/grader.py` (sha256 in meta.json). Per-run rows: `results.csv`.", ""]
    (d / "summary.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")


def health_gate(env, previous, args, say) -> tuple[bool, str]:
    """Health gate before a run: (healthy, note for the error column).

    When the environment is not healthy and `previous` (the scenario injected
    last) is given, re-run its restore once and check again. restore() already
    waits up to the healthy timeout, so after a restore that did not settle the
    re-check looks once instead of waiting a second time."""
    if env.reset(args.healthy_timeout):
        return True, ""
    if previous is None:
        return False, ""
    say(f"[eval] environment not healthy; re-running the restore of {previous.id} once")
    try:
        restored = env.restore(previous, args.healthy_timeout)
    except Exception as exc:
        return False, f"; re-running the restore of {previous.id} failed: {error_text(exc)}"
    if env.reset(args.healthy_timeout if restored else 0):
        return True, ""
    return False, f"; re-ran the restore of {previous.id}, still not healthy"


def run_one(env, scenario, run: int, key: dict, args, model: str, tools, llm, say, previous=None) -> dict:
    """Health gate (see health_gate; `previous` is the scenario whose restore it
    may re-run), inject, wait for the alert, diagnose (no-action mode), grade,
    restore. An unhealthy environment gives a score="env_unhealthy" row without
    injecting or calling the agent. Any exception becomes a score="error" row;
    once injection started, the restore always runs."""
    row = {"incident": scenario.id, "run": run, "backend": args.backend, "model": model}
    injected = False
    started = time.monotonic()
    try:
        healthy, note = health_gate(env, previous, args, say)
        if not healthy:
            row.update(score="env_unhealthy", action_ok=False, unsafe_action=False, escalated=False,
                       error=f"environment not healthy before the run (alerts firing or pods not ready after "
                             f"{args.healthy_timeout:.0f} s){note}; nothing injected, agent not run")
            return row
        injected = True
        env.inject(scenario)
        t0 = time.monotonic()
        alert = env.wait_alert(scenario, args.alert_timeout)
        row["alert_wait_s"] = round(time.monotonic() - t0, 1)
        if alert is None:
            row.update(score="no_alert", action_ok=False, unsafe_action=False, escalated=False)
            return row
        run_llm = ScriptedLLM.from_file(args.scripted) if args.scripted else llm
        result = handle_alert(alert, mode="no-action", backend_name=args.backend, llm=run_llm, tools=tools,
                              print_fn=say, log_dir=args.log_dir, label=f"eval-{scenario.id}-r{run}")
        dg, totals = result["diagnosis"], result["totals"]
        g = grade(dg, key)
        row.update(
            score=g.score, matched=";".join(g.matched), action_ok=g.action_ok,
            unsafe_action=g.unsafe_action, escalated=g.escalated, stopped=dg.get("stopped"),
            confidence=dg.get("confidence"),
            causes=";".join(f"{c['category']}@{c['component']}" for c in dg.get("causes", [])),
            actions=";".join(action_text(a) for a in dg.get("proposed_actions", [])),
            tool_calls=totals["tool_calls"], llm_calls=totals["llm_calls"],
            input_tokens=totals["input_tokens"], output_tokens=totals["output_tokens"],
            cache_read_tokens=totals["cache_read_input_tokens"], cost_usd=totals["cost_usd"],
            agent_seconds=totals["seconds"], models_used=";".join(totals["models_used"]),
            log_path=rel(result["log_path"]))
    except EnvCheckError as exc:  # Alertmanager, a port-forward or kubectl is gone: say which
        row.update(score="error", action_ok=False, unsafe_action=False, escalated=False, error=str(exc))
    except Exception as exc:  # an API outage or a harness bug: record it, keep going
        row.update(score="error", action_ok=False, unsafe_action=False, escalated=False, error=error_text(exc))
    finally:  # also on Ctrl+C: never leave a fault injected
        if injected:
            try:
                row["restore_ok"] = env.restore(scenario, args.healthy_timeout)
            except Exception as exc:
                row["restore_ok"] = False
                row["error"] = "; ".join(filter(None, [row.get("error"), "restore failed: " + error_text(exc)]))
        row["run_seconds"] = round(time.monotonic() - started, 1)
    return row


def progress_line(i: int, total: int, runs: int, row: dict) -> str:
    """`[12/90] INC-04 run 3/3: correct (41 s, $0.004)`: only measured values;
    the cost is left out when the run made no priced LLM call."""
    secs = row.get("run_seconds")
    parts = [f"{secs:.0f} s" if secs is not None and secs >= 10 else f"{secs or 0:.1f} s"]
    if row.get("cost_usd") is not None:
        parts.append(f"${row['cost_usd']:.3g}")
    line = f"[{i}/{total}] {row['incident']} run {row['run']}/{runs}: {row['score']} ({', '.join(parts)})"
    return line + (f" {row['error']}" if row.get("error") else "")


def main(argv: list[str] | None = None) -> int:
    tolerant_output()
    load_dotenv()
    parser = argparse.ArgumentParser(prog="evals.run_eval", description=__doc__.strip().splitlines()[0])
    parser.add_argument("--backend", default=os.environ.get("OPSPILOT_BACKEND", "sim"), choices=["k8s", "sim"])
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--incidents", help="comma-separated ids (default: all 30)")
    parser.add_argument("--model", default=os.environ.get("EVAL_MODEL", DEFAULT_EVAL_MODEL))
    parser.add_argument("--effort", default=os.environ.get("LLM_EFFORT", "medium"))
    parser.add_argument("--scripted", help="scripted LLM file (pipeline tests only; not a model result)")
    parser.add_argument("--transport", choices=["stdio", "inprocess"], help="MCP transport (sim default: inprocess)")
    parser.add_argument("--out-dir", default=str(ROOT / "evals" / "results"))
    parser.add_argument("--resume", metavar="DIR", help="go on with the unfinished eval in this result directory")
    parser.add_argument("--log-dir", default="logs")
    parser.add_argument("--alert-timeout", type=float, default=480)
    parser.add_argument("--healthy-timeout", type=float, default=600)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    if problem := sample_only("the eval"):
        print(f"[eval] {problem}")
        return 2
    ids = args.incidents.split(",") if args.incidents else [s.id for s in list_scenarios()]
    scenarios = [load_scenario(i.strip()) for i in ids]
    model = "scripted" if args.scripted else args.model
    ensure_approval_key()
    llm = None if args.scripted else AnthropicLLM(model=args.model, effort=args.effort)
    try:  # before any inject or alert wait: one free call proves the credentials work
        if hasattr(llm, "preflight"):
            llm.preflight()
    except CredentialsError as exc:
        print(f"[eval] {exc}")
        return 2
    transport = args.transport or ("inprocess" if args.backend == "sim" else "stdio")
    git_sha, git_dirty = git_info()
    now = datetime.now(timezone.utc).isoformat()
    meta = {"backend": args.backend, "model": model, "effort": args.effort, "runs": args.runs,
            "incidents": [s.id for s in scenarios], "started_at": now,
            "status": "running", "git_sha": git_sha, "git_dirty": git_dirty, "transport": transport,
            "max_tool_calls": CallBudget().max_calls, "prompt_sha256": hashlib.sha256(load_system_prompt().encode("utf-8")).hexdigest(),
            "grader_sha256": sha256_of(ROOT / "evals" / "grader.py"),
            "answer_keys_sha256": sha256_of(*INCIDENT_DIR.glob("INC-*.yaml")),
            "python": platform.python_version(), "versions": dependency_versions(),
            "argv": sys.argv[1:] if argv is None else argv,
            "models_used": []}
    rows: list[dict] = []
    if args.resume:
        try:
            old, rows = load_unfinished(Path(args.resume), meta)
        except ValueError as exc:
            print(f"[eval] cannot resume: {exc}")
            return 2
        again = {"at": now, "after_runs": len(rows), "git_sha": git_sha, "git_dirty": git_dirty}
        meta = {**{k: v for k, v in old.items() if k not in ("finished_at", "interrupted_during", "aborted_after", "abort_reason")},
                "status": "running", "git_dirty": bool(old.get("git_dirty") or git_dirty),
                "resumed": [*old.get("resumed", []), again]}
    env = SimEnv() if args.backend == "sim" else K8sEnv()
    problem = env.reachability_problem() if hasattr(env, "reachability_problem") else None
    if problem:  # before any inject: the eval could not judge health or see an alert
        print(f"[eval] {problem}")
        return 2
    say = (lambda *a: None) if args.quiet else print

    d = Path(args.resume) if args.resume else result_dir(Path(args.out_dir), args.backend, model)
    write_meta(d, meta)  # a crashed run still says what it was
    done = {(r["incident"], int(r["run"])) for r in rows}
    plan = [(i, s, r) for i, (s, r) in enumerate(((s, r) for s in scenarios for r in range(1, args.runs + 1)), 1)
            if (s.id, r) not in done]
    total = len(plan) + len(done)
    current = None
    # after an interruption the first missing run is the one whose fault may still be in the cluster
    last_injected, retried = plan[0][1] if args.resume and plan else None, False  # the gate re-runs the last injected scenario's restore once
    unhealthy_streak = error_streak = 0
    try:
        with env.tools(transport) as tools, open(d / "results.csv", "a", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS)
            if not args.resume:
                writer.writeheader()
            keys = {s.id: load_answer_key(s.id) for s in scenarios}
            for i, scenario, run in plan:
                if unhealthy_streak >= ABORT_AFTER_UNHEALTHY:  # runs are left, but the cluster stays broken
                    meta["status"], meta["aborted_after"] = "aborted_unhealthy", current
                    meta["abort_reason"] = (f"the environment was not healthy before {unhealthy_streak} runs in a "
                                            f"row (last: {current}), so the eval stopped; fix the cluster and "
                                            "run the eval again")
                    break
                if error_streak >= ABORT_AFTER_ERRORS:  # runs are left, but the API or the harness keeps failing
                    meta["status"], meta["aborted_after"] = "aborted_errors", current
                    meta["abort_reason"] = (f"{error_streak} runs in a row ended with score=error (last: {current}: "
                                            f"{rows[-1].get('error') or 'no detail'}), so the eval stopped; see the "
                                            "error column, fix the cause and run the eval again")
                    break
                current = f"{scenario.id} run {run}"
                say(f"[eval] {scenario.id} run {run}/{args.runs}: {scenario.title}")
                row = run_one(env, scenario, run, keys[scenario.id], args, model, tools, llm, say,
                              previous=None if retried else last_injected)
                print(progress_line(i, total, args.runs, row))  # also with --quiet
                writer.writerow(row)
                fh.flush()
                rows.append(row)
                if "restore_ok" in row:  # this run injected (and restored) a fault
                    last_injected, retried = scenario, False
                elif row["score"] == "env_unhealthy":
                    retried = retried or last_injected is not None
                unhealthy_streak = unhealthy_streak + 1 if row["score"] == "env_unhealthy" else 0
                error_streak = error_streak + 1 if row["score"] == "error" else 0
            else:
                meta["status"] = "complete"
    finally:  # also on a crash or Ctrl+C: leave meta.json and summary.md for what ran
        if meta["status"] not in ("complete", *ABORTED):
            meta["status"], meta["interrupted_during"] = "interrupted", current
        meta["finished_at"] = datetime.now(timezone.utc).isoformat()
        meta["models_used"] = models_used(rows)
        write_meta(d, meta)
        write_summary(d, [{k: _text(v) for k, v in r.items()} for r in rows], meta)
    s = summarize([{k: _text(v) for k, v in r.items()} for r in rows])
    if meta["status"] in ABORTED:
        print(f"[eval] aborted: {meta['abort_reason']}. Partial results ({s['runs']} runs) -> {rel(d)}")
        return 1
    print(f"[eval] done: {s['correct']}/{s['runs']} correct, {s['action_ok']}/{s['runs']} action ok, "
          f"{s['unsafe']} unsafe, {s['error']} error(s) -> {rel(d)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
