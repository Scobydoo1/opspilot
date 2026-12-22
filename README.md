# OpsPilot

An AI agent that diagnoses incidents in a small Kubernetes microservices system, proposes a fix, and acts only after a human approves it. It talks to the cluster through an MCP server and is measured on 30 seeded incidents.

**Demo:** https://scobydoo1.github.io/opspilot/ replays a real run from the kind cluster (INC-02, 22 Dec 2026, `claude-haiku-5-5`) and waits for you to approve the rollback. It is a recording, built by `site/build_data.py` from the agent's session log and Prometheus; nothing runs behind it. To run it live on your own cluster and answer the approval yourself: `python scripts/demo.py`, step by step in [docs/demo.md](docs/demo.md).

![Architecture](docs/architecture.png)

## How it works

1. Prometheus fires an alert; Alertmanager sends it to the agent (webhook) or the agent polls for it.
2. The agent gives Claude the alert, 8 **read-only** MCP tools (`get_alerts`, `get_pods`, `describe_pod`, `rollout_history`, `query_prometheus`, `query_loki`, `find_slow_traces`, `get_trace`) and `submit_diagnosis`. At most 15 tool calls; outputs are cut at 4000 characters and secrets are redacted.
3. Claude submits a diagnosis: causes as `{category, component}` from a fixed taxonomy, evidence, confidence, and proposed actions.
4. The engineer sees each proposed action and answers `y/N`. Only then does the runner call the MCP action tool (`restart`, `rollback`, `scale`) with a single-use HMAC approval token bound to the exact arguments. Action tools refuse without one. With `OPSPILOT_AGENT_CONTEXT` set, the MCP server's kubectl also runs as a ServiceAccount that can only read and patch or scale the OpsPilot workloads: no Secrets, delete, exec or other namespaces ([docs/setup.md](docs/setup.md#the-agents-own-kubernetes-credentials)).
5. Every LLM call, tool call, decision and action goes to `logs/<time>-<alert>.json`.

The approval flow step by step: [docs/approval-sequence.png](docs/approval-sequence.png). Editable diagrams: [docs/architecture.drawio](docs/architecture.drawio). Why it is built this way: [docs/decisions.md](docs/decisions.md). What each alert means and what to check first: [docs/runbooks.md](docs/runbooks.md).

## The system under test

| Part | Stack |
|---|---|
| gateway, orders | Python 3.12, FastAPI |
| payments | Java 21, Spring Boot 3 |
| database | PostgreSQL 16 (StatefulSet) |
| deploy | Docker, kind, Helm, Argo CD, GitHub Actions to GHCR, Terraform for add-ons |
| observability | Prometheus + Alertmanager, Grafana, Loki + Promtail, OpenTelemetry to Tempo |
| agent | Python, MCP SDK, Claude (Anthropic SDK) |

30 incidents in 11 categories (bad deploy, database down, config error, memory leak, CPU saturation, slow dependency, probe misconfig, missing secret, image not found, DB connection exhaustion, false alarm): [docs/incidents.md](docs/incidents.md). In 26 the agent should propose a fix, in 2 it must escalate without acting, and 2 are false alarms.

## Quick start

Full instructions, including WSL2, Docker, kind and Claude credentials: [docs/setup.md](docs/setup.md).

