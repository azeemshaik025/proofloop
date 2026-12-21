import json
import random
import threading
from dataclasses import dataclass, field

from atf.loop import Loop, Settings
from atf.store import Store


@dataclass(frozen=True)
class FakeScenario:
    id: str
    rule: str = "rule"


@dataclass
class FakeResult:
    failures: list
    seconds: float = 0.1
    evidence: str = ""

    @property
    def passed(self):
        return not self.failures


@dataclass
class FakeKit:
    """Fails a scenario at the rate its app gives it, in `app/main.py` as {"scenario": rate}."""

    seed: int = 1
    broken: bool = False
    calls: list = field(default_factory=list)

    def __post_init__(self):
        self.random, self.lock = random.Random(self.seed), threading.Lock()

    def build(self, src, version):
        if self.broken:
            raise RuntimeError("database is gone")
        text = (src / "app/main.py").read_text().removeprefix("BUGS = ")
        return {} if text.strip() == "[]" else json.loads(text)

    def run(self, scenario, build):
        with self.lock:
            if self.broken:
                raise RuntimeError("database is gone")
            self.calls.append(scenario.id)
            failed = self.random.random() < build.get(scenario.id, 0)
        return FakeResult([{"validator": "scenario", "message": "wrong"}] if failed else [])


def app(repo, tmp_path, bugs, name="bugs"):
    tree = repo.export(repo.sha("main"), tmp_path / name)
    (tree / "app/main.py").write_text("BUGS = " + json.dumps(bugs))
    return repo.commit(repo.sha("main"), tree, "Add bugs")


def make_loop(repo, tmp_path, head, kit=None, names="abc", fix=None, run_id="r1", store=None, **settings):
    store = store or Store(tmp_path / "atf.db")
    if not store.row("select id from runs where id = ?", run_id):
        store.start_run(run_id, "pack", str(repo.path), head, {**vars(Settings()), **settings})
    return Loop(store, run_id, kit or FakeKit(), repo, [FakeScenario(n) for n in names], tmp_path / "work", fix)
