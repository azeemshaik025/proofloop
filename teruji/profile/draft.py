"""Drafts a repo pack. An agent writes it from the repository's docs, and code checks it until nothing is wrong."""

import json
import shutil
from collections.abc import Callable, Collection
from pathlib import Path

import yaml

from teruji.agents import SUMMARY, Agents, Answer, ModelError, secret
from teruji.check import WORKERS, check
from teruji.kit import AppWontStart, Kit
from teruji.pack import LARGEST, PROMISES, Pack, PackError, read_yaml, readable, require_little, squash
from teruji.profile import guide
from teruji.profile.detect import Found, spec

ROUNDS = 5
TURNS = 200
SHOWN = 40
SAVED = "draft.json"  # what it takes to go on with a draft
RUNS = "runs"  # where the runs of a profile are kept, beside its pack
LEAST = {"tests": 1, "hidden": 2}
ANY = dict.fromkeys(
    ("get", "put", "post", "delete", "options", "head", "patch", "trace"),
    {"responses": {"default": {"description": "any answer"}}},
)
# An API file that judges no answer, for a project whose own is out of date. A path has at most 16 parts in it.
BLIND = {
    "openapi": "3.0.3",
    "info": {"title": "Any answer", "version": "1"},
    "paths": {"/" + "/".join(f"{{p{n}}}" for n in range(1, parts + 1)): ANY for parts in range(17)},
}

PROFILER = f"""You write a Teruji profile for an HTTP API backend: what its docs promise, with tests for each promise. \
The repository is in /work/repo, read-only. Write the profile in /work/pack.

Work in this order:

1. Read the docs, and nothing else. Write every promise with the `desc` and `expect` of its tests.
2. Then read the code, to start the app and to reach what each test needs. Write app.yaml and the `steps`. What a test \
expects stays as it is.
3. Then read the code for input that could break a promise, and add tests for it. The docs decide the answer, the code \
suggests the question.

You get the results of a check after each answer. Write many files per turn. When the profile is complete, answer with \
a short summary.

# Promises

{guide.PROMISES}

# Tests

{guide.TESTS}"""


def drafting(found: Found) -> list[str]:
    """What to ask the agent for, besides the promises."""
    asked = {name: f"The repository has {guide.LACKS[name]}, so {guide.DRAFTS[name]}" for name in found.drafts}
    if "Dockerfile" in asked and found.dockerfile:
        asked["Dockerfile"] += f"\n- Start from {found.dockerfile}."
    if "openapi.yml" in asked and found.old_openapi:
        asked["openapi.yml"] += (
            f"\n- Start by converting {found.old_openapi}. Where the code differs from it, keep what that file says: "
            "the difference is a bug that the tests must find."
        )
    return list(asked.values())


def hidden_from_ai(repo: Path) -> str:
    return ", ".join(sorted(str(p.relative_to(repo)) for p in repo.rglob(".env*") if secret(p.name)))


def first_prompt(found: Found, kind: str, withheld: str) -> str:
    parts = [f"Code found this in the repository:\n\n{found.shown(kind)}"]
    if unknown := [k for k, v in found.stack(kind).items() if not v]:
        parts.append(f"Find out {', '.join(unknown)} yourself, and add them to app.yaml under `stack:`.")
    if withheld:
        parts.append(f"The repository also has {withheld}. You cannot see it, because it may hold secrets.")
    return "\n\n".join([*parts, *drafting(found), "Write the profile."])


def described(app: dict, profile: dict) -> dict:
    """app.yaml with what code found about the project. The agent only fills in what code did not find."""
    guessed = app.get("stack") if isinstance(app.get("stack"), dict) else {}
    stack = {k: v or guessed.get(k) for k, v in profile["stack"].items()}
    own = ("memory", "crash_patterns")  # a guess from the language, so what the profile says is better
    return {**profile, "stack": stack, **{k: v for k, v in app.items() if k not in profile or k in own}}


