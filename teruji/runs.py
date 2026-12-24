"""What is known about a run, as plain data. The page, the terminal and the dashboard all show these facts."""

import json
import re
import time
from functools import lru_cache
from pathlib import Path

from teruji.github import origin
from teruji.kit import CACHE
from teruji.loop import NO_FIXER, Settings
from teruji.pack import Pack, PackError, profile_of, squash
from teruji.repo import Repo, RepoError
from teruji.report import STATES, ended, headline, plain, to_continue, to_fix, to_pull
from teruji.store import Store
from teruji.suggest import standing

STEPS = ("test", "fix", "revalidate", "discover")
CHECKS = ("old", "new", "others", "hidden")
PROVING = ("proposed", "approved", "proven")  # a fix that is written and not merged, as the run takes them up
# Python calls these printable, but they show nothing
BLANK = re.compile(r"[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")


@lru_cache(maxsize=8)
def profile(pack: str, approved: int) -> tuple[dict, dict]:
    """The promises and the tests of a pack. Reading them takes a second, so it is done once for each approval."""
    try:
        found = Pack(pack)
    except PackError:
        return {}, {}
    tests = {
        s.id: {"rule": s.rule, "hidden": s.hidden, "desc": None if s.hidden else s.desc}
        for s in (*found.scenarios, *found.hidden)
    }
    return found.rules, tests


def marked(change: bytes) -> str:
    """A change with a mark for each character that a reader can't see.

    Some of them end a line, so that the rest of a changed line would look like code that was there before.
    """
    return "".join(
        c if c in "\n\t" or (c.isprintable() and not BLANK.match(c)) else f"<U+{ord(c):04X}>"
        for c in change.decode(errors="replace")
    )


def attempts_of(store: Store, run_id: str) -> dict[int, list]:
    """Every try at a fix, under the bug that it is for."""
    checks: dict[int, dict] = {}
    # Another test that fails with the fix, and failed before it too, says nothing about the fix
    for r in store.rows(
        "select attempt_id, case when purpose = 'others' and exists ("
        "select 1 from results o where o.attempt_id = r.attempt_id and o.scenario = r.scenario "
        "and o.purpose = 'others-old' and not o.passed) then 'failed before' else purpose end as kind, "
        "count(*) as ran, sum(passed) as passed from results r "
        "where run_id = ? and attempt_id is not null group by attempt_id, kind",
        run_id,
    ):
        checks.setdefault(r["attempt_id"], {})[r["kind"]] = [r["ran"], r["passed"]]
    found: dict[int, list] = {}
    for a in store.rows(
        "select a.* from attempts a join bugs b on b.id = a.bug_id where b.run_id = ? order by a.id", run_id
    ):
        folder = store.folder / run_id / "attempts" / f"{a['bug_id']}-{a['fixer']}" / f"round{a['round']}"
        diff = (folder / "change.diff").resolve()
        # In a folder of runs that came from somebody else, it can be a link to any file of this computer
        ours = a["head"] and diff.is_relative_to(store.folder) and diff.is_file()
        found.setdefault(a["bug_id"], []).append(
            {
                "id": a["id"],
                "fixer": a["fixer"],
                "round": a["round"],
                "state": a["state"],
                "summary": a["summary"],
                # After its first paragraph, a rejection lists requests with everything that was sent
                "reason": a["reason"].split("\n\n")[0] if a["reason"] and a["state"] == "rejected" else a["reason"],
                "lines": a["lines"],
                "commit": a["head"],
                "diff": marked(diff.read_bytes()) if ours else None,
                "checks": {name: checks.get(a["id"], {}).get(name, [0, 0]) for name in CHECKS},
                "already_failing": checks.get(a["id"], {}).get("failed before", [0])[0],
            }
        )
    return found