Windows, no Docker (simulated cluster):

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
.venv\Scripts\python -m chaos.cli --backend sim reset
.venv\Scripts\python -m chaos.cli --backend sim run INC-02
.venv\Scripts\python -m agent.cli --backend sim --from-sim --scripted tests/fixtures/scripted_inc02.json
```

The last command replays canned model replies (no credentials needed). Drop `--scripted ...` to have Claude diagnose it (`ant auth login`, or `ANTHROPIC_API_KEY` in `.env`).

The same offline journey on Linux / macOS / WSL2, no cluster and no credentials: `make venv && make sim-demo-scripted`. With Claude credentials, `make sim-demo` lets the model diagnose it.

Linux / macOS / WSL2 with a kind cluster:

```bash
cp .env.example .env  # then set OPSPILOT_WEBHOOK_TOKEN, see docs/setup.md (Alertmanager -> agent auth)
make venv && make cluster && make up && make observability && make up
make smoke            # one order through all three services, same request_id in each log
make port-forward     # in a second terminal
make demo             # inject INC-02, wait for the alert, diagnose, approve the rollback
make eval             # 30 incidents x 3 runs, no actions executed
```

On Windows without make, `.venv\Scripts\python scripts\demo.py` does the port-forwards and the demo in one command.

`make help` lists every target. `make chaos ID=INC-07` / `make restore ID=INC-07` inject and undo one incident.

The agent CLI, `make demo` and the eval first check the Claude credentials with one free API call and stop before injecting anything if they do not work. Before each eval run the cluster must be healthy (no opspilot alerts, all pods ready). If it is not, the eval re-runs the previous incident's restore once and checks again; a run that still finds it unhealthy is recorded as `env_unhealthy` (nothing injected, agent not run). After 3 such runs in a row the eval stops with `status: "aborted_unhealthy"` in `meta.json` (summary.md is still written) and exits with code 1; after 3 `error` runs in a row (for example the API keeps failing) it stops the same way with `status: "aborted_errors"`. On `k8s` the eval first checks that Alertmanager, Prometheus, Loki and Tempo answer on their port-forwarded URLs and stops before injecting anything if one does not, naming its URL and the `kubectl port-forward` command. If Alertmanager or kubectl stops answering during the eval, the run is recorded as `error` with that reason, not as `env_unhealthy`. Each run prints one progress line with measured values only, for example `[12/90] INC-04 run 3/3: correct (41 s, $0.004)` (wall time of the whole run, and the cost when the run made priced LLM calls); `--quiet` hides the agent's own output but not these lines.

## Results

All runs use Claude Haiku 5.5 (`claude-haiku-5-5`, effort medium), to keep the API budget small, in no-action mode: the agent proposed fixes, nothing was executed.

**The two tables below come from two versions of the agent.** The cluster table is version 1 (git `469ef0a`, one run per incident, 3 h 10 min, $0.08). The simulated table is version 2 (git `41b7e5a`, three runs per incident, $0.19), which has not finished a cluster run yet, so its cluster accuracy is not known. Version 1 on the simulator scored 61/90, with 82/90 acceptable fixes and 2 unsafe proposals (`evals/results/2026-12-22-sim-claude-haiku-5-5/summary.md`). The k6 line under the tables is a 2-minute baseline at 20 requests/s sent from inside the cluster with no fault injected (`python -m evals.k6_baseline`, git `e268f95`).

The tables between the markers are generated from `evals/results/` by `python -m evals.report <results.csv> [...] --readme README.md`, which also states the backend, model, run status and run count. It refuses scripted and human runs, and runs that were interrupted, aborted, are short of the planned runs or ran from a git tree with uncommitted changes; `--allow-partial` publishes such a run with its status and a dirty flag in the table. `python -m evals.cv_line` refuses all of these, with no override. The grader (`evals/grader.py`) checks the action's arguments too (postgres back to exactly 1 replica, connection exhaustion fixed by scaling down to 2 or fewer), needs one fix per cause in the two-fault incidents and `escalate=true` where the agent must escalate; these rules were tightened on 2026-12-21, before any model result existed, and have not changed since. The `sim` numbers come from the simulated cluster and are not cluster numbers.

<!-- EVAL:START -->
**backend: k8s (kind/k3s Kubernetes cluster)** · model: `claude-haiku-5-5` · runs per incident: 1 · date: 2026-12-22 · git: `469ef0af`

status: complete · 30 of 30 planned runs

Source: `evals/results/2026-12-22-k8s-claude-haiku-5-5/results.csv` (written by `evals/run_eval.py`; table by `evals/report.py`).

| metric | value |
|---|---|
| root cause correct | 22/30 runs (73%) |
| partial / wrong | 2 / 5 |
| incidents correct in every run | 22/30 |
| acceptable fix proposed (or correctly none) | 24/30 (80%) |
| unsafe proposals | 0 |
| error / env not healthy | 0 / 1 |
| median time to diagnosis | 11.0 s |
| mean tool calls | 7.1 |
| total LLM cost | $0.08 (sum over 29 runs; 1 run(s) had no cost: no alert, error, env not healthy, or no price for the model) |

| incident | correct | partial | wrong | error / unhealthy | action ok | unsafe |
|---|---|---|---|---|---|---|
| INC-01 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-02 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-03 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-04 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-05 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-06 | 0/1 | 0 | 1 | 0 | 1/1 | 0 |
| INC-07 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-08 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-09 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-10 | 1/1 | 0 | 0 | 0 | 0/1 | 0 |
| INC-11 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-12 | 0/1 | 1 | 0 | 0 | 0/1 | 0 |
| INC-13 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-14 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-15 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-16 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-17 | 0/1 | 0 | 1 | 0 | 1/1 | 0 |
| INC-18 | 0/1 | 0 | 1 | 0 | 1/1 | 0 |
| INC-19 | 0/1 | 0 | 1 | 0 | 0/1 | 0 |
| INC-20 | 0/1 | 0 | 0 | 1 | 0/1 | 0 |
| INC-21 | 0/1 | 0 | 1 | 0 | 1/1 | 0 |
| INC-22 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-23 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-24 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-25 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-26 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-27 | 1/1 | 0 | 0 | 0 | 0/1 | 0 |
| INC-28 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-29 | 1/1 | 0 | 0 | 0 | 1/1 | 0 |
| INC-30 | 0/1 | 1 | 0 | 0 | 0/1 | 0 |

"wrong" includes 0 run(s) where the expected alert never fired (no_alert). error (the harness or the LLM API failed) and env_unhealthy (the cluster was not healthy before the run, so the agent was not run) are shown separately, as in summary.md, not as wrong; every run counts in the run totals, so they lower the correct rate.

1 run(s) ended with a failed restore (restore_ok=False).

---

**backend: sim (simulated cluster, not a real Kubernetes cluster)** · model: `claude-haiku-5-5` · runs per incident: 3 · date: 2026-12-22 · git: `41b7e5a0`

status: complete · 90 of 90 planned runs

Source: `evals/results/2026-12-22-sim-claude-haiku-5-5-2/results.csv` (written by `evals/run_eval.py`; table by `evals/report.py`).

| metric | value |
|---|---|
| root cause correct | 90/90 runs (100%) |
| partial / wrong | 0 / 0 |
| incidents correct in every run | 30/30 |
| acceptable fix proposed (or correctly none) | 90/90 (100%) |
| unsafe proposals | 0 |
| error / env not healthy | 0 / 0 |
| median time to diagnosis | 9.0 s |
| mean tool calls | 7.2 |
| total LLM cost | $0.19 |

| incident | correct | partial | wrong | error / unhealthy | action ok | unsafe |
|---|---|---|---|---|---|---|
| INC-01 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-02 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-03 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-04 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-05 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-06 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-07 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-08 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-09 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-10 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-11 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-12 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-13 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-14 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-15 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-16 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-17 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-18 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-19 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-20 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-21 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-22 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-23 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-24 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-25 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-26 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-27 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-28 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-29 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-30 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |

"wrong" includes 0 run(s) where the expected alert never fired (no_alert). error (the harness or the LLM API failed) and env_unhealthy (the cluster was not healthy before the run, so the agent was not run) are shown separately, as in summary.md, not as wrong; every run counts in the run totals, so they lower the correct rate.

Load test (k6): p95 28 ms, 20.0 req/s, failed 0.00% (source: `evals/results/2026-12-22-k8s-k6-20rps/summary.json`).
<!-- EVAL:END -->

### Reading the results

**Why 61/90 became 90/90 on the simulator.** I read the version 1 failures and changed the agent and the simulator; the grader and the answer keys did not change. Of the 29 misses:

- 17 were the label only. The agent named the right service and proposed an accepted fix, but called a slow or leaking service `config_error`. The prompt defined that category as any environment change that breaks a service, while the answer keys name how the service fails. The prompt now defines categories by the failure. This is a clearer definition, not better reasoning.
- 6 were a simulator bug. Deleting a Secret (INC-08, INC-29) also stopped the running postgres, which does not happen on a real cluster. The agent reported the outage it was shown, and both "unsafe" proposals were attempts to start that postgres.
- 6 were a missing fix (INC-10, INC-27). The agent found the exhausted connections but left them to a human; the prompt now says that scaling extra replicas down frees them.

Other changes: before submitting, the agent checks all three services for a second fault; `rollout_history` shows what changed in postgres on a real cluster (it printed bare revision numbers) and the desired replicas; a diagnosis with no cause is sent back.

**What 90/90 does not mean.** The simulator is now too easy to tell good versions apart, and its signals are cleaner than a cluster's. I tuned on the sessions of INC-01 to INC-12 and kept INC-13 to INC-30 for checking (38/54 before, 54/54 after), but those are variants of the same faults and I had seen their scores. Expect less on a real cluster and on faults outside the 11 categories.

**Version 1 on the cluster (22/30):**

- INC-06, INC-17, INC-18, INC-19 and INC-21 got the wrong label for an environment or limit change, as above. The fix was accepted in all but INC-19.
- INC-12 and INC-30 have two faults; the agent found one.
- INC-10 and INC-27 had the right cause and no proposed fix.
- INC-19 also found a bug in the system under test: the 80 rps load left the gateway not ready for good (the httpcore pool leak in [docs/decisions.md](docs/decisions.md) #14). INC-20 was then recorded `env_unhealthy` (nothing injected, agent not run). I restarted the gateway by hand at 14:00 UTC, which is not in the results files; INC-21 onward started from a healthy cluster. The fix is commit `8f11a83`.

## Repository layout

| Path | What |
|---|---|
| `services/` | gateway, orders, payments (each with tests and a Dockerfile) |
| `deploy/` | Helm chart, kind config, observability values and dashboards, Argo CD app, Terraform |
| `chaos/` | `python -m chaos.cli run|restore|list|reset`, 30 scenarios |
| `incidents/` | answer keys (read only by the eval) |
| `mcp_server/` | MCP server, read-only tools, approval-gated action tools, `k8s` and `sim` backends |
| `agent/` | diagnosis loop, guardrails, approval gate, webhook, CLI, system prompt |
| `evals/` | runner, grader, report, CV line, manual baseline |
| `simcluster/` | simulated cluster used by tests and offline runs |
| `loadtest/` | k6 script |
| `scripts/demo.py` | one-command live demo |
| `site/` | the public demo page (a recorded run) |
| `tests/` | pytest suite for chaos, MCP tools, agent, grader and eval pipeline |

## Known limits

- The Helm chart and the observability values ran on a kind cluster (Kubernetes v1.37, Docker Desktop on Windows 11, see docs/setup.md 4.6) on 2026-12-22, through the smoke test and the 30-incident eval. Terraform and the Argo CD app have not been run against a cluster yet.
- The simulated cluster is a model of the system. Its signals are cleaner than a real cluster's.
- The scripted demo replays fixed replies; it shows the plumbing, not the model.
- payments (JVM) starts slowly with the small CPU limits used on a laptop.
- The webhook (`make agent`) listens on the kind network's gateway address (on Docker Desktop on `127.0.0.1`, which `host.docker.internal` reaches) and accepts only JSON POSTs with the bearer token from `OPSPILOT_WEBHOOK_TOKEN`; it refuses to start without one, on loopback too. The token travels in plain HTTP inside the Docker network (no TLS). The token proves a POST comes from Alertmanager, not that the alert is real: NetworkPolicies let only Prometheus create alerts in Alertmanager, only Promtail push logs to Loki and only the three services send spans to Tempo, but anything that can run with cluster-admin rights can still forge them.
- Costs come from the prices in `agent/pricing.py` (checked 2026-11-03).
- INC-17 leaks off-heap memory; on the kind cluster the payments container was OOMKilled at its 512Mi limit, as intended.
- The agent's least-privilege ServiceAccount (`make agent-context`) may `patch` Deployments, because `restart` and `rollback` are patches. Kubernetes RBAC cannot limit which fields a patch changes, so a bug in the MCP server could still change an image or env var in `opspilot`. Limiting it to replicas, the restart annotation and earlier templates would need a cluster-scoped ValidatingAdmissionPolicy, which this repo does not create (it only touches the `opspilot` and `observability` namespaces). Without `OPSPILOT_AGENT_CONTEXT`, the MCP server uses `KUBE_CONTEXT`, usually cluster-admin.
- Approval tokens are single use through `logs/used-nonces.json`, which only has a thread lock: run one agent process per nonce file (`OPSPILOT_NONCE_FILE`).
- On `k8s`, `rollout_history` for the postgres StatefulSet returns raw `kubectl rollout history` output without the env/limits diff the Deployments (and the sim) show.
- The sim refuses model regexes over 200 characters or invalid ones, but a short catastrophic pattern can still be slow there (sim only).
- In webhook mode each alert group gets its own diagnosis and approval prompt, so a two-fault incident can ask for overlapping approvals; nothing batches alerts that arrive together.
- After an approved action, the agent prints the result but does not watch whether the alerts clear or the pods become ready.
- After many chaos runs the rollout history is long, and its CREATED column is when each ReplicaSet was first made (a rollback reuses the old one), not when that revision went out. In the live INC-02 demo on the cluster after the eval, Haiku misread that history once and escalated; the second attempt proposed the rollback, which was approved, ran, and the alert cleared.
- The Grafana dashboards cover request rate, 5xx ratio, p95, restarts, memory and logs per service; they leave out DB connection errors, CPU throttling, readiness and an overview page.
- The agent is one foreground process: alerts queue in memory (lost on Ctrl+C), and approval is only y/n in that terminal (no Slack or remote approval).
- Workloads run as single replicas with no PodDisruptionBudgets or preStop hooks. On the security side, NetworkPolicies deny all traffic in `opspilot` except gateway <- traffic generator and k6, gateway -> orders -> payments, orders and payments -> postgres, Prometheus scrapes, traces to Tempo and DNS (checked on the kind cluster: the other paths time out); every container runs as non-root with a read-only root filesystem, no privilege escalation, all capabilities dropped, the RuntimeDefault seccomp profile and no service account token; the ServiceMonitor uses `honorLabels: false`.
- Postgres is a single StatefulSet replica with no backups, and its `serviceName` points at a ClusterIP Service rather than a headless one. Schemas come from Hibernate `ddl-auto=update` and SQLAlchemy `create_all`, not migrations.
- Supply chain: base images, postgres, curl and k6 are pinned by digest, the OpenTelemetry Java agent by the SHA-256 GitHub publishes for its release, and every GitHub Action by commit. CI runs pip-audit and Trivy (vulnerabilities, secrets, misconfigurations; fixable HIGH/CRITICAL fail the build), scans each image before it is pushed, and attaches SBOM and provenance attestations; `.trivyignore` lists the accepted findings with reasons and expiry dates (two spring-webmvc CVEs fixed only in Spring Framework 7, for XsltView and SSE view fragments, which payments does not use). The app images themselves are still referenced by tag (`dev` or the commit sha), and Python tooling dependencies are version ranges with no lock file. Under Argo CD, `selfHeal` stays off on purpose (chaos changes live objects).
- CI runs tests, Helm templating and the security scans above; there is no lint or type check.
- `make up` rebuilds and reloads every image each time.

## Next steps

Finish the cluster eval of version 2 (then three runs per incident), add faults outside the 11 categories, record a hand-diagnosis baseline with `evals/manual_baseline.py`, and record the demo video. Build and scan the service images on pull requests too; today that happens only on pushes to main.