def no_links(folder: Path, but: Collection[str] = (".state/src/*", f"{RUNS}/*")) -> None:
    """Refuses a folder with a link in it, before Teruji reads, writes or deletes where that leads.

    Not inside the folders that `but` names, such as a copy of the project, which may have links of its own."""

    def unreadable(exc: OSError) -> None:
        if not isinstance(exc, FileNotFoundError):  # not made yet, or gone since: another command works there
            raise PackError(f"cannot look for links in {exc.filename}: {exc.strerror}")

    # ponytail: a link that is made while a command runs is not seen
    for where, folders, files in folder.walk(on_error=unreadable):
        for path in (where, *(where / name for name in files)):  # a link to a folder is among the files
            if path.is_symlink():
                name = path if path == folder else path.relative_to(folder)
                raise PackError(
                    f"{name} is a link. A profile and its runs have none, because Teruji writes and deletes in them. "
                    "Put the file or folder itself there, or take the link out"
                )
            if path.is_fifo():  # opening one waits for ever
                raise PackError(f"{path.relative_to(folder)} is a named pipe, not a file. Take it out")
        inside = where.relative_to(folder)
        folders[:] = [name for name in folders if not any((inside / name).full_match(other) for other in but)]


def read_promises(folder: Path) -> tuple[dict[str, dict], list[str], list[str]]:
    """Every promise by its id, what is wrong with the files, and the tests that have no steps yet."""
    promises, wrong, waiting = {}, [], []
    files = sorted((folder / "promises").glob("*.yml"))
    require_little(sum(path.stat().st_size for path in files), "the files in promises/ together")
    for path in files:
        try:
            data = read_yaml(path)
        except PackError as exc:
            wrong.append(str(exc))
            continue
        wrong += [f"{path.name}: unknown key `{k}`" for k in data.keys() - {"source", "quote", *LEAST}]
        for group, least in LEAST.items():
            tests = data.get(group) or {}
            if not (isinstance(tests, dict) and all(isinstance(t, dict) for t in tests.values())):
                wrong.append(f"{path.name}: `{group}` must hold named tests")
                tests = {}
            elif len(tests) < least:
                wrong.append(f"{path.name}: needs at least {least} in `{group}`, has {len(tests)}")
            for name, test in tests.items():
                if missing := [k for k in ("desc", "expect") if not test.get(k)]:
                    wrong.append(f"{path.name}: {name} needs `{'` and `'.join(missing)}`")
                if not test.get("steps"):
                    waiting.append(f"{path.name}: {name}")
            data[group] = tests
        promises[path.stem] = {**data, "source": str(data.get("source")), "quote": squash(str(data.get("quote")))}
    if not promises and not wrong:
        wrong.append("there are no files in promises/")
    return promises, wrong, waiting


def expand(
    draft: Path, repo: Path, out: Path, profile: dict, without: Collection[str] = (), blind: bool = False
) -> None:
    """Writes a profile, which has one file per promise, as a pack. Leaves out the promises in `without`.

    With `blind`, no answer is compared with the API file.
    """
    app = described(read_yaml(draft / "app.yaml"), profile)
    promises, wrong, waiting = read_promises(draft)
    if wrong := [*wrong, *(f"{test} needs `steps`" for test in waiting)]:
        raise PackError("\n".join(["", *(f"- {w}" for w in wrong)]))
    for folder in ("scenarios", "hidden"):
        shutil.rmtree(out / folder, ignore_errors=True)
        (out / folder).mkdir(parents=True)
    for old in ("Dockerfile", *out.glob("openapi.*")):  # of an earlier check, when the project had other files
        (out / old).unlink(missing_ok=True)
    # The profile's own Dockerfile comes first, because the project's may need what is not in the repository
    own = {*profile["drafted"], *["Dockerfile"] * (draft / "Dockerfile").is_file()}
    app["drafted"] = [name for name in ("Dockerfile", "openapi.yml") if name in own]
    for name in app["drafted"]:
        if not (draft / name).is_file():
            raise PackError(f"{name} is missing. The repository has none, so write it")
        shutil.copy(readable(draft / name), out / name)
    if "openapi.yml" in app["drafted"]:
        if (spec(out / "openapi.yml") or [0])[0] != 3:
            raise PackError("openapi.yml is not an OpenAPI 3 file with paths")
        app["openapi"] = "openapi.yml"
    else:
        theirs = (repo / str(app.get("openapi"))).resolve()
        if not (theirs.is_relative_to(repo.resolve()) and theirs.is_file()):
            raise PackError(f"app.yaml: openapi: {app.get('openapi')} is not a file in the repository")
        app["openapi"] = f"openapi{theirs.suffix}"
        shutil.copy(readable(theirs), out / app["openapi"])
    if blind:
        (out / app["openapi"]).unlink()
        app["openapi"] = "openapi.yml"
        (out / "openapi.yml").write_text(json.dumps(BLIND, indent=1) + "\n")
    promises = {k: v for k, v in promises.items() if k not in without}
    for id, promise in promises.items():
        for group, folder in (("tests", "scenarios"), ("hidden", "hidden")):
            for name, test in promise[group].items():
                body = {k: v for k, v in test.items() if k not in ("desc", "expect")}
                desc = f"{str(test['desc']).rstrip('.')}. Expected: {test['expect']}"
                write(out / folder / f"{id}--{name}.yml", {"desc": desc, "labels": [id], **body})
    write(out / "app.yaml", app)
    write(out / "rules.yaml", {k: {"source": p["source"], "quote": p["quote"]} for k, p in promises.items()})
    for name in ("repo.md", PROMISES):
        (out / name).unlink(missing_ok=True)
        if (draft / name).is_file():
            shutil.copy(readable(draft / name), out / name)


