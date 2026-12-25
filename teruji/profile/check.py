"""Checks a profile that somebody's own agent wrote. No AI: code finds what is wrong, and a person settles the rest."""

import json
import os
import re
import secrets
import shlex
import shutil
import time
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from http import HTTPStatus
from pathlib import Path

from teruji.check import WORKERS, digest
from teruji.kit import Kit
from teruji.pack import FORMAT, LARGEST, PERSON, PROMISES, Pack, PackError, read_yaml, readable, require_little, squash
from teruji.profile.detect import WORDS, Found, detect, in_words
from teruji.profile.draft import LEAST, RUNS, examine, expand, listed, no_links, read_promises
from teruji.repo import Repo
from teruji.store import Store, database
from teruji.tools import ready

VERDICTS = {"app": "the app is wrong", "docs": "the docs are out of date"}
MARKDOWN = re.compile(r"^(?:(#{1,6})[ \t]+(.*[^ \t#\n]|.)[ \t#]*|(\S.*)\n([=-])\4{2,}[ \t]*)$", re.M)
UNDERLINED = re.compile(r"^()()(\S.*)\n([=\-~^\"'`*+#:.])\4{2,}[ \t]*$", re.M)  # reStructuredText
FENCED = re.compile(r"^[ \t]*(`{3,}|~{3,}).*?(?:^[ \t]*\1[`~]*[ \t]*$|\Z)", re.M | re.S)  # code in Markdown
SETTINGS = re.compile(r"\A---[ \t]*\n.*?^---[ \t]*$", re.M | re.S)  # at the top of a page, for the site it is on
# In reStructuredText: blocks of code, the directives whose first line is prose, and a block after `::`
BLOCK = r"\n(?:[ \t]*\n|\1[ \t]+\S.*(?:\n|\Z))*"
CODE = re.compile(
    r"^([ \t]*)\.\. (?:sourcecode|code-block|code|parsed-literal|literalinclude|raw|math|toctree|graphviz)::.*" + BLOCK,
    re.M,
)
TOLD = re.compile(r"^([ \t]*)\.\. (?:note|warning|important|tip|hint|caution|danger|attention|error|seealso)::", re.M)
LITERAL = re.compile(r"^([ \t]*+)(?!\.\. )(?:(\S.*?)(?<![ \t])[ \t]*)??::[ \t]*" + BLOCK, re.M)
INCLUDE = re.compile(r"^[ \t]*\.\. include::[ \t]*(\S+)[ \t]*$", re.M)
NOTHING = "|-: =~^\"'`*+#._"  # the frame of a table, a line across the page, the line over a heading
ITEM = r"\s*(?:[-*+]|#\.|\d+[.)])\s+"
FEW = 3  # words that a quote may leave out of a sentence
MOST = 5  # questions that a person answers before a run
REMEMBERED = 100_000  # tests that passed, each once for every commit. After more, a check takes as long as the first
STATUS = {str(int(s)) for s in HTTPStatus if 200 <= s < 500}
# What app.yaml may hold besides `format`, `kind`, `stack`, `without` and `docs`. Nothing reads another key
SHAPES = {
    "port": (int, "a number"),
    "health": (str, "a path"),
    "openapi": (str, "a path in the repository"),
    "migrate": (str | None, "a command"),
    "seed": (str | None, "a command"),
    "env": (dict, "names with their values"),
    "source": (list, "a list of folders"),
    "prelude": (dict, "named steps"),
    "ignore_tables": (list, "a list of tables"),
    "memory": (str, "a size such as 512m"),
    "crash_patterns": (list, "a list of words"),
}
# What a profile holds. Nothing reads another file in it
OURS = {
    "app.yaml", "Dockerfile", "openapi.yml", "repo.md", PROMISES, "promises", "answers.json", "later.json",
    "accepted", "declined", "pack", RUNS,
}  # fmt: skip
CANNOT = (
    "This project cannot be tested yet. `teruji profile look --kind {}` says the same. When it says that the project "
    "can be tested, copy the lines that it prints into app.yaml."
)
# What runn says about an answer that the API file describes otherwise, and what that means
DIFFERS = (
    (r"response code '\d+' does not exist", "answers {status}, which the file does not list"),
    (r"failed to validate schema", "answers {status} with a body that the file describes otherwise"),
    (r"Path '\S+' not found", "is not in the file"),
)


