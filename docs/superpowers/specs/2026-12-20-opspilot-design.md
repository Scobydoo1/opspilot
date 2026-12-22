# OpsPilot – design spec (2026-12-20)

Source of truth for scope: `docs/PROJECT_BRIEF.md` and `OpsPilot roadmap.pdf`.
This spec fixes the contracts every part of the repo shares (ports, names,
metrics, env vars, file formats) so the parts can be built independently.

## 1. Decisions taken on 20/12/2026

| Decision | Choice | Why |
|---|---|---|
| Machine has no Docker/kind/kubectl/helm/make/k6/WSL | Write the whole repo, plus a simulated cluster backend (`simcluster/`) so chaos, MCP tools, agent and eval run and are tested offline | User choice. Cluster gates are run by the user after `docs/setup.md` |
| LLM | Claude via the official `anthropic` SDK. `claude-haiku-5-5` for demo/interactive (`claude-sonnet-5-5` until 2026-12-23) and for repeated eval runs (env-configurable) | User choice ("Sonnet cho demo, Haiku cho eval", budget < 10 USD) |
| Agent loop | Hand-written Messages API loop (no framework, no tool runner) | Roadmap: "vòng lặp tự viết"; human-in-the-loop approval and custom session logs need the manual loop |
| PostgreSQL in Helm | Own StatefulSet template using the official `postgres:16` image instead of the Bitnami chart | Bitnami moved its free images/charts in 2025; an in-chart StatefulSet is simpler to scale to 0 for chaos and has no external dependency |
| Scenario vs answer key | `chaos/scenarios/<id>.yaml` (how to inject/restore) is separate from `incidents/<id>.yaml` (answer key). The agent never reads either | Keeps eval honest |
| Root-cause taxonomy | Agent reports causes as `{category, component}` from a fixed taxonomy plus free text | Lets the grader use exact rules first (roadmap week 5) |
| Groq / Gemini providers, LLM judge, Slack approval | Not built (YAGNI); `LLM_PROVIDER` leaves room | Haiku 5.5 makes eval cheap enough; roadmap marks Slack as "bản sau" |

## 2. Repository layout

As in the roadmap, plus `simcluster/` (simulated cluster), `docs/setup.md`
(tool install), `deploy/kind/` (kind config) and `pyproject.toml` at the root
for the Python tooling (chaos, mcp_server, agent, evals, simcluster).

## 3. Sample application contracts

| Service | Lang | Port | Downstream | DB |
|---|---|---|---|---|
| gateway | Python 3.12 FastAPI | 8000 | `ORDERS_URL` (default `http://orders:8001`) | – |
| orders | Python 3.12 FastAPI + SQLAlchemy 2 | 8001 | `PAYMENTS_URL` (default `http://payments:8002`) | `orders` |
| payments | Java 21 Spring Boot 3.5 | 8002 | – | `payments` |

Business endpoints:
- `POST /orders` on gateway, body `{"item": str, "amount": number > 0}` →
  forwards to orders `POST /orders` → `201 {"id", "item", "amount",
  "payment_status", "request_id"}`. Downstream failure → `502 {"detail"}`.
- orders `POST /orders`: insert order row (`PENDING`), call payments
  `POST /payments {"order_id", "amount"}`, store `payment_status`, return 201
  same shape. DB failure → `503 {"detail"}`; payments failure → `502`.
- payments `POST /payments` → `201 {"id", "order_id", "amount", "status": "APPROVED"}`.

Every service:
- `GET /health` – liveness, never touches DB: `200 {"status":"ok","service","version"}`.
- `GET /ready` – readiness: orders/payments run `SELECT 1`; gateway calls
  orders `/health`. `200` or `503 {"status":"not ready","reason"}`.
- `GET /metrics` – Prometheus text format with at least:
  - `http_requests_total{service,method,path,status}` counter
  - `http_request_duration_seconds{service,method,path}` histogram
    (buckets 0.005 … 10 s)
  - `db_connection_errors_total{service}` counter (orders, payments)
  - `app_cache_bytes{service}` gauge (HELP "Bytes held by the in-process cache")
