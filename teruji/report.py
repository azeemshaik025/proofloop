import json
import re
from pathlib import Path
from shlex import quote

from teruji.kit import CACHE
from teruji.loop import NO_FIXER
from teruji.pack import PackError, profile_of, read_yaml, squash
from teruji.profile.check import RUNS
from teruji.repo import Repo
from teruji.store import Store
from teruji.suggest import standing

STATES = {
    "parked": "not fixed", "open": "unfinished", "untried": "broken", "again": "waiting", "merged": "fixed"
}  # fmt: skip
# In a sentence and above a promise, `unfinished` alone does not say what is unfinished
COUNTED = STATES | {"open": "with an unfinished fix", "untried": "with no fix yet", "again": "not fully tested again"}
TITLES = STATES | {"open": "fix not finished", "again": "not fully tested"}
SHOULD = {
    "==": "should be", "!=": "should not be", ">=": "should be at least", "<=": "should be at most",
    ">": "should be more than", "<": "should be less than",
}  # fmt: skip


def plain(failures: str) -> str:
    """What went wrong, in words. A message that is not understood keeps its first line, so no value is guessed."""
    messages = [f["message"] for f in json.loads(failures)]
    if not messages:
        return ""
    first = messages[0]
    if unlisted := re.search(r"Error: (\w+) operation request response code '(\d+)' does not exist", first):
        said = f"{unlisted[1]} returned {unlisted[2]}, which the OpenAPI file does not list"
        return next((m for m in messages if m.endswith(f" returned {unlisted[2]}")), said)
    if differs := re.search(r"\[Reason: (.+?), FieldPath: (\$[^\s,]*)\]", first):
        return f"the answer does not match the OpenAPI file: {differs[1]} at {differs[2]}"
    return comparison(first) or first.splitlines()[0]


