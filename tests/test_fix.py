import json
import os
import sqlite3
from types import SimpleNamespace

import pytest
from fakes import FakeKit, FakeScenario, app, make_fixing_loop, make_loop

from teruji import agents
from teruji.agents import MODEL, Answer, ModelError
from teruji.fix import MAX_LINES, UNFINISHED, one_line, recover, unfinished
from teruji.kit.compare import differences
from teruji.loop import LOOKS_WRONG, BadBuild
from teruji.repo import LONGEST, RepoError
from teruji.report import report
from teruji.store import Store


def state(loop):
    bugs = [(b["scenario"], b["state"], b["reason"]) for b in loop.store.rows("select * from bugs order by id")]
    tries = [(a["fixer"], a["round"], a["state"], a["reason"]) for a in loop.store.rows("select * from attempts")]
    return bugs, tries


def fixing_one_at_a_time(repo, tmp_path, *broken):
    """Tests that fail side by side get their bugs in any order, so each fix is for the bug that is open."""

    def turn(work):
        code = work / "app/main.py"
        left = json.loads(code.read_text().removeprefix("BUGS = "))
        del left[loop.store.row("select scenario from bugs where state = 'open'")["scenario"]]
        code.write_text("BUGS = " + json.dumps(left))

    loop, agents = make_fixing_loop(repo, tmp_path, dict.fromkeys(broken, 1), [turn] * len(broken), workers=1)
    return loop, agents


def failing_beside(repo, tmp_path, bugs, name, turns, **settings):
    """A run in which `name` failed at the same moment as b, whose bug is the first."""
    loop, agents = make_fixing_loop(repo, tmp_path, bugs, turns, workers=1, **settings)
    for failed in ("b", name):  # saved here, because tests that finish together are saved in any order
        loop.store.add("results", run_id="r1", head=loop.head, scenario=failed, passed=0, seconds=1, evidence="",
                       purpose="search" if failed in loop.hidden else "clean",
                       failures=[{"validator": "scenario", "message": "wrong"}])  # fmt: skip
    return loop, agents


def runs_of(loop, name):
    """How often a test ran for each purpose, by commit in the order of the run."""
    found = {}
    for head, purpose, count in loop.store.rows(
        "select head, purpose, count(*) from results where scenario = ? group by head, purpose order by min(id)", name
    ):
        found.setdefault(head, {})[purpose] = count
    return list(found.values())


def test_a_fix_waits_when_the_branch_has_other_commits_and_is_not_paid_for_twice(repo, tmp_path):
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, [{}])
    other = repo.commit(repo.sha("main"), tmp_path / "src", "The fix of another run")
    repo.set_branch("stabilized", other)
    with pytest.raises(RepoError, match="Then continue this run with `--resume`. It still has the fix"):
        loop.run()
    asked = list(agents.asked)
    assert repo.sha("stabilized") == other and len(asked) == 2  # who writes the fix, and who reviews it
    repo.git("branch", "-m", "stabilized", "another")
    again = make_loop(repo, tmp_path, None, FakeKit(), fix=loop.fix, store=Store(tmp_path / "runs"), hidden="xy")
    assert again.run() == "settled" and state(again)[0] == [("b", "merged", None)]
    assert agents.asked == asked and (repo.sha("stabilized"), repo.sha("another")) == (again.head, other)


def test_a_good_fix_is_proven_reviewed_and_merged(repo, tmp_path):
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1, "x": 1}, [{}])
    before = loop.head
    assert loop.run() == "settled"
    assert state(loop) == ([("b", "merged", None)], [(1, 1, "merged", "because")])
    assert loop.head == repo.sha("stabilized") != before
    assert repo.git("log", "-1", "--format=%s", "stabilized").strip() == "Keep it right"
    assert repo.git("rev-list", "--count", f"{before}..stabilized").strip() == "1"
    assert [role for role, *_ in agents.asked] == ["fixer", "reviewer"]
    assert agents.try_texts[0].startswith("Run the failing scenario on your current change")
    assert loop.store.spent("r1") == 1.5
    # What was proven counts, so only the missing passes are run on the new commit
    clean = loop.store.row("select count(*) as n from results where purpose = 'clean' and head = ?", loop.head)["n"]
    assert clean == 2 * 4


