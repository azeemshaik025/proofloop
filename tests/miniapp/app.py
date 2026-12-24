"""A small app that misbehaves on request, for testing the kit."""

import json
import os
import socket
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg


def sql(statement, *args):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as db:
        done = db.execute(statement, args)
        return done.fetchall() if done.description else done.rowcount


class App(BaseHTTPRequestHandler):
    def answer(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        match self.path:
            case "/health":
                return 200, {"ok": True}
            case "/notes":
                text = json.loads(body)["text"]
                if not text:
                    return 422, {"error": "blank"}
                return 201, {"id": sql("insert into notes (text) values (%s) returning id", text)[0][0], "text": text}
            case "/leaky":
                sql("insert into notes (text) values ('left behind')")
                return 422, {"error": "blank"}
            case "/claim":
                free = sql("select count(*) from notes where text = 'claimed'")[0][0] == 0
                time.sleep(0.05)
                if free:
                    sql("insert into notes (text) values ('claimed')")
                return (200, {"ok": True}) if free else (409, {"error": "taken"})
            case "/slow":
                time.sleep(3)
                return 200, {"ok": True}
            case "/off-spec":
                return 200, {"id": "seven"}
            case "/crash":
                return 500, {"error": "crash"}
            case "/hidden-crash":
                print("Traceback (most recent call last)", file=sys.stderr, flush=True)
                return 200, {"ok": True}
            case "/exit":
                os._exit(3)
            case "/away":
                return 302, {"to": "/health"}
            case "/host":
                return 200, {"host": self.headers.get("Host")}
            case "/etag":
                return 200, {"got": self.headers.get("If-Match")}
            case "/nothing":
                return 200, {}
            case "/outside":
                try:
                    socket.create_connection(("1.1.1.1", 443), timeout=2)
                    return 200, {"ok": True}
                except OSError:
                    return 200, {"ok": False}
        return 404, {"error": "not found"}

    def do_GET(self):
        status, body = self.answer()
        out = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        if status == 302:
            self.send_header("Location", body["to"])
        if self.path == "/etag":
            self.send_header("ETag", '"abc"')
        self.end_headers()
        self.wfile.write(out)

    do_POST = do_GET

    def log_message(self, *args):
        pass


if sys.argv[1:] == ["migrate"]:
    sql("create table notes (id serial primary key, text text not null)")
else:
    ThreadingHTTPServer(("0.0.0.0", 9000), App).serve_forever()
