"""OpsPilot agent CLI.

    python -m agent.cli --backend sim --alert-file tests/fixtures/alert_inc02.json
    python -m agent.cli --backend sim --from-sim                 # alert built from the simulated cluster
    python -m agent.cli --backend sim --from-sim --scripted tests/fixtures/scripted_inc02.json   # offline demo
    python -m agent.cli serve --port 8080                         # Alertmanager webhook receiver (127.0.0.1)
    python -m agent.cli serve --host 172.18.0.1                   # reachable from kind; needs OPSPILOT_WEBHOOK_TOKEN
    python -m agent.cli check                                     # do the Claude credentials work? (one free call)

Before it waits for an alert or starts serving, a non-scripted run checks the
credentials with one free API call and stops with exit code 2 if they fail.

Exit codes: 0 diagnosed (and any approved action worked), 1 no alert or no
diagnosis, 2 setup problem (credentials, webhook address), 3 an approved
action was refused or failed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from agent.console import tolerant_output
from agent.dotenv import load_dotenv


def _llm(args):
    from agent.llm import AnthropicLLM, ScriptedLLM

    if args.scripted:
        return ScriptedLLM.from_file(args.scripted)
    return AnthropicLLM(model=args.model, effort=args.effort)


def _tools(args):
    from agent.tool_client import MCPTools

    if args.transport == "inprocess":
        from mcp_server.backends import get_backend

        return MCPTools.inprocess(get_backend(args.backend))
    return MCPTools.stdio({"OPSPILOT_BACKEND": args.backend})


def main(argv: list[str] | None = None) -> int:
    tolerant_output()
    load_dotenv()
    parser = argparse.ArgumentParser(prog="agent", description="OpsPilot incident agent")
    parser.add_argument("command", nargs="?", default="diagnose", choices=["diagnose", "serve", "check"])
    parser.add_argument("--backend", default=os.environ.get("OPSPILOT_BACKEND", "sim"), choices=["k8s", "sim"])
    parser.add_argument("--alert-file", help="Alertmanager webhook JSON to diagnose")
    parser.add_argument("--from-sim", action="store_true", help="build the alert from the simulated cluster")
    parser.add_argument("--from-alertmanager", action="store_true",
                        help="wait for a firing alert in Alertmanager (ALERTMANAGER_URL) and diagnose it")
    parser.add_argument("--alert-timeout", type=float, default=480)
    parser.add_argument("--mode", default="interactive", choices=["interactive", "no-action"])
    parser.add_argument("--model", default=os.environ.get("LLM_MODEL"))
    parser.add_argument("--effort", default=os.environ.get("LLM_EFFORT", "medium"))
    parser.add_argument("--scripted", help="replay a scripted LLM (offline demo; not a real model)")
    parser.add_argument("--transport", default="stdio", choices=["stdio", "inprocess"])
    parser.add_argument("--port", type=int, default=int(os.environ.get("AGENT_WEBHOOK_PORT", 8080)))
    parser.add_argument("--host", default=os.environ.get("AGENT_WEBHOOK_HOST", "127.0.0.1"),
                        help="address the webhook listens on (default 127.0.0.1; any other needs "
                             "OPSPILOT_WEBHOOK_TOKEN)")
    parser.add_argument("--log-dir", default="logs")
    args = parser.parse_args(argv)

    from agent.llm import CredentialsError, api_error_line, is_api_error
    from agent.runner import ensure_approval_key, handle_alert

    from mcp_server.system import config_problem, sample_only

    if problem := sample_only("the simulator") if args.backend == "sim" else config_problem():
        print(f"[opspilot] {problem}")
        return 2

    ensure_approval_key()

    if args.command == "serve":
        from agent import webhook

        token = os.environ.get(webhook.TOKEN_ENV, "").strip() or None
        problem = webhook.bind_problem(args.host, token)
        if problem:
            print(f"[opspilot] {problem}")
            return 2

    # before waiting for an alert or serving: one free call proves the credentials work
    llm = _llm(args)
    try:
        if hasattr(llm, "preflight"):
            llm.preflight()
    except CredentialsError as exc:
        print(f"[opspilot] {exc}")
        return 2
    if args.command == "check":
        print(f"[opspilot] Claude credentials work for {llm.model}" if hasattr(llm, "preflight")
              else "[opspilot] scripted LLM: no credentials needed")
        return 0

    if args.command == "serve":
        with _tools(args) as tools:
            # a fresh LLM per alert: a scripted one replays from its first turn every time
            webhook.serve(args.port, lambda payload: handle_alert(payload, mode=args.mode, backend_name=args.backend,
                                                                  llm=_llm(args), tools=tools, log_dir=args.log_dir),
                          host=args.host, token=token)
        return 0

    if args.from_sim:
        if args.backend != "sim":
            parser.error("--from-sim needs --backend sim")
        from simcluster import observe
        from simcluster.state import SimStore

        alert = observe.webhook_payload(SimStore().load())
        if alert["status"] != "firing":
            print("no alerts are firing in the simulated cluster; inject one with: "
                  "python -m chaos.cli --backend sim run INC-02")
            return 1
    elif args.from_alertmanager:
        from agent.alertsource import wait_for_alerts

        alert = wait_for_alerts(timeout_s=args.alert_timeout, print_fn=print)
        if alert is None:
            print(f"no alert fired within {args.alert_timeout:.0f} s")
            return 1
    elif args.alert_file:
        alert = json.loads(Path(args.alert_file).read_text(encoding="utf-8"))
    else:
        parser.error("give --alert-file, --from-sim or --from-alertmanager (or use `serve`)")

    try:
        with _tools(args) as tools:
            result = handle_alert(alert, mode=args.mode, backend_name=args.backend, llm=llm, tools=tools,
                                  log_dir=args.log_dir)
    except Exception as exc:
        if not is_api_error(exc):
            raise
        print(f"[opspilot] {api_error_line(llm.model, exc, 'Claude API call failed')}")
        return 2
    failed = [a for a in result["actions"] if str(a.get("result", "")).startswith(("REFUSED", "error"))]
    if failed:  # approved, but it did not run or did not work: the incident is not handled
        print(f"[opspilot] {len(failed)} approved action did not succeed "
              f"({', '.join(a['tool'] for a in failed)}); check the cluster")
        return 3
    return 0 if result["diagnosis"].get("stopped") in ("submitted", "budget") else 1


if __name__ == "__main__":
    sys.exit(main())
