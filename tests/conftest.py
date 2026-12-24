import signal
import subprocess

import pytest

from teruji import store
from teruji.repo import Repo


@pytest.fixture(autouse=True)
def databases(tmp_path_factory, monkeypatch):
    """The runs of a test are not kept in the home folder of the person who starts it."""
    monkeypatch.setattr(store, "DATABASES", tmp_path_factory.mktemp("databases") / "runs")
    return store.DATABASES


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


@pytest.fixture
def two_seconds():
    def late(*_):
        pytest.fail("still busy after 2 seconds")  # not an error that the code itself catches

    before = signal.signal(signal.SIGALRM, late)
    signal.alarm(2)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, before)
