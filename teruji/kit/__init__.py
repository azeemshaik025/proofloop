import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException
from itertools import pairwise
from pathlib import Path

import psycopg
import yaml

from teruji.kit.compare import differences
from teruji.kit.proxy import STEP, Proxy
from teruji.loop import STOP, BadBuild
from teruji.pack import Pack, PackError, Scenario, spec_problems, step_problems
from teruji.store import alive

POSTGRES = "postgres:17-alpine"
PYTHON = "python:3.13-slim"
TOOLS = Path(__file__).parents[2] / ".cache/bin"
CACHE = Path.home() / ".cache/teruji"  # in the home folder, because Colima shares no other with containers
FIRST_BUILD_SECONDS = 1800  # it loads all that the app needs from the internet
START_SECONDS = 60
SCENARIO_SECONDS = 60
ANSWER_SECONDS = 30  # for one request
CRASH_PATTERNS = ["Traceback (most recent call last)", "Internal Server Error"]
DATABASES = {"postgresql"}
SERVICES: set[str] = set()  # what else can run next to an app


def contained(memory: str = "512m") -> list[str]:
    limits = ["--memory", memory, "--pids-limit", "256"]
    return [*limits, "--cap-drop", "ALL", "--security-opt", "no-new-privileges"]


class SetupError(Exception):
    """Docker, PostgreSQL or runn is not working. Says nothing about the app."""


class TooSlow(SetupError):
    """A command of Docker that was stopped after its time. `printed` is what it said until then."""

    def __init__(self, what: str, seconds: float, printed: str) -> None:
        self.late, self.printed = f"did not end within {seconds:g} seconds", printed
        super().__init__(f"{what} {self.late}")


class AppWontStart(BadBuild):
    def __init__(self, stage: str, log: str, said: str = "") -> None:
        self.stage, self.log = stage, log
        said, last = said or f"The `{stage}` command of the app failed", log.strip()[-2000:]
        super().__init__(f"{said}. Its output:\n{last}" if last else f"{said}. It printed nothing")


@dataclass(frozen=True)
class Build:
    image: str
    template: str


@dataclass
class Result:
    failures: list[dict] = field(default_factory=list)
    seconds: float = 0
    evidence: str = ""

    @property
    def passed(self) -> bool:
        return not self.failures

    @property
    def late(self) -> bool:
        """Whether an answer did not come in time, which can also be the fault of a busy computer."""
        return any(f["validator"] == "time" for f in self.failures)

    def traffic(self) -> list[dict]:
        return json.loads((Path(self.evidence) / "traffic.json").read_text())


def docker(
    *args: str, check: bool = True, timeout: float = 600, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    """`env` holds variables for the command itself. `-e NAME` gives one to a container without showing its value."""
    try:
        # Before a build Docker asks git about the folder, and git starts the programs that a repository's settings
        # name. Ordinary files of a project make its copy look like a repository
        own = os.environ | (env or {}) | {"BUILDX_GIT_INFO": "0", "BUILDX_GIT_LABELS": "0"}
        done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, env=own)
    except subprocess.TimeoutExpired as exc:
        # Not its own words: they are the whole command, with the values that the app runs with
        what = f"docker {args[0]} {dict(pairwise(args)).get('--name', '')}".strip()
        printed = b"".join(filter(None, (exc.stdout, exc.stderr))).decode(errors="replace")
        raise TooSlow(what, timeout, printed) from None
    except OSError as exc:
        raise SetupError(f"docker {args[0]}: {exc}") from None
    if check and done.returncode:
        raise SetupError(f"docker {args[0]}: {done.stderr.strip()[-1000:]}")
    return done


def remove(name: str) -> None:
    """Every container, network and image that carries this name as its label."""
    label = f"label=teruji={name}"
    if ids := docker("ps", "-aq", "--filter", label).stdout.split():
        docker("rm", "-f", "-v", *ids)
    if ids := docker("network", "ls", "-q", "--filter", label).stdout.split():
        docker("network", "rm", *ids)
    if ids := docker("images", "-q", "--filter", label).stdout.split():
        docker("rmi", "-f", *set(ids), check=False)