@pytest.mark.parametrize("blind", ["b", "x"])  # the test of the bug, and a hidden test of its promise
def test_a_fix_is_not_merged_when_a_test_that_proves_it_notices_no_false_answer(repo, tmp_path, blind):
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, [{}])
    loop.kit.blind = {blind}
    assert loop.run() == "settled"
    reason = f"the test {blind} proves nothing: it still passes when the body and the headers of proof are false"
    assert state(loop) == ([("b", "parked", reason)], [(1, 1, "proposed", None)])
    assert [role for role, *_ in agents.asked] == ["fixer"]  # the test is at fault, so nobody is asked again
    with pytest.raises(RuntimeError):
        repo.sha("stabilized")


def test_a_test_is_asked_once_in_a_run_whether_it_notices_a_false_answer(repo, tmp_path):
    loop, _ = fixing_one_at_a_time(repo, tmp_path, "b", "c")
    real, falsified = loop.kit.run, []

    def run(scenario, build, tamper=None):
        if tamper:
            falsified.append(scenario.id)
        return real(scenario, build, tamper)

    loop.kit.run = run
    loop.run()
    assert sorted(b[:2] for b in state(loop)[0]) == [("b", "merged"), ("c", "merged")]
    # The status and the body of each. The second fix needs the hidden tests x and y again, and they are not asked again
    assert sorted(falsified) == ["b", "b", "c", "c", "x", "x", "y", "y"]


def test_special_casing_the_failing_input_is_caught_by_a_hidden_variant(repo, tmp_path):
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1, "x": 1}, [{"x": 1}, {}])
    loop.run()
    bugs, tries = state(loop)
    assert tries == [(1, 1, "rejected", "hidden test x fails")]
    assert len(agents.asked) == 1  # and the fixer is not told
    # The last search sees x fail too. Nothing new could be said about the rule, so nobody is asked again
    assert bugs == [
        ("b", "parked", "no fix survived"),
        ("x", "parked", "not tried: b breaks the same promise and is not fixed"),
    ]
    with pytest.raises(RuntimeError):
        repo.sha("stabilized")


def test_a_hidden_scenario_that_finds_a_bug_is_never_shown_to_the_fixer(repo, tmp_path):
    seen = []

    def fixing(new):
        def turn(work):
            seen.extend(p for p in (work.parent / "evidence").rglob("*") if p.is_file())
            seen.append(loop.fix.try_change(loop, loop.store.row("select * from bugs"), work, "try"))
            (work / "app/main.py").write_text(f"BUGS = {new}")

        return turn

    loop, agents = make_fixing_loop(repo, tmp_path, {"x": 1}, [fixing('{"x": 1, "n": 1}'), fixing("{}")], workers=1)
    assert loop.run() == "settled"
    bugs, tries = state(loop)
    assert bugs == [("x", "merged", None)]
    assert tries == [
        (1, 1, "rejected", "The rule is still broken. Look for another place in the code that breaks it."),
        (1, 2, "merged", "because"),
    ]
    prompts = [prompt for role, prompt, _ in agents.asked if role == "fixer"]
    assert "Be right." in prompts[0] and "- It is right" in prompts[0]
    assert "The rule is still broken" in prompts[1]
    assert all("The one that fails is not among them." in text for text in agents.try_texts)
    told = " ".join([*prompts, *map(str, seen)])
    assert len(seen) == 2 and "Secret" not in told and "it was wrong" not in told
    # What was proven on the new commit counts, so only y was left for the search there
    after = loop.store.rows(
        "select scenario, purpose from results where head = ? and scenario in ('x', 'y')", loop.head
    )
    assert sorted({tuple(r) for r in after}) == [("x", "new"), ("y", "hidden")]
    assert "- x (hidden test, last search): " in report(loop.store, "r1")