@dataclass
class Checked:
    commit: str
    must: str = ""  # what the agent must correct
    ask: dict[str, dict] = field(default_factory=dict)  # promises on which docs and app disagree, for a person
    room: int = MOST  # how many of them may be asked before the next run
    waits: list[str] = field(default_factory=list)  # disagreements that are asked after the next run
    decided: dict[str, dict] = field(default_factory=dict)  # broken for certain, so nobody is asked
    crashed: list[str] = field(default_factory=list)  # those of them with only server errors or no answers
    suggested: list[str] = field(default_factory=list)  # tests from a run, for a person to accept
    waiting: int = 0  # tests without steps. Nothing runs before all have some
    changed: list[str] = field(default_factory=list)  # parts of the docs, since the profile was last ready
    unquoted: dict[str, list[str]] = field(default_factory=dict)  # by part: sentences that no promise quotes
    included: list[str] = field(default_factory=list)  # files that a chosen page includes and `docs` leaves out
    unused: list[str] = field(default_factory=list)  # files of the profile that nothing reads
    covers: list[str] = field(default_factory=list)  # the pages and parts that `docs` names
    other_parts: int = 0  # parts of those pages that `docs` leaves out
    other_pages: int = 0  # pages of docs in the repository that `docs` leaves out
    sees: str = ""  # what the project is, in words for a person
    unlike: str = ""  # how the code differs from the kind that the profile names
    api_name: str = ""  # the API file that is out of date: the project's, or the profile's from an older one
    api_file: list[str] = field(default_factory=list)  # answers of the app that this file describes otherwise
    wrote: dict[str, dict] = field(default_factory=dict)  # promises where a refused request only changed data
    tables: dict[str, dict[str, str]] = field(default_factory=dict)  # each such request and a test, by table
    moved: list[str] = field(default_factory=list)  # tests whose `expect` changed since the docs were read
    left_out: list[str] = field(default_factory=list)  # promises whose docs are out of date
    app_is_wrong: list[str] = field(default_factory=list)
    from_person: list[str] = field(default_factory=list)  # promises that stand in no doc
    promises: int = 0
    tests: int = 0

    @property
    def ready(self) -> bool:
        return not (self.must or self.ask or self.waiting)


def blank(match: re.Match) -> str:
    return re.sub(r"[^\n]", " ", match[0])


def sections(text: str, rst: bool = False, under: str = "") -> dict[str, str]:
    """The parts of a page by their heading, each with the text up to the next heading.

    With `under`, only that part and the parts below it.
    """
    text = SETTINGS.sub(blank, text)
    # A line of code is no heading. reStructuredText has no fences, and its code is indented
    headings = UNDERLINED.finditer(text) if rst else MARKDOWN.finditer(FENCED.sub(blank, text))
    parts: dict[str, str] = {}
    levels: dict[str, float] = {}
    signs: list[str] = []  # reStructuredText has no fixed order of underlines: the first one seen is the top level
    met: Counter[str] = Counter()
    name, level, start = "the beginning", float("inf"), 0
    for match in [*headings, None]:
        body = text[start : match.start() if match else len(text)].strip()
        title = name
        while name in parts:
            met[title] += 1
            name = f"{title} ({met[title] + 1})"
        if body or start:
            parts[name], levels[name] = body, level
        if match:
            signs += [match[4]] * (rst and match[4] not in signs)
            level = signs.index(match[4]) + 1 if rst else len(match[1] or "") or " =-".index(match[4])
            name, start = (match[2] or match[3]).strip(), match.end()
    if under:
        names = list(parts)
        first = names.index(under)
        below = (i for i in range(first + 1, len(names)) if levels[names[i]] <= levels[under])
        parts = {name: parts[name] for name in names[first : next(below, len(names))]}
    return parts