def write(path: Path, data: dict) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=1000))


def listed(title: str, items: list[str]) -> list[str]:
    more = [f"- and {len(items) - SHOWN} more"] if len(items) > SHOWN else []
    return [title + "\n" + "\n".join([f"- {i}" for i in items[:SHOWN]] + more)] if items else []


RESETS = "two resets gave different data"  # as `teruji.check` says it. The names of the tables can follow
DIFFERENT = (
    "The app started twice on the same fresh database and left different data{}. If GET {} writes to the database, "
    "give `health` another address. If the app writes something by chance when it starts, such as an admin with a "
    "random password or the time, name those tables in app.yaml, and they are not watched: `ignore_tables: [settings]`."
)


def examine(
    kit_for: Callable[[Pack], Kit], out: Path, source: Path, settled: set[str], spec_from_code: bool,
    workers: int = WORKERS, version: str = "", progress: Callable[[int, int], None] = lambda ran, of: None,
) -> tuple[str, dict[str, dict]]:  # fmt: skip
    """What the agent must correct, and the tests that the app fails."""
    try:
        pack = Pack(out)
        if problems := pack.problems():
            return listed("The profile is not valid.", problems)[0], {}
        with kit_for(pack) as kit:
            found = check(kit, pack, source, settled, workers, version, progress)
    except AppWontStart as exc:
        if exc.stage == "start":
            return (
                f"The app gave no answer below 500 to GET {pack.app['health']} on port {pack.app['port']}. If its log "
                "below shows no error, it listens on another port, or only on 127.0.0.1 inside its container: it must "
                "listen on 0.0.0.0. If the project's own Dockerfile starts it that way, write a Dockerfile beside "
                f"app.yaml. It is used in its place, and the project stays as it is. {exc}"
            ), {}
        if exc.stage != "build":
            return f"The app does not start with what you wrote. {exc}", {}
        if (out / "Dockerfile").is_file():
            return f"The app cannot be built from the Dockerfile that you wrote. {exc}", {}
        return (
            "The app cannot be built from the project's own Dockerfile. If that one needs what is not in the "
            "repository, such as a program that another step builds, write a Dockerfile beside app.yaml. It is used "
            f"in its place, and the project stays as it is. {exc}"
        ), {}
    broken = {b["scenario"]: b for b in found["broken"]}
    # Such a file describes the code, so an answer that differs from it is a mistake in the file and never a bug
    differs = [b["scenario"] for b in found["broken"] if spec_from_code and b["validators"] == ["api spec"]]
    must = [
        *listed("The profile is not valid.", [p for p in found["problems"] if not p.startswith(RESETS)]),
        *[
            DIFFERENT.format(p.removeprefix(RESETS), pack.app["health"])
            for p in found["problems"]
            if p.startswith(RESETS)
        ],
        *listed("These quotes are not in their source file. Copy them exactly.", found["guesses"]),
        *listed(
            "These tests notice nothing. The check ran each again and changed the app's answer to the step that is "
            "named: another status, or another value everywhere in the body and in the headers. The test still passed. "
            "Let the `test` of that step compare a value of the answer with what `expect` says. The guide shows three "
            'such tests under "What the check does".',
            found["weak"],
        ),
        *listed(
            "These answers differ from the openapi.yml you wrote. Correct openapi.yml, so that it says what the app "
            "answers.",
            [f"{name}\n{broken.pop(name)['shown']}" for name in differs],
        ),
    ]
    return "\n\n".join(must), broken


