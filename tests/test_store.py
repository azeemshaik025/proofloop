import os
import sqlite3
import subprocess
import sys

import pytest

from teruji.store import SCHEMA, UPGRADES, Store, StoreError


def test_runs_saved_by_an_older_teruji_are_kept_and_get_what_is_new(tmp_path):
    old = sqlite3.connect(tmp_path / "teruji.db")
    old.executescript(SCHEMA)
    old.execute(
        "insert into runs (id, pack, repo, base, head, settings, started) values ('r1', 'p', 'r', 'b', 'h', '{}', 1)"
    )
    old.commit()
    old.close()
    for _ in range(2):  # the second time, there is nothing left to add
        store = Store(tmp_path / "teruji.db")
        run = store.row("select * from runs")
        assert (run["id"], run["pid"], run["fix"], run["version"]) == ("r1", None, 1, None)
        assert store.row("pragma user_version")[0] == len(UPGRADES)


def test_runs_saved_by_a_newer_teruji_are_refused_in_one_sentence(tmp_path):
    Store(tmp_path / "teruji.db").db.execute(f"pragma user_version = {len(UPGRADES) + 1}")
    with pytest.raises(StoreError, match=f"{tmp_path} were saved by a newer Teruji.*--state"):
        Store(tmp_path / "teruji.db")


def test_a_run_knows_whether_a_process_works_on_it(tmp_path):
    store = Store(tmp_path / "teruji.db")
    store.start_run("r1", "pack", "repo", "head", {}, fix=False)
    assert not store.working("r1") and not store.row("select fix from runs")["fix"]
    store.reopen("r1")
    assert store.working("r1") and store.row("select pid from runs")["pid"] == os.getpid()
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    store.update("runs", "r1", pid=gone.pid)
    assert not store.working("r1")


def test_a_run_that_could_not_end_by_itself_gets_its_outcome_once(tmp_path):
    store = Store(tmp_path / "teruji.db")
    store.start_run("r1", "pack", "repo", "head", {})
    store.reopen("r1")
    store.end("r1", "interrupted")
    run = store.row("select * from runs")
    assert (run["outcome"], run["pid"]) == ("interrupted", None) and run["finished"]
    store.update("runs", "r1", outcome="settled", pid=1)
    store.end("r1", "interrupted")
    assert tuple(store.row("select outcome, pid from runs")) == ("settled", None)
    assert store.row("select version from runs")["version"]
