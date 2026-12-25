import errno
import hashlib
import os
import shutil
import signal
import subprocess
import sys
import tracemalloc
import zlib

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


def test_what_git_says_is_one_sentence_in_ours(tmp_path, monkeypatch):
    git = tmp_path / "git"
    git.write_text("#!/bin/sh\necho 'You have not agreed to the license.' >&2\nexit 69\n")
    git.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(RepoError, match=r"agreed to the license\. Teruji tests only code"):
        Repo(tmp_path).sha("main")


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


def led_by_a_file(app, other):
    app.mkdir()
    (app / ".git").write_text(f"gitdir: {other}/.git\n")


def led_by_a_link(app, other):
    app.mkdir()
    (app / ".git").symlink_to(other / ".git")


def led_to_a_worktree(app, other):
    app.mkdir()
    subprocess.run(["git", "-C", other, "worktree", "add", "-q", other.parent / "feature"], check=True)
    (app / ".git").write_text(f"gitdir: {other}/.git/worktrees/feature\n")


def led_to_a_submodule(app, other):
    led_by_a_file(app, other)
    Repo(other).git("config", "core.worktree", str(other))


def led_by_its_own_folder(app, other):
    checkout(app, {"main.py": b"1\n"})
    (app / ".git/commondir").write_text(f"{other}/.git\n")
    (app / ".git/gitdir").write_text(f"{app}/.git\n")


def with_borrowed_commits(app, other):
    checkout(app, {"main.py": b"1\n"})
    (app / ".git/objects/info/alternates").write_text(f"{other}/.git/objects\n")


def with_a_link_for_all_commits(app, other):
    checkout(app, {"main.py": b"1\n"})
    shutil.rmtree(app / ".git/objects")
    (app / ".git/objects").symlink_to(other / ".git/objects")


def with_links_for_some_commits(app, other):
    subprocess.run(["git", "init", "-q", app], check=True)
    for folder in (other / ".git/objects").glob("??"):
        (app / ".git/objects" / folder.name).symlink_to(folder)


def with_links_that_cannot_be_listed(app, other):
    subprocess.run(["git", "init", "-q", app], check=True)
    for folder in (other / ".git/objects").glob("??"):
        here = app / ".git/objects" / folder.name
        here.mkdir()
        for file in folder.iterdir():
            (here / file.name).symlink_to(file)
        here.chmod(0o111)


def with_a_list_that_names_its_pack(app, other):
    subprocess.run(["git", "init", "-q", app], check=True)
    Repo(other).git("gc", "-q")
    Repo(other).git("multi-pack-index", "write")
    packs = other / ".git/objects/pack"
    listed = next(packs.glob("*.idx")).name
    for file in packs.glob("pack-*"):
        file.rename(file.with_stem("shortened"))  # so that the path to it is as long as its old name
    path = f"../../../../{packs.relative_to(other.parent)}/shortened.idx"
    assert len(path) == len(listed)
    text = (packs / "multi-pack-index").read_bytes().replace(listed.encode(), path.encode())
    (app / ".git/objects/pack/multi-pack-index").write_bytes(text)


