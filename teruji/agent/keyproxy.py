"""Runs in its own container. The only thing an agent can reach: it adds the key, passes on model calls and counts
what they cost. Once the run's money is used up it refuses them."""

import hmac
import json
import math
import os
import threading
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "api.anthropic.com"
KEY = Path("/key")
ALLOWED = {"/v1/messages", "/v1/messages/count_tokens"}
DROP = {"host", "x-api-key", "authorization", "connection", "transfer-encoding", "content-length", "accept-encoding"}
# Dollars for a million tokens of input and of output, and what a read from the cache costs as a share of input.
# From https://platform.claude.com/docs/en/about-claude/pricing on 24 December 2026
PRICES = {
    "claude-fable-5-2": (8, 40, 0.025),
    "claude-mythos-5-2": (8, 40, 0.025),
    "claude-fable-5-1": (10, 50, 0.025),
    "claude-mythos-5-1": (10, 50, 0.025),
    "claude-fable-5": (10, 50, 0.1),
    "claude-mythos-5": (10, 50, 0.1),
    "claude-opus-5-6": (4, 20, 0.05),
    "claude-opus-5-5": (4, 20, 0.05),
    "claude-opus-5": (5, 25, 0.1),
    "claude-opus-4-8": (5, 25, 0.1),
    "claude-opus-4-7": (5, 25, 0.1),
    "claude-opus-4-6": (5, 25, 0.1),
    "claude-opus-4-5": (5, 25, 0.1),
    "claude-sonnet-5-6": (2, 10, 0.05),
    "claude-sonnet-5-5": (2, 10, 0.05),
    "claude-sonnet-5": (2, 10, 0.1),
    "claude-sonnet-4-6": (3, 15, 0.1),
    "claude-haiku-5-5": (0.1, 0.5, 0.1),
    "claude-haiku-4-5": (1, 5, 0.1),
}
DEAREST = max(PRICES.values())  # for a model that is not in the list
USED_UP = b'{"type": "error", "error": {"type": "invalid_request_error", "message": "Teruji: the money is used up"}}'
UNPRICED = b'{"type": "error", "error": {"type": "invalid_request_error", "message": "Teruji: no model or max_tokens"}}'
spent, lock = 0, threading.Lock()  # in millionths of a dollar, like every cost here


def known(model: str) -> str:
    """The name in the price list for a model id, which can end in a date."""
    return next((m for m in PRICES if model == m or model.startswith(f"{m}-20")), "")


def cost(model: str, usage: dict) -> int:
    """What the tokens of one answer cost, rounded up."""
    name = known(model)
    into, out, read = PRICES.get(name, DEAREST)
    fresh, reads = usage.get("input_tokens", 0), usage.get("cache_read_input_tokens", 0)
    written = usage.get("cache_creation_input_tokens", 0)
    # What is not listed as kept for five minutes is kept for an hour, which costs more
    five = (usage.get("cache_creation") or {}).get("ephemeral_5m_input_tokens", 0)
    total = into * (fresh + 1.25 * five + 2 * (written - five) + read * reads) + out * usage.get("output_tokens", 0)
    if name == "claude-haiku-5-5" and fresh + written + reads > 100_000:
        total *= 5
    total *= 2 if usage.get("speed") == "fast" else 1
    total *= 1.1 if usage.get("inference_geo") == "us" else 1
    return math.ceil(round(total, 6))


def readable(body: bytes) -> dict | None:
    """What an agent asks for, if it names its model and the most that the model may write: a call that breaks off
    is counted from these two."""
    try:
        asked = json.loads(body)
        return asked if isinstance(asked["model"], str) and type(asked["max_tokens"]) is int else None
    except (ValueError, TypeError, KeyError, RecursionError):
        return None


def counted(asked: dict, answer: bytes, size: int) -> int:
    """What a call cost. `answer` is one JSON text, or the events of a stream, and `size` the bytes that were asked.

    If it broke off before the model said how much it wrote, the call counts with all the output it was allowed.
    If the model did not say how much it read either, every byte that was asked counts as a token at the dearest
    price for input: text has fewer tokens than bytes.
    """
    texts = [answer] if answer.startswith(b"{") else [t[5:] for t in answer.split(b"\n") if t.startswith(b"data:")]
    model, usage, whole = asked["model"], {}, False
    for text in texts:
        if b'"usage"' not in text:
            continue
        try:
            event = json.loads(text)
        except ValueError:  # the end of an answer that broke off
            continue
        if event.get("type") in ("message_start", "message_delta", "message"):
            message = event.get("message", event)
            model = message.get("model", model)
            usage.update({k: v for k, v in (message.get("usage") or {}).items() if v is not None})
            whole = bool((event.get("delta") or message).get("stop_reason"))
    if "input_tokens" not in usage:
        where = asked.get("inference_geo") or "us"  # not said: the person's workspace decides, so the dearer one
        usage, whole = {"cache_creation_input_tokens": size, "speed": asked.get("speed"), "inference_geo": where}, False
    if not whole:
        usage["output_tokens"] = asked["max_tokens"]
    return cost(model, usage)


def say(**line) -> None:
    """Teruji reads these lines with `docker logs`."""
    with lock:
        print(json.dumps(line), flush=True)


class KeyProxy(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        global spent
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        # Only the agents of this run have the secret. They send it where the key goes, with their name behind it
        sent, _, caller = self.headers.get("x-api-key", "").partition(":")
        secret, path = os.environ["TERUJI_SECRET"], self.path.split("?")[0]
        if not (secret and hmac.compare_digest(sent.encode(), secret.encode())) or path not in ALLOWED:
            return self.refuse()
        if spent >= int(os.environ["TERUJI_LIMIT"]):
            say(caller=caller, refused=True)
            return self.refuse(400, USED_UP)  # the agent's program tries again after 401, not after 400
        asked = readable(body) if path == "/v1/messages" else {}
        if asked is None:
            return self.refuse(400, UNPRICED)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in DROP}
        headers["x-api-key"] = KEY.read_text().strip()
        far, status, pieces, broken = HTTPSConnection(HOST, timeout=600), 0, [], False
        try:
            far.request("POST", self.path, body, headers)
            answer = far.getresponse()
            status = answer.status
            # The agent's program tries again for 3 minutes after 401, and a wrong key stays wrong
            self.send_response_only(403 if status == 401 else status)
            for name, value in answer.getheaders():
                if name.lower() not in DROP:
                    self.send_header(name, value)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            while piece := answer.read1(65536):
                pieces.append(piece)
                self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
                self.wfile.flush()
        except OSError:
            broken = self.close_connection = True
        finally:
            far.close()
            if status == 200 and path == "/v1/messages":
                try:
                    price = counted(asked, b"".join(pieces), len(body))
                except Exception:  # an answer in a shape that is not known here counts like one that never came
                    price = counted(asked, b"", len(body))
                say(caller=caller, millionths=price)
                with lock:
                    spent += price
        if not broken:  # after the cost is written down, so an agent is not over before Teruji can read it
            self.wfile.write(b"0\r\n\r\n")

    def refuse(self, status: int = 403, text: bytes = b""):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text)

    do_GET = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_CONNECT = refuse

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), KeyProxy).serve_forever()
