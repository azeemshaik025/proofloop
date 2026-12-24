import hashlib
import io
import os
import subprocess
import tarfile
import zipfile
from types import SimpleNamespace

import pytest

from teruji import tools
from teruji.kit import SetupError, docker

SCRIPT = b"#!/bin/sh\necho runn version 1.12.0\n"


def archive(kind):
    data = io.BytesIO()
    if kind == "zip":
        with zipfile.ZipFile(data, "w") as z:
            z.writestr("runn", SCRIPT)
    else:
        with tarfile.open(fileobj=data, mode="w:gz") as t:
            info = tarfile.TarInfo("runn")
            info.size = len(SCRIPT)
            t.addfile(info, io.BytesIO(SCRIPT))
    return data.getvalue()


@pytest.fixture
def web(monkeypatch, tmp_path):
    """A computer without runn, and a server that offers one."""
    monkeypatch.setattr(tools, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(tools.shutil, "which", lambda *a, **k: None)
    asked = []

    def use(system, machine, content, digest=None):
        name = {"Darwin": "darwin", "Linux": "linux"}[system] + "_" + {"x86_64": "amd64"}.get(machine, "arm64")
        monkeypatch.setattr(tools.platform, "system", lambda: system)
        monkeypatch.setattr(tools.platform, "machine", lambda: machine)
        monkeypatch.setitem(tools.RUNN, name, digest or hashlib.sha256(content).hexdigest())
        monkeypatch.setattr(tools, "urlopen", lambda url, **k: asked.append(url) or io.BytesIO(content))
        return asked

    return use


@pytest.mark.parametrize(
    ("system", "machine", "kind", "name"),
    [("Darwin", "arm64", "zip", "darwin_arm64.zip"), ("Linux", "x86_64", "tar", "linux_amd64.tar.gz"),
     ("Linux", "aarch64", "tar", "linux_arm64.tar.gz")],
)  # fmt: skip
def test_runn_is_fetched_once_for_this_computer(web, tmp_path, system, machine, kind, name):
    asked, said = web(system, machine, archive(kind)), []
    tools.fetch_runn(said.append)
    path = tmp_path / "cache/bin/runn"
    assert asked == [f"https://github.com/k1LoW/runn/releases/download/v1.12.0/runn_v1.12.0_{name}"]
    assert subprocess.run([path], capture_output=True, text=True).stdout == "runn version 1.12.0\n"
    assert len(said) == 1 and os.listdir(path.parent) == ["runn"]


def test_a_changed_download_is_never_installed(web, tmp_path):
    web("Darwin", "arm64", archive("zip"), digest="0" * 64)
    with pytest.raises(SetupError, match="not the file that Teruji expects"):
        tools.fetch_runn(print)
    assert not (tmp_path / "cache/bin/runn").exists()


def test_a_computer_that_runn_has_no_build_for(monkeypatch):
    monkeypatch.setattr(tools.platform, "system", lambda: "Windows")
    monkeypatch.setattr(tools.shutil, "which", lambda *a, **k: None)
    with pytest.raises(SetupError, match="Install runn 1.12.0 yourself"):
        tools.fetch_runn(print)


def test_an_installed_runn_is_used(monkeypatch):
    monkeypatch.setattr(tools.shutil, "which", lambda *a, **k: "/bin/runn")
    monkeypatch.setattr(tools, "urlopen", None)
    tools.fetch_runn(print)


def test_docker_that_is_missing_or_not_running(monkeypatch):
    def missing(*args, **options):
        raise FileNotFoundError

    monkeypatch.setattr(tools.subprocess, "run", missing)
    with pytest.raises(SetupError, match="there is no `docker` command .* Colima or Docker Desktop"):
        tools.check_docker()
    refused = "Client:\n Version: 29.1\npermission denied while trying to connect to the Docker daemon socket\n"
    monkeypatch.setattr(tools.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stderr=refused))
    with pytest.raises(SetupError, match="does not answer. Start it .* Docker says: permission denied while trying"):
        tools.check_docker()
    monkeypatch.setattr(tools.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stderr=""))
    with pytest.raises(SetupError, match="Docker says: nothing$"):
        tools.check_docker()
    monkeypatch.setattr(tools.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0))
    tools.check_docker()


def test_docker_does_not_ask_git_about_the_folder_it_builds(tmp_path, monkeypatch):
    """Before a build Docker asks git, and git starts the programs that the settings of a repository name."""
    (tmp_path / "docker").write_text("#!/bin/sh\necho $BUILDX_GIT_INFO $BUILDX_GIT_LABELS $OWN\n")
    (tmp_path / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("BUILDX_GIT_LABELS", "full")  # a person can have asked for the labels
    assert docker("build").stdout.split() == ["0", "0"]
    assert docker("build", env={"OWN": "theirs"}).stdout.split() == ["0", "0", "theirs"]
