"""Runs in its own container. The only thing an agent can reach: it adds the key and passes on model calls."""

from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "api.anthropic.com"
ALLOWED = {"/v1/messages", "/v1/messages/count_tokens"}
DROP = {"host", "x-api-key", "authorization", "connection", "transfer-encoding", "content-length", "accept-encoding"}


class KeyProxy(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.split("?")[0] not in ALLOWED:
            return self.refuse()
        headers = {k: v for k, v in self.headers.items() if k.lower() not in DROP}
        headers["x-api-key"] = Path("/key").read_text().strip()
        far = HTTPSConnection(HOST, timeout=600)
        try:
            far.request("POST", self.path, body, headers)
            answer = far.getresponse()
            self.send_response_only(answer.status)
            for name, value in answer.getheaders():
                if name.lower() not in DROP:
                    self.send_header(name, value)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            while piece := answer.read1(65536):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.close_connection = True
        finally:
            far.close()

    def refuse(self):
        self.send_response(403)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_CONNECT = refuse

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), KeyProxy).serve_forever()
