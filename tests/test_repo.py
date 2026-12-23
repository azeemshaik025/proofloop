import os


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


def test_a_copy_has_every_file_as_it_is(repo, tmp_path):
    src = tmp_path / "src"
    (src / "docs").mkdir()
    (src / "docs/api.md").write_text("Be right.\n")
    (src / "version.txt").write_text("$Format:%H$\n")
    (src / ".gitattributes").write_text("docs export-ignore\n*.md export-ignore\nversion.txt export-subst\n")
    copy = repo.export(repo.commit(None, src, "Hide the docs"), tmp_path / "copy")
    assert (copy / "docs/api.md").read_text() == "Be right.\n" and (copy / "README.md").is_file()
    assert (copy / "version.txt").read_text() == "$Format:%H$\n"


def test_paths_with_spaces_and_accents_survive(repo, tmp_path):
    old = repo.sha("main")
    tree = repo.export(old, tmp_path / "copy")
    (tree / "app/a bé.py").write_text("1\n")
    assert repo.changes(old, repo.commit(old, tree, "Add a file")) == [("100644", "app/a bé.py")]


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
