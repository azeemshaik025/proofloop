import io
import json
import os
import re
import shlex
import shutil
import time
import tracemalloc
from contextlib import nullcontext, suppress
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from teruji import cli
from teruji.cli import main
from teruji.pack import Pack, PackError
from teruji.profile import check, guide
from teruji.profile.check import accept, answer, check_profile, later, promise, sections, sentences
from teruji.repo import Repo
from teruji.store import Store, StoreError

STEPS = {"proof": {"req": {"/a": {"get": {"body": None}}}, "test": "current.res.status in [200, 403, 404]"}}
DOCS = "# Shop\n\nHello.\n\n## Orders\n\nAn order has a price.\n\n## Refunds\n\nA refund needs a reason.\n"
SPEC = "openapi: 3.0.0\npaths: {/a: {get: {}}}"
# What a failed test shows, as `Kit.describe` writes it, with the words of runn 1.12.0
SENT = 'http request failed on "x".steps.proof: openapi3 validation error: Error: '
LOGIN = '- POST /api/login {"email": "a@example.com"} -> 200 {"token": "t"}'
NOT_LISTED = (
    f"- api spec: {SENT}POST operation request response code '409' does not exist, Reason: The response code '409' "
    "of the POST request submitted has not been defined, it's an unknown type, Line: 8, Column: 7\n\n"
    f'The last requests:\n{LOGIN}\n- POST /api/orders/7/refunds?force=1 {{"reason": ""}} -> 409 {{"message": "Twice."}}'
)
OTHER_BODY = (
    f"- api spec: {SENT}200 response body for '/api/orders' failed to validate schema, Reason: The response body for "
    "status code '200' is defined as an object. However, it does not meet the schema requirements of the "
    "specification, Validation Errors: [Reason: got string, want integer, FieldPath: $.id Reason: additional "
    "properties 'extra' not allowed], Line: 14, Column: 17\n\n"
    f'The last requests:\n{LOGIN}\n- GET /api/orders -> 200 {{"id": "seven", "extra": true}}'
)
NO_PATH = (
    f"- api spec: {SENT}GET Path '/api/users/1b4e28ba-2fa1-11d2-883f-0016d3cca427' not found, Reason: The GET "
    "request contains a path of '/api/users/1b4e28ba-2fa1-11d2-883f-0016d3cca427' however that path, or the GET "
    "method for that path does not exist in the specification\n\n"
    f'The last requests:\n{LOGIN}\n- GET /api/users/1b4e28ba-2fa1-11d2-883f-0016d3cca427 -> 200 {{"name": "Bob"}}'
)
SERVER_ERROR = NOT_LISTED.replace("409", "500")
WROTE = "POST /api/login was rejected with 401 but changed users"


def write(folder, name, quote, expect="404", steps=STEPS, source="docs.md"):
    tests = {n: {"desc": "x", "expect": expect, **({"steps": steps} if steps else {})} for n in ("one", "two", "three")}
    data = {"source": source, "quote": quote, "tests": {"one": tests.pop("one")}, "hidden": tests}
    (folder / f"promises/{name}.yml").write_text(yaml.safe_dump(data))


@pytest.fixture(autouse=True)
def fetched(monkeypatch):
    """A check fetches runn. These tests must never do that."""
    calls = []
    monkeypatch.setattr(check, "ready", calls.append)
    return calls


@pytest.fixture
def commit(repo, tmp_path):
    """Commits files of the project."""

    def commit(**files):
        for name, text in files.items():
            (tmp_path / "src" / name.replace("__", ".")).write_text(text)
        repo.set_branch("main", repo.commit("main", tmp_path / "src", "Change"))

    commit(
        package__json='{"dependencies": {"express": "1", "pg": "8"}}', Dockerfile="FROM node",
        openapi__yml=SPEC, docs__md=DOCS,
    )  # fmt: skip
    return commit


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "shop"
    (folder / "promises").mkdir(parents=True)
    app = {"port": 1, "health": "/", "openapi": "openapi.yml", "migrate": "x", "env": {}, "source": ["app"]}
    (folder / "app.yaml").write_text(yaml.safe_dump({"format": 1, "kind": "api-backend", **app, "docs": ["docs.md"]}))
    write(folder, "price", "An order has a price.")
    write(folder, "reason", "A refund needs a reason.")
    return folder


def say_in_app(folder, **keys):
    """Changes what app.yaml says. None takes a key out."""
    path = folder / "app.yaml"
    app = {**yaml.safe_load(path.read_text()), **keys}
    path.write_text(yaml.safe_dump({k: v for k, v in app.items() if v is not None}))


@pytest.fixture
def app(monkeypatch):
    """What the app would do: which rules it breaks and how, and what is wrong with the profile.

    `api` holds what the project's API file describes otherwise, by rule or test. `writes` holds what the kit says
    about a refused request that changes data, by rule or test. `tries` says which API file each try used: theirs, or
    the one that judges nothing.
    """
    state = {"breaks": [], "crashes": [], "api": {}, "writes": {}, "must": "", "tries": []}

    def examine(kit_for, out, source, settled, *rest):
        pack = Pack(out)
        assert pack.guesses(source) == []
        theirs = "any answer" not in (out / pack.app["openapi"]).read_text()
        state["tries"].append("theirs" if theirs else "blind")
        broken = {}
        for s in (*pack.scenarios, *pack.hidden):
            crashed, said = s.id in state["crashes"], state["writes"].get(s.rule) or state["writes"].get(s.id)
            changed = f"- side effects: {said}\n\nThe last requests:\n{LOGIN}" if said else ""
            if {s.rule, s.id} & {*state["breaks"]}:
                kinds = ["crash" if crashed else "scenario"] + ["side effects"] * bool(said)
                broken[s.id] = {"shown": f"404\n{changed}".strip(), "crashed": crashed, "validators": kinds}
            elif theirs and (shown := state["api"].get(s.rule) or state["api"].get(s.id)):
                broken[s.id] = {"shown": shown, "crashed": False, "validators": ["api spec"]}
            elif said:
                broken[s.id] = {"shown": changed, "crashed": False, "validators": ["side effects"]}
        return state["must"], broken

    monkeypatch.setattr(check, "examine", examine)
    return state


def test_a_profile_that_agrees_with_the_app_is_locked(repo, commit, folder, app):
    done = check_profile(folder, repo)
    assert done.ready and (done.promises, done.tests) == (2, 6)
    assert done.unquoted == {"docs.md: Shop": ["Hello."]} and done.changed == []
    assert not (folder / "runs").exists()  # only a run makes it
    Pack(folder / "pack").require_lock()


def test_what_changed_in_a_profile_after_its_check_is_named(repo, commit, folder, app):
    assert check.changed(folder) == []
    assert check_profile(folder, repo).ready and check.changed(folder) == []
    write(folder, "price", "An order has a price.", expect="200")
    (folder / "promises/reason.yml").unlink()
    (folder / "repo.md").write_text("A shop.")
    assert check.changed(folder) == ["promises/price.yml", "promises/reason.yml", "repo.md"]
    write(folder, "reason", "A refund needs a reason.")
    assert check_profile(folder, repo).ready and check.changed(folder) == []


