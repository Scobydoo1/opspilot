# Interview notes

Talking points for presenting OpsPilot. Every number you quote must come from a file in `evals/results/` (run `python -m evals.cv_line <results.csv>` to print sentences with their source).

## Numbers to quote (and where they come from)

| what | value | source |
|---|---|---|
| root cause correct, kind cluster, `claude-haiku-5-5`, 3 runs each | 83/90 (92%); 2 partial, 5 wrong; 25 of 30 incidents right in every run | `evals/results/2026-12-24-k8s-claude-haiku-5-5/summary.md` |
| earlier cluster evals, 1 run each | second version 27/30 (90%), first version 22/30 (73%) | `evals/results/2026-12-22-k8s-claude-haiku-5-5-2/summary.md` (first version: same path without `-2`) |
| acceptable fix proposed (or correctly none) / unsafe proposals | 86/90 / 0 with the published answer keys; 80/90 / 6 with the two weak keys corrected (see INC-10 below) | the 90-run `summary.md`; the corrected count is in the README |
| median time to diagnosis, mean tool calls, total LLM cost | 13.6 s, 9.0, $0.29 over 90 runs | the 90-run `summary.md` |
| simulated backend, 3 runs each (never quote as cluster numbers) | 90/90; first version 61/90, with 2 unsafe proposals caused by a simulator bug | `evals/results/2026-12-22-sim-claude-haiku-5-5-2/summary.md` |
| sample system under k6 at 20 req/s for 2 minutes | p95 28 ms, p99 39 ms, 0% failed | `evals/results/2026-12-22-k8s-k6-20rps/summary.json` |

How 22/30 became 27/30, in one minute: I read every failed session before changing anything. The prompt defined `config_error` differently from the answer keys, so slow and leaking services got the wrong label; the simulator showed a database outage that a real cluster does not have; on the cluster the agent could not see what had changed in postgres; and it stopped at the first fault. I fixed those four, left the grader and the answer keys alone, tuned on INC-01 to INC-12 and checked on INC-13 to INC-30. Then I ran every incident three times on the cluster to see whether 27/30 was luck: 83/90, with 32/36 on the tuned incidents and 51/54 on the others.

Say the limits before they ask: the 90 runs are 30 incidents three times, not 90 independent tests (84-98% when whole incidents are resampled); the eval was cut off twice and resumed; part of the gain over the first version is a clearer definition and not better reasoning; and the incidents are seeded. Still wrong: two false alarms (INC-11, INC-28) where the agent blamed a database incident that had already ended, INC-19 where it ran out of tool calls, one INC-12 run where it took a new delay for an old one because my tool shows when a ReplicaSet was made, and one INC-03 answer in an invalid format.

The best story is INC-10. In the 30-run eval the agent refused the fix that the answer key wanted ("scaling orders down would probably not be enough") and was graded wrong. I ran the key's fix on the cluster: it ended INC-10 in 1 of 4 trials and its twin INC-27 in 0 of 3, because the 4 free connection slots stay 4 however many replicas you remove. I kept the score as measured and wrote the finding into the README. In the 90-run eval the agent proposed that weak fix every time and was graded correct, so with corrected keys those 6 runs would count as unsafe proposals. The lesson: check an answer key by running its fix, not only by reading it.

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

### 5. Hardening it like a production system

