import os
import shutil
import sqlite3
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from teruji import store
from teruji.store import SCHEMA, UPGRADES, Store, StoreError, database, number


def test_runs_saved_by_an_older_teruji_are_kept_and_get_what_is_new(tmp_path):
    path = database(Store(tmp_path / "runs").folder)
    path.unlink()
    old = sqlite3.connect(path)
    old.executescript(SCHEMA)
    old.execute(
        "insert into runs (id, pack, repo, base, head, settings, started) values ('r1', 'p', 'r', 'b', 'h', '{}', 1)"
    )
    old.commit()
    old.close()
    for _ in range(2):  # the second time, there is nothing left to add
        store = Store(tmp_path / "runs")
        run = store.row("select * from runs")
        assert (run["id"], run["pid"], run["fix"], run["version"]) == ("r1", None, 1, None)
        assert store.row("pragma user_version")[0] == len(UPGRADES)


def test_runs_saved_by_a_newer_teruji_are_refused_in_one_sentence(tmp_path):
    Store(tmp_path / "runs").db.execute(f"pragma user_version = {len(UPGRADES) + 1}")
    with pytest.raises(StoreError, match=f"{tmp_path / 'runs'} were saved by a newer Teruji.*--state"):
        Store(tmp_path / "runs")


def test_a_folder_of_runs_holds_a_number_and_the_database_is_elsewhere_for_this_person_only(tmp_path, databases):
    store = Store(tmp_path / "runs")
    store.start_run("r1", "pack", "repo", "head", {})
    path = database(tmp_path / "runs")
    assert path.parent.parent == databases and Store(tmp_path / "runs").row("select id from runs")["id"] == "r1"
    assert {p.name: p.read_text() for p in (tmp_path / "runs").iterdir()} == {
        "number": path.parent.name, ".gitignore": "*\n",
    }  # fmt: skip
    files = list(path.parent.iterdir())
    assert len(files) == 4 and {stat.S_IMODE(p.stat().st_mode) for p in files} == {0o600}
    assert {stat.S_IMODE(p.stat().st_mode) for p in (databases, path.parent, tmp_path / "runs")} == {0o700}


def refused(folder):
    """Whether nothing in the folder is used, and all of it stays as it is."""

    def there():
        return {p: p.is_file() and not p.is_symlink() and p.read_bytes() for p in folder.rglob("*")}

    before = there()
    for call in (database, Store):
        with pytest.raises(StoreError, match=f"does not know the files in {folder}. .*Move the folder away.*--state"):
            call(folder)
    return there() == before


def moved(tmp_path):
    """A folder of runs that Teruji has not seen since it was moved."""
    return Store(tmp_path / "mine").folder.rename(tmp_path / "moved")


@pytest.mark.parametrize(
    "form",
    [
        "", "{0}\n", " {0}", "{0}0", "{1}", "{2}", "../{0}", "./{0}", "{0}/.", "{3}/{0}", "\u0660" * 32, "\udcff",
        "f" * 32,
    ],
)  # fmt: skip
def test_only_a_number_in_the_form_that_teruji_gives_it_is_taken(form, tmp_path, databases):
    mine = moved(tmp_path)
    known = number(mine)
    said = form.format(known, known.upper(), known[1:], databases)
    (folder := tmp_path / "runs").mkdir()
    (folder / "number").write_bytes(said.encode(errors="surrogateescape"))
    assert number(mine) == known and refused(folder)


@pytest.mark.parametrize("kind", ["a link", "a folder"])
def test_a_number_is_a_plain_file(kind, tmp_path):
    mine = moved(tmp_path)
    (folder := tmp_path / "runs").mkdir()
    if kind == "a link":
        (folder / "number").symlink_to(mine / "number")
    else:
        (folder / "number").mkdir()
    assert refused(folder)


