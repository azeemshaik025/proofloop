import pytest
import yaml

from teruji import profile
from teruji.agents import Answer
from teruji.pack import Pack, PackError

SCENARIO = {"desc": "x", "steps": {"proof": {"req": {"/a": {"get": {"body": None}}}, "test": "true"}}}
RULE = {
    "source": "docs.md",
    "quote": "Be\n  right.",
    "scenarios": {"one": SCENARIO},
    "hidden": {"two": SCENARIO, "three": SCENARIO},
}
APP = {"port": 1, "health": "/", "openapi": "docs/api.yaml", "migrate": "x", "env": {}, "source": ["app"]}


@pytest.fixture
def source(tmp_path):
    (tmp_path / "src/docs").mkdir(parents=True)
    (tmp_path / "src/docs/api.yaml").write_text("{}")
    return tmp_path / "src"


def write_draft(folder, app=APP, **rules):
    (folder / "rules").mkdir(parents=True, exist_ok=True)
    (folder / "app.yaml").write_text(yaml.safe_dump(app))
    for name, rule in rules.items():
        (folder / f"rules/{name}.yml").write_text(yaml.safe_dump(rule))


def test_a_draft_becomes_a_valid_pack(source, tmp_path):
    write_draft(tmp_path / "draft", right=RULE)
    profile.expand(tmp_path / "draft", source, tmp_path / "out")
    pack = Pack(tmp_path / "out")
    assert pack.problems() == []
    assert pack.rules == {"right": {"source": "docs.md", "quote": "Be right."}}
    assert [s.id for s in pack.hidden] == ["right--three", "right--two"]


@pytest.mark.parametrize(
    ("app", "rule", "message"),
    [
        ({**APP, "openapi": "../../etc/hosts"}, RULE, "not a file in the repository"),
        (APP, {**RULE, "quotes": "x"}, "unknown key quotes"),
        (APP, {**RULE, "hidden": {"two": "x"}}, "must have `desc` and `steps`"),
    ],
)
def test_a_bad_draft_is_explained(source, tmp_path, app, rule, message):
    write_draft(tmp_path / "draft", app, right=rule)
    with pytest.raises(PackError, match=message):
        profile.expand(tmp_path / "draft", source, tmp_path / "out")


class Profiler:
    def __init__(self, *drafts):
        self.drafts, self.prompts = list(drafts), []

    def ask(self, role, prompt, system, schema, *, work, spent, **options):
        self.prompts.append(prompt)
        rule = self.drafts.pop(0)
        if rule is None:
            return Answer(None, "error_max_turns", 1, spent + 1, 9, "s", "fake")
        write_draft(work / "pack", right=rule)
        return Answer({"summary": "Done."}, "", 1, spent + 1, 9, "s", "fake")


def drafted(source, tmp_path, monkeypatch, agent, checks):
    checks = iter(checks)
    monkeypatch.setattr(profile, "examine", lambda *args: next(checks))
    return profile.draft(agent, source, tmp_path / "out", tmp_path / "work", None, 5, lambda line: None)


def test_problems_go_back_until_they_are_gone_and_a_failure_is_questioned_once(source, tmp_path, monkeypatch):
    agent = Profiler({**RULE, "extra": 1}, RULE, RULE, RULE)
    checks = [("Fix the quote.", {"right--one": "404"}), ("", {"right--one": "404", "right--two": "500"}),
              ("", {"right--one": "404"})]  # fmt: skip
    ready, answers = drafted(source, tmp_path, monkeypatch, agent, checks)
    assert ready and len(answers) == 4 and answers[-1].total_usd == 4
    assert "unknown key extra" in agent.prompts[1]
    assert "Fix the quote." in agent.prompts[2] and "right--one" in agent.prompts[2]
    assert "right--two" in agent.prompts[3] and "right--one" not in agent.prompts[3]


def test_failures_that_did_not_fit_are_shown_next_time(source, tmp_path, monkeypatch):
    agent, broken = Profiler(RULE, RULE, RULE), {f"right--{n}": "404" for n in range(50)}
    drafted(source, tmp_path, monkeypatch, agent, [("", broken)] * 3)
    assert "right--39" in agent.prompts[1] and "right--40" not in agent.prompts[1]
    assert "right--40" in agent.prompts[2] and "right--39" not in agent.prompts[2]


def test_stops_after_five_corrections(source, tmp_path, monkeypatch):
    agent = Profiler(*[RULE] * 9)
    ready, answers = drafted(source, tmp_path, monkeypatch, agent, [("Still wrong.", {})] * 9)
    assert not ready and len(answers) == 6


def test_an_unfinished_answer_ends_the_draft(source, tmp_path, monkeypatch):
    ready, answers = drafted(source, tmp_path, monkeypatch, Profiler(None), [])
    assert not ready and answers[-1].problem == "error_max_turns"
