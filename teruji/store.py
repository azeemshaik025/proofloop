import json
import os
import sqlite3
import time
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path

SCHEMA = """
create table if not exists runs (
    id text primary key, pack text not null, repo text not null, base text not null, head text not null,
    settings text not null, started real not null, finished real, outcome text
);
create table if not exists results (
    id integer primary key, run_id text not null references runs, at real not null, head text not null,
    scenario text not null, purpose text not null, bug_id integer, attempt_id integer,
    passed integer not null, failures text not null, seconds real not null, evidence text not null
);
create table if not exists bugs (
    id integer primary key, run_id text not null references runs, at real not null, head text not null,
    scenario text not null, rule text not null, result_id integer not null references results,
    label text, failure_rate real, passes integer, state text not null default 'open', reason text
);
create table if not exists attempts (
    id integer primary key, bug_id integer not null references bugs, at real not null, fixer integer not null,
    round integer not null, state text not null default 'new', head text, summary text, reason text,
    lines integer, evidence text, session text
);
create table if not exists costs (
    id integer primary key, run_id text not null references runs, at real not null, bug_id integer,
    role text not null, model text not null, usd real not null, turns integer, detail text
);
create table if not exists suggestions (
    id integer primary key, run_id text not null references runs, at real not null, bug_id integer not null,
    cases text not null
);
create index if not exists results_by_run on results (run_id, head, scenario);
"""
# What each later Teruji added to the tables above. A file keeps in `user_version` how many of these it has.
UPGRADES = [
    "alter table runs add column pid integer",  # of the process that works on the run now
    "alter table runs add column fix integer not null default 1",
    "alter table runs add column version text",  # of the Teruji that started the run
]


class StoreError(Exception):
    pass


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


class Store:
    """Every change is committed before the caller moves on, so a restart sees all finished work."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path).resolve()
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode = wal")
        self.db.executescript(SCHEMA)
        if self.row("pragma user_version")[0] != len(UPGRADES):
            self.upgrade()

    def upgrade(self) -> None:
        with self.together():  # so that two processes do not add the same column
            has = self.row("pragma user_version")[0]
            if has > len(UPGRADES):
                raise StoreError(
                    f"the runs in {self.path.parent} were saved by a newer Teruji than this one. Update Teruji. "
                    "Or keep this version's runs in another folder: put `--state` and that folder right after `teruji`"
                )
            for step in UPGRADES[has:]:
                self.db.execute(step)
            self.db.execute(f"pragma user_version = {len(UPGRADES)}")

    def rows(self, sql: str, *args) -> list[sqlite3.Row]:
        return self.db.execute(sql, args).fetchall()

    def row(self, sql: str, *args) -> sqlite3.Row | None:
        return self.db.execute(sql, args).fetchone()

    def add(self, table: str, **values) -> int:
        values = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in values.items()}
        values.setdefault("at", time.time())
        names = ", ".join(values)
        marks = ", ".join("?" * len(values))
        return self.db.execute(f"insert into {table} ({names}) values ({marks})", tuple(values.values())).lastrowid

    def update(self, table: str, row_id: int | str, **values) -> None:
        sets = ", ".join(f"{k} = ?" for k in values)
        self.db.execute(f"update {table} set {sets} where id = ?", (*values.values(), row_id))

    @contextmanager
    def together(self):
        """Several changes that are saved as one."""
        self.db.execute("begin immediate")
        try:
            yield
        except BaseException:
            self.db.execute("rollback")
            raise
        self.db.execute("commit")

    def start_run(self, run_id: str, pack: str, repo: str, head: str, settings: dict, fix: bool = True) -> None:
        self.db.execute(
            "insert into runs (id, pack, repo, base, head, settings, started, fix, version) "
            "values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, pack, repo, head, head, json.dumps(settings), time.time(), fix, version("teruji")),
        )

    def spent(self, run_id: str) -> float:
        return self.row("select coalesce(sum(usd), 0) as usd from costs where run_id = ?", run_id)["usd"]

    def reopen(self, run_id: str, settings: dict | None = None) -> None:
        """Continues a run that is not settled, with some settings changed. The time in between does not count."""
        run = self.row("select * from runs where id = ?", run_id)
        if run["outcome"] == "settled":
            return
        latest = self.row("select max(at) as at from results where run_id = ?", run_id)["at"]
        used = (run["finished"] or latest or run["started"]) - run["started"]
        changed = json.dumps({**json.loads(run["settings"]), **(settings or {})})
        self.update(
            "runs", run_id, started=time.time() - used, finished=None, outcome=None, settings=changed, pid=os.getpid()
        )

    def working(self, run_id: str) -> bool:
        """Whether a process works on the run now. A killed one could not take its number out."""
        # ponytail: the number alone, so a reused number or a run on another computer reads as working
        pid = self.row("select pid from runs where id = ?", run_id)["pid"]
        return pid is not None and alive(pid)

    def end(self, run_id: str, outcome: str | None = None) -> None:
        """The process leaves the run. `outcome` is for a run that could not end by itself."""
        if outcome:
            self.db.execute(
                "update runs set finished = ?, outcome = ? where id = ? and finished is null",
                (time.time(), outcome, run_id),
            )
        self.update("runs", run_id, pid=None)