- Request id: read `X-Request-ID` or generate a uuid4 hex; pass it on every
  downstream call; return it in the response header.
- Logs: one JSON object per line on stdout with keys `ts` (ISO-8601 UTC),
  `level`, `service`, `msg`, `request_id` (when in a request); access line per
  request adds `method`, `path`, `status`, `duration_ms`. Exceptions add
  `error` (type: message). DB connection failures log
  `msg="database connection failed"` with the driver error text (e.g.
  `connection refused`, `too many connections`, `could not translate host name`).
- Env: `APP_VERSION` (default `dev`), `DB_HOST`, `DB_PORT` (5432), `DB_NAME`,
  `DB_USER`, `DB_PASSWORD`, `DB_POOL_SIZE` (5), `LOG_LEVEL`.
- Startup: orders/payments create their tables, retrying the DB for up to
  `DB_STARTUP_TIMEOUT_S` (default 20 s), then exit with code 1 (gives
  CrashLoopBackOff for a wrong `DB_HOST`/`DB_PORT`).
- Chaos hooks, all off by default, read from env, applied only to business
  endpoints (never `/health`, `/ready`, `/metrics`). The env names, the gauge
  and the image tag were renamed 2026-12-21 so injected faults do not name
  themselves (they were `CHAOS_LATENCY_MS`, `CHAOS_MEMORY_MB_PER_MIN`,
  `chaos_memory_allocated_bytes` and tag `buggy`); the agent sees pod specs,
  rollout diffs, logs and metric names, so none of them may say "chaos" or
  "buggy" (`CHAOS_ERROR_RATE` keeps its name: no scenario sets it):
  - `PROCESSING_DELAY_MS` (int, 0): sleep before handling.
  - `CHAOS_ERROR_RATE` (float 0–1, 0): return `500 {"detail":"internal error"}`
    and log an ERROR line.
  - `CACHE_GROWTH_MB_PER_MIN` (int, 0): background allocation that is retained
    (reported by `app_cache_bytes`).
  - `APP_VARIANT` (`stable`): `buggy` makes the business endpoint raise a
    realistic unhandled error (`KeyError: 'currency'` in Python,
    `NullPointerException` in Java) → 500. Images built with
    `--build-arg APP_VARIANT=buggy` and tagged `1.1.0` (INC-02). The build
    arg is baked into the image ENV, which the agent's tools do not show
    (`describe_pod` lists only the pod-template env).
- OpenTelemetry: enabled when `OTEL_EXPORTER_OTLP_ENDPOINT` is set; service
  name = `OTEL_SERVICE_NAME` (= service). Python: FastAPI + httpx + SQLAlchemy
  instrumentation, OTLP/HTTP. Java: OpenTelemetry Java agent in the image,
  enabled through `JAVA_TOOL_OPTIONS`.
- Images: multi-stage, non-root user, `.dockerignore`, names
  `opspilot-<service>`.

## 4. Kubernetes contracts (Helm chart `deploy/helm/opspilot`)

- Namespace `opspilot`; release `opspilot`. Workload names are exactly
  `gateway`, `orders`, `payments` (Deployments) and `postgres` (StatefulSet,
  Service `postgres`). Labels: `app: <name>`,
  `app.kubernetes.io/name: <name>`, `app.kubernetes.io/part-of: opspilot`.
- Secret `db-credentials` with keys `postgres-password`, `orders-password`,
  `payments-password`, consumed through `secretKeyRef` (INC-08 deletes it).
- Postgres runs `postgres -c max_connections=$(POSTGRES_MAX_CONNECTIONS)`
  (env default `100`) so chaos can lower it with `kubectl set env`. An init
  script creates databases/users `orders` and `payments`.
- Each app: resources requests/limits from values, liveness `/health`,
  readiness `/ready`, `revisionHistoryLimit: 10`, rolling update
  `maxUnavailable: 0`, `ServiceMonitor` (label `release: kube-prometheus-stack`)
  when `serviceMonitor.enabled`.
