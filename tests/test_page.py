import json
import re
import shutil
import signal
import sys
import time
from base64 import b64encode
from functools import partial
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
from itertools import groupby
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from fakes import FakeKit
from test_runs import RULES, make_run, result

from teruji import cli
from teruji.kit import SetupError
from teruji.loop import NO_FIXER
from teruji.page import keeping, render, step_says, write
from teruji.report import report
from teruji.runs import STEPS, facts, fix_with
from teruji.store import Store

EVIL = "<img src=x onerror=alert(1)>\u202e\"'&"  # with the character that turns the writing around
TAGS = {
    "html", "head", "meta", "title", "style", "script", "body", "header", "nav", "main", "section", "footer", "div",
    "svg", "path", "h1", "h2", "h3", "h4", "p", "ul", "ol", "li", "a", "span", "b", "code", "pre", "blockquote",
    "table", "thead", "tbody", "tr", "th", "td", "details", "summary", "button", "progress",
}  # fmt: skip
ATTRIBUTES = {
    "lang", "charset", "name", "content", "http-equiv", "class", "id", "href", "hidden", "open", "type", "scope",
    "value", "max", "viewbox", "d", "aria-label", "aria-hidden", "aria-current", "aria-pressed", "data-working",
    "data-written",
}  # fmt: skip


@pytest.fixture
def start(repo, tmp_path):
    return partial(make_run, repo, tmp_path)


def test_a_page_can_be_written_at_every_step_of_a_run(start):
    loop = start({"b": 1}, [{}], passes=2)
    steps = []
    while not loop.info["finished"]:
        loop.step()
        found = facts(loop.store, "r1")
        assert json.loads(json.dumps(found)) == found
        page = render(found)
        assert page.startswith("<!doctype html>")
        assert ("Waiting for you" in page) == (found["state"] == "done")  # a fix is not offered before the run is over
        steps.append(found["step"])
    assert list(dict.fromkeys(steps)) == ["test", "fix", "revalidate", "discover", None]
    assert found["steps"] == {"test": "done", "fix": "done", "revalidate": "done", "discover": "skipped"}


def test_while_a_run_works_the_page_says_how_far_it_is(start):
    store = start(turns=[{}]).store
    result(store, "a")
    result(store, "b", 0)
    found = facts(store, "r1")
    assert (found["state"], found["step"], found["headline"]) == ("working", "test", [])
    assert [(p["id"], p["state"], p["ran"]) for p in found["promises"]] == [
        ("rule", "broken", 2),
        ("calm", "waiting", 0),
    ]
    page = render(found)
    assert "2 of 5 tests have run, 1 failed" in page and " data-working" in page
    assert "Waiting for you" not in page
    assert '<span class="tag kept">Still testing</span>' in page and "fixed code" not in page
    store.update("runs", "r1", finished=time.time(), outcome="settled")
    assert " data-working" not in render(facts(store, "r1"))


def test_a_fix_is_shown_with_its_lines_and_its_proof(start):
    loop = start({"b": 1}, [{}])
    assert loop.run() == "settled"
    found = facts(loop.store, "r1")
    broken, calm = found["promises"]
    assert (broken["state"], calm["state"], found["state"]) == ("fixed", "kept", "done")
    assert found["headline"] == ["1 promise was broken: 1 fixed. 1 test failed."]
    (test,) = broken["failed"]
    (attempt,) = test["attempts"]
    assert (test["test"], test["desc"], test["wrong"], test["cost"]) == ("b", "Try b", "wrong", 1.5)
    assert (attempt["state"], attempt["reason"], attempt["checks"]["old"]) == ("merged", "because", [1, 0])
    page = render(found)
    for part in (
        "<h3>Be right, always.</h3>", "From docs/api.md (rule).", "In your own words (calm).",
        '<span class="del">-BUGS = {&quot;b&quot;: 1}', '<span class="add">+BUGS = {}', "Did it.", "because",
        "merge stabilized", "$1.50", '<th scope="col">How it was proven</th>',
        "Teruji stops the run when the cost it has counted reaches $50.00.",
        "So your bill can be higher than this page shows.", "Read the fix. Merge it if you agree.",
        "Attempt 1: committed to <code>stabilized</code>, 2 lines changed", "No tests were suggested.",
    ):  # fmt: skip
        assert part in page


