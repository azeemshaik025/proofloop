"""How to write the steps of a scenario, for the agents that write them."""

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
