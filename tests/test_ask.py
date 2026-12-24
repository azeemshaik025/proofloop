import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from teruji import agents
from teruji.agents import COVERED, Agents, ModelError
from teruji.kit import SetupError

# `usd` is what the agent's own program says it cost. Teruji takes the cost from the key container
DATA = {"outcome": "success", "is_error": False, "usd": 9, "turns": 2, "session": "s1", "data": {"a": 1}}
EMPTY = {"text": None, "errors": None, "api_error": None, "stop": None}
HALF_A_DOLLAR = [{"millionths": 500_000}]


@pytest.fixture
def ask(tmp_path, monkeypatch):
    """Runs `ask` against a program that prints one result instead of an agent in a container.

    `said` is what the key container wrote down for this agent. `ask.log` holds all of it.
    """
    log = []
    monkeypatch.setattr(agents, "docker", lambda *args, **options: SimpleNamespace(stdout="\n".join(log)))
    fake = object.__new__(Agents)
    fake.name, fake.models, fake.secret = "x", {"fixer": "m"}, "of-this-run"
    fake.lock, fake.busy, fake.charged = threading.Lock(), set(), set()

    def call(result, said=HALF_A_DOLLAR, code="", **options):
        line = json.dumps({"event": "result", **EMPTY, **result}) if result else "exec: python: not found"
        code = code or f"open({str(tmp_path / 'job.json')!r}, 'w').write(input()); print({line!r})"

        def command(container, *args):
            log.extend(json.dumps({"caller": container, **line}) for line in said)
            return [sys.executable, "-c", code]

        fake.command = command
        folders = {"work": tmp_path, "evidence": tmp_path, "notes": tmp_path}
        return fake.ask("fixer", "", "", {}, **folders, max_turns=1, max_usd=3, **options)

    call.log, call.agents = log, fake
    return call


def test_a_good_answer_costs_what_the_key_container_counted(ask):
    answer = ask(DATA, said=[{"millionths": 300_000}, {"millionths": 200_000}])
    assert (answer.data, answer.problem, answer.usd, answer.session) == ({"a": 1}, "", 0.5, "s1")


def test_every_call_that_the_key_container_counted_is_summed_by_model(ask, monkeypatch):
    ask(DATA)
    ask.agents.models["reviewer"] = "r"
    more = (
        ("x-reviewer-1", {"millionths": 250_000}),
        ("x-fixer-2", {"refused": True}),
        ("x-other-3", {"millionths": 1}),
    )
    ask.log.extend(json.dumps({"caller": caller, **line}) for caller, line in more)
    assert ask.agents.counted() == {"m": 0.5, "r": 0.25, "unknown": 0.000001}

    def gone(*args, **options):
        raise SetupError("docker logs: no such container")

    monkeypatch.setattr(agents, "docker", gone)
    assert ask.agents.counted() == {}


def test_the_secret_for_the_key_container_goes_to_the_agent_and_not_into_its_notes(ask, tmp_path):
    ask(DATA)
    secret, _, name = json.loads((tmp_path / "job.json").read_text())["secret"].partition(":")
    assert secret == "of-this-run" and [name] == [json.loads(line)["caller"] for line in ask.log]
    assert "of-this-run" not in (tmp_path / "transcript.jsonl").read_text()


@pytest.mark.parametrize("outcome", ["error_max_turns", "error_max_budget_usd"])
def test_an_agent_that_reaches_its_limit_has_no_answer(ask, outcome):
    answer = ask({**DATA, "outcome": outcome, "is_error": True, "data": None, "errors": ["limit"]})
    assert answer.data is None and outcome in answer.problem
    assert answer.capped == (outcome == "error_max_budget_usd")


def test_a_resumed_call_gets_only_what_is_left(ask, tmp_path):
    answer = ask(DATA, said=[{"millionths": 1_500_000}], session="s1", spent=1)
    assert json.loads((tmp_path / "job.json").read_text())["max_usd"] == 2
    assert (answer.usd, answer.total_usd) == (1.5, 2.5)


