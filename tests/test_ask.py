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

    def call(result):
        fake = object.__new__(Agents)
        fake.name, fake.models = "x", {"fixer": "m"}
        line = json.dumps({"event": "result", **EMPTY, **result}) if result else "exec: python: not found"
        code = f"input(); print({line!r})"
        fake.command = lambda *args: [sys.executable, "-c", code]
        return fake.ask("fixer", "", "", {}, work=tmp_path, evidence=tmp_path, notes=tmp_path, max_turns=1, max_usd=3)

    return call


def test_a_good_answer(ask):
    answer = ask(DATA)
    assert (answer.data, answer.problem, answer.usd, answer.session) == ({"a": 1}, "", 0.5, "s1")


@pytest.mark.parametrize("outcome", ["error_max_turns", "error_max_budget_usd"])
def test_an_agent_that_reaches_its_limit_has_no_answer(ask, outcome):
    answer = ask({**DATA, "outcome": outcome, "is_error": True, "data": None, "errors": ["limit"]})
    assert answer.data is None and outcome in answer.problem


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
