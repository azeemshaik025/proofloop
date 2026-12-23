"""Checks a profile that somebody's own agent wrote. No AI: code finds what is wrong, and a person settles the rest."""

import json
import os
import re
import secrets
import shlex
import shutil
import time
from collections.abc import Collection
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace

from teruji.check import WORKERS, digest
from teruji.kit import Kit, docker
from teruji.pack import KINDS, PERSON, PROMISES, Pack, PackError, read_yaml, squash
from teruji.profile.detect import detect
from teruji.profile.draft import LEAST, examine, expand, listed, read_promises
from teruji.repo import Repo
from teruji.store import Store
from teruji.tools import ready

VERDICTS = {"app": "the app is wrong", "docs": "the docs are out of date"}
HEADING = re.compile(
    r"^(?:#{1,6}[ \t]+(.+?)[ \t#]*|(\S.*)\n([=\-~^\"'`*+#:.])\3{2,})$", re.M
)  # Markdown, reStructuredText
ITEM = r"\s*(?:[-*+]|\d+[.)])\s+"
FEW = 3  # words that a quote may leave out of a sentence
MOST = 5  # questions that a person answers before a run
RUNS = "runs"  # where the runs of a profile are kept, beside its pack
STATUS = {str(int(s)) for s in HTTPStatus if 200 <= s < 500}


@dataclass
class Checked:
    commit: str
    must: str = ""  # what the agent must correct
    ask: dict[str, dict] = field(default_factory=dict)  # promises on which docs and app disagree, for a person
    room: int = MOST  # how many of them may be asked before the next run
    waits: list[str] = field(default_factory=list)  # disagreements that are asked after the next run
    decided: dict[str, dict] = field(default_factory=dict)  # broken for certain, so nobody is asked
    crashed: list[str] = field(default_factory=list)  # those of them where every failing test got a server error
    suggested: list[str] = field(default_factory=list)  # tests from a run, for a person to accept
    waiting: int = 0  # tests without steps. Nothing runs before all have some
    changed: list[str] = field(default_factory=list)  # parts of the docs, since the profile was last ready
    unquoted: list[str] = field(default_factory=list)  # sentences of the chosen docs that no promise quotes
    moved: list[str] = field(default_factory=list)  # tests whose `expect` changed since the docs were read
    left_out: list[str] = field(default_factory=list)  # promises whose docs are out of date
    app_is_wrong: list[str] = field(default_factory=list)
    from_person: list[str] = field(default_factory=list)  # promises that stand in no doc
    promises: int = 0
    tests: int = 0

    @property
    def ready(self) -> bool:
        return not (self.must or self.ask or self.waiting)


def sections(text: str) -> dict[str, str]:
    """The parts of a page by their heading."""
    parts: dict[str, str] = {}
    name, start = "the beginning", 0
    for match in [*HEADING.finditer(text), None]:
        body = text[start : match.start() if match else len(text)].strip()
        while name in parts:
            name += " (again)"
        if body:
            parts[name] = body
        if match:
            name, start = (match[1] or match[2]).strip(), match.end()
    return parts


def sentences(body: str, quotes: Collection[str] = ()) -> list[str]:
    """What a part says, one by one, as far as no quote covers it. Code and the frame of a table say nothing."""
    body = re.sub(r"^```.*?^```", "", body, flags=re.M | re.S)
    found = []
    for block in re.split(rf"\n\s*\n|\n(?={ITEM}|\s*\|)", body):
        text = squash(re.sub(rf"^{ITEM}", "", block))
        if not text.strip("|-: "):
            continue
        left = "" if any(text in quote for quote in quotes) else text
        for quote in quotes:
            left = left.replace(quote, " " * len(quote))
        start = 0
        for end in [*(m.start() for m in re.finditer(r"(?<=[.!?])\s+(?=[A-Z`\"'(])", text)), len(text)]:
            sentence, rest = text[start:end], left[start:end]
            if sentence == rest or len(re.findall(r"\w+", rest)) > FEW:
                found.append(sentence.strip())
            start = end
    return found