def test_trying_a_change_for_a_hidden_scenario_runs_only_the_known_ones(repo, tmp_path):
    loop, _ = make_fixing_loop(repo, tmp_path, {"x": 1}, [])
    bug = {"scenario": "x", "rule": "rule", "label": "always"}
    src = repo.export(loop.head, tmp_path / "try")
    assert loop.fix.try_change(loop, bug, src, "try") == (
        "The known scenarios of the rule still pass (3 of 3). The one that fails is not among them."
    )
    (src / "app/main.py").write_text('BUGS = {"c": 1}')
    assert "Your change breaks a known scenario of the rule: It is right." in loop.fix.try_change(loop, bug, src, "try")
    assert set(loop.kit.calls) == set("abc")


def test_a_fix_for_one_hidden_scenario_must_hold_for_the_others(repo, tmp_path):
    loop, agents = fixing_one_at_a_time(repo, tmp_path, "x", "y")
    loop.run()
    bugs, tries = state(loop)
    assert tries == [(1, 1, "rejected", f"hidden test {bugs[1][0]} fails")]
    assert sorted(b[:2] for b in bugs) == [("x", "parked"), ("y", "parked")] and len(agents.asked) == 1


def test_the_last_search_runs_again_on_a_fix(repo, tmp_path):
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, [{"z": 1}, {}], workers=1)
    loop.hidden["z"] = FakeScenario("z", rule="other")
    loop.fix.rules["other"] = {"source": "docs", "quote": "Be kind."}
    loop.scenarios["d"] = FakeScenario("d", rule="other")
    assert loop.run() == "settled"
    assert [b[:2] for b in state(loop)[0]] == [("b", "merged"), ("z", "merged")]
    assert "2 promises were broken: 2 fixed. 2 tests failed." in report(loop.store, "r1")


def test_a_rejected_fix_can_be_corrected_twice(repo, tmp_path):
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, [{"b": 1, "c": 1}, {"c": 1}, {}])
    loop.run()
    bugs, tries = state(loop)
    assert [t[:3] for t in tries] == [(1, 1, "rejected"), (1, 2, "rejected"), (1, 3, "merged")]
    assert "still fails" in tries[0][3] and "breaks other behaviour" in tries[1][3]
    assert [session for _, _, session in agents.asked] == [None, "s1", "s1", None]
    assert "still fails" in agents.asked[1][1]


def test_gives_up_after_two_corrections(repo, tmp_path):
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, [{"b": 1, "n": i} for i in range(9)])
    loop.run()
    assert [t[2] for t in state(loop)[1]] == ["rejected"] * 3
    assert state(loop)[0] == [("b", "parked", "no fix survived")]


def outside(work):
    (work / "README.md").write_text("changed")


def link(work):
    os.symlink("/etc/passwd", work / "app/link")


def huge(work):
    (work / "app/big.py").write_text("x = 1\n" * (MAX_LINES + 1))


def zeros(work):
    (work / "app/zeros").write_bytes(bytes(LONGEST))


def nothing(work):
    pass


@pytest.mark.parametrize(
    ("turn", "expected", "reason"),
    [
        (outside, "rejected", "You may not change README.md."),
        (link, "rejected", "You may not change app/link."),
        (huge, "failed", f"the patch changes {MAX_LINES + 1} lines"),
        (zeros, "failed", "the patch is larger than 200 KB"),
        (nothing, "failed", "the agent changed nothing"),
        ("timeout", "failed", "no answer in 1500 seconds"),
        ("cannot_fix", "gave up", "Did it."),
        ("rule_looks_wrong", "rule looks wrong", "Did it."),
        ("syntax error", "rejected", "The app does not start with your change. start failed: syntax error"),
    ],
)
def test_bad_answers_end_the_attempt(repo, tmp_path, turn, expected, reason):
    if turn == "syntax error":
        turn = lambda work: (work / "app/main.py").write_text("BUGS = syntax error") and None  # noqa: E731
    loop, _ = make_fixing_loop(repo, tmp_path, {"b": 1}, [turn], resubmissions=0)
    assert loop.run() == "settled"
    bugs, tries = state(loop)
    assert tries == [(1, 1, expected, reason)]
    assert bugs[0][1] == "parked"
    assert bugs[0][2].startswith(LOOKS_WRONG) == (expected == "rule looks wrong")