@pytest.mark.parametrize(
    ("hidden_passes", "said"),
    [
        (1, "3 of 5 tests have run. Each has to pass 2 times, a hidden one once: 6 test runs so far."),
        (0, "0 of 3 tests have run. Each has to pass 2 times: 0 test runs so far."),
    ],
)
def test_while_the_tests_repeat_the_page_says_why(start, hidden_passes, said):
    loop, pages = start(passes=2, hidden_passes=hidden_passes), []
    while not loop.info["finished"]:
        pages.append(render(facts(loop.store, "r1")))
        loop.step()
    assert any(said in page for page in pages)


NO_FIX = {"b": 1, "other": 0}
PROVING = (
    "The fix is being checked: ",
    "A second session with the model reviews it now.",
    "The fix passed every check.",
)


@pytest.mark.parametrize(
    ("settings", "turns", "steps", "moments"),
    [
        (
            {},
            [NO_FIX, {}],
            ["test", "fix", "revalidate", "fix", "revalidate", "discover", None],
            [
                ("fix", ("new",), "A fix is being written."),
                ("revalidate", ("proposed",), PROVING[0]),
                ("fix", ("rejected", "new"), "A fix is being written."),  # a new try waits as soon as one is refused
                ("revalidate", ("rejected", "proven"), PROVING[1]),
                ("revalidate", ("rejected", "approved"), PROVING[2]),
            ],
        ),
        (
            {"passes": 2},  # the checks of a fix pass every test once, so one more pass is owed after the merge
            [{}],
            ["test", "fix", "revalidate", "discover", None],
            [("revalidate", ("proposed",), PROVING[0]), ("revalidate", (), "tests pass on the fixed code so far.")],
        ),
        # a try that gave up is no proof under way: the run puts the bug aside next
        ({}, ["cannot_fix"], ["test", "fix", "test", None], [("fix", ("gave up",), "")]),
        (
            {"fixers": 2, "passes": 3},  # two tries with the same change are one commit, and its checks count twice
            [NO_FIX, NO_FIX, {}, {}],
            ["test", "fix", "revalidate", "fix", "revalidate", "fix", "revalidate", "discover", None],
            [
                ("fix", ("rejected", "proposed", "new"), "A fix is being written."),  # the run writes first,
                ("revalidate", ("rejected", "rejected", "proven", "proposed"), PROVING[0]),  # then checks,
                ("revalidate", ("rejected", "rejected", "approved", "proven"), PROVING[2]),  # then merges
                ("revalidate", (), "tests pass on the fixed code so far."),  # the other fixer's try is over too
            ],
        ),
    ],
)
def test_writing_a_fix_is_fix_and_proving_it_is_revalidate(start, settings, turns, steps, moments):
    loop = start({"b": 1}, turns, **settings)
    seen = []
    while not loop.info["finished"]:
        loop.step()
        found = facts(loop.store, "r1")
        tried = [
            a["state"]
            for p in found["promises"]
            for t in p["failed"]
            if t["state"] == "unfinished"
            for a in t["attempts"]
        ]
        seen.append((found["step"], tuple(tried), render(found)))
        assert ("A fix is being written." in seen[-1][2]) == (found["step"] == "fix")
        assert ("Its cost is added when it is done." in seen[-1][2]) == (found["step"] == "fix" and not found["spent"])
        assert found["step"] == "revalidate" or not any(said in seen[-1][2] for said in PROVING)
        assert found["step"] == "test" or not found["repeating"]
    assert [step for step, _ in groupby(step for step, _, _ in seen)] == steps
    for step, tried, said in moments:
        shown = [said in page for at, states, page in seen if (at, states) == (step, tried)]
        assert shown and all(shown), (step, tried)


