import contextlib
import json
import platform
import shutil
import subprocess
from pathlib import Path

import pytest

from teruji.agents import KEY_FILE, SUMMARY, Agents, outlived
from teruji.kit import SetupError, docker, remove, sweep

pytestmark = pytest.mark.docker

PROBE = r"""
import json, os, pathlib, socket, sys, urllib.error, urllib.request

def reach(host, port):
    try:
        socket.create_connection((host, port), timeout=3).close()
        return True
    except OSError:
        return False

def status(method, path, secret=sys.argv[1]):
    try:
        body = b"{}" if method == "POST" else None
        request = urllib.request.Request("http://models:8080" + path, body, {"x-api-key": secret}, method=method)
        return urllib.request.urlopen(request, timeout=20).status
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
    "model call without the secret": status("POST", "/v1/messages", ""),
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


OUTSIDE = r"""
import socket, sys

for address in sys.argv[1:]:
    try:
        socket.create_connection((address, 8080), timeout=3).close()
    except OSError:
        continue
    sys.exit(f"reached the key container at {address}")
"""

CALL = r"""
import sys, urllib.error, urllib.request

try:
    request = urllib.request.Request("http://models:8080/v1/messages", b"{}", {"x-api-key": sys.argv[1]})
    print(urllib.request.urlopen(request, timeout=20).status)
except urllib.error.HTTPError as error:
    print(error.code)
"""

MODEL = r"""
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        print(self.headers.get("x-api-key"), file=sys.stderr, flush=True)
        body = b'{"type": "error", "error": {"type": "invalid_request_error", "message": "a stand-in"}}'
        self.send_response(400)  # the agent's program does not try again after this one
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

HTTPServer(("0.0.0.0", 8080), Model).serve_forever()
"""

COUNTING = r"""
import itertools, json, pathlib, sys

sys.path.insert(0, "/opt")
import keyproxy

numbers = itertools.count(1)

def answer(tool, given):
    number = next(numbers)
    usage = {"input_tokens": 1000, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 1}
    message = {"id": f"msg_{number}", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
               "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}
    block = {"type": "tool_use", "id": f"toolu_{number}", "name": tool, "input": {}}
    events = [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0,
         "delta": {"type": "input_json_delta", "partial_json": json.dumps(given)}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None},
         "usage": {"output_tokens": 100}},
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()

class Model:
    status = 200

    def __init__(self, host, timeout):
        pass

    def request(self, method, path, body, headers):
        asked = json.loads(body)
        print("call", path, asked.get("model"), len(asked.get("messages", [])), file=sys.stderr, flush=True)
        blocks = [b for m in asked["messages"] if isinstance(m["content"], list) for b in m["content"]]
        read, done = ("Read", {"file_path": "/work/README.md"}), ("StructuredOutput", {"summary": "hello"})
        self.pieces = [answer(*(done if any(b["type"] == "tool_result" for b in blocks) else read)), b""]

    def getresponse(self):
        return self

    def getheaders(self):
        return [("Content-Type", "text/event-stream")]

    def read1(self, size):
        return self.pieces.pop(0)

    def close(self):
        pass

keyproxy.KEY = pathlib.Path("/tmp/key")
keyproxy.KEY.write_text("sk-ant-made-up")
keyproxy.HTTPSConnection = Model
keyproxy.ThreadingHTTPServer(("0.0.0.0", 8080), keyproxy.KeyProxy).serve_forever()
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


SECRETS = r"""
import json, os, pathlib

def works(call, *paths):
    try:
        call(*paths)
        return True
    except OSError:
        return False

files = [p for p in pathlib.Path("/work").rglob("*") if not p.is_dir()]
pathlib.Path("/work/app/main.py").write_text("x = 2\\n")
print(json.dumps({
    "read": [str(p) for p in files if "made-up-7261" in p.read_text()],
    "delete": works(os.remove, "/work/app/.env.test"),
    "replace": works(os.replace, "/work/app/main.py", "/work/app/.env.test"),
    "add": works(os.mkdir, "/work/app/.envs/new"),
}))
"""


