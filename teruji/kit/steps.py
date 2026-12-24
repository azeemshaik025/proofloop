"""How to write the steps of a test, for the agents that write them."""

STEPS = """## Steps

The steps of a test are those of runn. Each test starts on a fresh copy of the seeded database, so nothing carries over.

- The step that proves the promise is named `proof` (or `proof2`, `proof-list`). It must send a request and have a \
`test` that fails if the answer is wrong. Give the other steps a `test` on their status.
- `current.res.status`, `current.res.body` and `current.res.headers` are this step's answer. \
`steps.<name>.res.body` is an earlier one. Use `{{ }}` in requests, never in `test`. \
Inside it, text needs single quotes: `{{ repeat('a', 150) }}`.
- `test` is written in the expr language: `==`, `&&`, `||`, `!`, `in`, `startsWith`, `matches`, `len(x)`, \
`map(list, {.title})`, `count(list, {.id == 3})`, `any(list, {...})`, `none(list, {...})`, `keys(map)`, `uniq(list)`. \
`#` is the item in a list of plain values.
- A request without a body has `body: null`. A path can hold a query string. A redirect is not followed: \
its answer is the 3xx itself.
- Only `application/json`, `application/x-www-form-urlencoded` and `multipart/form-data` take a body of keys and \
values. For every other type the body is text, also when it holds JSON: \
`body: {application/merge-patch+json: '{"address": "2 Side Street"}'}`. A value that starts and ends with a quote \
arrives without them in a body, and with them in a header.
- The app is called as `localhost` with its port. An address that it builds from the request starts with \
`http://localhost:3000` when the port is 3000.
- `db: {query: "select count(*) as n from notes"}` with `test: current.rows[0].n == 1` checks stored data.
- Requests at the same moment: send `n` copies of each request, at most 100 in all, with

```yaml
proof:
  exec:
    command: race
    stdin: |
      n: 8
      requests:
      - method: POST
        path: /api/orders/{{ steps.order.res.body.id }}/pay
        headers: {Authorization: "Bearer {{ steps.alice.res.body.token }}"}
        body: {note: hi}
  test: count(fromJSON(current.stdout).statuses, {# == 200}) == 1
```

  `statuses` and `bodies` are in the order of the requests. Use this for every promise about uniqueness, or about \
something that can happen only once.
- Steps have only `desc`, `req`, `db`, `exec`, `test` and `bind`. Their names have only letters, digits, `_` and `-`.

Every response is also checked against the OpenAPI file, every 5xx fails, and a 4xx that changes the database fails. \
Tests only for those are not needed."""
