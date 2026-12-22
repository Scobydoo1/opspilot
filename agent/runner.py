"""One alert, end to end: diagnose -> show -> approve -> act -> log."""

from __future__ import annotations

import os
import secrets
import time

from agent.approval import ApprovalGate, describe
from agent.guardrails import CallBudget, printable, redact
from agent.llm import DEFAULT_MODEL, AnthropicLLM
from agent.loop import diagnose
from agent.session_log import SessionLog
from agent.tool_client import MCPTools
from mcp_server.tokens import approval_key


def ensure_approval_key() -> str:
    """Agent and MCP server must share the HMAC key. If none is configured,
    make a random one for this process (inherited by the stdio server)."""
    key = approval_key()
    if len(key) < 16:
        key = secrets.token_hex(32)
        os.environ["OPSPILOT_APPROVAL_KEY"] = key
    return key


def format_diagnosis(d: dict) -> str:
    """The diagnosis as the approver sees it: redacted, and every model-written
    string stripped of terminal control characters (`printable`)."""
    p = printable
    lines = ["", "=" * 70, f"DIAGNOSIS  (confidence {d.get('confidence', 0):.2f}, stopped: {p(d.get('stopped'))})",
             f"  {p(d.get('summary', ''))}"]
    for c in d.get("causes", []):
        lines.append(f"  cause: {p(c['category'])} @ {p(c['component'])} - {p(c['explanation'])}")
    for e in d.get("evidence", [])[:8]:
        lines.append(f"  evidence: {p(e)}")
    for a in d.get("proposed_actions", []):
        lines.append(f"  proposed: {describe(a)} - {p(a.get('reason', ''))}")
    if d.get("escalate"):
        lines.append(f"  ESCALATE: {p(d.get('escalation_reason', ''))}")
    lines.append("=" * 70)
    return redact("\n".join(lines))


def label_for(alert: dict) -> str:
    """The alert names, for the terminal and the log file name. They come from the alert,
    so control characters are replaced (a forged name could otherwise draw a fake prompt)
    and the result is capped."""
    alerts = alert.get("alerts") if isinstance(alert.get("alerts"), list) else []
    names = sorted({str((a.get("labels") or {}).get("alertname", "alert")) for a in alerts if isinstance(a, dict)})
    return printable("-".join(names) or "alert").replace("\n", "?")[:120]


def _history_rows(history: str) -> tuple[int | None, dict[int, dict]]:
    """Parse rollout_history's table (mcp_server.text.history_table): the current
    revision and, per revision, its image and changes. Columns are cut at the header
    positions, since values (ages, changes) contain spaces."""
    lines = history.splitlines()
    head = next((i for i, line in enumerate(lines) if line.startswith("REVISION")), None)
    if not lines or head is None or "current revision" not in lines[0]:
        return None, {}
    try:
        current = int(lines[0].split("current revision", 1)[1].split()[0])
    except (IndexError, ValueError):
        return None, {}
    names = ["REVISION", "CREATED", "IMAGE", "READY", "CHANGES"]
    starts = [lines[head].find(n) for n in names]
    if -1 in starts:
        return current, {}
    rows = {}
    for line in lines[head + 1:]:
        cells = [line[a:b].strip() for a, b in zip(starts, starts[1:] + [len(line)])]
        if cells[0].isdigit():
            rows[int(cells[0])] = {"image": cells[2], "changes": cells[4]}
    return current, rows


