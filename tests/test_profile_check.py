import json
import os
import shlex
import shutil
import subprocess
import time
from types import SimpleNamespace

import pytest
import yaml

from teruji import cli
from teruji.cli import main
from teruji.pack import Pack, PackError
from teruji.profile import check
from teruji.profile.check import accept, answer, check_profile, later, promise, sections, sentences
from teruji.repo import Repo
from teruji.store import Store

STEPS = {"proof": {"req": {"/a": {"get": {"body": None}}}, "test": "current.res.status in [200, 403, 404]"}}
DOCS = "# Shop\n\nHello.\n\n## Orders\n\nAn order has a price.\n\n## Refunds\n\nA refund needs a reason.\n"


def write(folder, name, quote, expect="404", steps=STEPS, source="docs.md"):
    tests = {n: {"desc": "x", "expect": expect, **({"steps": steps} if steps else {})} for n in ("one", "two", "three")}
    data = {"source": source, "quote": quote, "tests": {"one": tests.pop("one")}, "hidden": tests}
    (folder / f"promises/{name}.yml").write_text(yaml.safe_dump(data))


@pytest.fixture(autouse=True)
def no_docker(monkeypatch):
    """A check removes what dead checks left in Docker, and fetches runn. These tests must never do that."""
    fetched = []
    monkeypatch.setattr(check, "docker", lambda *_: SimpleNamespace(stdout=""))
    monkeypatch.setattr(check, "ready", fetched.append)
    return fetched


@pytest.fixture
def commit(repo, tmp_path):
    """Commits files of the project."""

    def commit(**files):
        for name, text in files.items():
            (tmp_path / "src" / name.replace("__", ".")).write_text(text)
        repo.set_branch("main", repo.commit(None, tmp_path / "src", "Change"))

    commit(
        package__json='{"dependencies": {"express": "1", "pg": "8"}}', Dockerfile="FROM node",
        openapi__yml="openapi: 3.0.0\npaths: {/a: {get: {}}}", docs__md=DOCS,
    )  # fmt: skip
    return commit


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "shop"
    (folder / "promises").mkdir(parents=True)
    app = {"port": 1, "health": "/", "openapi": "openapi.yml", "migrate": "x", "env": {}, "source": ["app"]}
    (folder / "app.yaml").write_text(yaml.safe_dump({**app, "docs": ["docs.md"]}))
    write(folder, "price", "An order has a price.")
    write(folder, "reason", "A refund needs a reason.")
    return folder


@pytest.fixture
def app(monkeypatch):
    """What the app would do: which rules it breaks, and what is wrong with the profile."""
    state = {"breaks": [], "crashes": [], "must": ""}

    def examine(kit_for, out, source, settled, *rest):
        pack = Pack(out)
        assert pack.guesses(source) == []
        broken = {
            s.id: {"shown": "404", "crashed": s.id in state["crashes"]}
            for s in (*pack.scenarios, *pack.hidden)
            if {s.rule, s.id} & {*state["breaks"]}
        }
        return state["must"], broken

    monkeypatch.setattr(check, "examine", examine)
    return state


def test_a_profile_that_agrees_with_the_app_is_locked(repo, commit, folder, app):
    done = check_profile(folder, repo)
    assert done.ready and (done.promises, done.tests) == (2, 6)
    assert done.unquoted == ["docs.md: Shop: Hello."] and done.changed == []
    Pack(folder / "pack").require_lock()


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
    assert done.unquoted == ["docs.md: Shop: Hello.", "docs.md: Refunds: A refund needs a reason."]
    write(folder, "reason", "A refund needs a reason.", steps=None)
    done = check_profile(folder, repo)
    assert not done.ready and done.must == "" and done.unquoted == ["docs.md: Shop: Hello."]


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
    assert check_profile(folder, repo).unquoted == []
    path.write_text(text.replace("docs.md", "'docs.md: Order'"))
    with pytest.raises(PackError, match="has no part `Order`, only Shop, Orders, Refunds"):
        check_profile(folder, repo)