def sentences(body: str, quotes: Collection[str] = (), rst: bool = False) -> list[str]:
    """What a part says, one by one, as far as no quote covers it. Code and the frame of a table say nothing."""
    if rst:
        body = LITERAL.sub(r"\1\2:\n\n", CODE.sub("", body))
        # What is left of the markup: other directives, comments, and the lines between the rows of a table
        body = re.sub(r"^[ \t]*(?:\.\.(?: .*)?|\+[-=+]{3,})[ \t]*$", "", TOLD.sub(r"\1", body), flags=re.M)
    else:
        body = FENCED.sub("", body)
    found = []
    # A row of a Markdown table is one line. In reStructuredText it can have several, up to the next line between rows
    row = "" if rst else r"|\s*\|"
    for block in re.split(rf"\n\s*\n|\n(?={ITEM}{row})", body):
        text = squash(re.sub(rf"^{ITEM}", "", block))
        if not text.strip(NOTHING):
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
    # What Teruji remembers grows with every commit, and as JSON it takes a tenth of the memory that YAML takes
    return json.loads(readable(path, 10 * LARGEST).read_text()) if path.is_file() else {}


def recall(folder: Path) -> dict:
    """What `remember` kept."""
    path = folder / ".state/memory.json"
    try:
        return load(path)
    except PackError as exc:
        raise PackError(
            f"{exc}. Delete {path}. Your promises, tests and answers are in other files. The next check then works "
            "like the first one: it takes as long, and it cannot say what has changed since the last one"
        ) from None


def promise_file(folder: Path, id: str) -> Path:
    path = folder / "promises" / f"{id}.yml"
    if not path.is_file():
        raise PackError(f"there is no promise {id} in {folder / 'promises'}")
    return path


def must_be_profile(folder: Path) -> None:
    """Refuses a folder that is no profile, or has a link in it, before anything there is touched."""
    if folder.exists():
        no_links(folder)
    if not (folder / "app.yaml").is_file():
        raise PackError(
            f"there is no profile in {folder.resolve()}: it has no app.yaml. "
            "That file starts with the lines that `teruji profile look` prints"
        )


def keep(folder: Path, name: str, id: str, **entry) -> None:
    kept, now = load(folder / name), digest(readable(promise_file(folder, id)).read_text())
    kept[id] = {**entry, "promise": now, "at": time.time()}
    (folder / name).write_text(json.dumps(kept, indent=1, ensure_ascii=False) + "\n")


def kept(folder: Path, name: str) -> dict[str, dict]:
    """The entries that still count. A quote that is gone from the docs has to be corrected first, which ends them."""
    return {
        id: entry
        for id, entry in load(folder / name).items()
        if (path := folder / "promises" / f"{id}.yml").is_file()
        and digest(readable(path).read_text()) == entry.get("promise")
    }


def last_run(folder: Path) -> float:
    """When the last run finished, or 0."""
    runs = folder / RUNS
    return database(runs) and Store(runs).row("select max(finished) from runs")[0] or 0


def questions(folder: Path) -> set[str]:
    """What a person was asked since the last run. Without any docs, that includes what must never go wrong."""
    since = last_run(folder)
    opened = {""} if not since and read_yaml(folder / "app.yaml").get("docs") == [] else set()
    return opened | {id for id, a in load(folder / "answers.json").items() if a.get("at", 0) > since}


def answer(folder: Path, id: str, verdict: str, asked: str, said: str) -> None:
    """Keeps what a person was asked about a promise and what they said, until its quote or its tests change."""
    must_be_profile(folder)
    if len(questions(folder) - {id}) >= MOST:
        raise PackError(
            f"a person answers at most {MOST} questions before a run. Put this one aside: "
            f"teruji profile later {shlex.quote(str(folder))} {id}"
        )
    keep(folder, "answers.json", id, verdict=verdict, asked=asked, said=said)


def later(folder: Path, ids: list[str]) -> None:
    """Puts disagreements aside until the next run is over, or until the promise changes."""
    must_be_profile(folder)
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
    must_be_profile(folder)
    waiting = suggestions(folder)
    if unknown := sorted(set(chosen) - waiting.keys()):
        raise PackError(f"there is no suggested test {', '.join(unknown)}, only {', '.join(waiting) or 'none'}")
    for name, path in waiting.items():
        to = folder / ("accepted" if name in chosen else "declined")
        to.mkdir(exist_ok=True)
        path.rename(to / path.name)