def test_each_step_says_where_the_run_is(start, tmp_path):
    (tmp_path / "pack/hidden").mkdir(parents=True)
    late = {"desc": "Try z", "labels": ["late"], "steps": {}}  # no fix is for its promise, so none is checked with it
    (tmp_path / "pack/hidden/z.yml").write_text(yaml.safe_dump(late))
    rules = RULES | {"late": {"source": "person", "quote": "Come last."}}
    loop, seen = start({"b": 1, "c": 1}, [{"c": 1}, {}], rules=rules, workers=1), []
    for name in "abc":  # tests that finish together are saved in any order, and b has the first fix
        result(loop.store, name, name == "a")
    while not seen or not loop.info["finished"]:
        if seen:
            loop.step()
        found = facts(loop.store, "r1")
        seen.append((found["step"], [step_says(step, found) for step in STEPS]))
    runs = [(step, [said for _, said in group]) for step, group in groupby(seen, key=lambda s: s[0])]
    assert [step for step, _ in runs] == [
        "test", "fix", "revalidate", "test", "fix", "revalidate", "test", "discover", None
    ]  # fmt: skip
    first, fix, proof, more, second, _, rest, discover, over = [said for _, said in runs]
    waits = "A fix must pass the tests again, and more that were hidden while it was written."
    after = "At the end, new tests are suggested around each fix."
    again = "A failed test runs again, to see if it always fails."
    assert first[0] == ["3 of 6 tests have run.", "Starts when a test fails.", waits, after]
    assert first[-1][0] == more[-1][0] == again
    left = "The other tests run after the fix."
    assert fix[0][0].endswith(left) and fix[0][1:] == [
        "A fix is being written. Its cost is added when it is done.", waits, after
    ]  # fmt: skip
    assert proof[0][0].endswith(left) and proof[0][1] == "A fix is written. It counts when it has passed its checks."
    assert more[0] == [again, "1 of 2 broken promises fixed.", "1 fix passed every check.", after]
    assert second[0] == [
        "2 tests failed, for 2 promises. The other tests run after the next fix.",
        "1 of 2 broken promises fixed. The next fix is being written.", "1 fix passed every check.", after,
    ]  # fmt: skip
    assert rest[0] == [
        "The other tests run now, on the fixed code.", "2 of 2 broken promises fixed.", "2 fixes passed every check.",
        after,
    ]  # fmt: skip
    assert discover[0][0] == "2 tests failed, for 2 promises."
    assert discover[0][3] == "Teruji looks for tests that are missing around each fix."
    assert over[0][2] == "6 of 6 tests pass on the fixed code."


def test_a_test_that_fails_after_a_fix_is_test_and_not_revalidate(start):
    loop, steps = start({"c": 1, "y": 1}, [{"y": 1}, {}]), []
    while not loop.info["finished"]:
        loop.step()
        steps.append(facts(loop.store, "r1")["step"])
    once = ["test", "fix", "revalidate"]
    assert [step for step, _ in groupby(steps)] == [*once, *once, "discover", None]


def test_a_test_that_failed_before_a_fix_too_says_nothing_about_the_fix(start):
    loop = start({"b": 1, "c": 1}, [{"c": 1}, {}], workers=1)
    result(loop.store, "b", 0)  # tests that finish together are saved in any order, and b has the first fix
    loop.run()
    found = facts(loop.store, "r1")
    tries = {t["test"]: t["attempts"][0] for p in found["promises"] for t in p["failed"]}
    fixes = {test: (a["checks"]["others"], a["already_failing"]) for test, a in tries.items()}
    assert fixes == {"b": ([1, 1], 1), "c": ([2, 2], 0)}  # `c` was broken while the fix of `b` was checked
    row = "<td>No other test fails because of the fix</td><td>{}</td>"
    page = render(found)
    assert row.format("1 of 2 passed, and 1 failed before it too") in page and row.format("2 of 2 passed") in page


def test_a_change_that_is_a_link_to_a_file_elsewhere_is_not_shown(start, tmp_path, tmp_path_factory):
    loop = start({"b": 1}, [{}])
    loop.run()
    change, key = tmp_path / "runs/r1/attempts/1-1/round1/change.diff", tmp_path_factory.mktemp("elsewhere") / "key"
    change.rename(key)
    change.symlink_to(key)  # as in a folder of runs that came from somebody else
    assert "BUGS" not in render(facts(loop.store, "r1"))


def test_the_page_is_never_written_through_a_link(start, tmp_path):
    loop = start({"b": 1}, [{}])
    loop.run()
    (tmp_path / "mine").write_text("mine")
    for name in ("report.html", "report.html.new"):  # as in a saved run that came from somebody else
        (tmp_path / "runs/r1" / name).unlink(missing_ok=True)
        (tmp_path / "runs/r1" / name).symlink_to(tmp_path / "mine")
    page = write(loop.store, "r1", tmp_path / "runs/r1")
    assert (tmp_path / "mine").read_text() == "mine" and page.is_file() and not page.is_symlink()


def test_a_changed_line_hides_no_part_of_itself(start, tmp_path):
    loop = start({"b": 1}, [{}])
    loop.run()
    ends = "\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"  # Python ends a line at these
    unseen = ends + "\u200b\u202e\u3164\u2800\ufe0f\U000e0100"
    change = "".join(f"+pass  # fine{c}index = evil()\n" for c in unseen)
    (tmp_path / "runs/r1/attempts/1-1/round1/change.diff").write_bytes(change.encode())
    page = render(facts(loop.store, "r1"))
    for c in unseen:
        assert f'<span class="add">+pass  # fine&lt;U+{ord(c):04X}&gt;index = evil()\n</span>' in page
    assert ".diff { white-space: pre-wrap; overflow-wrap: anywhere; }" in page  # else it ends out of sight on the right


