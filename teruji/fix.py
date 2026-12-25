"""Fixes one bug: agents propose, code proves, a reviewer may block, and the smallest proven change is merged."""

import json
import re
import shutil
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

from teruji.agents import ModelError, outlived
from teruji.check import falsifiable, unnoticed
from teruji.kit import Result
from teruji.loop import LOOKS_WRONG, BadBuild, Loop
from teruji.repo import TooLarge

MAX_LINES = 400
MAX_TRIES = 15
OLD_RUNS = 5
UNFINISHED = "calls to the model that did not finish"
# Python calls these printable, but they show nothing
BLANK = re.compile(r"[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")

FIXER = """You fix one bug in a backend application.

The code is in /work. You can change only these folders: {folders}. Everything else is read-only.
{evidence}

How to work:
- Find the cause in the code. Fix the cause, not the one request in the evidence.
- The rule must hold for every input, user and endpoint it covers. Your change is also tested with cases you do not \
see. Look for other places in the code that break the same rule.
- Make the smallest change that does this, in the style of the code around it. Do not refactor, and do not change \
behaviour that the rule does not cover.
- A model change needs a migration.
- Call try_change to {tries}.

Never special-case the values in the evidence. If the code cannot be fixed within the folders you may change, answer \
`cannot_fix`. If the rule contradicts the app's documentation or itself, answer `rule_looks_wrong`. Both are good \
answers when they are true.

Before you change code, look for the project's own tests of this behaviour. If one of them expects what the app does \
now, answer `rule_looks_wrong` and name that test's file and line."""

SHOWN = {
    "evidence": """The evidence of the failure is in /evidence: failures.json says what was wrong, traffic.json has \
every request and response in order, app.log is the app's output, tables.json is the database afterwards.""",
    "tries": "run the failing scenario on your change",
    "tool": "Run the failing scenario on your current change, in a clean copy of the app. Takes no input.",
}

# For a bug that a hidden scenario found. What the fixer never sees, it cannot special-case.
UNSEEN = {
    "evidence": """You do not get the scenario that fails or its evidence, only the rule. Go through every place in \
the code that the rule covers until you find the one that breaks it.""",
    "tries": "check that the app starts with your change and that the known scenarios of the rule still pass. They do "
    "not include the one that fails",
    "tool": "Run the known scenarios of the rule on your current change, in a clean copy of the app. The one that "
    "fails is not among them. Takes no input.",
}

FIX_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["outcome", "explanation", "commit_message"],
    "properties": {
        "outcome": {"enum": ["fixed", "cannot_fix", "rule_looks_wrong"]},
        "explanation": {
            "type": "string",
            "description": "The cause and what you did, in at most three sentences, for a reader who does not know "
            "Teruji. Write test, not scenario",
        },
        "commit_message": {
            "type": "string",
            "description": "One line under 72 characters, imperative, naming the effect. Empty if not fixed",
        },
    },
}

REVIEWER = """You review one change to a backend application. Tests have already proven that the failing case now \
passes and that known behaviour still works. Your job is what tests miss.

The changed code is in /work, read-only. In /evidence, change.diff is the change, differences.txt lists every \
response that changed across all tests, and the other files describe the original failure.

Answer `block` only for a concrete problem you can point to in the code:
- The change special-cases the failing input, so the rule is still broken for other inputs. Name one.
- It breaks or weakens other behaviour, such as a permission, a validation or stored data. Name the case.
- It hides the failure instead of fixing it.
- One of the project's own tests expects the behaviour that the change removes. Name its file and line.
Do not block for style, naming, missing tests, or problems that were there before. Otherwise answer \
`no_objection`."""

REVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "reason"],
    "properties": {
        "verdict": {"enum": ["block", "no_objection"]},
        "reason": {"type": "string", "description": "At most three sentences"},
    },
}


def one_line(text: str, limit: int = 72) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(".")[:limit]


def subject(text: str, rule: str) -> str:
    """The line of a commit. In the model's own, GitHub could call an @name, close a #12 or read a [skip ci]."""
    line = one_line(text)
    acts = not line.isprintable() or re.search(r"[@#\[]|://|\bGH-\d", line, re.IGNORECASE)
    return f"Fix {rule}" if acts or not line else line