def promise(folder: Path, said: str) -> str:
    """Keeps a promise that a person made, and returns the quote for its file."""
    must_be_profile(folder)
    quote = squash(said)
    if not quote:
        raise PackError("a promise is kept in the person's own words, and these are empty")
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


def is_rst(page: str) -> bool:
    return page.lower().endswith(".rst")


def read_docs(source: Path, chosen: list[str], quoted: set[str]) -> tuple[dict[str, str], dict[str, str], int]:
    """The text of each page, the chosen parts by name, such as `docs/api.md: Orders`, and how many parts are left."""
    pages, parts, every = {}, {}, set()
    if not (isinstance(chosen, list) and all(isinstance(entry, str) for entry in chosen)):
        raise PackError('app.yaml: `docs` must be a list, with quotes around a part of a page: ["docs/api.md: Orders"]')
    for entry in [*chosen, *sorted(quoted - {e.partition(": ")[0] for e in chosen})]:
        page, _, part = entry.partition(": ")
        path = (source / page).resolve()
        if not (path.is_relative_to(source.resolve()) and path.is_file()):
            raise PackError(f"{page} is not a file in the repository")
        pages[page], rst = readable(path).read_text(), is_rst(page)
        require_little(sum(map(len, pages.values())), "the pages in `docs` together", 10 * LARGEST)
        found = sections(pages[page], rst)
        if part and part not in found:
            raise PackError(f"app.yaml: docs: {page} has no part `{part}`, only {', '.join(found)}")
        # A part with nothing but code, or a label for links, says nothing and is not counted
        says = {name: body for name, body in found.items() if sentences(body, rst=rst)}
        every |= {f"{page}: {name}" for name in says}
        inside = sections(pages[page], rst, part) if part else found
        parts |= {f"{page}: {name}": says[name] for name in inside if name in says}
    return pages, parts, len(every - parts.keys())


def includes(source: Path, pages: dict[str, str]) -> list[str]:
    """Files that a page of reStructuredText takes text from and that are not read as pages themselves."""
    found = set()
    for page, text in pages.items():
        for name in INCLUDE.findall(text) if is_rst(page) else ():
            path = (source / page).parent / name
            if path.is_file() and path.resolve().is_relative_to(source.resolve()):
                found.add(str(path.resolve().relative_to(source.resolve())))
    return sorted(found - pages.keys())


def inputs(folder: Path) -> dict[str, str]:
    """What a check reads from a profile: each file with its digest."""
    single = ("app.yaml", "Dockerfile", "openapi.yml", "repo.md", PROMISES, "answers.json", "later.json")
    files = [*(folder / name for name in single), *folder.glob("promises/*.yml"), *folder.glob("accepted/*.yml")]
    return {str(p.relative_to(folder)): digest(readable(p).read_text()) for p in files if p.is_file()}


def changed(folder: Path) -> list[str]:
    """The files of a profile that are not as its last finished check read them. A run would test the older ones."""
    before, now = recall(folder).get("checked"), inputs(folder)
    return sorted(name for name in before.keys() | now.keys() if before.get(name) != now.get(name)) if before else []


def unused(folder: Path, found: Found) -> list[str]:
    """Files of a profile that nothing reads, so that nobody waits for them to change something."""
    names = [p.name for p in folder.iterdir() if p.name not in OURS and not p.name.startswith(".")]
    if (folder / "openapi.yml").is_file() and "openapi.yml" not in found.drafts:
        names.append(f"openapi.yml (the project has its own API file, {found.openapi})")
    names += [
        f"promises/{p.name} (a promise is a file that ends in .yml)"
        for p in (folder / "promises").iterdir()
        if not (p.is_file() and p.suffix == ".yml" or p.name.startswith("."))
    ]
    return sorted(names)


