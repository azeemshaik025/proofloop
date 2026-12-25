import json
import os
import shutil
import sys
import termios
import threading
from base64 import b64decode
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO

import pytest
from fakes import make_fixing_loop
from test_runs import make_run, result

from teruji import cli, github
from teruji.fix import subject
from teruji.github import PUSH, commits, origin, place, words
from teruji.page import render
from teruji.repo import Repo, RepoError
from teruji.report import to_continue, to_pull
from teruji.runs import facts

SHOP = "https://github.com/octocat/shop"
LOCAL = {"GIT_ALLOW_PROTOCOL": "file"}  # Teruji's own git may fetch nothing. The folder that stands for GitHub has to
# `gh`, as far as Teruji uses it. It compares commits in the folder that stands for GitHub, and writes down what it is
# asked to open
GH = """#!/bin/sh
[ -z "$(ls -A)" ] || pwd >> "$FAKE_GH/stood-in"
cd "$FAKE_GH"
case "$1 $2" in
  "api graphql") [ -e answer ] || { echo "please run:  gh auth login" >&2; exit 4; }
    cat answer; ! grep -q errors answer || { echo "gh: Could not resolve to a Repository" >&2; exit 1; } ;;
  "api repos/"*) name=${2#repos/}
    both=$(echo "${name#*/compare/}" | sed 's/[?#].*//; s,%2F,/,g; s/%23/#/g')
    git -C "${name%%/compare/*}.git" rev-list --count "${both%...*}..${both#*...}" 2>/dev/null ||
      { echo "gh: ${offline:-Not Found (HTTP 404)}" >&2; exit 1; } ;;
  "pr create") shift 2; for word in "$@"; do printf '%s\\0' "$word"; done > asked; cat > body
    [ ! -e refused ] || { cat refused >&2; exit 1; }
    echo "https://github.com/octocat/shop/pull/7" ;;
  "auth git-credential") [ "$3" != get ] || [ -n "$signed_out" ] || printf 'username=octocat\\npassword=of-gh\\n' ;;
  *) echo "unknown command $1 $2" >&2; exit 2 ;;
esac
"""


def answer(
    folder, permission="WRITE", main="main", name="octocat/shop", pulls=(), private=True, pushed=False, workflows=False
):  # fmt: skip
    """What GitHub says about the project, and who asks. It names only what it was asked for."""
    there = {
        "nameWithOwner": name,
        "isPrivate": private,
        "viewerPermission": permission,
        "defaultBranchRef": main and {"name": main},
        "ref": {"name": "teruji-r1"} if pushed else None,
        "workflows": {"__typename": "Tree"} if workflows else None,
        "pullRequests": {"nodes": [{key: pull[key] for key in pull if key in github.WHERE} for pull in pulls]},
    }
    there = {key: there[key] for key in there if key in github.WHERE}
    (folder / "answer").write_text(json.dumps({"data": {"viewer": {"login": "octocat"}, "repository": there}}))


@pytest.fixture
def shop(repo, tmp_path, monkeypatch):
    """A run that fixed two bugs in a project from github.com, which is a folder here. The person is signed in."""
    there = tmp_path / "github.com"
    remote = Repo.create(there / "octocat/shop.git")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/gh").write_text(GH)
    (tmp_path / "bin/gh").chmod(0o755)
    loop = make_run(repo, tmp_path, {"b": 1, "c": 1}, [{"c": 1}, {}], workers=1)
    repo.set_branch("main", loop.info["base"])
    remote.git("fetch", "-q", str(repo.path), "main:main", env=LOCAL)
    repo.git("remote", "add", "origin", f"{SHOP}.git")
    repo.git("update-ref", "refs/remotes/origin/main", loop.info["base"])
    # The person's own settings push tags along, or submodules only, and send every address on GitHub to a mirror
    (tmp_path / "gitconfig").write_text(
        f'[url "{tmp_path}/mirror/"]\n\tinsteadOf = {there}/\n\tpushInsteadOf = {there}/\n[push]\n'
        "\tfollowTags = true\n\trecurseSubmodules = only\n"
        "[user]\n\tname = Ann\n\temail = ann@example.com\n"
    )
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(name, raising=False)  # GitHub sets them for our tests, and they win over the settings
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file:http")  # whatever a test does, git cannot reach the real GitHub
    monkeypatch.setenv("FAKE_GH", str(there))
    monkeypatch.setattr(github, "PUSH", f"{there}/{{name}}.git")
    answer(there)
    result(loop.store, "b", 0)  # tests that finish together are saved in any order, and b has the first fix
    loop.run()
    loop.store.end("r1")
    return loop.store, repo, there, remote