def failed_test(row, state: str, tests: dict) -> dict:
    """A test that failed. `row` is its first failure, or the bug that the run opened for it."""
    bug = dict(row) if "label" in row.keys() else {}
    hidden = row["purpose"] == "search"
    steps = {f.get("step") for f in json.loads(row["failures"])}
    traffic = Path(row["evidence"]) / "traffic.json"
    # What was sent and answered holds the logins of the test users, and a hidden test must not show what it does
    requests = json.loads(traffic.read_text()) if row["evidence"] and not hidden and traffic.is_file() else []
    return {
        "test": row["scenario"],
        "result": row["result_id"] if bug else row["id"],
        "hidden": hidden,
        "desc": tests.get(row["scenario"], {}).get("desc"),
        "wrong": plain(row["failures"]),
        "state": state,
        "label": bug.get("label"),
        "rate": bug.get("failure_rate"),
        "reason": None if bug.get("reason") == NO_FIXER else bug.get("reason"),
        "cost": 0,
        "evidence": row["evidence"],
        "requests": [
            {
                "step": r["step"],
                "method": r["method"],
                "path": r["path"],
                "status": r["status"],
                "failed": r["step"] in steps,
            }
            for r in requests
        ],
        "attempts": [],
    }


def fix_with(run, folder: Path) -> dict | None:
    """The command that also fixes, for a run that only looked and found something, and the cost that stops it."""
    if folder.parent == (CACHE / "try").resolve():
        limit = json.loads(run["settings"])["max_usd"]
        # `teruji try` stops at $2 by itself
        return {"command": "teruji try --fix" + f" --max-usd {limit:g}" * (limit != 2), "limit": limit}
    try:
        return {"command": to_fix(run, folder, Repo(run["repo"])), "limit": Settings.max_usd}
    except RepoError:  # the project was moved or deleted since
        return None


def facts(store: Store, run_id: str) -> dict:
    """Everything that the page shows about a run, as plain data without any HTML."""
    store.db.execute("begin")  # so that a result which the run saves meanwhile is in every answer or in none
    with store.db:
        return gathered(store, run_id)


