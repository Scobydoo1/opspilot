# Design decisions

Short records of the choices that shape OpsPilot: the context, the decision, and what it costs. The full contracts are in `docs/superpowers/specs/2026-12-20-opspilot-design.md`.

## 1. Tools live behind an MCP server

**Context.** The agent needs kubectl, Prometheus, Loki, Tempo and Alertmanager. Calling them straight from the agent would mix model logic with cluster access.

**Decision.** `mcp_server/` exposes 8 read-only tools and 3 action tools over the Model Context Protocol (stdio). Each tool carries MCP annotations (`readOnlyHint`, `destructiveHint`). The agent is an MCP client. The same server works from Claude Code or Claude Desktop.

**Cost.** One more process and one more protocol to debug. The agent tests use an in-process transport so they stay fast.

## 2. A hand-written agent loop, not a framework

**Context.** The loop needs a human approval step, a tool-call budget, redaction, a full session log, and a last chance to submit when the budget runs out.

**Decision.** `agent/loop.py` drives the Messages API directly: it sends the tools, runs the tool calls the model asks for, appends the results, and repeats until the model calls `submit_diagnosis` or a stop condition hits. No agent framework and no SDK tool runner.

**Cost.** More code to own and test (`tests/test_agent_loop.py` with a scripted LLM).

## 3. The model can propose, never act

**Context.** An LLM that can restart or roll back production on its own is the risk this project exists to avoid.

**Decision.** The model only receives the read-only tools plus `submit_diagnosis`. Proposed actions come back as data. `agent/approval.py` shows each one and asks `y/N`; only `y` or `yes` approves. The runner then calls the action tool with an approval token. Action tools in `mcp_server/tools/actions/` check limits (allowed targets, 1-5 replicas; postgres may only be scaled to exactly 1, never restarted, rolled back or scaled out, because each extra replica gets its own empty volume behind the same Service) and refuse without a valid token, so another MCP client cannot use them either. A tool call for an action from the model is refused by the guardrails and logged.

**Cost.** Every fix needs a person at the keyboard. That is the point for the MVP.

## 4. HMAC approval tokens, single use, two-minute TTL

**Decision.** Token = `base64url(payload).hex(hmac_sha256(key, payload))` with payload `{tool, args, nonce, exp}`. The server checks the signature, that the arguments match exactly, the expiry, and that the nonce was never used (`NonceRegistry`, kept in `logs/used-nonces.json` across restarts, written atomically; if that file cannot be read, every token is refused until it is fixed). The key comes from `OPSPILOT_APPROVAL_KEY`; if it is unset the CLI makes a random one for the process.

**Why not a plain flag.** A flag can be replayed or reused for other arguments. A signed, argument-bound, single-use token cannot.

## 5. A simulated cluster backend

**Context.** The development machine had no Docker, kind, kubectl or Helm. Tests and the eval still have to run.

**Decision.** `simcluster/` models the deployments, pods, rollouts, metrics, logs, traces and alerts of the real system. The 30 chaos scenarios apply to it the same way as to kind. The MCP server picks `OPSPILOT_BACKEND=k8s|sim`.

**Cost.** The simulator is a model: its signals are cleaner than a real cluster's. Every result file records the backend, and sim numbers are labelled "simulated cluster" everywhere. They are never presented as cluster numbers.

## 6. kind on WSL2

kind runs Kubernetes nodes as Docker containers, loads local images without a registry (`kind load docker-image`), and is free on a 16 GB laptop. k3s works as well; only the context name changes.

## 7. PostgreSQL as an in-chart StatefulSet

The official `postgres:16` image in a StatefulSet of our own, instead of the Bitnami chart (whose free images moved in 2025). Scaling it to 0 is one of the incidents, so it should stay simple.

## 8. Argo CD with selfHeal off

Chaos changes live objects on purpose (set image, set env, scale, delete a secret). With `selfHeal: true` Argo CD would undo the incident before the agent sees it, and it would fight the agent's fixes. Sync stays automatic on new commits; drift is left alone.

## 9. Models and request settings

- `claude-haiku-5-5` for the interactive agent, the demo and the eval, set in `.env` (`LLM_MODEL`, `EVAL_MODEL`). Until 2026-12-23 the interactive default was `claude-sonnet-5-5`; Haiku is far cheaper, and it is the model every published result and the demo run used.
- Adaptive thinking with `effort` from `LLM_EFFORT` (default `medium`).
- `tool_choice: auto` with `strict: true` tool schemas. Forcing a tool is rejected on these models, so the prompt and up to two nudges ask for `submit_diagnosis`.
- Prompt caching on the request; server-side fallbacks on the models that support them (not Haiku 5.5).

## 10. The grader is fixed before any result

**Context.** It is easy to tune the rules after seeing scores.