def load(path: Path) -> dict:
    return json.loads(path.read_text()) if path.is_file() else {}


def promise_file(folder: Path, id: str) -> Path:
    path = folder / "promises" / f"{id}.yml"
    if not path.is_file():
        raise PackError(f"there is no promise {id} in {folder / 'promises'}")
    return path


def keep(folder: Path, name: str, id: str, **entry) -> None:
    kept, now = load(folder / name), digest(promise_file(folder, id).read_text())
    kept[id] = {**entry, "promise": now, "at": time.time()}
    (folder / name).write_text(json.dumps(kept, indent=1, ensure_ascii=False) + "\n")


def kept(folder: Path, name: str) -> dict[str, dict]:
    """The entries that still count. A quote that is gone from the docs has to be corrected first, which ends them."""
    return {
        id: entry
        for id, entry in load(folder / name).items()
        if (path := folder / "promises" / f"{id}.yml").is_file() and digest(path.read_text()) == entry.get("promise")
    }


def last_run(folder: Path) -> float:
    """When the last run finished, or 0."""
    path = folder / RUNS / "teruji.db"
    return path.is_file() and Store(path).row("select max(finished) from runs")[0] or 0


def questions(folder: Path) -> set[str]:
    """What a person was asked since the last run. Without any docs, that includes what must never go wrong."""
    since = last_run(folder)
    opened = {""} if not since and read_yaml(folder / "app.yaml").get("docs") == [] else set()
    return opened | {id for id, a in load(folder / "answers.json").items() if a.get("at", 0) > since}


def answer(folder: Path, id: str, verdict: str, asked: str, said: str) -> None:
    """Keeps what a person was asked about a promise and what they said, until its quote or its tests change."""
    if len(questions(folder) - {id}) >= MOST:
        raise PackError(
            f"a person answers at most {MOST} questions before a run. Put this one aside: "
            f"teruji profile later {shlex.quote(str(folder))} {id}"
        )
    keep(folder, "answers.json", id, verdict=verdict, asked=asked, said=said)


def later(folder: Path, ids: list[str]) -> None:
    """Puts disagreements aside until the next run is over, or until the promise changes."""
    if done := sorted(answered(folder).keys() & set(ids)):
        raise PackError(f"a person already answered about {', '.join(done)}")
    for id in ids:
        keep(folder, "later.json", id)


def suggestions(folder: Path) -> dict[str, Path]:
    """The tests that a run suggested for a promise of this profile."""
    return {
        path.stem: path
        for path in sorted((folder / "pack/discovered").glob("*.yml"))
        if (folder / "promises" / f"{read_yaml(path)['labels'][0]}.yml").is_file()
    }


def accept(folder: Path, chosen: list[str]) -> None:
    """Moves the chosen tests to where every check takes them from, and the other suggestions out of the way."""
    waiting = suggestions(folder)
    if unknown := sorted(set(chosen) - waiting.keys()):
        raise PackError(f"there is no suggested test {', '.join(unknown)}, only {', '.join(waiting) or 'none'}")
    for name, path in waiting.items():
        to = folder / ("accepted" if name in chosen else "declined")
        to.mkdir(exist_ok=True)
        path.rename(to / path.name)


def promise(folder: Path, said: str) -> str:
    """Keeps a promise that a person made, and returns the quote for its file."""
    quote = squash(said)
    with (folder / PROMISES).open("a") as file:
        file.write(f"- {time.strftime('%Y-%m-%d')}: {quote}\n")
    return quote


def answered(folder: Path) -> dict[str, str]:
    return {id: a["verdict"] for id, a in kept(folder, "answers.json").items()}


