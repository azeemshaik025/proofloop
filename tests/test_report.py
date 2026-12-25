import json
import os
import time
from pathlib import Path

import pytest

from teruji.loop import NO_FIXER
from teruji.report import exit_code, plain, report, suggested
from teruji.store import Store

FAILED = 'test failed on "A title".steps.proof: condition is not true\n\nCondition:\n'
SPEC = 'http request failed on "A title".steps.proof: openapi3 validation error: Error: '
ONE_FALSE = """  current.res.status == 422 && "limit" in current.res.body.errors
  │
  ├── current.res.status == 422 => false
  │   ├── current.res.status => 200
  │   └── 422
  └── "limit" in current.res.body.errors => [not evaluated]"""
ALONE = """  current.res.status == 204
  │
  ├── current.res.status => 403
  └── 204"""
SECOND = """  current.res.status == 200 && map(current.res.body.articles, {.title}) == ["Three", "Two"]
  │
  ├── current.res.status == 200 => true
  │   ├── current.res.status => 200
  │   └── 200
  └── map(current.res.body.articles, .title) == ["Three", "Two"] => false
      ├── map(current.res.body.articles, .title) => []
      │   ├── current.res.body.articles => []
      │   └── .title => [not evaluated]
      └── ["Three", "Two"] => ["Three","Two"]"""
DIFFERENT = """  current.res.status == 200 && current.res.body.slug != steps.a.res.body.slug && current.res.body.x == 1
  │
  ├── current.res.status == 200 && current.res.body.slug != steps.a.res.body.slug => false
  │   ├── current.res.status == 200 => true
  │   │   ├── current.res.status => 200
  │   │   └── 200
  │   └── current.res.body.slug != steps.a.res.body.slug => false
  │       ├── current.res.body.slug => "hello"
  │       └── steps.a.res.body.slug => "hello"
  └── current.res.body.x == 1 => [not evaluated]"""
RACE = """  count(fromJSON(current.stdout).statuses, {# == 200}) == 1 && count(fromJSON(current.stdout).statuses, {# == 409}) == 7
  │
  ├── count(fromJSON(current.stdout).statuses, # == 200) == 1 => false
  │   ├── count(fromJSON(current.stdout).statuses, # == 200) => 5
  │   │   ├── fromJSON(current.stdout).statuses => [200,200,200,200,200,409,409,409]
  │   │   └── # == 200 => [not evaluated]
  │   └── 1
  └── count(fromJSON(current.stdout).statuses, # == 409) == 7 => [not evaluated]"""  # noqa: E501
EITHER = """  current.res.status == 200 || current.res.status == 201
  │
  ├── current.res.status == 200 => false
  │   ├── current.res.status => 500
  │   └── 200
  └── current.res.status == 201 => false"""


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (FAILED + ONE_FALSE, "status should be 422, but is 200"),
        (FAILED + ALONE, "status should be 204, but is 403"),
        (FAILED + SECOND, 'the title values in body.articles should be ["Three","Two"], but are []'),
        (FAILED + DIFFERENT, 'body.slug should not be "hello"'),
        (FAILED + RACE, "the number of 200 answers should be 1, but is 5"),
        # Either could be the wrong one, so no value is guessed
        (FAILED + EITHER, 'test failed on "A title".steps.proof: condition is not true'),
        (
            SPEC + "200 response body for '/x' failed to validate schema, Reason: It does not match, "
            "Validation Errors: [Reason: minLength: got 0, want 1, FieldPath: $.article.tagList[0]], Line: 3",
            "the answer does not match the OpenAPI file: minLength: got 0, want 1 at $.article.tagList[0]",
        ),
        (
            SPEC + "PUT operation request response code '418' does not exist, Reason: The response code is unknown",
            "PUT returned 418, which the OpenAPI file does not list",
        ),
        ("PUT /a was rejected with 422 but changed notes", "PUT /a was rejected with 422 but changed notes"),
        ("something new\nwith more lines", "something new"),
    ],
)
def test_a_failure_in_plain_words(message, expected):
    assert plain(json.dumps([{"validator": "scenario", "message": message}])) == expected


def test_a_crash_is_named_by_its_request():
    spec = SPEC + "PUT operation request response code '500' does not exist, Reason: unknown"
    found = [{"message": spec}, {"message": "PUT /api/user returned 500"}, {"message": "the log has `Traceback`"}]
    assert plain(json.dumps(found)) == "PUT /api/user returned 500"


