import argparse
import json
import secrets
import sys
import tempfile
from functools import partial
from pathlib import Path
from shlex import quote

import yaml

from teruji.agents import KEY_FILE, MODEL, Agents
from teruji.check import WORKERS
from teruji.kit import Kit, SetupError
from teruji.loop import Settings
from teruji.pack import FORMAT, KINDS, PERSON, PackError
from teruji.profile import guide
from teruji.profile.check import MOST, RUNS, VERDICTS, accept, answer, check_profile, later, promise
from teruji.profile.detect import Found, detect, in_words
from teruji.profile.draft import SAVED, charge, draft, listed, secret
from teruji.repo import Repo
from teruji.report import some
from teruji.store import Store
from teruji.tools import ready

say = partial(print, flush=True)  # what reads the output of a long command must see each line at once


def look(source: Path, args) -> tuple[Found, str | None, bool]:
    """Prints what the project is. Returns whether it can be tested."""
    found = detect(source)
    args.without = [s for s in args.without if s in found.services]
    found.services = [s for s in found.services if s not in args.without]
    kind = args.kind or found.kind
    print(found.shown(kind))
    if args.kind and (unlike := found.unlike(args.kind)):
        print(f"\nYou chose {args.kind}, but {unlike}.")
    if problems := found.problems(kind):
        print("\nThis cannot be tested yet:\n" + "\n".join(f"- {p}" for p in problems))
        return found, kind, False
    if found.drafts:
        lacks = " and ".join(guide.LACKS[name] for name in found.drafts)
        print(f"\nThe project has {lacks}. The profile gets its own, and your project stays as it is.")
        print("`teruji profile guide tests` says how.")
    return found, kind, True


def question(found: Found) -> str:
    """What only the person can say. The profile keeps the answer as `kind`, so nobody asks them again."""
    asked = "What kind of project is this?"
    if found.kind:
        seen = f"Here it sees {in_words(found.kind, found.stack())}, because it found {found.kinds[found.kind]}."
        asked = f"{seen} Is that right? If not, what is it?"
    return (
        f"Teruji tests only the API of a project, whatever else it has. {asked}\n\nIf you are an agent, show this "
        "question to the person and wait for their answer. Write nothing before it.\nThen add --kind to the same "
        "command: api-backend if they say that it has an API, or else the kind that they named."
    )


def cmd_look(args) -> int:
    repo = Repo(args.repo)
    with tempfile.TemporaryDirectory() as tmp:
        # An agent's sandbox can protect .env files so well that a copy of one cannot be deleted again
        found, kind, fine = look(repo.export(repo.sha(args.ref), Path(tmp) / "src", skip=secret), args)
    if fine:
        print("\nThis can be tested." + " It has no docs, so ask the person what it promises." * (not found.docs))
    if not args.kind and (fine or kind not in KINDS):
        print(f"\n{question(found)}")
    elif fine:
        print("\nA profile's app.yaml starts with these lines. Correct what is wrong in `stack`:\n")
        lines = {"format": FORMAT, "kind": kind, "stack": found.stack(kind)}
        print(yaml.safe_dump(lines | ({"without": args.without} if args.without else {}), sort_keys=False), end="")
    return 0 if fine else 1


def cmd_guide(args) -> int:
    if not args.part:
        print(guide.steps())
    elif args.part == "promises":
        print(f"# Promises\n\n{guide.PROMISES}")
    else:
        print(f"# Tests\n\n{guide.TESTS}\n\n{guide.FILES}")
    return 0