@pytest.mark.parametrize(
    "text",
    [
        "Hi.\n\n# One\n\nFirst.\n\n## Two ##\nSecond\nline.\n\n## Two\n\nThird.",
        "Hi.\n\nOne\n===\n\nFirst.\n\nTwo\n~~~~\nSecond\nline.\n\nTwo\n----\n\nThird.",
    ],
)
def test_reads_the_parts_of_a_page(text):
    expected = {"the beginning": "Hi.", "One": "First.", "Two": "Second\nline.", "Two (again)": "Third."}
    assert sections(text) == expected


def test_reads_what_a_part_says():
    body = "One. Two is\nlong, e.g. this.\n\n- `x` is 1.\n- Last\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n```sh\nrun\n```"
    assert sentences(body) == ["One.", "Two is long, e.g. this.", "`x` is 1.", "Last", "| A | B |", "| 1 | 2 |"]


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
    with pytest.raises(PackError, match="belongs to .*app.git"):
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


def test_what_a_dead_check_left_in_docker_is_removed(monkeypatch):
    dead = subprocess.Popen(["true"])
    dead.wait()
    names = [f"teruji-check-p{dead.pid}", f"teruji-check-p{os.getpid()}", "teruji-judge-first", "teruji-check-fd49"]
    monkeypatch.setattr(check, "docker", lambda *_: SimpleNamespace(stdout="\n".join(names * 2)))
    closed = []
    monkeypatch.setattr(check.Kit, "close", lambda self: closed.append(self.name))
    check.sweep()
    assert closed == names[:1]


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
    store = Store(state / "teruji.db")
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
    assert "1 promise that the app breaks with a server error" in text and "as a person confirmed" not in text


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


def test_runn_is_fetched_only_when_the_app_is_tried(repo, commit, folder, app, no_docker):
    write(folder, "price", "An order has a price.", steps=None)
    check_profile(folder, repo)
    assert no_docker == []
    write(folder, "price", "An order has a price.")
    check_profile(folder, repo)
    assert no_docker == [print]


def test_the_check_says_what_to_ask_what_waits_and_how_to_start(repo, folder, rules, tmp_path, monkeypatch, capsys):
    folder = folder.rename(folder.with_name("my shop"))
    monkeypatch.chdir(tmp_path)

    def teruji(*args):
        monkeypatch.setattr("sys.argv", ["teruji", *args])
        return main(), " ".join(capsys.readouterr().out.split())

    def said(command, *args):
        return teruji("profile", command, str(folder), *map(str, args))

    def run_pack(store, run_id, pack, repo, work, *_):
        work.mkdir()
        store.add("results", run_id=run_id, head="h", scenario="a", purpose="clean", passed=1, seconds=1,
                  failures=[], evidence="")  # fmt: skip
        store.update("runs", run_id, finished=time.time(), outcome="settled")

    monkeypatch.setattr(cli, "run_pack", run_pack)
    monkeypatch.setattr(cli, "ready", lambda say: None)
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
    assert f"My Teruji profile is in {folder}. Run `teruji profile guide`" in text and '"After a run"' in text
    monkeypatch.setattr("teruji.agents.KEY_FILE", tmp_path / "missing")
    command = shlex.split(text[text.index("teruji run") : text.index("The reports are kept")])
    assert teruji(*command[1:])[0] == 0
    assert len(list((folder / "runs").glob("*/report.md"))) == 1 and not (tmp_path / "state").exists()
    assert "about 5 of these 7" in said("check", "--repo", repo.path)[1]


def test_the_check_says_which_promises_nobody_has_read(repo, commit, folder, app, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["teruji", "profile", "check", str(folder), "--repo", str(repo.path)])
    assert main() == 0
    text = capsys.readouterr().out
    assert "2 promises straight from the docs" in text and "Nobody has read them yet" in text
    assert str(folder / "pack/rules.yaml") in text and (folder / "pack/rules.yaml").is_file()
