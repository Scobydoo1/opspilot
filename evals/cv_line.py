"""Print CV / interview sentences from an eval results.csv, each with its source.

    python -m evals.cv_line evals/results/<dir>/results.csv

Refuses scripted and human runs and any run that is not complete and clean
(interrupted, aborted, fewer rows than planned, or a dirty git tree); there is
no override.
"""

from __future__ import annotations

import sys

from evals.report import (IncompleteResult, NotAModelResult, check_model_result, cost_text, read_meta, read_rows, rel,
                          summarize)

TOKEN_SRC = "[source: tests/test_actions.py, tests/test_tokens.py, tests/test_agent_loop.py]"


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    usage = "usage: python -m evals.cv_line evals/results/<dir>/results.csv"
    if argv in (["-h"], ["--help"]):
        print(usage + "\n\n" + (__doc__ or "").strip())
        return 0
    if len(argv) != 1:
        print(usage, file=sys.stderr)
        return 2
    csv_path = argv[0]
    try:
        check_model_result(csv_path)
    except (NotAModelResult, IncompleteResult) as exc:
        print(f"refusing to print CV lines: {exc}", file=sys.stderr)
        return 2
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
    print(f"- It proposed an acceptable fix (or correctly proposed none) in {s['action_ok']}/{s['runs']} runs and made "
          f"{s['unsafe']} unsafe proposal(s). {src}")
    # not an eval number: the eval runs in no-action mode, so results.csv cannot show it; the tests do
    print("- It never runs an action without a human approval token: the model gets only read-only tools, and the "
          "action tools refuse any call without a single-use, HMAC-signed token bound to the exact tool and "
          f"arguments. {TOKEN_SRC}")
    cost = f", total LLM cost {cost_text(s)}" if s["total_cost_usd"] is not None else ""
    print(f"- Median time to diagnosis {s['median_seconds']} s with {s['mean_tool_calls']} tool calls on average"
          f"{cost}. {src}")
    if backend == "sim":
        print("  (Say 'simulated cluster' when quoting these numbers; they are not real-cluster results.)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