def project(app: dict, found: Found) -> tuple[Found, list[str], list[str]]:
    """The project as the profile describes it, where that differs from what the code shows.

    Then what is wrong with those lines of app.yaml, and why the project cannot be tested.
    """
    known = {"format", "kind", "stack", "without", "docs", *SHAPES}
    wrong = [f"app.yaml: unknown key `{key}`" for key in app if key not in known]
    wrong += [
        f"app.yaml: `{key}` must be {words}, not {app[key]!r}"
        for key, (shape, words) in SHAPES.items()
        if key in app and not isinstance(app[key], shape)
    ]
    if found.openapi and "openapi" not in app:
        wrong.append(f"app.yaml: needs `openapi: {found.openapi}`, the project's API file")
    if missing := [key for key in ("format", "kind") if key not in app]:
        lines = "`teruji profile look` prints the lines that app.yaml starts with"
        return found, [f"app.yaml: needs `{'` and `'.join(missing)}`. {lines}", *wrong], []
    stack, without, kinds = app.get("stack") or {}, app.get("without") or [], sorted(WORDS)
    if app["format"] != FORMAT:
        wrong.append(f"app.yaml: format {app['format']!r} is not supported, only {FORMAT}")
    if app["kind"] not in kinds:
        wrong.append(f"app.yaml: `kind` must be one of {', '.join(kinds)}, not {app['kind']}")
    if not isinstance(stack, dict):
        wrong.append("app.yaml: `stack` must hold `language`, `framework`, `database` and `migrations`")
    elif several := {k: v for k, v in stack.items() if not isinstance(v, str | None)}:
        wrong += [f"app.yaml: `stack`: `{k}` must be one name, not {v}" for k, v in several.items()]
    if not (isinstance(without, list) and all(isinstance(service, str) for service in without)):
        wrong.append("app.yaml: `without` must be a list of services that the app runs without, such as [redis]")
    if wrong:
        return found, wrong, []
    services = [service for service in found.services if service not in without]
    found = replace(found, database=stack.get("database") or found.database, services=services)
    return found, [], found.problems(app["kind"])


def alike(request: str) -> str:
    """The request without what is another one in every test: an id in the path, and the query."""
    return re.sub(r"(?<=/)(?:\d+|[0-9a-fA-F-]{16,})(?=[/\s]|$)", "{id}", re.sub(r"\?\S*", "", request))


def differences(broken: dict[str, dict]) -> list[str]:
    """Each answer of the app that the API file describes otherwise. A server error is not one of them."""
    found = set()
    for id, about in broken.items():
        said = re.search(r"^- api spec: (?:.*?validation error: )?(?:Error: )?(.*)", about["shown"], re.M)
        if "api spec" not in about["validators"] or not said:
            continue
        sent = re.findall(r"^- ([A-Z]+) ([^\s?]++)\S*(?: .*?)? -> (\d{3})\b", about["shown"], re.M)
        method, path, status = sent[-1] if sent else ("", id, "")
        if status >= "500":
            continue
        path = alike(path)
        means = next((text.format(status=status) for known, text in DIFFERS if sent and re.search(known, said[1])), "")
        detail = re.search(r"Validation Errors: \[(.*?)\](?:, Line|$)", said[1])
        if means and detail:
            means += ": " + "; ".join(d.strip() for d in detail[1].split("Reason: ") if d.strip())[:300]
        found.add(f"{method} {path} {means}" if means else f"{path}: {said[1][:300]}")
    return sorted(found)