def test_a_fix_that_git_cannot_read_ends_the_run_and_not_the_bug(repo, tmp_path, monkeypatch):
    def full(*_):
        raise RepoError("No space left on device")

    loop, _ = make_fixing_loop(repo, tmp_path, {"b": 1}, [{}, {}])
    with monkeypatch.context() as patch, pytest.raises(RepoError):
        patch.setattr(loop.repo, "diff", full)
        loop.run()
    assert state(loop) == ([("b", "open", None)], [(1, 1, "new", None)])
    assert loop.run() == "settled" and state(loop)[0] == [("b", "merged", None)]


ENDS = "\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"  # to git the line goes on after these


@pytest.mark.parametrize("code", [f"x = 1{c}y = 2\n" for c in ENDS] + ["x = 1\r\ny = 2\r\n", "++ x\n-- y\n"], ids=ascii)
def test_a_fix_is_as_long_as_the_code_in_it(repo, tmp_path, code):
    turn = lambda work: (work / "app/big.py").write_bytes((code * MAX_LINES).encode()) and None  # noqa: E731
    loop, _ = make_fixing_loop(repo, tmp_path, {"b": 1}, [turn])
    loop.run()
    assert state(loop)[1] == [(1, 1, "failed", f"the patch changes {2 * MAX_LINES} lines")]


def test_the_reviewer_sees_every_line_of_a_fix(repo, tmp_path):
    def turn(work):
        (work / "app/main.py").write_text("BUGS = {}")
        (work / "app/more.py").write_bytes("".join(f"x = 1{c}y = 2\n" for c in (*ENDS, "\u202e", "\r\n")).encode())

    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, [turn])
    loop.run()
    (prompt,) = (prompt for role, prompt, _ in agents.asked if role == "reviewer")
    (file,) = tmp_path.rglob("review1/evidence/change.diff")
    for text in (prompt, file.read_bytes().decode()):
        for c in (*ENDS, "\u202e"):
            assert f"\n+x = 1<U+{ord(c):04X}>y = 2\n" in text
        assert "\n+x = 1\n+y = 2\n" in text  # a file from Windows looks like any other


@pytest.mark.parametrize(("code", "fence"), [("x = 1\n", "```"), ("`x`\n", "```"), ("```\n`````\n", "``````")])
def test_the_reviewer_sees_where_a_fix_begins_and_ends(repo, tmp_path, code, fence):
    def turn(work):
        (work / "app/main.py").write_text("BUGS = {}")
        (work / "app/more.py").write_text(code)
        return {"outcome": "fixed", "explanation": "Did\r\n\nit.\u2028Really.", "commit_message": "Keep it right."}

    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, [turn])
    loop.run()
    (prompt,) = (prompt for role, prompt, _ in agents.asked if role == "reviewer")
    before, inside, after = prompt.split(fence)
    assert "\n\nThe author's explanation: Did it. Really.\n\nThe change" in before
    assert inside.startswith("diff\ndiff --git ") and inside.endswith("\n") and not after


def test_an_older_failure_does_not_count_against_a_fix(repo, tmp_path):
    loop, _ = fixing_one_at_a_time(repo, tmp_path, "b", "c")
    loop.run()
    assert sorted(b[:2] for b in state(loop)[0]) == [("b", "merged"), ("c", "merged")]


def test_the_smallest_proven_fix_is_reviewed_first_and_a_block_moves_on(repo, tmp_path):
    def big(work):
        (work / "app/main.py").write_text("BUGS = {}")
        (work / "app/more.py").write_text("x = 1\n" * 9)

    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, [big, {}], ["block", "no_objection"], fixers=2)
    loop.run()
    tries = sorted(t[:3] for t in state(loop)[1])
    assert tries == [(1, 1, "merged"), (2, 1, "blocked")] or tries == [(1, 1, "blocked"), (2, 1, "merged")]
    merged = loop.store.row("select lines from attempts where state = 'merged'")["lines"]
    assert merged == 11


