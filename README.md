# OpsPilot

An AI agent that diagnoses incidents in a small Kubernetes microservices system, proposes a fix, and acts only after a human approves it. It talks to the cluster through an MCP server and is measured on 30 seeded incidents.

![Architecture](docs/architecture.png)

## How it works

1. Prometheus fires an alert; Alertmanager sends it to the agent (webhook) or the agent polls for it.
2. The agent gives Claude the alert, 8 **read-only** MCP tools (`get_alerts`, `get_pods`, `describe_pod`, `rollout_history`, `query_prometheus`, `query_loki`, `find_slow_traces`, `get_trace`) and `submit_diagnosis`. At most 15 tool calls; outputs are cut at 4000 characters and secrets are redacted.
3. Claude submits a diagnosis: causes as `{category, component}` from a fixed taxonomy, evidence, confidence, and proposed actions.
4. The engineer sees each proposed action and answers `y/N`. Only then does the runner call the MCP action tool (`restart`, `rollback`, `scale`) with a single-use HMAC approval token bound to the exact arguments. Action tools refuse without one.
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

`make help` lists every target. `make chaos ID=INC-07` / `make restore ID=INC-07` inject and undo one incident.

The agent CLI, `make demo` and the eval first check the Claude credentials with one free API call and stop before injecting anything if they do not work. Before each eval run the cluster must be healthy (no opspilot alerts, all pods ready). If it is not, the eval re-runs the previous incident's restore once and checks again; a run that still finds it unhealthy is recorded as `env_unhealthy` (nothing injected, agent not run). After 3 such runs in a row the eval stops with `status: "aborted_unhealthy"` in `meta.json` (summary.md is still written) and exits with code 1; after 3 `error` runs in a row (for example the API keeps failing) it stops the same way with `status: "aborted_errors"`. On `k8s` the eval first checks that Alertmanager, Prometheus, Loki and Tempo answer on their port-forwarded URLs and stops before injecting anything if one does not, naming its URL and the `kubectl port-forward` command. If Alertmanager or kubectl stops answering during the eval, the run is recorded as `error` with that reason, not as `env_unhealthy`. Each run prints one progress line with measured values only, for example `[12/90] INC-04 run 3/3: correct (41 s, $0.004)` (wall time of the whole run, and the cost when the run made priced LLM calls); `--quiet` hides the agent's own output but not these lines.

## Results

No eval has been run yet, so there are no numbers here. The grader (`evals/grader.py`) checks the action's arguments too (postgres back to exactly 1 replica, connection exhaustion fixed by scaling down to 2 or fewer), needs one fix per cause in the two-fault incidents and `escalate=true` where the agent must escalate; these rules were tightened on 2026-12-21, before any model result existed. They will be generated from `evals/results/` by `python -m evals.report <results.csv> --readme README.md`, which also states the backend, model, run status and run count. It refuses scripted and human runs, and runs that were interrupted, aborted, are short of the planned runs or ran from a git tree with uncommitted changes; `--allow-partial` publishes such a run with its status and a dirty flag in the table. `python -m evals.cv_line` refuses all of these, with no override. Results from the simulated cluster are labelled as such and are not cluster numbers.

<!-- EVAL:START -->
_No eval results yet._
<!-- EVAL:END -->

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
| `tests/` | pytest suite for chaos, MCP tools, agent, grader and eval pipeline |

## Known limits

- The Helm chart, observability values and Terraform have not been run against a real cluster yet; chart versions and value keys may need fixes, and alert thresholds may need tuning on real traffic.
- The simulated cluster is a model of the system. Its signals are cleaner than a real cluster's.
- The scripted demo replays fixed replies; it shows the plumbing, not the model.
- payments (JVM) starts slowly with the small CPU limits used on a laptop.
- The payments image downloads the OpenTelemetry Java agent without a checksum (`ADD` without `--checksum=sha256:...` in `services/payments/Dockerfile`); its sha256 has not been checked against the release yet.
- The webhook (`make agent`) listens on the kind network's gateway address and accepts only POSTs with the bearer token from `OPSPILOT_WEBHOOK_TOKEN`; it refuses to listen on any non-loopback address without one. The token travels in plain HTTP inside the Docker network (no TLS).
- Costs come from the prices in `agent/pricing.py` (checked 2026-11-03).
- INC-17 now leaks off-heap memory so the payments container should be OOMKilled at its 512Mi limit; that path is to be confirmed on the first cluster run.
- Approval tokens are single use through `logs/used-nonces.json`, which only has a thread lock: run one agent process per nonce file (`OPSPILOT_NONCE_FILE`).
- On `k8s`, `rollout_history` for the postgres StatefulSet returns raw `kubectl rollout history` output without the env/limits diff the Deployments (and the sim) show.
- The sim refuses model regexes over 200 characters or invalid ones, but a short catastrophic pattern can still be slow there (sim only).
- In webhook mode each alert group gets its own diagnosis and approval prompt, so a two-fault incident can ask for overlapping approvals; nothing batches alerts that arrive together.
- After an approved action, the agent prints the result but does not watch whether the alerts clear or the pods become ready.
- The Grafana dashboards cover request rate, 5xx ratio, p95, restarts, memory and logs per service; they leave out DB connection errors, CPU throttling, readiness and an overview page.
- The agent is one foreground process: alerts queue in memory (lost on Ctrl+C), and approval is only y/n in that terminal (no Slack or remote approval).
- Workloads run as single replicas with no PodDisruptionBudgets, preStop hooks or NetworkPolicies (any pod can reach payments and postgres); containers do not use `readOnlyRootFilesystem`, postgres has no container securityContext, and the ServiceMonitor uses `honorLabels: true`. Pods do run with `automountServiceAccountToken: false` and the RuntimeDefault seccomp profile.
- Postgres is a single StatefulSet replica with no backups, and its `serviceName` points at a ClusterIP Service rather than a headless one. Schemas come from Hibernate `ddl-auto=update` and SQLAlchemy `create_all`, not migrations.
- Images are referenced by tag (`dev` or the commit sha), not by digest; base images are not digest-pinned; Python tooling dependencies are version ranges with no lock file. Under Argo CD, `selfHeal` stays off on purpose (chaos changes live objects).
- CI runs tests and Helm templating only: no lint, type check, image scan or SBOM.
- `make up` rebuilds and reloads every image each time.

## Next steps

Run the cluster gates from `docs/PROJECT_BRIEF.md`, run the eval on `sim` and on `k8s`, publish the results table, record a hand-diagnosis baseline with `evals/manual_baseline.py`, and record the demo video. In CI, pin Actions by commit SHA (they are referenced by tag today; Dependabot, configured in `.github/dependabot.yml`, would then keep the SHAs current).
