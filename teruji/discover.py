"""Turns what Schemathesis finds into proposed scenarios. A person decides which rule each one belongs to."""

import json
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from teruji.check import WORKERS
from teruji.kit import TOOLS, Kit, SetupError
from teruji.kit.proxy import Proxy
from teruji.pack import Pack, Scenario

CHECKS = {
    "not_a_server_error": ("does not answer with a server error", "current.res.status < 500"),
    "status_code_conformance": ("answers with a documented status", "current.res.status < 500"),
    "content_type_conformance": ("answers with the documented content type", "current.res.status < 500"),
    "response_schema_conformance": ("answers as documented", "current.res.status < 500"),
    "negative_data_rejection": ("rejects a request that breaks its schema", "current.res.status >= 400"),
}
TOKEN = re.compile(r"\{\{ *steps\.(\w+)\.res\.body\.([\w.]+) *\}\}")
SECONDS = 600


def login(pack: Pack) -> tuple[str, str] | None:
    """The first header in the pack that holds the token of a login step, such as `Authorization: Token {{ ... }}`."""
    for scenario in pack.scenarios:
        for step in yaml.safe_load(scenario.path.read_text())["steps"].values():
            for methods in (step.get("req") or {}).values():
                for request in methods.values():
                    for name, value in (request.get("headers") or {}).items():
                        found = TOKEN.search(str(value))
                        if found and found[1] in (pack.app.get("prelude") or {}):
                            return name, value
    return None


def token(pack: Pack, value: str, url: str) -> str:
    """`value` with the token that its login step returns."""
    name, path = TOKEN.search(value).groups()
    ((route, methods),) = pack.app["prelude"][name]["req"].items()
    ((method, request),) = methods.items()
    ((media, body),) = request["body"].items()
    conn = HTTPConnection(urlsplit(url).netloc, timeout=30)
    conn.request(method.upper(), route, json.dumps(body), {"Content-Type": media})
    found = json.loads(conn.getresponse().read())
    conn.close()
    for key in path.split("."):
        found = found[key]
    return TOKEN.sub(lambda _: found, value)


def propose(interactions: list[dict], header: tuple[str, str] | None) -> dict[str, dict]:
    """The shortest failing request for each operation and check, as a scenario."""
    best: dict[tuple, tuple] = {}
    for item in interactions:
        request, url = item["request"], urlsplit(item["request"]["uri"])
        sent = (request.get("body") or {}).get("string") or ""
        for check in item["checks"]:
            if check["status"] == "FAILURE" and check["name"] in CHECKS:
                key = (request["method"], url.path, check["name"])
                size = len(request["uri"]) + len(sent)
                if key not in best or size < best[key][0]:
                    best[key] = (size, request, url, sent)
    found = {}
    for (method, path, check), (_, request, url, sent) in sorted(best.items(), key=lambda x: x[0]):
        title, test = CHECKS[check]
        step: dict = {"body": None}
        if sent:
            media = (request["headers"].get("Content-Type") or ["application/json"])[0]
            try:
                step["body"] = {media: json.loads(sent)}
            except ValueError:
                step["body"] = {"text/plain": sent}
        if header and header[0] in request["headers"]:
            step["headers"] = {header[0]: header[1]}
        name = re.sub(r"[^a-z0-9]+", "-", f"{method} {path} {check}".lower()).strip("-")
        target = url.path + (f"?{url.query}" if url.query else "")
        found[name] = {
            "desc": f"{method} {path} {title}",
            "labels": ["CHOOSE-A-RULE"],
            "steps": {"proof": {"req": {target: {method.lower(): step}}, "test": test}},
        }
    return found


def discover(
    kit: Kit, pack: Pack, src: Path, work: Path, seed: int, examples: int
) -> tuple[list[str], list[str]]:  # fmt: skip
    """Writes proposals to the pack's `discovered` folder.

    Returns those that fail on their own, and those that need earlier requests.
    """
    program = shutil.which("schemathesis") or str(TOOLS.parent / "schemathesis/bin/schemathesis")
    work, out = work.resolve(), pack.dir / "discovered"
    build, header, record = kit.build(src, "discover"), login(pack), work / "requests.yml"
    for folder in (work, out):
        folder.mkdir(parents=True, exist_ok=True)
    with kit.fresh(build) as (_, app), Proxy(lambda: kit.connect(app)) as proxy:
        command = [
            program, "run", str(pack.dir / pack.app["openapi"]), "--url", proxy.url, "--seed", str(seed),
            "-n", str(examples), "--checks", ",".join(CHECKS), "--phases", "examples,coverage,fuzzing",
            "--report", "vcr", "--report-vcr-path", str(record), "--output-sanitize", "false",
        ]  # fmt: skip
        if header:
            command += ["-H", f"{header[0]}: {token(pack, header[1], proxy.url)}"]
        try:
            done = subprocess.run(
                command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=SECONDS, cwd=work
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SetupError(f"schemathesis: {exc}") from None
    if done.returncode not in (0, 1) or not record.exists():
        raise SetupError(f"schemathesis: {(done.stderr or done.stdout)[-1000:]}")
    proposals = propose(yaml.load(record.read_text(), Loader=yaml.CSafeLoader)["http_interactions"] or [], header)
    scenarios = []
    for name, data in proposals.items():
        path = out / f"{name}.yml"
        path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
        scenarios.append(Scenario(name, "", path, hidden=False))
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda s: kit.run(s, build), scenarios))
    for scenario, result in zip(scenarios, results, strict=True):
        if result.passed:
            scenario.path.unlink()
    pairs = list(zip(proposals.values(), scenarios, results, strict=True))
    return [str(s.path) for _, s, r in pairs if not r.passed], [d["desc"] for d, _, r in pairs if r.passed]
