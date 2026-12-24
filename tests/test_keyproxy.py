import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

import pytest

from teruji.agent import keyproxy


@pytest.fixture
def proxy(tmp_path, monkeypatch):
    """The key proxy on this computer, with a made-up key. `post` calls it, `passed_on` is what left for the model."""
    passed_on = []

    class Model:
        status = 200

        def __init__(self, host, timeout):
            self.pieces = [b'{"ok": true}', b""]

        def request(self, method, path, body, headers):
            passed_on.append(headers)

        def getresponse(self):
            return self

        def getheaders(self):
            return [("Content-Type", "application/json")]

        def read1(self, size):
            return self.pieces.pop(0)

        def close(self):
            pass

    (tmp_path / "key").write_text("sk-ant-made-up\n")
    monkeypatch.setattr(keyproxy, "KEY", tmp_path / "key")
    monkeypatch.setattr(keyproxy, "HTTPSConnection", Model)
    monkeypatch.setenv("TERUJI_SECRET", "of-this-run")
    server = ThreadingHTTPServer(("127.0.0.1", 0), keyproxy.KeyProxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def post(path, **headers):
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        try:
            conn.request("POST", path, "{}", headers)
            answer = conn.getresponse()
            return answer.status, answer.read()
        finally:
            conn.close()

    yield post, passed_on
    server.shutdown()
    server.server_close()


def test_a_call_with_the_secret_is_passed_on_with_the_key(proxy):
    post, passed_on = proxy
    assert post("/v1/messages?beta=true", **{"x-api-key": "of-this-run"}) == (200, b'{"ok": true}')
    assert [headers["x-api-key"] for headers in passed_on] == ["sk-ant-made-up"]


@pytest.mark.parametrize("headers", [{}, {"x-api-key": ""}, {"x-api-key": "of-another-run"}, {"x-api-key": "é"}])
def test_a_call_without_the_secret_is_refused(proxy, headers):
    post, passed_on = proxy
    assert post("/v1/messages", **headers) == (403, b"")
    assert passed_on == []


def test_an_empty_secret_lets_nobody_in(proxy, monkeypatch):
    post, passed_on = proxy
    monkeypatch.setenv("TERUJI_SECRET", "")
    assert [post("/v1/messages", **headers)[0] for headers in ({}, {"x-api-key": ""})] == [403, 403]
    assert passed_on == []


def test_another_path_is_refused_with_the_secret_too(proxy):
    post, passed_on = proxy
    assert post("/v1/files", **{"x-api-key": "of-this-run"}) == (403, b"")
    assert passed_on == []
