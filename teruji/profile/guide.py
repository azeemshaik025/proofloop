"""What the writer of a profile must know. A person's own agent gets it from `guide`, the built-in AI in its prompt."""

from pathlib import Path

from teruji.kit.steps import STEPS

SKILL = "skills/teruji-profile/SKILL.md"

PROMISES = """A promise is one thing that the docs say and that a request to the app can show. Each gets a file, \
promises/<id>.yml, with an id in lower case and hyphens.

```yaml
source: docs/api.md
quote: Only the customer who placed an order can see it. Everyone else gets 404.
tests:
  another-user:
    desc: Bob opens Alice's order
    expect: 404
  owner:
    desc: Alice opens her own order
    expect: 200, and the address that she gave
hidden:
  visitor:
    desc: A visitor opens Alice's order
    expect: 404
  change:
    desc: Bob changes the address of Alice's order
    expect: 404, and Alice still sees the old address
```

- `quote` is copied from the page, word for word. A promise that a person made has `source: person`.
- `expect` is what the quote demands: a status, a value, what is stored. What the quote leaves open stays open here, \
such as "refused" without a status.
- `tests` holds the obvious case and each boundary: the last value that is allowed and the first that is refused. At \
least 1.
- `hidden` holds tests that nobody who fixes a bug may see. They try the same promise with other input, other users \
and other endpoints, so that a fix for one case does not pass. At least 2, and together they reach every endpoint that \
the promise covers.
- A quote with a condition, such as "if", "only" or "unless", needs both sides: a test for each way to meet the \
condition, and one that does not meet it.
- Whatever must be unique, or can happen only once, also gets a test with several requests at the same moment.
- A name is used once in a file."""

TESTS = (
    """Each test in promises/ now gets its `steps`, and app.yaml says how to start the app.

## app.yaml

```yaml
format: 1                   # `look` prints this line and the next two. Correct what is wrong in `stack`
kind: api-backend           # what the person said
stack: {language: python, framework: django, database: postgresql, migrations: django}
docs: ["docs/api.md: Orders"]   # the pages, or parts of them in quotes, that the promises come from
port: 8000                  # the port the container listens on
health: /api/items          # a GET that answers below 500 once the app is up, and that writes nothing
openapi: docs/openapi.yml   # path in the repository
migrate: python manage.py migrate   # run in the app's container on an empty database
seed: python manage.py seed         # leave out if there is none
env:                        # what the container needs. {db_url} becomes postgresql://user:password@host:5432/name
  DATABASE_URL: "{db_url}"  # or its parts, also in quotes: {db_host} {db_port} {db_user} {db_password} {db_name}
  SECRET_KEY: made-up       # no real key or password in this file. The app has no internet, so a made-up one will do
source: [apps, config]      # existing folders with the app's own code, including migrations
prelude:                    # named steps such as logins. A test that mentions one by name gets it as its first step
  alice: {req: {/api/login: {post: {body: {application/json: {email: a@example.com, password: secret}}}}}}
```

The app runs from the repository's Dockerfile, or from one beside app.yaml, and has PostgreSQL but no internet. If \
the seed has no users, let the prelude steps register them. An app that migrates when it starts has `migrate: ""`.

A refused request must change nothing in the database, and two fresh starts must leave the same data. Before the \
first check, see in the code what the app writes on purpose even for a request that it refuses, such as a count of \
failed logins or a cache of sessions, and what differs on each start, such as an admin with a random password. Name \
those tables and no others, because they are then not watched: `ignore_tables: [login_attempts]`. If the app creates \
something at a user's first request, such as a personal folder, let an earlier step make that request, so that the \
refused one changes nothing.

repo.md: what the app does and what the seed creates, in under 100 words.

## A finished promise

```yaml
source: docs/api.md
quote: Only the customer who placed an order can see it. Everyone else gets 404.
tests:
  another-user:
    desc: Bob opens Alice's order
    expect: 404
    steps:
      order: &order
        req:
          /api/orders:
            post:
              headers: {Authorization: "Bearer {{ steps.alice.res.body.token }}"}
              body: {application/json: {item: 7, address: 1 Main Street}}
        test: current.res.status == 201
      proof:
        req:
          "/api/orders/{{ steps.order.res.body.id }}":
            get:
              headers: {Authorization: "Bearer {{ steps.bob.res.body.token }}"}
              body: null
        test: current.res.status == 404
  owner:
    desc: Alice opens her own order
    expect: 200, and the address that she gave
    steps:
      order: *order
      proof: &opened
        req:
          "/api/orders/{{ steps.order.res.body.id }}":
            get:
              headers: {Authorization: "Bearer {{ steps.alice.res.body.token }}"}
              body: null
        test: current.res.status == 200 && current.res.body.address == "1 Main Street"
hidden:
  visitor:
    desc: A visitor opens Alice's order
    expect: 404
    steps:
      order: *order
      proof:
        req: {"/api/orders/{{ steps.order.res.body.id }}": {get: {body: null}}}
        test: current.res.status == 404
  change:
    desc: Bob changes the address of Alice's order
    expect: 404, and Alice still sees the old address
    steps:
      order: *order
      proof:
        req:
          "/api/orders/{{ steps.order.res.body.id }}":
            put:
              headers: {Authorization: "Bearer {{ steps.bob.res.body.token }}"}
              body: {application/json: {address: 2 Side Street}}
        test: current.res.status == 404
      proof2: *opened
```

"""
    + STEPS
    + """


## What the check does

1. Compares each quote with its page. Line breaks and spaces do not matter, every other character does.
2. Builds the app, runs `migrate` and `seed`, and starts it. The database must have tables, and two fresh starts must \
give the same data.
3. Runs each test on a fresh database and a fresh app, and compares every answer with the API file. If the \
project's own file is out of date, the check says so once and goes on without it.
4. Runs each test that passes again, with a false answer to its proof step: first another status, then, for a status \
below 300, another value everywhere in the body and in the headers except `Content-Type`. The test must fail now, so \
let the proof compare a value:
   - the text of a header, not only that it is there: `current.res.headers.Location[0] == "/api/orders/7"`
   - the length of a list or an object that must be empty: `len(current.res.body.items) == 0`
   - something that is there, beside what must be absent: \
`current.res.body.user == nil && current.res.body.name == "Shop"`
5. Lists the tests that fail on the app. Either the test is wrong, or the docs and the app disagree."""
)


