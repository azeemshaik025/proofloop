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
- Whatever must be unique, or can happen only once, also gets a test with several requests at the same moment.
- A name is used once in a file."""

TESTS = (
    """Each test in promises/ now gets its `steps`, and app.yaml says how to start the app.

## app.yaml

```yaml
docs: ["docs/api.md: Orders"]   # the pages, or parts of them in quotes, that the promises come from
port: 8000                  # the port the container listens on
health: /api/items          # a GET that answers below 500 once the app is up
openapi: docs/openapi.yml   # path in the repository
migrate: python manage.py migrate   # run in the app's container on an empty database
seed: python manage.py seed         # leave out if there is none
env:                        # what the container needs. {db_url} becomes postgresql://user:password@host:5432/name
  DATABASE_URL: "{db_url}"  # or its parts, also in quotes: {db_host} {db_port} {db_user} {db_password} {db_name}
source: [apps, config]      # existing folders with the app's own code, including migrations
prelude:                    # named steps such as logins. A test that mentions one by name gets it as its first step
  alice: {req: {/api/login: {post: {body: {application/json: {email: a@example.com, password: secret}}}}}}
```

The app runs from the repository's Dockerfile and has PostgreSQL but no internet. If the seed has no users, let the \
prelude steps register them.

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
      proof2:
        req:
          "/api/orders/{{ steps.order.res.body.id }}":
            get:
              headers: {Authorization: "Bearer {{ steps.alice.res.body.token }}"}
              body: null
        test: current.res.status == 200 && current.res.body.address == "1 Main Street"
```

"""
    + STEPS
    + """

## What the check does

1. Compares each quote with its page. Line breaks and spaces do not matter, every other character does.
2. Builds the app, runs `migrate` and `seed`, and starts it. The database must have tables, and two fresh starts must \
give the same data.
3. Runs each test on a fresh database and a fresh app.
4. Runs each test that passes again, with a false answer to its proof step: first the status, then every value in the \
body. The test must fail now. One that only says what is absent passes, so let it also check something that is there, \
such as a name.
5. Lists the tests that fail on the app. Either the test is wrong, or the docs and the app disagree."""
)


def steps() -> str:
    """The skill without its header. A built package has it inside. A checkout has it where plugins look for it."""
    inside = Path(__file__).with_name("SKILL.md")
    text = (inside if inside.is_file() else Path(__file__).parents[2] / SKILL).read_text()
    return text.split("---\n", 2)[2].strip()


DRAFTS = {
    "Dockerfile": """The repository has no Dockerfile in its top folder, so write Dockerfile beside app.yaml. It is \
built with the top folder of the repository as its context, and the app runs from it.

- Use an official slim image that exists for arm64 and amd64, in the version that the project asks for.
- Install the dependencies before copying the rest of the code, because the image is built again for every fix.
- The app must listen on 0.0.0.0. The image needs `sh`, and whatever `migrate` and `seed` run.
- The container has no extra privileges, so users and file owners stay as they are when it starts.
- The app's code goes in unchanged, also when it does not start.""",
    "openapi.yml": """The repository has no OpenAPI 3 file, so write openapi.yml beside app.yaml, and leave \
`openapi` out of app.yaml.

- Use OpenAPI 3.0.3. Describe every endpoint: its parameters, its body, how users log in, and each status it answers \
with and what is in that answer.
- Take this from the routes, the validation and the code that builds the answers. Every answer of the app is checked \
against this file.
- A field is `required` only if every answer has it, and `nullable` if it can be null.
- Leave out 5xx answers. They always count as bugs.
- It says what the app does. Promises come from the docs.""",
}