def unproven(tests: dict[str, dict]) -> list[str]:
    found = []
    for name, test in tests.items():
        steps = test["steps"] if isinstance(test.get("steps"), dict) else {}
        proof = " ".join(str(s.get("test")) for k, s in steps.items() if k.startswith("proof") and isinstance(s, dict))
        named = STATUS.intersection(re.findall(r"(?<!not )(?<!never )\b\d{3}\b", str(test.get("expect"))))
        found += [f"{name}: {status}" for status in sorted(named) if steps and status not in proof]
    return found


def read_docs(source: Path, chosen: list[str], quoted: set[str]) -> tuple[dict[str, str], dict[str, str]]:
    """The text of each page, and the chosen parts by name, such as `docs/api.md: Orders`."""
    pages, parts = {}, {}
    if not (isinstance(chosen, list) and all(isinstance(entry, str) for entry in chosen)):
        raise PackError('app.yaml: `docs` must be a list, with quotes around a part of a page: ["docs/api.md: Orders"]')
    for entry in [*chosen, *sorted(quoted - {e.partition(": ")[0] for e in chosen})]:
        page, _, part = entry.partition(": ")
        path = (source / page).resolve()
        if not (path.is_relative_to(source.resolve()) and path.is_file()):
            raise PackError(f"{page} is not a file in the repository")
        pages[page] = path.read_text()
        found = sections(pages[page])
        if part and part not in found:
            raise PackError(f"app.yaml: docs: {page} has no part `{part}`, only {', '.join(found)}")
        parts |= {f"{page}: {name}": body for name, body in found.items() if not part or name == part}
    return pages, parts


def sweep() -> None:
    """Removes what a check left in Docker when its process was killed, such as with a closed chat."""
    names = docker("ps", "-a", "--filter", "label=teruji", "--format", '{{.Label "teruji"}}').stdout.split()
    for name in set(names):
        if (found := re.fullmatch(r"teruji-check-p(\d+)", name)) and not alive(int(found[1])):
            Kit.close(SimpleNamespace(name=name))


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def check_profile(
    folder: Path, repo: Repo, ref: str = "HEAD", workers: int = WORKERS, moved_from: bool = False
) -> Checked:
    """Compares the profile with the docs, then with the running app, and locks its pack if nothing is left to do."""
    out, state = folder / "pack", folder / ".state"
    promises, wrong, waiting = read_promises(folder)
    if not promises:
        raise PackError("\n".join(wrong))
    app, memory = read_yaml(folder / "app.yaml"), load(state / "memory.json")
    if (home := memory.get("repo", str(repo.path))) != str(repo.path) and not moved_from:
        raise PackError(f"this profile belongs to {home}. If that project is now at {repo.path}, add --moved")
    memory["repo"] = str(repo.path)
    for old in (state / "src", state / "runs"):
        shutil.rmtree(old, ignore_errors=True)
    result = Checked(repo.sha(ref), room=max(0, MOST - len(questions(folder))))
    source = repo.export(result.commit, state / "src" / secrets.token_hex(4))  # the last one may still be there
    (out / "pack.lock").unlink(missing_ok=True)

    tests = {f"{id}: {name}": t for id, p in promises.items() for group in LEAST for name, t in p[group].items()}
    result.promises, result.tests, result.waiting = len(promises), len(tests), len(waiting)
    quoted = {p["source"] for p in promises.values()} - {PERSON}
    pages, parts = read_docs(source, app.get("docs") or [], quoted)
    said = folder / PROMISES
    pages[PERSON] = said.read_text() if said.is_file() else ""
    texts = {page: squash(text) for page, text in pages.items()}
    gone = {id for id, p in promises.items() if not p["quote"] or p["quote"] not in texts[p["source"]]}
    now = {name: digest(squash(body)) for name, body in parts.items()}
    if before := memory.get("sections"):
        result.changed = [name for name, body in now.items() if before.get(name) != body]
    for name, body in parts.items():
        quotes = {p["quote"] for p in promises.values() if name.startswith(f"{p['source']}: ")}
        result.unquoted += [f"{name}: {s}" for s in sentences(body, quotes)]
    expected = {name: str(t.get("expect")) for name, t in tests.items()}
    result.moved = [
        f"{name}: was `{old}`, " + (f"now `{expected[name]}`" if name in expected else "now gone")
        for name, old in memory.get("expects", {}).items()
        if expected.get(name) != old
    ]

    for name, path in suggestions(folder).items():
        note = path.read_text().partition("\n")[0].lstrip("# ")
        result.suggested.append(f"{name}: {read_yaml(path)['desc']}. {note}")

    result.must = "\n\n".join([
        *listed("These files are not valid.", wrong),
        *listed("These quotes are not in their source. Copy them word for word.", sorted(gone)),
        *listed(
            "`expect` names a status that no proof step of the test looks for. Put it into the `test` of a proof step, "
            "or take it out of `expect` if the quote does not demand it.",
            unproven(tests),
        ),
    ])  # fmt: skip
    settled = set(memory.get("settled", []))
    if not result.must and not waiting:
        try:
            run(result, folder, source, app, repo, promises, settled, workers)
        except PackError as exc:
            result.must = f"The profile is not valid. {exc}"
    if result.ready:
        Pack(out).lock()
    if result.ready or (not result.must and len(waiting) == len(tests)):
        memory["expects"] = expected
    if result.ready:
        memory["sections"] = now
    (state / "memory.json").write_text(json.dumps({**memory, "settled": sorted(settled)}))
    return result


