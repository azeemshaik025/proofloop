import json
import subprocess
import sys
import threading
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from teruji.kit import Local
from teruji.kit.proxy import RACE, STEP, Proxy, falsify
from teruji.kit.race import race
from teruji.kit.steps import STEPS


class App(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    tables: dict = {}

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/drop":
            self.close_connection = True
            return
        if self.path == "/leak":
            App.tables["posts"] = App.tables.get("posts", 0) + 1
        answers = {
            "/echo": (
                201,
                json.dumps({"got": body.decode(), "auth": self.headers.get("Authorization")}).encode(),
            ),
            "/text": (200, b"\xff not json"),
            "/empty": (204, b""),
            "/leak": (422, b'{"errors": {}}'),
            "/clean": (404, b""),
            "/host": (200, self.headers.get("Host", "").encode()),
        }
        status, out = answers[self.path]
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("ETag", '"abc"')
        if status != 204:
            self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_CONNECT(self):  # as the gate of the kit answers
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    # Python's own 5 are fewer than a race sends at the same moment, and macOS then resets one of them
    request_queue_size = 128


@pytest.fixture
def port():
    App.tables = {}
    server = Server(("127.0.0.1", 0), App)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()


@pytest.fixture
def app(port):
    return lambda: HTTPConnection("127.0.0.1", port, timeout=5)


def post(proxy, path, body=None, **headers):
    conn = HTTPConnection(urlsplit(proxy.url).netloc, timeout=5)
    conn.request("POST", path, body, headers)
    answer = conn.getresponse()
    return answer.status, answer.read()


def test_forwards_and_records(app):
    with Proxy(app) as proxy:
        status, body = post(proxy, "/echo", '{"a": 1}', Authorization="Token abc", **{STEP: "proof"})
    assert (status, json.loads(body)) == (201, {"got": '{"a": 1}', "auth": "Token abc"})
    record = proxy.records[0]
    assert (record["step"], record["sent"], record["status"]) == ("proof", {"a": 1}, 201)


def test_answers_that_are_not_json(app):
    with Proxy(app) as proxy:
        assert post(proxy, "/text") == (200, b"\xff not json")
        assert post(proxy, "/empty") == (204, b"")
        assert post(proxy, "/drop")[0] == 502
    assert [r["status"] for r in proxy.records] == [200, 204, 502]
    assert "error" in proxy.records[2]


def test_flags_a_rejected_request_that_wrote_a_row(app):
    with Proxy(app, fingerprint=lambda: {t: str(n) for t, n in App.tables.items()}) as proxy:
        post(proxy, "/clean")
        post(proxy, "/leak")
        post(proxy, "/leak", **{RACE: "1"})
    assert [r["changed"] for r in proxy.records] == [[], ["posts"], []]


def test_falsifies_only_the_named_step(app):
    with Proxy(app, tamper=("proof", "status")) as proxy:
        assert post(proxy, "/echo", **{STEP: "setup"})[0] == 201
        assert post(proxy, "/echo", **{STEP: "proof"})[0] == 404
        assert post(proxy, "/clean", **{STEP: "proof"})[0] == 200
    with Proxy(app, tamper=("proof", "body")) as proxy:
        assert json.loads(post(proxy, "/echo", "x", **{STEP: "proof"})[1]) == {
            "got": "x falsified",
            "auth": "falsified",
        }


def test_the_one_who_writes_tests_is_told_the_name_that_the_app_is_called_by():
    assert f"`http://{Local(1, 'kit-1-app-ab12cd34', 3000, 5).name}`" in STEPS


def test_a_falsified_body_comes_with_falsified_headers_and_can_still_be_read(app):
    with Proxy(app, tamper=("proof", "body")) as proxy:
        conn = HTTPConnection(urlsplit(proxy.url).netloc, timeout=5)
        conn.request("POST", "/echo", "x", {STEP: "proof"})
        answer = conn.getresponse()
        assert (answer.getheader("ETag"), answer.getheader("Content-Type")) == ('"abc" falsified', "application/json")
        assert json.loads(answer.read())["got"] == "x falsified"
        conn.request("POST", "/echo", "x", {STEP: "setup"})
        assert conn.getresponse().getheader("ETag") == '"abc"'


@pytest.mark.parametrize(("listens", "name"), [(3000, b"localhost:3000"), (80, b"localhost")])
def test_the_app_is_called_as_on_a_persons_own_computer(port, listens, name):
    with Proxy(lambda: Local(port, "kit-1-app-ab12cd34", listens, 5)) as proxy:
        assert post(proxy, "/host") == (200, name)


def test_falsify_changes_every_value():
    assert falsify({"a": [1, 2], "b": [], "c": False, "d": None, "e": {}}) == {
        "a": [3],
        "b": ["falsified"],
        "c": True,
        "d": "falsified",
        "e": {"falsified": "falsified"},
    }
    assert falsify({}) == {"falsified": "falsified"}


def test_race_does_not_send_more_than_a_computer_can():
    assert "at most 100 in all" in STEPS
    with pytest.raises(ValueError, match="at most 100 requests, and this step asks for 101"):
        race("http://127.0.0.1:1", "x", {"n": 101, "requests": [{"method": "GET", "path": "/"}]})


def test_race_reads_no_plan_that_its_aliases_make_far_larger():
    plan = f"a: &a {'x' * 1000}\nrequests: [{{method: POST, path: /, body: [{'*a, ' * 2000}]}}]"
    run = [sys.executable, "-m", "teruji.kit.race"]
    done = subprocess.run(run, input=plan, env={"TERUJI_URL": "http://127.0.0.1:1"}, capture_output=True, text=True)
    assert done.returncode and "its aliases stand for more than 1,000,000 characters" in done.stderr


def test_race_sends_every_copy(app):
    with Proxy(app) as proxy:
        got = race(proxy.url, "proof", {"n": 6, "requests": [{"method": "POST", "path": "/echo", "body": {"a": 1}}]})
    assert got["statuses"] == [201] * 6
    assert all(r["race"] and r["step"] == "proof" for r in proxy.records)