def test_what_is_wrong_takes_the_lock_away(repo, commit, folder, app):
    check_profile(folder, repo)
    app["must"] = "The app does not start."
    assert not check_profile(folder, repo).ready
    with pytest.raises(PackError, match="not approved"):
        Pack(folder / "pack").require_lock()


def test_a_person_is_asked_only_where_docs_and_app_disagree(repo, commit, folder, app):
    app["breaks"] = ["reason"]
    done = check_profile(folder, repo)
    assert not done.ready and list(done.ask) == ["reason"] and len(done.ask["reason"]["shown"]) == 3
    answer(folder, "reason", "app", "Which is right? A or B", "A")
    done = check_profile(folder, repo)
    assert done.ready and done.app_is_wrong == ["reason"] and done.promises == 2


def test_a_rule_from_old_docs_is_left_out_until_the_docs_change(repo, commit, folder, app):
    app["breaks"] = ["reason"]
    answer(folder, "reason", "docs", "Which is right? A or B", "B")
    done = check_profile(folder, repo)
    assert done.ready and done.left_out == ["reason"] and done.promises == 1
    commit(docs__md=DOCS.replace("needs a reason", "needs nothing"))
    done = check_profile(folder, repo)
    assert "not in their source" in done.must and "reason" in done.must and done.changed == ["docs.md: Refunds"]


def test_a_changed_test_is_asked_about_again(repo, commit, folder, app):
    app["breaks"] = ["reason"]
    answer(folder, "reason", "app", "Which is right? A or B", "A")
    write(folder, "reason", "A refund needs a reason.", expect="403")
    assert list(check_profile(folder, repo).ask) == ["reason"]


def test_an_answer_needs_a_promise(folder):
    with pytest.raises(PackError, match="there is no promise nothing"):
        answer(folder, "nothing", "app", "x", "A")


def test_a_page_that_does_not_exist_is_named(repo, commit, folder, app):
    write(folder, "price", "x", source="../secret.md")
    with pytest.raises(PackError, match="../secret.md is not a file in the repository"):
        check_profile(folder, repo)


def test_the_docs_come_before_the_app(repo, commit, folder, app, monkeypatch):
    monkeypatch.setattr(check, "examine", lambda *_: pytest.fail("the app must not run yet"))
    write(folder, "price", "An order has a price.", steps=None)
    write(folder, "reason", "A refund needs a cause.", steps=None)
    done = check_profile(folder, repo)
    assert "- reason" in done.must and "price" not in done.must and done.waiting == 6
    assert done.unquoted == {"docs.md: Shop": ["Hello."], "docs.md: Refunds": ["A refund needs a reason."]}
    write(folder, "reason", "A refund needs a reason.", steps=None)
    done = check_profile(folder, repo)
    assert not done.ready and done.must == "" and done.unquoted == {"docs.md: Shop": ["Hello."]}


def test_a_test_that_expects_something_else_after_the_code_was_read_is_named(repo, commit, folder, app):
    for name, quote in (("price", "An order has a price."), ("reason", "A refund needs a reason.")):
        write(folder, name, quote, steps=None)
    check_profile(folder, repo)
    write(folder, "price", "An order has a price.")
    write(folder, "reason", "A refund needs a reason.", expect="200")
    assert sorted(check_profile(folder, repo).moved)[0] == "reason: one: was `404`, now `200`"
    (folder / "promises/price.yml").rename(folder / "promises/cost.yml")
    assert "price: one: was `404`, now gone" in check_profile(folder, repo).moved


def test_a_proof_checks_the_status_that_its_test_expects(repo, commit, folder, app):
    steps = {"proof": {**STEPS["proof"], "test": "current.res.status == 200"}}
    write(folder, "price", "An order has a price.", expect="404, for a name of 150 characters", steps=steps)
    must = check_profile(folder, repo).must
    assert "- price: one: 404" in must and "150" not in must and "reason" not in must
    write(folder, "price", "An order has a price.", expect="200, not 404", steps=steps)
    assert check_profile(folder, repo).ready


def test_only_the_chosen_part_of_a_page_counts(repo, commit, folder, app):
    path = folder / "app.yaml"
    text = path.read_text()
    path.write_text(text.replace("docs.md", "'docs.md: Orders'"))
    (folder / "promises/reason.yml").unlink()
    assert check_profile(folder, repo).unquoted == {}
    path.write_text(text.replace("docs.md", "'docs.md: Order'"))
    with pytest.raises(PackError, match="has no part `Order`, only Shop, Orders, Refunds"):
        check_profile(folder, repo)


@pytest.mark.parametrize(
    ("text", "rst"),
    [
        ("Hi.\n\n# One\n\nFirst.\n\n## Two ##\nSecond\nline.\n\n## Two\n\nThird.", False),
        ("Hi.\n\nOne\n===\n\nFirst.\n\nTwo\n---\nSecond\nline.\n\nTwo\n---\n\nThird.", False),
        ("Hi.\n\nOne\n===\n\nFirst.\n\nTwo\n~~~~\nSecond\nline.\n\nTwo\n~~~~\n\nThird.", True),
    ],
)
def test_reads_the_parts_of_a_page(text, rst):
    expected = {"the beginning": "Hi.", "One": "First.", "Two": "Second\nline.", "Two (2)": "Third."}
    assert sections(text, rst) == expected


CODE = [
    '```json\n{\n  "id": 7\n}\n```',
    "```shell\ncurl -X POST http://localhost:8000/api/orders/7/cancel\n```",
    "~~~python\n# Cancel it\ncancel(7)\n~~~",
    "  ```\n  # in a list\n  ```",
    "````md\n```sh\n# inside\n```\n````",
]


@pytest.mark.parametrize("code", CODE)
def test_a_line_of_code_is_no_heading_and_says_nothing(code):
    text = f"## Orders\n\nAn order can be cancelled.\n\n{code}\n\nA cancelled order cannot be paid."
    assert list(sections(text)) == ["Orders"]
    assert sentences(sections(text)["Orders"]) == ["An order can be cancelled.", "A cancelled order cannot be paid."]


def test_the_settings_at_the_top_of_a_page_are_no_heading():
    text = "---\ntitle: Orders\ndescription: How orders work\n---\n\nAn order has a price.\n\n# Orders\n\nMore."
    assert sections(text) == {"the beginning": "An order has a price.", "Orders": "More."}


def test_only_reStructuredText_underlines_with_other_signs():
    text = "Orders\n~~~~~~\n\nAn order has a price.\n\nRefunds\n*******\n\nA refund needs a reason."
    assert list(sections(text, rst=True)) == ["Orders", "Refunds"]
    assert list(sections(text)) == ["the beginning"]


PAGE = """# Shop

Hello.

## Orders

An order has a price.

### Cancelling

A shipped order cannot be cancelled.

#### Refunds

A refund needs a reason.

### Paying

An order is paid once.

## Users

A user has a name.
"""
RST_PAGE = """Shop
####

Hello.

Orders
======

An order has a price.

Cancelling
----------

A shipped order cannot be cancelled.

Users
=====

A user has a name.
"""


