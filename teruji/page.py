"""The page of a run, for a browser: one file that loads nothing, made from the facts in `runs.py`."""

import os
import re
import time
from base64 import b64encode
from contextlib import contextmanager
from hashlib import sha256
from html import escape
from pathlib import Path
from shlex import quote
from threading import Event, Thread

from teruji.pack import PERSON
from teruji.profile.guide import after_a_run
from teruji.report import STATES, some
from teruji.runs import CHECKS, PROVING, STEPS, facts
from teruji.store import Store

ORDER = (*STATES.values(), "waiting", "kept")  # of the promises on the page: what needs a person comes first
# These characters turn the writing around, so a line of code could look different from what it does
TURNING = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
STYLE = Path(__file__).with_name("page.css").read_text()
# Text only, so that the page needs no script for what it shows. This one keeps the page of a working run current.
SCRIPT = """
const root = document.documentElement, key = 'teruji ' + location.pathname;
let kept = {};
try { kept = JSON.parse(sessionStorage.getItem(key)) || {}; } catch {}
for (const id of kept.open || []) { const part = document.getElementById(id); if (part) part.open = true; }
if ('working' in root.dataset) {
  const pause = document.getElementById('pause');
  let still = !!kept.still, timer;
  const keep = () => {
    const open = [...document.querySelectorAll('details[open][id]')].map(part => part.id);
    try { sessionStorage.setItem(key, JSON.stringify({still, open})); } catch {}
  };
  const turn = () => {
    pause.setAttribute('aria-pressed', still);
    clearTimeout(timer);
    if (!still) timer = setTimeout(() => { keep(); location.reload(); }, 5000);
  };
  pause.addEventListener('click', () => { still = !still; keep(); turn(); });
  document.getElementById('live').hidden = false;
  document.getElementById('stale').hidden = Date.now() / 1000 - root.dataset.written < 30;
  turn();
}
"""
SHELL = """<!doctype html>
<html lang="en"{working} data-written="{written}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<meta name="referrer" content="no-referrer">
<title>{title}</title>
<style>{style}</style>
</head>
<body>
{body}
<script>{script}</script>
</body>
</html>
"""


def pin(text: str) -> str:
    return "'sha256-" + b64encode(sha256(text.encode()).digest()).decode() + "'"


POLICY = f"default-src 'none'; style-src {pin(STYLE)}; script-src {pin(SCRIPT)}; base-uri 'none'; form-action 'none'"


class Html(str):
    """A part of the page that is written out already. All other text is escaped on its way in."""


MARK = Html(
    '<svg class="mark" viewBox="0 0 100 100" aria-hidden="true"><path d="M35.58,63.81c-1.43,0 -2.6,-1.16 -2.6,-2.6'
    "v-49.2c0,-1.43 1.16,-2.6 2.6,-2.6h10.8c1.43,0 2.6,1.16 2.6,2.6v49.2c0,1.43 -1.16,2.6 -2.6,2.6zM16.78,39.41"
    "c-1.43,0 -2.6,-1.16 -2.6,-2.6v-8.8c0,-1.43 1.16,-2.6 2.6,-2.6h11.8c1.43,0 2.6,1.16 2.6,2.6v8.8c0,1.43 -1.16,2.6 "
    "-2.6,2.6zM53.38,39.41c-1.43,0 -2.6,-1.16 -2.6,-2.6v-8.8c0,-1.43 1.16,-2.6 2.6,-2.6h23.8c1.43,0 2.6,1.16 2.6,2.6"
    "v8.8c0,1.43 -1.16,2.6 -2.6,2.6zM48.02,65.61l-6.39,4.07l-5.76,0.91c-1.20,0.19 -2.32,-0.62 -2.51,-1.82l-0.09,-0.59"
    "c-0.19,-1.20 0.62,-2.32 1.82,-2.51l0.34,-0.05zM47.04,68.37c0.79,-0.50 1.78,-0.44 2.49,0.08l-6.08,9.50l-2.87,1.83"
    "c-1.02,0.65 -2.38,0.35 -3.03,-0.67l-0.94,-1.48c-0.65,-1.02 -0.35,-2.38 0.67,-3.03zM49.05,72.54c0.46,-0.73 "
    "1.30,-1.09 2.11,-0.99l-1.96,15.41c-0.71,0.72 -1.85,0.87 -2.74,0.30l-2.98,-1.91c-1.02,-0.65 -1.32,-2.01 "
    "-0.66,-3.03zM52.43,75.87c0.10,-0.79 0.61,-1.43 1.30,-1.73l5.47,16.40c-0.22,0.04 -0.45,0.05 -0.68,0.02l-5.65,-0.71"
    "c-1.20,-0.15 -2.05,-1.25 -1.90,-2.46zM56.91,77.96c-0.23,-0.69 -0.09,-1.41 0.29,-1.97l12.13,12.37l-5.97,1.99"
    "c-1.15,0.38 -2.39,-0.23 -2.78,-1.39zM62.11,78.43c-0.45,-0.46 -0.66,-1.08 -0.62,-1.69l16.23,5.70l-4.38,4.29"
    "c-0.86,0.85 -2.26,0.83 -3.11,-0.03zM67.50,76.94c-0.54,-0.19 -0.96,-0.57 -1.21,-1.03l16.93,-2.07l-1.97,5.61"
    "c-0.40,1.14 -1.65,1.74 -2.80,1.34zM72.37,73.35c-1.20,0.14 -2.30,-0.70 -2.45,-1.91l-2.02,-16.47c-0.14,-1.20 "
    "0.70,-2.30 1.91,-2.45l11.51,-1.41c1.20,-0.14 2.30,0.70 2.45,1.91l2.02,16.47c0.14,1.20 -0.70,2.30 -1.91,2.45z"
    '"></path></svg>'
)


