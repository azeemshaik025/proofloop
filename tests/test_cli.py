import io
import json
import re
import shutil
import sys
import time
from unittest.mock import MagicMock

import pytest

from teruji import agents, cli, demo
from teruji.agents import MODELS
from teruji.repo import Repo
from teruji.store import Store


@pytest.mark.parametrize(("given", "limit"), [([], 2), (["--max-usd", "5"], 5)])
def test_a_resumed_run_keeps_every_limit_that_is_not_given(tmp_path, monkeypatch, given, limit):
    store = Store(tmp_path / "teruji.db")
    store.start_run("r1", "pack", "repo", "head", {"max_usd": 2, "passes": 1})
    store.update("runs", "r1", finished=1, outcome="money limit")
    (tmp_path / "r1").mkdir()
    for name in ("Pack", "Repo", "run_pack", "ready", "check_key"):
        monkeypatch.setattr(cli, name, MagicMock())
    monkeypatch.setattr(sys, "argv", ["teruji", "--state", str(tmp_path), "run", "--resume", "r1", *given])
    assert cli.main() == 0
    assert json.loads(store.row("select settings from runs")["settings"]) == {"max_usd": limit, "passes": 1}


@pytest.mark.parametrize("command", [["report", "r1"], ["run", "--resume", "r1"]])
def test_a_folder_without_runs_is_explained_and_not_made(tmp_path, monkeypatch, capsys, command):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "ready", MagicMock())
    monkeypatch.setattr(sys, "argv", ["teruji", *command])
    assert cli.main() == 2
    error = capsys.readouterr().err
    assert f"there are no runs in {tmp_path / 'state'}" in error and "--state" in error
    assert not (tmp_path / "state").exists()


