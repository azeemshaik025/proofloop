import json
import os
import re
import secrets
import shutil
import sqlite3
import time
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path

# The database of each folder of runs, under the number that the folder holds. The folder itself can come from somewhere
# else, for example with a profile. This place cannot, and nobody empties it like a cache
DATABASES = Path.home() / ".local/share/teruji/runs"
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


def number(folder: Path) -> str:
    """The number in a folder of runs, or nothing if there is none in the form that Teruji gives it."""
    path = folder / "number"
    if path.is_symlink() or not path.is_file():
        return ""
    if not path.stat().st_size:
        time.sleep(0.1)  # a run that starts at this moment made the file, and writes the number into it
    with path.open("rb") as file:
        found = file.read(33)  # one more than a number has
    return found.decode() if re.fullmatch(rb"[0-9a-f]{32}", found) else ""


def database(folder: Path) -> Path | None:
    """The database of a folder of runs, or None for a folder that is new or empty. Makes and opens nothing.

    Raises StoreError for a folder with files that Teruji did not save there itself.
    """
    mine = number(folder)
    path = DATABASES / mine / "teruji.db"
    if mine and path.is_file():
        place = Path(os.fsdecode((path.parent / "folder").read_bytes()))
        # A folder that was renamed or moved keeps its runs. A copy of it does not get them too
        if number(place) != mine or place.samefile(folder):
            return path
    if folder.is_dir() and any(p.name != ".DS_Store" for p in folder.iterdir()):
        why = (
            f"an older Teruji saved the runs in {folder.resolve()}, and this one cannot go on with them. Their reports "
            "stay readable: `report.md` in the folder of each run"
            if (folder / "teruji.db").is_file()
            else f"Teruji does not know the files in {folder.resolve()}. It uses only what it saved there itself, on "
            "this computer"
        )
        raise StoreError(
            f"{why}. Move the folder away, and the next run makes a new one. Or keep your runs in another folder: put "
            "`--state` and that folder right after `teruji`"
        )
    return None


def made(folder: Path) -> Path:
    """The database of a folder of runs, which gets one if it is new or empty."""
    known = database(folder)
    kept = known.parent if known else DATABASES / secrets.token_hex(16)
    try:
        DATABASES.mkdir(mode=0o700, parents=True, exist_ok=True)
        kept.mkdir(mode=0o700, exist_ok=True)
        for name in ("teruji.db", "folder"):  # SQLite gives the files that it adds the rights of the first one
            (kept / name).touch(mode=0o600)
        if (kept / "folder").read_bytes() != bytes(folder):
            (kept / "folder").write_bytes(bytes(folder))
    except OSError as exc:
        raise StoreError(
            f"Teruji keeps the results of your runs in {DATABASES.parent} and cannot write there: {exc.strerror}. "
            "If your agent works in a sandbox, let it use that folder"
        ) from exc
    if not known:
        opened(kept / "teruji.db").close()  # before others see the number, because two that make it lock each other out
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            with (folder / "number").open("x") as file:
                file.write(kept.name)
        except FileExistsError:  # another run started at the same moment and was faster
            shutil.rmtree(kept)
            return made(folder)
        (folder / ".gitignore").write_text("*\n")  # a profile can be shared, and its runs are of one computer
    return kept / "teruji.db"


def opened(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("pragma journal_mode = wal")
    db.executescript(SCHEMA)
    return db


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

    def __init__(self, folder: Path | str) -> None:
        self.folder = Path(folder).resolve()
        self.db = opened(made(self.folder))
        if self.row("pragma user_version")[0] != len(UPGRADES):
            self.upgrade()

    def upgrade(self) -> None:
        with self.together():  # so that two processes do not add the same column
            has = self.row("pragma user_version")[0]
            if has > len(UPGRADES):
                raise StoreError(
                    f"the runs in {self.folder} were saved by a newer Teruji than this one. Update Teruji. "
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