@pytest.mark.parametrize(
    ("text", "rst", "under", "names"),
    [
        (PAGE, False, "Orders", ["Orders", "Cancelling", "Refunds", "Paying"]),
        (PAGE, False, "Cancelling", ["Cancelling", "Refunds"]),
        (PAGE, False, "Users", ["Users"]),
        (PAGE, False, "Shop", ["Shop", "Orders", "Cancelling", "Refunds", "Paying", "Users"]),
        (RST_PAGE, True, "Orders", ["Orders", "Cancelling"]),
        (RST_PAGE, True, "Shop", ["Shop", "Orders", "Cancelling", "Users"]),
    ],
)
def test_a_part_has_the_parts_below_it(text, rst, under, names):
    assert list(sections(text, rst, under)) == names


def test_a_chosen_part_is_read_with_the_parts_below_it(repo, commit, folder, app):
    commit(docs__md=PAGE)
    say_in_app(folder, docs=["docs.md: Orders"])
    write(folder, "reason", "A refund needs a reason.")
    assert check_profile(folder, repo).unquoted == {
        "docs.md: Cancelling": ["A shipped order cannot be cancelled."],
        "docs.md: Paying": ["An order is paid once."],
    }


def test_reads_what_a_part_says():
    body = "One. Two is\nlong, e.g. this.\n\n- `x` is 1.\n- Last\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n```sh\nrun\n```"
    assert sentences(body) == ["One.", "Two is long, e.g. this.", "`x` is 1.", "Last", "| A | B |", "| 1 | 2 |"]
    assert sentences("One.\n\n______\n\n***\n\n=====\n\nTwo.") == ["One.", "Two."]


RST_BODY = """.. _records-post:

Records belong to a collection. Use it like this::

    POST /records HTTP/1.1

    {"data": {}}

.. http:post:: /buckets/(bucket_id)/records

    :synopsis: Store a record in the collection.

    **Requires authentication**

    .. sourcecode:: bash

        $ echo '{"data": {"foo": "bar"}}' | http post http://localhost:8888/v1/records

    .. code-block:: http
        :linenos:

        HTTP/1.1 201 Created

    A record that exists is not created again.

.. note:: A record is kept for 30 days.

.. include:: _status-post-list.rst

The last line.
"""


def test_code_and_directives_of_reStructuredText_say_nothing():
    assert sentences(RST_BODY, rst=True) == [
        "Records belong to a collection.",
        "Use it like this:",
        ":synopsis: Store a record in the collection.",
        "**Requires authentication**",
        "A record that exists is not created again.",
        "A record is kept for 30 days.",
        "The last line.",
    ]


TABLE = """On each kind of object the set of permissions can be:

+------------+-----------------------------------------+
| Permission | Description                             |
+============+=========================================+
| **read**   | Any listed principal can read           |
|            | the object.                             |
+------------+-----------------------------------------+
| **write**  | Any listed principal can write          |
|            | the object.                             |
+------------+-----------------------------------------+

#. Optional headers are not supported. Only the type is checked.

#. Several schemas for one endpoint are not supported.
"""


def test_a_table_of_reStructuredText_says_one_thing_in_each_row():
    assert sentences(TABLE, rst=True) == [
        "On each kind of object the set of permissions can be:",
        "| Permission | Description |",
        "| **read** | Any listed principal can read | | | the object. |",
        "| **write** | Any listed principal can write | | | the object. |",
        "Optional headers are not supported.",
        "Only the type is checked.",
        "Several schemas for one endpoint are not supported.",
    ]


@pytest.mark.parametrize(
    ("quotes", "left"),
    [
        (["returns 409"], ["Paying twice returns 409.", "Refunds need a reason."]),
        (["Paying twice returns 409."], ["Refunds need a reason."]),
        (["returns 409. Refunds need a reason."], []),
        (["Hello. Paying twice returns 409. Refunds need a reason. Bye."], []),
    ],
)
def test_a_short_quote_covers_only_its_own_words(quotes, left):
    body = "Paying twice returns 409. Refunds need a reason."
    if quotes == ["returns 409"]:
        body = body.replace("Paying twice", "Paying the same order twice")
        left = [s.replace("Paying twice", "Paying the same order twice") for s in left]
    assert sentences(body, quotes) == left


def test_a_promise_can_come_from_a_person(repo, commit, folder, app):
    write(folder, "today", "Refunds need  no reason.", source="person")
    assert "- today" in check_profile(folder, repo).must
    assert promise(folder, "Refunds need\n no reason.") == "Refunds need no reason."
    done = check_profile(folder, repo)
    assert done.ready and done.from_person == ["today"] and done.promises == 3


def test_an_answer_keeps_the_question(folder):
    answer(folder, "reason", "app", "Which is right?\nA. The docs.\nB. The app.", "A")
    kept = json.loads((folder / "answers.json").read_text())["reason"]
    assert (kept["verdict"], kept["said"]) == ("app", "A") and "B. The app." in kept["asked"]


def test_a_profile_belongs_to_one_project(repo, commit, folder, app, tmp_path):
    check_profile(folder, repo)
    other = Repo(shutil.copytree(repo.path, tmp_path / "other.git"))
    with pytest.raises(PackError, match="belongs to .*app.git.*If .*other.git is another project, give its profile"):
        check_profile(folder, other)
    Pack(folder / "pack").require_lock()
    assert check_profile(folder, other, moved_from=True).ready
    assert check_profile(folder, other).ready


def test_a_profile_that_it_cannot_read_keeps_its_lock(repo, commit, folder, app):
    check_profile(folder, repo)
    (folder / "promises").rename(folder / "rules")
    with pytest.raises(PackError, match="there are no files in promises/"):
        check_profile(folder, repo)
    Pack(folder / "pack").require_lock()


@pytest.mark.parametrize("docs", ["docs.md", "[docs.md: Orders]", "{docs.md: Orders}"])
def test_docs_without_quotes_are_explained(repo, commit, folder, app, docs):
    path = folder / "app.yaml"
    path.write_text(path.read_text().replace("docs:\n- docs.md\n", f"docs: {docs}\n"))
    with pytest.raises(PackError, match="with quotes around a part of a page"):
        check_profile(folder, repo)


@pytest.fixture
def rules(commit, folder, app):
    """Twelve promises, and the app breaks them all."""
    names = [f"rule{n}" for n in range(1, 13)]
    commit(docs__md="# Shop\n\n" + "\n\n".join(f"The app keeps {name}." for name in names))
    for old in ("price", "reason"):
        (folder / f"promises/{old}.yml").unlink()
    for name in names:
        write(folder, name, f"The app keeps {name}.")
    app["breaks"] = names
    return names


def say(folder, *names, verdict="app"):
    for name in names:
        answer(folder, name, verdict, "A or B?", "A")


def finish_run(state):
    state.mkdir(parents=True, exist_ok=True)
    store = Store(state)
    store.start_run(f"r{time.time()}", "pack", "repo", "base", {})
    store.db.execute("update runs set finished = ?", (time.time(),))


def test_a_person_answers_at_most_five_questions_before_a_run(repo, folder, rules):
    done = check_profile(folder, repo)
    assert len(done.ask) == 12 and done.room == 5
    say(folder, *rules[:5])
    with pytest.raises(PackError, match="5 questions.*teruji profile later .*rule6"):
        say(folder, "rule6")
    say(folder, "rule5", verdict="docs")
    later(folder, rules[5:])
    done = check_profile(folder, repo)
    assert done.ready and done.waits == sorted(rules[5:]) and done.app_is_wrong == rules[:4]
    finish_run(folder / "runs")
    done = check_profile(folder, repo)
    assert sorted(done.ask) == sorted(rules[5:]) and done.room == 5
    say(folder, "rule6")


