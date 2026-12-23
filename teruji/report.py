import json
from pathlib import Path

from teruji.store import Store
from teruji.suggest import standing


def first_line(failures: str) -> str:
    found = json.loads(failures)
    return " ".join(found[0]["message"].split())[:200] if found else ""


def report(store: Store, run_id: str) -> str:
    run = store.row("select * from runs where id = ?", run_id)
    bugs = store.rows(
        "select b.*, r.failures, r.evidence, r.purpose from bugs b join results r on r.id = b.result_id "
        "where b.run_id = ? order by b.state = 'parked' desc, b.id",
        run_id,
    )
    count = store.row(
        "select count(*) as runs, count(distinct scenario) as scenarios from results where run_id = ?", run_id
    )
    searched = sum(b["purpose"] == "search" for b in bugs)
    minutes = ((run["finished"] or run["started"]) - run["started"]) / 60
    by_state = {s: [b for b in bugs if b["state"] == s] for s in ("merged", "parked", "open")}
    out = [
        f"# Run {run_id}",
        "",
        f"Outcome: {run['outcome'] or 'still running'}. {count['runs']} runs of {count['scenarios']} tests "
        f"in {minutes:.0f} minutes, ${store.spent(run_id):.2f}.",
        "",
        f"Found {len(bugs)} bug{'s' if len(bugs) != 1 else ''}: {len(by_state['merged'])} fixed, "
        f"{len(by_state['parked'])} parked, {len(by_state['open'])} unfinished."
        + (f" {searched} came from the last search." if searched else ""),
    ]
    if run["head"] != run["base"]:
        out += ["", f"Fixes are on `stabilized` at {run['head'][:12]}, starting from {run['base'][:12]}."]
    for bug in bugs:
        rate = f", fails {bug['failure_rate']:.0%} of the time" if bug["label"] == "sometimes" else ""
        out += [
            "",
            f"## {bug['scenario']}: {bug['state']}",
            "",
            f"- Rule: {bug['rule']}",
            f"- Label: {bug['label'] or 'not confirmed yet'}{rate}",
            f"- Failure: {first_line(bug['failures'])}",
            f"- Evidence: {bug['evidence']}",
        ]
        if bug["purpose"] == "search":
            out.append("- Found by the last search, with a hidden scenario")
        if bug["reason"]:
            out.append(f"- Reason: {bug['reason']}")
        spent = store.row("select coalesce(sum(usd), 0) as usd from costs where bug_id = ?", bug["id"])["usd"]
        if spent:
            out.append(f"- Cost: ${spent:.2f}")
        for a in store.rows("select * from attempts where bug_id = ? order by id", bug["id"]):
            detail = " ".join((a["reason"] or a["summary"] or "").split())[:300]
            out.append(f"- Attempt {a['fixer']}.{a['round']}: {a['state']}{'. ' + detail if detail else ''}")
    cases = [
        c for r in store.rows("select cases from suggestions where run_id = ?", run_id) for c in json.loads(r["cases"])
    ]
    if cases:
        out += suggested(cases, Path(run["pack"]))
    return "\n".join(out) + "\n"


def suggested(cases: list[dict], pack: Path) -> list[str]:
    good = [c for c in cases if "problem" not in c]
    # What a fix broke comes first, then other failures, then the rest
    good.sort(key=lambda c: (not c["now"], c["before"] > 0))
    out = ["", "## Suggested tests", ""]
    if good:
        out += [
            f"To accept one, move it to `{pack / 'scenarios'}` and run `teruji approve`. No run uses it before.",
            "",
        ]
        out += [f"- `{pack / 'discovered' / c['file']}`: {c['desc']}. {standing(c)}" for c in good]
    if dropped := len(cases) - len(good):
        out += ["", f"{dropped} suggestion{'s' if dropped > 1 else ''} could not be used."]
    return out