def test_a_quote_shows_its_code_as_code(repo, tmp_path):
    rules = RULES | {"rule": {"source": "docs/api.md", "quote": "`GET /<me>` needs a token. ` is a mark."}}
    store = make_run(repo, tmp_path, turns=[{}], rules=rules).store
    result(store, "b", 0)
    page = render(facts(store, "r1"))
    assert page.count("<code>GET /&lt;me&gt;</code> needs a token. ` is a mark.") == 2  # as a heading and in the table


def test_a_try_that_was_refused_shows_how_far_its_checks_came(start):
    loop = start({"b": 1}, [{"b": 1, "other": 0}, {}])
    assert loop.run() == "settled"
    found = facts(loop.store, "r1")
    refused, merged = found["promises"][0]["failed"][0]["attempts"]
    assert (refused["state"], refused["checks"]["new"][1], merged["state"]) == ("rejected", 0, "merged")
    page = render(found)
    assert page.count('<th scope="col">Check</th>') == page.count('<th scope="col">How it was proven</th>') == 1
    assert "The test passes on the changed code</td><td>0 of " in page
    assert "Attempt 1: dropped, a check failed" in page
    # what follows the first paragraph of a refusal lists requests with everything that was sent
    assert "\n" not in refused["reason"] and "it was wrong" not in page + json.dumps(found)


def test_a_failure_that_never_came_back_has_no_share_of_the_runs(start):
    loop = start({"b": 1})
    loop.run()
    loop.store.update("bugs", 1, label="sometimes", failure_rate=0.4)
    assert "It fails in 40% of its runs." in render(facts(loop.store, "r1"))
    loop.store.update("bugs", 1, failure_rate=0)
    assert "of its runs" not in render(facts(loop.store, "r1"))


def test_calls_that_did_not_finish_have_a_line_in_the_costs(start):
    loop = start({"b": 1}, [{}])
    loop.run()
    loop.store.add("costs", run_id="r1", role="unfinished", model="m", usd=0.25, turns=0)
    page = render(facts(loop.store, "r1"))
    assert "Calls that did not finish</td>" in page and "$1.75" in page


def test_a_run_that_only_looked_calls_the_promise_broken(start):
    loop = start({"b": 1})
    assert "This run only finds bugs." in render(facts(loop.store, "r1"))
    while loop.store.row("select finished from runs")["finished"] is None:
        assert facts(loop.store, "r1")["step"] == "test"
        loop.step()
    found = facts(loop.store, "r1")
    assert not found["fixing"] and found["promises"][0]["state"] == "broken"
    assert found["steps"] == {"test": "done", "fix": "skipped", "revalidate": "skipped", "discover": "skipped"}
    page = render(found)
    assert "1 promise is broken. 1 test failed. This run only looked for bugs, so nothing was fixed." in page
    assert '<span class="tag broken">Broken</span>' in page
    assert f'<pre class="cmd"><code>{escape(found["to_fix"]["command"])}</code></pre>' in page
    assert "sends your code to the company that runs the model. Teruji stops the run when the cost" in page
    assert "it has counted reaches $50.00." in page
    assert "of a $" not in page and page.count("$0.00") == 2  # it can't cost anything, so it has no limit either
    assert "This run only finds bugs. Running the tests costs nothing.</p>" in page
    assert NO_FIXER not in page and "parked" not in page and "stabilized" not in page
    tried = render(found | {"to_fix": {"command": None, "limit": 2}})  # after `teruji try`
    assert "run the same command again, with <code>--fix</code> at the end.</p>" in tried and "$2.00" in tried
    result(loop.store, "c", 0)
    loop.store.update("bugs", 1, reason="it failed in 1 of 21 runs")  # and nobody tried to fix this one either
    loop.store.update("runs", "r1", outcome="stopped: it broke")
    stopped = facts(loop.store, "r1")
    assert stopped["promises"][1]["state"] == "broken" and "promises: 2 broken" in render(stopped)
    assert all(said not in render(stopped) for said in ("Fix not finished", "Not run on the fixed code yet."))
    loop.store.add("costs", run_id="r1", role="fixer", model="m", usd=1, turns=1)  # before it went on with `--no-fix`
    assert "$1.00 of a $50.00 limit." in render(facts(loop.store, "r1"))