def marked(change: bytes) -> str:
    """A change with a mark for each character that a reader can't see.

    Some of them end a line, so that the rest of a changed line would look like code that was there before.
    """
    return "".join(
        c if c in "\n\t" or (c.isprintable() and not BLANK.match(c)) else f"<U+{ord(c):04X}>"
        for c in change.decode(errors="replace")
    )


def line_count(change: str) -> int:
    """How many lines of code a change adds and removes. Some languages end a line where git does not."""
    files = (file.partition("\n@@")[2] for file in change.split("\ndiff "))  # above the first @@ are only names
    lines = (line for code in files for line in code.split("\n") if line.startswith(("+", "-")))
    return sum(len(line.splitlines()) for line in lines)


def asked(loop: Loop, bug, role: str, call: Callable):
    """An agent's answer. A call that breaks is made again, and what it cost is counted."""

    def once():
        try:
            return call()
        except ModelError as exc:
            charge(loop, bug, role, exc.answer)
            raise

    return loop.trusted(once)


def allowance(loop: Loop, spent: float = 0) -> float:
    """The most that a conversation may cost in all: its own limit, or less if the run has less left."""
    return min(loop.settings.fixer_usd, spent + loop.money_left())


def cut_short(loop: Loop, answer) -> bool:
    """The run's money ended this call, not its own limit. Its step stays open, for a run that is resumed with more."""
    return answer.capped and answer.total_usd < loop.settings.fixer_usd


def charge(loop: Loop, bug, role: str, answer) -> None:
    loop.store.add(
        "costs", run_id=loop.run_id, bug_id=bug["id"], role=role, model=answer.model, usd=answer.usd,
        turns=answer.turns, detail=answer.problem,
    )  # fmt: skip


def unfinished(store, run_id: str, agents) -> None:
    """Writes down, without a bug, what the key container counted and no saved cost holds. For the end of a run.

    A stop, or an error while an answer is saved, leaves calls to the model that nobody was charged for.
    """
    sql = "select model, sum(usd) as usd from costs where run_id = ? and at >= ? group by model"
    saved = {cost["model"]: cost["usd"] for cost in store.rows(sql, run_id, agents.started)}
    counted = agents.counted()
    missing = round(sum(counted.values()) - sum(saved.values()), 6)
    if missing > 0:
        # An agent is also charged for the call of one that was removed before it, so only the sum is exact
        models = ", ".join(sorted(m for m, usd in counted.items() if usd > saved.get(m, 0)))
        store.add("costs", run_id=run_id, role="unfinished", model=models, usd=missing, turns=0, detail=UNFINISHED)


def recover(store, run_id: str, models: dict[str, str] | None = None) -> None:
    """`unfinished` for a run whose Teruji was killed. Before the next Kit, which removes what is left in Docker."""
    if agents := outlived(run_id, models):
        unfinished(store, run_id, agents)


def unseen(loop: Loop, bug) -> bool:
    return bug["scenario"] in loop.hidden