def comparison(message: str) -> str | None:
    """The part of a failed condition that is false, with its real value, from the tree that runn prints."""
    head, _, tree = message.partition("Condition:\n")
    if not tree:
        return None
    # Below its first line, a tree writes {.title} as .title and {# == 200} as # == 200
    lines = re.sub(r"\{([.#][^{}]*)\}", r"\1", tree).splitlines()
    nodes = [(0, lines[0].strip(), "")]
    for line in lines[1:]:
        if found := re.match(r"([\s│]*)[├└]── (.*)", line):
            text, _, value = found[2].partition(" => ")
            nodes.append((len(found[1]) // 4 + 1, text, value))
    at = 0
    while True:
        depth, text, _ = nodes[at]
        below = []
        for n in range(at + 1, len(nodes)):
            if nodes[n][0] <= depth:
                break
            if nodes[n][0] == depth + 1:
                below.append(n)
        if not below:
            return None
        _, left, value = nodes[below[0]]
        if not text.startswith(f"{left} && "):
            break
        at = next((n for n in below if nodes[n][2] == "false"), None)
        if at is None:
            return None
    for sign, should in SHOULD.items():
        if text.startswith(f"{left} {sign} ") and value and value != "[not evaluated]":
            right = text.removeprefix(f"{left} {sign} ")
            right = next((nodes[n][2] for n in below[1:] if nodes[n][1] == right and nodes[n][2]), right)
            name = re.sub(
                r"count\(fromJSON\(current\.stdout\)\.statuses, # == (\d+)\)", r"the number of \1 answers", left
            )
            name = re.sub(r"map\(([\w.]+), \.([\w.]+)\)", r"the \2 values in \1", name)
            verb = "are" if " values in " in name else "is"
            but = "" if sign == "!=" else f", but {verb} {short(value)}"
            return f"{name.replace('current.res.', '')} {should} {short(right)}{but}"
    return None


def short(text: str, longest: int = 120) -> str:
    return text if len(text) <= longest else f"{text[:longest]}…"


def some(count: int, thing: str) -> str:
    return f"{count} {thing}{'' if count == 1 else 's'}"


def stage(bug, fixing: bool, tried: bool, fails: bool) -> str:
    """Which of STATES a bug is in. When nobody has begun a fix for it, there is none to finish.

    `fails`: on the code as it is now. If not, the fix for another test may have repaired it, so it is tested again.
    """
    if tried or bug["state"] == "merged" or (fixing and bug["state"] == "parked"):
        return bug["state"]
    return "untried" if fails else "again"


def state(bugs: list) -> str:
    """Of a promise: fixed only when every bug that breaks it is."""
    return next(s for s in STATES if any(b["state"] == s for b in bugs))


def headline(store: Store, run, promises: dict[str, list], no_fix: bool) -> list[str]:
    tests = sum(map(len, promises.values()))
    if promises and no_fix:
        out = [f"{some(len(promises), 'promise')} {'is' if len(promises) == 1 else 'are'} broken. "
               f"{some(tests, 'test')} failed. This run only looked for bugs, so nothing was fixed."]  # fmt: skip
        return out + ["One mistake in the code can make several tests fail."] * (tests > len(promises))
    if promises:
        states = [state(bugs) for bugs in promises.values()]
        order = ("merged", "parked", "open", "untried", "again")
        counts = ", ".join(f"{states.count(s)} {COUNTED[s]}" for s in order if s in states)
        return [f"{some(len(promises), 'promise')} {'was' if len(promises) == 1 else 'were'} broken: {counts}. "
                f"{some(tests, 'test')} failed."]  # fmt: skip
    ran, failed = store.row(
        "select count(distinct scenario), count(distinct case when not passed then scenario end) from results "
        "where run_id = ?", run["id"],
    )  # fmt: skip
    if failed:
        return [f"{some(ran, 'test')} ran and {failed} failed, but the run ended before it could be confirmed."]
    if not ran:
        return ["No test ran."]
    if run["outcome"] == "settled":
        return [f"All {some(ran, 'test')} passed."]
    return [f"{some(ran, 'test')} ran and none failed, but the run did not finish."]


def ended(store: Store, run) -> tuple[str, str]:
    """How a run ended: settled, money limit, time limit, stopped or interrupted. And why, if it stopped.

    A run that no process works on any more was interrupted, even if it could not save that.
    """
    word, _, why = (run["outcome"] or "").partition(": ")
    return word or ("still running" if store.working(run["id"]) else "interrupted"), why


def exit_code(store: Store, run_id: str) -> int:
    """0 only for a finished run in which every test passed. 1 if a test failed, whatever came after. If not, 2."""
    ran, failed = store.row("select count(*), coalesce(sum(not passed), 0) from results where run_id = ?", run_id)
    if failed:
        return 1
    return 0 if ran and store.row("select outcome from runs where id = ?", run_id)["outcome"] == "settled" else 2


def state_for(pack: Path | None) -> Path:
    """The runs of a profile stay with it. Their evidence shows the hidden tests, so it must not get into the app."""
    folder = pack and profile_of(pack)
    return folder / RUNS if folder else Path("state")


def kept_in(state: Path) -> str:
    """For a command that names a run and no profile: the option that says where the runs are, if not in `state`."""
    return "" if state == state_for(None).resolve() else f"--state {quote(str(state))} "


def to_continue(run_id: str, state: Path) -> str:
    """The command that goes on with a run."""
    return f"teruji {kept_in(state)}run --resume {quote(run_id)}"


def is_try(state: Path) -> bool:
    """A run of `teruji try`. Most people start that with uvx, and have no `teruji` that they could call."""
    return state.parent == (CACHE / "try").resolve()


def to_go_on(store: Store, run_id: str, how: str) -> str:
    """What a person does after a run that ended early. `how` is its outcome."""
    again, broke = to_continue(run_id, store.folder), how == "stopped"
    begin = "When that is repaired" if broke else "To continue"
    option = {"money limit": " --max-usd", "time limit": " --max-hours"}.get(how, "")
    higher = " and a higher number" if option else ""
    if not is_try(store.folder):
        if broke:
            return f"{begin}, `{again}` continues from here. If the repair changed your app, start a new run instead."
        return f"{begin}, use `{again}{option}`{higher}."
    if not store.spent(run_id):
        return f"{begin}, run the same command again." if broke else "To start again, run the same command."
    rest = again.removeprefix("teruji ") + option
    return (
        f"{begin}, run the same command again, but replace `try` and everything after it with `{rest}`{higher}. "
        "If you start again instead, you pay for the same work again."
    )


def to_pull(run_id: str, state: Path) -> str:
    """The command that opens a pull request with the fixes of a run."""
    return f"teruji {kept_in(state)}pull-request {quote(run_id)}"


def to_fix(run, state: Path, repo: Repo) -> str:
    """The command of a new run that also fixes, on the commit that this run tested."""
    pack = Path(run["pack"])
    folder = profile_of(pack)
    place = "" if state.resolve() == state_for(pack).resolve() else f"--state {quote(str(state.resolve()))} "
    tests = f"--profile {quote(str(folder))}" if folder else f"--pack {quote(str(pack))}"
    ref = "" if repo.sha("HEAD") == run["base"] else f" --ref {run['base'][:12]}"
    return f"teruji {place}run {tests} --repo {quote(str(repo.path))}{ref} --fix"


def report(store: Store, run_id: str) -> str:
    run = store.row("select * from runs where id = ?", run_id)
    bugs = store.rows(
        "select b.*, r.failures, r.evidence, r.purpose from bugs b join results r on r.id = b.result_id "
        "where b.run_id = ? order by b.id",
        run_id,
    )
    count = store.row(
        "select count(*) as runs, count(distinct scenario) as scenarios from results where run_id = ?", run_id
    )
    minutes = ((run["finished"] or run["started"]) - run["started"]) / 60
    no_fix = not run["fix"]
    tried = {a["bug_id"] for a in store.rows("select bug_id from attempts")}
    ran = "select scenario, min(passed) as passes from results where run_id = ? and head = ? group by scenario"
    now = {r["scenario"]: r["passes"] for r in store.rows(ran, run_id, run["head"])}
    bugs = [dict(b) | {"now": now.get(b["scenario"])} for b in bugs]
    bugs = [b | {"state": stage(b, run["fix"], b["id"] in tried, b["now"] == 0)} for b in bugs]
    promises = {b["rule"]: [x for x in bugs if x["rule"] == b["rule"]] for b in bugs}
    try:
        rules = read_yaml(Path(run["pack"]) / "rules.yaml")
    except PackError:
        rules = {}
    how, why = ended(store, run)
    out = [
        f"# Run {run_id}",
        "",
        *headline(store, run, promises, no_fix),
        "",
        f"Outcome: {how}. {count['runs']} runs of {count['scenarios']} tests "
        f"in {some(round(minutes), 'minute')}, ${store.spent(run_id):.2f}.",
    ]
    folder, go_on = store.folder, to_go_on(store, run_id, how)
    if how in ("money limit", "time limit"):
        out[-1] += f" So not everything was done, and suggesting missing tests comes last. {go_on}"
    elif how == "interrupted":
        out[-1] += f" {go_on}"
    elif how == "stopped":
        said, _, log = why.partition("\n")
        out += ["", "## Why it stopped", "", said, *([""] * bool(log)), *(f"    {line}" for line in log.splitlines())]
        if (error := folder / run_id / "error.txt").is_file():
            out += ["", f"The whole error is in {error}"]
        out += ["", go_on]
    if run["head"] != run["base"]:
        out += ["", f"Fixes are on `stabilized` at {run['head'][:12]}, starting from {run['base'][:12]}."]
    for rule_id, broken in sorted(promises.items(), key=lambda p: list(STATES).index(state(p[1]))):
        rule = rules.get(rule_id)
        source = ""
        if rule:
            source = "In your own words" if rule["source"] == "person" else f"From {rule['source']}"
            source += f" ({rule_id}). "
        title = TITLES[state(broken)] if run["fix"] else STATES["parked"]  # only looking leaves no fix unfinished
        out += [
            "",
            f"## {title.capitalize()}: {squash(rule['quote']) if rule else rule_id}",
            "",
            f"{source}{some(len(broken), 'test')} failed.",
            "",
        ]
        for bug in broken:
            out += failed_test(store, bug)
    cases = [
        c for r in store.rows("select cases from suggestions where run_id = ?", run_id) for c in json.loads(r["cases"])
    ]
    if cases:
        out += suggested(cases, Path(run["pack"]))
    return "\n".join(out) + "\n"


def failed_test(store: Store, bug) -> list[str]:
    hidden = " (hidden test, last search)" if bug["purpose"] == "search" else ""
    out = [f"- {bug['scenario']}{hidden}: {plain(bug['failures'])}"]
    if not bug["label"]:
        out.append("  - Not confirmed yet")
    elif bug["label"] == "sometimes" and bug["failure_rate"]:
        out.append(f"  - Fails in {bug['failure_rate']:.0%} of its runs")
    if bug["reason"] and bug["reason"] != NO_FIXER:
        out.append(f"  - Not fixed: {bug['reason']}")
    spent = store.row("select coalesce(sum(usd), 0) as usd from costs where bug_id = ?", bug["id"])["usd"]
    if spent:
        out.append(f"  - Cost: ${spent:.2f}")
    attempts = store.rows("select * from attempts where bug_id = ? order by id", bug["id"])
    if bug["state"] == "merged" and not attempts:
        out.append("  - Passes now, after the fix for another test")
    elif bug["state"] == "again" and bug["now"]:
        out.append("  - Passes so far, after the fix for another test")
    elif bug["state"] == "again":
        out.append("  - Not run on the fixed code yet")
    for a in attempts:
        detail = " ".join((a["reason"] or a["summary"] or "").split())
        out.append(f"  - Attempt {a['fixer']}.{a['round']}: {a['state']}{'. ' + short(detail, 300) if detail else ''}")
    return [*out, f"  - Evidence: {bug['evidence']}"]


def suggested(cases: list[dict], pack: Path) -> list[str]:
    good = [c for c in cases if "problem" not in c]
    # What a fix broke comes first, then other failures, then the rest
    good.sort(key=lambda c: (not c["now"], c["before"] > 0))
    out = ["", "## Suggested tests", ""]
    if good:
        how = f"To accept one, move it to `{pack / 'scenarios'}` and run `teruji approve {pack} --source <app>`."
        if profile := profile_of(pack):
            how = (
                f"To add some, run `teruji profile accept {quote(str(profile))}` with their names, such as "
                f"{good[0]['name']}, and then `teruji profile check`. The others are declined."
            )
        out += [f"{how} No run uses them before.", ""]
        out += [f"- `{pack / 'discovered' / c['file']}`: {c['desc']}. {standing(c)}" for c in good]
    if dropped := len(cases) - len(good):
        out += ["", f"{dropped} suggestion{'s' if dropped > 1 else ''} could not be used."]
    return out
