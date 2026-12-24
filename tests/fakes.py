import json
import random
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

from teruji.agents import Answer
from teruji.fix import Fixer
from teruji.loop import BadBuild, Loop, Settings
from teruji.store import Store


@dataclass(frozen=True)
class FakeScenario:
    id: str
    rule: str = "rule"
    desc: str = "It is right"


TRAFFIC = [{"step": "proof", "method": "GET", "path": "/proof", "status": 200, "body": {}, "race": False}]
# What every run leaves behind, where the code that comes back to a saved result reads it
EVIDENCE = tempfile.TemporaryDirectory()
(Path(EVIDENCE.name) / "traffic.json").write_text(json.dumps(TRAFFIC))


@dataclass
class FakeResult:
    failures: list
    seconds: float = 0.1
    evidence: str = EVIDENCE.name

    @property
    def passed(self):
        return not self.failures

    def traffic(self):
        return TRAFFIC


@dataclass
class FakeKit:
    """Fails a scenario at the rate its app gives it, in `app/main.py` as {"scenario": rate}."""

    seed: int = 1
    broken: bool = False
    blind: set = field(default_factory=set)
    failing_step: str = "proof"
    calls: list = field(default_factory=list)

    def __post_init__(self):
        # A sequence for each scenario, so that the order of the threads does not change any result
        self.random, self.lock = {}, threading.Lock()

    def build(self, src, version):
        if self.broken:
            raise RuntimeError("database is gone")
        text = (src / "app/main.py").read_text().removeprefix("BUGS = ")
        if "syntax error" in text:
            raise BadBuild("start failed: syntax error")
        return {} if text.strip() == "[]" else json.loads(text)

    def drop(self, build):
        pass

    def copy_evidence(self, evidence, dest):
        dest.mkdir(parents=True)
        (dest / "failures.json").write_text("it was wrong")

    def describe(self, evidence):
        return "it was wrong"

    def differences(self, old, new):
        return []

    def run(self, scenario, build, tamper=None):
        with self.lock:
            if self.broken:
                raise RuntimeError("database is gone")
            self.calls.append(scenario.id)
            chance = self.random.setdefault(scenario.id, random.Random(f"{self.seed} {scenario.id}"))
            failed = chance.random() < build.get(scenario.id, 0) or (tamper and scenario.id not in self.blind)
        return FakeResult([{"validator": "scenario", "step": self.failing_step, "message": "wrong"}] if failed else [])


def app(repo, tmp_path, bugs, name="bugs"):
    tree = repo.export(repo.sha("main"), tmp_path / name)
    (tree / "app/main.py").write_text("BUGS = " + json.dumps(bugs))
    return repo.commit(repo.sha("main"), tree, "Add bugs")


class FakeAgents:
    """Plays back a script. Each fixer turn is the new BUGS of the app, or a function of the work folder."""

    def __init__(self, turns, verdicts=()):
        self.turns, self.verdicts, self.asked, self.try_texts = list(turns), list(verdicts), [], []
        self.limits = []

    def ask(self, role, prompt, system, schema, *, work, evidence, notes, spent=0, session=None, **options):
        self.asked.append((role, prompt, session))
        self.limits.append((role, options["max_usd"] - spent))
        broke = Answer(
            None, "error_max_budget_usd", options["max_usd"] - spent, options["max_usd"], 1, "s1", "fake", True
        )
        (notes / "home").mkdir(parents=True, exist_ok=True)
        if role == "reviewer":
            verdict = self.verdicts.pop(0) if self.verdicts else "no_objection"
            if verdict == "broke":
                return broke
            data = {"verdict": verdict, "reason": "because"} if verdict else None
            return Answer(data, "" if data else "error_max_turns", 0.5, 0.5, 1, None, "fake")
        self.try_texts.append(options.get("try_text"))
        turn = self.turns.pop(0)
        if turn == "broke":
            return broke
        data = {"outcome": "fixed", "explanation": "Did it.", "commit_message": "Keep it right."}
        if callable(turn):
            said = turn(work)
            data = None if said == "timeout" else said or data
        elif isinstance(turn, Exception):
            raise turn
        elif isinstance(turn, str):
            data = {**data, "outcome": turn} if turn != "timeout" else None
        else:
            (work / "app/main.py").write_text("BUGS = " + json.dumps(turn))
        problem = "" if data else "no answer in 1500 seconds"
        return Answer(data, problem, 1, spent + 1, 3, "s1", "fake")


def make_fixing_loop(repo, tmp_path, bugs, turns, verdicts=(), hidden="xy", **settings):
    agents = FakeAgents(turns, verdicts)
    fix = Fixer(agents, {"rule": {"source": "docs", "quote": "Be right."}}, ["app"])
    return make_loop(repo, tmp_path, app(repo, tmp_path, bugs), fix=fix, hidden=hidden, **settings), agents


def make_loop(
    repo, tmp_path, head, kit=None, names="abc", fix=None, run_id="r1", store=None, hidden="", **settings
):  # fmt: skip
    store = store or Store(tmp_path / "runs")
    if not store.row("select id from runs where id = ?", run_id):
        store.start_run(run_id, "pack", str(repo.path), head, {**vars(Settings()), **settings})
    shown, unseen = [FakeScenario(n) for n in names], [FakeScenario(n, desc=f"Secret {n}") for n in hidden]
    return Loop(store, run_id, kit or FakeKit(), repo, shown, tmp_path / "work", fix, unseen)
