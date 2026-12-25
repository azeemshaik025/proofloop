import io
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, nullcontext
from importlib.metadata import distribution
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from teruji import agents, cli, demo
from teruji.agents import MODELS
from teruji.pack import Pack
from teruji.repo import Repo
from teruji.store import SCHEMA, Store

ROOT = Path(__file__).parent.parent
RUN_PACK = cli.run_pack


@pytest.mark.parametrize(("given", "limit"), [([], 2), (["--max-usd", "5"], 5)])
def test_a_resumed_run_keeps_every_limit_that_is_not_given(tmp_path, monkeypatch, given, limit):
    store = Store(tmp_path)
    store.start_run("r1", "pack", "repo", "head", {"max_usd": 2, "passes": 1})
    store.update("runs", "r1", finished=1, outcome="money limit")
    (tmp_path / "r1").mkdir()
    for name in ("Pack", "Repo", "run_pack", "ready", "check_key"):
        monkeypatch.setattr(cli, name, MagicMock())
    monkeypatch.setattr(sys, "argv", ["teruji", "--state", str(tmp_path), "run", "--resume", "r1", *given])
    cli.main()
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
        work.mkdir(exist_ok=True)
        seen.update(settings=settings, fix=fix, suggest=suggest, models=models, app=repo.path, pack=pack.dir)
        found = sys.argv[1] == "try"  # the planted bug
        store.add("results", run_id=run_id, head="h", scenario="a", purpose="clean", passed=not found, seconds=1,
                  failures=[], evidence="")  # fmt: skip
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
    assert f"Teruji now tests {len(Pack(seen['pack']).rules)} promises from the docs." in out
    assert (seen["app"].parent / "app.LICENSE").read_text() == (ROOT / "targets/blog.LICENSE").read_text()


def test_every_licence_notice_is_installed_with_the_package():
    for notice in (ROOT / "LICENSE", *ROOT.glob("targets/*.LICENSE")):
        assert distribution("teruji").read_text(f"licenses/{notice.relative_to(ROOT)}") == notice.read_text()


def test_try_that_could_not_test_does_not_point_at_a_bug(trying, monkeypatch, capsys):
    def run_pack(store, run_id, *rest):
        store.update("runs", run_id, finished=time.time(), outcome="stopped: Docker could not build the app's image")

    monkeypatch.setattr(cli, "run_pack", run_pack)
    code, _ = trying()
    out = capsys.readouterr().out
    assert code == 2 and "## Why it stopped\n\nDocker could not build the app's image\n" in out
    assert "planted bug" not in out and "--fix" not in out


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


def test_a_run_only_looks_and_needs_no_key_unless_it_is_told_to_fix(running, tmp_path, monkeypatch, capsys):
    repo, call = running
    assert call("--fix") == 2
    said = capsys.readouterr()
    for part in (str(tmp_path / "missing"), "platform.claude.com", "ANTHROPIC_API_KEY", "leave out --fix"):
        assert part in said.err
    assert "run " not in said.out
    seen = []
    finish = cli.run_pack
    monkeypatch.setattr(cli, "run_pack", lambda *job: seen.append(job[6]) or finish(*job))
    (tmp_path / "key").write_text("x")
    monkeypatch.setattr(agents, "KEY_FILE", tmp_path / "key")
    # `--no-fix` is what profiles that were made ready earlier print. The later one of the two counts
    for given in ([], ["--no-fix"], ["--fix", "--no-fix"], ["--fix"], ["--no-fix", "--fix"]):
        assert call(*given) == 0
    assert seen == [False, False, False, True, True]


def test_a_run_with_fixes_does_not_start_where_no_fix_can_be_kept(running, capsys):
    """Otherwise that is found when a fix is paid for and proven."""
    repo, call = running
    (repo.path / ".git/refs/heads/elsewhere").symlink_to("/nowhere")
    assert call("--fix") == 2
    said = capsys.readouterr()
    assert "refs/heads/elsewhere is a link" in said.err and "stabilized" in said.err and "run " not in said.out
    assert call() == 0


