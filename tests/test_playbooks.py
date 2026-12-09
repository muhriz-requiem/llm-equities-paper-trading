"""Role skill playbooks (src/agents/playbooks.py) and their prompt wiring."""

from src.agents.analysts import ANALYSTS, _system_prompt
from src.agents.debate import _SYSTEM_PROMPT
from src.agents.playbooks import ROLE_PLAYBOOKS, playbook_for


def test_every_llm_role_has_a_playbook():
    # flow is deterministic, not an LLM role.
    assert set(ROLE_PLAYBOOKS) == set(ANALYSTS)
    assert "flow" not in ROLE_PLAYBOOKS


def test_each_playbook_is_a_short_nonempty_checklist():
    for name, lines in ROLE_PLAYBOOKS.items():
        assert 3 <= len(lines) <= 6, name
        assert all(isinstance(line, str) and line.strip() for line in lines), name
        assert all(len(line) < 160 for line in lines), name


def test_playbook_lookup_is_case_insensitive_and_fail_open():
    assert playbook_for("TECHNICAL") == ROLE_PLAYBOOKS["technical"]
    assert playbook_for("nope") == ()
    assert playbook_for(None) == ()


def test_system_prompt_injects_the_role_skill_block():
    prompt = _system_prompt("technical", "AAPL")
    assert "SKILL - how to do this analysis well:" in prompt
    assert "falling knife" in prompt
    # The evidence contract must still be present and last.
    assert "EVIDENCE-GATED CITATIONS (mandatory):" in prompt
    assert prompt.index("SKILL") < prompt.index("EVIDENCE-GATED")


def test_unknown_role_gets_no_skill_block():
    prompt = _system_prompt("macro", "AAPL")
    assert "SKILL" in prompt  # macro has one
    # An unknown name cannot be passed through the public analyst path, but
    # the builder must not crash if it ever is.
    from src.agents import analysts as mod

    original = mod._MANDATES.get("bogus")
    mod._MANDATES["bogus"] = "test"
    try:
        assert "SKILL" not in _system_prompt("bogus", "AAPL")
    finally:
        if original is None:
            mod._MANDATES.pop("bogus", None)
        else:  # pragma: no cover - defensive
            mod._MANDATES["bogus"] = original


def test_debate_prompt_carries_the_judgment_skill():
    assert "Steelman both sides" in _SYSTEM_PROMPT
    assert "prefer the side with fewer unfalsifiable claims".lower() in _SYSTEM_PROMPT.lower()
