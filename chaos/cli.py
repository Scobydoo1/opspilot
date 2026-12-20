"""Chaos CLI: inject and restore the 30 seeded incidents.

    python -m chaos.cli [--backend k8s|sim] [--dry-run] [--context CTX] run|restore|list|reset [INC-XX]
"""

from __future__ import annotations

import argparse
import os
import shlex
import sys

from chaos.executor import ChaosError, KubectlExecutor, SimExecutor
from chaos.scenarios import ScenarioError, list_scenarios, load_scenario
from simcluster.ops import OpError


def make_executor(backend: str, dry_run: bool = False, context: str | None = None):
    if backend == "sim":
        return SimExecutor()
    if backend == "k8s":
        return KubectlExecutor(context=context or os.environ.get("KUBE_CONTEXT") or None, dry_run=dry_run)
    raise ChaosError(f"unknown backend {backend}")


def _apply_all(ex, ops: list[dict], dry_run: bool) -> None:
    for op in ops:
        before = len(getattr(ex, "commands", []))
        if dry_run and isinstance(ex, SimExecutor):
            print(f"(dry-run) {op}")
            continue
        msg = ex.apply(op)
        if dry_run:
            for argv in ex.commands[before:]:
                print(shlex.join(argv))
        elif msg:
            print(msg)


def _reset_ops() -> list[dict]:
    seen, ops = set(), []
    for s in list_scenarios():
        for op in s.restore:
            key = repr(sorted(op.items()))
            if key not in seen:
                seen.add(key)
                ops.append(op)
    return ops


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chaos", description=__doc__.strip().splitlines()[0])
    parser.add_argument("--backend", default=os.environ.get("OPSPILOT_BACKEND", "sim"), choices=["k8s", "sim"])
    parser.add_argument("--dry-run", action="store_true", help="print kubectl commands instead of running them")
    parser.add_argument("--context", help="kube context (default: $KUBE_CONTEXT)")
    parser.add_argument("command", choices=["run", "restore", "list", "reset"])
    parser.add_argument("incident", nargs="?")
    args = parser.parse_args(argv)

    if args.command == "list":
        for s in list_scenarios():
            print(f"{s.id}  {s.title}  (alerts: {', '.join(s.expected_alerts)})")
        return 0

    try:
        ex = make_executor(args.backend, args.dry_run, args.context)
        if args.command == "reset":
            if isinstance(ex, SimExecutor) and not args.dry_run:
                print(ex.reset())
            else:
                _apply_all(ex, _reset_ops(), args.dry_run)
            return 0
        if not args.incident:
            parser.error(f"{args.command} needs an incident id, e.g. INC-02")
        scenario = load_scenario(args.incident)
    except ScenarioError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        if args.command == "run":
            print(f"injecting {scenario.id}: {scenario.title}")
            _apply_all(ex, scenario.inject, args.dry_run)
            print(f"expected alerts: {', '.join(scenario.expected_alerts)}")
        else:
            print(f"restoring {scenario.id}")
            _apply_all(ex, scenario.restore, args.dry_run)
    except (ChaosError, OpError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
