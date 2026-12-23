"""Drafts a repo pack. An agent writes it from the repository's docs, and code checks it until nothing is wrong."""

import shutil
from collections.abc import Callable
from pathlib import Path

import yaml

from teruji.agents import Agents, Answer
from teruji.check import check
from teruji.kit import AppWontStart, Kit
from teruji.pack import Pack, PackError, read_yaml, squash

ROUNDS = 5
TURNS = 200
SHOWN = 40

STEPS = """## Steps

Scenarios are runn files. Each starts on a fresh copy of the seeded database, so nothing carries over.

- The step that proves the rule is named `proof` (or `proof2`, `proof-list`). It must send a request and have a \
`test` that fails if the answer is wrong. Give the other steps a `test` on their status.
- `current.res.status`, `current.res.body` and `current.res.headers` are this step's answer. \
`steps.<name>.res.body` is an earlier one. Use `{{ }}` in requests, never in `test`.
- Tests use the expr language: `==`, `&&`, `||`, `!`, `in`, `startsWith`, `matches`, `len(x)`, \
`map(list, {.title})`, `count(list, {.id == 3})`, `any(list, {...})`, `none(list, {...})`, `keys(map)`, `uniq(list)`. \
`#` is the item in a list of plain values.
- A request without a body has `body: null`. A path can hold a query string.
- `db: {query: "select count(*) as n from notes"}` with `test: current.rows[0].n == 1` checks stored data.
- Requests at the same moment: send `n` copies of each request with

```yaml
proof:
  exec:
    command: race
    stdin: |
      n: 8
      requests:
      - method: POST
        path: /api/articles/{{ steps.draft.res.body.id }}/publish
        headers: {Authorization: "Bearer {{ steps.alice.res.body.token }}"}
        body: {note: hi}
  test: count(fromJSON(current.stdout).statuses, {# == 200}) == 1
```

  `statuses` and `bodies` are in the order of the requests. Use this for every rule about uniqueness, or about \
something that can happen only once.
- Steps have only `desc`, `req`, `db`, `exec`, `test` and `bind`.

Every response is also checked against the OpenAPI file, every 5xx fails, and a 4xx that changes the database fails. \
Do not write scenarios only for those."""

PROFILER = (
    """You write a test pack for an HTTP API backend. The repository is in /work/repo, read-only. Write the \
pack in /work/pack.

The docs say what is correct. Read the code only to learn how to start the app, what its tables are called and which \
data its seed creates. Never write a rule because the code does something. If the code and the docs disagree, follow \
the docs: that is a bug the pack must find.

## Files

/work/pack/app.yaml

```yaml
port: 8000                  # the port the container listens on
health: /api/tags           # a GET that answers below 500 once the app is up
openapi: docs/openapi.yml   # path in the repository
migrate: python manage.py migrate   # run in the app's container on an empty database
seed: python manage.py seed         # leave out if there is none
env:                        # what the container needs. {db_url} becomes postgresql://user:password@host:5432/name
  DATABASE_URL: "{db_url}"
source: [apps, config]      # existing folders with the app's own code, including migrations
prelude:                    # named steps, added to a scenario that mentions them, such as logins
  alice: {req: {/api/login: {post: {body: {application/json: {email: a@example.com, password: secret}}}}}}
```

The app runs from the repository's Dockerfile and has PostgreSQL but no internet. If the seed has no users, let the \
prelude steps register them.

/work/pack/repo.md: what the app does and what the seed creates, in under 100 words.

/work/pack/rules/<rule-id>.yml: one file per rule. The id is lower case with hyphens.

```yaml
source: docs/api.md
quote: Only the author can see a draft. Everyone else gets 404.   # copied exactly from the source
scenarios:
  another-user:
    desc: Bob opens Alice's draft
    steps:
      draft:
        req:
          /api/articles:
            post:
              headers: {Authorization: "Bearer {{ steps.alice.res.body.token }}"}
              body: {application/json: {title: Hello, status: draft}}
        test: current.res.status == 201
      proof:
        req:
          "/api/articles/{{ steps.draft.res.body.id }}":
            get:
              headers: {Authorization: "Bearer {{ steps.bob.res.body.token }}"}
              body: null
        test: current.res.status == 404
hidden:
  visitor: {desc: ..., steps: ...}
  not-in-list: {desc: ..., steps: ...}
```

## Rules

- Cover every sentence of the docs that promises behaviour a request can show. One promise per rule.
- Each rule needs at least 1 scenario and at least 2 hidden variants. Hidden variants test the same promise through \
other inputs, users or endpoints, so that a fix for one case only does not pass. Together they should cover every \
endpoint the rule applies to.
- Give the obvious cases and each boundary (the last allowed value and the first refused one) to scenarios.
- Do not test what the docs do not say, such as the wording of a message.

"""
    + STEPS
    + """

You get the results of a check after each answer. Write many files per turn. When the pack is complete, answer with a \
short summary."""
)

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary"],
    "properties": {"summary": {"type": "string", "description": "At most three sentences"}},
}


