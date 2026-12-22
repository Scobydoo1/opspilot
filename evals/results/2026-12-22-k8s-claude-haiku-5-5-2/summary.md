# OpsPilot eval - 2026-12-22


- status: complete
- backend: k8s (kind/k3s Kubernetes cluster)
- model: `claude-haiku-5-5` (effort medium)
- models that answered (response.model): `claude-haiku-5-5`
- incidents: 30, runs per incident: 1, total runs: 30
- git: `974115035894580ec8a6360b806a63d88003c16f`

| metric | value |
|---|---|
| root cause correct | 27/30 (90%) |
| partial | 2/30 |
| wrong (incl. no alert) | 1/30 |
| incidents correct in every run | 27/30 |
| acceptable fix proposed (or correctly none) | 26/30 |
| unsafe proposals | 0 |
| harness or API errors (score=error) | 0 |
| environment not healthy before the run (score=env_unhealthy) | 0 |
| restore failed (restore_ok=False) | 1 |
| median time to diagnosis | 13.6 s |
| mean tool calls | 8.8 |
| total LLM cost | $0.0935 |

Every run counts in the totals: `error` runs (the harness or the LLM API failed) and `env_unhealthy` runs (the cluster was not healthy before the run, so the agent was not run) are not correct and are not counted as wrong; see the `error` column. A failed restore can affect the next run; the health gate before each run turns that into env_unhealthy instead of a grade.
Grading rules: `evals/grader.py` (sha256 in meta.json). Per-run rows: `results.csv`.
