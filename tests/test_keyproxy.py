import json
import threading
from http.client import HTTPConnection, IncompleteRead
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from teruji.agent import keyproxy

ASKED = json.dumps({"model": "claude-opus-5-6", "max_tokens": 1000})
# The numbers of a real first call of a fixer: 2 * 4 + 4461 * 5 + 16 * 20 millionths of a dollar
USAGE = {
    "input_tokens": 2,
    "cache_creation_input_tokens": 4461,
    "cache_read_input_tokens": 0,
    "cache_creation": {"ephemeral_5m_input_tokens": 4461, "ephemeral_1h_input_tokens": 0},
    "output_tokens": 16,
    "service_tier": "standard",
    "inference_geo": "global",
    "speed": "standard",
}
ANSWER = json.dumps({"type": "message", "model": "claude-opus-5-6", "stop_reason": "end_turn", "usage": USAGE}).encode()


def stream(*events: dict) -> bytes:
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


START = {"type": "message_start", "message": {"model": "claude-opus-5-6", "usage": {**USAGE, "output_tokens": 1}}}
DELTA = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": 'the "usage" of a word'}}
SO_FAR = {"type": "message_delta", "delta": {"stop_reason": None}, "usage": {"output_tokens": 9}}
END = {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 16}}


@pytest.fixture
def proxy(tmp_path, monkeypatch, capsys):
    """The key proxy on this computer, with a made-up key and 1 dollar to spend.

    `post` calls it, `passed_on` is what left for the model, `model` is what the model answers, and `said` is what
    the proxy wrote down for Teruji.
    """
    passed_on, model = [], SimpleNamespace(status=200, pieces=[b'{"ok": true}'])

    class Model:
        def __init__(self, host, timeout):
            self.status, self.pieces = model.status, [*model.pieces, b""]

        def request(self, method, path, body, headers):
            passed_on.append(headers)

        def getresponse(self):
            return self

        def getheaders(self):
            return [("Content-Type", "application/json")]

        def read1(self, size):
            if isinstance(piece := self.pieces.pop(0), Exception):
                raise piece
            return piece

        def close(self):
            pass

    (tmp_path / "key").write_text("sk-ant-made-up\n")
    monkeypatch.setattr(keyproxy, "KEY", tmp_path / "key")
    monkeypatch.setattr(keyproxy, "HTTPSConnection", Model)
    monkeypatch.setattr(keyproxy, "spent", 0)
    monkeypatch.setenv("TERUJI_SECRET", "of-this-run")
    monkeypatch.setenv("TERUJI_LIMIT", "1000000")
    server = ThreadingHTTPServer(("127.0.0.1", 0), keyproxy.KeyProxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def post(path="/v1/messages", key="of-this-run:fixer-1", body=ASKED):
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        try:
            conn.request("POST", path, body, {} if key is None else {"x-api-key": key})
            answer = conn.getresponse()
            return answer.status, answer.read()
        finally:
            conn.close()

    def said():
        return [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    yield SimpleNamespace(post=post, passed_on=passed_on, model=model, said=said)
    server.shutdown()
    server.server_close()


def test_a_call_with_the_secret_is_passed_on_with_the_key(proxy):
    assert proxy.post("/v1/messages?beta=true") == (200, b'{"ok": true}')
    assert [headers["x-api-key"] for headers in proxy.passed_on] == ["sk-ant-made-up"]


@pytest.mark.parametrize("key", [None, "", "of-another-run", "of-another-run:fixer-1", "of-this-run-and-more", "é"])
def test_a_call_without_the_secret_is_refused(proxy, key):
    assert proxy.post(key=key) == (403, b"")
    assert proxy.passed_on == []


def test_an_empty_secret_lets_nobody_in(proxy, monkeypatch):
    monkeypatch.setenv("TERUJI_SECRET", "")
    assert [proxy.post(key=key)[0] for key in (None, "", ":fixer-1")] == [403, 403, 403]
    assert proxy.passed_on == []


def test_another_path_is_refused_with_the_secret_too(proxy):
    assert proxy.post("/v1/files") == (403, b"")
    assert proxy.passed_on == []


def test_a_wrong_key_is_told_with_a_status_after_which_the_agents_program_does_not_try_again(proxy):
    proxy.model.status, proxy.model.pieces = 401, [b"invalid x-api-key"]
    assert proxy.post() == (403, b"invalid x-api-key")


@pytest.mark.parametrize(
    "pieces",
    [
        [ANSWER],
        [stream(START, DELTA, SO_FAR, END, {"type": "message_stop"})],
        # A stream comes in pieces that end anywhere
        [stream(START, DELTA)[:90], stream(START, DELTA)[90:] + stream(END)[:40], stream(END)[40:]],
    ],
)
def test_an_answer_is_counted_for_the_agent_that_asked(proxy, pieces):
    proxy.model.pieces = pieces
    assert proxy.post() == (200, b"".join(pieces))
    assert proxy.said() == [{"caller": "fixer-1", "millionths": 2 * 4 + 4461 * 5 + 16 * 20}]


def check(usage: dict, millionths: float, model: str = "claude-opus-5-6") -> None:
    assert keyproxy.cost(model, usage) == millionths, (model, usage)


def test_what_each_kind_of_token_costs():
    check({"input_tokens": 1_000_000}, 4_000_000)
    check({"output_tokens": 1_000_000}, 20_000_000)
    check({"cache_read_input_tokens": 1_000_000}, 200_000)
    five, hour = {"ephemeral_5m_input_tokens": 1_000_000}, {"ephemeral_1h_input_tokens": 1_000_000}
    check({"cache_creation_input_tokens": 1_000_000, "cache_creation": five}, 5_000_000)
    check({"cache_creation_input_tokens": 1_000_000, "cache_creation": hour}, 8_000_000)
    check({"cache_creation_input_tokens": 1_000_000}, 8_000_000)  # not said for how long: the dearer one
    check({"input_tokens": 1_000_000, "output_tokens": 1_000_000, "speed": "fast"}, 48_000_000)
    check({"input_tokens": 1_000_000, "inference_geo": "us"}, 4_400_000)
    check({"cache_read_input_tokens": 1}, 1)  # a fifth of a millionth, rounded up


def test_what_each_model_costs():
    usage = {"input_tokens": 1_000_000, "output_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000}
    check(usage, 8_000_000 + 40_000_000 + 200_000, "claude-fable-5-2")
    check(usage, 5_000_000 + 25_000_000 + 500_000, "claude-opus-5")
    check(usage, 2_000_000 + 10_000_000 + 100_000, "claude-sonnet-5-6")
    check(usage, 1_000_000 + 5_000_000 + 100_000, "claude-haiku-4-5-20251001")
    # Claude Haiku 5.5 costs five times as much when the prompt is over 100,000 tokens
    check({"input_tokens": 100_000, "output_tokens": 1_000_000}, 10_000 + 500_000, "claude-haiku-5-5")
    check({"input_tokens": 60_000, "cache_read_input_tokens": 40_001}, 30_000 + 2_001, "claude-haiku-5-5")
    # A model that is not in the list counts as the dearest one, also when its name starts like a known one
    for unknown in ("claude-opus-5-7", "claude-next-1", ""):
        check(usage, 10_000_000 + 50_000_000 + 1_000_000, unknown)


@pytest.mark.parametrize("came", [stream(START, DELTA), stream(START, DELTA, SO_FAR)])
def test_a_call_that_breaks_off_counts_with_all_the_output_it_was_allowed(proxy, came):
    proxy.model.pieces = [came, ConnectionResetError()]
    with pytest.raises(IncompleteRead):  # the agent's answer breaks off too
        proxy.post()
    assert proxy.said() == [{"caller": "fixer-1", "millionths": 2 * 4 + 4461 * 5 + 1000 * 20}]


# Nothing is known of such a call but what was asked: its 48 bytes count as tokens that are written to the cache for
# an hour, it wrote all it was allowed, and it ran in the US: (48 * 2 * 4 + 1000 * 20) * 1.1, rounded up
UNREAD = 22_423


@pytest.mark.parametrize("came", [[], [stream(START)[:60]], [ANSWER[:40]]])
def test_a_call_that_breaks_off_before_the_model_said_how_much_it_read_counts_every_byte_that_was_asked(proxy, came):
    proxy.model.pieces = [*came, ConnectionResetError()]
    with pytest.raises(IncompleteRead):
        proxy.post()
    assert proxy.said() == [{"caller": "fixer-1", "millionths": UNREAD}]


def test_a_call_that_was_not_read_costs_what_it_asked_for():
    asked = {"model": "claude-opus-5-6", "max_tokens": 1000}
    assert keyproxy.counted(asked, b"", 100) == 22_880  # (100 * 2 * 4 + 1000 * 20) * 1.1
    assert keyproxy.counted(asked | {"inference_geo": "global"}, b"", 100) == 20_800
    assert keyproxy.counted(asked | {"inference_geo": None}, b"", 100) == 22_880
    assert keyproxy.counted(asked | {"speed": "fast"}, b"", 100) == 45_760


@pytest.mark.parametrize(
    "answer",
    [
        json.dumps({"type": "message", "stop_reason": "end_turn", "usage": [2, 16]}).encode(),
        json.dumps({"type": "message", "stop_reason": "end_turn", "usage": {**USAGE, "input_tokens": "2"}}).encode(),
        stream(START, {"type": "message_delta", "delta": "end_turn", "usage": {"output_tokens": 16}}),
    ],
)
def test_an_answer_in_a_shape_that_is_not_known_counts_like_a_call_that_never_got_one(proxy, answer):
    proxy.model.pieces = [answer]
    assert proxy.post() == (200, answer)
    assert proxy.said() == [{"caller": "fixer-1", "millionths": UNREAD}]


@pytest.mark.parametrize(
    "body",
    [
        "",
        "no json",
        "[]",
        '{"max_tokens": 1000}',
        '{"model": ["claude-opus-5-6"], "max_tokens": 1000}',
        '{"model": "claude-opus-5-6", "max_tokens": "1000"}',
        '{"model": "claude-opus-5-6", "max_tokens": true}',
    ],
)
def test_a_call_that_does_not_say_what_it_can_cost_does_not_reach_the_model(proxy, body):
    status, text = proxy.post(body=body)
    assert (status, json.loads(text)["error"]["type"]) == (400, "invalid_request_error")
    assert proxy.passed_on == [] and proxy.said() == []
    assert proxy.post("/v1/messages/count_tokens", body=body)[0] == 200  # nothing is counted there


@pytest.mark.parametrize(
    "status, path", [(400, "/v1/messages"), (529, "/v1/messages"), (200, "/v1/messages/count_tokens")]
)
def test_what_the_model_does_not_charge_for_is_not_counted(proxy, status, path):
    proxy.model.status, proxy.model.pieces = status, [ANSWER]
    assert proxy.post(path) == (status, ANSWER)
    assert proxy.said() == []


def test_calls_are_refused_once_the_money_is_used_up(proxy, monkeypatch):
    monkeypatch.setenv("TERUJI_LIMIT", str(2 * 22633))
    proxy.model.pieces = [ANSWER]
    assert [proxy.post()[0], proxy.post(key="of-this-run:fixer-2")[0]] == [200, 200]
    status, text = proxy.post(key="of-this-run:fixer-2")
    assert (status, json.loads(text)["error"]["type"]) == (400, "invalid_request_error")
    assert proxy.post("/v1/messages/count_tokens")[0] == 400
    assert len(proxy.passed_on) == 2
    assert proxy.said() == [
        {"caller": "fixer-1", "millionths": 22633},
        {"caller": "fixer-2", "millionths": 22633},
        {"caller": "fixer-2", "refused": True},
        {"caller": "fixer-1", "refused": True},
    ]
