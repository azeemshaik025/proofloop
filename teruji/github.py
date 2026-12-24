"""A pull request with the fixes of a run, through the `gh` that the person is signed in with. No token comes here."""

import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from shlex import quote
from tempfile import TemporaryDirectory
from urllib.parse import quote as in_url

from teruji.pack import PERSON, squash
from teruji.repo import Repo
from teruji.report import some

# With the login in it, git takes no other one that the person has saved, such as in ~/.netrc
PUSH = "https://{login}@github.com/{name}.git"
ADDRESS = re.compile(
    r"(?:https?://(?:[^/@]+@)?github\.com/|(?:ssh://)?git@(?:ssh\.)?github\.com(?:-[\w.-]+)?(?::\d+)?[:/])"
    r"([A-Za-z0-9][\w-]*)/([\w.-]+?)(?:\.git)?/?"
)
PULL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
# Nobody may be there to answer a question, and no editor may answer it with a login of its own. With a GH_HOST, `gh`
# does not say any more that nobody is signed in
QUIET = {"GH_HOST": "", "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1",
         "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": ""}  # fmt: skip
SIGN_IN = "gh auth login"
ROOM = 60_000  # GitHub takes no text over 65,536 characters
WHERE = """query($owner: String!, $name: String!, $branch: String!, $ref: String!) {
  viewer { login }
  repository(owner: $owner, name: $name) {
    nameWithOwner isPrivate viewerPermission defaultBranchRef { name }
    ref(qualifiedName: $ref) { name }
    workflows: object(expression: "HEAD:.github/workflows") { __typename }
    pullRequests(headRefName: $branch, last: 100) { nodes { url state isCrossRepository } }
  }
}"""


class GitHubError(RuntimeError):
    """What stands between a run and its pull request, and what the person can do about it."""

    def __init__(self, problem: str, do: str, *commands: str) -> None:
        super().__init__("\n".join([f"{problem}. {do}", *(f"  {command}" for command in commands)]))
        self.problem, self.do, self.commands = problem, do, commands