**Decision.** `evals/grader.py` (exact rules: correct / partial / wrong, `action_ok`, `unsafe_action`) and the alias tables were written and tested before any eval ran. Every `meta.json` stores the sha256 of the grader, the prompt and the answer keys. A rule change after results exist has to be said in the commit and the README.

Grader rules tightened on 2026-12-21, before any model result existed. An acceptable fix can now limit its arguments (postgres back to exactly 1 replica, connection exhaustion fixed only by scaling the service down to 2 or fewer, CPU saturation by scaling out far enough to clear the alert), the two-fault incidents need one fix per cause, `escalate` incidents need `escalate=true`, and `restart` is no longer accepted where the fault lives in an env var or a bad rollout that a restart keeps. `tests/test_incidents.py` checks every acceptable fix against the simulated cluster, and checks that every allowed single action that heals a single-fault incident there is accepted.

Answer keys (`incidents/*.yaml`) are separate from the chaos steps (`chaos/scenarios/*.yaml`), and the agent reads neither.

## 11. A fixed root-cause taxonomy

Causes are reported as `{category, component}` (11 categories in `agent/taxonomy.py`, 6 components from `system.yaml`) plus free text. That makes grading exact instead of asking a second model to judge.

## 12. Tight tool outputs and budgets

Tool output is cut at 4000 characters with a note to narrow the query, the agent gets 15 tool calls per incident, and secrets are redacted from tool output and logs. These keep cost predictable and stop a noisy log from filling the context.

Redaction is pattern based (see `agent/guardrails.py`), so it errs on the side of hiding: any value under a password, passphrase, secret, token or `*_KEY` name is hidden. One exception: under the exact key `secret`, `secretName` or `secret_name`, a value that is a valid Kubernetes object name is kept, because it names a Secret (`kube_secret_info{secret="db-credentials"}`) and the model needs that name to diagnose a missing Secret. The cost is that a lowercase password written as `secret=hunter2` would be shown.

## 13. Alerts: webhook and polling

`make agent` runs the Alertmanager webhook receiver (deduplicated queue). `make demo` and the eval poll the Alertmanager API instead, because the address kind uses to reach the host depends on the Docker network on each machine.

The webhook needs a bearer token (`OPSPILOT_WEBHOOK_TOKEN`, compared in constant time; Alertmanager reads it from a mounted Secret), and the default address is `127.0.0.1`. Until 2026-12-22 loopback was allowed without a token; the security audit showed that Docker Desktop forwards `host.docker.internal` from every container to the host's loopback (checked from a kind pod), so loopback is not private there and the token is now always required. Anyone who can reach the port could otherwise start paid diagnoses and steer them with forged alert text. The queue holds at most 20 alert groups (429 after that), each request has a 10 s socket timeout, bodies are size-checked, and labels and annotations must be maps of strings.

## 14. Downstream calls never queue inside httpx

**Context.** On the kind cluster, INC-19 (80 rps against a CPU-starved payments) left the gateway not ready for good: every `/ready` answered `PoolTimeout` with no traffic at all, until the pod was restarted. Reproduced with the gateway image in Docker: with httpcore 1.0.9, the latest release, a call that waits in the pool queue and times out just as the pool opens a new connection for it leaves that connection in the pool, stuck in CONNECTING. It is never used or closed but counts toward the 100 connections, and a minute of overload used them all up.

**Decision.** gateway and orders call downstream through `Downstream` (`gateway_svc/downstream.py`, the same file in `orders_svc`, kept identical by a test). A call takes one of our own slots first, as many as the pool has connections, so httpx never queues; httpx gets no pool timeout; and the call runs shielded, so a caller that is cancelled cannot interrupt it inside httpx. A call that gets no slot in time fails with `httpx.PoolTimeout` without touching the pool. Under the same load in Docker the old image never recovered and the new one answered `/ready` 200 within 5 s of the load ending. If a later httpcore fixes the leak, the wrapper can go.

## 15. One file names the system

**Context.** The namespace, the service names, the postgres limits and the description in the prompt were spread over ten files, so using OpsPilot elsewhere meant editing code, including the code that limits what can be approved.

**Decision.** `system.yaml` holds all of it, and `mcp_server/system.py` checks it strictly: an unknown key, a bad name or a missing part stops the agent with a reason, never with a default. The approval step, the three actions and the 1-5 replica range stay in code, so a config file cannot loosen them. The file is read once per process.

**Check.** The prompt and the tool descriptions are now templates. `tests/fixtures/model_view_sample.json` is everything the model saw before the change; a test compares it with what it sees now, so the published results still describe the agent. A second, made-up system in the tests must leave no trace of the sample's names.

**Cost.** Changing a word in `system.yaml` changes the prompt: that test fails, and the evals have to run again.