def gathered(store: Store, run_id: str) -> dict:
    run = store.row("select * from runs where id = ?", run_id)
    how, why = ended(store, run)
    state = "working" if how == "still running" else "done" if how == "settled" else "stopped"
    settings = Settings(**json.loads(run["settings"]))
    lock = Path(run["pack"]) / "pack.lock"
    rules, tests = profile(run["pack"], lock.stat().st_mtime_ns if lock.is_file() else 0)
    seen = {
        r["scenario"]: r
        for r in store.rows(
            "select scenario, count(*) as runs, coalesce(sum(passed and head = ?), 0) as passes from results "
            "where run_id = ? group by scenario",
            run["head"],
            run_id,
        )
    }
    bugs = store.rows(
        "select b.*, r.failures, r.evidence, r.purpose from bugs b join results r on r.id = b.result_id "
        "where b.run_id = ? order by b.id",
        run_id,
    )
    costs = store.rows(
        "select c.*, b.scenario from costs c left join bugs b on b.id = c.bug_id where c.run_id = ? order by c.id",
        run_id,
    )
    attempts = attempts_of(store, run_id)
    broken: dict[str, list] = {}
    for bug in bugs:
        spent = sum(c["usd"] for c in costs if c["bug_id"] == bug["id"])
        test = failed_test(bug, STATES[bug["state"]], tests) | {"cost": spent, "attempts": attempts.get(bug["id"], [])}
        broken.setdefault(bug["rule"], []).append(test)
    # A test that just failed has no bug before the next step, and in a run of an older version it may never get one
    first = store.rows(
        "select * from results where id in (select min(id) from results where run_id = ? and not passed "
        "and purpose in ('clean', 'others-old', 'search') group by scenario) order by id",
        run_id,
    )
    for r in first:
        name = r["scenario"]
        if name in tests and name not in {b["scenario"] for b in bugs}:
            again = seen[name]["passes"] and r["head"] != run["head"]
            test = failed_test(r, STATES["merged" if again else "open"], tests)
            broken.setdefault(tests[name]["rule"], []).append(test)

    counted = {name for name, t in tests.items() if settings.hidden_passes or not t["hidden"]}
    promises = []
    for rule in [*rules, *(r for r in broken if r not in rules)]:
        mine = {name for name, t in tests.items() if t["rule"] == rule}
        used = mine & counted
        states = {t["state"] for t in broken.get(rule, [])}
        promises.append(
            {
                "id": rule,
                "quote": squash(rules[rule]["quote"]) if rule in rules else None,
                "source": rules[rule]["source"] if rule in rules else None,
                "state": next(
                    (s for s in STATES.values() if s in states),
                    "kept" if used and used <= seen.keys() else "waiting",
                ),
                "readable": sum(not tests[name]["hidden"] for name in mine),
                "hidden": sum(tests[name]["hidden"] for name in mine),
                "ran": len(used & seen.keys()),
                "failed": broken.get(rule, []),
            }
        )

    enough = {
        name
        for name in counted & seen.keys()
        if seen[name]["passes"] >= (settings.hidden_passes if tests[name]["hidden"] else settings.passes)
    }
    parked = {b["scenario"] for b in bugs if b["state"] == "parked"}
    merged = any(b["state"] == "merged" for b in bugs)
    # A run from before `runs.fix` was saved has the default there. Its bugs say it too
    fixing = bool(run["fix"]) and not any(b["reason"] == NO_FIXER for b in bugs)
    suggestions = store.rows("select cases from suggestions where run_id = ? order by id", run_id)
    # The run works on one bug at a time. Writing its fix is Fix. The checks and the review are Revalidate.
    # It stops testing at the first failure, and after the fix it goes on with the tests that never ran: Test again
    working = next((b for b in bugs if b["state"] == "open"), None)
    tried = {a["state"] for a in attempts.get(working["id"], [])} if working else set()
    # A test that just failed has no bug before the next step of the run, and is run again first
    waiting = any(t["state"] == STATES["open"] and not t["label"] for found in broken.values() for t in found)
    if state != "working":
        step = None
    elif fixing and working and working["label"] and working["head"] == run["head"]:
        step = "revalidate" if tried & set(PROVING) and "new" not in tried else "fix"
    elif working or waiting or not merged or counted - seen.keys():
        step = "test"
    else:
        step = "discover" if counted - parked <= enough else "revalidate"
    happened = {"test": bool(seen), "fix": bool(attempts), "revalidate": merged, "discover": bool(suggestions)}
    cases = [c for r in suggestions for c in json.loads(r["cases"])]
    # What a fix broke comes first, then other failures, then the rest
    good = sorted((c for c in cases if "problem" not in c), key=lambda c: (not c["now"], c["before"] > 0))
    folder = store.folder
    # A run that was killed could not save when it ended. Its last result is the nearest to that
    latest = store.row("select max(at) as at from results where run_id = ?", run_id)["at"] or run["started"]
    back = {word: state for state, word in STATES.items()}
    grouped = {p["id"]: [{"state": back[t["state"]]} for t in p["failed"]] for p in promises if p["failed"]}
    home = profile_of(Path(run["pack"]))
    return {
        "run": run_id,
        "app": Path(run["repo"]).name,
        "state": state,
        "outcome": None if state == "working" else how,
        "why": why,
        "headline": headline(store, run, grouped, not fixing) if state != "working" else [],
        "fixing": fixing,
        "step": step,
        "repeating": bool(step and working and not working["label"]),  # a failed test, to see if it always fails
        "steps": {
            name: "now" if name == step else "done" if happened[name] else "wait" if step and fixing else "skipped"
            for name in STEPS
        },
        "started": run["started"],
        "seconds": (run["finished"] or (time.time() if state == "working" else latest)) - run["started"],
        "written": time.time(),
        "base": run["base"],
        "head": run["head"],
        "tests": {
            "readable": sum(not t["hidden"] for t in tests.values()),
            "hidden": sum(t["hidden"] for t in tests.values()),
            "total": len(counted),
            "ran": len(counted & seen.keys()) if tests else len(seen),
            "passing": len(enough),
            "failed": len({t["test"] for p in promises for t in p["failed"]}),
            "runs": sum(r["runs"] for r in seen.values()),
            "passes": settings.passes,
            "hidden_passes": settings.hidden_passes,
        },
        "spent": store.spent(run_id),
        "limit": settings.max_usd,
        "hours": settings.max_hours,
        "promises": promises,
        "suggested": [{"name": c["name"], "desc": c["desc"], "standing": standing(c)} for c in good],
        "unusable": len(cases) - len(good),
        "costs": [
            {"role": c["role"], "model": c["model"], "turns": c["turns"], "usd": c["usd"], "test": c["scenario"]}
            for c in costs
        ],
        "again": to_continue(run_id, folder),
        "to_fix": fix_with(run, folder) if state == "done" and grouped and not fixing else None,
        "to_pull": to_pull(run_id, folder) if merged and state != "working" and origin(Repo(run["repo"])) else None,
        "repo": run["repo"],
        "pack": run["pack"],
        "profile": str(home) if home else None,
        "folder": str(folder / run_id),
        "error": str(error) if (error := folder / run_id / "error.txt").is_file() else None,
    }