def check_profile(
    folder: Path, repo: Repo, ref: str = "HEAD", workers: int = WORKERS, moved_from: bool = False,
    say: Callable[[str], None] = lambda text: None,
) -> Checked:  # fmt: skip
    """Compares the profile with the docs, then with the running app, and locks its pack if nothing is left to do."""
    must_be_profile(folder)
    out, state = folder / "pack", folder / ".state"
    promises, wrong, waiting = read_promises(folder)
    if not promises:
        raise PackError("\n".join(wrong))
    app, memory = read_yaml(folder / "app.yaml"), recall(folder)
    if (home := memory.get("repo", str(repo.path))) != str(repo.path) and not moved_from:
        raise PackError(
            f"this profile belongs to {home}. If that project is now at {repo.path}, add --moved. "
            f"If {repo.path} is another project, give its profile another folder"
        )
    memory["repo"] = str(repo.path)
    for old in (state / "src", state / "runs"):
        shutil.rmtree(old, ignore_errors=True)
    result = Checked(repo.sha(ref), room=max(0, MOST - len(questions(folder))))
    source = repo.export(result.commit, state / "src" / secrets.token_hex(4))  # the last one may still be there
    (out / "pack.lock").unlink(missing_ok=True)

    tests = {f"{id}: {name}": t for id, p in promises.items() for group in LEAST for name, t in p[group].items()}
    result.promises, result.tests, result.waiting = len(promises), len(tests), len(waiting)
    quoted = {p["source"] for p in promises.values()} - {PERSON}
    result.covers = app.get("docs") or []
    pages, parts, result.other_parts = read_docs(source, result.covers, quoted)
    result.included = includes(source, pages)
    found, unclear, cannot = project(app, detect(source))
    result.unused = unused(folder, found)
    result.other_pages = len(set(found.docs) - pages.keys())
    if not unclear:
        result.sees = in_words(app["kind"], found.profile(app["kind"], app.get("stack"))["stack"])
        unlike = found.unlike(app["kind"])
        result.unlike = f"app.yaml says {app['kind']}, but {unlike}." if unlike else ""
    said = folder / PROMISES
    pages[PERSON] = readable(said).read_text() if said.is_file() else ""
    texts = {page: squash(text) for page, text in pages.items()}
    gone = {id for id, p in promises.items() if not p["quote"] or p["quote"] not in texts[p["source"]]}
    now = {name: digest(squash(body)) for name, body in parts.items()}
    if before := memory.get("sections"):
        result.changed = [name for name, body in now.items() if before.get(name) != body]
    for name, body in parts.items():
        quotes = {p["quote"] for p in promises.values() if name.startswith(f"{p['source']}: ")}
        if left := sentences(body, quotes, is_rst(name.partition(": ")[0])):
            result.unquoted[name] = left
    expected = {name: str(t.get("expect")) for name, t in tests.items()}
    result.moved = [
        f"{name}: was `{old}`, " + (f"now `{expected[name]}`" if name in expected else "now gone")
        for name, old in memory.get("expects", {}).items()
        if expected.get(name) != old
    ]

    for name, path in suggestions(folder).items():
        note = readable(path).read_text().partition("\n")[0].lstrip("# ")
        result.suggested.append(f"{name}: {read_yaml(path)['desc']}. {note}")

    result.must = "\n\n".join([
        *listed("These files are not valid.", [*unclear, *wrong]),
        *listed(CANNOT.format(app.get("kind")), cannot),
        *listed("These quotes are not in their source. Copy them word for word.", sorted(gone)),
        *listed(
            "`expect` names a status that no proof step of the test looks for. Put it into the `test` of a proof step, "
            "or take it out of `expect` if the quote does not demand it.",
            unproven(tests),
        ),
    ])  # fmt: skip
    settled = set(memory.get("settled", []))
    if len(settled) > REMEMBERED:
        settled = set()
    if not result.must and not waiting:
        try:
            run(result, folder, source, app, repo, promises, settled, workers, found, memory, say)
        except PackError as exc:
            result.must = f"The profile is not valid. {exc}"
    if result.ready:
        Pack(out).lock()
    if result.ready or (not result.must and len(waiting) == len(tests)):
        memory["expects"] = expected
    if result.ready:
        memory["sections"], memory["checked"] = now, inputs(folder)
    remember(state, memory, settled)
    return result


def remember(state: Path, memory: dict, settled: set[str]) -> None:
    """Keeps what the next check needs, all of it or nothing, because a check can be stopped at any time."""
    (new := state / "memory.new").write_text(json.dumps({**memory, "settled": sorted(settled)}))
    new.replace(state / "memory.json")