- **Situation.** The system worked, but nobody had reviewed it as an attacker would.
- **Task.** Raise it to a high security level without breaking the incident flows.
- **Action.** A full audit (0 critical or high, 3 medium, 11 low findings) and fixes: a least-privilege ServiceAccount for the agent's kubectl, default-deny NetworkPolicies (and in `observability`, only Prometheus may create alerts, only Promtail may push logs, only the services may send spans), non-root read-only containers, a webhook that needs a bearer token and caps body size, handlers and diagnoses per hour, shared secret redaction, and input limits in the services. Then the supply chain: base images, the Dockerfile frontend and third-party images pinned by digest, the OpenTelemetry agent fetched with `ADD --checksum`, every GitHub Action pinned to a commit, pip-audit and Trivy in CI with an SBOM. Trivy found critical CVEs (the OpenTelemetry Java agent's RMI deserialization, Tomcat), which were patched.
- **Result.** The three images have no fixable high or critical CVEs; two spring-webmvc CVEs fixed only in Spring 7 were accepted in `.trivyignore` with a reason and an expiry until payments moved to Spring Boot 4, which fixes them. Checked on the cluster with `kubectl auth can-i` and by trying the blocked network paths. Point to `tests/test_chart_security.py`, `tests/test_agent_rbac.py`, `tests/test_security_audit_fixes.py` and `tests/test_supply_chain.py`.

## Likely questions

**Why MCP instead of calling kubectl from the agent?** A clear boundary: the model side only ever sees tool names, schemas and text results; the cluster side enforces read-only access and approval. The same server works from other MCP clients such as Claude Code.

**Why not an agent framework?** The loop is short, and I needed custom behaviour: a tool budget with one last chance to submit, refusing action tools, redaction, and a full session log. Owning the loop made those easy to test with a scripted model.

**How do you stop prompt injection from logs?** The model cannot act, so injected text can at worst produce a wrong diagnosis or a bad proposal, which a person still has to approve. Tool output is truncated and redacted, and proposals outside the allowed targets and limits are blocked before they are shown.

**What happens when the model is unsure?** It must escalate: missing secrets, data risk, or unclear cause. Two incidents in the set expect escalation and two are false alarms where the right answer is no action.

**What does a diagnosis cost?** Read it from the `cost` column of `results.csv` (computed from the token usage of each call and the prices in `agent/pricing.py`).

**Why HMAC tokens and not JWTs?** The runner and the MCP server are the only two parties and both hold the key, so a shared-key HMAC over the canonical `{tool, args, nonce, exp}` is enough; the server compares with `hmac.compare_digest`, checks expiry and exact arguments, and burns the nonce in a file so a restart cannot replay it. Asymmetric tokens matter when the verifier must not be able to sign.

**Why pin by digest?** A tag can be moved to different content; a digest cannot. Same reason for pinning actions to a commit and for `ADD --checksum` (a wrong checksum fails the build; tested).

**Did you use AI to write it?** Answer honestly: yes, most of the code was written with Claude Code, and the commits say so. Then say what you decided (the scope, no action without an approval token, the 15-call budget, 30 incidents with answer keys, no changed grading rules, the model and its budget) and how every change was checked (tests first, the real cluster, a security audit, reading the diff). Be able to walk through `agent/loop.py`, `agent/approval.py`, `mcp_server/tokens.py`, `mcp_server/redaction.py` and `evals/grader.py` yourself.

**What would you do next?** Run it against real traffic and tune alert thresholds, approvals in Slack, more incident types (network policies, node pressure), and comparing models on the same eval.

## Coding questions this code prepares you for

Same patterns as parts of OpsPilot, useful as "I used this pattern when...": rate limits and concurrency (LeetCode 359, 362, 1188, 253: `DiagnosisLimiter`, `BoundedHTTPServer`); tokens with a TTL and single use (1797, 705; `mcp_server/tokens.py`); bounded caches (146; the memory-leak incidents); percentiles and sliding windows (295, 480, 239, 215; p95 alerts and k6); time series lookups (981, 2034); merging and ranking logs (23, 692, 937); pattern matching (44; redaction); trees of spans (1376, 690; `most_self_time`); rollout history (1472, 1146); dependency order and failure spread (210, 994, 743); grouping alerts by labels (49).

## Demo script (3-5 minutes)

1. Show the architecture picture and the incident table.
2. `make chaos ID=INC-02` (or the sim commands from the README); show the HighErrorRate alert.
3. Run the agent; while it works, show the session log growing in `logs/`.
4. Read the diagnosis and the evidence; approve the rollback with `y`.
5. Show the error rate dropping and the action in the session log.
6. Show the results table and where each number comes from.