def test_a_promise_that_was_put_aside_never_reaches_the_fixer(repo, folder, rules):
    say(folder, *rules[:5])
    check_profile(folder, repo)
    with pytest.raises(PackError, match="not approved"):  # nobody was asked about the others yet, so nothing runs
        Pack(folder / "pack").require_lock()
    suggest(folder, "rule6--more")
    accept(folder, ["rule6--more"])
    later(folder, rules[5:])
    assert check_profile(folder, repo).ready
    Pack(folder / "pack").require_lock()
    written = [p for p in (folder / "pack").rglob("*") if p.is_file()]
    seen = "\n".join(f"{p}\n{p.read_text()}" for p in written)
    assert "rule5" in seen and not [name for name in rules[5:] if name in seen]


def test_what_was_put_aside_is_asked_when_it_changes(repo, folder, rules):
    say(folder, *rules[:4])
    later(folder, rules[4:])
    assert check_profile(folder, repo).ready
    write(folder, "rule5", "The app keeps rule5.", expect="403")
    assert list(check_profile(folder, repo).ask) == ["rule5"]
    with pytest.raises(PackError, match="already answered.*rule1"):
        later(folder, ["rule1"])


def test_nobody_is_asked_twice_about_their_own_words(repo, commit, folder, app):
    promise(folder, "Nobody sees another customer's order.")
    write(folder, "wish", "Nobody sees another customer's order.", source="person")
    app["breaks"] = ["wish"]
    done = check_profile(folder, repo)
    assert done.ready and not done.ask and list(done.decided) == ["wish"] and len(done.decided["wish"]["shown"]) == 3
    assert "wish" in Pack(folder / "pack").rules


def test_a_server_error_is_a_bug_without_a_question(repo, commit, folder, app, monkeypatch, capsys):
    app["breaks"], app["crashes"] = ["reason", "price--two"], [f"reason--{n}" for n in ("one", "two", "three")]
    done = check_profile(folder, repo)
    assert done.crashed == ["reason"] and list(done.decided) == ["reason"] and list(done.ask) == ["price"]
    app["breaks"] = ["reason"]
    monkeypatch.setattr("sys.argv", ["teruji", "profile", "check", str(folder), "--repo", str(repo.path)])
    assert main() == 0
    text = capsys.readouterr().out
    assert "1 promise that the app breaks with a server error or no answer" in text and "a person confirmed" not in text


def test_server_errors_in_some_tests_leave_a_question_about_the_others(repo, commit, folder, app, monkeypatch, capsys):
    app["breaks"], app["crashes"] = ["reason"], ["reason--one", "reason--two"]
    done = check_profile(folder, repo)
    assert not done.crashed and [len(a["shown"]) for a in done.ask.values()] == [1]
    monkeypatch.setattr("sys.argv", ["teruji", "profile", "check", str(folder), "--repo", str(repo.path)])
    assert main() == 1
    assert "2 more tests of reason got a server error" in " ".join(capsys.readouterr().out.split())


def test_the_open_question_is_one_of_the_five(repo, commit, folder, app):
    path = folder / "app.yaml"
    path.write_text(path.read_text().replace("docs:\n- docs.md\n", "docs: []\n"))
    assert check_profile(folder, repo).room == 4
    finish_run(folder / "runs")
    assert check_profile(folder, repo).room == 5


def suggest(folder, *names):
    waiting = folder / "pack/discovered"
    waiting.mkdir(parents=True, exist_ok=True)
    for name in names:
        case = {"desc": f"Try {name}", "labels": [name.partition("--")[0]], "steps": STEPS}
        note = "# Suggested in run 1 after fixing reason--one. Fails in 3 of 3 runs, and failed before the fixes too.\n"
        (waiting / f"{name}.yml").write_text(note + yaml.safe_dump(case))


def test_an_accepted_test_stays_and_a_declined_one_is_not_shown_again(repo, commit, folder, app):
    check_profile(folder, repo)
    suggest(folder, "reason--more", "reason--other", "CHOOSE-A-RULE--x")
    done = check_profile(folder, repo)
    assert done.ready and done.tests == 6 and len(done.suggested) == 2
    assert "reason--more: Try reason--more." in done.suggested[0] and "Fails in 3 of 3 runs" in done.suggested[0]
    with pytest.raises(PackError, match="no suggested test reason--none"):
        accept(folder, ["reason--none"])
    accept(folder, ["reason--more"])
    app["breaks"] = ["reason--more"]
    for _ in range(2):
        done = check_profile(folder, repo)
        assert done.ready and done.tests == 7 and not done.suggested and list(done.decided) == ["reason"]
    assert "reason--more" in [s.id for s in Pack(folder / "pack").scenarios]
    assert (folder / "declined/reason--other.yml").is_file()


def test_runn_is_fetched_only_when_the_app_is_tried(repo, commit, folder, app, fetched):
    write(folder, "price", "An order has a price.", steps=None)
    check_profile(folder, repo)
    assert fetched == []
    write(folder, "price", "An order has a price.")
    check_profile(folder, repo, say=print)
    assert fetched == [print]


def test_the_check_says_what_to_ask_what_waits_and_how_to_start(repo, folder, rules, tmp_path, monkeypatch, capsys):
    folder = folder.rename(folder.with_name("my shop"))
    monkeypatch.chdir(tmp_path)

    def teruji(*args):
        monkeypatch.setattr("sys.argv", ["teruji", *args])
        code, text = main(), " ".join(capsys.readouterr().out.split())
        assert "Is that right?" not in text  # the profile knows the kind, so no check and no run asks for it
        return code, text

    def said(command, *args):
        return teruji("profile", command, str(folder), *map(str, args))

    def run_pack(store, run_id, pack, repo, work, *_):
        work.mkdir(exist_ok=True)
        store.add("results", run_id=run_id, head="h", scenario="a", purpose="clean", passed=1, seconds=1,
                  failures=[], evidence="")  # fmt: skip
        store.update("runs", run_id, finished=time.time(), outcome="settled")

    monkeypatch.setattr(cli, "run_pack", run_pack)
    monkeypatch.setattr(cli, "ready", lambda say: None)
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("a check or a run waits for an answer"))
    code, text = said("check", "--repo", repo.path)
    assert code == 1 and "ASK A PERSON about 5 of these 12 promises" in text
    assert "Put the other 7 aside" in text and f"teruji profile later '{folder}'" in text
    say(folder, *rules[:5])
    code, text = said("check", "--repo", repo.path)
    assert "ASK A PERSON" not in text and "Put these 7 promises aside" in text
    assert said("later", *rules[5:])[0] == 0
    code, text = said("check", "--repo", repo.path)
    assert code == 0 and "5 promises that the app breaks, as a person confirmed" in text
    assert "7 promises for the person to decide about after this run" in text and "rule12" in text
    pasted = guide.after_a_run(folder)
    assert pasted in text and f"My Teruji profile is in {folder}. Run `teruji profile guide`" in pasted
    assert '"After a run"' in pasted and "\n## After a run\n" in guide.steps()
    monkeypatch.setattr("teruji.agents.KEY_FILE", tmp_path / "missing")
    command = shlex.split(text[text.index("teruji run") : text.index("The reports are kept")])
    assert teruji(*command[1:])[0] == 0
    assert "ends with exit code 1 if a test failed" in text
    assert len(list((folder / "runs").glob("*/report.md"))) == 1 and not (tmp_path / "state").exists()
    assert "about 5 of these 7" in said("check", "--repo", repo.path)[1]