def ask(command: list[str], seconds: float, text: str = "", **env: str) -> subprocess.CompletedProcess:
    """Runs one program. No shell reads its arguments, so none of them can become a command.

    It runs in an empty folder: the person can stand in a project that has hooks and settings for git.
    """
    with TemporaryDirectory() as empty:
        try:
            return subprocess.run(
                command, input=text, capture_output=True, encoding="utf-8", errors="replace", timeout=seconds,
                env=os.environ | QUIET | env, cwd=empty,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            late = f"`{command[0]}` did not finish in {seconds:.0f} seconds"
            return subprocess.CompletedProcess(command, 1, "", late)


def said(done: subprocess.CompletedProcess) -> str:
    """What a program that failed printed. Its last line alone seldom has the reason."""
    return (done.stderr or done.stdout).strip()[-2000:] or f"nothing, exit code {done.returncode}"


def shown(text: str) -> str:
    """Text of others in one line. A character that moves the cursor or turns the writing around becomes its code."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in squash(text))


@contextmanager
def as_sent(repo: Repo, base: str) -> Iterator[tuple[Repo, dict[str, str]]]:
    """A repository of our own with the commits of a run as GitHub gets them, and what makes git work there.

    The project's own can hide a commit or show another in its place, and its settings can name a proxy, which would
    read the login.
    """
    with repo.plain() as (own, env):
        # The history ends at the tested commit, because GitHub has that one. Else git would send all of it again as
        # soon as GitHub has a commit that this project does not know
        (own.path / "shallow").write_text(f"{base}\n")
        yield own, env


def commits(repo: Repo, base: str, head: str) -> list[dict]:
    """The fixes of a run: the commits between the one that it started from and the last one that it kept."""
    base = repo.sha(base)
    with as_sent(repo, base) as (own, env):
        log = own.git("log", "--reverse", "-z", "--format=%H%n%an <%ae>%n%cn <%ce>%n%s", f"{base}..{head}", env=env)
    found = (entry.split("\n") for entry in log.split("\0") if entry)
    return [
        {"sha": sha, "subject": shown(subject), "by": list(dict.fromkeys((shown(author), shown(committer))))}
        for sha, author, committer, subject in found
    ]


def changed(repo: Repo, base: str, head: str) -> str:
    """The files that these commits change, as git lists them."""
    with as_sent(repo, base) as (own, env):
        return own.git("-c", "core.quotePath=true", "diff", "--stat", base, head, env=env)


def origin(repo: Repo) -> str | None:
    """The owner/name on github.com that the project comes from."""
    # As git uses it, and as it is written down: a person's own git settings can turn one into the other
    for command in (("remote", "get-url", "origin"), ("config", "--get", "remote.origin.url")):
        try:
            if found := ADDRESS.fullmatch(repo.git(*command).strip()):
                return "/".join(found.groups())
        except RuntimeError:  # there is no `origin`
            continue
    return None


def holds(name: str, branch: str, sha: str) -> bool:
    """Whether a branch on GitHub has a commit. This computer only knows what was there when it last looked."""
    asked = ask(["gh", "api", f"repos/{name}/compare/{in_url(branch, safe='')}...{sha}?per_page=1",
                 "--hostname=github.com", "--jq=.ahead_by"], 30)  # fmt: skip
    if asked.returncode and "HTTP 404" not in asked.stderr:
        raise GitHubError(f"GitHub did not show github.com/{name}", f"gh says: {said(asked)}")
    return asked.stdout.strip() == "0"


def place(repo: Repo, run) -> dict:
    """Where the pull request of a run goes, and whose login opens it. It only asks, and says what is missing."""
    name, branch = origin(repo), f"teruji-{run['id']}"
    base, head = repo.sha(run["base"]), repo.sha(run["head"])
    if not name:
        raise GitHubError(
            "This project has no `origin` on github.com, so there is no place for a pull request",
            "Merge the fix yourself, or push it to where your project lives.",
        )
    if not shutil.which("gh"):
        raise GitHubError(
            "The `gh` command is not on this computer",
            "Teruji opens the pull request with your own GitHub login, through `gh`. "
            "Install it from https://cli.github.com, and sign in:",
            SIGN_IN,
        )
    owner, _, project = name.partition("/")
    asked = ask(["gh", "api", "graphql", "--hostname=github.com", f"--raw-field=query={WHERE}",
                 f"--raw-field=owner={owner}", f"--raw-field=name={project}", f"--raw-field=branch={branch}",
                 f"--raw-field=ref=refs/heads/{branch}"], 30)  # fmt: skip
    if asked.returncode == 4:  # how `gh` says that nobody is signed in
        raise GitHubError(
            "`gh` is not signed in to GitHub",
            "Sign in once. Teruji uses that login, and never sees its password or token:",
            SIGN_IN,
        )
    if asked.returncode:
        raise GitHubError(f"GitHub did not show github.com/{name}", f"gh says: {said(asked)}")
    seen = json.loads(asked.stdout)["data"]
    login, there = seen["viewer"]["login"], seen["repository"]
    name = there["nameWithOwner"]  # GitHub also answers to the name that a project had before
    if there["viewerPermission"] in ("READ", "TRIAGE"):
        raise GitHubError(
            f"Your login {login} can read github.com/{name}, but can't push to it",
            "Push `stabilized` to your own fork and open it from there, or sign in with a login that can push:",
            SIGN_IN,
        )
    known = repo.git("for-each-ref", "--format=%(refname:lstrip=3)", "--contains", base, "refs/remotes/origin").split()
    main = (there["defaultBranchRef"] or {}).get("name")
    choices = [main] * bool(main) + [other for other in sorted(known) if other not in ("HEAD", main)]
    into = next((choice for choice in choices if holds(name, choice, base)), None)
    if not into:
        raise GitHubError(
            "On GitHub, Teruji did not find the commit that this run tested",
            "The pull request would also publish your own commits that are not pushed yet. Push them first:",
            f"git -C {quote(str(repo.path))} push",
        )
    if holds(name, into, head):
        raise GitHubError(
            f"The branch {into} of github.com/{name} already has all fixes of this run",
            "There is nothing left to open a pull request for.",
        )
    # Everyone can open one from their own copy of the project, with a branch that has this name too
    ours = [pull for pull in there["pullRequests"]["nodes"] if not pull["isCrossRepository"]]
    # GitHub runs those of the fixed commit, and those that its main branch got since
    with as_sent(repo, base) as (own, env):
        actions = there["workflows"] or own.git("ls-tree", "--name-only", head, ".github/workflows/", env=env)
    return {"repository": name, "public": not there["isPrivate"], "into": into, "login": login, "branch": branch,
            "base": base, "pushed": bool(there["ref"]), "earlier": ours[-1] if ours else None,
            "actions": bool(actions)}  # fmt: skip


def quoted(text: str) -> str:
    """Words of the docs, the app or the model, as code: GitHub reads no @name, no "fixes #12" and no HTML in it."""
    text = shown(text)
    ticks = "`" * (1 + max(map(len, re.findall("`+", text)), default=0))
    return f"{ticks} {text} {ticks}" if "`" in text else f"`{text}`"


def about(sha: str, promise: dict, test: dict, tried: dict) -> str:
    """One fix: the promise that was broken, and what the fix had to pass."""
    new, others, hidden = (tried["checks"][name] for name in ("new", "others", "hidden"))
    source = "" if promise["source"] in (None, PERSON) else f", from {quoted(promise['source'])}"
    wrong = quoted(test["wrong"]) + (f" (test: {quoted(test['desc'])})" if test["desc"] else "")
    if test["hidden"]:  # what it does stays hidden from the next fix, which can read this text
        wrong = "a hidden test of this promise failed."
    checks = [f"- The test that failed passes now: {new[1]} of {new[0]} runs."]
    if ran := others[0] + tried["already_failing"]:
        rest = f", and {tried['already_failing']} failed before it too" if tried["already_failing"] else ""
        checks += [f"- No other test fails because of it: {others[1]} of {ran} pass{rest}."]
    if hidden[0]:
        checks += [
            f"- Tests that were hidden from the model while it wrote the code pass too: {hidden[1]} of {hidden[0]}."
        ]
    checks += ["- A second session with the model, not a person, reviewed the code and had no objection."]
    return (
        f"Commit {sha[:12]}. The promise{source}:\n\n> {quoted(promise['quote'] or promise['id'])}\n\n"
        f"What was wrong: {wrong}\n\nThe model's explanation: {quoted(tried['summary'])}\n\n"
        "Teruji kept this commit after these checks:\n\n" + "\n".join(checks)
    )


def words(facts: dict, fixes: list[dict], version: str) -> dict:
    """The title and the text of the pull request."""
    broken = [p for p in facts["promises"] if p["failed"]]
    fixed = sum(p["state"] == "fixed" for p in broken)
    tries = ((p, t, a) for p in broken for t in p["failed"] for a in t["attempts"])
    kept = {a["commit"]: (p, t, a) for p, t, a in tries if a["state"] == "merged"}
    one, several = len(broken) == 1, len(fixes) > 1
    if fixed == len(broken):
        these = "it" if one else "them"
    else:
        these = f"{fixed} of them" if fixed else f"only a part of {'it' if one else 'that'}"
    ran = f" The run did not finish. {facts['tests']['ran']} of its {facts['tests']['total']} tests ran."
    text = (
        "[Teruji](https://github.com/terujihq/teruji) tests whether an app keeps its promises, such as the ones in "
        f"its docs. It found {some(len(broken), 'broken promise')}, and this pull request fixes {these}."
        f"{ran if facts['state'] == 'stopped' else ''}{' Each fix is one commit.' if several else ''}\n\n"
        "A language model wrote the code, so read it before you merge. "
        "All tests below are Teruji's own, not the ones in this repository."
    )
    for n, fix in enumerate(fixes):
        part = f"\n\n### {quoted(fix['subject'])}" if several else ""
        part += "\n\n" + about(fix["sha"], *kept[fix["sha"]])
        if len(text) + len(part) > ROOM:
            text += f"\n\nThe text about {some(len(fixes) - n, 'more commit')} did not fit here."
            break
        text += part
    return {
        "title": f"Fix {len(fixes)} bugs that Teruji found" if several else fixes[0]["subject"],
        "body": f"{text}\n\n---\nTeruji {version}, run {facts['run']}",
    }


def send(repo: Repo, to: dict, head: str, title: str, body: str) -> str:
    """Pushes one commit as a branch of its own, and opens a pull request for it, unless one is open. Its address."""
    name, branch = to["repository"], to["branch"]
    address = PUSH.format(login=in_url(to["login"], safe=""), name=name)
    with as_sent(repo, to["base"]) as (_, env):
        pushed = ask(
            ["git", "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
             # The person's settings count. They can turn this address into another, or into a login nobody was shown
             "-c", f"url.{address}.pushInsteadOf={address}",
             "push", "--recurse-submodules=no", address, f"{head}:refs/heads/{branch}"],
            600, **env,
        )  # fmt: skip
    if pushed.returncode:
        raise GitHubError(f"The branch {branch} could not be pushed to github.com/{name}", f"git says:\n{said(pushed)}")
    if to["earlier"] and to["earlier"]["state"] == "OPEN":
        return to["earlier"]["url"]
    # Each value stands in its option, so that none can be read as an option itself
    opened = ask(["gh", "pr", "create", f"--repo=github.com/{name}", f"--base={to['into']}", f"--head={branch}",
                  f"--title={title}", "--body-file=-"], 120, body)  # fmt: skip
    if found := PULL.search(opened.stdout):
        return found[0]
    raise GitHubError(
        f"The branch {branch} was pushed, but the pull request was not opened",
        f"gh says: {said(opened)}\n"
        f"You can open it yourself: https://github.com/{name}/compare/{in_url(to['into'])}...{branch}",
    )
