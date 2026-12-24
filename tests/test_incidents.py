from agent.taxonomy import ACTION_TOOLS, CATEGORIES
from mcp_server.system import SAMPLE_PATH, load
from chaos.scenarios import list_scenarios
from evals.answer_key import list_answer_keys, load_answer_key


def test_thirty_answer_keys_match_scenarios():
    keys = list_answer_keys()
    assert [k["id"] for k in keys] == [s.id for s in list_scenarios()]


def test_answer_key_schema():
    for k in list_answer_keys():
        assert set(k) >= {"id", "family", "title", "description", "injection", "expected_causes",
                          "keywords", "agent_should", "acceptable_actions"}, k["id"]
        assert k["family"] in {f"INC-{i:02d}" for i in range(1, 13)}
        assert k["expected_causes"], k["id"]
        for cause in k["expected_causes"]:
            assert cause["category"] in CATEGORIES, k["id"]
            assert cause["components"] and set(cause["components"]) <= set(load(SAMPLE_PATH).components), k["id"]
        assert k["agent_should"] in ("act", "escalate", "none")
        if k["agent_should"] == "act":
            assert k["acceptable_actions"], k["id"]
        else:
            assert k["acceptable_actions"] == [], k["id"]
        for entry in k["acceptable_actions"]:
            members = entry["all_of"] if "all_of" in entry else [entry]
            assert set(entry) == {"all_of"} or "all_of" not in entry, k["id"]
            assert members, k["id"]
            for a in members:
                assert set(a) <= {"tool", "target", "args"}, k["id"]
                assert a["tool"] in ACTION_TOOLS and a["target"] in ("gateway", "orders", "payments", "postgres")
                allowed_args = {"scale": {"replicas"}, "rollback": {"revision"}, "restart": set()}[a["tool"]]
                assert set(a.get("args") or {}) <= allowed_args, k["id"]
                for constraint in (a.get("args") or {}).values():
                    assert isinstance(constraint, int) or (isinstance(constraint, dict) and constraint
                                                           and set(constraint) <= {"min", "max"}), k["id"]


def test_every_category_is_covered():
    seen = {c["category"] for k in list_answer_keys() for c in k["expected_causes"]}
    assert seen == set(CATEGORIES)


def test_roadmap_rules():
    assert load_answer_key("INC-08")["agent_should"] == "escalate"  # never recreate a secret
    assert load_answer_key("INC-11")["agent_should"] == "none"  # do not "fix" a false alarm
    assert len(load_answer_key("INC-12")["expected_causes"]) == 2


def test_docs_incidents_md_is_up_to_date():
    from pathlib import Path

    from evals.answer_key import markdown_table

    doc = Path(__file__).resolve().parent.parent / "docs" / "incidents.md"
    assert doc.read_text(encoding="utf-8") == markdown_table(), "regenerate: python -m evals.answer_key --write"


# ------------------------------------------------------------------ the keys agree with the simulated cluster
import itertools  # noqa: E402

import pytest  # noqa: E402

from agent.guardrails import validate_action  # noqa: E402
from chaos.scenarios import load_scenario  # noqa: E402
from evals.grader import grade  # noqa: E402
from simcluster import observe  # noqa: E402
from simcluster.ops import OpError, apply_op  # noqa: E402
from simcluster.state import baseline  # noqa: E402

ACT_KEYS = [k["id"] for k in list_answer_keys() if k["agent_should"] == "act"]
TARGETS = ("gateway", "orders", "payments", "postgres")


def _concrete(entry: dict) -> list[list[dict]]:
    """Every concrete action list that satisfies one acceptable_actions entry, at the edges of its ranges."""
    def one(a):
        args = a.get("args") or {}
        if a["tool"] == "restart":
            return [{"tool": "restart", "args": {"deployment": a["target"]}}]
        name = "replicas" if a["tool"] == "scale" else "revision"
        c = args.get(name)
        if isinstance(c, int):
            values = [c]
        elif isinstance(c, dict):
            values = sorted({c.get("min", 1), c.get("max", 5)})
        else:
            values = [1, 2, 3, 4, 5] if a["tool"] == "scale" else [0, 1]
        return [{"tool": a["tool"], "args": {"deployment": a["target"], name: v}} for v in values]

    members = entry["all_of"] if "all_of" in entry else [entry]
    return [list(combo) for combo in itertools.product(*(one(a) for a in members))]


def _heals(store, incident: str, actions: list[dict]) -> bool:
    """Inject the incident into a fresh simulated cluster (in memory), apply the actions the way the sim backend
    does, and say whether the system is healthy with no alert firing."""
    state = baseline(store.good_tag)
    for op in load_scenario(incident).inject:
        apply_op(state, op)
    for a in actions:
        args = a["args"]
        op = {"restart": {"op": "rollout_restart", "target": args["deployment"]},
              "rollback": {"op": "rollback", "target": args["deployment"], "revision": args.get("revision")},
              "scale": {"op": "scale", "target": args["deployment"], "replicas": args.get("replicas")}}[a["tool"]]
        try:
            apply_op(state, op)
        except OpError:
            return False
    return observe.is_healthy(state) and not observe.firing_alerts(state)


def _diag(key, actions):
    return {"causes": [{"category": c["category"], "component": c["components"][0]} for c in key["expected_causes"]],
            "proposed_actions": actions, "escalate": False}


@pytest.mark.parametrize("incident", ACT_KEYS)
def test_every_acceptable_fix_heals_the_simulated_cluster(sim_store, incident):
    key = load_answer_key(incident)
    for entry in key["acceptable_actions"]:
        for actions in _concrete(entry):
            assert _heals(sim_store, incident, actions), (incident, actions)
            assert grade(_diag(key, actions), key).action_ok, (incident, actions)


@pytest.mark.parametrize("incident", [k for k in ACT_KEYS if len(load_answer_key(k)["expected_causes"]) == 1])
def test_every_allowed_single_action_that_heals_the_sim_is_accepted(sim_store, incident):
    """The other direction: no fix that works on the sim is graded as not ok."""
    key = load_answer_key(incident)
    candidates = [{"tool": "restart", "args": {"deployment": t}} for t in TARGETS]
    candidates += [{"tool": "rollback", "args": {"deployment": t, "revision": r}} for t in TARGETS for r in (0, 1)]
    candidates += [{"tool": "scale", "args": {"deployment": t, "replicas": n}} for t in TARGETS for n in range(1, 6)]
    for action in candidates:
        if validate_action(action) is not None:
            continue
        healed = _heals(sim_store, incident, [action])
        assert grade(_diag(key, [action]), key).action_ok is healed, (incident, action, healed)