@pytest.fixture
def run(tmp_path):
    (tmp_path / "rules.yaml").write_text(
        "private: {source: docs/api.md, quote: 'Only its author\n  can see a draft.'}\n"
        "polite: {source: person, quote: Always say thanks.}\n"
    )
    store = Store(tmp_path / "runs")
    store.start_run("r1", str(tmp_path), "repo", "h1", {})
    store.update("runs", "r1", finished=store.row("select started from runs")["started"] + 120, outcome="settled")

    def bug(scenario, rule, purpose="clean", **values):
        result = store.add("results", run_id="r1", head="h1", scenario=scenario, purpose=purpose, passed=0, seconds=1,
                           failures=[{"message": FAILED + ONE_FALSE}], evidence=f"runs/{scenario}")  # fmt: skip
        values = {"state": "parked", "reason": NO_FIXER, "label": "always", "failure_rate": 1, **values}
        return store.add("bugs", run_id="r1", head="h1", scenario=scenario, rule=rule, result_id=result, **values)

    def passed(*scenarios):
        for name in scenarios:
            store.add("results", run_id="r1", head="h1", scenario=name, purpose="clean", passed=1, seconds=1,
                      failures=[], evidence="")  # fmt: skip

    return store, bug, passed


def test_failed_tests_stand_under_the_promise_that_they_break(run):
    store, bug, _ = run
    bug("private--visitor", "private")
    bug("private--list", "private", purpose="search")
    bug("polite--hello", "polite", label="sometimes", failure_rate=0.4)
    store.update("runs", "r1", fix=0)
    text = report(store, "r1")
    assert text.startswith(
        "# Run r1\n\n2 promises are broken. 3 tests failed. This run only looked for bugs, so nothing was fixed.\n"
        "One mistake in the code can make several tests fail.\n"
    )
    assert (
        "## Not fixed: Only its author can see a draft.\n\nFrom docs/api.md (private). 2 tests failed.\n\n"
        "- private--visitor: status should be 422, but is 200\n  - Evidence: runs/private--visitor\n"
        "- private--list (hidden test, last search): status should be 422, but is 200\n"
    ) in text
    assert "## Not fixed: Always say thanks.\n\nIn your own words (polite). 1 test failed.\n" in text
    assert "  - Fails in 40% of its runs\n" in text
    assert NO_FIXER not in text and "parked" not in text and "bug" not in text.split("## ", 1)[1]


def test_a_promise_is_fixed_only_when_all_its_bugs_are(run):
    store, bug, _ = run
    bug("polite--hello", "polite", state="merged", reason=None)
    bug("private--visitor", "private", state="merged", reason=None)
    left = bug("private--list", "private", reason="no fix survived")
    store.add("attempts", bug_id=left, fixer=1, round=1, state="rejected", reason="hidden test x fails")
    store.add("costs", run_id="r1", bug_id=left, role="fixer", model="m", usd=0.5)
    text = report(store, "r1")
    assert "\n2 promises were broken: 1 fixed, 1 not fixed. 3 tests failed.\n" in text
    assert "One mistake" not in text
    assert text.index("## Not fixed: Only its author") < text.index("## Fixed: Always say thanks.")
    assert "  - Not fixed: no fix survived\n  - Cost: $0.50\n  - Attempt 1.1: rejected. hidden test x fails\n" in text


def test_a_run_that_was_cut_off_says_what_is_open(run):
    store, bug, passed = run
    left = bug("polite--hello", "polite", state="open", reason=None, label=None)
    passed("polite--hello")  # it does not fail every time
    store.update("runs", "r1", outcome="money limit")
    text = report(store, "r1")
    assert "\n1 promise was broken: 1 with no fix yet. 1 test failed.\n" in text
    assert "Outcome: money limit." in text
    assert f"To continue, use `teruji --state {store.folder} run --resume r1 --max-usd` and a higher number." in text
    assert "## Broken: Always say thanks." in text and "  - Not confirmed yet\n" in text
    store.add("attempts", bug_id=left, fixer=1, round=1)  # now there is a fix to finish
    text = report(store, "r1")
    assert "\n1 promise was broken: 1 with an unfinished fix. 1 test failed.\n" in text
    assert "## Fix not finished: Always say thanks." in text
    store.update("runs", "r1", fix=0)  # a run that only looks has no fix to finish
    text = report(store, "r1")
    assert "\n1 promise is broken. 1 test failed. This run only looked for bugs, " in text
    assert "## Not fixed: Always say thanks." in text


