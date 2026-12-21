# Interview notes

Talking points for presenting OpsPilot. Every number you quote must come from a file in `evals/results/` (run `python -m evals.cv_line <results.csv>` to print sentences with their source). Until an eval has run, talk about the design and the guarantees, not about accuracy.

## 30-second pitch

OpsPilot is an incident-response agent for a small Kubernetes system: three services (two FastAPI, one Spring Boot), PostgreSQL, and the usual observability stack. When an alert fires, Claude investigates through an MCP server that only exposes read-only tools: pods, rollout history, PromQL, LogQL and traces. It submits a structured diagnosis and proposes a fix. Nothing changes in the cluster until an engineer types `y`, and the action tool itself refuses to run without a signed, single-use approval token. I measured it on 30 seeded incidents with grading rules I fixed before running anything.

## STAR stories

### 1. Making an LLM safe to point at a cluster

- **Situation.** An agent that can restart or roll back services is useful and dangerous. Prompts like "never act without asking" are not a control.
- **Task.** Let the model propose fixes but make it impossible for it to execute one.
- **Action.** Three layers. (1) The model is only given read-only tools plus `submit_diagnosis`; actions come back as data. (2) The runner asks a person `y/N` per action, and only then mints an HMAC token over `{tool, args, nonce, expiry}`. (3) The MCP action tools check limits (allowed targets, 1-5 replicas; the database may only be scaled back to exactly 1 replica, because a second replica would be a second, empty database behind the same Service), verify the token, match the arguments exactly and burn the nonce. Tests cover each refusal path.
- **Result.** An action tool call from the model is refused and logged; a token cannot be replayed or reused for other arguments. Point to `tests/test_actions.py`, `tests/test_tokens.py`, `tests/test_guardrails.py` and the `unsafe proposals` column of the eval.

### 2. An eval I could not fool myself with

- **Situation.** "The agent got it right" is easy to claim and hard to measure.
- **Task.** A repeatable score over many incident types.
- **Action.** 30 chaos scenarios in 11 categories, each with an answer key the agent never sees. The agent reports causes from a fixed taxonomy, so the grader uses exact rules (correct / partial / wrong, plus whether the proposed action was acceptable or unsafe). I wrote and tested the grader before the first run, and every result directory stores the sha256 of the grader, prompt and answer keys plus the git commit, backend and model.
- **Result.** Quote accuracy, unsafe proposals, median time to diagnosis and cost per diagnosis from `summary.md`. Say which backend produced them.

### 3. Working without a cluster

- **Situation.** My development machine had no Docker or Kubernetes, but I needed tests and fast iteration.
- **Action.** I built `simcluster/`, a model of the deployments, rollouts, metrics, logs, traces and alerts, and made the MCP server switch backends with one variable. The same 30 chaos scenarios apply to it and to kind.
- **Result.** The whole pipeline (chaos, MCP, agent, eval) runs in CI and on Windows. The trade-off: simulated signals are cleaner than real ones, so those numbers are always labelled as simulated.

### 4. A bug the tests found

Pick a real one from the history, for example: when payments was slow, the slow-trace tool named orders (the direct child of the gateway span) instead of payments, the span that actually spent the time. It now reports the span with the most self time, and a test pins that. Or: Argo CD with `selfHeal: true` would undo chaos before the agent could see it, so it is off.

## Likely questions

**Why MCP instead of calling kubectl from the agent?** A clear boundary: the model side only ever sees tool names, schemas and text results; the cluster side enforces read-only access and approval. The same server works from other MCP clients such as Claude Code.

**Why not an agent framework?** The loop is short, and I needed custom behaviour: a tool budget with one last chance to submit, refusing action tools, redaction, and a full session log. Owning the loop made those easy to test with a scripted model.

**How do you stop prompt injection from logs?** The model cannot act, so injected text can at worst produce a wrong diagnosis or a bad proposal, which a person still has to approve. Tool output is truncated and redacted, and proposals outside the allowed targets and limits are blocked before they are shown.

**What happens when the model is unsure?** It must escalate: missing secrets, data risk, or unclear cause. Two incidents in the set expect escalation and two are false alarms where the right answer is no action.

**What does a diagnosis cost?** Read it from the `cost` column of `results.csv` (computed from the token usage of each call and the prices in `agent/pricing.py`).

**What would you do next?** Run it against real traffic and tune alert thresholds, approvals in Slack, more incident types (network policies, node pressure), and comparing models on the same eval.

## Demo script (3-5 minutes)

1. Show the architecture picture and the incident table.
2. `make chaos ID=INC-02` (or the sim commands from the README); show the HighErrorRate alert.
3. Run the agent; while it works, show the session log growing in `logs/`.
4. Read the diagnosis and the evidence; approve the rollback with `y`.
5. Show the error rate dropping and the action in the session log.
6. Show the results table and where each number comes from.
