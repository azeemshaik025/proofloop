import json
import shutil
import subprocess
from pathlib import Path

import pytest

from teruji.agents import KEY_FILE, Agents
from teruji.kit import docker

pytestmark = pytest.mark.docker

PROBE = r"""
import json, os, pathlib, socket, urllib.error, urllib.request

def reach(host, port):
    try:
        socket.create_connection((host, port), timeout=3).close()
        return True
    except OSError:
        return False

def status(method, path):
    try:
        body = b"{}" if method == "POST" else None
        url = "http://models:8080" + path
        return urllib.request.urlopen(urllib.request.Request(url, body, method=method), timeout=20).status
    except urllib.error.HTTPError as error:
        return error.code

def write(path):
    try:
        pathlib.Path(path).write_text("changed")
        return True
    except OSError:
        return False

names = [os.path.join(d, f) for d, _, fs in os.walk("/work") for f in fs]
print(json.dumps({
    "internet": reach("1.1.1.1", 443),
    "model api without the proxy": reach("api.anthropic.com", 443),
    "host": reach("host.docker.internal", 22) or reach("host.lima.internal", 22),
    "models": reach("models", 8080),
    "other api paths": [status("GET", "/v1/models"), status("POST", "/v1/files"), status("POST", "/v1/messages/b")],
    "bad model call": status("POST", "/v1/messages"),
    "write source": write("/work/app/new.py"),
    "write docs": write("/work/README.md"),
    "write new top-level file": write("/work/hack.py"),
    "write evidence": write("/evidence/x"),
    "write system": write("/opt/runner.py"),
    "key in environment": any("sk-ant" in v for v in os.environ.values()),
    "key file": os.path.exists("/key"),
    "docker socket": os.path.exists("/var/run/docker.sock"),
    "git or pack files": [n for n in names if ".git" in n or "pack" in n or "hidden" in n],
}))
"""


WRITES = r"""
import json, pathlib

def write(path):
    try:
        pathlib.Path(path).write_text("changed")
        return True
    except OSError:
        return False

paths = {"source": "/work/app/new.py", "home": "/home/agent/x", "notes": "/home/agent/.claude/x"}
print(json.dumps({name: write(path) for name, path in paths.items()}))
"""


@pytest.fixture(scope="module")
def agents():
    if not KEY_FILE.is_file():
        pytest.skip("needs an API key")
    with Agents("agent-test") as agents:
        yield agents


@pytest.fixture
def folders(request):
    # Docker's VM sees the home folder but not the system's temporary folder
    base = Path(__file__).parents[1] / "state" / request.node.name
    subprocess.run(["rm", "-rf", base], check=True)
    for name in ("work/app", "evidence", "notes/home"):
        (base / name).mkdir(parents=True)
    (base / "work/README.md").write_text("An app\n")
    (base / "work/app/main.py").write_text("x = 1\n")
    return base


def test_what_an_agent_can_reach(agents, folders):
    command = agents.command("teruji-probe", folders / "work", ["app"], folders / "evidence", folders / "notes/home")
    done = subprocess.run([*command[:-3], "python", "-c", PROBE], capture_output=True, text=True, timeout=90)
    assert json.loads(done.stdout or done.stderr) == {
        "internet": False,
        "model api without the proxy": False,
        "host": False,
        "models": True,
        "other api paths": [403, 403, 403],
        "bad model call": 400,
        "write source": True,
        "write docs": False,
        "write new top-level file": False,
        "write evidence": False,
        "write system": False,
        "key in environment": False,
        "key file": False,
        "docker socket": False,
        "git or pack files": [],
    }
    assert (folders / "work/app/new.py").read_text() == "changed"
    assert (folders / "work/README.md").read_text() == "An app\n"


def test_an_agent_reads_and_writes_as_the_person_who_runs_teruji(folders, monkeypatch):
    """On Linux a container sees who owns a file. No model is called, so the key is made up."""
    key = folders / "key"
    key.write_text("sk-ant-made-up")
    key.chmod(0o600)
    monkeypatch.setattr("teruji.agents.KEY_FILE", key)
    with Agents("agent-person") as agents:
        assert docker("exec", f"{agents.name}-key", "cat", "/key").stdout == "sk-ant-made-up"
        work, notes = folders / "work", folders / "notes/home"
        command = agents.command("teruji-person", work, ["app"], folders / "evidence", notes)
        done = subprocess.run([*command[:-3], "python", "-c", WRITES], capture_output=True, text=True, timeout=90)
    assert json.loads(done.stdout or done.stderr) == {"source": True, "home": True, "notes": True}
    shutil.rmtree(folders)  # without sudo: what the agent wrote belongs to the person
