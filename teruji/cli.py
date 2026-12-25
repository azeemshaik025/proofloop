import argparse
import json
import platform
import secrets
import signal
import sys
import termios
import time
import traceback
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import asdict, fields
from pathlib import Path
from shlex import quote
from threading import Event, Thread

from teruji import demo, github, page
from teruji.agents import MODELS, Agents, check_key
from teruji.check import check
from teruji.fix import Fixer, recover, unfinished
from teruji.kit import CACHE, AppWontStart, Kit, SetupError
from teruji.loop import STOP, Loop, Settings
from teruji.pack import Pack, PackError, profile_of, read_yaml
from teruji.profile import cli as profile
from teruji.profile.check import changed
from teruji.profile.draft import no_links
from teruji.repo import Repo, RepoError
from teruji.report import exit_code, report, some, state_for, to_fix
from teruji.runs import facts, marked
from teruji.store import Store, StoreError, database
from teruji.suggest import Suggester
from teruji.tools import ready
from teruji.version import version

ISSUES = "https://github.com/terujihq/teruji/issues"
CODES = (
    "Exit codes of `teruji run` and `teruji report`: 0 the run finished and every test passed. "
    "1 a test failed, also if Teruji fixed the bug or the run did not finish. "
    "2 no test failed, but the run did not finish or could not start. "
    "After Ctrl-C or a kill: 128 plus the number of the signal."
)


# In a saved run these may have links of their own: copies of the project, and what an agent wrote in its container
OTHERS = (
    "src/*", "attempts/*/*/src", "attempts/*/*/.partial-*", "attempts/*/*/home", "attempts/*/*/*/home",
    "suggestions/*/work", "suggestions/*/home",
)  # fmt: skip


def saved(state: Path, run_id: str):
    """The runs of a folder, and the one that was asked for."""
    store = Store(state) if database(state) else None
    if store and (run := store.row("select * from runs where id = ?", run_id)):
        no_links(state / run_id, OTHERS)
        return store, run
    newest = [r["id"] for r in store.rows("select id from runs order by started desc limit 3")] if store else []
    there = f"there is no run {run_id} in {state.resolve()}. The newest there: {', '.join(newest)}"
    raise PackError(
        f"{there if newest else f'there are no runs in {state.resolve()}'}. "
        "If your runs are in another folder, put `--state` and that folder right after `teruji`"
    )


def open_pack(path: Path | str) -> Pack:
    """A profile has no pack to run before its check has passed: the check writes it anew, and locks it last."""
    beside = Path(path).absolute().parent
    if (beside / "promises").is_dir():
        no_links(beside)
    if (folder := profile_of(Path(path))) and not (Path(path) / "pack.lock").is_file():
        raise PackError(
            f"the profile in {folder} has not passed its check yet. Your agent finishes it with `teruji profile check`"
        )
    return Pack(path)


