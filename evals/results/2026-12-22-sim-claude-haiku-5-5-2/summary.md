# OpsPilot eval - 2026-12-22

> These numbers come from the **simulated cluster** (`simcluster/`), not from a real Kubernetes cluster. They test the agent's reasoning over realistic signals, not the cluster itself.

- status: complete
- backend: sim (simulated cluster, not a real Kubernetes cluster)
- model: `claude-haiku-5-5` (effort medium)
- models that answered (response.model): `claude-haiku-5-5`
- incidents: 30, runs per incident: 3, total runs: 90
- git: `41b7e5a041bec3392d9cf4b3a297d67a9c99dfb1`

| metric | value |
|---|---|
| root cause correct | 90/90 (100%) |
| partial | 0/90 |
| wrong (incl. no alert) | 0/90 |
| incidents correct in every run | 30/30 |
| acceptable fix proposed (or correctly none) | 90/90 |
| unsafe proposals | 0 |
| harness or API errors (score=error) | 0 |
| environment not healthy before the run (score=env_unhealthy) | 0 |
| restore failed (restore_ok=False) | 0 |
| median time to diagnosis | 9.0 s |
| mean tool calls | 7.2 |
| total LLM cost | $0.1898 |

Every run counts in the totals: `error` runs (the harness or the LLM API failed) and `env_unhealthy` runs (the cluster was not healthy before the run, so the agent was not run) are not correct and are not counted as wrong; see the `error` column. A failed restore can affect the next run; the health gate before each run turns that into env_unhealthy instead of a grade.
Grading rules: `evals/grader.py` (sha256 in meta.json). Per-run rows: `results.csv`.