def resolve_rollbacks(actions: list[dict], tools) -> list[dict]:
    """Before a human is asked: for each proposed rollback, read the rollout history
    (the runner does this, not the model), turn revision 0 ("the previous one") into a
    concrete revision number, and describe what that revision runs. The token then
    binds the revision the human saw, not whatever "previous" means when it runs."""
    out = []
    for action in actions or []:
        args = action.get("args") if isinstance(action, dict) else None
        if not (isinstance(action, dict) and action.get("tool") == "rollback" and isinstance(args, dict)
                and isinstance(args.get("deployment"), str) and type(args.get("revision")) is int):
            out.append(action)
            continue
        history = str(tools.call("rollout_history", {"deployment": args["deployment"]}))
        current, rows = _history_rows(history)
        revision = args["revision"]
        if current is None:
            target = f"could not read the rollout history ({history.splitlines()[0][:120] if history else 'empty'})"
        else:
            if revision == 0:
                earlier = [r for r in rows if r < current]
                revision = max(earlier) if earlier else 0
            row = rows.get(revision)
            if row is None:
                target = (f"revision {revision} is not in the rollout history (current revision {current}); "
                          "kubectl will refuse it")
            else:
                target = (f"revision {revision}: image {row['image']}; changes vs its previous revision: "
                          f"{row['changes']} (current revision {current})")
        out.append({**action, "args": {**args, "revision": revision}, "target": target})
    return out


def usage_text(totals: dict) -> str:
    """Token use for the summary line. The API's input_tokens counts only uncached input, so cache reads
    and writes are added back; otherwise a cached run reads like '8 input tokens'."""
    cached = totals.get("cache_read_input_tokens", 0) or 0
    total_in = (totals.get("input_tokens", 0) or 0) + cached + (totals.get("cache_creation_input_tokens", 0) or 0)
    from_cache = f" ({cached} read from cache)" if cached else ""
    return f"{total_in} input tokens{from_cache}, {totals.get('output_tokens', 0)} output tokens"


def handle_alert(alert: dict, mode: str = "interactive", backend_name: str | None = None, model: str | None = None,
                 llm=None, tools: MCPTools | None = None, input_fn=None, print_fn=print, log_dir: str = "logs",
                 label: str | None = None, budget: CallBudget | None = None) -> dict:
    key = ensure_approval_key()
    backend_name = backend_name or os.environ.get("OPSPILOT_BACKEND", "sim")
    if llm is None:
        llm = AnthropicLLM(model=model or os.environ.get("LLM_MODEL", DEFAULT_MODEL))
    model_name = getattr(llm, "model", model or "unknown")
    log = SessionLog(label or label_for(alert), model=model_name, backend=backend_name, directory=log_dir)

    own_tools = tools is None
    if own_tools:
        tools = MCPTools.stdio({"OPSPILOT_BACKEND": backend_name})
        tools.start()
    try:
        print_fn(f"[opspilot] diagnosing {label_for(alert)} on backend={backend_name} model={model_name} ...")
        diagnosis = diagnose(alert, tools, llm, budget=budget or CallBudget(), log=log)
        print_fn(format_diagnosis(diagnosis))

        gate = ApprovalGate(mode, key, input_fn=input_fn, print_fn=print_fn)
        proposed = diagnosis.get("proposed_actions", [])
        if mode == "interactive":  # only a human reads the rollback target; the eval never asks
            proposed = resolve_rollbacks(proposed, tools)
        approved = gate.review(proposed)
        log.set_approvals(gate.decisions)

        actions = []
        for a in approved:
            t0 = time.monotonic()
            result = tools.call(a.tool, {**a.args, "approval_token": a.token})
            log.action(a.tool, a.args, result)
            log.event("action", tool=a.tool, seconds=round(time.monotonic() - t0, 3))
            print_fn(f"[opspilot] {describe({'tool': a.tool, 'args': a.args})}: {result}")
            actions.append({"tool": a.tool, "args": a.args, "result": result})
    finally:
        if own_tools:
            tools.close()
        path = log.save()

    totals = log.totals()
    cost = f"${totals['cost_usd']:.4f}" if totals["cost_usd"] is not None else "n/a"
    print_fn(f"[opspilot] {totals['tool_calls']} tool calls, {totals['llm_calls']} LLM calls, "
             f"{usage_text(totals)}, cost {cost}, {totals['seconds']:.1f}s; "
             f"log: {path}")
    return {"diagnosis": diagnosis, "approvals": gate.decisions, "actions": actions, "log_path": str(path),
            "totals": totals}
