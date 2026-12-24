import os
import subprocess

import pytest

from teruji.repo import Repo, RepoError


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


def test_a_link_that_leaves_the_project_is_refused_in_one_sentence(repo, tmp_path):
    tree = repo.export(repo.sha("main"), tmp_path / "copy")
    os.symlink("/etc/passwd", tree / "app/users")
    new = repo.commit(repo.sha("main"), tree, "Add a link")
    with pytest.raises(
        RepoError, match=f"commit {new[:12]} cannot be copied: 'app/users' is a link to an absolute path"
    ):
        repo.export(new, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_computer_without_git_is_told_so(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(RepoError, match="^Teruji needs git, and there is no `git` command on this computer$"):
        repo.sha("main")


def test_a_copy_has_every_file_as_it_is(repo, tmp_path):
    src = tmp_path / "src"
    (src / "docs").mkdir()
    (src / "docs/api.md").write_text("Be right.\n")
    (src / "version.txt").write_text("$Format:%H$\n")
    (src / ".gitattributes").write_text("docs export-ignore\n*.md export-ignore\nversion.txt export-subst\n")
    copy = repo.export(repo.commit(None, src, "Hide the docs"), tmp_path / "copy")
    assert (copy / "docs/api.md").read_text() == "Be right.\n" and (copy / "README.md").is_file()
    assert (copy / "version.txt").read_text() == "$Format:%H$\n"
    less = repo.export(repo.sha("main"), tmp_path / "less", skip=lambda name: name == "README.md")
    assert (less / "app/main.py").is_file() and not (less / "README.md").exists()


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