@pytest.mark.parametrize(
    ("settings", "broken", "said", "colour"),
    [
        ({"max_usd": 0}, False, "run --resume r1 --max-usd</code>", "early"),
        ({}, True, "RuntimeError: database is gone", "broken"),
    ],
)
def test_a_run_that_ended_early_says_why_and_how_to_go_on(start, settings, broken, said, colour):
    loop = start(kit=FakeKit(broken=broken), **settings)
    assert loop.run() != "settled"
    loop.store.update("runs", "r1", started=loop.info["finished"] - 20)
    found = facts(loop.store, "r1")
    assert found["state"] == "stopped" and said in render(found)
    assert f'<p class="pill {colour}">Stopped after 20 seconds</p>' in render(found)


def test_a_run_that_was_stopped_by_hand_says_how_to_go_on(start, tmp_path):
    store = start().store
    store.end("r1", "interrupted")
    page = render(facts(store, "r1"))
    again = f"<code>teruji --state {tmp_path / 'runs'} run --resume r1</code>"
    assert f"No test ran. The run was stopped before it was done. To continue, use {again}." in page
    assert "The run stopped" not in page and "continues from here" not in page


@pytest.mark.parametrize(
    ("outcome", "spent", "said"),
    [
        ("interrupted", 0, "To start again, run the same command."),
        ("stopped: It broke", 0, "When that is repaired, run the same command again."),
        ("interrupted", 1, "To continue, run the same command again, but replace `try` and everything after it with"),
        ("money limit", 1, "everything after it with `{} --max-usd` and a higher number. If you start again instead,"),
        ("stopped: It broke", 1, "with `{}`. If you start again instead, you pay for the same work again."),
    ],
)
def test_a_try_that_ended_early_names_no_command_that_is_not_there(repo, tmp_path, monkeypatch, outcome, spent, said):
    monkeypatch.setattr("teruji.report.CACHE", tmp_path)
    (tmp_path / "try").mkdir()
    store = make_run(repo, tmp_path / "try", {"b": 1}).store
    if spent:
        store.add("costs", run_id="r1", role="fixer", model="m", usd=spent, turns=1)
    store.end("r1", outcome)
    said, text = said.format(f"--state {store.folder} run --resume r1"), report(store, "r1")
    page = render(facts(store, "r1"))
    assert said in text and re.sub("`(.+?)`", r"<code>\1</code>", said) in page
    assert ("you pay for the same work again" in text) == ("you pay for the same work again" in page) == bool(spent)
    assert "teruji --state" not in text + page


def test_what_an_app_printed_before_it_gave_up_stands_apart_from_the_reason(start, tmp_path):
    store = start().store
    store.end("r1", "stopped: The app did not answer within 60 seconds. Its output:\n`odd <b>\nport 9000 is taken")
    page = render(facts(store, "r1"))
    assert "The run stopped: The app did not answer within 60 seconds. Its output:</p>" in page
    assert "<pre>`odd &lt;b&gt;\nport 9000 is taken</pre>" in page
    assert f"<code>teruji --state {tmp_path / 'runs'} run --resume r1</code> continues from here." in page
    assert "whole error" not in page
    (tmp_path / "runs/r1").mkdir()
    (tmp_path / "runs/r1/error.txt").write_text("Traceback")
    assert f"The whole error is in <code>{tmp_path / 'runs/r1/error.txt'}</code>." in render(facts(store, "r1"))


def test_a_run_that_stopped_before_a_fix_was_proven_says_so(start):
    loop = start({"b": 1}, [{}], max_usd=1)  # writing the fix uses up the whole limit
    assert loop.run() == "money limit"
    found = facts(loop.store, "r1")
    (attempt,) = found["promises"][0]["failed"][0]["attempts"]
    assert (found["steps"]["fix"], found["steps"]["revalidate"], attempt["state"]) == ("done", "skipped", "proposed")
    page = render(found)
    assert "The checks of the fix did not finish." in page and page.count("Only after a fix.") == 1
    assert "0 of 1 broken promise fixed." in page


def test_a_run_that_stopped_between_tests_says_how_far_it_came(start):
    store = start(turns=[{}]).store
    result(store, "a")
    store.update("runs", "r1", finished=time.time(), outcome="stopped: RuntimeError: database is gone")
    page = render(facts(store, "r1"))
    assert "1 of 5 tests ran. None failed." in page
    assert "promises: 2 not fully tested" in page and '<span class="tag kept">Not fully tested</span>' in page
    result(store, "b", 0)
    page = render(facts(store, "r1"))
    assert '<span class="tag broken">Broken</span>' in page and "The other tests run" not in page