def test_a_new_or_empty_folder_gets_its_own_runs(tmp_path):
    (tmp_path / "empty").mkdir()
    (tmp_path / "seen").mkdir()
    (tmp_path / "seen/.DS_Store").write_text("what a Mac puts into a folder that somebody looks at")
    for name in ("new/below", "empty", "seen"):
        assert database(tmp_path / name) is None
        Store(tmp_path / name).start_run(name, "pack", "repo", "head", {})
        assert [r["id"] for r in Store(tmp_path / name).rows("select id from runs")] == [name]


def test_runs_that_start_at_the_same_moment_share_a_new_folder(tmp_path, databases):
    def start(run):
        Store(tmp_path / run[0]).start_run(run, "pack", "repo", "head", {})

    names = "abcdefgh"
    with ThreadPoolExecutor(2) as pool:
        for name in names:
            list(pool.map(start, (f"{name}1", f"{name}2")))
    for name in names:
        assert {r["id"] for r in Store(tmp_path / name).rows("select id from runs")} == {f"{name}1", f"{name}2"}
    assert len(list(databases.iterdir())) == len(names)


def test_a_copy_of_a_folder_is_not_taken_for_the_folder_itself(tmp_path):
    Store(tmp_path / "shop/runs").start_run("r1", "pack", "repo", "head", {})
    shutil.copytree(tmp_path / "shop", tmp_path / "copy")
    assert refused(tmp_path / "copy/runs")
    assert Store(tmp_path / "shop/runs").row("select id from runs")["id"] == "r1"


def test_a_folder_that_was_moved_keeps_its_runs(tmp_path):
    Store(tmp_path / "shop/runs").start_run("r1", "pack", "repo", "head", {})
    for before, after in (("shop", "store"), ("store", "elsewhere/shop")):
        (tmp_path / after).parent.mkdir(exist_ok=True)
        (tmp_path / before).rename(tmp_path / after)
        assert Store(tmp_path / after / "runs").row("select id from runs")["id"] == "r1"
    # From then on, this is its place
    shutil.copytree(tmp_path / after, tmp_path / before)
    assert refused(tmp_path / before / "runs")


def test_a_folder_that_was_deleted_leaves_nothing_to_the_next_one(tmp_path):
    first = database(Store(tmp_path / "runs").folder)
    shutil.rmtree(tmp_path / "runs")
    assert database(tmp_path / "runs") is None
    assert database(Store(tmp_path / "runs").folder) != first and first.is_file()


def test_runs_without_their_database_are_not_taken(tmp_path, databases):
    folder = Store(tmp_path / "runs").folder
    shutil.rmtree(databases)
    assert refused(folder)


def test_a_place_that_cannot_be_written_is_named_with_what_to_do(tmp_path, monkeypatch):
    (tmp_path / "share").write_text("a file, so nothing can be put below it")
    monkeypatch.setattr(store, "DATABASES", tmp_path / "share/teruji/runs")
    with pytest.raises(
        StoreError, match=f"in {store.DATABASES.parent} and cannot write there: .* sandbox, let it use that folder"
    ):
        Store(tmp_path / "runs")
    assert not (tmp_path / "runs").exists()


def test_a_run_knows_whether_a_process_works_on_it(tmp_path):
    store = Store(tmp_path / "runs")
    store.start_run("r1", "pack", "repo", "head", {}, fix=False)
    assert not store.working("r1") and not store.row("select fix from runs")["fix"]
    store.reopen("r1")
    assert store.working("r1") and store.row("select pid from runs")["pid"] == os.getpid()
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    store.update("runs", "r1", pid=gone.pid)
    assert not store.working("r1")


def test_a_run_that_could_not_end_by_itself_gets_its_outcome_once(tmp_path):
    store = Store(tmp_path / "runs")
    store.start_run("r1", "pack", "repo", "head", {})
    store.reopen("r1")
    store.end("r1", "interrupted")
    run = store.row("select * from runs")
    assert (run["outcome"], run["pid"]) == ("interrupted", None) and run["finished"]
    store.update("runs", "r1", outcome="settled", pid=1)
    store.end("r1", "interrupted")
    assert tuple(store.row("select outcome, pid from runs")) == ("settled", None)
    assert store.row("select version from runs")["version"]