def escaped(text) -> str:
    """Text of others as it is, with the code of each character that turns the writing around."""
    return escape(TURNING.sub(lambda found: f"\\u{ord(found[0]):04x}", str(text)))


def el(name: str, *inside, **attributes) -> Html:
    given = ""
    for key, value in attributes.items():
        if value is not None and value is not False:
            given += f" {key.strip('_').replace('_', '-')}" + ("" if value is True else f'="{escaped(value)}"')
    return Html(f"<{name}{given}>{join(inside)}</{name}>")


def join(parts) -> Html:
    out = ""
    for part in parts:
        if isinstance(part, (list, tuple)):
            out += join(part)
        elif part is not None and part is not False:
            out += part if isinstance(part, Html) else escaped(part)
    return Html(out)


def prose(text: str) -> list:
    """Words of a person or a model, with what stands between backticks as code."""
    return [el("code", part) if n % 2 else part for n, part in enumerate(re.split("`([^`]+)`", text))]


def money(usd: float) -> str:
    return f"${usd:.2f}"


def of_limit(number: float, said: str) -> str:
    """The article goes by how the number is said: "of a $2.00 limit", "of an 8 hour limit"."""
    lead = int(number)
    while lead >= 1000:
        lead //= 1000
    return f"of {'an' if lead in (8, 11, 18) or 80 <= lead <= 89 or 800 <= lead <= 899 else 'a'} {said} limit"


def lasted(seconds: float) -> str:
    return some(round(seconds / 60), "minute") if seconds >= 60 else some(round(seconds), "second")


def word(state: str, facts: dict) -> tuple[str, str]:
    """What a state is called, and its colour. A promise that nobody tried to fix is broken, not unfixed."""
    over = facts["state"] != "working"
    return {
        "fixed": ("Fixed", "fixed"),
        "not fixed": ("Not fixed" if facts["fixing"] else "Broken", "broken"),
        "unfinished": ("Fix not finished" if over and facts["fixing"] else "Broken", "broken"),
        "waiting": ("Not fully tested" if over else "Still testing", "kept"),
        "kept": ("Kept" if facts["state"] == "done" else "No failure so far", "kept"),
    }[state]


def tag(state: str, facts: dict) -> Html:
    said, colour = word(state, facts)
    return el("span", said, class_=f"tag {colour}")


def row(*cells, failed: bool = False) -> Html:
    return el("tr", [el("td", cell) for cell in cells], class_="failed" if failed else None)


def table(head: tuple[str, ...], rows: list[Html]) -> Html:
    return el("table", el("thead", el("tr", [el("th", name, scope="col") for name in head])), el("tbody", rows))