def test_a_reviewer_that_never_answers_blocks(repo, tmp_path):
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, [{}], [None, None])
    loop.run()
    assert state(loop)[1] == [(1, 1, "blocked", "the reviewer gave no answer: error_max_turns")]
    assert [role for role, *_ in agents.asked] == ["fixer", "reviewer", "reviewer"]


def test_a_failure_that_never_comes_back_does_not_keep_a_hidden_one_from_its_fixer(repo, tmp_path):
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1, "x": 1}, [{}], names="b", workers=1)
    loop.step()
    loop.kit.run = lambda scenario, build, tamper=None, run=loop.kit.run: run(scenario, {**build, "b": 0}, tamper)
    assert loop.run() == "settled"
    assert [(scenario, state) for scenario, state, _ in state(loop)[0]] == [("b", "parked"), ("x", "merged")]
    assert [role for role, *_ in agents.asked] == ["fixer", "reviewer"]


@pytest.mark.parametrize(
    ("name", "rate", "last"),
    [
        ("c", 1, {"others": 1, "clean": 4}),  # as many passes as the test of any bug that always fails
        ("x", 1, {"hidden": 1, "search": 4}),
        ("c", 0.5, {"others": 1, "clean": 58}),  # nobody wrote a fix for it, so its rate is not trusted
    ],
)
def test_one_fix_for_two_failed_tests_is_proven_for_both(repo, tmp_path, name, rate, last):
    loop, agents = failing_beside(repo, tmp_path, {"b": 1, name: rate}, name, [{}])
    assert loop.run() == "settled"
    assert [bug[:2] for bug in state(loop)[0]] == [("b", "merged"), (name, "merged")]
    assert [role for role, *_ in agents.asked] == ["fixer", "reviewer"]
    old, new = runs_of(loop, name)
    assert old["confirm"] == 4 and new == last
    assert "\n  - Passes now, after the fix for another test\n" in report(loop.store, "r1")
    # Tests are suggested around a fix, and there was one
    loop.store.add("suggestions", run_id="r1", bug_id=loop.unstudied()["id"], cases=[])
    assert loop.unstudied() is None


def test_a_test_that_failed_once_beside_another_is_in_the_report(repo, tmp_path):
    loop, agents = failing_beside(repo, tmp_path, {"b": 1}, "c", [{}])
    assert loop.run() == "settled"
    assert [bug[:2] for bug in state(loop)[0]] == [("b", "merged"), ("c", "parked")] and len(agents.asked) == 2
    said = report(loop.store, "r1")
    assert "- c: wrong\n  - Not fixed: it failed in 1 of 2" in said and " but in none of the last 20, so no fix" in said


@pytest.mark.parametrize(("limit", "outcome"), [({"max_usd": 1.5}, "money limit"), ({"max_hours": 0}, "time limit")])
def test_a_run_that_ends_before_it_comes_to_a_failed_test_names_it(repo, tmp_path, limit, outcome):
    loop, _ = failing_beside(repo, tmp_path, {"b": 1, "c": 1}, "c", [{}], **limit)
    assert loop.run() == outcome
    assert "- c: wrong\n  - Not confirmed yet\n" in report(loop.store, "r1")


def test_a_test_that_still_fails_after_the_fix_for_another_is_measured_again_on_it(repo, tmp_path):
    loop, _ = failing_beside(repo, tmp_path, {"b": 1, "c": 1}, "c", [{"c": 1}, {}])
    assert loop.run() == "settled"
    assert [bug[:2] for bug in state(loop)[0]] == [("b", "merged"), ("c", "merged")]
    old, new, last = runs_of(loop, "c")
    assert "confirm" not in old and new["confirm"] == 4 and last == {"new": 5}


