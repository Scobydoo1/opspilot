"""Print CV / interview sentences from an eval results.csv, each with its source.

    python -m evals.cv_line evals/results/<dir>/results.csv
"""

from __future__ import annotations

import sys

from evals.report import read_meta, read_rows, rel, summarize


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: python -m evals.cv_line evals/results/<dir>/results.csv", file=sys.stderr)
        return 2
    csv_path = argv[0]
    rows, meta = read_rows(csv_path), read_meta(csv_path)
    s = summarize(rows)
    backend = meta.get("backend", rows[0]["backend"] if rows else "?")
    where = ("on a simulated Kubernetes cluster (simcluster)" if backend == "sim"
             else "on a local kind/k3s Kubernetes cluster")
    src = f"[source: {rel(csv_path)}]"
    model = meta.get("model", "?")
    runs = meta.get("runs", "?")
    print(f"- Built an MCP-based incident agent that found the root cause in {s['correct']}/{s['runs']} runs "
          f"({100 * s['correct'] / max(1, s['runs']):.0f}%) of {s['incidents']} seeded incidents {where}, "
          f"model {model}, {runs} run(s) per incident. {src}")
    print(f"- It proposed an acceptable fix (or correctly proposed none) in {s['action_ok']}/{s['runs']} runs, made "
          f"{s['unsafe']} unsafe proposal(s), and never ran an action without a human approval token. {src}")
    cost = f", total LLM cost ${s['total_cost_usd']:.2f}" if s["total_cost_usd"] is not None else ""
    print(f"- Median time to diagnosis {s['median_seconds']} s with {s['mean_tool_calls']} tool calls on average"
          f"{cost}. {src}")
    if backend == "sim":
        print("  (Say 'simulated cluster' when quoting these numbers; they are not real-cluster results.)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
