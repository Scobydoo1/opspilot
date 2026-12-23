# Live demo, step by step

About 6 minutes with INC-02, on the kind cluster, with a real model. You answer the approval yourself. For a link you can send to someone, use the recorded run: https://scobydoo1.github.io/opspilot/.

## Before you start (once)

- The cluster is up: [setup.md](setup.md) 4.3 (make) or 4.6 (Windows, no make). `kubectl --context kind-opspilot get pods -n opspilot` shows every pod `1/1`.
- `.env` holds Claude credentials. One INC-02 diagnosis with Haiku 5.5 cost $0.0025 on 2026-12-23.
- After a reboot, start Docker Desktop and wait two or three minutes for the pods.

## Run it

```powershell
.venv\Scripts\python scripts\demo.py
```

On Linux, macOS or WSL2: `.venv/bin/python scripts/demo.py`.

| Step | What you see | What to say |
|---|---|---|
| 1. Healthy | `gateway 5xx 0%`, no alerts | Three services and PostgreSQL on Kubernetes, with Prometheus, Loki and Tempo. |
| 2. Break it | `injecting INC-02` | This deploys a version of orders with a bug, as a bad release would. |
| 3. Alert (2-3 min) | `alert fired after ... s`, 5xx climbs to about 87% | The rule waits before it fires, so a short spike wakes nobody. While waiting, show the architecture picture or Grafana. |
| 4. Diagnosis (10-30 s) | cause, evidence lines, proposed rollback | The model only had read-only tools. Each evidence line comes from Prometheus, Loki or the rollout history. |
| 5. Your decision | `Approve rollback(...)? [y/N]` | Nothing has changed yet. The tool refuses to run without a signed, single-use token, and only my `y` creates one. |
| 6. Recovery (1-3 min) | 5xx falls to 0%, alerts clear | The error rate is measured by Prometheus, not claimed by the agent. |

The script always restores the incident at the end, also if you answer `N` or press Ctrl+C.

## Good variations

- Answer `N` first: the errors stay, which shows that the agent cannot act alone.
- `scripts\demo.py --incident INC-08`: a deleted Secret. The agent hands over to a human and proposes nothing: it knows what it must not touch.
- `scripts\demo.py --incident INC-06`: payments becomes slow, nothing fails. The agent has to find the slow service behind the slow gateway. The alert takes about 4 minutes.
- Not INC-12 (two faults at once) as a success story: in the last cluster eval the agent found only one of the two. It is a good example of a known limit.
- `scripts\demo.py --list` prints all 30.

Grafana is at http://localhost:3000 while the script runs (dashboards gateway, orders, payments; see [the observability README](../deploy/observability/README.md) for the login).

## If something goes wrong

| Message | Do this |
|---|---|
| `could not open the port-forwards` | Docker Desktop or the cluster is not running: `docker start opspilot-control-plane`, wait two minutes. |
| `the cluster is not healthy` | An earlier incident was not restored: `.venv\Scripts\python -m chaos.cli --backend k8s restore INC-02`, wait for the alerts to clear. |
| credentials error | `.venv\Scripts\python -m agent.cli check` prints what is missing. |
| No network | `python -m chaos.cli --backend sim reset`, `python -m chaos.cli --backend sim run INC-02`, then `python -m agent.cli --backend sim --from-sim --scripted tests/fixtures/scripted_inc02.json`: canned replies, no cluster, no API. Say that it is scripted. |