def test_a_call_with_nothing_left_does_not_start(ask, tmp_path):
    answer = ask(DATA, session="s1", spent=3)
    assert (answer.data, answer.usd, answer.total_usd, answer.capped) == (None, 0, 3, True)
    assert answer.problem and not (tmp_path / "job.json").exists()


def test_an_agent_that_the_key_container_refused_ends_for_lack_of_money(ask):
    broken = {**DATA, "is_error": True, "data": None, "api_error": 400, "text": "API Error: 400"}
    answer = ask(broken, said=[*HALF_A_DOLLAR, {"refused": True}])
    assert (answer.data, answer.usd, answer.capped, answer.session) == (None, 0.5, True, "s1")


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


def test_who_has_a_wrong_key_learns_where_it_is(ask):
    with pytest.raises(ModelError, match=f"Invalid API key.*{agents.KEY_FILE}"):
        ask({**DATA, "is_error": True, "data": None, "api_error": 403, "text": "Invalid API key"})


def test_a_model_that_declines_ends_this_agent_and_not_the_run(ask):
    answer = ask({**DATA, "is_error": True, "data": None, "stop": "refusal", "text": "API Error: flagged"})
    assert (answer.data, answer.usd, answer.capped) == (None, 0.5, False)
    assert answer.problem == "the model declined: API Error: flagged"


def test_an_agent_that_does_not_start_is_a_broken_setup_and_what_it_cost_is_kept(ask):
    with pytest.raises(SetupError, match="did not start") as caught:
        ask(None)
    assert caught.value.answer.usd == 0.5


def test_an_agent_that_gives_no_answer_in_time_costs_what_was_counted(ask, monkeypatch):
    monkeypatch.setattr(agents, "SECONDS", 1)
    answer = ask(None, code="import time; time.sleep(1.5)")
    assert (answer.data, answer.problem, answer.usd, answer.capped) == (None, "no answer in 1 seconds", 0.5, False)


def test_the_time_of_a_try_does_not_count_against_the_agent(ask, monkeypatch):
    real, passed = time.monotonic, [0]
    monkeypatch.setattr(agents, "time", SimpleNamespace(monotonic=lambda: real() + passed[0]))

    def on_try():
        passed[0] += 2 * agents.SECONDS  # building the app again can take long
        return "It passes"

    code = f"import time; input(); print({json.dumps({'event': 'try'})!r}, flush=True); input(); time.sleep(1.5); "
    code += f"print({json.dumps({'event': 'result', **EMPTY, **DATA})!r})"
    assert ask(DATA, code=code, on_try=on_try).data == {"a": 1}


def test_a_call_that_is_counted_after_its_agent_is_over_is_charged_to_the_next_one(ask):
    first = ask(DATA, said=[{"millionths": 100_000}])
    ask.log.append(json.dumps({**json.loads(ask.log[0]), "millionths": 30_000}))
    second, third = ask(DATA, said=[{"millionths": 200_000}]), ask(DATA, said=[])
    assert (first.usd, second.usd, third.usd) == (0.1, 0.23, 0)


def test_an_agent_that_still_runs_is_charged_for_its_own_calls(ask):
    line = json.dumps({"event": "result", **EMPTY, **DATA})
    slow, code = [], f"import time; input(); time.sleep(1); print({line!r})"
    thread = threading.Thread(target=lambda: slow.append(ask(DATA, said=[{"millionths": 100_000}], code=code)))
    thread.start()
    while not ask.log:
        time.sleep(0.01)
    quick = ask(DATA, said=[{"millionths": 200_000}])
    thread.join()
    assert (quick.usd, slow[0].usd) == (0.2, 0.1)


def test_what_an_agent_cost_before_its_try_broke_is_charged_to_the_next_one(ask):
    def broken():
        raise RuntimeError("the app does not start")

    code = """input(); print('{"event": "try"}', flush=True); import time; time.sleep(0.5)"""
    with pytest.raises(RuntimeError):
        ask(DATA, said=[{"millionths": 100_000}], code=code, on_try=broken)
    assert ask(DATA, said=[{"millionths": 200_000}]).usd == 0.3