def test_a_second_run_with_fixes_does_not_start_while_the_first_one_works(running, tmp_path, monkeypatch, capsys):
    """Each would take the fixes of the other off `stabilized`."""
    repo, call = running
    (tmp_path / "key").write_text("x")
    monkeypatch.setattr(agents, "KEY_FILE", tmp_path / "key")
    assert call("--fix") == 0
    before, finish, seen = Store(repo.path / "state").row("select id from runs")["id"], cli.run_pack, []

    def run_pack(*job):
        monkeypatch.setattr(cli, "run_pack", finish)
        capsys.readouterr()
        for given in (["--fix"], ["--resume", before], []):
            seen.append((call(*given), "another run with `--fix` works on" in capsys.readouterr().err))
        tree = repo.export(repo.sha("HEAD"), tmp_path / "copy")
        (tree / "fix.py").write_text("1")
        repo.set_branch("stabilized", repo.commit(repo.sha("HEAD"), tree, "The first fix"))
        seen.append((call(), "another run with `--fix` works on" in capsys.readouterr().err))

    monkeypatch.setattr(cli, "run_pack", run_pack)
    call("--fix")
    assert seen == [(2, True), (2, True), (0, False), (2, True)]
    assert len(Store(repo.path / "state").rows("select id from runs")) == 3  # none of a run that did not start
    assert call() == 2 and "fixes from an earlier run" in capsys.readouterr().err
    repo.git("branch", "-D", "stabilized")
    assert call("--fix") == 0


def test_a_branch_below_stabilized_is_only_in_the_way_of_a_fix(running, capsys):
    """Git has no branch `stabilized` beside `stabilized/december`."""
    repo, call = running
    repo.git("branch", "stabilized/december")
    assert call() == 0
    capsys.readouterr()
    assert call("--fix") == 2
    said = capsys.readouterr()
    assert "`stabilized/december`" in said.err and "Rename it" in said.err and "run " not in said.out


def test_a_run_does_not_start_on_commits_that_could_be_of_another_project(running, tmp_path, capsys):
    repo, call = running
    (repo.path / ".git/objects/info").mkdir(exist_ok=True)
    (repo.path / ".git/objects/info/alternates").write_text(f"{tmp_path}/other/.git/objects\n")
    assert call() == 2
    said = capsys.readouterr()
    assert "alternates names another folder with commits" in said.err and "run " not in said.out


def test_a_run_that_only_looked_ends_with_the_command_that_fixes(running, tmp_path, monkeypatch, capsys):
    repo, call = running

    def run_pack(store, run_id, *rest):
        store.add("results", run_id=run_id, head="h", scenario="a", purpose="clean", passed=0, seconds=1,
                  failures=[], evidence="")  # fmt: skip
        store.update("runs", run_id, finished=time.time(), outcome="settled")

    monkeypatch.setattr(cli, "run_pack", run_pack)
    new = f"teruji --state {repo.path / 'state'} run --pack {tmp_path / 'pack'} --repo {repo.path}"
    limit = (
        "That needs an Anthropic API key and sends your code to Anthropic. "
        "Teruji stops the run when the cost it has counted reaches $50.\n"
    )
    assert call() == 1
    assert capsys.readouterr().out.endswith(f"\n\nTo fix what is broken, run:\n  {new} --fix\n{limit}")
    tested = repo.sha("HEAD")
    (repo.path / "new.py").write_text("1")
    repo.git("add", "-A")
    repo.git("commit", "-qm", "later")
    assert call("--ref", tested) == 1
    assert capsys.readouterr().out.endswith(f"run:\n  {new} --ref {tested[:12]} --fix\n{limit}")
    run_id = Store(repo.path / "state").row("select id from runs order by started desc")["id"]
    assert call("--resume", run_id, "--fix") == 2
    assert capsys.readouterr().err == (
        f"teruji: run {run_id} was started without --fix, and --resume keeps that. "
        f"For fixes, start a new run: {new} --ref {tested[:12]} --fix\n"
    )


