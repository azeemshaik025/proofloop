import io
import os
import subprocess
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path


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
                ["git", "-C", str(self.path), *args],
                env={**os.environ, **(env or {})},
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
        return bool(self.git("--no-optional-locks", "status", "--porcelain", "--", ".", *left_out))

    def contains(self, sha: str, ref: str) -> bool:
        """Whether `ref` is `sha` or one of its ancestors."""
        return self.git("merge-base", sha, ref).strip() == self.sha(ref)

    def export(self, sha: str, dest: Path, skip: Callable[[str], bool] = lambda name: False) -> Path:
        """Every file of a commit, except names to `skip`. `dest` appears only when it is complete."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        partial = Path(tempfile.mkdtemp(prefix=".partial-", dir=dest.parent))
        partial.chmod(0o755)
        with tempfile.TemporaryDirectory() as tmp:
            # A project can tell `git archive` to leave out or change files. These attributes win over the project's.
            plain = Repo.create(Path(tmp) / "plain")
            (plain.path / "info").mkdir(exist_ok=True)
            (plain.path / "info/attributes").write_text("* -export-ignore -export-subst\n")
            objects = self.git("rev-parse", "--path-format=absolute", "--git-path", "objects").strip()
            env = {"GIT_ALTERNATE_OBJECT_DIRECTORIES": objects}
            packed = plain.git("archive", "--format=tar", sha, env=env, text=False)
        try:
            with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
                tar.extractall(partial, [m for m in tar if not skip(Path(m.name).name)], filter="data")
        except tarfile.FilterError as exc:
            # Such a file would let the app's build, or a fix, reach outside the copy
            raise RepoError(
                f"commit {sha[:12]} cannot be copied: {exc}. Make that link point inside the project, and commit"
            ) from None
        return partial.rename(dest)

    def commit(self, parent: str | None, tree: Path, message: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": f"{tmp}/index"}
            git_dir = self.git("rev-parse", "--absolute-git-dir").strip()
            self.git("--git-dir", git_dir, "--work-tree", str(tree.resolve()), "add", "-A", "-f", ".", env=env)
            tree_sha = self.git("write-tree", env=env).strip()
        parents = ["-p", parent] if parent else []
        return self.git("commit-tree", tree_sha, *parents, "-m", message).strip()

    def set_branch(self, name: str, sha: str) -> None:
        self.git("update-ref", f"refs/heads/{name}", sha)

    def changes(self, old: str, new: str) -> list[tuple[str, str]]:
        """(mode after the change, path) for every changed file. Renames count as a delete and an add."""
        out = self.git("diff-tree", "-r", "-z", "--no-renames", old, new).split("\0")
        return [(out[i].split()[1], out[i + 1]) for i in range(0, len(out) - 1, 2)]

    def diff(self, old: str, new: str) -> str:
        return self.git("diff", "--no-ext-diff", old, new)
