import subprocess
import time

import yaml
from fakes import FakeAgents, FakeKit, app

from teruji import runs
from teruji.fix import Fixer
from teruji.loop import NO_FIXER, Loop, Settings
from teruji.pack import Pack
from teruji.runs import facts
from teruji.store import Store

RULES = {
    "rule": {"source": "docs/api.md", "quote": "Be right,\n  always."},
    "calm": {"source": "person", "quote": "Stay calm."},
}


def make_run(repo, tmp_path, bugs=None, turns=None, kit=None, rules=RULES, **settings):
    """A run of the real loop on a profile with two promises. Each of `turns` is what a fixer leaves broken."""
    pack = tmp_path / "pack"
    for folder, names, rule in (("scenarios", "ab", "rule"), ("scenarios", "c", "calm"), ("hidden", "xy", "rule")):
        (pack / folder).mkdir(parents=True, exist_ok=True)
        for name in names:
            test = {"desc": f"Try {name}", "labels": [rule], "steps": {}}
            (pack / folder / f"{name}.yml").write_text(yaml.safe_dump(test))
    (pack / "app.yaml").write_text("port: 1\n")
    (pack / "rules.yaml").write_text(yaml.safe_dump(rules, sort_keys=False))
    store = Store(tmp_path / "runs")
    head = app(repo, tmp_path, bugs or {})
    store.start_run("r1", str(pack), str(repo.path), head, {"passes": 1, **settings}, fix=bool(turns))
    store.reopen("r1")  # this process works on it now
    tests = Pack(pack)
    fix = Fixer(FakeAgents(turns), tests.rules, ["app"]) if turns else None
    return Loop(store, "r1", kit or FakeKit(), repo, tests.scenarios, tmp_path / "runs/r1", fix, tests.hidden)


def result(store, scenario, passed=1, **values):
    head = store.row("select head from runs")["head"]
    failures = [] if passed else [{"validator": "scenario", "step": "proof", "message": "wrong\nand more"}]
    values = {"head": head, "purpose": "clean", "seconds": 1, "failures": failures, "evidence": "", **values}
    return store.add("results", run_id="r1", scenario=scenario, passed=passed, **values)


def test_a_result_that_lands_while_the_facts_are_read_waits_for_the_next_ones(repo, tmp_path):
    store = make_run(repo, tmp_path).store
    result(store, "a")
    reader, late = Store(store.folder), ["b"]

    def asked(sql):
        if "from bugs" in sql and late:  # between the question for all results and the one for the failed ones
            result(store, late.pop(), 0)

    reader.db.set_trace_callback(asked)
    assert [facts(reader, "r1")["tests"]["ran"] for _ in range(2)] == [1, 2]


def test_a_test_that_failed_before_a_fix_and_passes_after_it_is_fixed_too(repo, tmp_path):
    store = make_run(repo, tmp_path, turns=[{}]).store
    result(store, "a", 0)
    first = result(store, "b", 0)
    base = store.row("select head from runs")["head"]
    store.add(
        "bugs", run_id="r1", head=base, scenario="b", rule="rule", result_id=first, label="always", state="merged"
    )
    store.update("runs", "r1", head="fixed", finished=time.time(), outcome="settled")
    result(store, "a")
    result(store, "b")
    found = facts(store, "r1")
    assert [(t["test"], t["state"]) for t in found["promises"][0]["failed"]] == [("b", "fixed"), ("a", "fixed")]
    assert found["headline"] == ["1 promise was broken: 1 fixed. 2 tests failed."]
    assert found["tests"]["failed"] == 2


def test_a_test_that_first_failed_while_another_fix_was_checked_breaks_its_promise(repo, tmp_path):
    store = make_run(repo, tmp_path, turns=[{}]).store
    result(store, "c", 0, head="fix", purpose="others")
    result(store, "c", 0, purpose="others-old")  # so it isn't the fix that broke it
    store.end("r1", "money limit")
    found = facts(store, "r1")
    assert found["promises"][1]["state"] == "unfinished" and found["tests"]["failed"] == 1


def test_a_profile_that_was_approved_again_is_read_again(repo, tmp_path):
    store = make_run(repo, tmp_path).store
    assert facts(store, "r1")["promises"][1]["quote"] == "Stay calm."
    again = {**RULES, "calm": {"source": "person", "quote": "Rest."}}
    (tmp_path / "pack/rules.yaml").write_text(yaml.safe_dump(again, sort_keys=False))
    Pack(tmp_path / "pack").lock()
    assert facts(store, "r1")["promises"][1]["quote"] == "Rest."


def test_a_run_that_was_killed_is_stopped_and_lasted_until_its_last_result(repo, tmp_path):
    store, now = make_run(repo, tmp_path, turns=[{}]).store, time.time()
    result(store, "a")
    assert (facts(store, "r1")["state"], facts(store, "r1")["outcome"]) == ("working", None)
    ended = subprocess.Popen(["true"])
    ended.wait()
    store.update("runs", "r1", pid=ended.pid, started=now - 1000)
    store.update("results", 1, at=now - 900)
    found = facts(store, "r1")
    assert (found["state"], found["outcome"], found["step"]) == ("stopped", "interrupted", None)
    assert round(found["seconds"]) == 100
    assert found["headline"] == ["1 test ran and none failed, but the run did not finish."]


def test_a_run_that_only_looked_and_found_something_names_the_command_that_fixes_it(repo, tmp_path, monkeypatch):
    (tmp_path / "link").symlink_to(tmp_path)  # as when a home folder is reached through one
    monkeypatch.setattr(runs, "CACHE", tmp_path / "link")

    def to_fix(folder, bugs, turns=None, **settings):
        (tmp_path / folder).mkdir(parents=True)
        loop = make_run(repo, tmp_path / folder, bugs, turns, **settings)
        loop.step()
        assert facts(loop.store, "r1")["to_fix"] is None  # not before it is over
        loop.run()
        return facts(loop.store, "r1")["to_fix"]

    found, folder = to_fix("looked", {"b": 1}), tmp_path / "looked"
    assert found["command"].startswith(
        f"teruji --state {folder / 'runs'} run --pack {folder / 'pack'} --repo {repo.path}"
    )
    assert found["command"].endswith(" --fix") and found["limit"] == Settings.max_usd
    assert to_fix("kept", {}) is None
    assert to_fix("fixed", {"b": 1}, [{}]) is None
    assert to_fix("tried", {"b": 1}, ["cannot_fix"]) is None
    assert to_fix("try", {"b": 1}, max_usd=2) == {"command": "teruji try --fix", "limit": 2}


def test_a_run_whose_project_is_gone_still_shows_what_broke(repo, tmp_path):
    loop = make_run(repo, tmp_path, {"b": 1})
    loop.run()
    loop.store.update("runs", "r1", repo=str(tmp_path / "moved"))
    found = facts(loop.store, "r1")
    assert found["to_fix"] is None and found["tests"]["failed"] == 1


def test_a_run_from_before_it_saved_whether_it_fixes_shows_it_by_its_bugs(repo, tmp_path):
    loop = make_run(repo, tmp_path, {"b": 1})
    loop.run()
    loop.store.update("runs", "r1", fix=1)  # what an older run gets when its folder is opened
    assert loop.store.row("select reason from bugs")["reason"] == NO_FIXER
    assert facts(loop.store, "r1")["fixing"] is False
