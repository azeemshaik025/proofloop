import os
import shutil
import subprocess

import pytest

from teruji.repo import Repo, RepoError


def checkout(path, files):
    """A folder with these files in their first commit, made by git alone."""
    path.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (path / name).write_bytes(body)
    for command in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "First version"]):
        subprocess.run(["git", "-C", path, *command], check=True, capture_output=True)
    (path / ".git/hooks").mkdir(exist_ok=True)
    return Repo(path)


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


@pytest.mark.parametrize("end", [b"", b" // \0", " // \xdc".encode("latin-1")])
def test_a_difference_shows_every_changed_line(end, tmp_path):
    repo = checkout(tmp_path / "shop", {"main.js": b"let a = 1\n", ".gitattributes": b"*.js -diff\n"})
    old = repo.sha("main")
    tree = repo.export(old, tmp_path / "copy")
    (tree / "main.js").write_bytes(b"let a = 2" + end + b"\n")
    assert "\n-let a = 1\n+let a = 2" in repo.diff(old, repo.commit(old, tree, "Change it"))


@pytest.mark.parametrize("of", ["person", "project"])
def test_no_setting_changes_how_a_difference_reads(of, tmp_path, monkeypatch):
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    config = tmp_path / "gitconfig" if of == "person" else app.path / ".git/config"
    config.write_text((config.read_text() if config.exists() else "") + "[color]\n\tui = always\n")
    if of == "person":
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    old = app.sha("main")
    copy = app.export(old, tmp_path / "copy")
    (copy / "main.py").write_text("2\n")
    assert app.diff(old, app.commit(old, copy, "Fix it")).endswith("\n-1\n+2\n")


def test_a_difference_is_between_the_files_that_the_copies_hold(tmp_path):
    """`git replace` shows another file or folder in the place of a real one."""
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    old = app.sha("main")
    copy = app.export(old, tmp_path / "copy")
    (copy / "main.py").write_text("2\n")
    new = app.commit(old, copy, "Fix it")
    app.git("replace", app.git("rev-parse", f"{old}^{{tree}}").strip(), app.git("rev-parse", f"{new}^{{tree}}").strip())
    assert app.changes(old, new) == [("100644", "main.py")]
    assert app.diff(old, new).endswith("\n-1\n+2\n")