def run(
    result: Checked, folder: Path, source: Path, app: dict, repo: Repo, promises: dict, settled: set[str], workers: int
) -> None:
    """Tries every test on the app."""
    out, found = folder / "pack", detect(source)
    kind = app.get("kind") or found.kind
    if kind not in KINDS:
        raise PackError(f"app.yaml: `kind` must be one of {', '.join(sorted(KINDS))}, not {kind}")
    verdicts, since = answered(folder), last_run(folder)
    result.waits = sorted(id for id, e in kept(folder, "later.json").items() if e["at"] > since and id not in verdicts)
    result.left_out = sorted(id for id, v in verdicts.items() if v == "docs")
    result.app_is_wrong = sorted(id for id, v in verdicts.items() if v == "app")
    result.from_person = sorted(k for k, p in promises.items() if p["source"] == PERSON and k not in result.left_out)
    expand(folder, source, out, found.profile(kind), {*result.left_out, *result.waits})
    accepted = [p for p in (folder / "accepted").glob("*.yml") if read_yaml(p)["labels"][0] in Pack(out).rules]
    for path in accepted:
        shutil.copy(path, out / "scenarios")
    pack = Pack(out)
    result.promises, result.tests = len(pack.rules), len(pack.scenarios) + len(pack.hidden)
    version = repo.git("rev-parse", f"{result.commit}^{{tree}}").strip()
    ready(print)
    sweep()
    result.must, broken = examine(
        lambda pack: Kit(pack, f"check-p{os.getpid()}", folder / ".state/runs"), out, source, settled,
        found.spec_from_code, workers, version,
    )  # fmt: skip
    failing: dict[str, list] = {}
    for test in (*pack.scenarios, *pack.hidden):
        if test.id in broken and verdicts.get(test.rule) != "app":
            failing.setdefault(test.rule, []).append(test)
    said = {path.stem for path in accepted}
    for id, tests in failing.items():
        rule = pack.rules[id]
        doubted = [t for t in tests if not (broken[t.id]["crashed"] or t.id in said or rule["source"] == PERSON)]
        if not doubted and all(broken[t.id]["crashed"] for t in tests):
            result.crashed.append(id)
        shown = [f"{t.desc}\n{broken[t.id]['shown']}" for t in doubted or tests]
        crashes = sum(broken[t.id]["crashed"] for t in tests)
        (result.ask if doubted else result.decided)[id] = {**rule, "shown": shown, "crashes": crashes}
