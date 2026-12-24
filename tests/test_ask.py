import json
import sys

import pytest

from teruji import agents
from teruji.agents import Agents, ModelError
from teruji.kit import SetupError

DATA = {"outcome": "success", "is_error": False, "usd": 0.5, "turns": 2, "session": "s1", "data": {"a": 1}}
EMPTY = {"text": None, "errors": None, "api_error": None}


@pytest.fixture
def ask(tmp_path, monkeypatch):
    """Runs `ask` against a program that prints one result instead of an agent in a container."""
    monkeypatch.setattr(agents, "docker", lambda *args, **options: None)

    def call(result, **options):
        fake = object.__new__(Agents)
        fake.name, fake.models, fake.secret = "x", {"fixer": "m"}, "of-this-run"
        line = json.dumps({"event": "result", **EMPTY, **result}) if result else "exec: python: not found"
        code = f"open({str(tmp_path / 'job.json')!r}, 'w').write(input()); print({line!r})"
        fake.command = lambda *args: [sys.executable, "-c", code]
        folders = {"work": tmp_path, "evidence": tmp_path, "notes": tmp_path}
        return fake.ask("fixer", "", "", {}, **folders, max_turns=1, max_usd=3, **options)

    return call


def test_a_good_answer(ask):
    answer = ask(DATA)
    assert (answer.data, answer.problem, answer.usd, answer.session) == ({"a": 1}, "", 0.5, "s1")


def test_the_secret_for_the_key_container_goes_to_the_agent_and_not_into_its_notes(ask, tmp_path):
    ask(DATA)
    assert json.loads((tmp_path / "job.json").read_text())["secret"] == "of-this-run"
    assert "of-this-run" not in (tmp_path / "transcript.jsonl").read_text()


@pytest.mark.parametrize("outcome", ["error_max_turns", "error_max_budget_usd"])
def test_an_agent_that_reaches_its_limit_has_no_answer(ask, outcome):
    answer = ask({**DATA, "outcome": outcome, "is_error": True, "data": None, "errors": ["limit"]})
    assert answer.data is None and outcome in answer.problem
    assert answer.capped == (outcome == "error_max_budget_usd")


def test_a_resumed_call_gets_only_what_is_left(ask, tmp_path):
    answer = ask({**DATA, "usd": 2.5}, session="s1", spent=1)
    assert json.loads((tmp_path / "job.json").read_text())["max_usd"] == 2
    assert (answer.usd, answer.total_usd) == (1.5, 2.5)


def test_a_call_with_nothing_left_does_not_start(ask, tmp_path):
    answer = ask(DATA, session="s1", spent=3)
    assert (answer.data, answer.usd, answer.total_usd, answer.capped) == (None, 0, 3, True)
    assert answer.problem and not (tmp_path / "job.json").exists()


@pytest.mark.parametrize(
    "broken",
    [
        {"api_error": 529, "text": "Overloaded"},
        {"text": "API Error: Can't reach the API server (EAI_AGAIN)"},  # no status, because nothing answered
    ],
)
def test_a_model_that_cannot_be_reached_is_not_the_agents_failure(ask, broken):
    with pytest.raises(ModelError, match="Overloaded|EAI_AGAIN") as caught:
        ask({**DATA, "is_error": True, "data": None, **broken})
    assert caught.value.answer.usd == 0.5


def test_an_agent_that_does_not_start_is_a_broken_setup(ask):
    with pytest.raises(SetupError, match="did not start"):
        ask(None)
