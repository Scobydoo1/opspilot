# OpsPilot eval - 2026-12-22


- status: complete
- backend: k8s (kind/k3s Kubernetes cluster)
- model: `claude-haiku-5-5` (effort medium)
- models that answered (response.model): `claude-haiku-5-5`
- incidents: 30, runs per incident: 1, total runs: 30
- git: `469ef0af750dd6e61b8b8cb4f982eeb7d4e95b7e`

| metric | value |
|---|---|
| root cause correct | 22/30 (73%) |
| partial | 2/30 |
| wrong (incl. no alert) | 5/30 |
| incidents correct in every run | 22/30 |
| acceptable fix proposed (or correctly none) | 24/30 |
| unsafe proposals | 0 |
| harness or API errors (score=error) | 0 |
| environment not healthy before the run (score=env_unhealthy) | 1 |
| restore failed (restore_ok=False) | 1 |
| median time to diagnosis | 11.0 s |
| mean tool calls | 7.1 |
| total LLM cost | $0.0770 (sum over 29 runs; 1 run(s) had no cost: no alert, error, env not healthy, or no price for the model) |

Every run counts in the totals: `error` runs (the harness or the LLM API failed) and `env_unhealthy` runs (the cluster was not healthy before the run, so the agent was not run) are not correct and are not counted as wrong; see the `error` column. A failed restore can affect the next run; the health gate before each run turns that into env_unhealthy instead of a grade.
Grading rules: `evals/grader.py` (sha256 in meta.json). Per-run rows: `results.csv`.