def expand(draft: Path, repo: Path, out: Path) -> None:
    """Writes the agent's draft, which has one file per rule, as a pack."""
    app, rules = read_yaml(draft / "app.yaml"), {}
    for folder in ("scenarios", "hidden"):
        shutil.rmtree(out / folder, ignore_errors=True)
        (out / folder).mkdir(parents=True)
    spec = (repo / str(app.get("openapi"))).resolve()
    if not (spec.is_relative_to(repo.resolve()) and spec.is_file()):
        raise PackError(f"app.yaml: openapi: {app.get('openapi')} is not a file in the repository")
    app["openapi"] = f"openapi{spec.suffix}"
    shutil.copy(spec, out / app["openapi"])
    for path in sorted((draft / "rules").glob("*.yml")):
        data = read_yaml(path)
        if unknown := data.keys() - {"source", "quote", "scenarios", "hidden"}:
            raise PackError(f"{path.name}: unknown key {', '.join(map(str, unknown))}")
        rules[path.stem] = {"source": str(data.get("source")), "quote": squash(str(data.get("quote")))}
        for folder in ("scenarios", "hidden"):
            for name, scenario in (data.get(folder) or {}).items():
                if not isinstance(scenario, dict):
                    raise PackError(f"{path.name}: {folder}: {name} must have `desc` and `steps`")
                body = {"desc": scenario.get("desc"), "labels": [path.stem], **scenario}
                write(out / folder / f"{path.stem}--{name}.yml", body)
    if not rules:
        raise PackError("there are no files in rules/")
    write(out / "app.yaml", app)
    write(out / "rules.yaml", rules)
    if (draft / "repo.md").is_file():
        shutil.copy(draft / "repo.md", out / "repo.md")


def write(path: Path, data: dict) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=1000))


def listed(title: str, items: list[str]) -> list[str]:
    more = [f"- and {len(items) - SHOWN} more"] if len(items) > SHOWN else []
    return [title + "\n" + "\n".join([f"- {i}" for i in items[:SHOWN]] + more)] if items else []


def examine(kit_for: Callable[[Pack], Kit], out: Path, source: Path, settled: set[str]) -> tuple[str, dict[str, str]]:
    """What the agent must correct, and the scenarios that the app fails."""
    try:
        pack = Pack(out)
        if problems := pack.problems():
            return listed("The pack is not valid.", problems)[0], {}
        with kit_for(pack) as kit:
            found = check(kit, pack, source, settled)
    except AppWontStart as exc:
        return f"The app does not start with app.yaml. {exc}", {}
    must = [
        *listed("The pack is not valid.", found["problems"]),
        *listed("These quotes are not in their source file. Copy them exactly.", found["guesses"]),
        *listed(
            "These scenarios still pass when the answer to their proof step is falsified. Make the `test` check what "
            "the rule promises.",
            found["weak"],
        ),
    ]
    return "\n\n".join(must), {b["scenario"]: b["shown"] for b in found["broken"]}


def draft(
    agents: Agents, repo: Path, out: Path, work: Path, kit_for: Callable[[Pack], Kit], max_usd: float,
    say: Callable[[str], None] = print,
) -> tuple[bool, list[Answer]]:  # fmt: skip
    """Returns whether the pack can be approved, and every answer with its cost."""
    folder, evidence = work / "folder", work / "evidence"
    source = folder / "repo"
    (folder / "pack/rules").mkdir(parents=True)
    evidence.mkdir()
    shutil.copytree(repo, source)
    out.mkdir(parents=True, exist_ok=True)
    prompt, answers, session, spent = "Write the pack.", [], None, 0.0
    settled: set[str] = set()
    questioned: set[str] = set()
    for turn in range(ROUNDS + 1):
        answer = agents.ask(
            "profiler", prompt, PROFILER, SCHEMA, work=folder, evidence=evidence, notes=work, writable=["pack"],
            max_turns=TURNS, max_usd=max_usd, spent=spent, session=session,
        )  # fmt: skip
        answers.append(answer)
        session, spent = answer.session, answer.total_usd
        if answer.data is None:
            say(f"The profiler did not finish: {answer.problem}")
            return False, answers
        try:
            expand(folder / "pack", source, out)
            must, broken = examine(kit_for, out, source, settled)
        except PackError as exc:
            must, broken = f"The pack is not valid. {exc}", {}
        # Asked once. A failure that the agent then keeps is a bug, or a question for the person who approves.
        new = [name for name in broken if name not in questioned]
        doubts = [f"{name}\n{broken[name]}" for name in new]
        questioned |= set(new[:SHOWN])
        parts = [must] if must else []
        parts += listed(
            "The app does not do what these scenarios expect. Read each quote again. If the scenario expects something "
            "the quote does not say, or its steps are wrong, correct the scenario. If the quote does say it, change "
            "nothing: the app has a bug.",
            doubts,
        )
        prompt = "\n\n".join(parts)
        (work / f"check{turn + 1}.md").write_text(prompt)
        if not prompt:
            break
        say(f"Check {turn + 1}: {len(must.splitlines())} lines to correct, {len(doubts)} failures to look at again")
    return not must, answers