@pytest.mark.parametrize(
    "lead",
    [
        led_by_a_file,
        led_by_a_link,
        led_to_a_worktree,
        led_to_a_submodule,
        led_by_its_own_folder,
        with_borrowed_commits,
        with_a_link_for_all_commits,
        with_links_for_some_commits,
        with_links_that_cannot_be_listed,
        with_a_list_that_names_its_pack,
    ],
)
def test_the_code_of_another_project_is_not_read(lead, tmp_path):
    """Git reads it where `.git`, or something in it, leads to another repository."""
    other = checkout(tmp_path / "other", {"other.py": b"1\n"})
    lead(tmp_path / "app", other.path)
    for ref in (other.sha("main"), "HEAD"):
        with pytest.raises(RepoError):
            app = Repo(tmp_path / "app")
            app.export(app.sha(ref), tmp_path / "copy")
    with pytest.raises(RuntimeError):
        Repo(tmp_path / "app").export(other.sha("main"), tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


@pytest.mark.parametrize(
    "made",
    [
        "clone -q {app} {new}",
        "clone -q --depth=1 file://{app} {new}",
        "clone -q --filter=blob:none file://{app} {new}",
        "clone -q --bare {app} {new}",
        "-C {app} worktree add -q {new}",
        "-C {app} -c worktree.useRelativePaths=true worktree add -q {new}",
        "-C {app} -c protocol.file.allow=always submodule add -q {app} new",
        "-C {app} clone -q --separate-git-dir={app}/apart {app} {new}",
    ],
)
def test_code_is_read_from_every_kind_of_project_that_git_makes(made, tmp_path):
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    app.git("config", "uploadpack.allowFilter", "true")
    new = app.path / "new" if made.endswith(" new") else tmp_path / "new"
    subprocess.run(["git", *(part.format(app=app.path, new=new) for part in made.split())], check=True)
    # Nothing in such a git folder names the project, so the person names the git folder itself
    project = Repo(app.path / "apart" if "separate" in made else new)
    old = project.sha("HEAD")
    copy = project.export(old, tmp_path / "copy")
    assert (copy / "main.py").read_text() == "1\n" and not project.uncommitted()
    (copy / "main.py").write_text("2\n")
    project.set_branch("stabilized", project.commit(old, copy, "Fix it"))
    assert project.changes(old, project.sha("stabilized")) == [("100644", "main.py")]


def test_a_git_folder_that_is_kept_apart_is_read_when_it_is_named(tmp_path):
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    (app.path / ".git").rename(tmp_path / "apart")
    (app.path / ".git").write_text(f"gitdir: {tmp_path}/apart\n")
    with pytest.raises(RepoError, match=f"If you mean that one, name its folder: {tmp_path}/apart$"):
        Repo(app.path).export(app.sha("main"), tmp_path / "copy")
    assert Repo(tmp_path / "apart").export(app.sha("main"), tmp_path / "copy")


def test_a_project_can_be_named_in_every_way_that_leads_to_it(tmp_path):
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    (tmp_path / "link").symlink_to(app.path)
    for name in ("link", "app/.git", "app/../app", "APP"):  # a Mac takes a name in other letters too
        if (tmp_path / name).exists():
            assert Repo(tmp_path / name).export(app.sha("main"), tmp_path / f"copy of {name.replace('/', ' ')}")


def test_a_folder_inside_a_project_does_not_stand_for_all_of_it(tmp_path):
    """Git also looks in the folders above, and may find a repository that has nothing to do with this one."""
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    (app.path / "api").mkdir()
    for step in ("not committed", "committed"):
        with pytest.raises(RepoError, match=f"If you mean that one, name its folder: {app.path}$"):
            Repo(app.path / "api").export(app.sha("main"), tmp_path / "copy")
        (app.path / "api/main.py").write_text(step)
        app.git("add", "-A")
        app.git("commit", "-q", "-m", "Add an API")


@pytest.mark.parametrize(
    "link",
    [
        "logs/refs/heads/stabilized",
        "logs/refs/heads",
        "logs",
        "logs/HEAD",
        "refs/heads/stabilized",
        "refs/heads",
        "packed-refs",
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


def test_a_folder_that_cannot_be_searched_for_links_is_refused(tmp_path):
    """Git opens a file in it all the same, because it knows the name."""
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    (tmp_path / "outside").write_text("mine\n")
    logs = app.path / ".git/logs/refs/heads"
    (logs / "stabilized").symlink_to(tmp_path / "outside")
    logs.chmod(0o111)
    with pytest.raises(RepoError, match=f"cannot look for links in {logs}"):
        app.set_branch("stabilized", app.sha("main"))
    logs.chmod(0o755)
    assert (tmp_path / "outside").read_text() == "mine\n"


def test_a_branch_that_names_one_that_is_not_there_does_not_make_it(tmp_path):
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    app.git("symbolic-ref", "refs/heads/stabilized", "refs/heads/later")
    app.set_branch("stabilized", app.sha("main"))
    assert app.sha("stabilized") == app.sha("main") and not app.has("later")


def test_a_branch_is_not_kept_in_the_files_of_another_project(tmp_path, monkeypatch):
    """The newer way to keep branches has a list of its files, and git deletes the old ones that it names."""
    monkeypatch.setenv("GIT_DEFAULT_REF_FORMAT", "reftable")
    app, other = (checkout(tmp_path / name, {"main.py": b"1\n"}) for name in ("app", "other"))
    old, folder = app.sha("main"), other.path / ".git/reftable"
    names = (folder / "tables.list").read_text().split()
    (app.path / ".git/reftable/tables.list").write_text("".join(f"../../../other/.git/reftable/{n}\n" for n in names))
    before = {file.name: file.read_bytes() for file in folder.iterdir()}
    with pytest.raises(RepoError, match="tables.list names a file in another folder"):
        app.set_branch("stabilized", old)
    assert {file.name: file.read_bytes() for file in folder.iterdir()} == before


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


@pytest.mark.parametrize(
    "names",
    [{"main": "stabilized"}, {"stabilized": "main"}, {"stabilized": "other", "main": "stabilized"}],
    ids=["main names it", "it names main", "main names it, and it names another one"],
)
def test_a_fix_is_kept_only_on_a_branch_that_shares_nothing_with_another_one(names, tmp_path):
    """It would be on `main` otherwise, and nobody has merged it."""
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    old = app.sha("main")
    for branch in ("stabilized", "other"):
        app.git("branch", branch)
    for name, target in names.items():
        app.git("symbolic-ref", f"refs/heads/{name}", f"refs/heads/{target}")
    (tmp_path / "fix").mkdir()
    new = app.commit(old, tmp_path / "fix", "Fix it")
    with pytest.raises(RepoError, match="is only another name for"):
        app.set_branch("stabilized", new)
    assert app.sha("main") == app.sha("stabilized") == app.sha("other") == old


def test_a_branch_is_not_made_when_another_one_was_waiting_for_it(tmp_path):
    """Git lists such a name only when the branch is there."""
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    old = app.sha("main")
    app.git("checkout", "-q", "--detach")
    app.git("symbolic-ref", "refs/heads/main", "refs/heads/stabilized")
    with pytest.raises(RepoError, match="refs/heads/main is only another name for refs/heads/stabilized"):
        app.set_branch("stabilized", old)
    assert not app.has("stabilized") and not app.has("main")


@pytest.fixture
def fixed(repo, tmp_path):
    """A project with one fix on `stabilized`, and a function that makes another commit."""
    tree = repo.export(repo.sha("main"), tmp_path / "copy")

    def commit(parent, message):
        (tree / "fix.py").write_text(message)
        return repo.commit(parent, tree, message)

    repo.set_branch("stabilized", commit(repo.sha("main"), "A fix"))
    return repo, commit


def test_no_commit_is_taken_off_a_branch(fixed):
    repo, commit = fixed
    base, fix = repo.sha("main"), repo.sha("stabilized")
    for other in (base, commit(base, "The fix of another run"), commit(None, "Nothing in common")):
        with pytest.raises(RepoError, match="`stabilized` has commits that are not in this fix"):
            repo.set_branch("stabilized", other)
        assert repo.sha("stabilized") == fix
    newer = commit(fix, "The next fix")
    repo.set_branch("stabilized", newer)
    assert repo.sha("stabilized") == newer


def test_a_branch_that_somebody_moves_at_the_same_moment_stays_there(fixed, monkeypatch):
    repo, commit = fixed
    fix, look = repo.sha("stabilized"), repo.contains
    theirs = commit(fix, "Theirs")

    def slow(*what):
        found = look(*what)
        repo.git("update-ref", "refs/heads/stabilized", theirs)
        return found

    monkeypatch.setattr(repo, "contains", slow)
    with pytest.raises(RuntimeError, match="cannot lock ref"):
        repo.set_branch("stabilized", commit(fix, "Ours"))
    assert repo.sha("stabilized") == theirs


def test_one_run_at_a_time_puts_its_fixes_on_a_branch_and_a_killed_one_is_not_in_the_way(tmp_path):
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    app.git("worktree", "add", "-q", str(tmp_path / "beside"))  # it has the same branches
    works = (
        "import subprocess, sys; from teruji.repo import Repo\n"
        "with Repo(sys.argv[1]).alone('stabilized'):\n"
        "    print(subprocess.Popen(['sleep', '60']).pid, flush=True); sys.stdin.read()"
    )
    pipe = subprocess.PIPE
    first = subprocess.Popen([sys.executable, "-c", works, app.path], stdin=pipe, stdout=pipe, text=True)
    child = int(first.stdout.readline())
    for project in (app, Repo(tmp_path / "beside")):
        with pytest.raises(RepoError, match="another run with `--fix` works on .*Wait until it has ended"):
            with project.alone("stabilized"):
                pass
    first.kill()
    first.wait()
    os.kill(child, 0)  # a command that it started still goes on
    with app.alone("stabilized"):
        pass
    os.kill(child, signal.SIGKILL)


def test_a_project_on_a_drive_that_has_no_locks_gets_its_fixes(repo, monkeypatch):
    def flock(folder, how):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr("teruji.repo.fcntl.flock", flock)
    with repo.alone("stabilized"):
        pass


def replaced(app, commit, parent):
    app.git("replace", "--graft", commit, parent)


def grafted(app, commit, parent):
    (app.path / ".git/info").mkdir(exist_ok=True)
    (app.path / ".git/info/grafts").write_text(f"{commit} {parent}\n")


def in_a_graph(app, commit, parent):
    app.git("-c", "core.commitGraph=true", "commit-graph", "write", "--reachable")
    graph = app.path / ".git/objects/info/commit-graph"
    known = graph.read_bytes()
    # A commit stands there as its tree and then its parents, each as its place in the sorted list of all commits
    place = known.index(bytes.fromhex(app.git("rev-parse", f"{commit}^{{tree}}").strip())) + 20
    number = sorted(app.git("rev-list", "--all").split()).index(parent).to_bytes(4)
    graph.chmod(0o644)
    graph.write_bytes(known[:place] + number + known[place + 4 :])


@pytest.mark.parametrize("told", [replaced, grafted, in_a_graph])
def test_no_file_in_a_repository_hides_one_of_its_commits(told, tmp_path):
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    old = app.sha("main")
    for change in ("first", "second", "third"):
        (app.path / "main.py").write_text(change)
        app.git("commit", "-qam", change)
    told(app, app.sha("main~1"), old)
    assert app.git("log", "--format=%s", f"{old}..main").split() == ["third", "second", "first"]


def saved(app, name):
    return app.path / ".git/objects" / name[:2] / name[2:]


def in_its_file(app, name, other):
    saved(app, name).unlink()
    shutil.copy(saved(app, other), saved(app, name))


def in_a_pack(app, name, other):
    in_a_pack_too(app, name, other)
    saved(app, name).unlink()


def in_a_pack_too(app, name, other):
    """Then git has the object twice, and looks into the pack first."""
    pack = ["git", "-C", app.path, "pack-objects", "-q", ".git/objects/pack/pack"]
    subprocess.run(pack, input=other.encode(), check=True, capture_output=True)
    index = next((app.path / ".git/objects/pack").glob("*.idx"))
    text = index.read_bytes()
    index.unlink()
    # Its table counts, for each first byte, the names up to there. Then the names follow, and here it is one
    table = b"".join((first >= int(name[:2], 16)).to_bytes(4) for first in range(256))
    index.write_bytes(text[:8] + table + bytes.fromhex(name) + text[8 + len(table) + 20 :])


@pytest.mark.parametrize("part", ["main:main.py", "main^{tree}", "main"], ids=["file", "folder", "commit"])
@pytest.mark.parametrize("where", [in_its_file, in_a_pack, in_a_pack_too])
def test_a_commit_is_read_only_if_every_part_is_what_its_name_says(where, part, tmp_path):
    """GitHub works out the names anew, so it would show other code than this computer."""
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    old, name = app.sha("main"), app.git("rev-parse", part).strip()
    copy = app.export(old, tmp_path / "copy")
    (copy / "main.py").write_text("1\n2\n")
    app.set_branch("main", app.commit(old, copy, "Second version"))
    (copy / "main.py").write_text("1\n2\n3\n")
    new = app.commit(old, copy, "Fix it")
    assert "+2\n+3\n" in app.diff(old, new)
    where(app, name, app.git("rev-parse", part).strip())
    for read in (lambda: app.diff(old, new), lambda: app.export(old, tmp_path / "out")):
        with pytest.raises(RepoError):
            read()
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("name", ["app/main.py", "app"])
def test_a_commit_that_is_not_all_there_is_refused_in_one_sentence(name, repo, tmp_path):
    gone = repo.git("rev-parse", f"main:{name}").strip()
    (repo.path / "objects" / gone[:2] / gone[2:]).unlink()
    with pytest.raises(RepoError, match=f"(?s)cannot read all of commit .*{gone}.* clone the project again"):
        repo.export(repo.sha("main"), tmp_path / "out")
    assert not (tmp_path / "out").exists()


def many(app):
    file = app.git("rev-parse", "main:main.py").strip()
    return "".join(f"100644 blob {file}\t{n}\n" for n in range(300))


def folders_in_folders(app):
    """Ten folders that are the same one, which has ten folders that are the same one. After ten times it is 10**10."""
    inside = app.git("rev-parse", "main^{tree}").strip()
    for _ in range(9):
        inside = tree(app, "".join(f"040000 tree {inside}\t{n}\n" for n in range(10)))
    return "".join(f"040000 tree {inside}\t{n}\n" for n in range(10))


def empty_folders_after_a_submodule(app):
    inside = tree(app, "")
    for _ in range(10):
        inside = tree(app, "".join(f"040000 tree {inside}\t{n}\n" for n in range(10)))
    return f"160000 commit {app.sha('main')}\ta\n040000 tree {inside}\tb\n"


def large(app):
    (app.path / "zeros").write_bytes(bytes(2 * 10**6))
    return f"100644 blob {app.git('hash-object', '-w', str(app.path / 'zeros')).strip()}\tzeros\n"


def tree(app, entries):
    made = subprocess.run(["git", "-C", app.path, "mktree"], input=entries.encode(), check=True, capture_output=True)
    return made.stdout.decode().strip()


@pytest.mark.parametrize("files", [large, many, folders_in_folders, empty_folders_after_a_submodule])
def test_a_commit_with_more_than_the_disk_should_hold_is_not_copied(files, tmp_path, monkeypatch, two_seconds):
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    monkeypatch.setattr("teruji.repo.LARGEST", 10**6)
    commit = app.git("commit-tree", tree(app, files(app)), "-m", "Large").strip()
    with pytest.raises(RepoError, match="GB of files. Teruji cannot test a project of that size"):
        app.export(commit, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    app.git("update-ref", "refs/heads/main", commit)
    assert not app.uncommitted()


def test_a_copy_goes_to_the_disk_without_filling_the_memory(tmp_path):
    app = checkout(tmp_path / "app", {"zeros": bytes(20 * 10**6)})
    tracemalloc.start()
    app.export(app.sha("main"), tmp_path / "copy")
    most = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert most < 5 * 10**6


@pytest.mark.parametrize(("mode", "name"), [("100644", "x" * 100_000), ("120000", "link")])
def test_a_name_that_no_disk_can_hold_is_not_read(mode, name, tmp_path):
    app = checkout(tmp_path / "app", {"main.py": b"x" * 100_000})
    folder = tree(app, f"{mode} blob {app.git('rev-parse', 'main:main.py').strip()}\t{name}\n")
    with pytest.raises(RepoError, match="cannot be copied: it has a path or a link that is too long for a disk"):
        app.export(app.git("commit-tree", folder, "-m", "Long").strip(), tmp_path / "copy")


def test_git_stops_when_a_part_of_a_commit_would_fill_the_memory(tmp_path):
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    text, piece = app.git("cat-file", "commit", "main").encode(), b" " * 10**6
    head = b"commit %d\0%b" % (len(text) + 700 * len(piece), text)
    name, packed = hashlib.sha1(head), zlib.compressobj(1)
    body = packed.compress(head)
    for _ in range(700):
        name.update(piece)
        body += packed.compress(piece)
    file = saved(app, name.hexdigest())
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(body + packed.flush())
    with pytest.raises(RepoError):
        app.export(app.sha(name.hexdigest()), tmp_path / "copy")


@pytest.mark.parametrize("name", ["objects/info/alternates", "reftable/tables.list", "worktrees/beside/gitdir"])
def test_a_git_folder_holds_no_file_that_fills_the_memory(name, tmp_path):
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    app.git("worktree", "add", "-q", str(tmp_path / "beside"))
    beside, new = Repo(tmp_path / "beside"), app.sha("main")
    file = app.path / ".git" / name
    file.parent.mkdir(exist_ok=True)
    file.touch()
    os.truncate(file, 0)
    os.truncate(file, 60 * 10**6)  # zeros, which take no room on the disk
    tracemalloc.start()
    with pytest.raises(RepoError, match=f"{file.name} is larger than 1 MB"):
        beside.set_branch("stabilized", new)
        beside.export(new, tmp_path / "copy")
    most = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert most < 30 * 10**6


@pytest.mark.parametrize(("project", "person"), [("sha1", "sha256"), ("sha256", "sha1")])
def test_a_project_is_read_whatever_names_the_person_has_chosen_for_new_ones(project, person, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DEFAULT_HASH", project)
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    monkeypatch.setenv("GIT_DEFAULT_HASH", person)
    old = app.sha("main")
    copy = app.export(old, tmp_path / "copy")
    (copy / "main.py").write_text("2\n")
    new = app.commit(old, copy, "Fix it")
    assert app.changes(old, new) == [("100644", "main.py")] and app.diff(old, new).endswith("\n-1\n+2\n")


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


def test_a_fix_does_not_rename_a_file(tmp_path):
    """An accent can be a character of its own, and on a Mac git likes to write it in the other way."""
    app = checkout(tmp_path / "app", {"main.py": b"1\n"})
    entry = f"100644,{app.git('rev-parse', 'main:main.py').strip()},cafe\u0301.txt"
    subprocess.run(
        ["git", "-C", app.path, "-c", "core.precomposeUnicode=false", "update-index", "--add", "--cacheinfo", entry],
        check=True,
    )
    subprocess.run(["git", "-C", app.path, "commit", "-q", "-m", "A file from another computer"], check=True)
    old = app.sha("main")
    copy = app.export(old, tmp_path / "copy")
    (copy / "main.py").write_text("2\n")
    assert app.changes(old, app.commit(old, copy, "Fix it")) == [("100644", "main.py")]


def test_knows_what_was_never_committed(repo, tmp_path):
    assert not repo.uncommitted(), "a bare repository has no files of its own"
    subprocess.run(["git", "clone", "-q", "-b", "main", repo.path, tmp_path / "clone"], check=True)
    clone = Repo(tmp_path / "clone")
    (clone.path / "state").mkdir()
    (clone.path / "state/number").write_text("x")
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
