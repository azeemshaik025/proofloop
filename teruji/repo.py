import io
import os
import shutil
import subprocess
import tarfile
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

# The settings of a project can name programs, and a folder from somewhere else can bring its own. None of them runs
QUIET = ["-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", "-c", "log.showSignature=false"]
# A commit or file that is missing is not fetched: git does that by itself, with the programs from the same settings
ALONE = {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "none"}
# Every file as the commit has it, whatever a project or a person has set for archives, line ends and filters
AS_IT_IS = "* -export-ignore -export-subst -text -filter -ident !working-tree-encoding\n"
LFS = b"version https://git-lfs.github.com/spec/"  # how the text begins that a commit has in place of such a file


class RepoError(RuntimeError):
    """There is no such commit to test. The message is for the person who named it."""


class Repo:
    """Reads and writes commits without touching the checkout, the index or any hook."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path).resolve()

    @classmethod
    def create(cls, path: Path) -> "Repo":
        """A bare repository. Does nothing if it exists."""
        if not (path / "HEAD").exists():
            path.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", "--bare", "--template=", "-b", "main", str(path)], check=True)
        return cls(path)

    def git(self, *args: str, env: dict | None = None, text: bool = True):
        try:
            done = subprocess.run(
                ["git", "-C", str(self.path), *QUIET, *args],
                env={**os.environ, **ALONE, **(env or {})},
                capture_output=True,
                text=text,
            )
        except FileNotFoundError:
            raise RepoError("Teruji needs git, and there is no `git` command on this computer") from None
        if done.returncode:
            err = done.stderr if text else done.stderr.decode()
            raise RuntimeError(f"git {args[0]} failed: {err.strip()}")
        return done.stdout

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
            reason = str(exc).split("fatal: ")[-1]
            return f"git cannot open {self.path}: {reason}. Teruji tests only code that is committed in git."
        if not some:
            return f"{self.path} has no commits yet. Teruji tests only committed code, so commit yours first."
        return f"{self.path} has no commit or branch `{ref}`"

    def has(self, branch: str) -> bool:
        return bool(self.git("for-each-ref", f"refs/heads/{branch}"))

    def uncommitted(self, *but: Path) -> bool:
        """Whether the checkout has changes that no commit has, outside the folders in `but`."""
        if self.git("rev-parse", "--is-bare-repository").strip() == "true":
            return False
        left_out = [f":(exclude,literal){p.resolve()}" for p in but if p.resolve().is_relative_to(self.path)]
        status = ["status", "--porcelain", "--ignore-submodules=dirty", "--", ".", *left_out]
        return bool(self.without_programs("--no-optional-locks", *status))

    def without_programs(self, *args: str) -> str:
        """`git` without filters and hooks. A person's own are off too: Git LFS runs what a project's settings name."""
        try:
            found = self.git("config", "-z", "--name-only", "--get-regexp", r"^(filter|hook)\.").split("\0")
        except RuntimeError:  # there are none
            found = []
        off = {name if name.startswith("filter.") else f"{name.rpartition('.')[0]}.enabled" for name in found if name}
        # `-c` ends a name at its first `=`, and the name of a filter can hold one
        return self.git(*(f"--config-env={name}=NOTHING" for name in off), *args, env={"NOTHING": ""})

    def contains(self, sha: str, ref: str) -> bool:
        """Whether `ref` is `sha` or one of its ancestors."""
        return self.git("merge-base", sha, ref).strip() == self.sha(ref)

    def export(self, sha: str, dest: Path, skip: Callable[[str], bool] = lambda name: False) -> Path:
        """Every file of a commit, except names to `skip`. `dest` appears only when it is complete."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self.plain() as (plain, env):
            # As bytes, because the name of a file need not be UTF-8
            for entry in plain.git("ls-tree", "-r", "-z", sha, env=env, text=False).split(b"\0"):
                if entry.startswith(b"160000 "):
                    folder = entry.partition(b"\t")[2].decode(errors="replace")
                    raise RepoError(
                        f"{folder} is a git submodule, so commit {sha[:12]} has none of its files. "
                        "Teruji cannot test a project with submodules yet"
                    )
            packed = plain.git("archive", "--format=tar", sha, env=env, text=False)
        try:
            with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
                files = [m for m in tar if not skip(Path(m.name).name)]
                for m in files:
                    if m.isfile() and m.size < 1024 and tar.extractfile(m).read(len(LFS)) == LFS:
                        raise RepoError(
                            f"{m.name} is in Git LFS, so commit {sha[:12]} has only a note in its place. "
                            "Teruji cannot test a project with such files yet"
                        )
                partial = Path(tempfile.mkdtemp(prefix=".partial-", dir=dest.parent))
                partial.chmod(0o755)
                tar.extractall(partial, files, filter="data")
        except tarfile.FilterError as exc:
            shutil.rmtree(partial)
            # Such a file would let the app's build, or a fix, reach outside the copy
            raise RepoError(
                f"commit {sha[:12]} cannot be copied: {exc}. Make that link point inside the project, and commit"
            ) from None
        return partial.rename(dest)

    @contextmanager
    def plain(self) -> Iterator[tuple["Repo", dict[str, str]]]:
        """A repository of our own that changes no file, and what makes git work there with the objects of this one."""
        with tempfile.TemporaryDirectory() as tmp:
            plain = Repo.create(Path(tmp) / "plain")
            (plain.path / "info").mkdir(exist_ok=True)
            (plain.path / "info/attributes").write_text(AS_IT_IS)  # these win over the project's
            objects = self.git("rev-parse", "--path-format=absolute", "--git-path", "objects").strip()
            own = {"GIT_DIR": str(plain.path), "GIT_INDEX_FILE": f"{plain.path}/index"}
            yield plain, {**own, "GIT_OBJECT_DIRECTORY": objects}

    def commit(self, parent: str | None, tree: Path, message: str) -> str:
        with self.plain() as (plain, env):
            plain.git("--work-tree", str(tree.resolve()), "add", "-A", "-f", ".", env=env)
            tree_sha = plain.git("write-tree", env=env).strip()
        parents = ["-p", parent] if parent else []
        return self.git("commit-tree", tree_sha, *parents, "-m", message).strip()

    def set_branch(self, name: str, sha: str) -> None:
        """Git writes the branch, and a line in its log and in the log of HEAD, wherever a link or a name leads."""
        ways = f"refs/heads/{name}", f"logs/refs/heads/{name}", "logs/HEAD"
        places = self.git("rev-parse", *(arg for way in ways for arg in ("--git-path", way))).splitlines()
        for way, place in zip(ways, places, strict=True):
            spot = self.path / place
            for _ in way.split("/"):
                if spot.is_symlink():
                    raise RepoError(
                        f"{spot} is a link, and git would write where it leads, so Teruji does not move "
                        f"the branch `{name}`. Remove the link"
                    )
                spot = spot.parent
        # `--no-deref`, so that a branch that only names another one becomes a branch of its own
        self.without_programs("update-ref", "--no-deref", f"refs/heads/{name}", self.sha(sha))

    def changes(self, old: str, new: str) -> list[tuple[str, str]]:
        """(mode after the change, path) for every changed file. Renames count as a delete and an add."""
        old, new = self.sha(old), self.sha(new)  # a name from a saved run could be an option for git
        with self.plain() as (plain, env):
            out = plain.git("diff-tree", "-r", "-z", "--no-renames", old, new, env=env).split("\0")
        return [(out[i].split()[1], out[i + 1]) for i in range(0, len(out) - 1, 2)]

    def diff(self, old: str, new: str) -> str:
        """Every changed line, as the files of the two commits have it, whatever a project or a person has set."""
        old, new = self.sha(old), self.sha(new)
        # `--text`, because git says only that a file differs when it holds a zero byte
        options = "--no-ext-diff", "--no-textconv", "--no-color", "--submodule=short", "--text"
        with self.plain() as (plain, env):
            return plain.git("diff", *options, old, new, env=env, text=False).decode(errors="replace")