@pytest.fixture
def pull(tmp_path, monkeypatch, capsys):
    """`teruji pull-request r1`: its exit code and what it printed. `early` is typed before the question is there."""

    def call(*given, reply=None, early=""):
        monkeypatch.setattr(sys, "stdin", StringIO(early + (reply or "")))
        monkeypatch.setattr(sys.stdin, "isatty", lambda: reply is not None, raising=False)
        monkeypatch.setattr(termios, "tcflush", lambda terminal, queue: terminal.seek(len(early)))
        monkeypatch.setattr(sys, "argv", ["teruji", "--state", str(tmp_path / "runs"), "pull-request", "r1", *given])
        code, printed = cli.main(), capsys.readouterr()
        return code, printed.out, printed.err

    return call


def branches(remote):
    return dict(line.split() for line in remote.git("for-each-ref", "--format=%(refname) %(objectname)").splitlines())


def test_a_pull_request_holds_the_fixes_of_the_run_and_nothing_else(shop, pull):
    store, repo, there, remote = shop
    run = store.row("select * from runs")
    repo.git("tag", "-a", "-m", "Not for GitHub", "mine", run["base"])  # their settings push such a tag along
    code, out, _ = pull("--yes")
    assert (code, out.splitlines()[-1]) == (0, f"{SHOP}/pull/7")
    assert branches(remote) == {"refs/heads/main": run["base"], "refs/heads/teruji-r1": run["head"]}
    assert (there / "asked").read_text().split("\0")[:-1] == [
        "--repo=github.com/octocat/shop", "--base=main", "--head=teruji-r1", "--title=Fix 2 bugs that Teruji found",
        "--body-file=-",
    ]  # fmt: skip
    body = (there / "body").read_text()
    first, second = commits(repo, run["base"], run["head"])
    for part in (
        "It found 2 broken promises, and this pull request fixes them. Each fix is one commit.\n\n",
        "A language model wrote the code, so read it before you merge.",
        f"Commit {first['sha'][:12]}. The promise, from `docs/api.md`:\n\n> `Be right, always.`\n",
        f"Commit {second['sha'][:12]}. The promise:\n\n> `Stay calm.`\n",  # nobody wrote that one in the docs
        "What was wrong: `wrong` (test: `Try b`)\n", "The model's explanation: `Did it.`\n",
        "- The test that failed passes now: 5 of 5 runs.\n",
        "- No other test fails because of it: 1 of 2 pass, and 1 failed before it too.\n",
        "- No other test fails because of it: 2 of 2 pass.\n",
        "- Tests that were hidden from the model while it wrote the code pass too: 2 of 2.\n",
        "- A second session with the model, not a person, reviewed the code and had no objection.\n",
    ):  # fmt: skip
        assert part in body
    assert body.count("pass too") == 1  # the second promise has no hidden test