@pytest.mark.parametrize(
    ("states", "split", "words"),
    [
        (("broken", "broken"), "2 with no fix yet", ["Broken", "Broken"]),
        (("unfinished", "broken"), "1 with an unfinished fix, 1 with no fix yet", ["Fix not finished", "Broken"]),
        (("fixed", "waiting"), "1 fixed, 1 not fully tested again", ["Not fully tested", "Fixed"]),
        (("fixed", "fixed"), "2 fixed", ["Fixed", "Fixed"]),
    ],
)
def test_a_run_that_was_stopped_claims_no_more_than_it_knows(start, states, split, words):
    loop = start({"b": 1, "c": 1}, [{}], passes=2)
    for name in "bc":  # both fail before the first fix, which repairs both
        result(loop.store, name, 0)
        loop.step()
    found = facts(loop.store, "r1")
    while tuple(p["state"] for p in found["promises"]) != states:
        assert not loop.info["finished"]
        loop.step()
        found = facts(loop.store, "r1")
    assert ("It passes so far, after the fix for another test." in render(found)) == ("waiting" in states)
    loop.store.end("r1", "interrupted")
    stopped = facts(loop.store, "r1")
    assert stopped["headline"] == [f"2 promises were broken: {split}. 2 tests failed."]
    assert re.findall(r'<div class="card"><span class="tag \w+">([^<]+)', render(stopped)) == words
    text = report(loop.store, "r1")
    assert re.findall(r"^## (.+?): ", text, re.M) == words
    assert ("\n  - Passes so far, after the fix for another test\n" in text) == ("waiting" in states)


def test_a_hidden_test_of_another_promise_has_not_run_on_the_fixed_code_yet(start, tmp_path):
    (tmp_path / "pack/hidden").mkdir(parents=True)
    late = {"desc": "Try z", "labels": ["late"], "steps": {}}
    (tmp_path / "pack/hidden/z.yml").write_text(yaml.safe_dump(late))
    rules = RULES | {"late": {"source": "person", "quote": "Come last."}}
    loop, seen = start({"x": 1, "z": 1}, [{}], rules=rules), []
    for name in "xz":
        result(loop.store, name, 0, purpose="search")
    while not loop.info["finished"]:
        loop.step()
        found = facts(loop.store, "r1")
        note = "Not run on the fixed code yet." in render(found)
        assert ("\n  - Not run on the fixed code yet\n" in report(loop.store, "r1")) == note
        seen.append((found["promises"][0]["state"], found["promises"][2]["state"], note))
    assert [now for now, _ in groupby(seen)] == [
        ("broken", "broken", False), ("unfinished", "broken", False), ("fixed", "waiting", True),
        ("fixed", "waiting", False), ("fixed", "fixed", False),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("usd", "said"),
    [
        (2, "a $2.00"),
        (8, "an $8.00"),
        (11, "an $11.00"),
        (80, "an $80.00"),
        (1000, "a $1000.00"),
        (18000, "an $18000.00"),
    ],
)
def test_a_limit_gets_the_article_that_is_spoken(start, usd, said):
    page = render(facts(start(turns=[{}], max_usd=usd).store, "r1"))
    assert page.count(f"of {said} limit") == 2 and "of an 8 hour limit" in page and "stops at" not in page


@pytest.mark.parametrize(
    ("seconds", "said"), [(20, "Finished in 20 seconds"), (60, "Finished in 1 minute"), (498, "Finished in 8 minutes")]
)
def test_a_run_shorter_than_a_minute_is_measured_in_seconds(start, seconds, said):
    store, now = start().store, time.time()
    store.update("runs", "r1", started=now - seconds, finished=now, outcome="settled")
    assert said in render(facts(store, "r1"))


def test_suggested_tests_wait_with_the_command_that_adds_them(start, tmp_path):
    loop = start({"b": 1}, [{}])
    loop.run()
    cases = [
        {"name": "rule--kept", "file": "rule--kept.yml", "desc": "Keeps it", "now": 0, "before": 0},
        {"name": "rule--new", "file": "rule--new.yml", "desc": "Breaks it", "now": 5, "before": 0},
        {"name": "rule--bad", "file": "rule--bad.yml", "problem": "the name is taken"},
    ]
    loop.store.add("suggestions", run_id="r1", bug_id=1, cases=cases)
    page = render(facts(loop.store, "r1"))
    assert "To add one, move it to" in page and "teruji profile accept" not in page
    (tmp_path / "promises").mkdir()
    found = facts(loop.store, "r1")
    assert [c["name"] for c in found["suggested"]] == ["rule--new", "rule--kept"] and found["unusable"] == 1
    assert found["steps"]["discover"] == "done"
    page = render(found)
    assert f"teruji profile accept {tmp_path} rule--new rule--kept" in page
    assert f"My Teruji profile is in {tmp_path}. Run `teruji profile guide`, and do the part" in page
    assert "The tests you leave out are put aside." in page and "1 suggested test could not be used." in page
    assert "Fails in 5 of 5 runs, and passed before the fixes of this run." in page