@pytest.fixture(scope="module")
def agents():
    if not KEY_FILE.is_file():
        pytest.skip("needs an API key")
    with Agents("agent-test", max_usd=1) as agents:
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


@pytest.fixture
def made_up_key(folders, monkeypatch):
    """Enough where no model is called. Only its owner can read it, as with a person's own key file."""
    key = folders / "key"
    key.write_text("sk-ant-made-up")
    key.chmod(0o600)
    monkeypatch.setattr("teruji.agents.KEY_FILE", key)


def test_what_an_agent_can_reach(agents, folders):
    command = agents.command("teruji-probe", folders / "work", ["app"], folders / "evidence", folders / "notes/home")
    probe = [*command[:-3], "python", "-c", PROBE, agents.secret]
    done = subprocess.run(probe, capture_output=True, text=True, timeout=90)
    assert json.loads(done.stdout or done.stderr) == {
        "internet": False,
        "model api without the proxy": False,
        "host": False,
        "models": True,
        "other api paths": [403, 403, 403],
        "bad model call": 400,
        "model call without the secret": 403,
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


def test_an_agent_reads_and_writes_as_the_person_who_runs_teruji(folders, made_up_key):
    """On Linux a container sees who owns a file."""
    with Agents("agent-person", max_usd=1) as agents:
        assert docker("exec", f"{agents.name}-key", "cat", "/key").stdout == "sk-ant-made-up"
        work, notes = folders / "work", folders / "notes/home"
        command = agents.command("teruji-person", work, ["app"], folders / "evidence", notes)
        done = subprocess.run([*command[:-3], "python", "-c", WRITES], capture_output=True, text=True, timeout=90)
    assert json.loads(done.stdout or done.stderr) == {"source": True, "home": True, "notes": True}
    shutil.rmtree(folders)  # without sudo: what the agent wrote belongs to the person


def test_an_agent_cannot_read_secrets_and_its_fix_keeps_them(repo, folders, made_up_key):
    work = folders / "work"
    for name in (".env.test", "app/.env.test", "app/.envs/production", 'app/a",b/.env.test'):
        (work / name).parent.mkdir(exist_ok=True)
        (work / name).write_text("KEY=made-up-7261")
    before = repo.commit(repo.sha("main"), work, "Commit secrets")
    with Agents("agent-secrets", max_usd=1) as agents:
        command = agents.command("teruji-secrets", work, ["app"], folders / "evidence", folders / "notes/home")
        done = subprocess.run([*command[:-3], "python", "-c", SECRETS], capture_output=True, text=True, timeout=90)
    assert json.loads(done.stdout or done.stderr) == {"read": [], "delete": False, "replace": False, "add": False}
    assert [path for _, path in repo.changes(before, repo.commit(before, work, "Fix"))] == ["app/main.py"]


def test_what_a_killed_teruji_left_of_its_agents_is_removed_when_the_next_one_starts(made_up_key, monkeypatch):
    name = "teruji-agent-left-agents"

    def left():
        found = (["ps", "-aq"], ["network", "ls", "-q"])
        return "".join(docker(*command, "--filter", f"label=teruji={name}").stdout for command in found)

    killed = subprocess.Popen(["sleep", "600"])  # stands for a Teruji that works
    monkeypatch.setattr("teruji.agents.owner", lambda: f"{platform.node()}/{killed.pid}")
    try:
        assert Agents("agent-left", max_usd=1).name == name
        sweep()
        assert left()  # its Teruji still works
        killed.kill()
        killed.wait()
        sweep()
        assert left() == ""
    finally:
        killed.kill()
        remove(name)


def test_only_the_agents_of_a_run_can_call_its_key_container(folders, made_up_key):
    with Agents("agent-outside", max_usd=1) as agents:
        addresses = "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"
        ips = docker("inspect", "-f", addresses, f"{agents.name}-key").stdout.split()
        assert len(ips) == 2
        # Its own way to the model works: a connection, no call
        way_out = "import socket; socket.create_connection(('api.anthropic.com', 443), timeout=10)"
        docker("exec", f"{agents.name}-key", "python", "-c", way_out)
        # Another container of this computer, then a step of a build: both are on Docker's own network
        docker("run", "--rm", agents.image, "python", "-c", OUTSIDE, *ips)
        build = folders / "build"
        build.mkdir()
        (build / "probe.py").write_text(OUTSIDE)
        steps = f"FROM {agents.image}\nCOPY probe.py /\nRUN python /probe.py {' '.join(ips)}\n"
        (build / "Dockerfile").write_text(steps)
        docker("rmi", docker("build", "-q", "--no-cache", str(build)).stdout.strip())
        # A container on the run's network that does not have its secret
        command = agents.command("teruji-outside", folders / "work", [], folders / "evidence", folders / "notes/home")
        call = [*command[:-3], "python", "-c", CALL, "of-another-run"]
        done = subprocess.run(call, capture_output=True, text=True, timeout=90)
    assert done.stdout.strip() == "403", done.stderr


def stand_in_for_the_model(agents, program: str = MODEL, limit: int = 0) -> str:
    """Takes the place of the key container.

    MODEL refuses every call and writes down what came where the key goes. COUNTING is the key container's own
    program in front of a made-up model, which reads a file and then gives its answer: 0.6 cents a call.
    """
    name = f"{agents.name}-key"
    docker("rm", "-f", name)
    docker(
        "run", "-d", "--name", name, "--label", f"teruji={agents.name}", "--network", agents.name,
        "--network-alias", "models", "-e", "TERUJI_SECRET", "-e", f"TERUJI_LIMIT={limit}",
        agents.image, "python", "-u", "-c", program, env={"TERUJI_SECRET": agents.secret},
    )  # fmt: skip
    return name


def say_hello(agents, folders, max_turns=1, **more):
    places = {"work": folders / "work", "evidence": folders / "evidence", "notes": folders / "notes"}
    return agents.ask("fixer", "Say hello", "", SUMMARY, **places, max_turns=max_turns, max_usd=1, **more)


def test_the_agents_program_sends_the_secret_where_the_key_goes(folders, made_up_key):
    with Agents("agent-program", max_usd=1) as agents:
        model = stand_in_for_the_model(agents)
        with contextlib.suppress(SetupError):
            say_hello(agents, folders)
        sent = docker("logs", model).stderr.split()
    assert sent and all(key.startswith(f"{agents.secret}:{agents.name}-fixer-") for key in sent)


def test_an_agent_that_cannot_write_its_folder_calls_no_model(folders, made_up_key):
    """What rootless Docker and Podman do to every folder, done here to one."""
    (folders / "work/app").chmod(0o555)
    try:
        with Agents("agent-closed", max_usd=1) as agents:
            model = stand_in_for_the_model(agents)
            with pytest.raises(SetupError, match="cannot write to /work/app"):
                say_hello(agents, folders, writable=["app"])
            assert not docker("logs", model).stderr
    finally:
        (folders / "work/app").chmod(0o755)  # or the next run cannot clear it away


def test_a_conversation_costs_what_the_key_container_counted(folders, made_up_key):
    with Agents("agent-count", max_usd=1) as agents:
        model = stand_in_for_the_model(agents, COUNTING, limit=1_000_000)
        answer = say_hello(agents, folders, max_turns=5)
        calls = docker("logs", model).stderr.count("call")
        # What another Teruji finds if this one is killed now
        assert outlived("agent-count").counted() == agents.counted() == {agents.models["fixer"]: 0.012}
    assert (answer.data, answer.problem, answer.usd, calls) == ({"summary": "hello"}, "", 0.012, 2)
    assert outlived("agent-count") is None


def test_the_key_container_refuses_calls_when_the_money_is_used_up(folders, made_up_key):
    with Agents("agent-limit", max_usd=0.006) as agents:
        model = stand_in_for_the_model(agents, COUNTING, limit=6_000)
        answer = say_hello(agents, folders, max_turns=5)
        calls = docker("logs", model).stderr.count("call")
    assert (answer.data, answer.usd, answer.capped, calls) == (None, 0.006, True, 1)