class Fixer:
    """Called by the loop with a labelled bug. Each call does one step and saves it."""

    def __init__(self, agents, rules: dict, writable: list[str]) -> None:
        self.agents, self.rules, self.writable = agents, rules, writable
        self.noticing: set[str] = set()  # tests that failed on a false answer in this run

    def __call__(self, loop: Loop, bug) -> None:
        attempts = loop.store.rows("select * from attempts where bug_id = ? order by id", bug["id"])
        in_state = {s: [a for a in attempts if a["state"] == s] for s in ("new", "proposed", "approved", "proven")}
        if not attempts and unseen(loop, bug) and (other := self.parked_with(loop, bug)):
            loop.park(bug, f"not tried: {other['scenario']} breaks the same promise and is not fixed")
        elif not attempts:
            with loop.store.together():
                for n in range(loop.settings.fixers):
                    loop.store.add("attempts", bug_id=bug["id"], fixer=n + 1, round=1)
        elif in_state["new"]:
            self.propose(loop, bug, in_state["new"], attempts)
        elif in_state["proposed"]:
            self.prove(loop, bug, in_state["proposed"][0])
        elif in_state["approved"]:
            self.merge(loop, bug, in_state["approved"][0])
        elif in_state["proven"] and bug["failure_rate"] > 0:
            self.review(loop, bug, min(in_state["proven"], key=lambda a: (a["lines"], a["id"])))
        elif in_state["proven"] or any(a["state"] == "unproven" for a in attempts):
            loop.park(bug, "unproven: it fails too rarely to show that the patch fixes it")
        else:
            wrong = next((a["reason"] for a in attempts if a["state"] == "rule looks wrong"), None)
            loop.park(bug, f"{LOOKS_WRONG}: {wrong}" if wrong else "no fix survived")

    def parked_with(self, loop: Loop, bug):
        """A parked bug of the same rule. Its fixer knew at least as much as one that is told only the rule.

        One that did not fail again had no fixer.
        """
        return loop.store.row(
            "select * from bugs where run_id = ? and rule = ? and state = 'parked' and failure_rate > 0 order by id",
            loop.run_id, bug["rule"],
        )  # fmt: skip

    # Propose

    def folder(self, loop: Loop, attempt, round_: int | None = None) -> Path:
        return loop.work / "attempts" / f"{attempt['bug_id']}-{attempt['fixer']}" / f"round{round_ or attempt['round']}"

    def propose(self, loop: Loop, bug, waiting: list, attempts: list) -> None:
        """The fixers work side by side. Only this thread uses the store: its one connection is not for two at once."""
        failure = loop.store.row("select * from results where id = ?", bug["result_id"])
        share = loop.money_left() / len(waiting)
        said = []  # (attempt, answer, whether the fixer ended with it) for every call, also one that broke

        def ask(attempt) -> None:
            def once() -> None:
                left = share - sum(answer.usd for a, answer, _ in said if a is attempt)
                try:
                    said.append((attempt, self.ask_fixer(loop, bug, attempt, attempts, failure, left), True))
                except ModelError as exc:
                    said.append((attempt, exc.answer, False))
                    raise

            loop.trusted(once)

        try:
            with ThreadPoolExecutor(len(waiting)) as pool:
                fixers = [pool.submit(ask, attempt) for attempt in waiting]
                wait(fixers)  # a person's stop ends this line, and the pool then waits until every fixer is over
        finally:
            for attempt, answer, last in said:
                with loop.store.together():
                    charge(loop, bug, "fixer", answer)
                    if last and not cut_short(loop, answer):
                        loop.store.update("attempts", attempt["id"], **self.outcome(loop, bug, attempt, answer))
        for fixer in fixers:
            fixer.result()

    def ask_fixer(self, loop: Loop, bug, attempt, attempts: list, failure, left: float):
        """Starts from a clean copy every time, so an interrupted round leaves nothing behind.

        `left` is what this call may cost, if the fixer's own limit allows that much.
        """
        folder, evidence = self.folder(loop, attempt), self.folder(loop, attempt) / "evidence"
        shutil.rmtree(folder, ignore_errors=True)
        earlier = [a for a in attempts if a["fixer"] == attempt["fixer"] and a["round"] < attempt["round"]]
        loop.repo.export(earlier[-1]["head"] if earlier else bug["head"], folder / "src")
        if unseen(loop, bug):
            evidence.mkdir()
        else:
            loop.kit.copy_evidence(failure["evidence"], evidence)
        spent = 0.0
        if earlier:
            # The agent could write there, so a link is copied as a link and never as the file behind it
            shutil.copytree(self.folder(loop, attempt, earlier[-1]["round"]) / "home", folder / "home", symlinks=True)
            if earlier[-1]["evidence"]:
                loop.kit.copy_evidence(earlier[-1]["evidence"], evidence / "rejected")
            spent = json.loads(earlier[-1]["session"])["usd"]
            prompt = (
                f"Your change was rejected.\n\n{earlier[-1]['reason']}\n\n"
                + ("The evidence is in /evidence/rejected.\n\n" if earlier[-1]["evidence"] else "")
                + "Correct your change and answer again."
            )
        else:
            prompt = self.first_prompt(loop, bug, failure)
        tries = 0

        def on_try() -> str:
            nonlocal tries
            tries += 1
            if tries > MAX_TRIES:
                return "You have used all your tries. Finish with what you know."
            return self.try_change(loop, bug, folder / "src", f"try-{attempt['id']}-{tries}")

        told = UNSEEN if unseen(loop, bug) else SHOWN
        folders = ", ".join(f"/work/{p}" for p in self.writable)
        return self.agents.ask(
            "fixer", prompt, FIXER.format(folders=folders, **told), FIX_SCHEMA,
            work=folder / "src", evidence=evidence, notes=folder, writable=self.writable, on_try=on_try,
            try_text=told["tool"],
            max_turns=loop.settings.turns, max_usd=min(loop.settings.fixer_usd, spent + left), spent=spent,
            session=json.loads(earlier[-1]["session"])["id"] if earlier else None,
        )  # fmt: skip

    def known(self, loop: Loop, bug) -> list:
        return [s for s in loop.scenarios.values() if s.rule == bug["rule"]]

    def first_prompt(self, loop: Loop, bug, failure) -> str:
        rule = self.rules[bug["rule"]]
        often = (
            "It fails every time."
            if bug["label"] == "always"
            else f"It fails in about {bug['failure_rate']:.0%} of runs, so look for a timing or ordering problem."
        )
        if unseen(loop, bug):
            return (
                f"The rule, from {rule['source']}:\n\n> {rule['quote']}\n\n"
                f"A scenario that you do not see breaks it. {often}\n\n"
                "These scenarios of the rule pass, so look for what they do not cover:\n\n"
                + "\n".join(f"- {s.desc}" for s in self.known(loop, bug))
            )
        return (
            f"The rule, from {rule['source']}:\n\n> {rule['quote']}\n\n"
            f"The scenario that breaks it: {loop.scenarios[bug['scenario']].desc}. {often}\n\n"
            f"What went wrong:\n\n{loop.kit.describe(failure['evidence'])}"
        )

    def try_change(self, loop: Loop, bug, src: Path, version: str) -> str:
        runs = 1 if bug["label"] == "always" else OLD_RUNS
        names = [s.id for s in self.known(loop, bug)] if unseen(loop, bug) else [bug["scenario"]] * runs
        try:
            build = loop.kit.build(src, version)
        except BadBuild as exc:
            return f"The app does not start with your change. {exc}"
        try:
            results = [loop.kit.run(loop.scenarios[name], build) for name in names]
        except BadBuild as exc:
            return f"The app does not start with your change. {exc}"
        finally:
            loop.kit.drop(build)
        failed = [r for r in results if not r.passed]
        if unseen(loop, bug):
            if failed:
                broke = loop.scenarios[names[results.index(failed[0])]].desc
                said = f"Your change breaks a known scenario of the rule: {broke}."
                return f"{said}\n\n{loop.kit.describe(failed[0].evidence)}"
            count = f"{len(names)} of {len(names)}"
            return f"The known scenarios of the rule still pass ({count}). The one that fails is not among them."
        if not failed:
            return f"The scenario passes ({runs} of {runs} runs)."
        return f"The scenario fails in {len(failed)} of {runs} runs.\n\n{loop.kit.describe(failed[0].evidence)}"

    def outcome(self, loop: Loop, bug, attempt, answer) -> dict:
        session = json.dumps({"id": answer.session, "usd": answer.total_usd})
        if answer.data is None:
            return {"state": "failed", "reason": answer.problem, "session": session}
        said = answer.data["explanation"]
        if answer.data["outcome"] != "fixed":
            state = "gave up" if answer.data["outcome"] == "cannot_fix" else "rule looks wrong"
            return {"state": state, "reason": said, "session": session}
        folder = self.folder(loop, attempt)
        message = subject(answer.data["commit_message"], bug["rule"])
        head = loop.repo.commit(bug["head"], folder / "src", message)
        try:
            diff = loop.repo.diff(bug["head"], head)
        except TooLarge as exc:  # any other error is not the fixer's: it ends the run, and the bug stays open
            return {"state": "failed", "reason": str(exc), "session": session}
        (folder / "change.diff").write_text(diff)
        lines = line_count(diff)
        if not lines or lines > MAX_LINES:
            reason = f"the patch changes {lines} lines" if lines else "the agent changed nothing"
            return {"state": "failed", "reason": reason, "session": session}
        return {"state": "proposed", "head": head, "summary": said, "lines": lines, "session": session}

    # Prove

    def prove(self, loop: Loop, bug, attempt) -> None:
        """The next unfinished check. Checks 1 to 4 give feedback, checks 5 and 6 do not.

        A fixer that does not see the failing scenario learns from check 3 only that it still fails.
        """
        links = {"bug_id": bug["id"], "attempt_id": attempt["id"]}
        name, new = bug["scenario"], attempt["head"]

        def results(purpose: str) -> list:
            return loop.store.rows(
                "select * from results where attempt_id = ? and purpose = ? order by id", attempt["id"], purpose
            )

        # 1. Only allowed paths changed
        if bad := self.not_allowed(loop.repo.changes(bug["head"], new)):
            return self.reject(loop, attempt, f"You may not change {', '.join(bad)}.")

        # 2. The scenario still fails on the old code
        old = results("old")
        if all(r["passed"] for r in old):
            needed = 1 if bug["label"] == "always" else bug["passes"]
            if missing := needed - len(old):
                loop.measure(bug["head"], [name] * missing, "old", stop_on_failure=True, **links)
                return None
            return loop.store.update(
                "attempts", attempt["id"], state="unproven", reason="the test no longer fails on the old code"
            )

        # 3. It passes on the new code, often enough for its label
        try:
            build = loop.build(new, known=False)
            done = results("new")
            if failed := next((r for r in done if not r["passed"]), None):
                if unseen(loop, bug):
                    still = "The rule is still broken. Look for another place in the code that breaks it."
                    return self.reject(loop, attempt, still)
                often = f"The scenario still fails (run {len(done)} of {bug['passes']}).\n\n"
                return self.reject(loop, attempt, often + loop.kit.describe(failed["evidence"]), failed["evidence"])
            if missing := bug["passes"] - len(done):
                loop.measure(new, [name] * missing, "new", stop_on_failure=True, build=build, **links)
                return None

            # 4. Every other scenario passes, unless it was broken before
            others = results("others")
            if missing := loop.scenarios.keys() - {name} - {r["scenario"] for r in others}:
                loop.measure(new, sorted(missing), "others", build=build, **links)
                return None
            for r in others:
                if r["passed"]:
                    continue
                before = [o for o in results("others-old") if o["scenario"] == r["scenario"]]
                if all(o["passed"] for o in before):
                    if missing := OLD_RUNS - len(before):
                        loop.measure(
                            bug["head"], [r["scenario"]] * missing, "others-old", stop_on_failure=True, **links
                        )
                        return None
                    broke = f"Your change breaks other behaviour: {loop.scenarios[r['scenario']].desc}.\n\n"
                    return self.reject(loop, attempt, broke + loop.kit.describe(r["evidence"]), r["evidence"])

            # 5. Every hidden variant of the rule passes
            hidden = results("hidden")
            if failed := next((r for r in hidden if not r["passed"]), None):
                reason = f"hidden test {failed['scenario']} fails"
                return loop.store.update("attempts", attempt["id"], state="rejected", reason=reason)
            names = {s.id for s in loop.hidden.values() if s.rule == bug["rule"]} - {name}
            if missing := names - {r["scenario"] for r in hidden}:
                loop.measure(new, sorted(missing), "hidden", stop_on_failure=True, build=build, **links)
                return None

            # 6. The tests that passed notice a false answer. The check asks that only of a test that passes
            # there, and the test of a bug does not
            if blind := self.blind(loop, build, [*done[:1], *hidden]):
                return loop.park(bug, blind)
        except BadBuild as exc:
            return self.reject(loop, attempt, f"The app does not start with your change. {exc}")

        changed = self.differences(loop, bug, [*others, *done[:1]])
        (self.folder(loop, attempt) / "differences.txt").write_text(changed)
        return loop.store.update("attempts", attempt["id"], state="proven")

    def blind(self, loop: Loop, build, passed: list) -> str | None:
        """A test that still passes when the app's answer is false, so it proves no fix. Asked once in a run."""
        jobs = [
            (r["scenario"], how)
            for r in passed
            if r["scenario"] not in self.noticing
            for how in falsifiable(Result(evidence=r["evidence"]))
        ]
        everything = loop.everything

        def passes(job: tuple[str, tuple[str, str]]) -> bool:
            name, how = job
            return loop.trusted(lambda: loop.kit.run(everything[name], build, tamper=how), False).passed

        with ThreadPoolExecutor(loop.settings.workers) as pool:
            for (name, how), still in zip(jobs, pool.map(passes, jobs), strict=True):
                if still:
                    return f"the test {name} proves nothing: it {unnoticed(how)}"
        self.noticing.update(r["scenario"] for r in passed)
        return None

    def not_allowed(self, changes: list[tuple[str, str]]) -> list[str]:
        """Changed paths outside the allowed folders, and links, which can point anywhere."""
        plain = {"000000", "100644", "100755"}
        inside = tuple(f"{p.rstrip('/')}/" for p in self.writable)
        return [p for mode, p in changes if mode not in plain or not (p.startswith(inside) or p in self.writable)]

    def reject(self, loop: Loop, attempt, reason: str, evidence: str | None = None) -> None:
        with loop.store.together():
            loop.store.update("attempts", attempt["id"], state="rejected", reason=reason, evidence=evidence)
            if attempt["round"] <= loop.settings.resubmissions:
                loop.store.add("attempts", bug_id=attempt["bug_id"], fixer=attempt["fixer"], round=attempt["round"] + 1)

    def differences(self, loop: Loop, bug, results: list) -> str:
        """How answers changed in every scenario that ran on both versions."""
        found = []
        for r in results:
            old = loop.store.row(
                "select evidence from results where run_id = ? and head = ? and scenario = ? "
                "and attempt_id is null order by id desc",
                loop.run_id, bug["head"], r["scenario"],
            )  # fmt: skip
            if old and (changed := loop.kit.differences(old["evidence"], r["evidence"])):
                found.append(f"## {loop.everything[r['scenario']].desc}\n\n" + "\n\n".join(changed))
        return "\n\n".join(found) or "No response changed."

    # Review and merge

    def review(self, loop: Loop, bug, attempt) -> None:
        folder = self.folder(loop, attempt)
        rule = self.rules[bug["rule"]]
        change = marked((folder / "change.diff").read_bytes().replace(b"\r\n", b"\n"))
        # The fixer's text can't look like the rest of the prompt: one line, and a fence longer than any in the change
        said = " ".join(attempt["summary"].split())
        fence = "`" + max(["``", *re.findall("`+", change)], key=len)
        prompt = (
            f"The rule, from {rule['source']}:\n\n> {rule['quote']}\n\n"
            f"The scenario that failed: {loop.everything[bug['scenario']].desc}.\n\n"
            f"The author's explanation: {said}\n\n"
            "The change, with a mark like <U+000D> in place of each invisible character:\n\n"
            f"{fence}diff\n{change}{fence}"
        )

        def ask(notes: Path):
            shutil.rmtree(notes, ignore_errors=True)
            failure = loop.store.row("select evidence from results where id = ?", bug["result_id"])
            loop.kit.copy_evidence(failure["evidence"], notes / "evidence")
            shutil.copy(folder / "differences.txt", notes / "evidence")
            (notes / "evidence/change.diff").write_text(change)
            return self.agents.ask(
                "reviewer", prompt, REVIEWER, REVIEW_SCHEMA, work=loop.source(attempt["head"]),
                evidence=notes / "evidence", notes=notes, max_turns=loop.settings.turns,
                max_usd=allowance(loop),
            )  # fmt: skip

        for n in (1, 2):
            answer = asked(loop, bug, "reviewer", lambda n=n: ask(folder / f"review{n}"))
            charge(loop, bug, "reviewer", answer)
            if cut_short(loop, answer):
                return
            if answer.data:
                break
        verdict = answer.data or {"verdict": "block", "reason": f"the reviewer gave no answer: {answer.problem}"}
        state = "approved" if verdict["verdict"] == "no_objection" else "blocked"
        loop.store.update("attempts", attempt["id"], state=state, reason=verdict["reason"])

    def merge(self, loop: Loop, bug, attempt) -> None:
        loop.repo.set_branch("stabilized", attempt["head"])
        with loop.store.together():
            loop.store.update("attempts", attempt["id"], state="merged")
            loop.store.update("bugs", bug["id"], state="merged")
            loop.store.update("runs", loop.run_id, head=attempt["head"])