def test_a_fix_for_a_bug_too_rare_to_measure_is_not_merged(repo, tmp_path):
    loop, _ = make_fixing_loop(repo, tmp_path, {"b": 1}, [{}])
    while not loop.store.row("select * from bugs"):
        loop.step()
    loop.store.update("bugs", 1, label="sometimes", failure_rate=0, passes=59)
    loop.run()
    assert state(loop)[0] == [("b", "parked", "unproven: it fails too rarely to show that the patch fixes it")]
    assert loop.store.row("select count(*) as n from results where purpose = 'new'")["n"] == 59


def test_an_unreachable_model_stops_the_run(repo, tmp_path):
    loop, _ = make_fixing_loop(repo, tmp_path, {"b": 1}, [ConnectionError("down"), ConnectionError("down")])
    assert loop.run() == "stopped: ConnectionError: down"
    assert state(loop)[0] == [("b", "open", None)]


def test_what_a_broken_model_call_cost_is_counted(repo, tmp_path):
    lost = ModelError("the model API answered 529", Answer(None, "529", 2, 2, 5, "s1", "fake"))
    loop, _ = make_fixing_loop(repo, tmp_path, {"b": 1}, [lost, {}])
    assert loop.run() == "settled"
    assert state(loop)[0] == [("b", "merged", None)]
    assert loop.store.spent("r1") == 2 + 1 + 0.5


def test_no_call_may_cost_more_than_the_run_has_left(repo, tmp_path):
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, [{"b": 1, "n": 1}, {}], max_usd=3.5)
    assert loop.run() == "settled"
    assert agents.limits == [("fixer", 3), ("fixer", 2), ("reviewer", 1.5)]


def test_fixers_that_work_side_by_side_share_what_is_left(repo, tmp_path):
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, [{}, {}], max_usd=4, fixers=2)
    loop.run()
    assert agents.limits[:2] == [("fixer", 2)] * 2


def test_a_fixer_whose_calls_break_takes_nothing_from_the_one_beside_it(repo, tmp_path):
    lost = ModelError("the model API answered 529", Answer(None, "529", 0.25, 0.25, 1, "s1", "fake"))

    def turn(work):
        if work.parent.parent.name == "1-1":
            raise lost
        (work / "app/main.py").write_text("BUGS = {}")

    loop, _ = make_fixing_loop(repo, tmp_path, {"b": 1}, [turn] * 3, fixers=2)
    assert loop.run() == "stopped: ModelError: the model API answered 529"
    assert loop.store.spent("r1") == 0.25 + 0.25 + 1
    assert state(loop)[1] == [(1, 1, "new", None), (2, 1, "proposed", None)]


def test_fixers_that_work_side_by_side_leave_the_store_to_the_thread_of_the_run(repo, tmp_path):
    store = Store(tmp_path / "runs")
    path = store.row("pragma database_list")["file"]
    store.db = sqlite3.connect(path, isolation_level=None)  # this one refuses every other thread
    store.db.row_factory = sqlite3.Row
    loop, _ = make_fixing_loop(repo, tmp_path, {"b": 1}, [{}, {}], store=store, fixers=2)
    assert loop.run() == "settled"
    assert state(loop)[0] == [("b", "merged", None)]


def test_a_link_that_a_fixer_left_in_its_notes_stays_a_link_in_the_next_round(repo, tmp_path):
    private = tmp_path / "private.txt"
    private.write_text("not for a model")

    def first(work):
        (work / "app/main.py").write_text('BUGS = {"b": 1, "n": 1}')
        (work.parent / "home/link").symlink_to(private)

    loop, _ = make_fixing_loop(repo, tmp_path, {"b": 1}, [first, {}])
    assert loop.run() == "settled"
    assert (loop.work / "attempts/1-1/round2/home/link").is_symlink()