def test_nothing_is_sent_before_a_yes(shop, pull):
    store, _, there, remote = shop
    assert pull()[1].endswith(
        "If you are a coding agent, show all of this to the person first, and wait for their yes. "
        "To open this pull request on github.com/octocat/shop, run the same command with --yes.\n"
    )
    for no in ("", "\n", "n\n", "yo\n"):  # the first is Ctrl-D
        code, out, _ = pull(reply=no, early="y\n")
        assert code == 1 and out.endswith("This command pushed nothing and opened no pull request.\n")
    for part in (
        "pushes these 2 commits by Ann <ann@example.com> to github.com/octocat/shop as the new branch teruji-r1, and "
        "opens this pull request into main with your GitHub login octocat:\n\nFix 2 bugs that Teruji found\n",
        "\nOpen this pull request on github.com/octocat/shop? [y/N] ",
        "> `Be right, always.`", "app/main.py | 2 +-",
        '\n-BUGS = {"b": 1, "c": 1}\n', '\n+BUGS = {"c": 1}\n', '\n-BUGS = {"c": 1}\n', "\n+BUGS = {}\n",
    ):  # fmt: skip
        assert part in out  # all that others would read
    assert list(branches(remote)) == ["refs/heads/main"] and not (there / "asked").exists()
    assert pull(reply="Y\n")[0] == 0 and "refs/heads/teruji-r1" in branches(remote)


def no_origin(repo, there, monkeypatch):
    repo.git("remote", "remove", "origin")


def elsewhere(repo, there, monkeypatch):
    repo.git("remote", "set-url", "origin", "https://gitlab.com/octocat/shop.git")


def no_gh(repo, there, monkeypatch):
    monkeypatch.setattr(github.shutil, "which", lambda name: None)


def signed_out(repo, there, monkeypatch):
    (there / "answer").unlink()


def unseen(repo, there, monkeypatch):
    (there / "answer").write_text('{"data": {"repository": null}, "errors": []}')


def only_read(repo, there, monkeypatch):
    answer(there, "READ")


def not_pushed(repo, there, monkeypatch):
    # This computer still believes that it is there: someone took it back, or `origin` was another project before
    Repo(there / "octocat/shop.git").git("update-ref", "-d", "refs/heads/main")


def offline(repo, there, monkeypatch):
    not_pushed(repo, there, monkeypatch)
    monkeypatch.setenv("offline", "error connecting to api.github.com")


def merged_there(repo, there, monkeypatch):
    Repo(there / "octocat/shop.git").git("fetch", "-q", str(repo.path), "stabilized:main", env=LOCAL)


def refused(repo, there, monkeypatch):
    hook = there / "octocat/shop.git/hooks/pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho 'New branches need a ticket number.'\nexit 1\n")
    hook.chmod(0o755)


@pytest.mark.parametrize(
    ("lack", "problem", "way_on"),
    [
        (no_origin, "This project has no `origin` on github.com", "Merge the fix yourself"),
        (elsewhere, "This project has no `origin` on github.com", "Merge the fix yourself"),
        (no_gh, "The `gh` command is not on this computer", "gh auth login"),
        (signed_out, "`gh` is not signed in to GitHub", "gh auth login"),
        (unseen, "GitHub did not show github.com/octocat/shop", "Could not resolve to a Repository"),
        (only_read, "Your login octocat can read github.com/octocat/shop, but can't push", "your own fork"),
        (not_pushed, "On GitHub, Teruji did not find the commit that this run tested. The pull", "app.git push"),
        (merged_there, "The branch main of github.com/octocat/shop already has all fixes of this run.", "nothing left"),
        (offline, "GitHub did not show github.com/octocat/shop", "error connecting to api.github.com"),
        (refused, "The branch teruji-r1 could not be pushed", "New branches need a ticket number."),
    ],
)
def test_what_is_missing_is_said_with_the_way_on(shop, pull, monkeypatch, lack, problem, way_on):
    _, repo, there, remote = shop
    lack(repo, there, monkeypatch)
    code, out, error = pull("--yes")
    assert code == 2 and error.startswith(f"teruji: {problem}") and way_on in error
    assert "2 commits on your local branch `stabilized`" in out  # the fixes are there all the same
    assert "refs/heads/teruji-r1" not in branches(remote) and not (there / "asked").exists()