def run(
    result: Checked, folder: Path, source: Path, app: dict, repo: Repo, promises: dict, settled: set[str],
    workers: int, found: Found, memory: dict, say: Callable[[str], None],
) -> None:  # fmt: skip
    """Tries every test on the app."""
    out = folder / "pack"
    verdicts, since = answered(folder), last_run(folder)
    result.waits = sorted(id for id, e in kept(folder, "later.json").items() if e["at"] > since and id not in verdicts)
    result.left_out = sorted(id for id, v in verdicts.items() if v == "docs")
    result.app_is_wrong = sorted(id for id, v in verdicts.items() if v == "app")
    result.from_person = sorted(k for k, p in promises.items() if p["source"] == PERSON and k not in result.left_out)
    profile = found.profile(app["kind"], app.get("stack"))

    def write(blind: bool = False) -> tuple[Pack, set[str]]:
        expand(folder, source, out, profile, {*result.left_out, *result.waits}, blind)
        accepted = [p for p in (folder / "accepted").glob("*.yml") if read_yaml(p)["labels"][0] in Pack(out).rules]
        for path in accepted:
            shutil.copy(path, out / "scenarios")
        return Pack(out), {path.stem for path in accepted}

    def progress(ran: int, of: int) -> None:
        remember(folder / ".state", memory, settled)
        if ran < of:
            say(f"{ran} of {of} tests have run.")

    def tried() -> tuple[str, dict[str, dict]]:
        return examine(
            lambda pack: Kit(pack, f"check-p{os.getpid()}", folder / ".state/runs"), out, source, settled,
            found.spec_from_code, workers, version, progress,
        )  # fmt: skip

    pack, said = write()
    theirs = digest((out / pack.app["openapi"]).read_text())
    known = memory.get("api_file") or {}
    # A file that was out of date is compared with the app again when it changes
    blind = not found.spec_from_code and known.get("file") == theirs
    if blind:
        pack, said = write(blind)
    result.promises, result.tests = len(pack.rules), len(pack.scenarios) + len(pack.hidden)
    version = repo.git("rev-parse", f"{result.commit}^{{tree}}").strip()
    ready(say)
    if not settled:
        say(
            f"Trying {result.tests} tests on the app. A first check can take several minutes, later ones take less. "
            "If you stop it, the next one goes on from there."
        )
    result.must, broken = tried()
    if not (blind or found.spec_from_code) and (differs := differences(broken)):
        # ponytail: one answer that differs takes the API file away from every test. Per request, if that is missed
        blind, memory["api_file"] = True, {"file": theirs, "differs": differs}
        say("The project's API file is out of date, so every test runs once more without it.")
        pack, said = write(blind)
        result.must, broken = tried()
    if blind:
        result.api_name = "openapi.yml" if "openapi.yml" in found.drafts else app["openapi"]
        result.api_file = memory["api_file"]["differs"]
    else:
        memory.pop("api_file", None)
    failing: dict[str, list] = {}
    for test in (*pack.scenarios, *pack.hidden):
        if test.id in broken and verdicts.get(test.rule) != "app":
            failing.setdefault(test.rule, []).append(test)
    for id, tests in failing.items():
        rule = pack.rules[id]
        # No page says whether a refused request may change data, so nobody can be asked about that
        wrote = [t for t in tests if broken[t.id]["validators"] == ["side effects"]]
        for test in tests:
            for line in re.findall(r"^- side effects: (.+)", broken[test.id]["shown"], re.M):
                request, _, tables = line.partition(" but changed ")
                for table in tables.split(", "):
                    result.tables.setdefault(table, {}).setdefault(alike(request), test.id)
        doubted = [
            t for t in tests
            if not (broken[t.id]["crashed"] or t in wrote or t.id in said or rule["source"] == PERSON)
        ]  # fmt: skip
        if not doubted and all(broken[t.id]["crashed"] for t in tests):
            result.crashed.append(id)
        shown = [f"{t.desc}\n{broken[t.id]['shown']}" for t in doubted or tests]
        crashes = sum(broken[t.id]["crashed"] for t in tests)
        group = result.ask if doubted else result.wrote if len(wrote) == len(tests) else result.decided
        group[id] = {**rule, "shown": shown, "crashes": crashes}