def test_what_is_missing_is_said_before_anything_is_made(running, tmp_path, monkeypatch, capsys):
    repo, _ = running
    monkeypatch.chdir(tmp_path / "pack")
    wrong, unchecked = tmp_path / "nowhere", tmp_path / "unchecked"
    (unchecked / "promises").mkdir(parents=True)
    for given, told in (
        ([], "needs --profile and --repo, or --resume"),  # and not the key, which comes last
        (["--profile", str(wrong)], f"there is no profile in {wrong}: it has no folder `promises`"),
        (
            ["--profile", str(unchecked)],
            f"the profile in {unchecked} has not passed its check yet. "
            "Your agent finishes it with `teruji profile check`",
        ),
        (["--pack", str(wrong)], f"there is no profile in {wrong}: it has no app.yaml"),
    ):
        monkeypatch.setattr(sys, "argv", ["teruji", "run", *given, "--repo", str(repo.path)])
        assert cli.main() == 2
        assert capsys.readouterr().err == f"teruji: {told}\n"
    assert not Path("state").exists() and not (unchecked / "runs").exists() and cli.ready.call_count == 0


@pytest.mark.parametrize("name", ["runs", "pack"])
def test_a_run_does_not_go_where_a_link_in_the_profile_leads(name, running, tmp_path, monkeypatch, capsys):
    repo, _ = running
    folder, mine = tmp_path / "shop", tmp_path / "mine"
    (folder / "promises").mkdir(parents=True)
    shutil.copytree(tmp_path / "pack", folder / "pack")
    if name == "pack":
        (folder / "pack").rename(mine)
    else:
        mine.mkdir()
    (folder / name).symlink_to(mine)
    before = sorted(mine.rglob("*"))
    for given in (["--profile", str(folder)], ["--pack", str(folder / "pack")]):
        monkeypatch.setattr(sys, "argv", ["teruji", "run", *given, "--repo", str(repo.path)])
        assert cli.main() == 2 and capsys.readouterr().err.startswith(f"teruji: {name} is a link")
    assert sorted(mine.rglob("*")) == before and cli.ready.call_count == 0


@pytest.mark.parametrize("saved", [True, False])
def test_no_command_uses_files_in_the_folder_of_runs_that_teruji_did_not_save(saved, running, monkeypatch, capsys):
    """They may have come along with a profile. All of them stay as they are."""
    repo, _ = running
    state, pack = repo.path / "state", str(repo.path.parent / "pack")
    (state / "r1").mkdir(parents=True)
    (state / "r1/report.md").write_text("A report")
    if saved:
        with closing(sqlite3.connect(state / "teruji.db")) as db:
            db.executescript(SCHEMA)
            db.execute(
                "insert into runs (id, pack, repo, base, head, settings, started) values ('r1', ?, ?, ?, ?, '{}', 1)",
                (pack, str(repo.path), repo.sha("main"), repo.sha("main")),
            )
            db.commit()
    before = {path: path.is_file() and path.read_bytes() for path in state.rglob("*")}
    new = ["run", "--pack", pack, "--repo", str(repo.path)]
    approve = ["approve", pack, "--source", str(repo.path)]
    for given in (new, [*new, "--fix"], ["run", "--resume", "r1"], ["report", "r1"], approve):
        monkeypatch.setattr(sys, "argv", ["teruji", "--state", str(state), *given])
        assert cli.main() == 2
        why = (
            f"an older Teruji saved the runs in {state}, and this one cannot go on with them. Their reports stay "
            "readable: `report.md` in the folder of each run"
            if saved
            else f"Teruji does not know the files in {state}. It uses only what it saved there itself, on this computer"
        )
        assert capsys.readouterr().err == (
            f"teruji: {why}. Move the folder away, and the next run makes a new one. Or keep your runs in another "
            "folder: put `--state` and that folder right after `teruji`\n"
        ), given
        assert {path: path.is_file() and path.read_bytes() for path in state.rglob("*")} == before


