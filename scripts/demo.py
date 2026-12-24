"""One-command live demo on the kind cluster (Windows, macOS, Linux; no make needed).

    python scripts/demo.py                      # INC-02: a bad deploy of orders
    python scripts/demo.py --incident INC-12    # two faults at once
    python scripts/demo.py --list

It checks the cluster, opens the port-forwards that are not open yet, injects the
incident, waits for the real Prometheus alert and runs the agent. The agent stops at
"Approve ...? [y/N]" and nothing changes until you answer. Then it shows the gateway
recovering. The incident is always restored and the port-forwards closed at the end,
also after Ctrl+C.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.dotenv import load_dotenv  # noqa: E402
from chaos.scenarios import list_scenarios, load_scenario  # noqa: E402
from mcp_server.system import sample_only  # noqa: E402

CONTEXT = "kind-opspilot"
# local port -> (namespace, service, port of the Service)
FORWARDS = {
    9090: ("observability", "svc/kube-prometheus-stack-prometheus", 9090),
    9093: ("observability", "svc/kube-prometheus-stack-alertmanager", 9093),
    3000: ("observability", "svc/kube-prometheus-stack-grafana", 80),
    3100: ("observability", "svc/loki", 3100),
    3200: ("observability", "svc/tempo", 3100),
}
ERROR_RATIO = ('(sum(rate(http_requests_total{namespace="opspilot",service="gateway",status=~"5.."}[1m])) or vector(0))'
               ' / sum(rate(http_requests_total{namespace="opspilot",service="gateway"}[1m]))')
P95 = ('histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket'
       '{namespace="opspilot",service="gateway"}[1m])))')


def say(text: str) -> None:
    print(f"[demo {time.strftime('%H:%M:%S')}] {text}", flush=True)


def port_open(port: int) -> bool:
    import httpx

    try:
        httpx.get(f"http://localhost:{port}/", timeout=2)
        return True
    except httpx.HTTPError:
        return False


class PortForwards:
    """Runs `kubectl port-forward` for each port that nothing serves yet, and restarts one that exits."""

    def __init__(self, context: str):
        self.context, self.procs, self.stopping = context, {}, threading.Event()

    def _keep(self, port: int) -> None:
        ns, svc, target = FORWARDS[port]
        while not self.stopping.is_set():
            self.procs[port] = subprocess.Popen(
                ["kubectl", "--context", self.context, "-n", ns, "port-forward", svc, f"{port}:{target}"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.procs[port].wait()
            self.stopping.wait(2)

    def __enter__(self):
        missing = [p for p in FORWARDS if not port_open(p)]
        for port in missing:
            threading.Thread(target=self._keep, args=(port,), daemon=True).start()
        deadline = time.monotonic() + 60
        while [p for p in missing if not port_open(p)]:
            if time.monotonic() > deadline:
                self.__exit__()
                raise SystemExit(f"[demo] could not open the port-forwards {missing}; is the cluster running?")
            time.sleep(1)
        return self

    def __exit__(self, *exc):
        self.stopping.set()
        for proc in self.procs.values():
            proc.terminate()


def prom(query: str) -> float | None:
    import httpx

    res = httpx.get("http://localhost:9090/api/v1/query", params={"query": query}, timeout=10).json()
    result = res.get("data", {}).get("result", [])
    return float(result[0]["value"][1]) if result else None


def health_line() -> str:
    errors, p95 = prom(ERROR_RATIO), prom(P95)
    return (f"gateway 5xx {'n/a' if errors is None else format(errors, '.0%')}, "
            f"p95 {'n/a' if p95 is None else format(p95, '.2f') + ' s'}")


def executed_actions(log_dir: Path) -> list[dict]:
    """The actions the agent ran in this demo, from the session log it just wrote."""
    logs = sorted(log_dir.glob("*Z-*.json"))
    return json.loads(logs[-1].read_text(encoding="utf-8")).get("actions", []) if logs else []


def watch_recovery(env, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while True:
        healthy = env.healthy_now()
        say(f"{health_line()}, {'all alerts cleared, all pods ready' if healthy else 'alerts still firing'}")
        if healthy or time.monotonic() > deadline:
            return healthy
        time.sleep(15)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--incident", default="INC-02")
    parser.add_argument("--list", action="store_true", help="list the 30 incidents and exit")
    parser.add_argument("--model", default=None, help="default: LLM_MODEL from .env, else claude-haiku-5-5")
    args = parser.parse_args(argv)
    if args.list:
        for s in list_scenarios():
            print(f"{s.id}  {s.title}")
        return 0

    os.chdir(ROOT)
    load_dotenv()
    if problem := sample_only("the demo"):
        print(f"[demo] {problem}")
        return 2
    os.environ.setdefault("KUBE_CONTEXT", CONTEXT)
    scenario = load_scenario(args.incident)

    from agent.cli import main as agent_main
    from evals.run_eval import EnvCheckError, K8sEnv

    model = ["--model", args.model] if args.model else []
    if agent_main(["check", *model]) != 0:
        return 2

    with PortForwards(os.environ["KUBE_CONTEXT"]):
        env = K8sEnv(poll_s=10)
        try:
            say("checking that the cluster is healthy (pods ready, no alerts) ...")
            if not env.wait_healthy(180):
                say("the cluster is not healthy; restore it first (python -m chaos.cli --backend k8s restore <id>)")
                return 1
            say(health_line())
            say(f"injecting {scenario.id}: {scenario.title}")
            started = time.monotonic()
            log_dir = ROOT / "logs" / f"demo-{time.strftime('%Y%m%d-%H%M%S')}"
            try:
                env.inject(scenario)
                say("waiting for the Prometheus alert (rules need the fault to last 1-2 minutes) ...")
                if env.wait_alert(scenario, 480) is None:
                    say("no alert fired within 8 minutes")
                    return 1
                say(f"alert fired after {time.monotonic() - started:.0f} s: {health_line()}")
                code = agent_main(["--backend", "k8s", "--from-alertmanager", "--log-dir", str(log_dir), *model])
                actions = executed_actions(log_dir)
                if actions and code == 0:
                    say("the approved action ran; watching the recovery ...")
                    recovered = watch_recovery(env, 420)
                    say("recovered by the approved action alone" if recovered else
                        "not healthy yet; restoring the incident by hand now")
                else:
                    say("no action was approved, so the agent changed nothing")
            finally:
                say(f"cleaning up: restoring {scenario.id} ...")
                restored = env.restore(scenario, 600)
                say("cluster healthy again" if restored else "the cluster is still not healthy; check the pods")
        except EnvCheckError as exc:
            say(str(exc))
            return 1
        except KeyboardInterrupt:
            say("stopped")
            return 130
    say(f"session log: {log_dir.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