def owner() -> str:
    """Of what this process starts in Docker. The computer's name is in it, because containers count processes anew."""
    return f"{platform.node()}/{os.getpid()}"


def sweep() -> None:
    """Removes what a Teruji on this computer left in Docker when it was killed, such as with a closed chat."""
    shown = '{{.Label "teruji"}} {{.Label "teruji.owner"}}'
    for line in docker("network", "ls", "--filter", "label=teruji.owner", "--format", shown).stdout.splitlines():
        name, _, by = line.partition(" ")
        computer, _, pid = by.rpartition("/")
        if computer == platform.node() and not alive(int(pid)):
            remove(name)


def runbook(scenario: Path, app: dict, url: str, dsn: str, openapi: str | None) -> dict:
    """The scenario with its runners, the login steps it uses, and step names in the request headers."""
    text = scenario.read_text()
    book = yaml.safe_load(text)
    prelude = {k: v for k, v in (app.get("prelude") or {}).items() if re.search(rf"\b{re.escape(k)}\b", text)}
    steps = json.loads(json.dumps({**prelude, **book["steps"]}))
    if found := [p for name, step in steps.items() for p in step_problems(name, step)]:
        raise PackError(f"{scenario.name}: {'; '.join(found)}")
    for name, step in steps.items():
        for methods in (step.get("req") or {}).values():
            for method, request in methods.items():
                # runn takes the quotes off a value that starts and ends with one, as an ETag does. Not when a
                # space follows, and it does not send the space
                given = (request.get("headers") or {}).items()
                kept = {k: f"{v} " if isinstance(v, str) and v.endswith(('"', "'", "}}")) else v for k, v in given}
                request["headers"] = {**kept, STEP: name}
                if request.get("body") is None and method.lower() in ("post", "put", "patch"):
                    request["body"] = {"text/plain": ""}  # runn wants a media type even for no body
        if "exec" in step:
            # runn would start bash, and not every computer has one in the only folder that `_runn` lets it search
            step["exec"] |= {"command": f"TERUJI_STEP={name} race", "shell": "sh"}
    # runn runs on this computer, so a redirect that it follows is this computer calling whatever the app names
    http = {"endpoint": url, "skipValidateRequest": True, "notFollowRedirect": True}
    http |= {"openapi3": openapi} if openapi else {}
    return {
        "desc": book["desc"],
        "runners": {"req": http, "db": dsn},
        **({"vars": book["vars"]} if "vars" in book else {}),
        "steps": steps,
    }


class Local(HTTPConnection):
    """Reaches the app through the gate, and calls it by the name that it has for a person who runs it on their
    own computer. An app that is told its own address would not know the name of its container."""

    def __init__(self, gate: int, app: str, port: int, timeout: float) -> None:
        super().__init__("127.0.0.1", gate, timeout=timeout)
        self.set_tunnel(app, port)
        self.name = "localhost" if port == 80 else f"localhost:{port}"

    def putrequest(self, method: str, url: str, skip_host: bool = False, skip_accept_encoding: bool = False) -> None:
        super().putrequest(method, url, skip_host=True, skip_accept_encoding=skip_accept_encoding)
        if not skip_host:
            self.putheader("Host", self.name)