def steps() -> str:
    """The skill without its header. A built package has it inside. A checkout has it where plugins look for it."""
    inside = Path(__file__).with_name("SKILL.md")
    text = (inside if inside.is_file() else Path(__file__).parents[2] / SKILL).read_text()
    return text.split("---\n", 2)[2].strip()


def after_a_run(folder: Path) -> str:
    """What the person pastes into their coding agent once a run is over."""
    return f'My Teruji profile is in {folder}. Run `teruji profile guide`, and do the part "After a run".'


# What `look` says that a project lacks, and what to write then
LACKS = {"Dockerfile": "no Dockerfile in its top folder", "openapi.yml": "no OpenAPI 3 file"}
DRAFTS = {
    "Dockerfile": """write Dockerfile beside app.yaml. It is built with the top folder of the repository as its \
context, and the app runs from it.

- Use an official slim image that exists for arm64 and amd64, in the version that the project asks for.
- Install the dependencies before copying the rest of the code, because the image is built again for every fix.
- The app must listen on 0.0.0.0. The image needs `sh`, and whatever `migrate` and `seed` run.
- The container has no extra privileges, so users and file owners stay as they are when it starts.
- The app's code goes in unchanged, also when it does not start.""",
    "openapi.yml": """write openapi.yml beside app.yaml, and leave `openapi` out of app.yaml.

- Use OpenAPI 3.0.3. Describe every endpoint: its parameters, its body, how users log in, and each status it answers \
with and what is in that answer.
- Take this from the routes, the validation and the code that builds the answers. Every answer of the app is checked \
against this file.
- A field is `required` only if every answer has it, and `nullable` if it can be null.
- Leave out 5xx answers. They always count as bugs.
- It says what the app does. Promises come from the docs.""",
}

FILES = f"""## Files that the project may lack

If `look` says that the project has {LACKS["Dockerfile"]}, {DRAFTS["Dockerfile"]}

Before the first check, read how the app picks the address it listens on, and what the project's own Dockerfile needs. \
That Dockerfile may be of no use: it needs what is not in the repository, such as a program that another \
step builds, it starts the app on 127.0.0.1, where no request from outside the container reaches it, or its image \
cannot run `migrate` and `seed`, which run in it as `sh -c "<command>"`. Then write Dockerfile beside app.yaml in the \
same way. It is used in place of the project's own.

If `look` says that the project has {LACKS["openapi.yml"]}, {DRAFTS["openapi.yml"]}"""