@pytest.fixture
def trying(tmp_path, monkeypatch):
    """`teruji try` up to the run itself."""
    monkeypatch.setattr(cli, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(cli, "ready", MagicMock())
    seen = {}

    def run_pack(store, run_id, pack, repo, work, models, fix, suggest):
        settings = json.loads(store.row("select settings from runs")["settings"])
        work.mkdir()
        seen.update(settings=settings, fix=fix, suggest=suggest, models=models, app=repo.path, pack=pack.dir)
        store.update("runs", run_id, finished=time.time(), outcome="settled")
        if fix:
            repo.set_branch("stabilized", repo.sha("main"))

    monkeypatch.setattr(cli, "run_pack", run_pack)

    def call(*given):
        monkeypatch.setattr(sys, "argv", ["teruji", "try", *given])
        return cli.main(), seen

    return call


def test_try_finds_the_bug_fast_and_without_ai(trying, tmp_path, capsys):
    code, seen = trying()
    assert code == 0 and not seen["fix"]
    assert (seen["settings"]["passes"], seen["settings"]["hidden_passes"]) == (1, 0)
    assert seen["app"].is_relative_to((tmp_path / "cache/try").resolve()) and seen["pack"].parent == seen["app"].parent
    out = capsys.readouterr().out
    assert f"The app is in {seen['app']}" in out and "report.md" in out and "run the same command with `--fix`" in out


def test_try_with_fix_shows_the_whole_loop_for_two_dollars(trying, tmp_path, monkeypatch, capsys):
    (tmp_path / "key").write_text("x")
    monkeypatch.setattr(agents, "KEY_FILE", tmp_path / "key")
    code, seen = trying("--fix")
    assert code == 0 and seen["fix"] and seen["suggest"] and seen["models"]["fixer"] == MODELS["fixer"]
    assert (seen["settings"]["hidden_passes"], seen["settings"]["max_usd"]) == (1, 2)
    assert "log -p main..stabilized" in capsys.readouterr().out


def test_try_with_fix_says_at_once_that_it_needs_a_key(trying, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(agents, "KEY_FILE", tmp_path / "missing")
    code, seen = trying("--fix")
    said = capsys.readouterr().err
    assert code == 2 and seen == {} and "needs an Anthropic API key" in said and "leave out --fix" in said
    assert not (tmp_path / "cache").exists()


@pytest.fixture
def running(tmp_path, monkeypatch, trying):
    """`teruji run` on the sample app in `app`, up to the run itself."""
    pack, repo = demo.make(tmp_path)
    monkeypatch.setattr(agents, "KEY_FILE", tmp_path / "missing")

    def call(*given):
        command = ["teruji", "--state", str(repo.path / "state"), "run", "--pack", str(pack), "--repo", str(repo.path)]
        monkeypatch.setattr(sys, "argv", [*command, *given])
        return cli.main()

    return repo, call


def test_a_run_says_how_to_get_a_key_before_it_starts(running, tmp_path, capsys):
    repo, call = running
    assert call() == 2
    said = capsys.readouterr()
    for part in (str(tmp_path / "missing"), "platform.claude.com", "ANTHROPIC_API_KEY", "--no-fix"):
        assert part in said.err
    assert "run " not in said.out
    assert call("--no-fix") == 0


def test_a_run_says_once_that_uncommitted_changes_are_not_tested(running, capsys):
    repo, call = running
    for _ in range(2):  # the second time, the folder of the first run is there
        assert call("--no-fix") == 0
        assert "not committed" not in capsys.readouterr().out
    (repo.path / "new.py").write_text("1")
    assert call("--no-fix") == 0
    assert capsys.readouterr().out.count("Some changes are not committed, so they are not tested.") == 1


def test_a_profile_inside_the_project_is_no_uncommitted_change(running, tmp_path, capsys):
    repo, call = running
    folder = repo.path / "profile"
    (folder / "promises").mkdir(parents=True)
    (folder / "promises/drafts.yml").write_text("x")
    shutil.copytree(tmp_path / "pack", folder / "pack")
    assert call("--no-fix", "--pack", str(folder / "pack")) == 0
    assert "not committed" not in capsys.readouterr().out


def test_after_a_squash_the_old_branch_is_in_the_way_until_it_is_deleted(running, tmp_path, capsys):
    repo, call = running
    old = repo.sha("HEAD")
    tree = repo.export(old, tmp_path / "copy")
    (tree / "fix.py").write_text("1")
    repo.set_branch("stabilized", repo.commit(old, tree, "Fix"))
    repo.set_branch("main", repo.commit(old, tree, "The same fix, squashed"))
    assert call("--no-fix") == 2
    said = capsys.readouterr().err
    assert "merge" in said and "git branch -D stabilized" in said and "--ref" not in said
    repo.git("branch", "-D", "stabilized")
    assert call("--no-fix") == 0


def test_a_run_that_has_no_commit_to_test_says_so_in_one_line(running, tmp_path, capsys):
    repo, call = running
    (tmp_path / "plain").mkdir()
    Repo(tmp_path).git("init", "-q", str(tmp_path / "empty"))
    for given, told in (
        (["--repo", str(tmp_path / "plain")], "Teruji tests only code that is committed in git"),
        (["--repo", str(tmp_path / "missing")], "Teruji tests only code that is committed in git"),
        (["--repo", str(tmp_path / "empty")], "has no commits yet. Teruji tests only committed code"),
        (["--ref", "tpyo"], "has no commit or branch `tpyo`"),
    ):
        assert call("--no-fix", *given) == 2
        said = capsys.readouterr()
        assert told in said.err and given[1] in said.err and said.err.count("\n") == 1
        assert "run " not in said.out


def test_every_option_of_a_run_is_explained(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["teruji", "run", "--help"])
    with pytest.raises(SystemExit):
        cli.main()
    shown = " ".join(capsys.readouterr().out.split("options:")[1].split())
    options = re.split(r" (?=--[a-z])", shown)[1:]
    assert len(options) >= 18
    # An option without a help text shows only its name and a placeholder in capitals
    assert not [o for o in options if re.fullmatch(r"--[a-z-]+( [A-Z_]+)?", o)]
    assert "(default 50)" in shown


def test_progress_is_one_line_and_only_for_a_person(tmp_path, monkeypatch):
    store = Store(tmp_path / "teruji.db")
    store.start_run("r1", "pack", "repo", "head", {})
    for name, passed in (("a", 1), ("a", 0), ("b", 1)):
        store.add("results", run_id="r1", head="h", scenario=name, purpose="clean", passed=passed, seconds=1,
                  failures=[], evidence="")  # fmt: skip
    store.add("costs", run_id="r1", role="fixer", model="m", usd=0.25)
    assert cli.progress(store, "r1", 9) == "2 of 9 tests have run, 1 failed. 3 runs, $0.25"

    class Screen(io.StringIO):
        def isatty(self):
            return self.person

    for person in (True, False):
        screen = Screen()
        screen.person = person
        monkeypatch.setattr(sys, "stdout", screen)
        with cli.watching(tmp_path / "teruji.db", "r1", 9, every=0.01):
            time.sleep(0.1)
        assert ("2 of 9 tests" in screen.getvalue()) == person
        assert not person or screen.getvalue().endswith("\r\033[K")
