"""Record how long a human takes to diagnose an incident by hand (baseline for
the agent's time to diagnosis).

    python -m evals.manual_baseline start INC-02
    ... investigate with kubectl / Grafana ...
    python -m evals.manual_baseline stop INC-02 --category bad_deploy --component orders [--backend k8s]

Rows go to evals/results/manual-baseline.csv (graded with evals/grader.py).
Like every result file, each row records the backend (--backend, default
$OPSPILOT_BACKEND or k8s) and the "model", which is `human` here.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from evals.answer_key import load_answer_key
from evals.grader import grade

STATE = Path(".chaos") / "manual-baseline.json"
OUT = Path("evals") / "results" / "manual-baseline.csv"
FIELDS = ["incident", "started_at", "seconds", "backend", "model", "category", "component", "score", "notes"]
MODEL = "human"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evals.manual_baseline")
    parser.add_argument("command", choices=["start", "stop"])
    parser.add_argument("incident")
    parser.add_argument("--category")
    parser.add_argument("--component")
    parser.add_argument("--notes", default="")
    parser.add_argument("--backend", default=os.environ.get("OPSPILOT_BACKEND") or "k8s", choices=["k8s", "sim"],
                        help="where the incident ran (default: $OPSPILOT_BACKEND or k8s)")
    parser.add_argument("--out", default=str(OUT))
    args = parser.parse_args(argv)
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}

    if args.command == "start":
        load_answer_key(args.incident)  # fail early on a typo
        state[args.incident] = time.time()
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state), encoding="utf-8")
        print(f"timer started for {args.incident}; run `stop` when you know the root cause")
        return 0

    if args.incident not in state:
        print(f"no timer for {args.incident}; run `start` first", file=sys.stderr)
        return 2
    if not args.category or not args.component:
        parser.error("stop needs --category and --component")
    out = Path(args.out)
    new = not out.exists() or out.stat().st_size == 0
    if not new:
        with out.open(encoding="utf-8", newline="") as fh:
            header = next(csv.reader(fh), [])
        if header != FIELDS:
            print(f"{out} has the columns {','.join(header)}; expected {','.join(FIELDS)} (backend and model were "
                  "added). Move the old file aside and run stop again; the timer is kept.", file=sys.stderr)
            return 2
    started = state.pop(args.incident)
    seconds = round(time.time() - started, 1)
    g = grade({"causes": [{"category": args.category, "component": args.component}], "proposed_actions": []},
              load_answer_key(args.incident))
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        if new:
            writer.writeheader()
        writer.writerow({"incident": args.incident, "seconds": seconds, "backend": args.backend, "model": MODEL,
                         "category": args.category,
                         "component": args.component, "score": g.score, "notes": args.notes,
                         "started_at": datetime.fromtimestamp(started, tz=timezone.utc).isoformat()})
    STATE.write_text(json.dumps(state), encoding="utf-8")
    print(f"{args.incident}: {seconds} s, {g.score} -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
