# OpsPilot

OpsPilot is a portfolio project: an MCP-based AI agent that diagnoses
incidents in a small Kubernetes microservices system (k3s/kind on a laptop),
proposes a fix, and acts only after human approval. It ends with an eval over
30 seeded incidents.

Read `docs/PROJECT_BRIEF.md` (goals, constraints, done-when) and
`docs/superpowers/specs/2026-12-20-opspilot-design.md` (architecture and
contracts) before changing anything non-trivial.

## Stack
- Services: gateway + orders (Python 3.12, FastAPI), payments (Java 21,
  Spring Boot 4), PostgreSQL
- Deploy: Docker, kind (or k3s), Helm, Argo CD, GitHub Actions -> GHCR,
  Terraform for cluster add-ons
- Observability: Prometheus + Alertmanager, Grafana, Loki + Promtail,
  OpenTelemetry -> Tempo
- Agent: Python, MCP SDK, Claude via the Anthropic SDK (key or `ant auth login`;
  provider set by `LLM_PROVIDER`, model by `LLM_MODEL`)
- Eval: pytest + `evals/run_eval.py`, results to `evals/results/<date>/`
- Backends: `OPSPILOT_BACKEND=k8s` (real cluster) or `sim` (in-repo simulated
  cluster in `simcluster/`, used by tests and offline demos)
- `system.yaml` names the system the agent looks after (namespace, workloads, limits,
  prompt texts). Changing its text changes the prompt, so the evals must run again.

## Rules
- Work in small steps. Before each step, state the plan and the files you
  will touch.
- Write tests first for agent tools, guardrails, approval and the grader; run
  them before saying a step is done.
- Never run destructive commands (kubectl delete namespace, helm uninstall,
  docker system prune, git push --force) without asking first.
- Action tools (restart, rollback, scale) live in `mcp_server/tools/actions/`
  and must only run through `agent/approval.py` (they refuse to run without a
  valid, single-use approval token).
- The LLM is only ever given read-only tools plus `submit_diagnosis`; it can
  propose an action but never execute one.
- Never commit secrets, `.env`, or `logs/`.
- Never invent eval numbers. Every metric in README must come from a file in
  `evals/results/` produced by a script in this repo, and every result file
  records which backend (`k8s` or `sim`) and model produced it. Numbers from
  the `sim` backend are never presented as cluster numbers.
- Do not change grader rules after seeing results without saying so.
- Keep README.md up to date: how to run, architecture, results, known limits.
- Use conventional commits (feat:, fix:, test:, docs:, chore:).
- Only touch the `opspilot` and `observability` namespaces.

## Commands (Linux / macOS / WSL2)
- make up            # build images, load into kind, helm upgrade --install
- make observability # kube-prometheus-stack, Loki, Promtail, Tempo
- make chaos ID=INC-01 / make restore ID=INC-01
- make agent         # start Alertmanager webhook + agent (asks y/n before acting)
- make demo          # INC-02 end to end: inject, alert, diagnose, approve
- make eval          # run the 30-incident eval (3 runs each)
- make test          # Python + Java tests
- make smoke         # POST an order through the cluster, grep request_id in 3 pods

## Commands (Windows, no make)
- python -m pytest                       # tooling + service tests
- mvn -f services/payments/pom.xml test  # payments tests
- python -m chaos.cli --backend sim run INC-01
- python -m agent.cli --backend sim --alert-file tests/fixtures/alert_inc02.json