def test_a_new_run_waits_for_the_check_of_a_changed_profile(repo, commit, folder, app, monkeypatch, capsys):
    """A run tests what the last check wrote, so without this an edit after it would be left out without a word."""
    runs = []

    def run_pack(store, run_id, *_):
        runs.append(run_id)
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "run_pack", run_pack)
    monkeypatch.setattr(cli, "ready", lambda say: None)

    def teruji(*args):
        monkeypatch.setattr("sys.argv", ["teruji", *map(str, args)])
        return main(), capsys.readouterr().err

    new = ("run", "--profile", folder, "--repo", repo.path)
    check_profile(folder, repo)
    assert teruji(*new)[0] == 130 and len(runs) == 1
    (folder / "repo.md").write_text("The app sends no mail in its container.")
    assert teruji(*new) == (
        2,
        f"teruji: the profile in {folder} changed after its last check: repo.md. "
        "Your agent finishes it with `teruji profile check`\n",
    )
    assert len(runs) == 1
    # A run that was started before the edit goes on with what it tests
    assert teruji("--state", folder / "runs", "run", "--resume", runs[0])[0] == 130 and len(runs) == 2
    check_profile(folder, repo)
    assert teruji(*new)[0] == 130 and len(runs) == 3


def test_the_check_says_which_promises_nobody_has_read(repo, commit, folder, app, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["teruji", "profile", "check", str(folder), "--repo", str(repo.path)])
    assert main() == 0
    text = capsys.readouterr().out
    assert "2 promises straight from the docs" in text and "Nobody has read them yet" in text
    assert f"They are in {folder / 'promises'}\n" in text and "rules.yaml" not in text


def checked(folder, repo, monkeypatch, capsys):
    """What `teruji profile check` prints, with its exit code."""
    monkeypatch.setattr("sys.argv", ["teruji", "profile", "check", str(folder), "--repo", str(repo.path)])
    return main(), capsys.readouterr().out


def test_a_first_check_says_before_it_starts_that_it_can_take_minutes(repo, commit, folder, app, monkeypatch):
    printed, examine = io.BytesIO(), check.examine
    line = (
        b"Trying 6 tests on the app. A first check can take several minutes, later ones take less. "
        b"If you stop it, the next one goes on from there.\n"
    )

    def tried(kit_for, out, source, settled, *rest):
        assert printed.getvalue() == line  # also when a program reads the output, which Python then holds back
        settled.add("a test that passed")
        return examine(kit_for, out, source, settled, *rest)

    monkeypatch.setattr(check, "examine", tried)
    monkeypatch.setattr("sys.argv", ["teruji", "profile", "check", str(folder), "--repo", str(repo.path)])
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(printed))
    assert main() == 0
    said = []
    check_profile(folder, repo, say=said.append)
    assert said == []


def test_a_memory_that_has_grown_too_large_starts_again(repo, commit, folder, app, monkeypatch):
    examine, known = check.examine, []

    def tried(kit_for, out, source, settled, *rest):
        known.append(len(settled))
        settled.update(f"{len(known)}: {n}" for n in range(6))
        return examine(kit_for, out, source, settled, *rest)

    monkeypatch.setattr(check, "examine", tried)
    monkeypatch.setattr(check, "REMEMBERED", 10)
    assert all(check_profile(folder, repo).ready for _ in range(4)) and known == [0, 6, 0, 6]


def test_a_check_that_was_stopped_goes_on_from_there(repo, commit, folder, monkeypatch):
    record = {"step": "proof", "status": 404, "body": None, "race": False}
    ran, said, stop = [], [], [9]

    def run(scenario, build, tamper=None):
        if [len(ran)] == stop:
            raise KeyboardInterrupt
        ran.append(scenario.id)
        return SimpleNamespace(passed=not tamper, traffic=lambda: [record])

    for path in (folder / "promises").iterdir():
        data = yaml.safe_load(path.read_text())
        for name, test in (data["tests"] | data["hidden"]).items():
            test["desc"] = name  # tests that say the same are one test for the check
        path.write_text(yaml.safe_dump(data))
    kit = SimpleNamespace(build=lambda *_: None, snapshot=lambda _: {"t": "x"}, run=run)
    monkeypatch.setattr(check, "Kit", lambda *_: nullcontext(kit))
    monkeypatch.setattr("teruji.check.PART", 2)
    with pytest.raises(KeyboardInterrupt):
        check_profile(folder, repo, workers=1, say=said.append)
    assert said[0].endswith("If you stop it, the next one goes on from there.")
    assert said[1:] == ["2 of 6 tests have run.", "4 of 6 tests have run."]
    kept = {*ran[:8]}
    ran.clear(), stop.clear()
    done = check_profile(folder, repo, workers=1, say=said.append)
    assert done.ready and len(kept) == 4 and len({*ran}) == 2 and not kept & {*ran} and len(said) == 3


def test_the_profile_says_what_the_project_is_and_its_word_comes_first(repo, commit, folder, app):
    assert check_profile(folder, repo).sees == "an API backend in JavaScript (Express) with PostgreSQL"
    say_in_app(folder, stack={"language": "typescript", "framework": "nestjs"})
    assert check_profile(folder, repo).sees == "an API backend in TypeScript (NestJS) with PostgreSQL"
    stack = Pack(folder / "pack").app["stack"]
    assert stack == {"language": "typescript", "framework": "nestjs", "database": "postgresql", "migrations": None}


@pytest.mark.parametrize(
    ("said", "message"),
    [
        ({"kind": None}, "app.yaml: needs `kind`. "),
        ({"kind": None, "format": None}, "app.yaml: needs `format` and `kind`. "),
        ({"kind": "banana"}, "app.yaml: `kind` must be one of api-backend, wallet-frontend, web-frontend, not banana"),
        ({"kind": "web-frontend"}, "Teruji cannot test a web frontend yet, only an API backend."),
        ({"format": 2}, "app.yaml: format 2 is not supported, only 1"),
        ({"stack": "go"}, "app.yaml: `stack` must hold"),
        ({"without": "redis"}, "app.yaml: `without` must be a list"),
        ({"stack": {"database": "mysql"}}, "mysql is not supported yet, only postgresql."),
        ({"kind": ["api-backend", "web-frontend"]}, "web-frontend, not ['api-backend', 'web-frontend']"),
        ({"format": "1"}, "app.yaml: format '1' is not supported, only 1"),
        ({"stack": {"database": ["postgresql", "redis"]}}, "`stack`: `database` must be one name, not ['postgresql'"),
        ({"openapi": None}, "app.yaml: needs `openapi: openapi.yml`, the project's API file"),
        ({"env": ["A=1"]}, "app.yaml: `env` must be names with their values, not ['A=1']"),
        ({"port": "8000"}, "app.yaml: `port` must be a number, not '8000'"),
        ({"source": "app"}, "app.yaml: `source` must be a list of folders, not 'app'"),
        ({"ignore_tables": "users"}, "app.yaml: `ignore_tables` must be a list of tables, not 'users'"),
        ({"ignore_table": ["users"]}, "app.yaml: unknown key `ignore_table`"),
        ({"kind": None, "ignore_table": []}, "app.yaml: unknown key `ignore_table`"),
    ],
)
def test_what_the_profile_says_about_the_project_must_hold(repo, commit, folder, app, said, message):
    say_in_app(folder, **said)
    done = check_profile(folder, repo)
    assert message in done.must and not done.ready and app["tries"] == []
    assert "--kind None" not in done.must