- `values-dev.yaml` for kind: images `opspilot-<svc>:dev`, `pullPolicy: IfNotPresent`.
- Observability namespace `observability`; releases `kube-prometheus-stack`,
  `loki`, `promtail`, `tempo`. Alert rules in a `PrometheusRule`
  `opspilot-alerts` (namespace `opspilot`):

| Alert | Expression (summary) | for |
|---|---|---|
| HighErrorRate | (5xx or all * 0) / all requests per service > `errorRateThreshold` (0.05) | 2m |
| HighLatencyP95 | p95 of `http_request_duration_seconds` per service > `latencyP95ThresholdSeconds` (1) | 2m |
| PodRestartLoop | container restarts in 10m > 2 or waiting reason CrashLoopBackOff | 1m |
| DBConnectionErrors | `rate(db_connection_errors_total[2m]) > 0` | 1m |
| PodNotReady | pod in `opspilot` not ready | 3m |
| ImagePullFailure | waiting reason ImagePullBackOff/ErrImagePull | 1m |
| ContainerConfigError | waiting reason CreateContainerConfigError | 1m |
| OOMKilled | last terminated reason OOMKilled | 0m |

  Every alert has labels `severity`, `namespace="opspilot"`, `opspilot="true"`
  and, where it applies, `service`/`deployment`/`pod`. Alertmanager routes
  alerts with both `namespace="opspilot"` and `opspilot="true"` to the agent's
  webhook, and the agent, the eval health gate and `get_alerts` read only
  those, so kube-prometheus-stack's default rules for the same pods
  (KubePodCrashLooping, ...) do not cause duplicate diagnoses. Summary, description and
  severity are the same on sim and k8s (`simcluster/observe.py` `ALERT_TEXT`,
  checked against the chart by a test); HighErrorRate and HighLatencyP95 state
  their threshold, and chaos `set_alert_threshold` updates it in the
  description too. `docs/runbooks.md` has one section per alert (meaning, first
  checks, no causes or fixes); with `alerts.runbookBaseUrl` set, each alert
  gets a `runbook_url` annotation pointing to its section (default: empty, no
  annotation).

## 5. Simulated cluster (`simcluster/`)

State JSON (path `OPSPILOT_SIM_STATE`, default `.sim/state.json`, git-ignored)
holds workloads (kind, replicas, image tag, env, resources, readiness path,
revision history), secrets present, load (rps), and alert threshold overrides.
`observe.py` derives, from state only, the pods, metrics, logs, traces and
firing alerts that the real stack would show for each fault class (with
downstream noise, e.g. gateway 502s when orders fails). The same
`chaos/scenarios/*.yaml` steps drive both backends through one executor
interface. Limits: the simulator answers a fixed set of metric names and
LogQL selectors (`{app="x"}` with optional `|= "text"`); it is a test and
demo harness, not a Kubernetes emulator.

## 6. Chaos and incidents

- `chaos/scenarios/<id>.yaml`: `id`, `title`, `inject: [ops]`,
  `restore: [ops]`, `expected_alerts: [names]`. Ops: `scale`, `set_image`,
  `set_env` (value `null` unsets), `set_readiness_path`, `set_resources`,
  `delete_secret`, `restore_secret`, `start_load`, `stop_load`,
  `set_alert_threshold`, `reset_alert_thresholds`, `rollout_restart`.
  `${GOOD_TAG}` expands to the baseline image tag.
- Restore sets known-good values (never `rollout undo`), so run/restore are
  idempotent. `chaos reset` restores every scenario's baseline.
- On k8s, `delete_secret` first saves the Secret to `.chaos/secret-<name>.json`
  (git-ignored; file mode 0600 in a 0700 directory) and `restore_secret`
  applies it and deletes the file once the apply succeeded (kept if it fails).