def series(names: list[str]) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def cmd_check(args) -> int:
    folder, repo = args.profile.absolute(), Repo(args.repo)  # `resolve` would follow a link that must be refused
    done = check_profile(folder, repo, args.ref, args.workers, args.moved, say)
    print(f"Commit {done.commit[:12]}: {done.promises} promises, {done.tests} tests.")
    if repo.uncommitted(folder):
        print("Some changes are not committed, so they are not tested.")
    if (folder / "Dockerfile").is_file():
        print("The app is built from the Dockerfile in the profile, not from one in the project.")
    if done.unlike:
        print(done.unlike)
    for text in listed("These parts of the docs changed since the profile was last ready:", done.changed):
        print(f"\n{text}")
    if count := sum(map(len, done.unquoted.values())):
        these, one = ("this sentence", "it") if count == 1 else (f"these {count} sentences", "one of them")
        print(f"\nNo promise quotes {these}. Does {one} promise something that a request can show?")
        for part, left in done.unquoted.items():
            print(f"\n{part} ({some(len(left), 'sentence')})\n" + "\n".join(f"- {sentence}" for sentence in left))
    for title, names in (
        (
            "A chosen page takes text from these files, and that text is not read with the page. If one of them says "
            "how the app must behave, name it under `docs` in app.yaml:",
            done.included,
        ),
        ("Teruji reads none of these files in the profile, so they change nothing:", done.unused),
        (
            "`expect` was different before the code was read. That is fine if the quote demands the new one. If not, "
            "put the old one back:",
            done.moved,
        ),
        ("Left out, because a person said that the docs are out of date:", done.left_out),
        (
            "A run suggested these tests. Nothing uses them before a person says which ones to add. Then run "
            f"`teruji profile accept {quote(str(folder))}` with the names of those:",
            done.suggested,
        ),
    ):
        for text in listed(title, names):
            print(f"\n{text}")
    if done.must:
        print(f"\nCORRECT\n\n{done.must}")
    if done.waiting:
        print(f"\n{done.waiting} tests have no `steps` yet, so nothing was run.")
    if done.api_file:
        print(f"\n{done.api_name} is out of date, so no test is judged by it and nobody is asked about it.")
        print("The app answers otherwise than that file says:")
        print("\n".join(f"- {line}" for line in done.api_file))
        print("Teruji compares the file with the app again when the file changes.")
    if done.tables:
        print("\nA REFUSED REQUEST CHANGED DATA. No page says whether it may, so nobody is asked. Read the code.")
        print("If the app writes to a table on purpose, such as a last login or a count of failed attempts, name")
        print("the table under `ignore_tables` in app.yaml. Teruji then no longer watches it, so first look at")
        print("every request that is listed for it. If the app doesn't do it on purpose, change nothing: it is")
        print("a bug. Each request is listed once, with a test that sends it.")
        for table, requests in sorted(done.tables.items()):
            print(f"\n{table}:\n" + "\n".join(f"- {request} ({test})" for request, test in sorted(requests.items())))
    if done.decided:
        print("\nTHE APP IS WRONG, so nobody is asked about these. They are in a person's own words, or the person")
        print("accepted the test, or the app answered with a server error or not in time. Read each one again. Correct")
        print("a test that expects something nobody said, and take it out if the error or the wait only comes from")
        print("what the container lacks, such as the internet.")
        show(done.decided)
    if done.ask:
        ask(done.ask, done.room, folder)
    if not done.ready:
        print("\nNOT READY")
        return 1
    wrong = {*done.app_is_wrong, *done.decided} - {*done.crashed}
    kept = {*done.from_person} - {*wrong, *done.crashed, *done.wrote}
    others = done.promises - len({*wrong, *kept, *done.crashed, *done.wrote})
    print(f"\nREADY\n\nTeruji sees {done.sees}.")
    if done.covers:
        pages = {entry.partition(": ")[0] for entry in done.covers if ": " in entry}
        rest = {
            f"{some(done.other_parts, 'other part')} of {'that page' if len(pages) == 1 else 'those pages'}":
                done.other_parts,
            f"{some(done.other_pages, 'other page')} of docs": done.other_pages,
        }  # fmt: skip
        not_yet = " and ".join(text for text, count in rest.items() if count)
        print(f"The profile covers {series(done.covers)}." + f" Not yet: {not_yet}." * bool(not_yet))
    print()
    if wrong:
        print(f"- {some(len(wrong), 'promise')} that the app breaks, as a person confirmed")
    if done.crashed:
        print(f"- {some(len(done.crashed), 'promise')} that the app breaks with a server error or no answer. That is")
        print(f"  always a bug, so nobody was asked: {', '.join(done.crashed)}")
    if done.wrote:
        print(f"- {some(len(done.wrote), 'promise')} where the app refused a request and still changed data. That")
        print(f"  counts as a bug, so nobody was asked: {', '.join(done.wrote)}")
    if kept:
        print(f"- {some(len(kept), 'promise')} that a person made, and the app keeps")
    if others:
        print(f"- {some(others, 'promise')} straight from the docs that the app keeps. Nobody has read them yet.")
        print(f"  They are in {folder / 'promises'}")
    if done.waits:
        print(f"- {some(len(done.waits), 'promise')} for the person to decide about after this run. Until then nothing")
        print(f"  tests or fixes them: {', '.join(done.waits)}")
    if done.api_file:
        print(f"- The API file is out of date in {some(len(done.api_file), 'answer')}, which are listed above.")
    print("\nStart testing with this command. It only finds bugs, and costs nothing:\n")
    print(f"  teruji run --profile {quote(str(folder))} --repo {quote(str(repo.path))}")
    print(f"\nThe reports are kept in {folder / RUNS}")
    print("The command ends with exit code 1 if a test failed. `teruji run --help` explains the others.")
    print(f"\nWith --fix, the model also fixes them. That needs an Anthropic API key in {KEY_FILE}. Teruji stops the")
    print(f"run when the cost it has counted reaches ${Settings.max_usd:g}.")
    print("\nAfter the run, or in a new chat later, the person pastes this into their coding agent:\n")
    print(f"  {guide.after_a_run(folder)}")
    return 0


