import fcntl
import os
import subprocess
import tarfile
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from shlex import quote
from typing import IO

# The settings of a project can name programs, and a folder from somewhere else can bring its own. None of them runs
QUIET = ["-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", "-c", "log.showSignature=false"]
# A list of packs can name one of another project, and a commit graph can leave commits out. Git works without both
QUIET += ["-c", "core.multiPackIndex=false", "-c", "core.commitGraph=false"]
# A commit or file that is missing is not fetched: git does that by itself, with the programs from the same settings
ALONE = {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "none"}
# Git can show another commit in the place of one, or with other parents, when a project says so. Here it does not
ALONE |= {"GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": ""}
# A few bytes in git can be more than the memory holds. It takes a large file in pieces, and stops where it cannot
QUIET += ["-c", "core.bigFileThreshold=50m"]
ALONE |= {"GIT_ALLOC_LIMIT": "600m"}
# Every file as the commit has it, whatever a project or a person has set for archives, line ends and filters
AS_IT_IS = "* -export-ignore -export-subst -text -filter -ident !working-tree-encoding\n"
LFS = b"version https://git-lfs.github.com/spec/"  # how the text begins that a commit has in place of such a file
LARGEST = 2 * 10**9  # bytes that the files of a commit may take on the disk
BLOCK = 4096  # bytes that the smallest file or folder takes there
LONGEST = 200_000  # bytes of a patch. A model reads all of it, and a real fix has a few thousand
# The settings of its own format that a repository may have where Teruji writes a branch. Any other is refused: since
# git 2.54 the one for branches can name a folder anywhere, and a later git can know more of this kind
FORMAT = {
    "objectformat",
    "partialclone",
    "preciousobjects",
    "relativeworktrees",
    "submodulepathconfig",
    "worktreeconfig",
}
STORAGE = {"files", "reftable"}  # how branches are kept, without a folder
# For the line that git writes into its logs about a branch. The name from a project's settings could be a command
AS_TERUJI = {"GIT_COMMITTER_NAME": "Teruji", "GIT_COMMITTER_EMAIL": "teruji@localhost"}


class RepoError(RuntimeError):
    """There is no such commit to test. The message is for the person who named it."""


class TooLarge(RepoError):
    """A commit, or a patch, is more than Teruji takes."""


class GitError(RuntimeError):
    """What git said when it failed."""


def require_room(size: int, sha: str) -> None:
    if size > LARGEST:
        raise TooLarge(
            f"commit {sha[:12]} has more than {LARGEST / 10**9:g} GB of files. "
            "Teruji cannot test a project of that size"
        )


def wanted(tar: tarfile.TarFile, copy: Path, sha: str, skip: Callable[[str], bool]) -> Iterator[tarfile.TarInfo]:
    """The files of a commit, one at a time as they are written to its `copy`."""
    size = 0
    for file in tar:
        size += file.size + BLOCK
        require_room(size, sha)
        if skip(Path(file.name).name):
            continue
        yield file
        if file.isfile() and file.size < 1024:
            with open(f"{copy}/{file.name}", "rb", 0) as text:
                if text.read(len(LFS)) == LFS:
                    raise RepoError(
                        f"{file.name} is in Git LFS, so commit {sha[:12]} has only a note in its place. "
                        "Teruji cannot test a project with such files yet"
                    )


def few_lines(path: Path) -> bytes:
    """The text of a file in a git folder that is short in every one that git has made."""
    if path.stat().st_size > 10**6:
        raise RepoError(
            f"{path} is larger than 1 MB, and git itself writes only a few lines there. Clone the project again from "
            "its remote, and test that copy"
        )
    return path.read_bytes()


def links(folder: Path) -> Iterator[Path]:
    """Every link in a folder, or the folder itself if it is one."""
    if folder.is_symlink():
        yield folder
    elif folder.is_dir():
        try:
            inside = list(os.scandir(folder))
        except OSError as exc:  # git can still open a file in it, by its name
            raise RepoError(f"Teruji cannot look for links in {folder}: {exc.strerror}") from None
        for entry in inside:
            if entry.is_symlink() or entry.is_dir():
                yield from links(Path(entry.path))


