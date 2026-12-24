"""The sample app with one planted bug, for `teruji try`."""

import shutil
from importlib.metadata import distribution
from pathlib import Path

from teruji.repo import Repo

HERE = Path(__file__).parent
BUG = "apps/articles/api.py", "visible_to(request.user)", "all()"


def sample(name: str, source: str) -> Path:
    """A built package has the samples inside. A checkout has them where they are written."""
    inside = HERE / "sample" / name
    return inside if inside.is_dir() else HERE.parent / source


def make(folder: Path) -> tuple[Path, Repo]:
    skip = shutil.ignore_patterns("__pycache__", ".DS_Store", "discovered")
    app, pack = folder / "app", folder / "pack"
    shutil.copytree(sample("app", "targets/blog"), app, ignore=skip)
    shutil.copytree(sample("pack", "packs/blog"), pack, ignore=skip)
    # The sample is other people's work, and their licence asks that its notice goes with every copy
    (folder / "app.LICENSE").write_text(distribution("teruji").read_text("licenses/targets/blog.LICENSE"))
    repo = Repo(app)
    repo.git("init", "-q", "--template=", "-b", "main")
    # A new computer has no name for commits, and every fix is one
    repo.git("config", "user.name", "Teruji")
    repo.git("config", "user.email", "teruji@localhost")
    first = repo.commit(None, app, "Blog API")
    name, right, wrong = BUG
    text = (app / name).read_text()
    if text.count(right) != 1:
        raise ValueError(f"{name} has the text to replace {text.count(right)} times")
    (app / name).write_text(text.replace(right, wrong))
    repo.set_branch("main", repo.commit(first, app, "Let anyone read a draft"))
    repo.git("reset", "-q")
    return pack, repo
