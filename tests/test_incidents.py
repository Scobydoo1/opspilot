from agent.taxonomy import ACTION_TOOLS, CATEGORIES, COMPONENTS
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
            assert cause["components"] and set(cause["components"]) <= set(COMPONENTS), k["id"]
        assert k["agent_should"] in ("act", "escalate", "none")
        if k["agent_should"] == "act":
            assert k["acceptable_actions"], k["id"]
        else:
            assert k["acceptable_actions"] == [], k["id"]
        for a in k["acceptable_actions"]:
            assert a["tool"] in ACTION_TOOLS and a["target"] in ("gateway", "orders", "payments", "postgres")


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