def test_a_link_that_leaves_the_project_is_refused_in_one_sentence(repo, tmp_path):
    tree = repo.export(repo.sha("main"), tmp_path / "copy")
    os.symlink("/etc/passwd", tree / "app/users")
    new = repo.commit(repo.sha("main"), tree, "Add a link")
    with pytest.raises(
        RepoError, match=f"commit {new[:12]} cannot be copied: 'app/users' is a link to an absolute path"
    ):
        repo.export(new, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    assert not list(tmp_path.glob(".partial-*"))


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


@pytest.mark.parametrize(
    "settings",
    [
        "[core]\n\tautocrlf = input\n",
        "[core]\n\tautocrlf = true\n",
        '[filter "own"]\n\tclean = tr a-z n-za-m\n\tsmudge = tr a-z n-za-m\n',
        '[filter "own"]\n\tclean = false\n\tsmudge = false\n\trequired = true\n',
    ],
    ids=["line ends in", "line ends both ways", "a filter", "a filter that fails"],
)
@pytest.mark.parametrize("of", ["person", "project"])
def test_no_setting_changes_a_file_on_its_way_out_or_in(settings, of, tmp_path, monkeypatch):
    files = {".gitattributes": b"*.key filter=own\n", "main.py": b"1\n", "a.key": b"abc\n", "win.txt": b"a\r\nb\r\n"}
    app = checkout(tmp_path / "app", files)

    config = tmp_path / "gitconfig" if of == "person" else app.path / ".git/config"
    config.write_text((config.read_text() if config.exists() else "") + settings)
    if of == "person":
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    old = app.sha("main")
    copy = app.export(old, tmp_path / "copy")
    assert {p.name: p.read_bytes() for p in copy.iterdir()} == files
    (copy / "main.py").write_text("2\n")
    assert app.changes(old, app.commit(old, copy, "Fix it")) == [("100644", "main.py")]


def test_a_file_that_is_not_in_the_commit_is_not_taken_for_a_bug(tmp_path):
    note = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"a" * 64 + b"\nsize 90000\n"
    app = checkout(tmp_path / "app", {"main.py": b"1\n", "logo.png": note})
    with pytest.raises(RepoError, match="^logo.png is in Git LFS, so commit"):
        app.export(app.sha("main"), tmp_path / "copy")
    assert [left.name for left in tmp_path.iterdir()] == ["app"]


def test_a_name_that_is_not_utf8_stops_neither_a_copy_nor_a_fix(tmp_path):
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    old = app.sha("main")
    entry = f"100644,{app.git('rev-parse', 'main:main.py').strip()},".encode() + b"caf\xe9.txt"
    subprocess.run([b"git", b"-C", os.fsencode(app.path), b"update-index", b"--add", b"--cacheinfo", entry], check=True)
    subprocess.run(["git", "-C", app.path, "commit", "-q", "-m", "A name in Latin-1"], check=True)
    # A Mac cannot hold a file with such a name, so the copy leaves it out
    copy = app.export(app.sha("main"), tmp_path / "copy", skip=lambda name: name != "main.py")
    assert [file.name for file in copy.iterdir()] == ["main.py"]
    assert app.changes(old, app.sha("main")) == [("100644", "caf\ufffd.txt")]


@pytest.mark.parametrize(
    ("file", "lines"),
    [
        ("config", b"[user]\n\tname = J\xfcrgen\n"),
        ("config", b'[remote "caf\xe9"]\n\turl = ../caf\xe9\n'),
        ("config", b'[filter "caf\xe9"]\n\tclean = touch started\n'),
        ("config", b'[hook "caf\xe9"]\n\tcommand = touch started\n\tevent = reference-transaction\n'),
        ("packed-refs", b"COMMIT refs/heads/caf\xe9\n"),
    ],
    ids=["a person", "a remote", "a filter", "a hook", "a branch"],
)
def test_a_name_that_is_not_utf8_in_a_repository_stops_no_fix(file, lines, tmp_path):
    """And a program with such a name is not started either."""
    app = checkout(tmp_path / "app", {".gitattributes": b"*.py filter=caf\xe9\n", "main.py": b"1\n"})
    old = app.sha("main")
    with (app.path / ".git" / file).open("ab") as end:
        end.write(lines.replace(b"COMMIT", old.encode()))
    (app.path / "main.py").write_text("2\n")
    assert app.uncommitted()
    new = app.commit(old, app.path, "Fix it")
    app.set_branch("stabilized", new)
    assert app.sha("stabilized") == new
    assert not (app.path / "started").exists()


def test_what_git_says_about_a_repository_need_not_be_utf8(tmp_path):
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    with (app.path / ".git/config").open("ab") as config:
        config.write(b"[core]\n\trepositoryformatversion = 1\n[extensions]\n\trefStorage = caf\xe9\n")
    with pytest.raises(RepoError, match="git cannot open"):
        app.sha("main")


def test_no_program_that_a_project_names_is_started(tmp_path, monkeypatch):
    """Git settings, filters and hooks can name programs, and a folder from somewhere else can bring them along."""
    attributes, started = b"*.py filter=a=b.c diff=own\n*.txt filter=mine\n", tmp_path / "started"
    files = {".gitattributes": attributes, "main.py": b"1\n", "a.txt": b"1\n"}
    started.mkdir()
    # Git takes a repository in a repository for a submodule
    theme, app = checkout(tmp_path / "app/theme", files), checkout(tmp_path / "app", files)
    head, _, message = app.git("cat-file", "commit", "main").partition("\n\n")
    signed = tmp_path / "signed"  # so that a log has a signature to show
    signed.write_text(f"{head}\ngpgsig -----BEGIN PGP SIGNATURE-----\n -----END PGP SIGNATURE-----\n\n{message}")
    app.git("update-ref", "refs/heads/main", app.git("hash-object", "-t", "commit", "-w", str(signed)).strip())

    def program(name):
        file = tmp_path / name
        file.write_text(f"#!/bin/sh\ntouch '{started}/{name}'\ncat < /dev/null\n")
        file.chmod(0o755)

    hooks = ("post-index-change", "reference-transaction", "post-checkout")
    settings = ["core.fsmonitor", "gpg.program", "diff.external", "diff.own.textconv", "diff.own.command"]
    settings += ["filter.a=b.c.clean", "filter.a=b.c.smudge", "filter.a=b.c.process", "hook.a=b.c.command"]
    for name in (*settings, *hooks, "mine"):
        program(name)
    (tmp_path / "gitconfig").write_text(f'[filter "mine"]\n\tclean = {tmp_path}/mine\n\trequired = true\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    for where in (theme, app):
        for hook in hooks:
            shutil.copy(tmp_path / hook, where.path / ".git/hooks" / hook)
        for key in settings:
            where.git("config", key, str(tmp_path / key))
        for hook in hooks:
            where.git("config", "--add", "hook.a=b.c.event", hook)
        where.git("config", "log.showSignature", "true")
        for name in ("main.py", "a.txt"):
            (where.path / name).write_text("2\n")

    assert app.uncommitted()
    assert app.git("log", "-1", "--format=%s").strip() == "First version"
    with pytest.raises(RepoError, match="^theme is a git submodule, so commit"):
        app.export(app.sha("main"), tmp_path / "copy")
    old = theme.sha("main")
    copy = theme.export(old, tmp_path / "copy")
    (copy / "main.py").write_text("3\n")
    new = theme.commit(old, copy, "Fix it")
    theme.set_branch("stabilized", new)
    assert "+3" in theme.diff(old, new)
    app.git("config", "diff.submodule", "diff")  # git then looks into the repository inside, with its settings
    (tmp_path / "nothing").mkdir()
    assert "theme" in app.diff(app.commit(None, tmp_path / "nothing", "Nothing"), app.sha("main"))
    assert theme.changes(old, new) == [("100644", "main.py")]
    assert [made.name for made in started.iterdir()] == []


@pytest.mark.parametrize(
    "settings",
    [
        {"core.sshCommand": "{}", "remote.origin.url": "ssh://nowhere.invalid/app"},
        {"core.gitProxy": "{}", "remote.origin.url": "git://nowhere.invalid/app"},
        {"remote.origin.uploadpack": "{}", "remote.origin.url": "/nowhere"},
    ],
    ids=["ssh", "a proxy", "a program of the other side"],
)
def test_nothing_is_fetched_for_a_project_that_misses_a_commit(settings, tmp_path, monkeypatch):
    """Git fetches it by itself, through a program that the project's settings name."""
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    program = tmp_path / "program"
    program.write_text(f"#!/bin/sh\ntouch '{tmp_path}/started'\n")
    program.chmod(0o755)
    for key, value in {**settings, "remote.origin.promisor": "true"}.items():
        app.git("config", key, value.format(program))
    (app.path / ".git/refs/heads/main").write_text("1" * 40 + "\n")
    with pytest.raises(RepoError, match="git cannot open"):
        app.sha("main")
    with pytest.raises(RuntimeError):
        app.uncommitted()
    assert not (tmp_path / "started").exists()


@pytest.mark.parametrize(
    "link",
    [
        "logs/refs/heads/stabilized",
        "logs/refs/heads",
        "logs",
        "logs/HEAD",
        "refs/heads/stabilized",
        "refs/heads",
        "reftable",
        "worktrees/wt/logs/HEAD",
        "worktrees/wt/reftable",
    ],
)
def test_a_branch_is_written_only_inside_the_repository(link, tmp_path, monkeypatch):
    """Git writes the branch, and a line about it, wherever a link in its folders leads."""
    if "reftable" in link:  # the newer way that git has to keep branches
        monkeypatch.setenv("GIT_DEFAULT_REF_FORMAT", "reftable")
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    place, outside = app.path / ".git" / link, tmp_path / "outside"
    # With HEAD on the branch, git writes that line into the log of HEAD too, and a worktree has its own
    if "worktrees" in link:
        app.git("worktree", "add", "-b", "stabilized", str(tmp_path / "wt"))
        app = Repo(tmp_path / "wt")
    else:
        app.git("symbolic-ref", "HEAD", "refs/heads/stabilized")
    (tmp_path / "fix").mkdir()
    new = app.commit(app.sha("main"), tmp_path / "fix", "Fix it")
    if place.is_dir():
        place.rename(outside)
    else:
        place.unlink(missing_ok=True)
        outside.write_text("mine\n")
    place.parent.mkdir(parents=True, exist_ok=True)
    place.symlink_to(outside)

    def held():
        return {str(file): file.read_bytes() for file in [outside, *outside.rglob("*")] if file.is_file()}

    before = held()
    with pytest.raises(RepoError, match=f"{link} is a link"):
        app.set_branch("stabilized", new)
    assert held() == before


def test_a_branch_that_names_another_one_does_not_move_it(tmp_path):
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    old = app.sha("main")
    (tmp_path / "fix").mkdir()
    new = app.commit(old, tmp_path / "fix", "Fix it")
    app.git("symbolic-ref", "refs/heads/stabilized", "refs/heads/main")
    app.set_branch("stabilized", new)
    assert (app.sha("main"), app.sha("stabilized")) == (old, new)


@pytest.mark.parametrize(
    "setting",
    ["refStorage=files://{}", "somethingLater={}"],
    ids=["a folder for the branches, which git 2.54 takes", "one that no git knows yet"],
)
def test_a_branch_is_written_only_where_teruji_knows_the_format_of_the_repository(setting, tmp_path):
    """Its settings can name another folder for all branches, and git answers every question as if they were here."""
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    (tmp_path / "fix").mkdir()
    new, outside = app.commit(app.sha("main"), tmp_path / "fix", "Fix it"), tmp_path / "outside"
    shutil.copytree(app.path / ".git/refs", outside / "refs")
    shutil.copy(app.path / ".git/HEAD", outside)
    name, _, value = setting.partition("=")
    if name == "refStorage":
        app.git("config", "core.repositoryformatversion", "1")
    app.git("config", f"extensions.{name}", value.format(outside))
    before = sorted(outside.rglob("*"))
    # An older git refuses such a project by itself
    with pytest.raises(RuntimeError, match=name.lower()):
        app.set_branch("stabilized", new)
    assert sorted(outside.rglob("*")) == before
    assert not (app.path / ".git/refs/heads/stabilized").exists()


@pytest.mark.parametrize(
    "setting",
    [
        "init.defaultObjectFormat=sha256",
        "init.defaultRefFormat=reftable",
        "init.defaultSubmodulePathConfig=true",
        "worktree.useRelativePaths=true",
        "extensions.worktreeConfig=true",
        "extensions.preciousObjects=true",
        "extensions.partialClone=origin",
    ],
)
def test_a_branch_moves_in_the_kinds_of_repository_that_git_makes(setting, tmp_path, monkeypatch):
    """Git notes each kind in the settings of the repository. A git that cannot make one makes the usual kind."""
    key, _, value = setting.partition("=")
    section, _, name = key.partition(".")
    if section != "extensions":  # what a person sets for every new repository
        (tmp_path / "gitconfig").write_text(f"[{section}]\n\t{name} = {value}\n")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    if section == "extensions":
        app.git("config", key, value)
    app.git("worktree", "add", str(tmp_path / "wt"))
    (tmp_path / "fix").mkdir()
    new = app.commit(app.sha("main"), tmp_path / "fix", "Fix it")
    app.set_branch("stabilized", new)
    assert app.sha("stabilized") == new


def test_the_line_that_git_writes_about_a_branch_holds_nothing_from_the_project(tmp_path):
    """Its settings choose the name in that line, and a name can be a command for the file where the line lands."""
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    for key in ("user.name", "committer.name"):
        app.git("config", key, "a; touch x; b")
    app.set_branch("stabilized", app.sha("main"))
    line = (app.path / ".git/logs/refs/heads/stabilized").read_text()
    assert " Teruji <teruji@localhost> " in line and "touch" not in line


@pytest.mark.parametrize("named", ["by git", "by a link"])
def test_a_branch_stays_where_another_one_is_only_a_name_for_it(named, tmp_path):
    """A kept fix would be on `main` then, and nobody has merged it."""
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    old = app.sha("main")
    app.git("branch", "stabilized")
    if named == "by git":
        app.git("symbolic-ref", "refs/heads/main", "refs/heads/stabilized")
    else:
        (app.path / ".git/refs/heads/main").unlink()
        (app.path / ".git/refs/heads/main").symlink_to("stabilized")
    (tmp_path / "fix").mkdir()
    with pytest.raises(RepoError, match="refs/heads/main is "):
        app.set_branch("stabilized", app.commit(old, tmp_path / "fix", "Fix it"))
    assert app.sha("main") == old


def test_the_name_of_a_commit_is_never_an_option_for_git(repo, tmp_path):
    old, option = repo.sha("main"), f"--output={tmp_path}/written"
    steps = [lambda: repo.changes(option, old), lambda: repo.changes(old, option)]
    steps += [lambda: repo.diff(option, old), lambda: repo.diff(old, option), lambda: repo.set_branch("main", "-d")]
    for step in steps:
        with pytest.raises(RepoError):
            step()
    assert not (tmp_path / "written").exists() and repo.sha("main") == old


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