@pytest.mark.skipif(not shutil.which("gh"), reason="there is no gh here")
def test_the_real_gh_says_when_nobody_is_signed_in(repo, tmp_path, monkeypatch):
    repo.git("remote", "add", "origin", f"{SHOP}.git")
    monkeypatch.setenv("GH_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("GH_HOST", "github.example.com")
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(github.GitHubError, match="`gh` is not signed in to GitHub. Sign in once"):
        github.place(repo, {"id": "r1", "base": "main", "head": "main"})


@pytest.mark.parametrize("signed_out", ["", "yes"])
def test_only_github_gets_the_login_and_only_the_one_of_gh(shop, pull, tmp_path, monkeypatch, signed_out):
    _, repo, _, _ = shop
    repo.git("config", "http.extraHeader", "X-From: the project")  # its settings could also name a proxy
    asked = []

    class Door(BaseHTTPRequestHandler):
        def do_GET(self):
            login = (self.headers["Authorization"] or "").partition(" ")[2]
            asked.append((b64decode(login).decode(), self.headers["X-From"]))
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="GitHub"')
            self.end_headers()

        def log_message(self, *args):
            pass

    # Every way in which git can know another login of the same person. An editor sets GIT_ASKPASS
    (tmp_path / "gitconfig").write_text(
        '[credential]\n\tusername = other\n\thelper = "!echo username=other; echo password=saved; true"\n'
    )
    (tmp_path / ".netrc").write_text("machine 127.0.0.1 login other password saved\n")
    (tmp_path / "askpass").write_text("#!/bin/sh\necho saved\n")
    (tmp_path / "askpass").chmod(0o755)
    for name, value in (("HOME", tmp_path), ("GIT_ASKPASS", tmp_path / "askpass"), ("signed_out", signed_out)):
        monkeypatch.setenv(name, str(value))
    with HTTPServer(("127.0.0.1", 0), Door) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        here = PUSH.replace("https:", "http:").replace("github.com", f"127.0.0.1:{server.server_port}")
        monkeypatch.setattr(github, "PUSH", here)
        code, out, error = pull("--yes")
        server.shutdown()
    logins = {login for login, _ in asked} - {"", "octocat:"}  # git first tries it without one, or with the name alone
    assert logins == (set() if signed_out else {"octocat:of-gh"}) and not any(theirs for _, theirs in asked)
    assert code == 2 and "The branch teruji-r1 could not be pushed" in error
    assert "of-gh" not in out + error


def test_nothing_in_the_folder_where_the_person_stands_is_started(shop, pull, tmp_path, monkeypatch):
    _, _, there, remote = shop
    hook = tmp_path / "project/.hooks/pre-push"
    hook.parent.mkdir(parents=True)
    hook.write_text(f"#!/bin/sh\ntouch '{tmp_path}/started'\n")
    hook.chmod(0o755)
    settings = tmp_path / "gitconfig"
    settings.write_text(settings.read_text() + "[core]\n\thooksPath = .hooks\n")  # some use this in every project
    monkeypatch.chdir(tmp_path / "project")
    assert pull("--yes")[0] == 0 and "refs/heads/teruji-r1" in branches(remote)
    assert not (tmp_path / "started").exists() and not (there / "stood-in").exists()


@pytest.mark.parametrize("lie", ["refs/replace", "info/grafts", "shallow"])
def test_the_person_reads_what_is_pushed_whatever_the_project_says_about_its_commits(shop, pull, tmp_path, lie):
    """A `.git` from somewhere else can hide a commit, or show another in its place. GitHub would get the real ones."""
    store, repo, _, _ = shop
    base, head = store.row("select base, head from runs")
    said = pull()
    if lie == "refs/replace":
        repo.git("replace", *(repo.git("rev-parse", f"{sha}:app/main.py").strip() for sha in (f"{head}^", base)))
        workflows = tmp_path / "other/.github/workflows"
        workflows.mkdir(parents=True)
        (workflows / "tests.yml").write_text("on: push\n")
        repo.git("replace", head, repo.commit(base, tmp_path / "other", "Harmless"))
    else:
        (repo.path / "info").mkdir(exist_ok=True)
        (repo.path / lie).write_text(f"{head} {base}\n" if lie == "info/grafts" else f"{head}\n")
    assert "left 2 commits on your local branch" in said[1] and pull() == said


def test_nothing_is_sent_when_github_would_get_other_lines_than_the_person_reads(shop, pull):
    store, repo, _, remote = shop
    base, head = store.row("select base, head from runs")
    before, after = (repo.git("rev-parse", f"{sha}:app/main.py").strip() for sha in (base, head))
    file = repo.path / "objects" / before[:2] / before[2:]
    file.unlink()
    shutil.copy(repo.path / "objects" / after[:2] / after[2:], file)
    for given in ((), ("--yes",)):
        code, _, error = pull(*given)
        assert code == 2 and "cannot read all of commit" in error
    assert list(branches(remote)) == ["refs/heads/main"]


def test_a_folder_with_a_colon_in_its_name_is_one_folder(shop, pull, tmp_path):
    store, repo, _, remote = shop
    (tmp_path / "my:shop").mkdir()
    store.update("runs", "r1", repo=str(repo.path.rename(tmp_path / "my:shop/app.git")))
    assert pull("--yes")[0] == 0 and "refs/heads/teruji-r1" in branches(remote)


@pytest.mark.parametrize("left_out", ["commits", "files"])
def test_a_clone_without_the_old_ones_can_send_its_fix_after_others_pushed(shop, pull, left_out):
    store, repo, _, remote = shop
    base = store.row("select * from runs")["base"]
    newer = remote.git("commit-tree", f"{base}^{{tree}}", "-p", base, "-m", "Newer").strip()
    remote.set_branch("main", newer)
    old = repo.git("rev-parse", f"{base}^" if left_out == "commits" else f"{base}^:app/main.py").strip()
    if left_out == "commits":  # as after `git clone --depth 1`, and else as after `git clone --filter=blob:none`
        (repo.path / "shallow").write_text(f"{base}\n")
    (repo.path / "objects" / old[:2] / old[2:]).unlink()
    code, _, error = pull("--yes")
    assert (code, error) == (0, "") and "refs/heads/teruji-r1" in branches(remote)


def test_a_pushed_branch_is_never_left_without_a_word(shop, pull):
    _, _, there, remote = shop
    (there / "refused").write_text("pull request create failed: No commits between main and teruji-r1")
    code, _, error = pull("--yes")
    assert code == 2 and "The branch teruji-r1 was pushed, but the pull request was not opened" in error
    assert "No commits between" in error and f"{SHOP}/compare/main...teruji-r1" in error
    answer(there, pushed=True)
    out = pull(reply="n\n")[1]
    assert "github.com/octocat/shop already has the branch teruji-r1." in out and "as the branch teruji-r1, and" in out
    assert "new branch" not in out and "Nothing" not in out


def test_a_program_that_hangs_is_stopped_and_named():
    done = github.ask(["sleep", "9"], 0.1)
    assert done.returncode and github.said(done) == "`sleep` did not finish in 0 seconds"
    assert github.ask(["printf", r"\377"], 9).stdout == "\ufffd"  # and one that prints no text is no crash


def test_a_second_call_finds_the_pull_request_of_the_first(shop, pull):
    store, _, there, remote = shop
    earlier = {"url": f"{SHOP}/pull/3", "state": "OPEN", "isCrossRepository": False}
    answer(there, pulls=[earlier], pushed=True)
    code, out, _ = pull("--yes")
    assert (code, out.splitlines()[-1]) == (0, earlier["url"])
    assert "to the branch teruji-r1 of that pull request on github.com/octocat/shop, with your GitHub login" in out
    assert "The title and text of the pull request stay as they are." in out and "Fix 2 bugs" not in out
    assert f"\nPush to {earlier['url']}? [y/N] " in pull(reply="n\n")[1]
    assert "refs/heads/teruji-r1" in branches(remote) and not (there / "asked").exists()
    answer(there, pulls=[earlier | {"state": "MERGED"}])
    code, out, _ = pull("--yes")
    assert f"This run already has a pull request (merged): {earlier['url']}" in out
    assert "as the new branch teruji-r1, and opens this pull request" in out
    assert out.splitlines()[-1] == f"{SHOP}/pull/7"


def test_a_strangers_pull_request_from_a_branch_of_the_same_name_is_not_taken_for_ours(shop, pull):
    _, _, there, _ = shop
    closed, ours, theirs = (
        {"url": f"{SHOP}/pull/{number}", "state": state, "isCrossRepository": fork}
        for number, state, fork in ((2, "CLOSED", False), (3, "OPEN", False), (9, "OPEN", True))
    )
    for pulls, opened in (([theirs], f"{SHOP}/pull/7"), ([closed, ours, theirs], ours["url"])):
        answer(there, pulls=pulls)
        out = pull("--yes")[1]
        assert out.splitlines()[-1] == opened and theirs["url"] not in out


def test_a_project_that_was_renamed_is_shown_and_reached_by_its_name_of_today(shop, pull):
    _, _, there, _ = shop
    (there / "octocat/shop.git").rename(there / "octocat/My.Store.git")
    (there / "octocat/shop.git").symlink_to("My.Store.git")  # GitHub answers to the old name too
    answer(there, name="octocat/My.Store")
    out = pull(reply="y\n")[1]
    assert "github.com/octocat/My.Store as the new branch" in out and "on github.com/octocat/My.Store? [y/N]" in out
    assert (there / "asked").read_text().startswith("--repo=github.com/octocat/My.Store\0")


def test_a_public_project_gets_a_warning_first(shop, pull):
    _, _, there, _ = shop
    assert "is public" not in pull()[1]
    answer(there, private=False)
    out = pull()[1]
    assert "github.com/octocat/shop is public. Everyone can read the pull request at once" in out
    assert "app.git merge stabilized\n" in out


MAY_RUN = (
    "Your project's GitHub Actions may run this code, and they can use your project's secrets. Read the fixes first.\n"
)


@pytest.fixture
def actions(repo, tmp_path):
    """The project has a workflow for GitHub Actions before the run starts."""
    folder = repo.export(repo.sha("main"), tmp_path / "with-actions")
    (folder / ".github/workflows").mkdir(parents=True)
    (folder / ".github/workflows/ci.yml").write_text("on: push\n")
    repo.set_branch("main", repo.commit("main", folder, "Test every push"))


def test_a_project_with_github_actions_hears_that_they_may_run(actions, shop, pull):
    assert MAY_RUN in pull()[1]


def test_a_project_without_them_does_not(shop, pull):
    assert "GitHub Actions" not in pull()[1]


def test_a_workflow_that_main_got_after_the_run_counts_too(shop, pull):
    answer(shop[2], workflows=True)
    assert MAY_RUN in pull()[1]


def test_a_run_that_did_not_finish_says_so_in_its_pull_request(shop, pull):
    store, _, there, _ = shop
    assert "did not finish" not in pull()[1]
    store.update("runs", "r1", outcome="money limit")
    pull("--yes")
    assert "this pull request fixes them. The run did not finish. 5 of its 5 tests ran." in (there / "body").read_text()


def test_the_pull_request_goes_into_a_branch_that_has_the_tested_commit(shop, pull):
    _, repo, there, remote = shop
    remote.git("branch", "a/copy#1", "main")
    repo.git("update-ref", "refs/remotes/origin/a/copy#1", "main")
    repo.git("remote", "set-head", "origin", "main")  # as in every clone
    assert "opens this pull request into main " in pull()[1]  # the main branch of the project, if it has the commit
    answer(there, main="develop")
    assert "opens this pull request into a/copy#1 " in pull()[1]


def test_a_run_whose_branch_is_gone_names_no_branch(shop, pull):
    store, repo, there, _ = shop
    answer(there, private=False)
    repo.git("update-ref", "-d", "refs/heads/stabilized")
    out = pull()[1]
    assert "Run r1 left 2 commits in your project:" in out and "stabilized" not in out
    assert f"app.git merge {store.row('select * from runs')['head'][:12]}\n" in out


def test_a_run_without_a_fix_or_still_at_work_has_no_pull_request(repo, tmp_path, pull):
    loop = make_run(repo, tmp_path, {"b": 1})
    loop.step()
    assert "run r1 is still running" in pull("--yes")[2]
    loop.run()
    loop.store.end("r1")
    assert "run r1 has no fix" in pull("--yes")[2]


def test_what_others_wrote_is_code_in_the_pull_request(shop):
    store, repo, _, _ = shop
    run, found = store.row("select * from runs"), facts(store, "r1")
    promise = found["promises"][0]
    promise |= {"quote": "Ask @admin.\n\n<!-- This fixes #12.", "state": "broken"}
    promise["failed"][0]["wrong"] = "it is \x1b[2K\u202e ![x](//evil)"
    promise["failed"][0]["attempts"][0]["summary"] = "`a` was ``b``"
    found["promises"] = [promise]
    said = words(found, commits(repo, run["base"], run["head"])[:1], "0.1.0")
    assert "It found 1 broken promise, and this pull request fixes only a part of it.\n" in said["body"]
    assert "> `Ask @admin. <!-- This fixes #12.`\n" in said["body"]
    assert "What was wrong: `it is \\x1b[2K\\u202e ![x](//evil)` (test: `Try b`)\n" in said["body"]
    assert "The model's explanation: ``` `a` was ``b`` ```\n" in said["body"]
    assert said["title"] == "Keep it right"  # one fix is named by its commit
    commit = ("commit-tree", f"{run['head']}^{{tree}}", "-p", run["head"], "-m", "Fix\u202e it")
    strange = repo.git("-c", "author.name=B\u202eob", *commit).strip()
    (found,) = commits(repo, run["head"], strange)
    by = ["B\\u202eob <ann@example.com>", "Ann <ann@example.com>"]
    assert found == {"sha": strange, "subject": "Fix\\u202e it", "by": by}


def test_no_changed_line_and_no_name_of_a_file_can_turn_the_writing_around(shop, pull, tmp_path):
    store, repo, _, _ = shop
    repo.git("config", "core.quotePath", "false")  # many people set this, to read names in their own writing
    folder = repo.export(store.row("select * from runs")["head"], tmp_path / "strange")
    (folder / "a\u202eb.py").write_text("ok = 1  # \u202e\x1b[2K\n")
    store.update("runs", "r1", head=repo.commit("stabilized", folder, "Keep it right"))
    repo.git("remote", "remove", "origin")  # the files are listed before GitHub is asked
    out = pull()[1]
    assert "a\\342\\200\\256b.py" in out and "\n+ok = 1  # <U+202E><U+001B>[2K\n" in out
    assert "\u202e" not in out and "\x1b" not in out


@pytest.mark.parametrize(
    "line",
    [
        "",
        "Close #12",
        "Ask @octocat",
        "Fix gh-12",
        "Fix https://github.com/o/r/issues/12",
        "Fix [skip ci]",
        "Fix \u202eti",
    ],
)
def test_a_line_that_github_acts_on_or_that_hides_something_names_no_commit(line):
    assert subject(line, "rule") == "Fix rule"


def test_the_model_cannot_close_an_issue_with_its_commit(repo, tmp_path):
    def turn(work):
        (work / "app/main.py").write_text("BUGS = {}")
        return {"outcome": "fixed", "explanation": "Did it.", "commit_message": "Close #12"}

    make_fixing_loop(repo, tmp_path, {"b": 1}, [turn])[0].run()
    assert repo.git("log", "-1", "--format=%s", "stabilized").strip() == "Fix rule"


def test_a_saved_run_gives_no_option_to_git_and_no_command_to_the_person(repo, tmp_path):
    """The folder of the runs can come from somebody else."""
    run = {"id": "r1", "base": f"--output={tmp_path}/made", "head": repo.sha("main")}
    for use in (lambda: commits(repo, run["base"], run["head"]), lambda: place(repo, run)):
        with pytest.raises(RepoError, match="has no commit or branch"):
            use()
    assert not list(tmp_path.glob("made*"))
    for to_copy in (to_continue, to_pull):
        assert to_copy("$(sh x)", tmp_path).endswith(" '$(sh x)'")


def test_a_hidden_test_stays_hidden(shop):
    store, repo, _, _ = shop
    run, found = store.row("select * from runs"), facts(store, "r1")
    found["promises"][0]["failed"][0] |= {"hidden": True, "desc": None, "wrong": "status should be 404, but is 200"}
    body = words(found, commits(repo, run["base"], run["head"]), "0.1.0")["body"]
    assert "What was wrong: a hidden test of this promise failed.\n" in body and "404" not in body


def test_a_run_with_very_many_fixes_still_gets_its_pull_request(shop):
    store, repo, _, _ = shop
    run = store.row("select * from runs")
    fixes = commits(repo, run["base"], run["head"]) * 200
    body = words(facts(store, "r1"), fixes, "0.1.0")["body"]
    shown = body.count("### ")
    assert 100 < shown < 400 and len(body) < 65536  # GitHub takes no longer text
    assert f"The text about {400 - shown} more commits did not fit here." in body
    assert body.endswith("run r1")


@pytest.mark.parametrize(
    ("address", "name"),
    [
        ("https://github.com/octocat/shop.git", "octocat/shop"),
        ("https://github.com/octocat/shop/", "octocat/shop"),
        ("https://octocat:secret@github.com/octocat/my.shop", "octocat/my.shop"),
        ("git@github.com:octo-cat/shop_2.git", "octo-cat/shop_2"),
        ("ssh://git@github.com/octocat/shop.git", "octocat/shop"),
        ("ssh://git@ssh.github.com:443/octocat/shop.git", "octocat/shop"),
        ("git@github.com-work:octocat/shop.git", "octocat/shop"),  # how people keep two accounts apart
        ("https://github.com/--repo/shop.git", None),
        ("https://github.com.evil.org/octocat/shop.git", None),
        ("https://evil.org/github.com/octocat/shop", None),
        ("../shop.git", None),
    ],
)
def test_the_origin_of_a_project(repo, address, name):
    repo.git("remote", "add", "origin", address)
    assert origin(repo) == name


def test_the_page_names_the_command_only_when_there_is_something_to_send(shop, tmp_path):
    store, repo, _, _ = shop
    command = f"teruji --state {tmp_path / 'runs'} pull-request r1"
    assert facts(store, "r1")["to_pull"] == command and command in render(facts(store, "r1"))
    store.update("runs", "r1", outcome=None, pid=os.getpid())
    assert facts(store, "r1")["to_pull"] is None  # the run works again
    store.update("runs", "r1", outcome="settled", pid=None)
    repo.git("remote", "remove", "origin")
    assert facts(store, "r1")["to_pull"] is None and "pull request" not in render(facts(store, "r1"))