def ask(about: dict[str, dict], room: int, folder: Path) -> None:
    count = some(len(about), "promise")
    aside = f"  teruji profile later {quote(str(folder))} <promise> <promise> ..."
    if not room:
        print(f"\nThe docs and the app disagree about {count}, but a person answers at most {MOST} questions before a")
        print(f"run. Put {'this promise' if len(about) == 1 else f'these {count}'} aside until then:\n\n{aside}")
    else:
        limit = f"{room} of these " if len(about) > room else ""
        print(f"\nASK A PERSON about {limit}{count}\n")
        print("The docs and the app disagree. First read each quote again, and correct your test if it")
        print("expects something that the quote does not say.")
    if 0 < room < len(about):
        print(f"\nA person answers at most {MOST} questions before a run.", end=" ")
        print(f"Ask about the {room} where the most is at stake:")
        print("someone sees or changes what is not theirs, data is lost or wrong (even if only sometimes), money,")
        print(f"then what most users do every day. Put the other {len(about) - room} aside:\n\n{aside}")
    show(about)
    for id, entry in about.items():
        if entry["crashes"]:
            print(f"\n{some(entry['crashes'], 'more test')} of {id} got a server error or no answer. That is always a")
            print("bug, so give them a promise file of their own. Otherwise an answer about the others could hide it.")


def show(promises: dict[str, dict]) -> None:
    for id, about in promises.items():
        print(f"\n## {id}\n\n{about['source']}: {about['quote']}\n")
        print("\n\n".join(shown[:1500] for shown in about["shown"]))


def cmd_later(args) -> int:
    later(args.profile, args.promises)
    print("Put aside. The check lists them again after the next run.")
    return 0


def cmd_accept(args) -> int:
    accept(args.profile, args.tests)
    print(f"{some(len(args.tests), 'test')} added. The others are declined. Run the check again.")
    return 0


def cmd_answer(args) -> int:
    if args.verdict == "app" and args.today:
        raise PackError("--today goes with `docs`. With `app`, the docs say what is right")
    answer(args.profile, args.promise, args.verdict, args.asked, args.said)
    print(f"{args.promise}: {VERDICTS[args.verdict]}. Asked again when its quote or its tests change.")
    if args.today:
        return keep(args.profile, args.today)
    if args.verdict == "docs":
        print("Nothing tests this from now on. If the person said what is right today, run this again with --today.")
    return 0


def keep(profile: Path, said: str) -> int:
    print(f"Kept. Write a promise with `source: {PERSON}` and this quote:\n{promise(profile, said)}")
    return 0


def cmd_promise(args) -> int:
    return keep(args.profile, args.said)


def cmd_write(args) -> int:
    if not args.resume and args.out.exists() and any(args.out.iterdir()):
        raise PackError(f"{args.out} is not empty")
    name, repo = args.resume or f"profile-{secrets.token_hex(2)}", Repo(args.repo)
    work = args.state / name
    if args.resume and not (work / SAVED).is_file():
        raise PackError(f"there is no draft to go on with in {work}")
    Store(args.state)  # refuses a folder that Teruji does not know, before a draft in it is read
    source = work / "src" if args.resume else repo.export(repo.sha(args.ref), work / "src")
    found, kind, fine = look(source, args)
    if not fine:
        return 1
    if not found.docs:
        raise PackError("the promises come from the docs, and there are none. Write down what the app promises")
    if not args.yes and not sys.stdin.isatty():
        raise PackError("this costs money, and nobody can say yes to that here. Run it in a terminal, or add --yes")
    asked = (
        f"\nTeruji sees {in_words(kind, found.stack(kind))}. Is that right, and shall the model write a profile "
        "for it?\nThat is paid with your Anthropic API key and sends your code to Anthropic. Teruji stops when the "
        f"cost it has counted reaches ${args.max_usd:g}. [y/N] "
    )
    if not args.yes and input(asked).strip().lower() != "y":
        return 1
    ready(print)
    print(f"\nIf this stops early, add --resume {name} to go on without paying again for what is done.")
    spent = json.loads((work / SAVED).read_text())["spent"] if args.resume else 0
    with Agents(name, {"profiler": args.model}, max_usd=args.max_usd - spent) as agents:
        try:
            done, answers = draft(
                agents, source, args.out, work, lambda pack: Kit(pack, name, work / "runs"), args.max_usd, found, kind,
                say, workers=args.workers,
            )  # fmt: skip
        finally:  # a stop leaves calls to the model that no answer holds
            spent = charge(work, spent + sum(agents.counted().values()))
            print(f"\nThis has cost ${spent:.2f} so far. Notes: {work}")
    if answers:
        print(answers[-1].data["summary"] if answers[-1].data else answers[-1].problem)
    print(f"Next: teruji approve {args.out} --source {source}" if done else "The profile still has problems.")
    return 0 if done else 1