def test_the_check_knows_every_key_that_the_guide_shows(repo, commit, folder, app):
    shown = yaml.safe_load(guide.TESTS.partition("```yaml\n")[2].partition("```")[0])
    assert {"port", "seed", "prelude"} < shown.keys()
    say_in_app(folder, **{**shown, "docs": ["docs.md"], "openapi": "openapi.yml", "ignore_tables": ["logins"]})
    assert "app.yaml" not in check_profile(folder, repo).must


def test_a_kind_that_the_code_does_not_show_is_said_and_stays(repo, commit, folder, app, monkeypatch, capsys):
    assert check_profile(folder, repo).unlike == ""
    commit(package__json='{"dependencies": {"next": "1", "pg": "8"}}')
    done = check_profile(folder, repo)
    assert done.ready and done.unlike == "app.yaml says api-backend, but the code looks like web-frontend."
    assert done.unlike in checked(folder, repo, monkeypatch, capsys)[1]


def test_a_service_that_teruji_lacks_stops_the_check_unless_the_app_runs_without_it(repo, commit, folder, app):
    commit(package__json='{"dependencies": {"express": "1", "pg": "8", "redis": "5"}}')
    done = check_profile(folder, repo)
    assert "redis is not supported yet" in done.must and app["tries"] == []
    assert "`teruji profile look --kind api-backend` says the same" in done.must  # so that nobody is asked again
    say_in_app(folder, without=["redis"])
    assert check_profile(folder, repo).ready


def test_an_api_file_that_is_out_of_date_asks_nobody(repo, commit, folder, app):
    app["api"], said = {"reason": NOT_LISTED, "price--two": OTHER_BODY, "price--three": NO_PATH}, []
    done = check_profile(folder, repo, say=said.append)
    assert done.ready and not (done.ask or done.decided) and app["tries"] == ["theirs", "blind"]
    assert said[1:] == ["The project's API file is out of date, so every test runs once more without it."]
    assert done.api_file == [
        "GET /api/orders answers 200 with a body that the file describes otherwise: got string, want integer, "
        "FieldPath: $.id; additional properties 'extra' not allowed",
        "GET /api/users/{id} is not in the file",
        "POST /api/orders/{id}/refunds answers 409, which the file does not list",
    ]
    Pack(folder / "pack").require_lock()


def test_an_api_file_is_compared_again_only_when_it_changes(repo, commit, folder, app):
    app["api"] = {"reason": NOT_LISTED}
    first = check_profile(folder, repo).api_file
    assert check_profile(folder, repo).api_file == first != [] and app["tries"] == ["theirs", "blind", "blind"]
    commit(openapi__yml=SPEC + "\n# now with 409")
    app["api"] = {}
    assert check_profile(folder, repo).api_file == [] and app["tries"][3:] == ["theirs"]
    assert check_profile(folder, repo).ready and app["tries"][4:] == ["theirs"]


def test_a_broken_promise_is_still_asked_about_when_the_api_file_is_out_of_date(repo, commit, folder, app):
    app["api"], app["breaks"] = {"reason": NOT_LISTED}, ["price"]
    done = check_profile(folder, repo)
    assert list(done.ask) == ["price"] and len(done.api_file) == 1


def test_a_server_error_is_no_fault_of_the_api_file(repo, commit, folder, app):
    app["api"] = {"reason": SERVER_ERROR}
    assert check_profile(folder, repo).api_file == [] and app["tries"] == ["theirs"]


def test_an_api_file_that_was_written_from_the_code_is_not_reported(repo, commit, folder, app, tmp_path):
    (tmp_path / "src/openapi.yml").unlink()
    commit()
    (folder / "openapi.yml").write_text(SPEC)
    say_in_app(folder, openapi=None)
    app["api"] = {"reason": NOT_LISTED}
    assert check_profile(folder, repo).api_file == [] and app["tries"] == ["theirs"]


def test_a_file_that_was_converted_from_an_old_api_file_is_reported_too(repo, commit, folder, app, tmp_path):
    (tmp_path / "src/openapi.yml").unlink()
    commit(swagger__json='{"swagger": "2.0", "paths": {"/a": {}}}')
    (folder / "openapi.yml").write_text(SPEC)
    say_in_app(folder, openapi=None)
    app["api"] = {"reason": NOT_LISTED}
    done = check_profile(folder, repo)
    assert done.ready and len(done.api_file) == 1 and app["tries"] == ["theirs", "blind"]
    assert done.api_name == "openapi.yml"


def test_the_check_reports_an_api_file_that_is_out_of_date_and_is_ready(repo, commit, folder, app, monkeypatch, capsys):
    app["api"] = {"reason": NOT_LISTED}
    code, text = checked(folder, repo, monkeypatch, capsys)
    assert code == 0 and "ASK A PERSON" not in text and "openapi.yml is out of date" in text
    assert "\n- POST /api/orders/{id}/refunds answers 409, which the file does not list\n" in text
    assert "- The API file is out of date in 1 answer" in text


def test_a_refused_request_that_changes_data_is_no_question(repo, commit, folder, app):
    app["writes"], app["breaks"] = {"reason": WROTE, "price--two": WROTE}, ["price--one"]
    done = check_profile(folder, repo)
    assert list(done.wrote) == ["reason"] and len(done.wrote["reason"]["shown"]) == 3
    assert list(done.ask) == ["price"] and len(done.ask["price"]["shown"]) == 1 and not done.decided
    app["breaks"] = []
    done = check_profile(folder, repo)
    assert done.ready and sorted(done.wrote) == ["price", "reason"] and not (done.ask or done.decided)


def test_nobody_is_asked_about_an_accepted_test_when_another_promise_changed_data(repo, commit, folder, app):
    check_profile(folder, repo)
    suggest(folder, "reason--more")
    accept(folder, ["reason--more"])
    app["breaks"], app["writes"] = ["reason--more"], {"price": WROTE}
    done = check_profile(folder, repo)
    assert done.ready and not done.ask and (list(done.wrote), list(done.decided)) == (["price"], ["reason"])


def test_the_check_names_the_way_out_when_a_refused_request_changes_data(
    repo, commit, folder, app, monkeypatch, capsys
):
    app["writes"] = {"reason": WROTE}
    code, text = checked(folder, repo, monkeypatch, capsys)
    assert code == 0 and "A REFUSED REQUEST CHANGED DATA" in text and "`ignore_tables`" in text
    assert "\nusers:\n- POST /api/login was rejected with 401 (reason--" in text and "ASK A PERSON" not in text
    assert "- 1 promise where the app refused a request and still changed data" in text
    assert "1 promise straight from the docs" in text