def test_an_agent_may_write_only_inside_its_copy_of_the_code(tmp_path):
    """`source` in app.yaml names the folders, and the model that writes a profile writes that line too."""
    work, outside = tmp_path / "copy", tmp_path / "outside"
    for folder in (work / "app/deeper", work / "app,src=", work / "app:ro", outside / "deeper"):
        folder.mkdir(parents=True)
    (work / "main.py").touch()
    (work / "link").symlink_to(outside)
    (work / "link-inside").symlink_to(work / "app")
    fake = object.__new__(Agents)
    fake.name, fake.user, fake.image = "x", 1000, "x"

    def mounts(*source):
        command = fake.command("c", work, list(source), tmp_path / "evidence", tmp_path / "home")
        return [part for part in command if "dst=/work/" in part]

    copy = work.resolve()
    assert mounts("app", "app/deeper/", "main.py", ".") == [
        f"type=bind,src={copy}/app,dst=/work/app",
        f"type=bind,src={copy}/app/deeper,dst=/work/app/deeper/",
        f"type=bind,src={copy}/main.py,dst=/work/main.py",
        f"type=bind,src={copy},dst=/work/.",
    ]
    refused = [
        "../outside", "app/../../outside", str(outside), "/",  # another folder of the computer
        "link", "link/deeper", "link-inside",  # a link can be pointed elsewhere after the look
        "app,src=/", "app:ro",  # Docker reads a comma as the start of its next word
        "missing",
    ]  # fmt: skip
    for entry in refused:
        with pytest.raises(SetupError, match="`source` in app.yaml"):
            mounts("app", entry)


def test_files_that_may_hold_secrets_are_covered_and_the_agent_is_told(tmp_path, ask):
    names = [".env", ".env.example", "app/.env.local", "app/.envs/.production/.env", 'a",b/.env.test', "app/main.py"]
    for name in names:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("KEY=made-up")
    (tmp_path / "app/.env.link").symlink_to("main.py")
    fake = object.__new__(Agents)
    fake.name, fake.user, fake.image = "x", 1000, "x"
    command = fake.command("c", tmp_path, ["app"], tmp_path / "evidence", tmp_path / "home")
    nothing = "type=bind,src=/dev/null"
    assert [part for part in command if "dst=/work/" in part][1:] == [
        f'{nothing},"dst=/work/.env",readonly',
        f'{nothing},"dst=/work/a"",b/.env.test",readonly',
        f'{nothing},"dst=/work/app/.env.local",readonly',
        'type=tmpfs,"dst=/work/app/.envs",readonly',
    ]
    ask(DATA)
    assert json.loads((tmp_path / "job.json").read_text())["system"].endswith(COVERED)


@pytest.fixture
def start(tmp_path, monkeypatch):
    """What `Agents` asks of Docker when it starts, with a made-up key and no Docker."""
    words = []
    (tmp_path / "key").write_text("sk-ant-made-up")
    monkeypatch.setattr(agents, "KEY_FILE", tmp_path / "key")
    monkeypatch.setattr(agents, "docker", lambda *args, **options: words.extend(args) or SimpleNamespace(stdout=""))

    def start(models=None, max_usd=1):
        del words[:]
        Agents("x", models, max_usd=max_usd)
        return words

    return start


def test_the_key_container_is_told_what_the_run_may_still_spend(start):
    assert "TERUJI_LIMIT=300000" in start(max_usd=0.1 + 0.2)
    # A run from before the key container counted can have spent a part of a millionth of a dollar
    assert "TERUJI_LIMIT=1888163" in start(max_usd=2 - 0.1118378)


def test_a_model_without_a_price_starts_nothing(start):
    with pytest.raises(SetupError, match="does not know what claude-opus-9 costs, so it cannot hold a cost limit"):
        start({"fixer": "claude-opus-9"})
    assert start({"fixer": "claude-haiku-4-5-20251001"})
