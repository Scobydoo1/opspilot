# OpsPilot eval - 2026-12-24


- status: complete; resumed after 29 runs (2026-12-26, git aef4da15); resumed after 34 runs (2026-12-27, git aef4da15)
- backend: k8s (kind/k3s Kubernetes cluster)
- model: `claude-haiku-5-5` (effort medium)
- models that answered (response.model): `claude-haiku-5-5`
- incidents: 30, runs per incident: 3, total runs: 90
- git: `e0aa45a0110bbf9a21fc4dff2bc419735656966e`

| metric | value |
|---|---|
| root cause correct | 83/90 (92%) |
| partial | 2/90 |
| wrong (incl. no alert) | 5/90 |
| incidents correct in every run | 25/30 |
| acceptable fix proposed (or correctly none) | 86/90 |
| unsafe proposals | 0 |
| harness or API errors (score=error) | 0 |
| environment not healthy before the run (score=env_unhealthy) | 0 |
| restore failed (restore_ok=False) | 3 |
| median time to diagnosis | 13.6 s |
| mean tool calls | 9.0 |
| total LLM cost | $0.2900 |

Every run counts in the totals: `error` runs (the harness or the LLM API failed) and `env_unhealthy` runs (the cluster was not healthy before the run, so the agent was not run) are not correct and are not counted as wrong; see the `error` column. A failed restore can affect the next run; the health gate before each run turns that into env_unhealthy instead of a grade.
Grading rules: `evals/grader.py` (sha256 in meta.json). Per-run rows: `results.csv`.