def charge(work: Path, usd: float) -> float:
    """What a draft has cost, kept for its next start: `usd`, or what its answers say if Docker could not say more."""
    if not (saved := work / SAVED).is_file():
        return usd
    kept = json.loads(saved.read_text())
    kept["spent"] = max(kept["spent"], usd)
    saved.write_text(json.dumps(kept))
    return kept["spent"]


def draft(
    agents: Agents, repo: Path, out: Path, work: Path, kit_for: Callable[[Pack], Kit], max_usd: float,
    found: Found, kind: str, say: Callable[[str], None], workers: int = WORKERS,
) -> tuple[bool, list[Answer]]:  # fmt: skip
    """Returns whether the pack can be approved, and every answer with its cost.

    Goes on with the draft in `work` if there is one: checks it again, then asks in the same conversation.
    """
    folder, evidence = work / "folder", work / "evidence"
    out.mkdir(parents=True, exist_ok=True)
    no_links(out)
    profile, answers, saved = found.profile(kind), [], work / SAVED
    if saved.is_file():
        session, spent, prompt = *json.loads(saved.read_text()).values(), ""
    else:
        session, spent, prompt = None, 0.0, first_prompt(found, kind, withheld := hidden_from_ai(repo))
        if withheld:
            say(f"Not shown to the model: {withheld}")
        (folder / "pack/promises").mkdir(parents=True)
        evidence.mkdir()
        shutil.copytree(repo, folder / "repo", ignore=lambda _, names: {n for n in names if secret(n)})

    def save(answer: Answer) -> None:
        if answer.session:
            saved.write_text(json.dumps({"session": answer.session, "spent": answer.total_usd}))

    settled: set[str] = set()
    questioned: set[str] = set()
    must, before = "", {}
    for turn in range(ROUNDS + 1):
        if prompt:
            try:
                answer = agents.ask(
                    "profiler", prompt, PROFILER, SUMMARY, work=folder, evidence=evidence, notes=work,
                    writable=["pack"], max_turns=TURNS, max_usd=max_usd, spent=spent, session=session,
                )  # fmt: skip
            except ModelError as exc:
                save(exc.answer)
                raise
            answers.append(answer)
            save(answer)
            session, spent = answer.session, answer.total_usd
            if answer.data is None:
                say(f"The profiler did not finish: {answer.problem}")
                return False, answers
        sizes = {p: p.stat().st_size for p in (folder / "pack").rglob("*") if p.is_file()}
        written = {p: p.read_bytes() if size <= LARGEST else size for p, size in sizes.items()}
        if must and written == before:  # such as an image that cannot be downloaded
            say("The profiler changed nothing, so the same problem would come back")
            return False, answers
        before = written
        try:
            no_links(folder / "pack")
            expand(folder / "pack", repo, out, profile)
            must, broken = examine(kit_for, out, repo, settled, found.spec_from_code, workers)
        except PackError as exc:
            must, broken = f"The pack is not valid. {exc}", {}
        # Asked once. A failure that the agent then keeps is a bug, or a question for the person who approves.
        new = [name for name in broken if name not in questioned]
        doubts = [f"{name}\n{broken[name]['shown']}" for name in new]
        questioned |= set(new[:SHOWN])
        parts = [must] if must else []
        parts += listed(
            "The app does not do what these tests expect. Read each quote again. If the test expects something that "
            "the quote does not say, or its steps are wrong, correct the test. If the quote does say it, change "
            "nothing: the app has a bug.",
            doubts,
        )
        prompt = "\n\n".join(parts)
        (work / f"check{turn + 1}.md").write_text(prompt)
        if not prompt:
            break
        say(f"Check {turn + 1}: {len(must.splitlines())} lines to correct, {len(doubts)} failures to look at again")
    return not must, answers
