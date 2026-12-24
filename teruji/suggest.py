"""After a fix, an agent suggests scenarios that are missing around it. A person decides which ones join the pack."""

import json
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from teruji.agents import SUMMARY
from teruji.check import falsifiable, unnoticed
from teruji.fix import allowance, asked, charge
from teruji.kit.steps import STEPS
from teruji.loop import Loop
from teruji.pack import Pack, Scenario, file_problems, read_yaml

MAX_CASES = 5
RUNS = 5

SUGGESTER = (
    """You look for missing test scenarios for a backend application. One bug was just found and fixed. Bugs come in \
groups, and a fix can break something next to it, so look around this one.

- /work/repo: the application after the fix, with its docs. Read-only.
- /evidence/change.diff: the fix. /evidence/failures.json and /evidence/traffic.json: what went wrong before it.
- /evidence/rules.yaml: every rule, with its quote from the docs.
- /evidence/existing.txt: every scenario there is, as `rule: description`.
- /evidence/examples: the scenarios of the broken rule. /evidence/app.yaml: its `prelude` has the login steps, which \
are added to a scenario that mentions their name.

Write each new scenario to /work/cases/<rule>--<name>.yml, in the format of the examples. `labels` holds the id of \
one rule from rules.yaml. Names are lower case with hyphens.

Where to look:
- What the changed code also does: other fields, endpoints, users and states that go through it.
- The same mistake in similar code elsewhere.
- Boundaries and combinations of the rules involved.

What to write:
- The quote of the rule decides what is correct, never the code. If the docs do not settle a case, leave it out.
- Only what no existing scenario would notice. Think of a specific mistake in the code that would break the rule and \
that every existing scenario would miss, and write the scenario that catches it.
- A scenario that passes today is useful if a later change could break it. One that fails today is a bug.
"""
    f"- At most {MAX_CASES} scenarios, the most valuable first. None is a good answer when nothing is missing.\n\n"
    + STEPS
    + "\n\nWhen the files are written, answer with a short summary."
)


def requests(path: Path) -> str:
    """What a scenario sends, without what it expects."""
    steps = read_yaml(path)["steps"].values()
    return json.dumps([s.get("req") or s.get("exec") for s in steps if "req" in s or "exec" in s], sort_keys=True)


def standing(case: dict) -> str:
    if not case["now"]:
        return "Passes now."
    before = "passed before the fixes of this run" if not case["before"] else "failed before the fixes too"
    return f"Fails in {case['now']} of {RUNS} runs, and {before}."


