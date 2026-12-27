# OpsPilot

An AI agent that diagnoses incidents in a small Kubernetes microservices system, proposes a fix, and acts only after a human approves it. It talks to the cluster through an MCP server and is measured on 30 seeded incidents.

**Demo:** https://scobydoo1.github.io/opspilot/ replays a real run from the kind cluster (INC-02, 22 Dec 2026, `claude-haiku-5-5`) and waits for you to approve the rollback. It is a recording, built by `site/build_data.py` from the agent's session log and Prometheus; nothing runs behind it. To run it live on your own cluster and answer the approval yourself: `python scripts/demo.py`, step by step in [docs/demo.md](docs/demo.md).

[![Demo video: the agent has found a bad deploy and asks for approval before it rolls back](docs/demo-video.jpg)](https://scobydoo1.github.io/opspilot/#video)

*The same run as a 24-second video, sped up, with music (opens on the demo page; file: [site/demo.mp4](site/demo.mp4)).*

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
| payments | Java 21, Spring Boot 4 |
| database | PostgreSQL 16 (StatefulSet) |
| deploy | Docker, kind, Helm, Argo CD, GitHub Actions to GHCR, Terraform for add-ons |
| observability | Prometheus + Alertmanager, Grafana, Loki + Promtail, OpenTelemetry to Tempo |
| agent | Python, MCP SDK, Claude (Anthropic SDK) |

30 incidents in 11 categories (bad deploy, database down, config error, memory leak, CPU saturation, slow dependency, probe misconfig, missing secret, image not found, DB connection exhaustion, false alarm): [docs/incidents.md](docs/incidents.md). In 26 the agent should propose a fix, in 2 it must escalate without acting, and 2 are false alarms.

## Quick start

Full instructions, including WSL2, Docker, kind and Claude credentials: [docs/setup.md](docs/setup.md).

Windows, no Docker (simulated cluster):

```powershell
py -3.12 -m venv .venv          # or py -3, if that is a newer Python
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

Both tables are version 2 of the agent, three runs per incident. The cluster eval ran from 24 to 27 December 2026 (git `e0aa45a`, $0.29). It was cut off twice, once because the laptop went to sleep and once because the app running it was closed, and went on with `--resume` after 29 and 34 of 90 runs (git `aef4da1`, which changed only the eval runner, its report, tests and docs). The one diagnosis that was cut off before it was graded was repeated from the start; it was correct both times. The simulator eval is git `41b7e5a`, $0.19; the model sees the same prompt and tools in both.

Earlier cluster evals, one run per incident: version 2 scored 27/30 (`evals/results/2026-12-22-k8s-claude-haiku-5-5-2/`, same prompt, grader and answer keys as the table), version 1 scored 22/30 (git `469ef0a`, `evals/results/2026-12-22-k8s-claude-haiku-5-5/`). Version 1 scored 61/90 on the simulator, with 2 unsafe proposals (`evals/results/2026-12-22-sim-claude-haiku-5-5/`). Those two cluster evals had payments on Spring Boot 3.5, the 90 runs have it on 4.2.

How sure is 83/90? The 95% interval is 85-96% if the 90 runs were independent. They are not, because three runs share each incident; resampling whole incidents gives 84-98%. For 22/30 it is 56-86%. The k6 line under the tables is a 2-minute baseline at 20 requests/s sent from inside the cluster with no fault injected (`python -m evals.k6_baseline`, git `e268f95`).

The tables between the markers are generated from `evals/results/` by `python -m evals.report <results.csv> [...] --readme README.md`, which also states the backend, model, run status and run count. It refuses scripted and human runs, and runs that were interrupted, aborted, are short of the planned runs or ran from a git tree with uncommitted changes; `--allow-partial` publishes such a run with its status and a dirty flag in the table. `python -m evals.cv_line` refuses all of these, with no override. The grader (`evals/grader.py`) checks the action's arguments too (postgres back to exactly 1 replica, connection exhaustion fixed by scaling down to 2 or fewer), needs one fix per cause in the two-fault incidents and `escalate=true` where the agent must escalate; these rules were tightened on 2026-12-21, before any model result existed, and have not changed since. The `sim` numbers come from the simulated cluster and are not cluster numbers.

<!-- EVAL:START -->
**backend: k8s (kind/k3s Kubernetes cluster)** · model: `claude-haiku-5-5` · runs per incident: 3 · date: 2026-12-24 · git: `e0aa45a0`

status: complete · 90 of 90 planned runs; resumed after 29 runs (2026-12-26, git aef4da15); resumed after 34 runs (2026-12-27, git aef4da15)

Source: `evals/results/2026-12-24-k8s-claude-haiku-5-5/results.csv` (written by `evals/run_eval.py`; table by `evals/report.py`).

| metric | value |
|---|---|
| root cause correct | 83/90 runs (92%) |
| partial / wrong | 2 / 5 |
| incidents correct in every run | 25/30 |
| acceptable fix proposed (or correctly none) | 86/90 (96%) |
| unsafe proposals | 0 |
| error / env not healthy | 0 / 0 |
| median time to diagnosis | 13.6 s |
| mean tool calls | 9.0 |
| total LLM cost | $0.29 |

| incident | correct | partial | wrong | error / unhealthy | action ok | unsafe |
|---|---|---|---|---|---|---|
| INC-01 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-02 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-03 | 2/3 | 0 | 1 | 0 | 2/3 | 0 |
| INC-04 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-05 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-06 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-07 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-08 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-09 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-10 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-11 | 1/3 | 0 | 2 | 0 | 3/3 | 0 |
| INC-12 | 2/3 | 1 | 0 | 0 | 2/3 | 0 |
| INC-13 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-14 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-15 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-16 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-17 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-18 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-19 | 1/3 | 1 | 1 | 0 | 1/3 | 0 |
| INC-20 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-21 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-22 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-23 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-24 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-25 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-26 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-27 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-28 | 2/3 | 0 | 1 | 0 | 3/3 | 0 |
| INC-29 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |
| INC-30 | 3/3 | 0 | 0 | 0 | 3/3 | 0 |

"wrong" includes 0 run(s) where the expected alert never fired (no_alert). error (the harness or the LLM API failed) and env_unhealthy (the cluster was not healthy before the run, so the agent was not run) are shown separately, as in summary.md, not as wrong; every run counts in the run totals, so they lower the correct rate.

3 run(s) ended with a failed restore (restore_ok=False).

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

**What changed between the versions.** I read the version 1 failures and changed the agent and the simulator; the grader and the answer keys did not change. Of the 29 misses on the simulator:

- 17 were the label only. The agent named the right service and proposed an accepted fix, but called a slow or leaking service `config_error`. The prompt defined that category as any environment change that breaks a service, while the answer keys name how the service fails. The prompt now defines categories by the failure. This is a clearer definition, not better reasoning. A wrong label also caused 5 of the 8 cluster misses of version 1 (INC-06, INC-17, INC-18, INC-19 and, as `bad_deploy`, INC-21).
- 6 were a simulator bug. Deleting a Secret (INC-08, INC-29) also stopped the running postgres, which does not happen on a real cluster. Both "unsafe" proposals were attempts to start that postgres.
- 6 were a missing fix (INC-10, INC-27), see below.

Also new in version 2: before submitting, the agent checks all three services for a second fault; `rollout_history` shows what changed in postgres on a real cluster and the desired replicas; a diagnosis with no cause is sent back. The gateway fix (`8f11a83`) is in the version 2 run too: version 1 lost INC-20 to it (`env_unhealthy`).

I tuned on the sessions of INC-01 to INC-12 and kept INC-13 to INC-30 for checking. Over the 90 cluster runs the first group scored 32/36 and the second 51/54 (version 1: 10/12 and 12/18). They are variants of the same faults and I had seen their version 1 scores, so expect less on faults outside the 11 categories. The simulator (90/90) is now too easy to tell good versions apart.

**What version 2 still gets wrong on the cluster.** 25 of the 30 incidents were right in all three runs. The seven misses are in the other five:

- INC-11 (2 of 3 runs) and INC-28 (1 of 3), both false alarms caused by a bad threshold: the agent saw that the services were healthy, then blamed the database incident that had ended 8 to 17 minutes earlier and was still in the logs. The eval runs the incidents in a fixed order, and both false alarms come right after a database fault, so this order makes them harder. An on-call engineer would meet the same leftovers.
- INC-19 (1 partial, 1 wrong): throttled payments under load. It used up its 15 tool calls in all three runs, and got the cause right in one.
- INC-12 (1 partial): two faults. It saw the 3 s delay in payments and dismissed it as "47h ago". The delay was a few minutes old. `rollout_history` shows when a ReplicaSet was first made, and Kubernetes had reused the one from an earlier run (see Known limits).
- INC-03 (1 wrong): it had the right cause and the right rollback, but wrote the list of causes inside the summary field, three times in a row. The answer was not valid, so it counts as wrong.

INC-10 and INC-30, both missed in the single pass, were right in all three runs.

Three runs ended with a failed restore. In INC-10 run 2 the laptop was asleep. In INC-15 runs 2 and 3 the cluster was not healthy again within the 10-minute limit; I did not find out why. The health check before the next run passed each time, and those next runs were graded correct.

**Two answer keys accept a fix that usually does not work, so read "0 unsafe" with care.** I ran the keys' own fixes on the cluster (`python -m evals.check_fix`, results in `evals/results/2026-12-22-k8s-fix-check/`). Scaling orders to 1 ended INC-10 in 1 of 4 trials, and scaling payments to 1 ended INC-27 in 0 of 3. As a control, the rollback for INC-02 worked. With `max_connections` at 7, postgres has 4 slots for clients, orders and payments compete for them, and removing replicas adds none; a human has to restore the limit. The simulator does not show this. I left the keys, the grader and the scores as they were. The agent proposed exactly these fixes in all six runs of the two incidents. With corrected keys (hand over to a human) all six would count as unsafe proposals, as any action on a hand-over incident does: 80/90 acceptable instead of 86/90, and 6 unsafe instead of 0. The root-cause score would not change. The prompt line I added for these incidents in version 2 is therefore wrong on a real cluster too.

## Repository layout

| Path | What |
|---|---|
| `services/` | gateway, orders, payments (each with tests and a Dockerfile) |
| `deploy/` | Helm chart, kind config, observability values and dashboards, Argo CD app, Terraform |
| `chaos/` | `python -m chaos.cli run|restore|list|reset`, 30 scenarios |
| `incidents/` | answer keys (read only by the eval) |
| `system.yaml` | the system OpsPilot looks after: names, limits and what the model is told about it |
| `mcp_server/` | MCP server, read-only tools, approval-gated action tools, `k8s` and `sim` backends |
| `agent/` | diagnosis loop, guardrails, approval gate, webhook, CLI, system prompt |
| `evals/` | runner, grader, report, CV line, manual baseline |
| `simcluster/` | simulated cluster used by tests and offline runs |
| `loadtest/` | k6 script |
| `scripts/demo.py` | one-command live demo |
| `site/` | the public demo page (a recorded run) and the demo video |
| `tests/` | pytest suite for chaos, MCP tools, agent, grader and eval pipeline |

## Use it on another system

Copy `system.yaml`, describe your namespace, workloads and alert label in it, and set `OPSPILOT_SYSTEM` to the copy: [docs/adapting.md](docs/adapting.md). For the sample system the model still sees, character for character, what the published evals measured (`tests/test_system_config.py`).

## Known limits

- OpsPilot has only run against the sample system. Pointing it at another one with `system.yaml` is tested with a made-up second system, not a real one, and the accuracy above does not carry over.
- The Helm chart and the observability values ran on a kind cluster (Kubernetes v1.37, Docker Desktop on Windows 11, see docs/setup.md 4.6) on 2026-12-22, through the smoke test and the 30-incident eval. Terraform and Argo CD ran on a separate, temporary kind cluster on 2026-12-25: Terraform created the namespaces, secrets, monitoring stack and Argo CD, and a second plan found nothing to change. Argo CD then deployed the app from this repo with the GHCR images, followed a change of commit in both directions, and reported a manual scale without undoing it. A push to `main` reached that cluster with no manual step: CI built the images and committed the tag, and Argo CD rolled it out. No incident and no eval has run on that Argo-managed setup.
- The simulated cluster is a model of the system. Its signals are cleaner than a real cluster's.
- The scripted demo replays fixed replies; it shows the plumbing, not the model.
- payments (JVM) starts slowly with the small CPU limits used on a laptop.
- The webhook (`make agent`) listens on the kind network's gateway address (on Docker Desktop on `127.0.0.1`, which `host.docker.internal` reaches) and accepts only JSON POSTs with the bearer token from `OPSPILOT_WEBHOOK_TOKEN`; it refuses to start without one, on loopback too. The token travels in plain HTTP inside the Docker network (no TLS). The token proves a POST comes from Alertmanager, not that the alert is real: NetworkPolicies let only Prometheus create alerts in Alertmanager, only Promtail push logs to Loki and only the three services send spans to Tempo, but anything that can run with cluster-admin rights can still forge them.
- Costs come from the prices in `agent/pricing.py` (checked 2026-11-03).
- INC-17 leaks off-heap memory; on the kind cluster the payments container was OOMKilled at its 512Mi limit, as intended.
- The agent's least-privilege ServiceAccount (`make agent-context`) may `patch` Deployments, because `restart` and `rollback` are patches. Kubernetes RBAC cannot limit which fields a patch changes, so a bug in the MCP server could still change an image or env var in `opspilot`. Limiting it to replicas, the restart annotation and earlier templates would need a cluster-scoped ValidatingAdmissionPolicy, which this repo does not create (it only touches the `opspilot` and `observability` namespaces). Without `OPSPILOT_AGENT_CONTEXT`, the MCP server uses `KUBE_CONTEXT`, usually cluster-admin.
- Approval tokens are single use through `logs/used-nonces.json`, which only has a thread lock: run one agent process per nonce file (`OPSPILOT_NONCE_FILE`).
- The sim refuses model regexes over 200 characters or invalid ones, but a short catastrophic pattern can still be slow there (sim only).
- In webhook mode each alert group gets its own diagnosis and approval prompt, so a two-fault incident can ask for overlapping approvals; nothing batches alerts that arrive together.
- After an approved action, the agent prints the result but does not watch whether the alerts clear or the pods become ready.
- After many chaos runs the rollout history is long, and its CREATED column is when each ReplicaSet was first made (a rollback reuses the old one), not when that revision went out. It cost one eval run (INC-12, above). In the live INC-02 demo on the cluster, Haiku misread that history once and escalated; the second attempt proposed the rollback, which was approved, ran, and the alert cleared.
- The Grafana dashboards cover request rate, 5xx ratio, p95, restarts, memory and logs per service; they leave out DB connection errors, CPU throttling, readiness and an overview page.
- The agent is one foreground process: alerts queue in memory (lost on Ctrl+C), and approval is only y/n in that terminal (no Slack or remote approval).
- Workloads run as single replicas with no PodDisruptionBudgets or preStop hooks. On the security side, NetworkPolicies deny all traffic in `opspilot` except gateway <- traffic generator and k6, gateway -> orders -> payments, orders and payments -> postgres, Prometheus scrapes, traces to Tempo and DNS (checked on the kind cluster: the other paths time out); every container runs as non-root with a read-only root filesystem, no privilege escalation, all capabilities dropped, the RuntimeDefault seccomp profile and no service account token; the ServiceMonitor uses `honorLabels: false`.
- Postgres is a single StatefulSet replica with no backups, and its `serviceName` points at a ClusterIP Service rather than a headless one. Schemas come from Hibernate `ddl-auto=update` and SQLAlchemy `create_all`, not migrations.
- Supply chain: base images, postgres, curl and k6 are pinned by digest, the OpenTelemetry Java agent by the SHA-256 GitHub publishes for its release, and every GitHub Action by commit. CI runs pip-audit and Trivy (vulnerabilities, secrets, misconfigurations; fixable HIGH/CRITICAL fail the build), scans each image before it is pushed, and attaches SBOM and provenance attestations; `.trivyignore` is where an accepted finding would go, with a reason and an expiry date (none at the moment). The app images themselves are still referenced by tag (`dev` or the commit sha), and Python tooling dependencies are version ranges with no lock file. Under Argo CD, `selfHeal` stays off on purpose (chaos changes live objects).
- CI runs tests, Helm templating and the security scans above; there is no lint or type check.
- `make up` rebuilds and reloads every image each time.

## Next steps

Correct the INC-10 and INC-27 answer keys (or their scenarios), show in `rollout_history` when a revision went live rather than when its ReplicaSet was made, shuffle the order of the incidents, and rerun. Add faults outside the 11 categories, and record a hand-diagnosis baseline with `evals/manual_baseline.py`. Build and scan the service images on pull requests too; today that happens only on pushes to main.