class Repo:
    """Reads and writes commits without touching the checkout, the index or any hook."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path).resolve()

    @classmethod
    def create(cls, path: Path, names: str = "sha1") -> "Repo":
        """A bare repository. Does nothing if it exists."""
        if not (path / "HEAD").exists():
            # `git init` would ask the settings of the person how to name objects, and on a Mac it changes some accents
            for folder in ("objects", "refs"):
                (path / folder).mkdir(parents=True, exist_ok=True)
            kind = f"[core]\n\tbare = true\n\trepositoryFormatVersion = 1\n[extensions]\n\tobjectFormat = {names}\n"
            (path / "config").write_text(kind)
            (path / "HEAD").write_text("ref: refs/heads/main\n")
        return cls(path)

    def git(self, *args: str, env: dict | None = None, text: bool = True, stdin: IO[bytes] | None = None):
        with self.reading(*args, env=env, stdin=stdin) as printed:
            said = printed.read()
        # A name in a repository need not be UTF-8, and goes back to git or to the disk byte for byte
        return os.fsdecode(said) if text else said

    @contextmanager
    def reading(self, *args: str, env: dict | None = None, stdin: IO[bytes] | None = None) -> Iterator[IO[bytes]]:
        """What git prints, for a reader that takes it piece by piece and can stop early."""
        with tempfile.TemporaryFile() as errors:
            try:
                git = subprocess.Popen(
                    ["git", "-C", str(self.path), *QUIET, *args],
                    env={**os.environ, **ALONE, **(env or {})},
                    stdin=stdin,
                    stdout=subprocess.PIPE,
                    stderr=errors,
                )
            except FileNotFoundError:
                raise RepoError("Teruji needs git, and there is no `git` command on this computer") from None
            try:
                with git:
                    yield git.stdout
                    while git.stdout.read(2**16):  # a tar ends before the output does
                        pass
            except Exception:
                if git.returncode <= 0:  # the reader stopped, not git
                    raise
            except BaseException:  # someone stops Teruji
                git.kill()
                raise
            if git.returncode:
                errors.seek(0)
                raise GitError(f"git {args[0]} failed: {errors.read().decode(errors='replace').strip()}")

    def sha(self, ref: str) -> str:
        try:
            return self.git("rev-parse", "--verify", f"{ref}^{{commit}}").strip()
        except RepoError:
            raise
        except RuntimeError:
            raise RepoError(self.missing(ref)) from None

    def missing(self, ref: str) -> str:
        try:
            some = self.git("rev-list", "-n", "1", "--all")
        except RuntimeError as exc:
            reason = str(exc).split("fatal: ")[-1].rstrip(".")
            return f"git cannot open {self.path}: {reason}. Teruji tests only code that is committed in git."
        if not some:
            return f"{self.path} has no commits yet. Teruji tests only committed code, so commit yours first."
        return f"{self.path} has no commit or branch `{ref}`"

    def has(self, branch: str) -> bool:
        whole = f"refs/heads/{branch}"  # git gives the branches below it too, such as `stabilized/december`
        return whole in self.git("for-each-ref", "--format=%(refname)", whole).split("\n")

    def uncommitted(self, *but: Path) -> bool:
        """Whether the checkout has changes that no commit has, outside the folders in `but`."""
        if self.git("rev-parse", "--is-inside-work-tree").strip() != "true":  # a git folder has no files of its own
            return False
        try:
            self.require_copyable("HEAD", {})
        except TooLarge:  # nobody can test it, and git can take for ever to compare the files with it
            return False
        except RuntimeError:  # there is no commit yet, or it has a submodule
            pass
        left_out = [f":(exclude,literal){p.resolve()}" for p in but if p.resolve().is_relative_to(self.path)]
        status = ["status", "--porcelain", "--ignore-submodules=dirty", "--", ".", *left_out]
        return bool(self.without_programs("--no-optional-locks", *status))

    def without_programs(self, *args: str, env: dict | None = None) -> str:
        """`git` without filters and hooks. A person's own are off too: Git LFS runs what a project's settings name."""
        try:
            found = self.git("config", "-z", "--name-only", "--get-regexp", r"^(filter|hook)\.").split("\0")
        except RuntimeError:  # there are none
            found = []
        off = {name if name.startswith("filter.") else f"{name.rpartition('.')[0]}.enabled" for name in found if name}
        # `-c` ends a name at its first `=`, and the name of a filter can hold one
        return self.git(*(f"--config-env={name}=NOTHING" for name in off), *args, env={"NOTHING": "", **(env or {})})

    def contains(self, sha: str, ref: str) -> bool:
        """Whether `ref` is `sha` or one of its ancestors."""
        return not self.git("rev-list", "-n", "1", self.sha(ref), f"^{sha}")

    def export(self, sha: str, dest: Path, skip: Callable[[str], bool] = lambda name: False) -> Path:
        """Every file of a commit, except names to `skip`. `dest` appears only when it is complete."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".partial-", dir=dest.parent) as partial:
            copy = Path(partial, "copy")
            copy.mkdir()
            copy.chmod(0o755)
            with (
                self.taken(sha) as (own, env),
                own.reading("archive", "--format=tar", sha, env=env) as packed,
                tarfile.open(fileobj=packed, mode="r|") as tar,
            ):
                try:
                    tar.extractall(copy, wanted(tar, copy, sha, skip), filter="data")
                except tarfile.FilterError as exc:
                    # Such a file would let the app's build, or a fix, reach outside the copy
                    raise RepoError(
                        f"commit {sha[:12]} cannot be copied: {exc}. Make that link point inside the project, "
                        "and commit"
                    ) from None
            return copy.rename(dest)

    def require_copyable(self, sha: str, env: dict[str, str]) -> None:
        """Raises RepoError for a commit that has too large or too many files, or not all of them."""
        size, module = 0, None
        # Git keeps equal files and folders once, so this list can be endless
        with self.reading("ls-tree", "-r", "-t", "-l", sha, env=env) as listed:
            while line := listed.readline(2**16):
                about, _, name = line.partition(b"\t")
                mode, _, _, length = about.split()
                if mode == b"160000":
                    module = module or name
                takes = int(length) if length.isdigit() else 0  # a folder, or missing, and the next command names it
                if not line.endswith(b"\n") or mode == b"120000" and takes > 4096:
                    raise TooLarge(
                        f"commit {sha[:12]} cannot be copied: it has a path or a link that is too long for a disk"
                    )
                size += takes + BLOCK
                require_room(size, sha)
        if module:
            raise RepoError(
                f"{module.decode(errors='replace').strip()} is a git submodule, so commit {sha[:12]} has none of its "
                "files. Teruji cannot test a project with submodules yet"
            )

    @contextmanager
    def taken(
        self, *commits: str, since: str | None = None, whole: bool = True
    ) -> Iterator[tuple["Repo", dict[str, str]]]:
        """A repository of our own that has got these commits as GitHub gets them, and what makes git work there.

        Git names each object after its content there. So one that is not what its name says is missing, and what git
        shows is what GitHub shows. Without `whole`, it has only what differs between two commits.
        """
        ends = [since] if since else commits  # the history of each ends there
        kind = "sha256" if len(commits[0]) == 64 else "sha1"
        with self.plain(kind) as (plain, env), tempfile.TemporaryFile() as names:
            (plain.path / "shallow").write_text("".join(f"{sha}\n" for sha in ends))
            how, needed = ["--revs", "--stdout", "-q", "--window=0", "--compression=1"], {*commits, *ends}
            try:
                if whole:
                    for sha in needed:
                        plain.require_copyable(sha, env)
                else:
                    how += ["--filter=tree:1"]
                    needed |= plain.differing(*commits, env)
                names.writelines(f"{name}\n".encode() for name in needed)
                names.seek(0)
                with plain.reading("pack-objects", *how, env=env, stdin=names) as packed:
                    own = {**env, "GIT_OBJECT_DIRECTORY": str(plain.path / "objects")}
                    plain.git("index-pack", "--stdin", env=own, stdin=packed)
                yield plain, own
            except GitError as exc:
                raise RepoError(
                    f"cannot read all of commit {commits[-1][:12]} in {self.path}: {exc}. If your disk is not full, "
                    "something in the project's git folder is missing, damaged or too large, or does not match its "
                    "name. In that case, clone the project again from its remote, and test that copy"
                ) from None

    def differing(self, old: str, new: str, env: dict[str, str]) -> set[str]:
        """The names of all files and folders that two commits do not share."""
        found = self.git("diff-tree", "-r", "-t", "-z", "--no-renames", old, new, env=env, text=False)
        entries = [entry[1:].split() for entry in found.split(b"\0")[:-1:2]]
        kept = [(entry[side], entry[side + 2]) for entry in entries for side in (0, 1)]
        return {name.decode() for mode, name in kept if mode not in (b"000000", b"160000")}

    @contextmanager
    def plain(self, names: str) -> Iterator[tuple["Repo", dict[str, str]]]:
        """A repository of our own that changes no file, and what makes git work there with the objects of this one."""
        objects = self.require_own_commits()
        with tempfile.TemporaryDirectory() as tmp:
            plain = Repo.create(Path(tmp) / "plain", names)
            (plain.path / "info").mkdir(exist_ok=True)
            (plain.path / "info/attributes").write_text(AS_IT_IS)  # these win over the project's
            own = {"GIT_DIR": str(plain.path), "GIT_INDEX_FILE": f"{plain.path}/index"}
            yield plain, {**own, "GIT_OBJECT_DIRECTORY": str(objects)}

    def commit(self, parent: str | None, tree: Path, message: str) -> str:
        with self.plain(self.git("rev-parse", "--show-object-format").strip()) as (plain, env):
            plain.git("--work-tree", str(tree.resolve()), "add", "-A", "-f", ".", env=env)
            tree_sha = plain.git("write-tree", env=env).strip()
        parents = ["-p", parent] if parent else []
        return self.git("commit-tree", tree_sha, *parents, "-m", message).strip()

    def folders(self) -> tuple[Path, Path]:
        """The git folder of this project, and the one with its commits and branches, which a worktree shares.

        Git looks in the folders above too, and goes wherever a `.git` leads. So the repository that it finds has to
        name this folder as its own, or the person has named the git folder itself. Otherwise this raises RepoError.
        """
        own, shared = (
            Path(self.git("rev-parse", "--path-format=absolute", kind).removesuffix("\n"))
            for kind in ("--git-dir", "--git-common-dir")
        )
        home = own.parent if own.name == ".git" else own
        if own.parent.parent == shared and (own / "gitdir").is_file():
            # A worktree. The file is in the repository that it belongs to, and names the `.git` in its folder
            home = (own / os.fsdecode(few_lines(own / "gitdir")).removesuffix("\n")).parent
        elif own != shared:
            own = home = shared
        elif home == own:
            with suppress(RuntimeError):  # only a submodule has a setting for its folder
                home = Path(Repo(own).git("rev-parse", "--show-toplevel").removesuffix("\n"))
        if any(place.exists() and place.samefile(self.path) for place in (home, own)):
            return own, shared
        there = home if home.exists() else own
        raise RepoError(
            f"{self.path} has no repository of its own: git takes its commits from the one in {there}. Teruji tests a "
            f"whole repository. If you mean that one, name its folder: {quote(str(there))}"
        )

    def require_own_commits(self) -> Path:
        """The folder that they are in. Raises RepoError if git could read commits from anywhere else."""
        objects = self.folders()[1] / "objects"
        why = (
            "so git could read commits of another project here. Test a full copy instead. In another folder, run: "
            f"git clone --no-local {quote(str(self.path))}"
        )
        for spot in links(objects):
            raise RepoError(f"{spot} is a link, {why}")
        borrowed = objects / "info/alternates"
        if borrowed.exists() and few_lines(borrowed).strip():
            raise RepoError(f"{borrowed} names another folder with commits, {why}")
        return objects

    def require_own_branch(self, name: str) -> None:
        """Raises RepoError unless git keeps the branch `name` in this repository, and under that name alone."""
        own, shared = self.folders()
        for entry in self.git("config", "--local", "--list", "-z", text=False).decode(errors="replace").split("\0"):
            key, _, value = entry.partition("\n")
            kind = key.removeprefix("extensions.")
            if kind != key and kind not in FORMAT and not (kind == "refstorage" and value in STORAGE):
                raise RepoError(
                    f"{self.path} has the git setting {f'{key} = {value}'!r}. With it, git can keep the branches in a "
                    f"place that Teruji does not know, so Teruji keeps no fix on the branch `{name}`. A new clone does "
                    "not have that setting"
                )
        # `reftable` is the newer way that git has to keep branches. A worktree has a log of its own for HEAD
        kept = [shared / name for name in ("refs", "packed-refs", "logs", "reftable")]
        for folder in (*kept, own / "logs", own / "reftable"):
            for spot in links(folder):
                raise RepoError(
                    f"{spot} is a link, and git reads and writes branches wherever it leads, so Teruji keeps no "
                    f"fix on the branch `{name}`. Remove the link"
                )
            tables = folder / "tables.list"
            if tables.exists() and b"/" in few_lines(tables):
                raise RepoError(
                    f"{tables} names a file in another folder, and git changes the branches there, so Teruji keeps no "
                    f"fix on the branch `{name}`"
                )
        self.require_one_name(name)

    def require_one_name(self, name: str) -> None:
        """Raises RepoError if the branch `name` shares its commits or its name with another one."""
        names = self.git("for-each-ref", "--format=%(symref) %(refname)", text=False).decode(errors="replace")
        for line in names.split("\n"):
            target, _, other = line.partition(" ")
            if other.startswith(f"refs/heads/{name}/"):
                raise RepoError(
                    f"the branch `{other.removeprefix('refs/heads/')}` is in the way. Git allows no branch `{name}` "
                    "beside it, so Teruji could keep no fix. Rename it"
                )
            if target and f"refs/heads/{name}" in (target, other):
                raise RepoError(
                    f"{other} is only another name for {target}, so a fix on the branch `{name}` would be on both. "
                    "Make it a branch of its own"
                )

    @contextmanager
    def alone(self, name: str) -> Iterator[None]:
        """Only one run at a time puts fixes on the branch `name`. The lock ends with its process, also a killed one."""
        folder = os.open(self.folders()[1], os.O_RDONLY)  # a worktree shares it, and so the branches
        try:
            try:
                fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RepoError(
                    f"another run with `--fix` works on {self.path} now and puts its fixes on the branch `{name}`. "
                    "Wait until it has ended, or stop it. Then run this command again"
                ) from None
            except OSError:
                pass  # a network drive can have no locks. `set_branch` takes no fix off the branch there either
            yield
        finally:
            os.close(folder)

    def set_branch(self, name: str, sha: str) -> None:
        """Makes the branch, or moves it forward. Takes no commit off it."""
        self.require_own_branch(name)
        new, known = self.sha(sha), self.has(name)
        old = [self.sha(f"refs/heads/{name}")] if known else []
        if known and not self.contains(new, *old):
            raise RepoError(
                f"the branch `{name}` has commits that are not in this fix, so Teruji did not move it. To keep both, "
                f"rename that branch: git -C {quote(str(self.path))} branch -m {name} {name}-{old[0][:7]}. "
                "Then continue this run with `--resume`. It still has the fix"
            )
        # Git does not list a name for a branch that is not there. `--no-deref` is for the case that this is one, and
        # the second look for the case that another one was a name for this. With `old`, git refuses if it moved since
        self.without_programs("update-ref", "--no-deref", f"refs/heads/{name}", new, *old, env=AS_TERUJI)
        if not known:
            try:
                self.require_one_name(name)
            except RepoError:
                self.without_programs("update-ref", "--no-deref", "-d", f"refs/heads/{name}", new, env=AS_TERUJI)
                raise

    def changes(self, old: str, new: str) -> list[tuple[str, str]]:
        """(mode after the change, path) for every changed file. Renames count as a delete and an add."""
        old, new = self.sha(old), self.sha(new)  # a name from a saved run could be an option for git
        with self.taken(old, new, whole=False) as (own, env):
            found = own.git("diff-tree", "-r", "-z", "--no-renames", old, new, env=env, text=False)
        out = found.decode(errors="replace").split("\0")  # the name of a file need not be UTF-8
        return [(out[i].split()[1], out[i + 1]) for i in range(0, len(out) - 1, 2)]

    def diff(self, old: str, new: str) -> str:
        """Every changed line, as the files of the two commits have it, whatever a project or a person has set."""
        old, new = self.sha(old), self.sha(new)
        # `--text`, because git says only that a file differs when it holds a zero byte
        options = "--no-ext-diff", "--no-textconv", "--no-color", "--submodule=short", "--text"
        with (
            self.taken(old, new, whole=False) as (own, env),
            own.reading("diff", *options, old, new, env=env) as printed,
        ):
            shown = printed.read(LONGEST + 1)
            if len(shown) > LONGEST:
                raise TooLarge(f"the patch is larger than {LONGEST // 1000} KB")
        return shown.decode(errors="replace")