KEPT = (  # what a run with fixes keeps, below its own folder
    "report.md", "src/0123456789ab/app.py", "evidence/bin/race", "evidence/a-1/app.log",
    "attempts/1-1/round1/change.diff", "attempts/1-1/round1/src/app.py", "attempts/1-1/round1/home/settings.json",
    "attempts/1-1/round1/review1/evidence/app.log", "attempts/1-1/round1/review1/home/settings.json",
    "attempts/1-1/round2/.partial-x/app.py", "suggestions/1/work/repo/app.py", "suggestions/1/work/cases/more.yml",
    "suggestions/1/evidence/app.log", "suggestions/1/home/settings.json",
)  # fmt: skip


@pytest.fixture
def kept(running):
    """A run that was stopped, with files in each folder that a run can have."""
    repo, call = running
    assert call() == 0
    store = Store(repo.path / "state")
    run_id = store.row("select id from runs")["id"]
    store.update("runs", run_id, outcome="time limit")
    for name in KEPT:
        (file := repo.path / "state" / run_id / name).parent.mkdir(parents=True, exist_ok=True)
        file.write_text("kept")
    return repo.path / "state", run_id


@pytest.mark.parametrize(
    "name",
    [
        "", "report.md", "src", "src/0123456789ab", "evidence", "evidence/bin/race", "evidence/a-1", "attempts",
        "attempts/1-1/round1", "attempts/1-1/round1/change.diff", "attempts/1-1/round1/src",
        "attempts/1-1/round1/home", "attempts/1-1/round1/review1/home", "suggestions/1", "suggestions/1/work",
        "suggestions/1/home", "suggestions/1/evidence/app.log",
    ],
)  # fmt: skip
def test_a_saved_run_with_a_link_in_it_does_not_go_on(name, kept, tmp_path, monkeypatch, capsys):
    """Teruji reads, writes and deletes there. A link takes that to a file or folder of the person's own."""
    state, run_id = kept
    link, mine = state / run_id / name, tmp_path / "mine"
    link.rename(mine)
    link.symlink_to(mine)

    def there():
        return {p: p.read_bytes() for p in (mine, *mine.rglob("*")) if p.is_file()}

    before = there()
    for command in (["run", "--resume", run_id], ["report", run_id]):
        monkeypatch.setattr(sys, "argv", ["teruji", "--state", str(state), *command])
        assert cli.main() == 2 and capsys.readouterr().err.startswith(f"teruji: {name or link} is a link")
    assert there() == before


def test_a_saved_run_goes_on_with_the_links_of_the_project_and_of_an_agent(kept, monkeypatch, capsys):
    state, run_id = kept
    for name in KEPT:
        if set(Path(name).parts[:-1]) & {"src", ".partial-x", "home", "work"}:
            (state / run_id / name).with_name("link").symlink_to("/somewhere/in/the/container")
    for command in (["run", "--resume", run_id], ["report", run_id]):
        monkeypatch.setattr(sys, "argv", ["teruji", "--state", str(state), *command])
        assert cli.main() == 0 and capsys.readouterr().err == ""


def test_a_report_takes_the_place_of_a_link_and_does_not_follow_it(running, tmp_path, monkeypatch):
    repo, call = running
    (mine := tmp_path / "mine").write_text("mine")
    finish = cli.run_pack

    def run_pack(store, run_id, pack, repo, work, *rest):
        finish(store, run_id, pack, repo, work, *rest)
        (work / "report.md").symlink_to(mine)

    monkeypatch.setattr(cli, "run_pack", run_pack)
    assert call() == 0 and mine.read_text() == "mine"
    (saved,) = repo.path.glob("state/*/report.md")
    assert not saved.is_symlink() and saved.read_text().startswith("# Run ")


def test_a_new_run_does_not_start_in_a_folder_that_is_there(running, monkeypatch):
    repo, call = running
    Store(repo.path / "state")
    monkeypatch.setattr(cli.time, "strftime", lambda form: "1224-1200-")
    monkeypatch.setattr(cli.secrets, "token_hex", lambda n: "ab12")
    (repo.path / "state/1224-1200-ab12").mkdir(parents=True)
    monkeypatch.setattr(cli, "run_pack", MagicMock())
    assert call() == 2 and not cli.run_pack.called