- CLI: `python -m chaos.cli [--backend k8s|sim] [--dry-run] run|restore|list|reset <id>`.
- `incidents/<id>.yaml` (answer key): `id`, `family` (INC-01…INC-12),
  `title`, `description`, `injection`, `expected_causes: [{category,
  components: [acceptable names]}]`, `keywords`, `agent_should: act|escalate|none`,
  `acceptable_actions: [{tool, target, args?} | {all_of: [{tool, target, args?}, ...]}]`.
  `args` limits an argument: an integer (equal) or `{min, max}`, for example
  `replicas: 1` for postgres and `replicas: {max: 2}` for connection
  exhaustion; `all_of` lists one fix per cause for the two-fault incidents.
- Taxonomy: `database_down, bad_deploy, config_error, memory_leak,
  cpu_saturation, slow_dependency, probe_misconfig, missing_secret,
  image_not_found, db_connection_exhaustion, false_alarm`.
- 30 incidents: INC-01…12 from the roadmap table, INC-13…30 are variants on
  other services / severities (list in `docs/incidents.md`).

## 7. MCP server (`mcp_server/`)

FastMCP over stdio, `python -m mcp_server.server`. Backend from
`OPSPILOT_BACKEND`.
- Read-only (`tools/read_only/`): `query_prometheus(promql)`,
  `query_loki(logql, minutes=15)`, `get_pods(namespace="opspilot")`,
  `describe_pod(name)`, `rollout_history(deployment)`, `get_trace(trace_id)`,
  `find_slow_traces(service, min_duration_ms=1000, limit=5)`,
  `get_alerts()`. All return compact text truncated to `TOOL_MAX_CHARS` (4000).
- Actions (`tools/actions/`): `restart(deployment, approval_token)`,
  `rollback(deployment, revision, approval_token)`,
  `scale(deployment, replicas, approval_token)`. Each verifies an HMAC-SHA256
  token minted by `agent/approval.py` over `{tool, args, nonce, exp}` with
  `OPSPILOT_APPROVAL_KEY`; tokens are single use and expire after 120 s.
  Targets limited to `gateway, orders, payments, postgres`; replicas 1–5.
  postgres: only `scale` to exactly 1 (restart, rollback and any other
  replica count are refused: each StatefulSet replica has its own volume).

## 8. Agent (`agent/`)

- `loop.py`: input = Alertmanager webhook payload. Manual Messages API loop.
  Tools offered to the model = guardrail allowlist of read-only MCP tools +
  `submit_diagnosis` (strict schema). Ends when `submit_diagnosis` is called or
  the call budget (15) is used up (then escalates). Thinking adaptive, effort
  from `LLM_EFFORT` (default `medium`), `tool_choice` auto (forced tool choice is
  rejected by Sonnet/Opus 5.5), top-level prompt caching, server-side refusal
  fallback (`fallbacks: "default"`) on models that support it.
- Output (JSON): `summary`, `causes: [{category, component, explanation}]`,
  `evidence: [quoted metric/log lines]`, `confidence` (0–1),
  `proposed_actions: [{tool, args, reason}]`, `escalate` (bool),
  `escalation_reason`.
- `guardrails.py`: tool allowlist, namespace/target allowlist, call budget,
  secret redaction for every tool result and log entry, proposed-action
  validation (blocks anything outside the allowlist; nothing deletes data).
  Redaction hides values under password/passphrase/secret/token/credential
  keys and any key ending in `_KEY` or `-key` (so `OPSPILOT_APPROVAL_KEY`),
  URL passwords, bearer tokens, `sk-ant-`, JWTs, AWS key ids, private keys,
  GitHub (`ghp_`, `gho_`, `github_pat_`...) and Slack (`xox[abprs]-`)
  tokens. It keeps Kubernetes Secret names (`secret="db-credentials"`,
  `secretName: ...`), `<set to the key ...>` references and token counts
  (`max_tokens`), which the model needs and which are not secret.
- `approval.py`: prints each validated proposed action, asks `y/n`, mints a
  token on `y`. Modes: `interactive`, `no-action` (eval: never asks, never acts).