def cmd_run(args) -> int:
    """Nothing is made on the disk before everything that was asked for is known to be there."""
    if args.resume:
        store, run = saved(args.state, args.resume)
        if store.working(args.resume):
            raise PackError(f"run {args.resume} is still running. To stop it, run `kill {run['pid']}`")
        run_id, pack, repo = args.resume, open_pack(run["pack"]), Repo(run["repo"])
        if args.fix and not run["fix"]:
            raise PackError(
                f"run {run_id} was started without --fix, and --resume keeps that. "
                f"For fixes, start a new run: {to_fix(run, args.state, repo)}"
            )
        fix = run["fix"] and args.fix is not False
    else:
        if not (args.pack and args.repo):
            raise PackError("needs --profile and --repo, or --resume")
        pack, repo, fix = open_pack(args.pack), Repo(args.repo), bool(args.fix)
        if (folder := profile_of(pack.dir)) and (names := changed(folder)):
            raise PackError(
                f"the profile in {folder} changed after its last check: {', '.join(names)}. "
                "Your agent finishes it with `teruji profile check`"
            )
        run_id = time.strftime("%m%d-%H%M-") + secrets.token_hex(2)
        base = repo.sha(args.ref)
        repo.require_own_commits()
        if repo.has("stabilized") and not repo.contains(base, "stabilized"):
            with repo.alone("stabilized"):  # raises if that run still works
                raise PackError(
                    "the branch `stabilized` has fixes from an earlier run that are not in this commit. To keep them, "
                    "merge it. If you already squashed them in, or do not want them, delete it: "
                    "git branch -D stabilized"
                )
        database(args.state)  # refuses a folder that Teruji does not know, before anyone gets a key for it
    pack.require_lock()
    if fix:
        repo.require_own_branch("stabilized")
        check_key(" To only find bugs, leave out --fix: that needs no key.")
    ready(say)
    with repo.alone("stabilized") if fix else nullcontext():
        settings = {f.name: getattr(args, f.name) for f in fields(Settings) if getattr(args, f.name) is not None}
        if args.resume:
            store.update("runs", run_id, fix=fix)
        else:
            store = Store(args.state)
            if repo.uncommitted(args.state, profile_of(pack.dir) or pack.dir):
                say("Some changes are not committed, so they are not tested.")
            store.start_run(run_id, str(pack.dir), str(repo.path), base, asdict(Settings(**settings)), fix)
        store.reopen(run_id, settings)
        print(f"run {run_id}", flush=True)
        work, models = args.state / run_id, {r: getattr(args, r) for r in MODELS}
        work.mkdir(exist_ok=bool(args.resume))  # a new run never goes on with files that somebody else put there
        searched = json.loads(store.row("select settings from runs where id = ?", run_id)["settings"]).get(
            "hidden_passes", 1
        )
        total = len(pack.scenarios) + (len(pack.hidden) if searched else 0)
        outcome = signalled = None
        try:
            with page.keeping(args.state, run_id, work):
                say(f"Follow it in a browser: {(work / 'report.html').resolve().as_uri()}")
                with watching(args.state, run_id, total):
                    run_pack(store, run_id, pack, repo, work, models, fix, not args.no_suggest)
        except KeyboardInterrupt as stop:
            outcome, signalled = "interrupted", stop
        except Exception as exc:
            outcome = f"stopped: {type(exc).__name__}: {exc}"
            raise
        finally:
            store.end(run_id, outcome)
            page.write(store, run_id, work)
    text = report(store, run_id)
    (work / "report.md").unlink(missing_ok=True)  # it may be a link by now, which must not be followed
    (work / "report.md").write_text(text)
    print(text)
    if signalled:
        return stopped_by(signalled)
    run, code = store.row("select * from runs where id = ?", run_id), exit_code(store, run_id)
    if code == 1 and run["outcome"] == "settled" and not fix and args.call is cmd_run:  # `try` has its own end
        say(
            f"\nTo fix what is broken, run:\n  {to_fix(run, args.state, repo)}\n"
            "That needs an Anthropic API key and sends your code to Anthropic. "
            f"Teruji stops the run when the cost it has counted reaches ${Settings.max_usd:.0f}."
        )
    return code


def stop(number: int, frame) -> None:
    """A kill or a closed terminal ends Teruji the way Ctrl-C does, so that it takes its containers with it."""
    STOP.set()
    raise KeyboardInterrupt(number)


def stopped_by(signalled: KeyboardInterrupt) -> int:
    """What a shell reports for a program that a signal ended."""
    return 128 + (signalled.args[0] if signalled.args else signal.SIGINT)


def progress(store: Store, run_id: str, total: int) -> str:
    ran, failed, runs = store.row(
        "select count(distinct scenario), count(distinct case when not passed then scenario end), count(*) "
        "from results where run_id = ?", run_id,
    )  # fmt: skip
    return f"{ran} of {total} tests have run, {failed} failed. {runs} runs, ${store.spent(run_id):.2f}"


