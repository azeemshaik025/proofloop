import os
import subprocess

from teruji.repo import Repo


def test_commit_records_edits_deletes_and_links(repo, tmp_path):
    old = repo.sha("main")
    tree = repo.export(old, tmp_path / "copy")
    (tree / "app/main.py").write_text("BUGS = [1]\n")
    (tree / "README.md").unlink()
    (tree / ".gitignore").write_text("*.log\n")
    (tree / "app/x.log").write_text("kept although ignored\n")
    os.symlink("/etc/passwd", tree / "app/link")
    new = repo.commit(old, tree, "Change things")
    assert {p: m for m, p in repo.changes(old, new)} == {
        "README.md": "000000",
        "app/main.py": "100644",
        "app/link": "120000",
        "app/x.log": "100644",
        ".gitignore": "100644",
    }
    assert "+BUGS = [1]" in repo.diff(old, new)
    assert repo.sha("main") == old


def test_paths_with_spaces_and_accents_survive(repo, tmp_path):
    old = repo.sha("main")
    tree = repo.export(old, tmp_path / "copy")
    (tree / "app/a bé.py").write_text("1\n")
    assert repo.changes(old, repo.commit(old, tree, "Add a file")) == [("100644", "app/a bé.py")]


def test_knows_what_was_never_committed(repo, tmp_path):
    assert not repo.uncommitted(), "a bare repository has no files of its own"
    subprocess.run(["git", "clone", "-q", "-b", "main", repo.path, tmp_path / "clone"], check=True)
    clone = Repo(tmp_path / "clone")
    (clone.path / "state").mkdir()
    (clone.path / "state/teruji.db").write_text("x")
    assert clone.uncommitted()
    assert not clone.uncommitted(clone.path / "state", tmp_path / "elsewhere")
    (clone.path / "app/new.py").write_text("1")
    assert clone.uncommitted(clone.path / "state")
    (clone.path / "app/new.py").unlink()
    (clone.path / "app/main.py").write_text("BUGS = [1]\n")
    assert clone.uncommitted(clone.path / "state")


def test_knows_which_commits_hold_a_branch(repo, tmp_path):
    old = repo.sha("main")
    tree = repo.export(old, tmp_path / "copy")
    (tree / "app/new.py").write_text("1")
    new = repo.commit(old, tree, "Add a file")
    assert not repo.has("stabilized")
    repo.set_branch("stabilized", new)
    assert repo.has("stabilized")
    assert not repo.contains(old, "stabilized")
    assert repo.contains(new, "main")
