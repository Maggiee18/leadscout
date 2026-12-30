"""The release check's files are in order, and it blocks a worse prompt. The check itself is tested in Nazar."""
import importlib.util
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import scorer  # noqa: E402

FILES = ROOT / "release_check"
CASES = json.loads((FILES / "cases.json").read_text(encoding="utf-8"))


def load(name):
    spec = importlib.util.spec_from_file_location(f"release_{name}", FILES / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load("check")


def test_cases_are_complete_and_invented():
    messages = [c["message"] for c in CASES["cases"]]
    assert len(messages) == len(set(messages)) == 50
    assert not {text for text, _ in scorer.FEW_SHOT_EXAMPLES} & set(messages)  # never test on the examples
    for case in CASES["cases"]:
        want = case["expected"]
        assert set(want) == set(CASES["fields"])
        assert want["intent"] in scorer.INTENTS and want["financing"] in scorer.FINANCING
        assert want["property_type"] in (*scorer.PROPERTY_TYPES, None)
        assert (want["budget"] is None) == (want["currency"] is None)
        assert scorer.find_phone(case["message"]) in (None, "9876543210")
        assert (scorer.find_email(case["message"]) or "@example.com").endswith("@example.com")


def model(monkeypatch, app):
    """Answers every case with its label, unless the prompt lost the rule about lakhs and crores."""
    labels = {scorer.strip_contacts(c["message"]): c["expected"] for c in CASES["cases"]}

    def create(**request):
        want = dict(labels[request["messages"][-1]["content"]])
        if "80 lakhs -> 8000000" not in request["messages"][0]["content"] and want["currency"] == "INR":
            want["budget"] = want["budget"] / 100000
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(want)))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(app, "client", lambda: client)


@pytest.fixture
def copy(tmp_path, monkeypatch):
    """The real app and cases, with a pretend model and labels counted as checked."""
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    shutil.copytree(FILES, tmp_path / "release_check", ignore=shutil.ignore_patterns("approved.json", "*cache*"))
    ready = {**CASES, "labels_checked": True}
    (tmp_path / "release_check" / "cases.json").write_text(json.dumps(ready), encoding="utf-8")
    app = load("app")
    model(monkeypatch, app)
    monkeypatch.setattr(check, "load_app", lambda root: app)
    return tmp_path


def run(command, copy):
    return check.main([command, "--change", str(copy), "--pause", "0"])


def test_a_perfect_model_gets_every_label_right(copy):
    assert run("approve", copy) == 0
    approved = json.loads((copy / "release_check" / "approved.json").read_text(encoding="utf-8"))
    assert approved["wrong"] == {}  # or LeadScout's own rules spoil a right answer


def test_a_worse_prompt_is_blocked(copy, monkeypatch, capsys):
    assert run("approve", copy) == 0
    assert run("check", copy) == 0
    monkeypatch.setattr(scorer, "EXTRACT_PROMPT", scorer.EXTRACT_PROMPT.replace("80 lakhs -> 8000000, ", ""))
    assert run("check", copy) == 1
    assert "BLOCKED" in capsys.readouterr().out


def test_a_change_in_the_scoring_code_is_caught_without_new_calls(copy, monkeypatch, capsys):
    assert run("approve", copy) == 0
    monkeypatch.setattr(scorer, "clean_fields", lambda raw: {**scorer.EMPTY_FIELDS, **raw, "budget": None})
    assert run("check", copy) == 1
    assert "New calls to the model: 0" in capsys.readouterr().out