def command(text: str) -> Html:
    return el("pre", el("code", text), class_="cmd")


def source(promise: dict) -> str:
    if not promise["source"]:
        return ""
    said = "In your own words" if promise["source"] == PERSON else f"From {promise['source']}"
    return f"{said} ({promise['id']})."


def ending(facts: dict) -> list[str]:
    """Why a run ended early, and the command that continues it."""
    again = facts["again"]
    if facts["outcome"] == "money limit":
        limit = money(facts["limit"])
        return [f"It reached its limit of {limit}. To continue, use `{again} --max-usd` and a higher number."]
    if facts["outcome"] == "time limit":
        limit = f"{facts['hours']:g} hours"
        return [f"It reached its limit of {limit}. To continue, use `{again} --max-hours` and a higher number."]
    if facts["outcome"] == "interrupted":
        return [f"The run was stopped before it was done. To continue, use `{again}`."]
    if facts["state"] == "stopped":
        return [f"The run stopped: {facts['why'].partition(chr(10))[0]}"]
    return []


def repair(facts: dict) -> list:
    """What stands below the reason of a run that an error stopped: the output of the app, and how to go on."""
    if facts["outcome"] != "stopped":
        return []
    log, error = facts["why"].partition("\n")[2], facts["error"]
    after = f"When that is repaired, `{facts['again']}` goes on from here."
    return [
        el("pre", log) if log else None,
        el("p", prose(f"{after} If the repair changed your app, start a new run instead.")),
        el("p", prose(f"The whole error is in `{error}`."), class_="soft") if error else None,
    ]


def proving(facts: dict) -> dict | None:
    """The fix that is written and not merged, if the run stands at one. Of several, the one that it takes up next."""
    tries = (a for p in facts["promises"] for t in p["failed"] if t["state"] == "unfinished" for a in t["attempts"])
    return min((a for a in tries if a["state"] in PROVING), key=lambda a: PROVING.index(a["state"]), default=None)


def times(count: int) -> str:
    return "once" if count == 1 else f"{count} times"


def step_says(name: str, facts: dict) -> str:
    """One sentence under a step: what it does now, what it found, or why it has nothing to do."""
    tests, state, fix = facts["tests"], facts["steps"][name], proving(facts)
    broken = [p for p in facts["promises"] if p["failed"]]
    kept = sum(a["state"] == "merged" for p in broken for t in p["failed"] for a in t["attempts"])
    if name == "test":
        if state == "now":
            if facts["repeating"]:
                return "A failed test runs again, to see if it always fails."
            if kept:
                return "The other tests run now, on the fixed code."
            often = ""
            if tests["passes"] > 1:  # else the count stands still for whole rounds, and nothing says why
                hidden = f", a hidden one {times(tests['hidden_passes'])}" if tests["total"] > tests["readable"] else ""
                often = f" Each has to pass {times(tests['passes'])}{hidden}: {some(tests['runs'], 'test run')} so far."
            return f"{tests['ran']} of {tests['total']} tests have run.{often}"
        if state == "skipped":
            return "No test ran."
        if broken:
            left = facts["step"] and tests["ran"] < tests["total"]
            rest = f" The other tests run after the {'next ' * bool(kept)}fix." if left else ""
            return f"{some(tests['failed'], 'test')} failed, for {some(len(broken), 'promise')}.{rest}"
        return (
            "No test failed."
            if tests["ran"] >= tests["total"]
            else f"{tests['ran']} of {tests['total']} tests ran. None failed."
        )
    if name == "fix":
        fixed = sum(p["state"] == "fixed" for p in broken)
        said = f"{fixed} of {some(len(broken), 'broken promise')} fixed."
        if state == "now":
            if fixed:
                return f"{said} The next fix is being written."
            return "A fix is being written." + ("" if facts["spent"] else " Its cost is added when it is done.")
        if state == "done":
            if fix and facts["step"]:
                return "A fix is written. It counts when it has passed its checks."
            return said
        if not facts["fixing"]:
            return "This run only finds bugs."
        return "Starts when a test fails." if state == "wait" else "Nothing was fixed."
    if name == "revalidate" and fix and state == "skipped":
        return "The checks of the fix did not finish."
    if state == "skipped":
        return "No tests were suggested." if kept else "Only after a fix."
    if name == "revalidate":
        if state == "now" and fix:
            ran = some(sum(ran for ran, _ in fix["checks"].values()), "test run")
            return {
                "proposed": f"The fix is being checked: {ran} so far.",
                "proven": "The fix passed its checks. A second session with the model reviews it now.",
                "approved": "The fix passed every check.",
            }[fix["state"]]
        if state == "wait":
            return "A fix must pass the tests again, and more that were hidden while it was written."
        if state == "done" and facts["step"]:
            return f"{'1 fix' if kept == 1 else f'{kept} fixes'} passed every check."
        return f"{tests['passing']} of {tests['total']} tests pass on the fixed code{' so far' * (state == 'now')}."
    if state == "now":
        return "Teruji looks for tests that are missing around each fix."
    if state == "done":
        return f"{some(len(facts['suggested']), 'test')} suggested. They wait for you."
    return "At the end, new tests are suggested around each fix."