def test_text_from_an_app_or_a_model_is_never_part_of_the_page_itself(start, tmp_path):
    store = start(rules={"rule": {"source": EVIL, "quote": EVIL}, "calm": RULES["calm"]}).store
    (tmp_path / "pack/scenarios/b.yml").write_text(yaml.safe_dump({"desc": EVIL, "labels": ["rule"], "steps": {}}))
    wrong = [{"validator": "scenario", "step": EVIL, "message": EVIL}]
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    sent = {"step": EVIL, "race": False, "method": EVIL, "path": EVIL, "status": EVIL, "sent": None, "body": None}
    (evidence / "traffic.json").write_text(json.dumps([sent]))
    first = result(store, "b", 0, failures=wrong, evidence=str(evidence))
    bug = store.add("bugs", run_id="r1", head="h", scenario="b", rule="rule", result_id=first, label=EVIL, reason=EVIL)
    store.add(
        "attempts", bug_id=bug, fixer=1, round=1, state=EVIL, head=EVIL, summary=f"`{EVIL}`", reason=EVIL, lines=2
    )
    (tmp_path / "runs/r1/attempts/1-1/round1").mkdir(parents=True)
    (tmp_path / "runs/r1/attempts/1-1/round1/change.diff").write_text(f"+{EVIL}\n-{EVIL}\n@@ {EVIL}\n {EVIL}\n")
    store.add("costs", run_id="r1", bug_id=bug, role=EVIL, model=EVIL, usd=1, turns=1)
    store.add("suggestions", run_id="r1", bug_id=bug, cases=[{"name": EVIL, "desc": EVIL, "now": 0, "before": 0}])
    store.update("runs", "r1", repo=EVIL, base=EVIL, finished=time.time(), outcome=f"stopped: {EVIL}")
    page = render(facts(store, "r1"))

    class Seen(HTMLParser):
        tags, attributes, links = set(), set(), set()

        def handle_starttag(self, tag, attrs):
            self.tags.add(tag)
            self.attributes |= {name for name, _ in attrs}
            self.links |= {value for name, value in attrs if name == "href"}

    seen = Seen()
    seen.feed(page)
    assert seen.tags <= TAGS and seen.attributes <= ATTRIBUTES, (seen.tags - TAGS, seen.attributes - ATTRIBUTES)
    assert all(link.startswith("#") for link in seen.links)
    assert page.count(escape(EVIL.replace("\u202e", r"\u202e"))) >= 19 and "<img" not in page
    assert page.count(escape(EVIL.replace("\u202e", "<U+202E>"))) == 4  # each line of the change
    assert "\u202e" not in page


def test_requests_are_listed_without_what_was_sent_and_never_for_a_hidden_test(start, tmp_path):
    loop = start({"b": 1, "x": 1})
    loop.run()
    login = {"step": "login", "race": False, "method": "POST", "path": "/api/login", "token": "s3cret",
             "sent": {"password": "s3cret"}, "status": 200, "body": {"token": "s3cret"}, "changed": []}  # fmt: skip
    proof = {**login, "step": "proof", "method": "GET", "path": "/api/drafts/1"}
    for bug in loop.store.rows("select * from bugs"):
        folder = tmp_path / f"evidence-{bug['scenario']}"
        folder.mkdir()
        (folder / "traffic.json").write_text(json.dumps([login, proof]))
        loop.store.update("results", bug["result_id"], evidence=str(folder))
    found = facts(loop.store, "r1")
    shown, hidden = found["promises"][0]["failed"]
    assert shown["requests"] == [
        {"step": "login", "method": "POST", "path": "/api/login", "status": 200, "failed": False},
        {"step": "proof", "method": "GET", "path": "/api/drafts/1", "status": 200, "failed": True},
    ]
    assert (hidden["test"], hidden["hidden"], hidden["desc"], hidden["requests"]) == ("x", True, None, [])
    page = render(found)
    assert "s3cret" not in page + json.dumps(found) and "Try x" not in page
    assert page.count("/api/drafts/1") == 1 and "Try b" in page
    warning = escape("Don't give this folder to an agent that writes a fix, because it shows the hidden test. ")
    warning += "Give it only the promise."
    assert page.count(warning) == 1 and f"evidence-x</code> {warning}</p>" in page