def test_approve_writes_through_no_link(tmp_path, monkeypatch, capsys):
    (mine := tmp_path / "mine").write_text("mine")
    shutil.copytree(ROOT / "packs/blog", pack := tmp_path / "pack")
    (pack / "pack.lock").unlink(missing_ok=True)
    (pack / "pack.lock").symlink_to(mine)
    monkeypatch.setattr(cli, "ready", MagicMock())
    monkeypatch.setattr(cli, "Kit", MagicMock())
    monkeypatch.setattr(cli, "check", lambda *given: {"broken": [], "guesses": [], "problems": [], "weak": []})
    approve = ["teruji", "--state", str(tmp_path / "state"), "approve", str(pack), "--source", str(tmp_path), "--yes"]
    monkeypatch.setattr(sys, "argv", approve)
    assert cli.main() == 0 and mine.read_text() == "mine"
    assert not (pack / "pack.lock").is_symlink() and Pack(pack).changed_since_lock() == []
    (tmp_path / "state/check/bin").mkdir(parents=True)
    (tmp_path / "state/check/bin/race").symlink_to(mine)
    cli.Kit.reset_mock()
    assert cli.main() == 2 and "bin/race is a link" in capsys.readouterr().err and not cli.Kit.called


def test_a_stopped_run_keeps_its_results_and_says_how_to_go_on(running, monkeypatch, capsys):
    repo, call = running
    finish = cli.run_pack

    def stopped_by(*signalled):
        def run_pack(store, run_id, *rest):
            assert store.working(run_id)
            store.add("results", run_id=run_id, head="h", scenario="a", purpose="clean", passed=1, seconds=1,
                      failures=[], evidence="")  # fmt: skip
            raise KeyboardInterrupt(*signalled)

        return run_pack

    for signalled, code in (((), 130), ((signal.SIGTERM,), 143)):
        monkeypatch.setattr(cli, "run_pack", stopped_by(*signalled))
        assert call() == code
        store = Store(repo.path / "state")
        run = store.row("select * from runs order by started desc")
        said = capsys.readouterr()
        again = f"teruji --state {repo.path / 'state'} run --resume {run['id']}"
        assert f"Outcome: interrupted. 1 runs of 1 tests in 0 minutes, $0.00. To continue, use `{again}`." in said.out
        assert "Traceback" not in said.err and (run["outcome"], run["pid"]) == ("interrupted", None)
        assert (repo.path / "state" / run["id"] / "report.md").read_text() in said.out
        monkeypatch.setattr(cli, "run_pack", finish)
        assert call("--resume", run["id"]) == 0
        assert store.row("select outcome from runs where id = ?", run["id"])["outcome"] == "settled"