def summary(facts: dict) -> list:
    tests, spent = facts["tests"], money(facts["spent"])
    most = of_limit(facts["limit"], money(facts["limit"])) if facts["fixing"] else "this run only finds bugs"
    if facts["state"] == "working":
        ran = f"{tests['ran']} of {tests['total']} tests have run, {tests['failed'] or 'none'} failed."
        lead = [f"The run is working. {ran}"]
        tiles = [
            (f"{tests['ran']} of {tests['total']}", "tests have run"),
            (tests["failed"], "failed"),
            (lasted(facts["seconds"]), of_limit(facts["hours"], f"{facts['hours']:g} hour")),
            (spent, most),
        ]
    else:
        states = [p["state"] for p in facts["promises"]]
        split = ", ".join(f"{states.count(s)} {word(s, facts)[0].lower()}" for s in ORDER if s in states)
        unseen = tests["total"] - tests["readable"]
        lead = [*facts["headline"], *ending(facts)]
        tiles = [
            (len(states), f"promises: {split}" if states else "promises"),
            (
                tests["total"],
                f"tests: {tests['readable']} you can read, {unseen} hidden" if unseen else "tests you can read",
            ),
            (lasted(facts["seconds"]), some(tests["runs"], "test run")),
            (spent, most),
        ]
    return [
        el("p", prose(" ".join(lead)), class_="lead"),
        repair(facts),
        el("div", [el("div", el("b", big), el("span", small), class_="num") for big, small in tiles], class_="nums"),
        el(
            "ol",
            [
                el(
                    "li",
                    el("b", f"{n}. {name.capitalize()}"),
                    step_says(name, facts),
                    class_=facts["steps"][name],
                    aria_current="step" if facts["steps"][name] == "now" else None,
                )
                for n, name in enumerate(STEPS, 1)
            ],
            class_="steps",
        ),
    ]


