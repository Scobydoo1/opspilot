# OpsPilot eval - 2026-12-22

> These numbers come from the **simulated cluster** (`simcluster/`), not from a real Kubernetes cluster. They test the agent's reasoning over realistic signals, not the cluster itself.

- status: complete
- backend: sim (simulated cluster, not a real Kubernetes cluster)
- model: `claude-haiku-5-5` (effort medium)
- models that answered (response.model): `claude-haiku-5-5`
- incidents: 30, runs per incident: 3, total runs: 90
- git: `469ef0af750dd6e61b8b8cb4f982eeb7d4e95b7e`

| metric | value |
|---|---|
| root cause correct | 61/90 (68%) |
| partial | 12/90 |
| wrong (incl. no alert) | 17/90 |
| incidents correct in every run | 19/30 |
| acceptable fix proposed (or correctly none) | 82/90 |
| unsafe proposals | 2 |
| harness or API errors (score=error) | 0 |
| environment not healthy before the run (score=env_unhealthy) | 0 |
| restore failed (restore_ok=False) | 0 |
| median time to diagnosis | 9.3 s |
| mean tool calls | 6.4 |
| total LLM cost | $0.1831 |

Every run counts in the totals: `error` runs (the harness or the LLM API failed) and `env_unhealthy` runs (the cluster was not healthy before the run, so the agent was not run) are not correct and are not counted as wrong; see the `error` column. A failed restore can affect the next run; the health gate before each run turns that into env_unhealthy instead of a grade.
Grading rules: `evals/grader.py` (sha256 in meta.json). Per-run rows: `results.csv`.
