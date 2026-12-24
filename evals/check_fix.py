"""Check an answer key by running its fix on the cluster (no LLM, no API cost).

    python -m evals.check_fix INC-10 INC-27 --trials 3

For each incident: wait until the cluster is healthy, inject it, wait for its alert,
apply the first entry of `acceptable_actions` with kubectl, and watch for --watch
seconds. The fix works when every OpsPilot alert clears and all pods are ready while
the rest of the fault (load, changed settings) is still in place. The incident is
always restored. Each trial is appended to evals/results/<date>-k8s-fix-check/<id>.json:
one trial is not enough when the outcome depends on timing (INC-10 went both ways).

This is an operator's tool: it does not go through the agent or its approval gate.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from agent.dotenv import load_dotenv
from mcp_server.system import sample_only
from chaos.executor import WORKLOAD_KIND
from chaos.scenarios import load_scenario
from evals.answer_key import fix_text, load_answer_key

ROOT = Path(__file__).resolve().parents[1]
RATIO = ('sum by (service) (rate(http_requests_total{namespace="opspilot",status=~"5.."}[1m]))'
         ' / sum by (service) (rate(http_requests_total{namespace="opspilot"}[1m]))')
DB_ERRORS = 'sum by (service) (rate(db_connection_errors_total{namespace="opspilot"}[1m]))'


def fix_commands(entry: dict) -> list[list[str]]:
    """kubectl arguments for one acceptable_actions entry (one command per action)."""
    if "all_of" in entry:
        return [cmd for member in entry["all_of"] for cmd in fix_commands(member)]
    target = f"{WORKLOAD_KIND[entry['target']]}/{entry['target']}"
    if entry["tool"] == "rollback":
        return [["rollout", "undo", target]]
    if entry["tool"] == "restart":
        return [["rollout", "restart", target]]
    replicas = entry.get("args", {}).get("replicas")
    if isinstance(replicas, dict):  # scaling down to a maximum: one replica is the strongest form of the fix
        replicas = replicas.get("min", 1)
    return [["scale", target, f"--replicas={replicas}"]]


def readings() -> dict:
    """5xx ratio and database connection errors per second, by service."""
    import httpx

    url = os.environ.get("PROMETHEUS_URL", "http://localhost:9090").rstrip("/") + "/api/v1/query"
    out = {}
    for name, query in (("ratio_5xx", RATIO), ("db_errors_per_s", DB_ERRORS)):
        result = httpx.get(url, params={"query": query}, timeout=10).json().get("data", {}).get("result", [])
        out[name] = {r["metric"].get("service", "?"): round(float(r["value"][1]), 3) for r in result}
    return out


def connections(env) -> dict:
    """Open client connections in postgres by user, so a trial shows who got the scarce slots."""
    out = env.executor._query("exec", "postgres-0", "--", "psql", "-U", "postgres", "-tAF", " ", "-c",
                              "select usename, count(*) from pg_stat_activity where backend_type = 'client backend' "
                              "and usename <> 'postgres' group by 1 order by 1").stdout
    return {user: int(n) for user, n in (line.split() for line in out.splitlines() if len(line.split()) == 2)}


def check(env, incident: str, watch_s: float = 420, poll_s: float = 30, sleep=time.sleep, clock=time.monotonic) -> dict:
    key, scenario = load_answer_key(incident), load_scenario(incident)
    if not key.get("acceptable_actions"):
        raise ValueError(f"{incident} has no fix to check (agent_should: {key['agent_should']})")
    commands = fix_commands(key["acceptable_actions"][0])
    if not env.wait_healthy(600):
        raise RuntimeError("the cluster is not healthy")
    try:
        env.inject(scenario)
        if env.wait_alert(scenario, 480) is None:
            raise RuntimeError(f"no alert fired for {incident}")
        before = {**readings(), "db_connections": connections(env)}
        for args in commands:
            env.executor._must(*args)
        start, healthy_after, after = clock(), None, []
        while healthy_after is None and clock() - start < watch_s:
            sleep(poll_s)
            after.append({"s": round(clock() - start), **readings(), "db_connections": connections(env)})
            if env.healthy_now():
                healthy_after = after[-1]["s"]
    finally:
        restored = env.restore(scenario, 900)
    return {"incident": incident, "answer_key_fix": fix_text(key["acceptable_actions"][0]),
            "fix": ["kubectl " + " ".join(c) for c in commands], "fix_works": healthy_after is not None,
            "healthy_after_s": healthy_after, "watched_s": watch_s, "before_fix": before, "after_fix": after,
            "restored": restored}


def main(argv: list[str] | None = None) -> int:
    from evals.run_eval import K8sEnv, git_info

    load_dotenv()
    parser = argparse.ArgumentParser(prog="evals.check_fix", description=__doc__.splitlines()[0])
    parser.add_argument("incidents", nargs="+")
    parser.add_argument("--watch", type=float, default=420, help="seconds; the latency alert looks back 5 minutes")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--out-dir", default=str(ROOT / "evals" / "results"))
    args = parser.parse_args(argv)
    if problem := sample_only("the fix check"):
        print(f"[check-fix] {problem}")
        return 2
    now = datetime.now(timezone.utc)
    out_dir = Path(args.out_dir) / f"{now:%Y-%m-%d}-k8s-fix-check"
    env, (sha, dirty) = K8sEnv(), git_info()
    for incident in [i for i in args.incidents for _ in range(args.trials)]:
        result = check(env, incident, watch_s=args.watch)
        out_dir.mkdir(parents=True, exist_ok=True)
        meta = {"backend": "k8s", "checked_at": datetime.now(timezone.utc).isoformat(), "git_sha": sha, "git_dirty": dirty}
        path = out_dir / f"{incident}.json"
        trials = json.loads(path.read_text(encoding="utf-8"))["trials"] if path.exists() else []
        trials.append({**meta, **result})
        summary = {"incident": incident, "fix_worked": f"{sum(t['fix_works'] for t in trials)} of {len(trials)} trials"}
        path.write_text(json.dumps({**summary, "trials": trials}, indent=1) + "\n", encoding="utf-8")
        print(f"[check-fix] {incident}: {result['answer_key_fix']} -> "
              + (f"healthy after {result['healthy_after_s']} s" if result["fix_works"]
                 else f"still failing after {args.watch:.0f} s: {result['after_fix'][-1]['ratio_5xx']}"), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