def waiting(facts: dict) -> list:
    """What only a person can do after the run. The page shows the commands and runs none of them."""
    parts = []
    if fix := facts["to_fix"]:
        parts += [
            el("h3", "Fix what is broken"),
            command(fix["command"])
            if fix["command"]
            else el("p", prose("In your terminal, run the same command again, with `--fix` at the end.")),
            el(
                "p",
                "The model tries to write the fixes. That needs your own API key and sends your code to the company "
                "that runs the model. "
                f"Teruji stops the run when the cost it has counted reaches {money(fix['limit'])}.",
            ),
        ]
    if facts["head"] != facts["base"]:
        git = f"git -C {quote(facts['repo'])}"
        parts += [
            el("h3", "Read the fix. Merge it if you agree."),
            el("p", prose("The run pushed nothing and left your branches as they are. The fix is on `stabilized`.")),
            command(f"{git} log -p {facts['base'][:12]}..stabilized"),
            command(f"{git} merge stabilized"),
        ]
    if facts["to_pull"]:
        parts += [
            el(
                "p",
                "Or open a pull request with your GitHub login. The command shows you the text first, "
                "and asks before it pushes anything:",
            ),
            command(facts["to_pull"]),
        ]
    if facts["suggested"]:
        parts += [
            el("h3", f"Choose from {some(len(facts['suggested']), 'suggested test')}"),
            el("p", "Teruji looked for tests that are missing around the fix. No run uses them before you add them."),
            table(
                ("What it tries", "On the fixed code"),
                [
                    row([c["desc"], el("span", f" ({c['name']})", class_="soft")], c["standing"])
                    for c in facts["suggested"]
                ],
            ),
        ]
        if facts["profile"]:
            names = " ".join(quote(c["name"]) for c in facts["suggested"])
            parts += [
                el("p", "To choose, paste this into your coding agent, in your project:"),
                command(after_a_run(Path(facts["profile"]))),
                el(
                    "p",
                    prose(
                        "Or add them yourself. Keep the names you want in this command, and then run "
                        "`teruji profile check`. The tests you leave out are put aside."
                    ),
                ),
                command(f"teruji profile accept {quote(facts['profile'])} {names}"),
            ]
        else:
            pack = Path(facts["pack"])
            how = f"move it to `{pack / 'scenarios'}` and run `teruji approve {quote(str(pack))} --source <app>`"
            parts.append(el("p", prose(f"They are in `{pack / 'discovered'}`. To add one, {how}.")))
    if facts["unusable"]:
        parts.append(el("p", f"{some(facts['unusable'], 'suggested test')} could not be used.", class_="soft"))
    return parts


def diff_lines(text: str) -> list[Html]:
    """A change with its removed lines red and its added lines green. What git says about a file stays grey."""
    out, about = [], False
    for line in text.splitlines():
        about = line.startswith("diff --git ") or (about and not line.startswith("@@"))
        kind = "hunk" if about or line.startswith("@@") else {"+": "add", "-": "del"}.get(line[:1])
        if not (about and line.startswith(("diff --git ", "index "))):
            out.append(el("span", f"{line}\n", class_=kind))
    return out


TRIED = {
    "new": "being written",
    "proposed": "written, checks not finished",
    "proven": "passed the checks, review still to come",
    "approved": "passed every check",
    "merged": "committed to `stabilized`",
    "rejected": "dropped, a check failed",
    "unproven": "dropped, the test no longer fails without it",
    "blocked": "dropped, the review objected",
    "failed": "no fix written",
    "gave up": "no fix found",
    "rule looks wrong": "no fix, because the promise looks wrong",
}  # what the run saved about a try, in words for a reader


def attempt(number: int, a: dict, last: bool) -> Html:
    """One try at a fix: what its author said, the lines it changed, and how far its proof came."""
    old, new, others, hidden = (a["checks"][name] for name in CHECKS)
    proof = []
    if old[0]:
        proof += [
            row("It changed only what it may change", "Yes"),
            row(
                "The test still fails on the code before the fix", f"{old[0] - old[1]} of {some(old[0], 'run')} failed"
            ),
        ]
    if new[0]:
        proof.append(row("The test passes on the changed code", f"{new[1]} of {some(new[0], 'run')} passed"))
    if ran := others[0] + a["already_failing"]:
        rest = f", and {a['already_failing']} failed before it too" if a["already_failing"] else ""
        proof.append(row("No other test fails because of the fix", f"{others[1]} of {ran} passed{rest}"))
    if hidden[0]:
        check = "The hidden tests of this promise pass. The author of the fix never saw them"
        proof.append(row(check, f"{hidden[1]} of {hidden[0]} passed"))
    second = {"approved": "no objection", "merged": "no objection", "blocked": "an objection"}.get(a["state"])
    return el(
        "details",
        el(
            "summary",
            prose(f"Attempt {number}: {TRIED.get(a['state'], a['state'])}"),
            f", {some(a['lines'], 'line')} changed" if a["lines"] else None,
        ),
        el("p", prose(a["summary"])) if a["summary"] else None,
        el("pre", el("code", diff_lines(a["diff"])), class_="diff") if a["diff"] else None,
        table(("How it was proven" if second == "no objection" else "Check", "Result"), proof) if proof else None,
        el("p", f"A second session with the model reviewed the change and had {second}:") if second else None,
        el("blockquote", prose(a["reason"])) if a["reason"] else None,
        el("p", prose(f"Commit `{a['commit'][:12]}`."), class_="soft") if a["commit"] else None,
        id=f"a{a['id']}",
        open=last,
    )