class Suggester:
    """Called by the loop with a merged bug, once everything else is done."""

    def __init__(self, agents, pack: Pack) -> None:
        self.agents, self.pack = agents, pack

    def __call__(self, loop: Loop, bug) -> None:
        notes = loop.work / "suggestions" / str(bug["id"])
        shutil.rmtree(notes, ignore_errors=True)
        folder, evidence = notes / "work", notes / "evidence"
        (folder / "cases").mkdir(parents=True)
        loop.repo.export(loop.head, folder / "repo")
        known = [*self.pack.scenarios, *self.pack.hidden, *self.pack.load("discovered", hidden=False)]
        self.explain(loop, bug, known, evidence)
        prompt, session, spent = "Suggest the scenarios that are missing around this fix.", None, 0.0
        for last in (False, True):
            answer = asked(
                loop, bug, "suggester",
                lambda p=prompt, s=session, u=spent: self.agents.ask(
                    "suggester", p, SUGGESTER, SUMMARY, work=folder, evidence=evidence, notes=notes,
                    writable=["cases"], max_turns=loop.settings.turns, max_usd=allowance(loop, u),
                    session=s, spent=u,
                ),
            )  # fmt: skip
            charge(loop, bug, "suggester", answer)
            cases = self.examine(loop, sorted((folder / "cases").glob("*.yml")), known)
            prompt, session, spent = self.feedback(loop, cases), answer.session, answer.total_usd
            if last or not prompt or answer.data is None:
                break
        self.keep(loop, bug, folder / "cases", cases)

    def explain(self, loop: Loop, bug, known: list[Scenario], evidence: Path) -> None:
        failure = loop.store.row("select evidence from results where id = ?", bug["result_id"])
        loop.kit.copy_evidence(failure["evidence"], evidence)
        fix = loop.store.row("select head from attempts where bug_id = ? and state = 'merged'", bug["id"])
        (evidence / "change.diff").write_text(loop.repo.diff(bug["head"], fix["head"]))
        (evidence / "existing.txt").write_text("".join(f"{s.rule}: {s.desc}\n" for s in known))
        (evidence / "examples").mkdir()
        for scenario in known:
            if scenario.rule == bug["rule"]:
                shutil.copy(scenario.path, evidence / "examples")
        shutil.copy(self.pack.dir / "rules.yaml", evidence)
        # Nothing else of app.yaml, because `env` can hold a real key
        logins = {"prelude": self.pack.app.get("prelude") or {}}
        (evidence / "app.yaml").write_text(yaml.safe_dump(logins, sort_keys=False, allow_unicode=True))

    def examine(self, loop: Loop, paths: list[Path], known: list[Scenario]) -> list[dict]:
        # Read here, because the threads below must not share the store's connection
        sent, base, head = {requests(s.path): s.id for s in known}, loop.info["base"], loop.head
        builds = {h: loop.build(h) for h in (head, base)}

        def look(path: Path) -> dict:
            case = {"name": path.stem, "file": path.name}
            if path.is_symlink():  # on this computer it leads to another file than in the container
                return {**case, "problem": "it is a link. Write the file itself"}
            if found := file_problems(path, self.pack.rules):
                return {**case, "problem": "; ".join(found)}
            data = read_yaml(path)
            rule = data["labels"][0]
            case["desc"] = data["desc"]
            if not re.fullmatch(rf"{re.escape(rule)}--[a-z0-9-]+", path.stem):
                return {**case, "problem": f"the file name must be {rule}--<name>.yml"}
            if path.stem in sent.values():
                return {**case, "problem": "the name is taken"}
            if same := sent.get(requests(path)):
                return {**case, "problem": f"sends the same requests as {same}"}
            scenario = Scenario(path.stem, rule, path, hidden=False)

            def run(version: str, **how):
                return loop.trusted(lambda: loop.kit.run(scenario, builds[version], **how))

            first = run(head)
            for f in first.failures:
                if not f.get("step", "proof").startswith("proof"):
                    return {**case, "problem": f"step {f['step']} fails, so nothing is proven: {f['message'][:500]}"}
            if first.passed:
                for how in falsifiable(first):
                    if run(head, tamper=how).passed:
                        return {**case, "problem": unnoticed(how)}
                return {**case, "now": 0, "before": 0}
            case["shown"] = loop.kit.describe(first.evidence)
            case["now"] = 1 + sum(not run(head).passed for _ in range(RUNS - 1))
            case["before"] = sum(not run(base).passed for _ in range(RUNS))
            return case

        with ThreadPoolExecutor(loop.settings.workers) as pool:
            return list(pool.map(look, paths))

    def feedback(self, loop: Loop, cases: list[dict]) -> str:
        parts = []
        if wrong := [f"- {c['name']}: {c['problem']}" for c in cases if "problem" in c]:
            parts.append("These cannot be used as they are. Correct or delete them.\n" + "\n".join(wrong))
        if failing := [f"- {c['name']}\n{c['shown']}" for c in cases if c.get("now")]:
            parts.append(
                "The app does not do what these expect. Read each quote again. If the scenario expects something the "
                "quote does not say, or its steps are wrong, correct or delete it. If the quote does say it, change "
                "nothing: the app has a bug.\n" + "\n".join(failing)
            )
        return "\n\n".join(parts)

    def keep(self, loop: Loop, bug, drafts: Path, cases: list[dict]) -> None:
        """Usable suggestions go to the pack's `discovered` folder, which no run reads and no lock covers."""
        good = sorted((c for c in cases if "problem" not in c), key=lambda c: -c["now"])[:MAX_CASES]
        folder = self.pack.dir / "discovered"
        for case in good:
            folder.mkdir(exist_ok=True)
            note = f"# Suggested in run {loop.run_id} after fixing {bug['scenario']}. {standing(case)}\n"
            (folder / case["file"]).write_text(note + (drafts / case["file"]).read_text())
        kept = [{k: v for k, v in c.items() if k != "shown"} for c in (*good, *(c for c in cases if "problem" in c))]
        loop.store.add("suggestions", run_id=loop.run_id, bug_id=bug["id"], cases=kept)