def test_what_the_key_container_counted_beyond_the_saved_costs_is_written_down_without_a_bug(repo, tmp_path):
    loop, _ = make_fixing_loop(repo, tmp_path, {"b": 1}, [])
    # The first cost is from an earlier start of the run
    for at, model, usd in ((5, "m", 9), (10, "m", 0.5), (11, "n", 0.25)):
        loop.store.add("costs", run_id="r1", at=at, bug_id=1, role="fixer", model=model, usd=usd)
    agents = SimpleNamespace(started=10, counted=lambda: {"m": 0.75, "n": 0.25, "o": 0.1})
    unfinished(loop.store, "r1", agents)
    last = loop.store.row("select bug_id, role, model, usd, detail from costs order by id desc")
    assert tuple(last) == (None, "unfinished", "m, o", 0.35, UNFINISHED)
    unfinished(loop.store, "r1", SimpleNamespace(started=10, counted=lambda: {"m": 0.75, "n": 0.25, "o": 0.1}))
    unfinished(loop.store, "r1", SimpleNamespace(started=10, counted=dict))  # Docker is gone
    assert loop.store.spent("r1") == 9 + 0.5 + 0.25 + 0.35


def test_what_a_killed_run_cost_is_read_from_the_key_container_that_it_left(repo, tmp_path, monkeypatch):
    loop, _ = make_fixing_loop(repo, tmp_path, {"b": 1}, [])
    loop.store.add("costs", run_id="r1", at=11, bug_id=1, role="fixer", model=MODEL, usd=0.5)
    calls = [{"caller": "teruji-r1-agents-fixer-1", "millionths": n} for n in (500_000, 750_000)]
    left = {"inspect": "", "logs": "\n".join(json.dumps(call) for call in calls)}
    monkeypatch.setattr(agents, "docker", lambda command, *_, **__: SimpleNamespace(stdout=left[command]))
    recover(loop.store, "r1")
    assert loop.store.spent("r1") == 0.5  # no such container
    left["inspect"] = "1970-01-01T00:00:10.123456789Z\n"
    for _ in range(2):  # the second time nothing is missing
        recover(loop.store, "r1")
        assert loop.store.spent("r1") == 1.25


@pytest.mark.parametrize(
    ("turns", "verdicts", "left"),
    [(["broke", {}], [], ("fixer", 1, 1, "new", None)), ([{}], ["broke"], ("reviewer", 1, 1, "proven", None))],
)
def test_a_bug_waits_when_the_run_has_no_money_left(repo, tmp_path, turns, verdicts, left):
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, turns, verdicts, max_usd=1.5)
    assert loop.run() == "money limit"
    assert state(loop) == ([("b", "open", None)], [left[1:]])
    assert agents.asked[-1][0] == left[0] and loop.store.spent("r1") == 1.5
    asked = len(agents.asked)
    loop.store.reopen("r1")
    assert loop.run() == "money limit" and len(agents.asked) == asked
    loop.store.reopen("r1", {"max_usd": 10})
    again = make_loop(repo, tmp_path, loop.head, loop.kit, fix=loop.fix, store=loop.store, hidden="xy")
    assert again.run() == "settled"
    assert [b[:2] for b in state(again)[0]] == [("b", "merged")]


def test_a_fixer_that_uses_up_its_own_limit_has_failed(repo, tmp_path):
    loop, _ = make_fixing_loop(repo, tmp_path, {"b": 1}, ["broke"])
    assert loop.run() == "settled"
    assert state(loop) == ([("b", "parked", "no fix survived")], [(1, 1, "failed", "error_max_budget_usd")])


def test_one_failed_start_does_not_reject_a_good_fix(repo, tmp_path):
    loop, _ = make_fixing_loop(repo, tmp_path, {"b": 1}, [{}])
    real, failed = loop.kit.run, []

    def run(scenario, build, **how):
        if not build and not failed:
            failed.append(1)
            raise BadBuild("start failed: no answer")
        return real(scenario, build, **how)

    loop.kit.run = run
    loop.run()
    assert failed and [t[:3] for t in state(loop)[1]] == [(1, 1, "merged")]