class Kit:
    def __init__(self, pack: Pack, run_id: str, out: Path, runn: str = "runn") -> None:
        self.pack, self.app, self.out = pack, pack.app, Path(out).resolve()
        if found := spec_problems(pack.dir / str(self.app.get("openapi"))):
            raise PackError("; ".join(found))
        self.crash_patterns = self.app.get("crash_patterns", CRASH_PATTERNS)
        self.name = f"teruji-{run_id}"
        self.password, self.root_password = secrets.token_hex(12), secrets.token_hex(12)
        found = shutil.which(runn, path=os.pathsep.join([os.environ["PATH"], str(TOOLS), str(CACHE / "bin")]))
        if not found:
            raise SetupError(f"{runn} is not installed")
        self.runn = str(Path(found).resolve())
        self.lock = threading.Lock()
        self.turns, self.busy, self.single = threading.Condition(), 0, 0
        self.hangs: set[tuple] = set()  # what was late also when it ran alone
        self.started = False  # whether a build of this app has started once
        sweep()
        self.close()
        try:
            labels = ["--label", f"teruji={self.name}", "--label", f"teruji.owner={owner()}"]
            docker("network", "create", "--internal", *labels, self.name)
            self.db_port = self._service(
                "db", 5432, "--tmpfs", "/var/lib/postgresql/data",
                "-e", f"POSTGRES_PASSWORD={self.root_password}", POSTGRES,
                *(x for s in ("fsync=off", "synchronous_commit=off", "full_page_writes=off", "max_connections=300")
                  for x in ("-c", s)),
            )  # fmt: skip
            gateway = (Path(__file__).parent / "gateway.py").read_text()
            self.gate_port = self._service("gate", 8888, PYTHON, "python", "-c", gateway, self.name)
            self._wait_for_database()
            self.sql(f"create role app login password '{self.password}'")
            self.bin = self.out / "bin"
            self.bin.mkdir(parents=True, exist_ok=True)
            helper = self.bin / "race"
            # -P, because it starts in the folder of a run, and Python would load a yaml.py from there
            helper.write_text(f'#!/bin/sh\nexec "{sys.executable}" -P -m teruji.kit.race\n')
            helper.chmod(0o755)
        except BaseException:  # also Ctrl-C: nothing else would remove what has started by now
            self.close()
            raise

    def _service(self, name: str, port: int, *args: str) -> int:
        full = f"{self.name}-{name}"
        docker("run", "-d", "--name", full, "--label", f"teruji={self.name}", "-p", f"127.0.0.1::{port}", *args)
        docker("network", "connect", self.name, full)
        return int(docker("port", full, str(port)).stdout.split()[0].rsplit(":", 1)[1])

    def _wait_for_database(self) -> None:
        for _ in range(300):
            try:
                # The image starts a temporary server first. Only the real one listens on TCP.
                self.sql("select 1")
                return
            except SetupError:
                time.sleep(0.1)
        raise SetupError("PostgreSQL did not start")

    def dsn(self, database: str, user: str = "app") -> str:
        password = self.password if user == "app" else self.root_password
        return f"postgresql://{user}:{password}@127.0.0.1:{self.db_port}/{database}"

    def sql(self, statement: str) -> None:
        try:
            with psycopg.connect(self.dsn("postgres", "postgres"), autocommit=True, connect_timeout=10) as db:
                db.execute(statement)
        except psycopg.Error as exc:
            raise SetupError(f"PostgreSQL: {exc}") from None

    def close(self) -> None:
        remove(self.name)

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _env(self, database: str) -> list[str]:
        own = {"user": "app", "password": self.password, "host": f"{self.name}-db", "port": "5432", "name": database}
        own["url"] = "postgresql://{user}:{password}@{host}:{port}/{name}".format(**own)

        def filled(value) -> str:
            return re.sub(rf"\{{db_({'|'.join(own)})\}}", lambda m: own[m[1]], str(value))

        return [x for k, v in self.app["env"].items() for x in ("-e", f"{k}={filled(v)}")]

    def _start(self, name: str, build: Build, database: str, *extra: str) -> list[str]:
        labels = ["--name", name, "--label", f"teruji={self.name}", "--network", self.name]
        return ["run", *extra, *labels, *contained(self.app.get("memory", "512m")), *self._env(database), build.image]

    def build(self, src: Path, version: str) -> Build:
        build = Build(f"{self.name}:{version}", f"tpl_{version}")
        own = self.pack.dir / "Dockerfile"  # written for a project that has none
        file = ["-f", str(own)] if own.is_file() else []
        label = ["--label", f"teruji={self.name}"]
        limit = {} if self.started else {"timeout": FIRST_BUILD_SECONDS}
        done = self._step("build", "build", "-q", *file, *label, "-t", build.image, str(src), **limit)
        if done.returncode:
            raise AppWontStart("build", done.stderr, "Docker could not build the image of the app")
        self.sql(f'drop database if exists "{build.template}" with (force)')
        self.sql(f'create database "{build.template}" owner app')
        for stage in ("migrate", "seed"):
            if command := self.app.get(stage):
                name = f"{self.name}-{stage}-{secrets.token_hex(4)}"
                done = self._step(stage, *self._start(name, build, build.template, "--rm"), "sh", "-c", command)
                if done.returncode:
                    self.check_setup()
                    raise AppWontStart(stage, done.stdout + done.stderr)
        if not self.started:  # an app that cannot start says so here, once, and not in every test at the same time
            with self.fresh(build):
                self.started = True
        return build

    def _step(self, stage: str, *command: str, **limit: float) -> subprocess.CompletedProcess:
        """Runs code of the project. That it never ends is the fault of the project, and a fix can bring it."""
        try:
            return docker(*command, check=False, **limit)
        except TooSlow as exc:
            if name := dict(pairwise(command)).get("--name"):
                docker("rm", "-f", name, check=False)  # the container goes on after the command that started it
            self.check_setup()
            raise AppWontStart(stage, exc.printed, f"The `{stage}` step of the app {exc.late}") from None

    def drop(self, build: Build) -> None:
        docker("rmi", "-f", build.image, check=False)
        self.sql(f'drop database if exists "{build.template}" with (force)')

    def copy_evidence(self, evidence: str, dest: Path) -> None:
        dest.mkdir(parents=True)
        for name in ("failures.json", "traffic.json", "app.log", "tables.json"):
            if (Path(evidence) / name).exists():
                shutil.copy(Path(evidence) / name, dest / name)

    def describe(self, evidence: str) -> str:
        """The failures and the last few requests of a failed run, short enough for a prompt."""
        folder = Path(evidence)
        out = [f"- {f['validator']}: {f['message'][:1500]}" for f in json.loads((folder / "failures.json").read_text())]
        out.append("\nThe last requests:")
        for r in json.loads((folder / "traffic.json").read_text())[-6:]:
            sent = f" {json.dumps(r['sent'])[:800]}" if r["sent"] is not None else ""
            out.append(f"- {r['method']} {r['path']}{sent} -> {r['status']} {json.dumps(r['body'])[:800]}")
        log = (folder / "app.log").read_text()
        if crash := next((p for p in self.crash_patterns if p in log), None):
            out.append("\nFrom the log:\n" + log[log.rindex(crash) :][:3000])
        return "\n".join(out)

    def differences(self, old: str, new: str) -> list[str]:
        return differences(*(json.loads((Path(e) / "traffic.json").read_text()) for e in (old, new)))

    def check_setup(self) -> None:
        self.sql("select 1")
        for name in ("db", "gate"):
            if not self._running(f"{self.name}-{name}"):
                raise SetupError(f"the {name} container stopped")

    def _running(self, name: str) -> bool:
        return docker("inspect", "-f", "{{.State.Running}}", name, check=False).stdout.strip() == "true"

    def connect(self, app: str, timeout: float | None = None) -> HTTPConnection:
        return Local(self.gate_port, app, self.app["port"], timeout or ANSWER_SECONDS)

    def _wait_until_healthy(self, app: str) -> None:
        deadline = time.monotonic() + START_SECONDS
        asked = f"GET {self.app['health']} on port {self.app['port']}"
        said = f"The app did not answer {asked} within {START_SECONDS} seconds"
        while time.monotonic() < deadline:
            conn = self.connect(app, timeout=5)
            try:
                conn.request("GET", self.app["health"])
                if (status := conn.getresponse().status) < 500:
                    return
                said = (
                    f"For {START_SECONDS} seconds the app answered {asked} with {status}. "
                    "Teruji waits for a status below 500"
                )
            except (OSError, HTTPException):
                pass
            finally:
                conn.close()
            if not self._running(app):
                said = f"The app ended before it answered {asked}"
                break
            time.sleep(0.05)
        self.check_setup()
        logs = docker("logs", app, check=False)
        raise AppWontStart("start", logs.stdout + logs.stderr, said)

    def run(self, scenario: Scenario, build: Build, tamper: tuple[str, str] | None = None) -> Result:
        """One scenario on a fresh database and a fresh app process."""
        with self._turn():
            result = self._once(scenario, build, tamper)
        this = (scenario.id, build.image, tamper)
        if self._unsure(result, this):
            with self._turn(alone=True):
                if self._unsure(result, this):
                    result = self._once(scenario, build, tamper)
                    if result.late:
                        self.hangs.add(this)
        return result

    def _unsure(self, result: Result, this: tuple) -> bool:
        """Whether a test may be late only because others ran beside it. If 5 were late alone too, it is the app."""
        return result.late and this not in self.hangs and len(self.hangs) < 5 and not STOP.is_set()

    @contextmanager
    def _turn(self, alone: bool = False):
        """Runs go side by side. One that goes alone waits for them, and holds back the next ones."""
        with self.turns:
            self.single += alone
            self.turns.wait_for(lambda: not (self.busy if alone else self.single))
            self.busy += 1
        try:
            yield
        finally:
            with self.turns:
                self.busy, self.single = self.busy - 1, self.single - alone
                self.turns.notify_all()

    def _once(self, scenario: Scenario, build: Build, tamper: tuple[str, str] | None) -> Result:
        started = time.monotonic()
        with self.fresh(build) as (database, app):
            out = self.out / f"{scenario.id}-{app[-8:]}"
            out.mkdir(parents=True)
            result = self._play(scenario, database, app, out, tamper)
        result.seconds, result.evidence = round(time.monotonic() - started, 2), str(out)
        return result

    def snapshot(self, build: Build) -> dict[str, str]:
        """Table hashes of a fresh database after the app has started on it."""
        with self.fresh(build) as (database, _), psycopg.connect(self.dsn(database)) as db:
            return dict(db.execute(self._hash_query(db)).fetchall())

    @contextmanager
    def fresh(self, build: Build):
        """The app on a new copy of the database, as (database, container)."""
        key = secrets.token_hex(4)
        database, app = f"run_{key}", f"{self.name}-app-{key}"
        self.sql(f'create database "{database}" template "{build.template}" owner app')
        try:
            docker(*self._start(app, build, database, "-d"))
            self._wait_until_healthy(app)
            yield database, app
        finally:
            docker("rm", "-f", "-v", app, check=False)
            try:
                self.sql(f'drop database if exists "{database}" with (force)')
            except SetupError:
                pass  # the next check_setup reports it

    def _play(self, scenario: Scenario, database: str, app: str, out: Path, tamper) -> Result:
        openapi = None if tamper else "openapi.yml"
        with psycopg.connect(self.dsn(database), autocommit=True) as db:
            lock = threading.Lock()
            hashes = self._hash_query(db)

            def fingerprint() -> dict[str, str]:
                try:
                    with lock:
                        return dict(db.execute(hashes).fetchall())
                except psycopg.Error:
                    return {}  # check_setup reports a dead database

            with Proxy(lambda: self.connect(app), fingerprint, tamper) as proxy:
                book = runbook(scenario.path, self.app, proxy.url, self.dsn(database) + "?sslmode=disable", openapi)
                # JSON, because runn's YAML reader does not know every escape that PyYAML writes
                (out / "book.yml").write_text(json.dumps(book, ensure_ascii=False))
                if openapi:
                    shutil.copy(self.pack.dir / self.app["openapi"], out / openapi)
                failures = self._runn(out, proxy.url)
            if any(not r.get("reached", True) for r in proxy.records) and self._running(app):
                raise SetupError("the app is running but could not be reached")
            logs = docker("logs", "--tail", "400", app, check=False)
            log = logs.stdout + logs.stderr
            late = [r for r in proxy.records if r.get("error", "").startswith("TimeoutError")]
            if late:  # then runn has judged a 502 that the proxy made up
                waited = f"gave no answer in {ANSWER_SECONDS} seconds"
                failures = [{"validator": "time", "message": f"{r['method']} {r['path']} {waited}"} for r in late]
            if not tamper:
                failures += self._crashes([r for r in proxy.records if r not in late], log, app)
                failures += [
                    {"validator": "side effects", "message": f"{r['method']} {r['path']} was rejected with "
                     f"{r['status']} but changed {', '.join(r['changed'])}"}
                    for r in proxy.records if r["changed"]
                ]  # fmt: skip
            if failures:
                self.check_setup()
                (out / "app.log").write_text(log)
                (out / "tables.json").write_text(json.dumps(self._tables(db), indent=1, default=str))
                (out / "failures.json").write_text(json.dumps(failures, indent=1))
            (out / "traffic.json").write_text(json.dumps(proxy.records, indent=1))
        for name in ("book.yml", "openapi.yml"):
            (out / name).unlink(missing_ok=True)
        return Result(failures)

    def _runn(self, out: Path, url: str) -> list[dict]:
        # Nothing of the person's environment, because a test can read every variable that runn has.
        # So `PATH` names no folder of theirs: where `race` is, seen from `out`, and where `sh` is.
        env = {"PATH": f"{os.path.relpath(self.bin, out)}{os.pathsep}/bin", "TERUJI_URL": url}
        try:
            done = subprocess.run(
                [self.runn, "run", "book.yml", "--format", "json", "--scopes", "run:exec"],
                cwd=out, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=SCENARIO_SECONDS,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            return [{"validator": "time", "message": f"no result after {SCENARIO_SECONDS} seconds"}]
        except OSError as exc:
            raise SetupError(f"runn: {exc}") from None
        if done.returncode == 0:
            return []
        try:
            steps = [s for r in json.loads(done.stdout)["results"] for s in r.get("steps") or []]
        except (ValueError, KeyError):
            raise SetupError(f"runn: {(done.stderr or done.stdout).strip()[-1000:]}") from None
        failed = [(s["key"], s["error"]["message"]) for s in steps if s.get("error")]
        if not failed:
            raise SetupError(f"runn failed without naming a step: {done.stdout[-1000:]}")
        return [
            {
                "validator": "api spec" if "openapi3 validation error" in message else "scenario",
                "step": step,
                "message": message.split("-----START HTTP REQUEST-----")[0].strip()[:4000],
            }
            for step, message in failed
        ]

    def _crashes(self, records: list[dict], log: str, app: str) -> list[dict]:
        found = [f"{r['method']} {r['path']} returned {r['status']}" for r in records if r["status"] >= 500]
        found += [f"the log has `{p}`" for p in self.crash_patterns if p in log]
        if not self._running(app):
            found.append("the app process exited")
        return [{"validator": "crash", "message": m} for m in found]

    def _hash_query(self, db: psycopg.Connection) -> str:
        skip = set(self.app.get("ignore_tables") or [])
        names = [t for (t,) in db.execute("select tablename from pg_tables where schemaname = 'public' order by 1")]
        return " union all ".join(
            f"select '{t}', md5(coalesce(string_agg(x::text, chr(10) order by x::text), '')) from \"{t}\" x"
            for t in names if t not in skip
        ) or "select '', '' where false"  # fmt: skip

    def _tables(self, db: psycopg.Connection) -> dict[str, list]:
        names = [t for (t,) in db.execute("select tablename from pg_tables where schemaname = 'public' order by 1")]
        rows = {t: db.execute(f'select to_jsonb(x) from "{t}" x limit 50').fetchall() for t in names}
        return {t: [r[0] for r in found] for t, found in rows.items() if found}