def failed(test: dict, fixing: bool) -> list:
    """One failed test: what was wrong, the requests it made, and every try at a fix."""
    notes = []
    if test["label"] == "sometimes" and test["rate"]:
        notes.append(f"It fails in {test['rate']:.0%} of its runs.")
    if not test["attempts"] and test["state"] == "fixed":
        notes.append("It passes now, after the fix for another test.")
    elif not test["label"] and fixing:
        notes.append("Not run on the fixed code yet.")
    if test["reason"]:
        notes.append(f"Not fixed: {test['reason']}.")
    if test["cost"]:
        notes.append(f"Cost: {money(test['cost'])}.")
    requests = [
        row(r["step"], el("code", f"{r['method']} {r['path']}"), r["status"], failed=r["failed"])
        for r in test["requests"]
    ]
    return [
        el(
            "h4",
            test["desc"] or test["test"],
            el("span", f" ({test['test']})", class_="soft") if test["desc"] else None,
            [" ", el("span", "hidden test", class_="tag kept")] if test["hidden"] else None,
        ),
        el("p", f"What was wrong: {test['wrong']}.") if test["wrong"] else None,
        el("p", " ".join(notes), class_="soft") if notes else None,
        el(
            "details",
            el("summary", f"The {some(len(requests), 'request')} of this test"),
            table(("Step", "Request", "Answer"), requests),
            id=f"r{test['result']}",
        )
        if requests
        else None,
        [attempt(n, a, a is test["attempts"][-1]) for n, a in enumerate(test["attempts"], 1)],
        el(
            "p",
            "Everything about this failure: ",
            el("code", test["evidence"]),
            " Don't give this folder to an agent that writes a fix, because it shows the hidden test. "
            "Give it only the promise."
            if test["hidden"]
            else None,
            class_="soft",
        )
        if test["evidence"]
        else None,
    ]


def broken(facts: dict) -> list:
    """Each promise with a test that failed, the worst first."""
    return [
        el(
            "div",
            tag(promise["state"], facts),
            el("h3", prose(promise["quote"] or promise["id"])),
            el("p", source(promise), f" {some(len(promise['failed']), 'test')} failed.", class_="soft"),
            [failed(test, facts["fixing"]) for test in promise["failed"]],
            class_="card",
        )
        for promise in sorted(facts["promises"], key=lambda p: ORDER.index(p["state"]))
        if promise["failed"]
    ]


def promises(facts: dict) -> list:
    searched = facts["tests"]["total"] > facts["tests"]["readable"]
    rows = [
        row(
            [prose(p["quote"] or p["id"]), el("div", source(p), class_="soft")],
            f"{p['ran']} of {p['readable'] + (p['hidden'] if searched else 0)}",
            tag(p["state"], facts),
        )
        for p in sorted(facts["promises"], key=lambda p: ORDER.index(p["state"]))
    ]
    return [table(("Promise", "Tests that ran", "State"), rows)] if rows else []


def cost(facts: dict) -> list:
    if not facts["fixing"] and not facts["spent"]:
        return [el("p", "$0.00. This run only finds bugs. Running the tests costs nothing.", class_="lead")]
    roles = {
        "fixer": "Writing a fix",
        "reviewer": "Reviewing the fix",
        "suggester": "Suggesting tests",
        "unfinished": "Calls that did not finish",
    }
    rows = [
        row(roles.get(c["role"], c["role"]), c["test"], c["model"], c["turns"], money(c["usd"])) for c in facts["costs"]
    ]
    spent = f"{facts['spent']:.2f}"
    return [
        el("p", f"{money(facts['spent'])} {of_limit(facts['limit'], money(facts['limit']))}.", class_="lead"),
        el("progress", value=spent, max=f"{facts['limit']:.2f}", aria_label="How much of the limit is spent")
        if facts["limit"]
        else None,
        table(("Step", "For the test", "Model", "Turns", "Cost"), rows) if rows else None,
        el(
            "p",
            "Running the tests costs nothing. Writing a fix, reviewing it and suggesting tests are paid "
            "with your own API key. Teruji stops the run when the cost it has counted reaches "
            f"{money(facts['limit'])}. A call to the model that breaks off before its answer starts is not counted. "
            "One that is under way when you stop Teruji may not be counted either. So your bill can be higher than "
            "this page shows.",
            class_="soft",
        ),
    ]


