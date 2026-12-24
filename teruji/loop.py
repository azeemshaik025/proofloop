"""Decides what happens next, from saved state alone. Knows nothing about HTTP, Docker or databases."""

import json
import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from teruji.labels import TOO_RARE_PASSES, passes_needed
from teruji.store import Store

RERUNS = 4
ESTIMATE_RUNS = 20
NO_FIXER = "no fixer is configured"
LOOKS_WRONG = "the promise looks wrong"  # how the reason starts when the fixer says so
STOP = Event()  # set when the person stops Teruji, so that nothing is tried again


@dataclass(frozen=True)
class Settings:
    workers: int = 5
    passes: int = 5
    hidden_passes: int = 1  # of each hidden scenario in the last search, 0 for no search
    max_usd: float = 50
    max_hours: float = 8
    fixers: int = 1
    turns: int = 40
    fixer_usd: float = 3
    resubmissions: int = 2


class StopRun(Exception):
    """The setup is broken, so no result can be trusted."""


class BadBuild(Exception):
    """The code under test does not start."""


class Loop:
    """`kit` has build(src, version) and run(scenario, build). `fix(loop, bug)` does one step of fixing a bug.

    `suggest(loop, bug)` looks for scenarios that are missing around a merged fix. The loop never runs them.
    """

    def __init__(
        self, store: Store, run_id: str, kit, repo, scenarios: list, work: Path, fix=None, hidden: list | None = None,
        suggest=None,
    ) -> None:  # fmt: skip
        self.store, self.run_id, self.kit, self.repo, self.work = store, run_id, kit, repo, Path(work)
        self.scenarios = {s.id: s for s in scenarios}
        self.hidden = {s.id: s for s in hidden or []}
        self.fix: Callable[[Loop, dict], None] | None = fix
        self.suggest: Callable[[Loop, dict], None] | None = suggest
        self.settings = Settings(**json.loads(self.info["settings"]))
        self.builds: dict[str, object] = {}

    @property
    def info(self):
        return self.store.row("select * from runs where id = ?", self.run_id)

    @property
    def head(self) -> str:
        return self.info["head"]

    @property
    def everything(self) -> dict:
        return self.scenarios | self.hidden

    def run(self) -> str:
        while not self.info["finished"]:
            self.step()
        return self.info["outcome"]

    def step(self) -> None:
        """One unit of work. Whatever a crash interrupts is chosen again by the next call."""
        try:
            if failure := self.unexplained_failure():  # before the limits, so that the report has every failed test
                self.open_bug(failure)
            elif limit := self.limit_reached():
                self.finish(limit)
            elif bugs := self.open_bugs():
                self.work_on(bugs[0])
            elif picks := self.picks():
                self.measure(self.head, picks, "clean", stop_on_failure=True)
            elif unsearched := self.unsearched():
                self.measure(self.head, unsearched, "search", stop_on_failure=True)
            elif self.suggest and (bug := self.unstudied()):
                self.suggest(self, bug)
            else:
                self.finish("settled")
        except StopRun as exc:
            if not isinstance(exc.__cause__, BadBuild):  # an app that does not start has said why in its own log
                self.work.mkdir(parents=True, exist_ok=True)
                (self.work / "error.txt").write_text("".join(traceback.format_exception(exc.__cause__)))
            self.finish(f"stopped: {exc}")

    def open_bug(self, failure) -> None:
        self.store.add(
            "bugs", run_id=self.run_id, head=self.head, scenario=failure["scenario"],
            rule=self.everything[failure["scenario"]].rule, result_id=failure["id"],
        )  # fmt: skip

    def finish(self, outcome: str) -> None:
        self.store.update("runs", self.run_id, finished=time.time(), outcome=outcome)

    def limit_reached(self) -> str | None:
        if time.time() - self.info["started"] > self.settings.max_hours * 3600:
            return "time limit"
        if self.money_left() <= 0:
            return "money limit"
        return None

    def money_left(self) -> float:
        # Costs are whole millionths of a dollar. Without the rounding, their sum can miss the limit by a hair
        return round(self.settings.max_usd - self.store.spent(self.run_id), 6)

    def open_bugs(self) -> list:
        return self.store.rows("select * from bugs where run_id = ? and state = 'open' order by id", self.run_id)

    def parked(self) -> set[str]:
        rows = self.store.rows("select scenario from bugs where run_id = ? and state = 'parked'", self.run_id)
        return {r["scenario"] for r in rows}

    def unexplained_failure(self):
        """A failure on the current commit that has no bug yet. `others` ran while this commit was being proven, and
        `others-old` while a fix for it was."""
        rows = self.store.rows(
            "select * from results where run_id = ? and head = ? "
            "and purpose in ('clean', 'others', 'others-old', 'search') and not passed order by id",
            self.run_id, self.head,
        )  # fmt: skip
        known = self.parked() | {bug["scenario"] for bug in self.open_bugs()}
        return next((r for r in rows if r["scenario"] not in known), None)

    def unstudied(self):
        """A merged fix that nobody has looked around yet."""
        return self.store.row(
            "select * from bugs where run_id = ? and id in (select bug_id from attempts where state = 'merged') "
            "and id not in (select bug_id from suggestions) order by id",
            self.run_id,
        )

    def suggested(self) -> list[dict]:
        rows = self.store.rows("select cases from suggestions where run_id = ? order by id", self.run_id)
        return [c for r in rows for c in json.loads(r["cases"])]

    def picks(self) -> list[str]:
        """The next scenarios to run: fewest clean passes first, then failed before, then least recent, then id."""
        rows = self.store.rows(
            "select scenario, sum(passed and head = ?) as passes, max(not passed) as failed, max(id) as latest "
            "from results where run_id = ? and purpose in ('clean', 'confirm', 'estimate', 'new', 'others') "
            "group by scenario",
            self.head, self.run_id,
        )  # fmt: skip
        seen = {r["scenario"]: r for r in rows}
        parked = self.parked()
        order = []
        for name in self.scenarios:
            if name in parked:
                continue
            row = seen.get(name)
            passes, failed, latest = (row["passes"], row["failed"], row["latest"]) if row else (0, 0, 0)
            for count in range(passes, self.settings.passes):
                order.append((count, -failed, latest if count == passes else float("inf"), name))
        return [name for *_, name in sorted(order)[: self.settings.workers * 4]]

    def unsearched(self) -> list[str]:
        """Hidden scenarios that the last search still has to run. A pass while this commit was being proven counts."""
        rows = self.store.rows(
            "select scenario, sum(passed) as passes from results where run_id = ? and head = ? group by scenario",
            self.run_id, self.head,
        )  # fmt: skip
        passes, parked = {r["scenario"]: r["passes"] for r in rows}, self.parked()
        order = [
            (count, name)
            for name in self.hidden.keys() - parked
            for count in range(passes.get(name, 0), self.settings.hidden_passes)
        ]
        return [name for _, name in sorted(order)[: self.settings.workers * 4]]

    def build(self, head: str, known: bool = True):
        """The build of a commit. A known one has started before, so if it fails now the setup is broken."""
        if head not in self.builds:
            src = self.source(head)
            self.builds[head] = self.trusted(lambda: self.kit.build(src, head[:12]), known)
        return self.builds[head]

    def source(self, head: str) -> Path:
        src = self.work / "src" / head[:12]
        return src if src.exists() else self.repo.export(head, src)

    def trusted(self, call: Callable, known: bool = True):
        """What fails twice here is the setup, so stop. Only unproven code may fail to start."""
        for last in (False, True):
            try:
                return call()
            except Exception as exc:
                if last and isinstance(exc, BadBuild) and not known:
                    raise
                if last or STOP.is_set():
                    raise StopRun(str(exc) if isinstance(exc, BadBuild) else f"{type(exc).__name__}: {exc}") from exc

    def measure(
        self, head: str, names: list[str], purpose: str, stop_on_failure: bool = False, build=None, **links
    ) -> None:
        """Run scenarios side by side. Each result is saved as soon as it exists."""
        known = build is None
        build = build or self.build(head)
        everything = self.everything

        def once(name: str):
            return name, self.trusted(lambda: self.kit.run(everything[name], build), known)

        with ThreadPoolExecutor(self.settings.workers) as pool:
            jobs = [pool.submit(once, name) for name in names]
            try:
                for job in as_completed(jobs):
                    if job.cancelled():
                        continue
                    name, result = job.result()
                    self.store.add(
                        "results", run_id=self.run_id, head=head, scenario=name, purpose=purpose,
                        passed=result.passed, failures=result.failures, seconds=result.seconds,
                        evidence=result.evidence, **links,
                    )  # fmt: skip
                    if stop_on_failure and not result.passed:
                        for waiting in jobs:
                            waiting.cancel()
            finally:
                for waiting in jobs:
                    waiting.cancel()

    def outcomes(self, bug, purpose: str) -> list[bool]:
        rows = self.store.rows(
            "select passed from results where bug_id = ? and purpose = ? and head = ?", bug["id"], purpose, bug["head"]
        )
        return [bool(r["passed"]) for r in rows]

    def follow(self, bug) -> bool:
        """For a bug from before a fix for another one. Did that fix this one too?"""
        rows = self.store.rows(
            "select id, passed from results where run_id = ? and head = ? and scenario = ? order by id",
            self.run_id, self.head, bug["scenario"],
        )  # fmt: skip
        if failed := next((r["id"] for r in rows if not r["passed"]), None):
            self.store.update("bugs", bug["id"], head=self.head, result_id=failed, label=None)
            return True
        if not bug["label"]:
            return False  # how often it failed says how many passes it needs
        # Nobody wrote a fix for it, so a rate that is only an estimate is not enough to say that it is gone
        needed = bug["passes"] if bug["label"] == "always" else TOO_RARE_PASSES
        if missing := max(0, needed - len(rows)):
            purpose = "search" if bug["scenario"] in self.hidden else "clean"
            self.measure(self.head, [bug["scenario"]] * missing, purpose, stop_on_failure=True)
        else:
            self.store.update("bugs", bug["id"], state="merged")
        return True

    def work_on(self, bug) -> None:
        if bug["head"] != self.head and self.follow(bug):
            return
        if bug["label"]:
            if self.fix:
                self.fix(self, bug)
            else:
                self.park(bug, NO_FIXER)
            return
        reruns = self.outcomes(bug, "confirm")
        if missing := RERUNS - len(reruns):
            self.measure(bug["head"], [bug["scenario"]] * missing, "confirm", bug_id=bug["id"])
        elif not any(reruns):
            self.store.update("bugs", bug["id"], label="always", failure_rate=1.0, passes=passes_needed(1))
        else:
            estimate = self.outcomes(bug, "estimate")
            if missing := ESTIMATE_RUNS - len(estimate):
                self.measure(bug["head"], [bug["scenario"]] * missing, "estimate", bug_id=bug["id"])
                return
            rate = estimate.count(False) / len(estimate)
            found = {"label": "sometimes", "failure_rate": rate, "passes": passes_needed(rate)}
            if not rate:  # a fix for it could never be kept, so no model is paid to write one
                failed, runs = self.store.row(
                    "select sum(not passed), count(*) from results where run_id = ? and head = ? and scenario = ?",
                    self.run_id, bug["head"], bug["scenario"],
                )  # fmt: skip
                seldom = f"it failed in {failed} of {runs} runs, but in none of the last {len(estimate)}"
                found |= {"state": "parked", "reason": f"{seldom}, so no fix could be proven"}
            self.store.update("bugs", bug["id"], **found)

    def park(self, bug, reason: str) -> None:
        self.store.update("bugs", bug["id"], state="parked", reason=reason)