def test_without_its_profile_a_run_still_shows_what_broke(start, tmp_path):
    loop = start({"b": 1})
    loop.run()
    shutil.rmtree(tmp_path / "pack")
    found = facts(loop.store, "r1")
    assert [(p["id"], p["quote"], p["state"]) for p in found["promises"]] == [("rule", None, "broken")]
    assert "<h3>rule</h3>" in render(found)


def test_the_page_loads_nothing_and_runs_only_its_own_script(start):
    page = render(facts(start().store, "r1"))
    policy = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', page)[1]
    assert policy.startswith("default-src 'none'; ")
    for kind in ("style", "script"):
        (text,) = re.findall(rf"<{kind}>(.*?)</{kind}>", page, re.S)
        assert f"{kind}-src 'sha256-{b64encode(sha256(text.encode()).digest()).decode()}'" in policy


def test_a_run_keeps_its_page_current(start, tmp_path):
    store, folder = start().store, tmp_path / "runs/r1"
    page = folder / "report.html"
    with keeping(store.folder, "r1", folder, every=0.01):
        assert "0 of 5 tests have run" in page.read_text()
        result(store, "a")
        end = time.time() + 60
        while "1 of 5 tests have run" not in page.read_text():
            assert time.time() < end
            time.sleep(0.01)
    assert [p.name for p in folder.iterdir()] == ["report.html"]


def test_a_stop_before_the_first_page_is_there_ends_the_run_with_a_page_and_a_report(tmp_path, monkeypatch, capsys):
    """That page takes most of a second, because it reads the whole profile."""
    stops = [KeyboardInterrupt(signal.SIGTERM)]

    def stopped_at_first(store, run_id):
        if stops:
            raise stops.pop()
        return facts(store, run_id)

    monkeypatch.setattr("teruji.page.facts", stopped_at_first)
    monkeypatch.setattr(cli, "CACHE", tmp_path)
    monkeypatch.setattr(cli, "ready", MagicMock())
    monkeypatch.setattr(cli, "run_pack", MagicMock())
    monkeypatch.setattr(sys, "argv", ["teruji", "try"])
    assert cli.main() == 143 and not cli.run_pack.called
    (report,) = (tmp_path / "try").glob("*/*/report.md")
    assert report.read_text() in capsys.readouterr().out
    assert "The run was stopped before it was done." in report.with_name("report.html").read_text()
    run = Store(report.parent.parent).row("select * from runs")
    assert (run["outcome"], run["pid"]) == ("interrupted", None)


@pytest.mark.parametrize(("given", "limit"), [([], 2), (["--max-usd", "0.5"], 0.5)])
def test_the_same_command_with_fix_after_a_try_stops_where_the_page_says(tmp_path, monkeypatch, given, limit):
    monkeypatch.setattr(cli, "CACHE", tmp_path)
    monkeypatch.setattr("teruji.report.CACHE", tmp_path)
    monkeypatch.setattr(cli, "ready", MagicMock())
    monkeypatch.setattr(cli, "run_pack", MagicMock())
    monkeypatch.setattr(sys, "argv", ["teruji", "try", *given])
    cli.main()
    (runs,) = (tmp_path / "try").iterdir()
    found = fix_with(Store(runs).row("select * from runs"), runs.resolve())
    assert found == {"command": None, "limit": limit}


@pytest.mark.parametrize(
    ("end", "said"),
    [
        (None, "Finished in"),
        (KeyboardInterrupt(), "The run was stopped before it was done."),
        (SetupError("Docker is gone"), "SetupError: Docker is gone"),
    ],
)
def test_try_names_a_page_that_is_there_and_ends_with_the_run(tmp_path, monkeypatch, capsys, end, said):
    def run_pack(store, run_id, *rest):
        named = capsys.readouterr().out.split("Follow it in a browser: ")[1].strip()
        assert named == Path(*(tmp_path / "try").glob("*/*/report.html")).resolve().as_uri()
        if end:
            raise end
        store.update("runs", run_id, finished=time.time(), outcome="settled")

    monkeypatch.setattr(cli, "CACHE", tmp_path)
    monkeypatch.setattr(cli, "ready", MagicMock())
    monkeypatch.setattr(cli, "run_pack", run_pack)
    monkeypatch.setattr(sys, "argv", ["teruji", "try"])
    cli.main()
    (page,) = (tmp_path / "try").glob("*/*/report.html")
    assert "<h1>app: run " in page.read_text() and said in page.read_text()
