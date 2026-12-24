"""Called by a scenario as `race`. Reads {"n": 8, "requests": [...]} and sends them all at the same moment."""

import json
import os
import sys
import threading
from http.client import HTTPConnection
from urllib.parse import urlsplit

from teruji.kit.proxy import RACE, STEP, decode
from teruji.pack import load_yaml

MOST = 100  # requests at the same moment. The proxy has two connections for each, and a Mac lets it open 256


def race(url: str, step: str, plan: dict) -> dict:
    n = int(plan.get("n", 1))
    if n * len(plan["requests"]) > MOST:
        raise ValueError(f"race sends at most {MOST} requests, and this step asks for {n * len(plan['requests'])}")
    jobs = [r for r in plan["requests"] for _ in range(n)]
    ready = threading.Barrier(len(jobs))
    answers: list = [None] * len(jobs)

    def send(i: int, job: dict) -> None:
        conn = HTTPConnection(urlsplit(url).netloc, timeout=30)
        headers = {"Content-Type": "application/json", **(job.get("headers") or {}), RACE: "1", STEP: step}
        if job.get("token"):
            headers["Authorization"] = f"Token {job['token']}"
        body = json.dumps(job["body"]) if "body" in job else None
        try:
            conn.connect()
            ready.wait(timeout=30)
            conn.request(job["method"], job["path"], body, headers)
            answer = conn.getresponse()
            answers[i] = {"status": answer.status, "body": decode(answer.read())}
        except Exception as exc:
            ready.abort()
            answers[i] = {"status": 0, "body": f"{type(exc).__name__}: {exc}"}
        finally:
            conn.close()

    threads = [threading.Thread(target=send, args=job) for job in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return {"statuses": [a["status"] for a in answers], "bodies": [a["body"] for a in answers]}


if __name__ == "__main__":
    plan = load_yaml(sys.stdin.read())
    print(json.dumps(race(os.environ["TERUJI_URL"], os.environ.get("TERUJI_STEP", ""), plan)))
