"""Few-shot prompting: the worked examples reach the model as user/assistant turns, and can be switched off."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scorer import FEW_SHOT_EXAMPLES, build_extract_messages, extract_with_llm  # noqa: E402

GOOD = json.dumps({"intent": "buy", "timeline_months": 1, "budget": 500000, "currency": "USD",
                   "location": "Austin", "financing": "cash", "motivation": None, "red_flags": [],
                   "summary": "Cash buyer in Austin."})


class CapturingClient:
    def __init__(self):
        self.kwargs = None
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.kwargs = kw
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=GOOD))])


def test_examples_are_sent_before_the_lead():
    msgs = build_extract_messages("cash buyer, Austin, 500k, next month")
    assert msgs[0]["role"] == "system"
    assert len(msgs) == 1 + 2 * len(FEW_SHOT_EXAMPLES) + 1
    assert [m["role"] for m in msgs[1:-1]] == ["user", "assistant"] * len(FEW_SHOT_EXAMPLES)
    assert msgs[-1] == {"role": "user", "content": "cash buyer, Austin, 500k, next month"}


def test_example_answers_are_valid_json_with_every_key():
    keys = {"intent", "timeline_months", "budget", "currency", "location", "financing", "motivation",
            "red_flags", "summary", "customer_name", "property_type", "bedrooms", "sentiment"}
    for _, answer in FEW_SHOT_EXAMPLES:
        assert set(json.loads(json.dumps(answer))) == keys


def test_zero_shot_mode_sends_only_system_and_lead():
    msgs = build_extract_messages("hello", few_shot=False)
    assert [m["role"] for m in msgs] == ["system", "user"]


def test_contacts_never_reach_the_model_in_examples_or_lead():
    msgs = build_extract_messages("call me on 9876543210 or a@b.com, 2BHK, 50 lakhs")
    assert "9876543210" not in msgs[-1]["content"] and "a@b.com" not in msgs[-1]["content"]


def test_extract_with_llm_uses_few_shot_by_default(monkeypatch):
    monkeypatch.delenv("LLM_FEW_SHOT", raising=False)
    fake = CapturingClient()
    extract_with_llm("cash buyer Austin 500k", fake, "test-model")
    assert len(fake.kwargs["messages"]) == 2 + 2 * len(FEW_SHOT_EXAMPLES)


def test_env_switch_turns_few_shot_off(monkeypatch):
    monkeypatch.setenv("LLM_FEW_SHOT", "false")
    fake = CapturingClient()
    extract_with_llm("cash buyer Austin 500k", fake, "test-model")
    assert len(fake.kwargs["messages"]) == 2