def test_a_kill_ends_teruji_like_ctrl_c(tmp_path):
    script = (
        "import os, signal, sys, time\nfrom teruji import cli\n"
        "def wait(args):\n    os.kill(os.getpid(), signal.SIGTERM)\n    time.sleep(30)\n"
        "cli.cmd_report = wait\nsys.argv = ['teruji', 'report', 'r1']\nsys.exit(cli.main())\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=20)
    assert (done.returncode, done.stderr) == (143, "")


class Counting:
    """The agents of a run, without Docker. Their key container counts what a call cost, until it is removed."""

    started = 0

    def __init__(self, run_id, models, *, max_usd):
        self.cost = {"m": 1.25}
        LIMITS.append(max_usd)

    def counted(self):
        return self.cost

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cost = {}


LIMITS = []  # what each of them may spend


@pytest.fixture
def fixing(running, tmp_path, monkeypatch):
    """`teruji run --fix` up to its loop, which the person stops at once."""

    def loop(*given):
        raise KeyboardInterrupt

    (tmp_path / "key").write_text("x")
    monkeypatch.setattr(agents, "KEY_FILE", tmp_path / "key")
    monkeypatch.setattr(agents, "docker", lambda *command, **how: SimpleNamespace(stdout=""))
    own = {"run_pack": RUN_PACK, "Kit": lambda *given: nullcontext(), "Agents": Counting, "Loop": loop}
    for name, value in own.items():
        monkeypatch.setattr(cli, name, value)
    LIMITS.clear()
    return running


@pytest.mark.parametrize(("counted", "cost"), [({"m": 1.25}, "$1.25"), (None, "$0.00")], ids=["", "cannot be read"])
def test_a_stopped_run_says_what_a_call_cost_that_nobody_got_an_answer_to(fixing, monkeypatch, capsys, counted, cost):
    _, call = fixing
    monkeypatch.setattr(Counting, "counted", lambda self: counted and self.cost)
    assert call("--fix") == 130
    said = capsys.readouterr()
    assert f"0 runs of 0 tests in 0 minutes, {cost}." in said.out and "Traceback" not in said.err


def test_a_run_goes_on_after_a_kill_with_what_is_left_of_its_limit(fixing, monkeypatch):
    repo, call = fixing
    assert call("--fix", "--max-usd", "5") == 130
    # It went on, and was killed. The key container from then is still there
    left = {"inspect": "2999-01-01T00:00:00Z", "logs": '{"caller": "x", "millionths": 500000}'}
    monkeypatch.setattr(agents, "docker", lambda command, *_, **__: SimpleNamespace(stdout=left[command]))
    run_id = Store(repo.path / "state").row("select id from runs")["id"]
    assert call("--resume", run_id) == 130
    assert LIMITS == [5, 5 - 1.25 - 0.5]


def test_a_run_that_is_working_is_not_continued_by_a_second_process(running, capsys):
    repo, call = running
    assert call() == 0
    store = Store(repo.path / "state")
    run_id = store.row("select id from runs")["id"]
    store.update("runs", run_id, outcome=None, finished=None, pid=os.getpid())
    assert call("--resume", run_id) == 2
    assert f"teruji: run {run_id} is still running. To stop it, run `kill {os.getpid()}`\n" == capsys.readouterr().err


def test_a_run_that_only_looked_does_not_start_to_fix_when_it_goes_on(running, tmp_path, monkeypatch, capsys):
    repo, call = running
    assert call() == 0
    store = Store(repo.path / "state")
    run_id = store.row("select id from runs")["id"]
    store.update("runs", run_id, outcome="time limit")
    seen = {}
    monkeypatch.setattr(cli, "run_pack", lambda *job: seen.update(fix=job[6]))
    call("--resume", run_id)  # no key is there, and none is asked for
    assert seen == {"fix": False} and capsys.readouterr().err == ""


def test_a_fault_in_teruji_is_one_line_and_its_details_are_kept(running, tmp_path, monkeypatch, capsys):
    repo, call = running

    def broken(*job):
        raise KeyError("head")

    monkeypatch.setattr(cli, "run_pack", broken)
    assert call("--passes", "7") == 2
    said = capsys.readouterr().err
    kept = next((tmp_path / "cache/errors").iterdir())
    assert said == (
        "teruji: this is a fault in Teruji itself: KeyError: 'head'. "
        f"Please report it: https://github.com/terujihq/teruji/issues\nThe whole error is in {kept}. "
        "Add it to your report. Read it first: it holds your command and the names of your folders\n"
    )
    assert "Traceback (most recent call last)" in kept.read_text() and "'--passes', '7'" in kept.read_text()
    run = Store(repo.path / "state").row("select * from runs")
    assert (run["outcome"], run["pid"]) == ("stopped: KeyError: 'head'", None)


def test_a_run_that_is_not_there_is_named_with_the_ones_that_are(running, monkeypatch, capsys):
    repo, call = running
    assert call() == 0
    state = repo.path / "state"
    run_id = Store(state).row("select id from runs")["id"]
    capsys.readouterr()
    for command in (["report", "nosuch"], ["run", "--resume", "nosuch"]):
        monkeypatch.setattr(sys, "argv", ["teruji", "--state", str(state), *command])
        assert cli.main() == 2
        said = capsys.readouterr().err
        assert said == (
            f"teruji: there is no run nosuch in {state}. The newest there: {run_id}. "
            "If your runs are in another folder, put `--state` and that folder right after `teruji`\n"
        )
    monkeypatch.setattr(sys, "argv", ["teruji", "--state", str(state), "report", run_id])
    assert cli.main() == 0
    Store(state).add(
        "results", run_id=run_id, head="h", scenario="b", purpose="clean", passed=0, seconds=1, failures=[], evidence=""
    )
    assert cli.main() == 1


@pytest.mark.parametrize("command", ["discover", "exam"])
def test_what_is_not_for_users_is_no_command(monkeypatch, capsys, command):
    monkeypatch.setattr(sys, "argv", ["teruji", command])
    with pytest.raises(SystemExit):
        cli.main()
    assert "invalid choice" in capsys.readouterr().err


def test_a_run_says_once_that_uncommitted_changes_are_not_tested(running, capsys):
    repo, call = running
    for _ in range(2):  # the second time, the folder of the first run is there
        assert call() == 0
        assert "not committed" not in capsys.readouterr().out
    (repo.path / "new.py").write_text("1")
    assert call() == 0
    assert capsys.readouterr().out.count("Some changes are not committed, so they are not tested.") == 1


def test_a_profile_inside_the_project_is_no_uncommitted_change(running, tmp_path, capsys):
    repo, call = running
    folder = repo.path / "profile"
    (folder / "promises").mkdir(parents=True)
    (folder / "promises/drafts.yml").write_text("x")
    shutil.copytree(tmp_path / "pack", folder / "pack")
    assert call("--pack", str(folder / "pack")) == 0
    assert "not committed" not in capsys.readouterr().out


def test_a_run_takes_a_profile_and_keeps_its_runs_with_it(running, tmp_path, monkeypatch):
    repo, _ = running
    folder = tmp_path / "shop"
    (folder / "promises").mkdir(parents=True)
    shutil.copytree(tmp_path / "pack", folder / "pack")
    monkeypatch.setattr(sys, "argv", ["teruji", "run", "--profile", str(folder), "--repo", str(repo.path)])
    assert cli.main() == 0
    assert Store(folder / "runs").row("select repo from runs")["repo"] == str(repo.path)


def test_after_a_squash_the_old_branch_is_in_the_way_until_it_is_deleted(running, tmp_path, capsys):
    repo, call = running
    old = repo.sha("HEAD")
    tree = repo.export(old, tmp_path / "copy")
    (tree / "fix.py").write_text("1")
    repo.set_branch("stabilized", repo.commit(old, tree, "Fix"))
    repo.set_branch("main", repo.commit(old, tree, "The same fix, squashed"))
    assert call() == 2
    said = capsys.readouterr().err
    assert "merge" in said and "git branch -D stabilized" in said and "--ref" not in said
    repo.git("branch", "-D", "stabilized")
    assert call() == 0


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
        assert call(*given) == 2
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
    assert "(default 50)" in shown and "Exit codes of `teruji run` and `teruji report`: 0 the run finished" in shown
    assert "--profile" in shown and "--fix also fix" in shown and "--pack" not in shown and "--no-fix" not in shown


def test_progress_is_one_line_and_only_for_a_person(tmp_path, monkeypatch):
    store = Store(tmp_path / "runs")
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
        screen, errors = Screen(), io.StringIO()
        screen.person = person
        monkeypatch.setattr(sys, "stdout", screen)
        monkeypatch.setattr(sys, "stderr", errors)
        with cli.watching(tmp_path / "runs", "r1", 9, every=0.01, quiet=0.01):
            time.sleep(0.1)
        assert ("2 of 9 tests" in screen.getvalue()) == person
        assert not person or screen.getvalue().endswith("\r\033[K")
        # What reads a pipe gets the line only when it changed, and never among the report
        assert errors.getvalue() == ("" if person else "2 of 9 tests have run, 1 failed. 3 runs, $0.25\n")