@contextmanager
def watching(state: Path, run_id: str, total: int, every: float = 1, quiet: float = 30):
    """One line that a person sees changing. A file or another program gets only the report on stdout.

    What reads a run without a terminal, such as CI, still has to see that it is alive: stderr gets the line
    every `quiet` seconds, if it changed.
    """
    person, done = sys.stdout.isatty(), Event()

    def show() -> None:
        store = Store(state)  # a connection of its own, because the run saves its steps on the other one
        last = None
        while not done.wait(every if person else quiet):
            line = progress(store, run_id, total)
            if person:
                print(f"\r\033[K{line}", end="", flush=True)
            elif line != last:
                print(line, file=sys.stderr, flush=True)
            last = line

    thread = Thread(target=show, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()
        if person:
            print("\r\033[K", end="", flush=True)


def cmd_try(args) -> int:
    if args.fix:
        check_key(" To only find the bug, leave out --fix: that needs no key.")
    ready(say)
    folder = CACHE / "try" / time.strftime("%m%d-%H%M%S")
    Store(folder)  # first, because runs begin in an empty folder
    pack, repo = demo.make(folder)
    count = len(read_yaml(pack / "rules.yaml"))
    say(
        "The sample app is a blog API. Its docs promise that only the author and editors can see a draft.\n"
        f"One line of its code was just changed, so that anyone can. Teruji now tests {count} promises from the docs."
    )
    args.state, args.pack, args.repo, args.ref, args.resume = folder, pack, repo.path, "HEAD", None
    args.no_suggest = False
    args.passes, args.hidden_passes = 1, 1 if args.fix else 0
    code = cmd_run(args)
    print(f"The app is in {repo.path}\nThe report is {next(folder.glob('*/report.md'), folder)}")
    if repo.has("stabilized"):
        print(f"See the fix: git -C {repo.path} log -p main..stabilized")
    elif code == 1 and not args.fix:
        print(
            f"See the planted bug: git -C {repo.path} show\n"
            "To let the model fix it, run the same command with `--fix`. That needs an Anthropic API key, "
            f"and Teruji stops the run when the cost it has counted reaches ${args.max_usd:.0f}."
        )
    return {0: 1, 1: 0}.get(code, code)  # here the failed test is the planted bug, and finding it is the point


def say(text: str) -> None:
    print(text, flush=True)


def run_pack(
    store: Store, run_id: str, pack: Pack, repo: Repo, work: Path, models: dict, fix: bool = True,
    suggest: bool = False,
) -> str:  # fmt: skip
    settings = Settings(**json.loads(store.row("select settings from runs where id = ?", run_id)["settings"]))
    if fix:
        recover(store, run_id, models)  # before the Kit, which removes what a killed Teruji left in Docker
    left = settings.max_usd - store.spent(run_id)
    with (
        Kit(pack, run_id, work / "evidence") as kit,
        Agents(run_id, models, max_usd=left) if fix else nullcontext() as agents,
    ):
        fixer = Fixer(agents, pack.rules, pack.app["source"]) if fix else None
        suggester = Suggester(agents, pack) if fix and suggest else None
        try:
            return Loop(store, run_id, kit, repo, pack.scenarios, work, fixer, pack.hidden, suggester).run()
        finally:
            if fix:
                with suppress(Exception):  # a person has to see the first error
                    unfinished(store, run_id, agents)


def cmd_report(args) -> int:
    store, _ = saved(args.state, args.run)
    print(report(store, args.run))
    return exit_code(store, args.run)


def cmd_pull_request(args) -> int:
    """Shows all that would become public, and pushes it only after a yes."""
    store, run = saved(args.state, args.run)
    if store.working(args.run):
        raise PackError(f"run {args.run} is still running. When it is over, its fixes can go into a pull request")
    repo = Repo(run["repo"])
    base, head = repo.sha(run["base"]), repo.sha(run["head"])
    fixes = github.commits(repo, base, head)
    if not fixes:
        raise PackError(f"run {args.run} has no fix, so there is nothing to open a pull request for")
    git, one = f"git -C {quote(str(repo.path))}", len(fixes) == 1
    kept = repo.has("stabilized") and repo.contains("stabilized", head)
    where = "on your local branch `stabilized`" if kept else "in your project"
    print(f"Run {args.run} left {some(len(fixes), 'commit')} {where}:")
    print("\n".join(f"  {fix['sha'][:12]} {fix['subject']}" for fix in fixes))
    print(f"\n{github.changed(repo, base, head)}")
    # No git command for it, because the person's own git can show other lines than GitHub gets
    for before, fix in zip([base, *(fix["sha"] for fix in fixes)], fixes, strict=False):
        print(f"{fix['sha'][:12]} {fix['subject']}\n{marked(repo.diff(before, fix['sha']).encode())}")

    to = github.place(repo, run)
    text = github.words(facts(store, args.run), fixes, version())
    place, branch, earlier = f"github.com/{to['repository']}", f"branch {to['branch']}", to["earlier"]
    these = "this commit" if one else f"these {len(fixes)} commits"
    by = " and ".join(dict.fromkeys(name for fix in fixes for name in fix["by"]))
    more = bool(earlier) and earlier["state"] == "OPEN"
    if earlier:
        print(f"This run already has a pull request ({earlier['state'].lower()}): {earlier['url']}\n")
    if to["pushed"] and not more:
        print(f"{place} already has the {branch}.\n")
    print(
        "This command has pushed nothing yet. It has only asked GitHub about this project. "
        f"After your yes, it pushes {these} by {by} to "
        + (
            f"the {branch} of that pull request on {place}, with your GitHub login {to['login']}. "
            "The title and text of the pull request stay as they are.\n"
            if more
            else f"{place} as the {'' if to['pushed'] else 'new '}{branch}, and opens this pull request into "
            f"{to['into']} with your GitHub login {to['login']}:\n\n{text['title']}\n\n{text['body']}\n"
        )
    )
    if to["public"]:
        print(
            f"{place} is public. Everyone can read the pull request at once, while your app still has the "
            f"{'bug' if one else 'bugs'}. If that is a risk, merge the {'fix' if one else 'fixes'} yourself and "
            f"deploy {'it' if one else 'them'} first: {git} merge {'stabilized' if kept else head[:12]}\n"
        )
    if to["actions"]:
        print(
            "Your project's GitHub Actions may run this code, and they can use your project's secrets. "
            f"Read the {'fix' if one else 'fixes'} first.\n"
        )
    wish = f"push to {earlier['url']}" if more else f"open this pull request on {place}"
    if not args.yes and not sys.stdin.isatty():
        print(
            "This command pushed nothing, because there is no terminal to ask in. "
            "If you are a coding agent, show all of this to the person first, and wait for their yes. "
            f"To {wish}, run the same command with --yes."
        )
        return 1
    if not args.yes and not agreed(f"{wish[0].upper()}{wish[1:]}? [y/N] "):
        print("This command pushed nothing and opened no pull request.")
        return 1
    print(github.send(repo, to, head, **text))
    return 0


def agreed(question: str) -> bool:
    termios.tcflush(sys.stdin, termios.TCIFLUSH)  # what was typed before the question is no answer to it
    try:
        return input(question).strip().lower() in ("y", "yes")
    except EOFError:  # Ctrl-D
        return False


def cmd_approve(args) -> int:
    pack = Pack(args.pack)
    no_links(args.state / "check")
    ready(say)
    Store(args.state)  # so that a run knows this folder later
    with Kit(pack, f"check-{secrets.token_hex(2)}", args.state / "check") as kit:
        found = check(kit, pack, Path(args.source))
    broken = {b["scenario"]: b for b in found["broken"]}
    for scenario in (*pack.scenarios, *pack.hidden):
        if scenario.id in broken:
            print(f"The app breaks this now: {scenario.id} ({scenario.desc})")
    if drafted := pack.app.get("drafted"):
        print(f"Written for this profile, not taken from your project: {', '.join(drafted)}")
    print(f"{len(pack.rules)} promises, {len(pack.scenarios)} tests, {len(pack.hidden)} hidden tests\n")
    for rule_id, rule in pack.rules.items():
        guess = "  GUESS, not in its source" if rule_id in found["guesses"] else ""
        print(f"{rule_id}{guess}\n  {rule['source']}: {rule['quote']}")
    stop = [*found["problems"], *found["weak"]]
    if stop:
        print("\nCannot be approved:\n" + "\n".join(f"- {p}" for p in stop))
        return 1
    if not args.yes and input("\nApprove this pack? [y/N] ").strip().lower() != "y":
        return 1
    pack.lock()
    print("Approved and locked.")
    return 0


def crash(exc: Exception) -> str:
    """What to say about a fault in Teruji itself. The whole error goes to a file, for the report of the bug."""
    about = f"teruji {version()}, Python {platform.python_version()}, {platform.platform()}\n{sys.argv[1:]}\n\n"
    whole = about + "".join(traceback.format_exception(exc))
    path = CACHE / "errors" / f"{time.strftime('%m%d-%H%M%S')}.txt"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(whole)
        kept = (
            f"The whole error is in {path}. Add it to your report. "
            "Read it first: it holds your command and the names of your folders"
        )
    except OSError:  # such as a full disk, which may be the fault itself
        kept = f"The whole error:\n{whole}"
    return f"this is a fault in Teruji itself: {type(exc).__name__}: {exc}. Please report it: {ISSUES}\n{kept}"


SETTINGS_HELP = {
    "workers": "tests that run at the same time",
    "passes": "times each test must pass while looking for bugs",
    "hidden_passes": "times each hidden test must pass in the last search. 0 skips it",
    "max_usd": "the run stops when the cost it has counted reaches this many dollars",
    "max_hours": "hours before the run stops",
    "fixers": "sessions with the model that each try to fix a bug",
    "turns": "most turns in one session with the model",
    "fixer_usd": "dollars at which one session with the model stops",
    "resubmissions": "times a rejected fix may be tried again",
}


def add_settings(command) -> None:
    for f in fields(Settings):
        told = f"{SETTINGS_HELP[f.name]} (default {f.default})"
        command.add_argument(f"--{f.name.replace('_', '-')}", type=f.type, default=f.default, help=told)
    for role, model in MODELS.items():
        command.add_argument(f"--{role}", metavar="MODEL", default=model, help=f"model for the {role}")


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="teruji",
        description=(
            "Tests your API backend against the README and docs in your repository. "
            "Where the two disagree, you decide which one is right, and Teruji tests that from then on. "
            "If the app is the wrong one, it can write a fix for you to review."
        ),
        epilog=CODES,
    )
    parser.add_argument("--version", action="version", version=f"teruji {version()}")
    parser.add_argument("--state", type=Path, help="folder where runs are kept: beside a profile, or else `state`")
    commands = parser.add_subparsers(required=True)

    run = commands.add_parser("run", help="test your promises. With --fix, also fix what is broken", epilog=CODES)
    run.add_argument("--profile", type=Path, help="folder with your profile: your promises and their tests")
    run.add_argument("--pack", type=Path, help=argparse.SUPPRESS)  # the folder `pack` inside a profile
    run.add_argument("--repo", type=Path, help="git repository of the app")
    run.add_argument("--ref", default="HEAD", help="commit to start from")
    run.add_argument("--resume", metavar="RUN", help="continue a stopped run. Limits given here replace its old ones")
    add_settings(run)
    run.set_defaults(**{f.name: None for f in fields(Settings)})  # so that a resumed run knows which ones were given
    costs = "also fix what is broken. Needs an Anthropic API key, sends your code to Anthropic and costs money"
    run.add_argument("--fix", action="store_true", default=None, help=costs)
    # What a run does without `--fix`. Profiles that were made ready before there was a `--fix` print it.
    run.add_argument("--no-fix", dest="fix", action="store_false", default=None, help=argparse.SUPPRESS)
    run.add_argument("--no-suggest", action="store_true", help="do not look for missing tests around each fix")
    run.set_defaults(call=cmd_run)

    first = commands.add_parser(
        "try",
        help="see Teruji find a planted bug in our sample app. Needs no API key",
        epilog="Exit codes: 0 the planted bug was found. 1 it was not found. "
        "2 the run did not finish or could not start.",
    )
    costs = "let the model fix it too. Needs an Anthropic API key and costs money"
    first.add_argument("--fix", action="store_true", help=costs)
    first.set_defaults(call=cmd_try, **{f.name: None for f in fields(Settings)}, **MODELS)
    limit = "with --fix, the run stops when the cost it has counted reaches this many dollars. 2 if not given"
    first.add_argument("--max-usd", type=float, default=2, help=limit)

    show = commands.add_parser("report", help="print the report of a run", epilog=CODES)
    show.add_argument("run", help="the id that the run printed when it started")
    show.set_defaults(call=cmd_report)

    pull = commands.add_parser(
        "pull-request",
        help="open a pull request with the fixes of a run, with your own GitHub login. "
        "Shows you the text first, and asks",
        epilog="Exit codes: 0 the pull request is open. 1 it pushed nothing. 2 something is missing or failed.",
    )
    pull.add_argument("run", help="the id that the run printed when it started")
    pull.add_argument(
        "--yes",
        action="store_true",
        help="open it without asking. A coding agent uses it only after the person has seen it all and said yes",
    )
    pull.set_defaults(call=cmd_pull_request)

    profile.add(commands.add_parser("profile", help="write a profile: what your docs promise, with a test for each"))

    approve = commands.add_parser("approve", help="try your promises and tests, show them, and lock them")
    approve.add_argument("pack", type=Path, help="folder with your promises and their tests")
    approve.add_argument("--source", type=Path, required=True, help="folder with the app's code")
    approve.add_argument("--yes", action="store_true", help="approve without asking")
    approve.set_defaults(call=cmd_approve)

    args = parser.parse_args()
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        number = getattr(signal, name, None)
        if number and signal.getsignal(number) is not signal.SIG_IGN:  # `nohup` asks to go on without a terminal
            signal.signal(number, stop)
    try:
        if args.call is cmd_run and args.profile:
            if not (args.profile / "promises").is_dir():
                raise PackError(f"there is no profile in {args.profile.resolve()}: it has no folder `promises`")
            args.pack = args.profile / "pack"
        args.state = args.state or state_for(getattr(args, "pack", None))
        return args.call(args)
    except KeyboardInterrupt as signalled:
        return stopped_by(signalled)
    except (PackError, RepoError, SetupError, AppWontStart, StoreError, github.GitHubError) as exc:
        print(f"teruji: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"teruji: {crash(exc)}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