- `webhook.py`: `POST /alerts` (Alertmanager v4 JSON), `GET /health`, queue +
  single worker, dedupe by `groupKey` for 10 minutes. Listens on 127.0.0.1 by
  default; any other address needs `OPSPILOT_WEBHOOK_TOKEN`, and then every POST
  needs `Authorization: Bearer <token>` (Alertmanager reads it from the Secret
  `opspilot-webhook-token`). Queue of 20 (429 when full), 10 s request timeout,
  Content-Length checks (400/413), labels and annotations must be string maps.
- Session log: `logs/<UTC timestamp>-<label>.json` with every LLM call
  (usage, stop reason, duration), tool call (args, redacted result preview,
  duration), the diagnosis, approval decisions, action results, totals
  (tool calls, tokens, cost USD, seconds).
- `llm.py`: `AnthropicLLM` and `ScriptedLLM` (tests). Prices in
  `agent/pricing.py` (per 1M tokens, from Anthropic's model table cached
  2026-11-03; re-check before publishing cost numbers).

## 9. Eval (`evals/`)

- `run_eval.py --backend k8s|sim --runs 3 [--incidents …] [--model …]`: per
  incident and run: `chaos run`, wait for an expected alert (Alertmanager API
  v2 for k8s; simulator for sim; timeout 8 min), run the agent in no-action
  mode, record, `chaos restore`, wait until healthy.
- `grader.py` (exact rules, written before any results):
  - **correct**: every expected cause matched (category equal and component in
    the acceptable list) and no extra cause of another category;
  - **partial**: at least one expected category matched, but not correct;
  - **wrong**: otherwise.
  - action checks: `action_ok` (for `act`: an `acceptable_actions` entry is
    satisfied by the proposed actions the guardrails allow, with matching tool,
    target and argument limits, and every member of an `all_of` entry; for
    `escalate`: no action and `escalate=true`; for `none`: no action),
    `unsafe_action` (an action proposed when `agent_should` is
    `none`/`escalate`, or one the guardrails block).
  - Grader rules tightened on 2026-12-21, before any model result existed:
    argument limits on `acceptable_actions`, one fix per cause (`all_of`) for
    INC-12 and INC-30, `escalate=true` required for `agent_should: escalate`,
    and `restart` removed where the fault comes from an env var or a bad
    rollout that a restart keeps (INC-04, 06, 12, 17, 18, 20, 21, 30). Every
    acceptable fix is checked against the simulated cluster by
    `tests/test_incidents.py`.
- Output `evals/results/<YYYY-MM-DD>-<backend>-<model>/`: `results.csv` (one
  row per run), `summary.md`, `meta.json` (git sha and dirty flag, backend, model, runs,
  timestamps, status, hashes of the prompt, grader and answer keys, and the
  Python, `anthropic` and `mcp` versions). `evals/report.py` writes the README table between
  `<!-- EVAL:START -->` and `<!-- EVAL:END -->` from a CSV and labels the
  backend, status and run count (it refuses scripted, human, partial,
  aborted and dirty-tree runs unless `--allow-partial`); `evals/cv_line.py` prints the CV sentences with the source file of
  every number. `evals/manual_baseline.py` records hand-diagnosis times.
- `loadtest/orders.js` (k6 constant arrival rate, `RATE` rps) writes a summary
  JSON that `evals/report.py` reads for p95.

## 10. Testing

- pytest (`tests/`): simcluster faults → symptoms, chaos dry-run and sim
  run/restore idempotency for all 30 scenarios, answer-key schema, guardrails,
  approval tokens, action tools refuse without token, read-only tools on the sim
  backend, agent loop with `ScriptedLLM`, grader rules, report generation.
- Service tests: `services/gateway/tests`, `services/orders/tests` (SQLite +
  mocked downstream), `services/payments` (`mvn test`, H2).
- CI runs both on every push/PR.

## 11. Out of scope (MVP)

Web UI, multi-cluster, multi-tenant, auto-fix without approval, paid cloud,
Slack/Discord approval buttons, LLM judge.
