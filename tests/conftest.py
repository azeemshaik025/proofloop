import subprocess

import pytest

from teruji.repo import Repo


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", tmp_path / "app.git"], check=True)
    repo = Repo(tmp_path / "app.git")
    src = tmp_path / "src"
    (src / "app").mkdir(parents=True)
    (src / "app/main.py").write_text("BUGS = []\n")
    (src / "README.md").write_text("An app\n")
    repo.set_branch("main", repo.commit(None, src, "First version"))
    return repo