def render(facts: dict) -> str:
    """The whole page. Its style and its one script are inside it, and the script holds nothing about the run."""
    working = facts["state"] == "working"
    count = sum(bool(p["failed"]) for p in facts["promises"])
    sections = [
        ("summary", "Summary", None, summary(facts)),
        ("waiting", "Waiting for you", None, [] if working else waiting(facts)),
        ("broken", "Broken promises", count, broken(facts)),
        ("promises", "All promises", len(facts["promises"]), promises(facts)),
        ("cost", "Cost", None, cost(facts)),
    ]
    sections = [s for s in sections if s[3]]
    started, took = time.localtime(facts["started"]), lasted(facts["seconds"])
    pill = {
        "working": (f"Working, {took} so far", "now"),
        "done": (f"Finished in {took}", "kept"),
        "stopped": (f"Stopped after {took}", "broken" if facts["outcome"] == "stopped" else "early"),
    }[facts["state"]]
    wrote = time.strftime("%H:%M:%S", time.localtime(facts["written"]))
    body = [
        el(
            "header",
            el(
                "div",
                MARK,
                el(
                    "div",
                    el("p", "Teruji report", class_="crumb"),
                    el("h1", f"{facts['app']}: run ", el("span", facts["run"])),
                    el(
                        "p",
                        f"Started {started.tm_mday} {time.strftime('%b %Y, %H:%M', started)}, "
                        f"on commit {facts['base'][:12]}.",
                        class_="soft",
                    ),
                ),
                class_="name",
            ),
            el("p", pill[0], class_=f"pill {pill[1]}"),
        ),
        [
            el(
                "p",
                "This page reloads every 5 seconds while the run works. ",
                el("button", "Stop reloading", type="button", id="pause", aria_pressed="false"),
                id="live",
                class_="soft",
                hidden=True,
            ),
            el(
                "p",
                f"The run wrote this page at {wrote} and not again since then, so it has probably stopped.",
                id="stale",
                class_="note early",
                hidden=True,
            ),
        ]
        if working
        else None,
        el(
            "nav",
            el(
                "ul",
                [
                    el("li", el("a", title, el("span", n, class_="n") if n is not None else None, href=f"#{key}"))
                    for key, title, n, _ in sections
                ],
            ),
            aria_label="Parts of this page",
        ),
        el("main", [el("section", el("h2", title), parts, id=key) for key, title, _, parts in sections]),
        el(
            "footer",
            el(
                "p",
                prose(
                    "The run wrote this page into its own folder, beside `report.md`. It loads nothing from the "
                    "internet. It shows what Teruji changed in your code and what was wrong with each failed test, "
                    "so read it before you share it."
                ),
            ),
        ),
    ]
    return SHELL.format(
        working=" data-working" if working else "",
        written=int(facts["written"]),
        policy=POLICY,
        title=escaped(f"Teruji: {facts['app']}, run {facts['run']}"),
        style=STYLE,
        script=SCRIPT,
        body=join(body),
    )


def write(store: Store, run_id: str, folder: Path) -> Path:
    """Puts the page in place in one step, so that a browser never reads half of it."""
    folder.mkdir(parents=True, exist_ok=True)
    page, new, text = folder / "report.html", folder / "report.html.new", render(facts(store, run_id))
    new.unlink(missing_ok=True)  # in a saved run from somebody else, this can be a link to a file of the person
    with new.open("x", encoding="utf-8") as file:
        file.write(text)
    os.replace(new, page)
    return page


@contextmanager
def keeping(state: Path, run_id: str, folder: Path, every: float = 2):
    """Writes the page before a run begins, so that it can be opened at once, and again and again while it works."""
    store, done = Store(state), Event()  # a connection of its own, because the run saves its steps on the other one
    write(store, run_id, folder)

    def keep() -> None:
        while not done.wait(every):
            write(store, run_id, folder)

    thread = Thread(target=keep, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()