def test_each_request_that_changed_a_table_is_listed_once(repo, commit, folder, app, monkeypatch, capsys):
    refused = "DELETE /api/orders/{} was rejected with 403 but changed {}"
    app["writes"] = {
        "price--one": refused.format("17", "logins"),
        "price--two": refused.format("18?force=1", "logins, orders") + f"\n- side effects: {WROTE}",
        "price--three": "PUT /api/users/2 was rejected with 403 but changed users",
        "reason": refused.format("1b4e28ba-2fa1-11d2-883f-0016d3cca427", "logins"),
    }
    app["breaks"] = ["price--three"]  # a test that also fails for another reason, about which a person is asked
    text = checked(folder, repo, monkeypatch, capsys)[1]
    shown = text[text.index("A REFUSED REQUEST") : text.index("ASK A PERSON about 1 promise")]
    once = "- DELETE /api/orders/{id} was rejected with 403"
    assert f"\n\nlogins:\n{once} (price--one)\n\norders:\n{once} (price--two)\n\nusers:\n- POST /api/login" in shown
    assert "\n- PUT /api/users/{id} was rejected with 403 (price--three)\n" in shown and "requests:" not in shown


def test_every_sentence_that_no_promise_quotes_is_shown_under_its_part(repo, commit, folder, app, monkeypatch, capsys):
    facts = "\n\n".join(f"Fact {n} is true." for n in range(1, 46))
    commit(docs__md=f"{DOCS}\n## Facts\n\n{facts}\n")
    text = checked(folder, repo, monkeypatch, capsys)[1]
    assert (
        "No promise quotes these 46 sentences." in text
        and "\ndocs.md: Facts (45 sentences)\n- Fact 1 is true.\n" in text
    )
    assert "- Fact 45 is true." in text and "\ndocs.md: Shop (1 sentence)\n- Hello.\n" in text and "more" not in text


def test_the_check_says_what_it_tested_and_how_much_of_the_docs(repo, commit, folder, app, monkeypatch, capsys):
    text = checked(folder, repo, monkeypatch, capsys)[1]
    assert "READY\n\nTeruji sees an API backend in JavaScript (Express) with PostgreSQL.\n" in text
    assert "The profile covers docs.md. Not yet: 1 other page of docs.\n" in text
    say_in_app(folder, docs=["docs.md", "README.md"])
    assert "The profile covers docs.md and README.md.\n" in checked(folder, repo, monkeypatch, capsys)[1]
    commit(docs__md=PAGE, guide__md="# Guide\n\nMore.", api__rst="API\n===\n\nMore.")
    say_in_app(folder, docs=["docs.md: Cancelling", "docs.md: Paying"])
    write(folder, "price", "An order is paid once.")
    text = checked(folder, repo, monkeypatch, capsys)[1]
    covered = "The profile covers docs.md: Cancelling and docs.md: Paying."
    assert f"{covered} Not yet: 3 other parts of that page and 3 other pages of docs.\n" in text


def test_a_file_that_a_chosen_page_takes_text_from_is_named_until_it_is_chosen(
    repo, commit, folder, app, monkeypatch, capsys
):
    page = "API\n===\n\nHi.\n\n.. include:: _status.rst\n\n.. include:: gone.rst\n\n.. include:: docs.md\n"
    commit(api__rst=page, _status__rst="* 403: The user is not allowed.\n")
    say_in_app(folder, docs=["docs.md", "api.rst"])
    text = checked(folder, repo, monkeypatch, capsys)[1]
    assert "name it under `docs` in app.yaml:\n- _status.rst\n\n" in text
    say_in_app(folder, docs=["docs.md", "api.rst", "_status.rst"])
    done = check_profile(folder, repo)
    assert done.included == [] and done.unquoted["_status.rst: the beginning"] == ["403: The user is not allowed."]


def test_a_check_prints_nothing_by_itself(repo, commit, folder, app, fetched, monkeypatch, capsys):
    check_profile(folder, repo)
    fetched.pop()("Fetching the test runner")
    assert capsys.readouterr().out == ""
    told = []
    check_profile(folder, repo, say=told.append)
    fetched.pop()("Fetching the test runner")
    assert "Fetching the test runner" in told
    checked(folder, repo, monkeypatch, capsys)
    fetched.pop()("Fetching the test runner")
    assert capsys.readouterr().out == "Fetching the test runner\n"


def test_what_runn_says_about_a_body_is_passed_on_as_it_is(repo, commit, folder, app):
    app["api"] = {"price": OTHER_BODY.replace("got string, want integer", "got map[string]interface {}, want {id}")}
    assert (
        "otherwise: got map[string]interface {}, want {id}, FieldPath: $.id;" in check_profile(folder, repo).api_file[0]
    )


def test_a_part_that_only_has_code_or_a_label_is_not_counted(repo, commit, folder, app):
    example = "Example\n-------\n\n.. code-block:: http\n\n    GET /a\n"
    commit(api__rst=f".. _api:\n\nAPI\n===\n\nMore.\n\nOrders\n------\n\nHi.\n\n{example}")
    say_in_app(folder, docs=["docs.md", "api.rst: Orders"])
    done = check_profile(folder, repo)
    assert done.other_parts == 1 and list(done.unquoted) == ["docs.md: Shop", "api.rst: Orders"]


def test_the_check_says_when_the_profile_has_its_own_dockerfile(repo, commit, folder, app, monkeypatch, capsys):
    said = "The app is built from the Dockerfile in the profile, not from one in the project."
    assert said not in checked(folder, repo, monkeypatch, capsys)[1]
    (folder / "Dockerfile").write_text("FROM scratch\n")
    assert said in checked(folder, repo, monkeypatch, capsys)[1]


def test_a_file_in_the_profile_that_nothing_reads_is_named(repo, commit, folder, app, tmp_path, monkeypatch, capsys):
    for name in ("openapi.yml", "app.ini", "promises/more.yaml", ".DS_Store", "repo.md", "Dockerfile"):
        (folder / name).write_text(SPEC)
    (folder / "promises/orders").mkdir()
    text = checked(folder, repo, monkeypatch, capsys)[1]
    assert "Teruji reads none of these files in the profile, so they change nothing:\n- app.ini\n" in text
    assert "- openapi.yml (the project has its own API file, openapi.yml)\n" in text
    assert "- promises/more.yaml (a promise is a file that ends in .yml)\n- promises/orders (" in text
    assert "DS_Store" not in text and "- repo.md" not in text and "- Dockerfile" not in text
    (tmp_path / "src/openapi.yml").unlink()
    commit()
    say_in_app(folder, openapi=None)
    assert check_profile(folder, repo).unused[:2] == [
        "app.ini",
        "promises/more.yaml (a promise is a file that ends in .yml)",
    ]