def test_an_older_failure_seen_while_proving_becomes_its_own_bug(repo, tmp_path):
    loop, _ = fixing_one_at_a_time(repo, tmp_path, "b", "c")
    real = loop.kit.run

    def run(scenario, build, **how):
        # After the first merge the other one would pass a clean run, as a rare failure can
        clean = loop.head != start and not loop.store.row("select 1 from bugs where state = 'open'")
        return real(scenario, {} if clean else build, **how)

    start, loop.kit.run = loop.head, run
    loop.run()
    assert sorted(b[0] for b in state(loop)[0]) == ["b", "c"]


class Killed(BaseException):
    pass


@pytest.mark.parametrize("part", range(4))
@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("name", ["b", "x"])
def test_killed_at_every_save_while_fixing(repo, tmp_path, name, before, part):
    head = app(repo, tmp_path, {name: 1}, name="start")
    done = 0
    for n in range(part, 200, 4):
        run_id, store = f"kill{n}", Store(tmp_path / "runs")
        loop, agents = make_fixing_loop(repo, tmp_path / f"t{n}", {name: 1}, [{name: 1, "n": 1}, {}],
                                        run_id=run_id, store=store, workers=1)  # fmt: skip
        fix, left = loop.fix, n

        def dying(real, before=before):
            def call(*args, **kwargs):
                nonlocal left
                left -= 1
                if left < 0 and before:
                    raise Killed
                result = real(*args, **kwargs)
                if left < 0:
                    raise Killed
                return result

            return call

        store.add, store.update = dying(store.add), dying(store.update)
        try:
            loop.run()
            break  # n is larger than the number of saves
        except Killed:
            done += 1
        # A repeated agent call must get the same answer as the one that was lost
        proposed = Store(tmp_path / "runs").rows(
            "select a.* from attempts a join bugs b on b.id = a.bug_id where b.run_id = ? and a.state != 'new'", run_id
        )
        agents.turns = [{name: 1, "n": 1}, {}][len(proposed) :]
        again = make_loop(repo, tmp_path / f"t{n}", head, FakeKit(), fix=fix, run_id=run_id,
                          store=Store(tmp_path / "runs"), hidden="xy", workers=1)  # fmt: skip
        assert again.run() == "settled"
        rows = again.store.rows(
            "select a.state from attempts a join bugs b on b.id = a.bug_id where b.run_id = ? order by a.id", run_id
        )
        assert [r["state"] for r in rows] == ["rejected", "merged"], n
        new = again.store.row(
            "select count(*) as n from results where run_id = ? and purpose = 'new' and passed", run_id
        )
        assert new["n"] == 5
        last = again.store.rows("select distinct scenario from results where head = ?", again.head)
        assert {r["scenario"] for r in last} == set("abcxy")
        repo.git("branch", "-D", "stabilized")  # the next run starts from the same commit
    assert done > 8


def test_one_line():
    assert one_line("Stop  drafts\nleaking.") == "Stop drafts leaking"


def test_differences_ignore_values_that_change_every_time():
    def record(token, at, id_, title="A", path="/articles/a-1234abcd"):
        body = {"token": token, "at": at, "comment": {"id": id_}, "title": title}
        return {"race": False, "method": "GET", "path": path, "status": 200, "body": body}

    old = [record("eyJa.b.c", "2026-01-01T00:00:00Z", 1)]
    assert differences(old, [record("eyJx.y.z", "2027-02-02T10:00:00.123Z", 7, path="/articles/a-9999ffff")]) == []
    assert len(differences(old, [record("eyJa.b.c", "2026-01-01T00:00:00Z", 1, title="B")])) == 1
    twice = [record("eyJa.b.c", "2026-01-01T00:00:00Z", 1), record("eyJa.b.c", "2026-01-01T00:00:00Z", 1)]
    other = [record("eyJa.b.c", "2026-01-01T00:00:00Z", 1), record("eyJa.b.c", "2026-01-01T00:00:00Z", 2)]
    assert len(differences(twice, other)) == 1  # the same id twice is not two ids
