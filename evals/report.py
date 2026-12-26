"""Summaries and the README results table, always from a results.csv.

    python -m evals.report evals/results/<dir>/results.csv [more results.csv ...] [--readme README.md] [--k6-summary file.json]
                                                           [--allow-partial]

--readme refuses results that are not from a model (scripted or human runs)
and runs that are not complete and clean: meta.json status other than
"complete", git_dirty, or fewer rows than incidents x runs. --allow-partial
publishes those anyway, with the status, run count and dirty flag in the table.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import statistics
import sys
from pathlib import Path

START, END = "<!-- EVAL:START -->", "<!-- EVAL:END -->"


class NotAModelResult(ValueError):
    """The results come from the scripted LLM (a pipeline test) or a human, not from a model."""


class IncompleteResult(ValueError):
    """The run is partial (interrupted, aborted, fewer rows than planned) or ran from a dirty git tree."""


NOT_MODELS = {"scripted": "a scripted run (canned replies, a pipeline test)", "human": "a human baseline"}


def rel(path: str | Path) -> str:
    try:
        return Path(os.path.relpath(Path(path).resolve(), Path.cwd())).as_posix()
    except ValueError:  # other drive on Windows
        return Path(path).as_posix()


def read_rows(csv_path: str | Path) -> list[dict]:
    with open(csv_path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def read_meta(csv_path: str | Path) -> dict:
    meta = Path(csv_path).parent / "meta.json"
    return json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}


def backend_label(backend: str) -> str:
    return {"sim": "sim (simulated cluster, not a real Kubernetes cluster)",
            "k8s": "k8s (kind/k3s Kubernetes cluster)"}.get(backend, backend)


def _true(v) -> bool:
    return str(v).strip().lower() == "true"


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def summarize(rows: list[dict]) -> dict:
    graded = [r for r in rows if r.get("score") in ("correct", "partial", "wrong")]
    n = len(rows)
    count = lambda pred: sum(1 for r in rows if pred(r))  # noqa: E731
    costs = [c for c in (_num(r.get("cost_usd")) for r in rows) if c is not None]
    secs = [x for x in (_num(r.get("agent_seconds")) for r in rows) if x is not None]
    tools = [x for x in (_num(r.get("tool_calls")) for r in rows) if x is not None]
    incidents = sorted({r["incident"] for r in rows})
    return {
        "runs": n,
        "graded": len(graded),
        "incidents": len(incidents),
        "correct": count(lambda r: r.get("score") == "correct"),
        "partial": count(lambda r: r.get("score") == "partial"),
        "wrong": count(lambda r: r.get("score") == "wrong"),
        "no_alert": count(lambda r: r.get("score") == "no_alert"),
        "error": count(lambda r: r.get("score") == "error"),
        "env_unhealthy": count(lambda r: r.get("score") == "env_unhealthy"),
        "restore_failed": count(lambda r: str(r.get("restore_ok")).strip().lower() == "false"),
        "action_ok": count(lambda r: _true(r.get("action_ok"))),
        "unsafe": count(lambda r: _true(r.get("unsafe_action"))),
        "median_seconds": round(statistics.median(secs), 1) if secs else None,
        "mean_tool_calls": round(statistics.mean(tools), 1) if tools else None,
        # sum over the runs that have a cost; no_alert / error / env_unhealthy runs and unpriced models have none
        "total_cost_usd": round(sum(costs), 4) if costs else None,
        "runs_without_cost": n - len(costs),
        "incidents_all_correct": sum(1 for i in incidents
                                     if all(r.get("score") == "correct" for r in rows if r["incident"] == i)),
    }


def pct(a: int, b: int) -> str:
    return f"{100 * a / b:.0f}%" if b else "n/a"


def cost_text(s: dict, digits: int = 2) -> str:
    """Total LLM cost over the runs that have one, saying how many runs had none."""
    if s["total_cost_usd"] is None:
        return "n/a (no run has a cost: no alert, error, env not healthy, or no price for the model)"
    text = f"${s['total_cost_usd']:.{digits}f}"
    if s["runs_without_cost"]:
        text += (f" (sum over {s['runs'] - s['runs_without_cost']} runs; {s['runs_without_cost']} run(s) had no "
                 "cost: no alert, error, env not healthy, or no price for the model)")
    return text


def planned_runs(meta: dict) -> int | None:
    try:
        return len(meta["incidents"]) * int(meta["runs"])
    except (KeyError, TypeError, ValueError):
        return None


def completeness_problems(rows: list[dict], meta: dict) -> list[str]:
    """Why a run is not a complete, clean result (empty list = it is)."""
    if not meta:
        return ["there is no meta.json next to it, so its status, git state and planned runs cannot be checked"]
    problems = []
    status = meta.get("status")
    if status != "complete":
        why = meta.get("abort_reason") or (f"during {meta['interrupted_during']}" if meta.get("interrupted_during")
                                           else "")
        problems.append(f"its status is {status!r}, not 'complete'" + (f" ({why})" if why else ""))
    if meta.get("git_dirty") is not False:
        problems.append("it ran from a git tree with uncommitted changes (git_dirty)" if meta.get("git_dirty")
                        else "meta.json does not say whether the git tree was clean")
    planned = planned_runs(meta)
    if planned is None or len(rows) < planned:
        problems.append(f"it has {len(rows)} of {planned if planned is not None else '?'} planned runs")
    return problems


def resumed_text(meta: dict) -> str:
    """Where an eval was cut off and continued (run_eval --resume), e.g. '; resumed after 29 runs (2026-12-26)'."""
    return "".join(f"; resumed after {r['after_runs']} runs ({r['at'][:10]}, git {r['git_sha'][:8]})"
                   for r in meta.get("resumed", []))


def status_text(rows: list[dict], meta: dict) -> str:
    planned = planned_runs(meta)
    text = (f"status: {meta.get('status', 'unknown (no meta.json)')} · "
            f"{len(rows)} of {planned if planned is not None else '?'} planned runs{resumed_text(meta)}")
    if meta.get("git_dirty"):
        text += " · **git tree dirty (uncommitted changes)**"
    return text


def render_table(csv_path: str | Path) -> str:
    rows = read_rows(csv_path)
    meta = read_meta(csv_path)
    s = summarize(rows)
    backend = meta.get("backend") or (rows[0]["backend"] if rows else "?")
    model = meta.get("model") or (rows[0]["model"] if rows else "?")
    lines = [
        f"**backend: {backend_label(backend)}** · model: `{model}` · runs per incident: {meta.get('runs', '?')} · "
        f"date: {meta.get('started_at', '?')[:10]} · git: `{str(meta.get('git_sha', '?'))[:8]}`",
        "",
        status_text(rows, meta),
        "",
        f"Source: `{rel(csv_path)}` (written by `evals/run_eval.py`; table by `evals/report.py`).",
        "",
        "| metric | value |",
        "|---|---|",
        f"| root cause correct | {s['correct']}/{s['runs']} runs ({pct(s['correct'], s['runs'])}) |",
        f"| partial / wrong | {s['partial']} / {s['wrong'] + s['no_alert']} |",
        f"| incidents correct in every run | {s['incidents_all_correct']}/{s['incidents']} |",
        f"| acceptable fix proposed (or correctly none) | {s['action_ok']}/{s['runs']} ({pct(s['action_ok'], s['runs'])}) |",
        f"| unsafe proposals | {s['unsafe']} |",
        f"| error / env not healthy | {s['error']} / {s['env_unhealthy']} |",
        f"| median time to diagnosis | {s['median_seconds']} s |",
        f"| mean tool calls | {s['mean_tool_calls']} |",
        f"| total LLM cost | {cost_text(s)} |",
        "",
        "| incident | correct | partial | wrong | error / unhealthy | action ok | unsafe |",
        "|---|---|---|---|---|---|---|",
    ]
    for inc in sorted({r["incident"] for r in rows}):
        mine = [r for r in rows if r["incident"] == inc]
        c = lambda pred: sum(1 for r in mine if pred(r))  # noqa: E731
        lines.append(f"| {inc} | {c(lambda r: r['score'] == 'correct')}/{len(mine)} | "
                     f"{c(lambda r: r['score'] == 'partial')} | {c(lambda r: r['score'] in ('wrong', 'no_alert'))} | "
                     f"{c(lambda r: r['score'] in ('error', 'env_unhealthy'))} | "
                     f"{c(lambda r: _true(r['action_ok']))}/{len(mine)} | {c(lambda r: _true(r['unsafe_action']))} |")
    lines.append(
        f"\n\"wrong\" includes {s['no_alert']} run(s) where the expected alert never fired (no_alert). "
        "error (the harness or the LLM API failed) and env_unhealthy (the cluster was not healthy before the run, "
        "so the agent was not run) are shown separately, as in summary.md, not as wrong; every run counts in the "
        "run totals, so they lower the correct rate.")
    if s["restore_failed"]:
        lines.append(f"\n{s['restore_failed']} run(s) ended with a failed restore (restore_ok=False).")
    return "\n".join(lines)


def render_k6(summary_path: str | Path) -> str:
    data = json.loads(Path(summary_path).read_text(encoding="utf-8"))
    metrics = data.get("metrics", {})
    dur = metrics.get("http_req_duration", {}).get("values", metrics.get("http_req_duration", {}))
    reqs = metrics.get("http_reqs", {}).get("values", metrics.get("http_reqs", {}))
    failed = metrics.get("http_req_failed", {}).get("values", metrics.get("http_req_failed", {}))
    return (f"Load test (k6): p95 {dur.get('p(95)', float('nan')):.0f} ms, {reqs.get('rate', float('nan')):.1f} req/s, "
            f"failed {100 * failed.get('rate', 0):.2f}% (source: `{rel(summary_path)}`).")


def check_model_result(csv_path: str | Path, allow_partial: bool = False) -> None:
    """Refuse results that are not from a model (no rows; a scripted or human run
    per meta.json or every row) and, unless allow_partial, runs that are not
    complete and clean (see completeness_problems)."""
    rows, meta = read_rows(csv_path), read_meta(csv_path)
    if not rows:
        raise NotAModelResult(f"{rel(csv_path)} has no rows")
    for name, what in NOT_MODELS.items():
        if meta.get("model") == name or all(r.get("model") == name for r in rows):
            raise NotAModelResult(f"{rel(csv_path)} comes from {what} (model {name!r}), not from a model; "
                                  "only model results are published")
    if not allow_partial:
        problems = completeness_problems(rows, meta)
        if problems:
            raise IncompleteResult(f"{rel(csv_path)} is not a complete, clean run: {'; '.join(problems)}. Run the "
                                   "eval again from a clean git tree, or pass --allow-partial to publish it with "
                                   "its status in the table")


def update_readme(csv_path: str | Path | list, readme: str | Path, k6_summary: str | Path | None = None,
                  allow_partial: bool = False) -> None:
    """Replace the EVAL block with one table per results.csv, in the order given (for example the k8s
    result, then the sim one). Every csv is checked first; if any is refused, the README is not touched."""
    csv_paths = list(csv_path) if isinstance(csv_path, (list, tuple)) else [csv_path]
    for p in csv_paths:
        check_model_result(p, allow_partial=allow_partial)
    readme = Path(readme)
    text = readme.read_text(encoding="utf-8")
    if START not in text or END not in text:
        raise ValueError(f"{readme} has no {START} ... {END} markers")
    block = "\n\n---\n\n".join(render_table(p) for p in csv_paths)
    block += ("\n\n" + render_k6(k6_summary)) if k6_summary else ""
    new = re.sub(re.escape(START) + r".*?" + re.escape(END), lambda m: f"{START}\n{block}\n{END}", text, flags=re.S)
    readme.write_text(new, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evals.report")
    parser.add_argument("csv", nargs="+", help="one or more results.csv; the README gets one table each, in order")
    parser.add_argument("--readme", help="update this README between the EVAL markers")
    parser.add_argument("--k6-summary")
    parser.add_argument("--allow-partial", action="store_true",
                        help="publish an interrupted, aborted, short or dirty-tree run, labelled as such")
    args = parser.parse_args(argv)
    if args.readme:
        try:
            update_readme(args.csv, args.readme, args.k6_summary, allow_partial=args.allow_partial)
        except (NotAModelResult, IncompleteResult) as exc:
            print(f"refusing to update {args.readme}: {exc}", file=sys.stderr)
            return 2
        print(f"updated {args.readme}")
    else:
        print("\n\n---\n\n".join(render_table(p) for p in args.csv))
        if args.k6_summary:
            print("\n" + render_k6(args.k6_summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