@pytest.mark.parametrize(
    "command",
    [
        "promise . words",
        "later . price",
        "answer . price app --asked q --said a",
        "accept .",
        "check . --repo .",
        "check missing --repo .",
    ],
)
def test_no_command_touches_a_folder_that_is_no_profile(command, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["teruji", "profile", *command.split()])
    assert main() == 2 and "there is no profile in" in capsys.readouterr().err and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "name",
    [
        "", "app.yaml", "promises", "promises/price.yml", "promises.md", "answers.json", "later.json", "accepted",
        "declined", "pack", "pack/app.yaml", "pack/scenarios", "pack/discovered", ".state", ".state/src", ".state/runs",
        ".state/memory.json", "runs", "runs/number",
    ],
)  # fmt: skip
def test_a_link_in_a_profile_is_refused_before_anything_is_touched(name, repo, commit, folder, app, tmp_path):
    """Teruji writes and deletes in a profile. A link takes that to another folder, such as one of the person's own."""
    check_profile(folder, repo)
    suggest(folder, "reason--more")
    link, mine = folder / name, tmp_path / "mine"
    if link.exists():
        link.rename(mine)
    elif not link.suffix:
        mine.mkdir()
        (mine / "src").mkdir()
        (mine / "src/main.py").write_text("1")
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(mine)

    def there():
        return {p: p.read_bytes() for p in (mine, *mine.rglob("*")) if p.is_file()}

    before = there()
    for command in (
        lambda: check_profile(folder, repo),
        lambda: answer(folder, "price", "app", "Which is right? A or B", "A"),
        lambda: later(folder, ["price"]),
        lambda: accept(folder, []),
        lambda: promise(folder, "Refunds need no reason."),
    ):
        with pytest.raises(PackError, match=f"^{re.escape(name or str(folder))} is a link"):
            command()
    assert there() == before


@pytest.mark.parametrize("command", ["check", "answer", "later", "accept", "promise"])
def test_no_command_goes_through_a_link_to_a_profile(command, repo, commit, folder, app, monkeypatch, capsys):
    link = folder.with_name("link")
    link.symlink_to(folder)
    given = {
        "check": ["--repo", str(repo.path)],
        "answer": ["price", "app", "--asked", "Which is right? A or B", "--said", "A"],
        "later": ["price"],
        "accept": [],
        "promise": ["Refunds need no reason."],
    }
    before = sorted(folder.rglob("*"))
    monkeypatch.setattr("sys.argv", ["teruji", "profile", command, str(link), *given[command]])
    assert main() == 2 and capsys.readouterr().err.startswith(f"teruji: {link} is a link")
    assert sorted(folder.rglob("*")) == before


@pytest.mark.parametrize(
    ("name", "keeps"),
    [
        ("answers.json", lambda folder: answer(folder, "price", "app", "Which is right? A or B", "A")),
        ("later.json", lambda folder: later(folder, ["price"])),
        ("promises.md", lambda folder: promise(folder, "Refunds need no reason.")),
    ],
)
def test_no_command_waits_for_a_named_pipe(name, keeps, folder, two_seconds):
    os.mkfifo(folder / name)
    with pytest.raises(PackError, match=f"^{re.escape(name)} is a named pipe"):
        keeps(folder)


def test_a_project_may_have_links_of_its_own(repo, commit, folder, app, tmp_path):
    (tmp_path / "src/CLAUDE.md").symlink_to("docs.md")
    commit()
    assert check_profile(folder, repo).ready
    assert next((folder / ".state/src").glob("*/CLAUDE.md")).is_symlink()  # the copy stays until the next check
    Store(folder / "runs")
    shutil.copytree(folder / ".state/src", folder / "runs/1224-1800-ab12/src", symlinks=True)
    assert check_profile(folder, repo).ready


def test_a_check_stops_at_runs_that_teruji_did_not_save(repo, commit, folder, app):
    """They came along with the profile, and the check would ask them when the last run was."""
    (folder / "runs/1224-1800-ab12").mkdir(parents=True)
    with pytest.raises(StoreError, match=f"does not know the files in {folder / 'runs'}"):
        check_profile(folder, repo)
    assert not (folder / ".state").exists()


def test_what_another_command_removes_meanwhile_does_not_stop_this_one(folder, monkeypatch):
    (folder / ".state/runs/price-1a2b").mkdir(parents=True)
    is_link = Path.is_symlink

    def seen(path):
        if path == folder / ".state":  # its folders are listed by now, and none of them is open yet
            shutil.rmtree(folder / ".state/runs")
        return is_link(path)

    monkeypatch.setattr(Path, "is_symlink", seen)
    later(folder, ["price"])
    assert not (folder / ".state/runs").exists()


def test_a_folder_that_does_not_show_what_is_in_it_is_refused(folder):
    """Without the right to list it, a link in it still leads somewhere."""
    (folder / "accepted").mkdir()
    (folder / "accepted").chmod(0o300)
    try:
        with pytest.raises(PackError, match="accepted: Permission denied"):
            accept(folder, [])
    finally:
        (folder / "accepted").chmod(0o700)


def test_a_promise_needs_words(folder):
    with pytest.raises(PackError, match="the person's own words"):
        promise(folder, " \n ")
    assert not (folder / "promises.md").exists()


THERE = ["app.yaml", "promises/price.yml", ".state/memory.json"]
THERE += [f"pack/{name}" for name in ("app.yaml", "rules.yaml", "openapi.yml", "pack.lock", "scenarios/price--one.yml")]
ADDED = ["Dockerfile", "answers.json", "later.json", "openapi.yml", "promises.md", "repo.md"]
ADDED += [f"{name}/z.yml" for name in ("accepted", "promises", "pack/discovered", "pack/hidden", "pack/scenarios")]
ADDED += ["pack/notes.txt", "pack/promises.md"]


@pytest.mark.parametrize("name", [*THERE, *ADDED])
def test_no_command_fills_the_memory_with_a_file_of_a_profile(name, repo, commit, folder, app):
    assert check_profile(folder, repo).ready
    assert (folder / name).exists() == (name in THERE)
    (folder / name).parent.mkdir(exist_ok=True)
    with (folder / name).open("wb") as file:
        file.truncate(60 * 10**6)  # zeros, which take no room on the disk
    tracemalloc.start()
    for command in (
        lambda: Pack(folder / "pack").problems(),
        lambda: Pack(folder / "pack").require_lock(),
        lambda: check.changed(folder),
        lambda: answer(folder, "price", "app", "Which is right? A or B", "A"),
        lambda: later(folder, ["reason"]),
        lambda: accept(folder, []),
        lambda: promise(folder, "Refunds need no reason."),
        lambda: check_profile(folder, repo),
    ):
        with suppress(PackError):
            command()
    most = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert most < 30 * 10**6


def test_a_person_loses_no_words_when_teruji_cannot_read_what_it_remembers(repo, commit, folder, app):
    answer(folder, "price", "app", "Which is right? A or B", "A")
    memory = folder / ".state/memory.json"
    assert check_profile(folder, repo).ready
    with memory.open("wb") as file:
        file.truncate(60 * 10**6)
    with pytest.raises(PackError, match=f"^memory.json: more than 50 MB. .* Delete {memory}. Your promises"):
        check.changed(folder)
    memory.unlink()
    assert check.changed(folder) == [] and check_profile(folder, repo).ready
    assert check.load(folder / "answers.json")["price"]["said"] == "A"


def test_what_a_check_keeps_in_memory_is_not_too_much_together(repo, commit, folder, app, monkeypatch):
    two = [folder / "promises/y.yml", folder / "promises/z.yml"]
    for path in two:
        with path.open("wb") as file:
            file.truncate(3 * 10**6)
    with pytest.raises(PackError, match="^the files in promises/ together: more than 5 MB. Teruji does not read that"):
        check_profile(folder, repo)
    for path in two:
        path.unlink()
    monkeypatch.setattr(check, "LARGEST", len(DOCS) // 10)
    with pytest.raises(PackError, match="^the pages in `docs` together: more than"):
        check_profile(folder, repo)