def test_the_default_folder_is_not_named_in_the_command_that_continues(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("state").mkdir()
    store = Store("state")
    store.start_run("r1", "pack", "repo", "h1", {})
    store.update("runs", "r1", finished=time.time(), outcome="time limit")
    assert "To continue, use `teruji run --resume r1 --max-hours` and a higher number." in report(store, "r1")


def test_nothing_found(run):
    store, _, passed = run
    passed("a", "b", "b")
    assert "\nAll 2 tests passed.\n" in report(store, "r1") and " in 2 minutes, $0.00." in report(store, "r1")
    store.update("runs", "r1", finished=store.row("select started from runs")["started"] + 70)
    assert " in 1 minute, $0.00." in report(store, "r1")
    store.update("runs", "r1", outcome="time limit")
    assert "\n2 tests ran and none failed, but the run did not finish.\n" in report(store, "r1")


def test_a_failure_that_the_run_had_no_time_to_confirm_is_not_hidden(run):
    store, _, passed = run
    passed("a")
    store.add("results", run_id="r1", head="h1", scenario="b", purpose="clean", passed=0, seconds=1, failures=[],
              evidence="")  # fmt: skip
    store.update("runs", "r1", outcome="time limit")
    assert "\n2 tests ran and 1 failed, but the run ended before it could be confirmed.\n" in report(store, "r1")


def test_a_run_that_stopped_says_why_below_and_how_to_go_on(run):
    store, _, _ = run
    why = "The app did not answer GET /health on port 8000 within 60 seconds. Its output:\nlistening on 9000\nready"
    store.update("runs", "r1", outcome=f"stopped: {why}")
    text = report(store, "r1")
    assert text.startswith("# Run r1\n\nNo test ran.\n\nOutcome: stopped. 0 runs of 0 tests in 2 minutes, $0.00.\n")
    assert "\n## Why it stopped\n\nThe app did not answer GET /health on port 8000 within 60 seconds. " in text
    assert "Its output:\n\n    listening on 9000\n    ready\n\nWhen that is repaired, " in text
    assert f"When that is repaired, `teruji --state {store.folder} run --resume r1` continues from here. " in text
    assert text.endswith("If the repair changed your app, start a new run instead.\n")
    assert "whole error" not in text
    (store.folder / "r1").mkdir()
    (store.folder / "r1/error.txt").write_text("Traceback")
    assert f"\nThe whole error is in {store.folder / 'r1/error.txt'}\n" in report(store, "r1")


def test_a_run_that_nothing_works_on_was_interrupted(run):
    store, _, passed = run
    passed("a")
    store.update("runs", "r1", outcome=None, finished=None, pid=os.getpid())
    assert "\nOutcome: still running. 1 runs of 1 tests in 0 minutes, $0.00.\n" in report(store, "r1")
    store.update("runs", "r1", pid=None)
    text = report(store, "r1")
    assert "\n1 test ran and none failed, but the run did not finish.\n" in text
    again = f"teruji --state {store.folder} run --resume r1"
    assert f"\nOutcome: interrupted. 1 runs of 1 tests in 0 minutes, $0.00. To continue, use `{again}`.\n" in text


def test_the_exit_code_is_0_only_when_a_run_finished_and_every_test_passed(run):
    store, bug, passed = run

    def check(outcome, expected):
        store.update("runs", "r1", outcome=outcome)
        assert exit_code(store, "r1") == expected, outcome

    check("settled", 2)  # nothing was tested
    passed("a")
    for outcome, expected in (("settled", 0), ("money limit", 2), ("stopped: SetupError: gone", 2), (None, 2)):
        check(outcome, expected)
    bug("polite--hello", "polite", state="merged", reason=None)
    for outcome in ("settled", "time limit", "interrupted"):
        check(outcome, 1)


def test_without_the_pack_the_name_of_the_rule_stands_for_the_promise(run, tmp_path):
    store, bug, _ = run
    bug("private--visitor", "private")
    (tmp_path / "rules.yaml").unlink()
    assert "## Not fixed: private\n\n1 test failed.\n" in report(store, "r1")


def test_the_report_says_how_to_accept_a_test(tmp_path):
    case = {"name": "rule--new", "file": "rule--new.yml", "desc": "Try", "now": 0, "before": 0}
    assert f"teruji approve {tmp_path / 'pack'} --source" in "\n".join(suggested([case], tmp_path / "pack"))
    (tmp_path / "promises").mkdir()
    text = "\n".join(suggested([case], tmp_path / "pack"))
    assert f"teruji profile accept {tmp_path}" in text and "such as rule--new" in text and "approve" not in text
