"""Sits between runn and the app: records traffic, watches the database, can falsify one step's response."""

import json
import threading
from collections.abc import Callable
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STEP = "X-Teruji-Step"
RACE = "X-Teruji-Race"
HOP = {"connection", "keep-alive", "transfer-encoding", "content-length", "host", STEP.lower(), RACE.lower()}
# These say how to read the body. With a false one, every test that reads the body would seem to notice
READ = {"content-type", "content-encoding"}


def decode(raw: bytes):
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return raw.decode("utf-8", "replace")


def falsify(value):
    """Change every value while keeping its type. An empty list or object gets a value, so that a test which
    expects nothing in it can notice."""
    match value:
        case bool():
            return not value
        case int() | float():
            return value + 1
        case str():
            return value + " falsified"
        case list():
            return [falsify(v) for v in value[1:]] if value else ["falsified"]
        case dict():
            return {k: falsify(v) for k, v in value.items()} or {"falsified": "falsified"}
    return "falsified"


class Proxy:
    def __init__(
        self,
        connect: Callable[[], HTTPConnection],
        fingerprint: Callable[[], dict[str, str]] | None = None,
        tamper: tuple[str, str] | None = None,
    ) -> None:
        self.connect, self.fingerprint, self.tamper = connect, fingerprint, tamper
        self.records: list[dict] = []
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def __getattr__(self, name: str):
                if name.startswith("do_"):
                    return lambda: outer.forward(self)
                raise AttributeError(name)

            def log_message(self, *args) -> None:
                pass

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            request_queue_size = 128

        self.server = Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()

    def forward(self, request: BaseHTTPRequestHandler) -> None:
        step, raced = request.headers.get(STEP), RACE in request.headers
        sent = request.rfile.read(int(request.headers.get("Content-Length") or 0))
        watch = self.fingerprint if self.fingerprint and not raced else None
        before = watch() if watch else {}
        conn, reached = self.connect(), False
        try:
            conn.connect()
            reached = True
            headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP}
            conn.request(request.command, request.path, sent or None, headers)
            answer = conn.getresponse()
            status, body, replied = answer.status, answer.read(), answer.getheaders()
            error = None
        except (OSError, HTTPException) as exc:
            error = f"{type(exc).__name__}: {exc}"
            status, body, replied = (
                502,
                json.dumps({"proxy": error}).encode(),
                [("Content-Type", "application/json")],
            )
        finally:
            conn.close()
        after = watch() if watch and 400 <= status < 500 else before
        record = {
            "step": step,
            "race": raced,
            "method": request.command,
            "path": request.path,
            "token": (request.headers.get("Authorization") or "")[-12:] or None,
            "sent": decode(sent),
            "status": status,
            "body": decode(body),
            "changed": sorted(t for t in before | after if before.get(t) != after.get(t)),
        }
        if error:
            record |= {"error": error, "reached": reached}
        with self.lock:
            self.records.append(record)
        if self.tamper and self.tamper[0] == step:
            if self.tamper[1] == "status":
                status = 200 if status >= 400 else 404
            else:
                body = json.dumps(falsify(decode(body))).encode()
                replied = [(name, value if name.lower() in READ else falsify(value)) for name, value in replied]
        try:
            request.send_response_only(status)
            for name, value in replied:
                if name.lower() not in HOP:
                    request.send_header(name, value)
            if status != 204:
                request.send_header("Content-Length", str(len(body)))
            request.end_headers()
            if status != 204 and request.command != "HEAD":
                request.wfile.write(body)
        except OSError:
            request.close_connection = True