def run(args) -> int:
    try:
        return args.do(args)
    except RuntimeError as exc:  # such as from git
        raise SetupError(str(exc)) from exc


def add(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(call=run)
    commands = parser.add_subparsers(required=True, metavar="command")

    def command(name: str, call, about: str, listed: bool = True) -> argparse.ArgumentParser:
        made = commands.add_parser(name, description=about, **({"help": about} if listed else {}))
        made.set_defaults(do=call)
        return made

    seen = command("look", cmd_look, "say what a project is, and whether it can be tested")
    # A second way to the same result, which costs money. The help does not list it
    paid = command("write", cmd_write, "have the model write a profile, paid with your Anthropic API key", listed=False)
    for made in (seen, paid):
        made.add_argument("repo", type=Path, help="git repository to profile")
        made.add_argument(
            "--kind",
            type=lambda said: said.strip().lower().replace(" ", "-"),
            help="what the project is, as the person says it: api-backend if it has an API",
        )
        made.add_argument(
            "--without", action="append", default=[], metavar="SERVICE", help="a service it can run without"
        )
    told = command("guide", cmd_guide, "print how to write a profile")
    told.add_argument(
        "part",
        nargs="?",
        choices=("promises", "tests"),
        help="all steps if left out. Then promises, from the docs, and tests, with the code",
    )

    tried = command("check", cmd_check, "compare a profile with the docs and the running app, at no cost")
    tried.add_argument("profile", type=Path, help="folder of the profile, outside the project")
    tried.add_argument("--repo", type=Path, required=True, help="git repository of the project")
    tried.add_argument("--moved", action="store_true", help="the project is the same one, in a new folder")
    for made in (seen, paid, tried):
        made.add_argument("--ref", default="HEAD", help="commit to read")
    for made in (paid, tried):
        made.add_argument("--workers", type=int, default=WORKERS, help="copies of the app tested at the same time")

    told = command("answer", cmd_answer, "keep what a person said where the docs and the app disagree")
    told.add_argument("profile", type=Path, help="folder of the profile")
    told.add_argument("promise", help="the name of its file, without .yml")
    told.add_argument("verdict", choices=VERDICTS, help="which one is wrong")
    told.add_argument("--asked", required=True, help="the question with its choices, as the person saw it")
    told.add_argument("--said", required=True, help="the person's reply, word for word")
    told.add_argument("--today", help="with `docs`: what is right today, as the chosen answer said it")

    aside = command("later", cmd_later, "put disagreements aside until the next run is over")
    aside.add_argument("profile", type=Path, help="folder of the profile")
    aside.add_argument("promises", nargs="+", metavar="promise", help="the name of its file, without .yml")

    added = command("accept", cmd_accept, "add the suggested tests that a person chose, and decline the others")
    added.add_argument("profile", type=Path, help="folder of the profile")
    added.add_argument("tests", nargs="*", metavar="test", help="its name, as the check shows it. None declines all")

    kept = command("promise", cmd_promise, "keep something that the app must do, in a person's own words")
    kept.add_argument("profile", type=Path, help="folder of the profile")
    kept.add_argument("said", help="the person's own words")

    paid.add_argument("out", type=Path, help="new folder for the profile")
    paid.add_argument("--max-usd", type=float, default=10, help="for the whole draft, also when it is resumed")
    paid.add_argument("--resume", metavar="RUN", help="go on with a draft that stopped, such as profile-1a2b")
    paid.add_argument("--model", default=MODEL)
    paid.add_argument("--yes", action="store_true", help="do not ask about the kind, nor before spending money")
