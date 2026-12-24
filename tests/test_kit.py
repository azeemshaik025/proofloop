import json
import os
import platform
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
import yaml

from teruji.check import falsifiable
from teruji.kit import PYTHON, AppWontStart, Kit, SetupError, docker, remove
from teruji.loop import Loop
from teruji.pack import Pack
from teruji.store import Store, database

pytestmark = pytest.mark.docker
MINIAPP = Path(__file__).parent / "miniapp"
OK = {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}


def operation(schema, *others):
    answer = {"description": "x", "content": {"application/json": {"schema": schema}}}
    return {"responses": {"200": answer, **{s: {"description": "x"} for s in others}}}


OPENAPI = {
    "openapi": "3.1.0",
    "info": {"title": "Mini", "version": "1"},
    "paths": {
        "/notes": {"post": operation({}, "201", "422")},
        "/leaky": {"post": operation({}, "422")},
        "/claim": {"post": operation(OK, "409")},
        "/off-spec": {"get": operation({"type": "object", "properties": {"id": {"type": "integer"}}})},
        "/away": {"get": operation(OK, "302")},
        **{p: {"get": operation(OK, "500")} for p in ("/crash", "/hidden-crash", "/exit", "/outside", "/health")},
        **{p: {"get": operation({})} for p in ("/host", "/etag", "/nothing", "/slow")},
    },
}


def get(path, test="current.res.status == 200"):
    return {"req": {path: {"get": {"body": None}}}, "test": test}


def post(path, body, test):
    return {"req": {path: {"post": {"body": {"application/json": body}}}}, "test": test}


CLAIM = {"command": "race", "stdin": yaml.safe_dump({"n": 4, "requests": [{"method": "POST", "path": "/claim"}]})}
STEPS = {
    "good": {
        "note": post("/notes", {"text": "hi"}, "current.res.status == 201"),
        "row": {"db": {"query": "select text from notes"}, "test": 'current.rows[0].text == "hi"'},
        "proof": post("/notes", {"text": ""}, "current.res.status == 422"),
    },
    "wrong": {"proof": post("/notes", {"text": "hi"}, 'current.res.body.text == "bye"')},
    "off-spec": {"proof": get("/off-spec")},
    "leaky": {"proof": post("/leaky", {}, "current.res.status == 422")},
    "crash": {"proof": get("/crash", "current.res.status == 500")},
    "hidden-crash": {"proof": get("/hidden-crash")},
    "exit": {"proof": get("/exit", "current.res.status == 502")},
    "slow": {"proof": get("/slow")},
    "claim": {"proof": {"exec": CLAIM, "test": "count(fromJSON(current.stdout).statuses, {# == 200}) == 1"}},
    "no-body": {"proof": {"req": {"/leaky": {"post": {"body": None}}}, "test": "current.res.status == 422"}},
    "outside": {"proof": get("/outside", "current.res.body.ok == false")},
    "away": {"proof": get("/away", "current.res.status == 302")},
    "env": {"proof": post("/notes", {"text": "{{ env.LEAK }}"}, "current.res.status == 422")},
    "quotes": {
        "first": get("/etag"),
        "proof": {
            "req": {"/etag": {"get": {"body": None, "headers": {"If-Match": "{{ steps.first.res.headers.Etag[0] }}"}}}},
            "test": "current.res.body.got == '\"abc\"'",
        },
    },
    "host": {"proof": get("/host", 'current.res.body.host == "localhost:9000"')},
    "empty": {"proof": get("/nothing", "current.res.status == 200 && len(current.res.body) == 0")},
    "empty-unread": {"proof": get("/nothing")},
    "header": {"proof": get("/etag", "current.res.status == 200 && current.res.headers.Etag[0] == '\"abc\"'")},
    "blind": {"proof": get("/health", "current.res.status < 500")},
    "status-only": {"proof": get("/health")},
}


@pytest.fixture(scope="module")
def pack(tmp_path_factory):
    folder = tmp_path_factory.mktemp("pack")
    (folder / "scenarios").mkdir()
    (folder / "openapi.yml").write_text(json.dumps(OPENAPI))
    (folder / "rules.yaml").write_text("rule: {source: x, quote: y}")
    (folder / "app.yaml").write_text(
        "{port: 9000, health: /health, migrate: python app.py migrate, openapi: openapi.yml, source: [app.py],"
        ' env: {DATABASE_URL: "{db_url}"}}'
    )
    for name, steps in STEPS.items():
        path = folder / f"scenarios/{name}.yml"
        path.write_text(yaml.safe_dump({"desc": name, "labels": ["rule"], "steps": steps}, sort_keys=False))
    return Pack(folder)


@pytest.fixture(scope="module")
def kit(pack, tmp_path_factory):
    with Kit(pack, f"kit-{os.getpid()}", tmp_path_factory.mktemp("out")) as kit:
        yield kit


@pytest.fixture(scope="module")
def build(kit):
    return kit.build(MINIAPP, "v1")


def play(kit, build, name):
    return kit.run(next(s for s in kit.pack.scenarios if s.id == name), build)


def test_a_passing_scenario_starts_clean_each_time(kit, build):
    for _ in range(2):
        result = play(kit, build, "good")
        assert result.failures == []
    assert [r["status"] for r in result.traffic()] == [201, 422]


@pytest.mark.parametrize(
    ("name", "validator", "message"),
    [
        ("wrong", "scenario", '"hi"'),
        ("off-spec", "api spec", "failed to validate schema"),
        ("leaky", "side effects", "changed notes"),
        ("crash", "crash", "returned 500"),
        ("hidden-crash", "crash", "Traceback"),
        ("exit", "crash", "the app process exited"),
        ("claim", "scenario", "count("),
    ],
)
def test_each_validator_catches_its_failure(kit, build, name, validator, message):
    result = play(kit, build, name)
    assert any(f["validator"] == validator and message in f["message"] for f in result.failures), result.failures
    assert (Path(result.evidence) / "app.log").exists()


def test_an_answer_that_is_late_every_time_counts(kit, build, monkeypatch):
    assert play(kit, build, "slow").passed
    monkeypatch.setattr("teruji.kit.ANSWER_SECONDS", 1)
    result = play(kit, build, "slow")
    assert result.failures == [{"validator": "time", "message": "GET /slow gave no answer in 1 seconds"}]
    assert len(kit.hangs) == 1


def test_a_post_without_a_body_is_sent(kit, build):
    result = play(kit, build, "no-body")
    assert [f["validator"] for f in result.failures] == ["side effects"], result.failures
    assert [(r["method"], r["sent"]) for r in result.traffic()] == [("POST", None)]


def test_the_app_cannot_reach_the_internet(kit, build):
    assert play(kit, build, "outside").failures == []


def test_a_redirect_is_not_followed(kit, build):
    assert play(kit, build, "away").failures == []


def test_a_header_value_arrives_with_its_quotes(kit, build):
    assert play(kit, build, "quotes").failures == []


def test_the_app_is_called_as_on_a_persons_own_computer(kit, build):
    assert play(kit, build, "host").failures == []


@pytest.mark.parametrize(
    ("name", "unnoticed"),
    [
        # A proof that the right answer is empty, and a proof that reads a header
        ("empty", []),
        ("header", []),
        # These notice nothing, or only the status
        ("blind", [("proof", "body"), ("proof", "status")]),
        ("status-only", [("proof", "body")]),
        ("empty-unread", [("proof", "body")]),
    ],
)
def test_what_a_scenario_does_not_notice(kit, build, name, unnoticed):
    scenario = next(s for s in kit.pack.scenarios if s.id == name)
    clean = kit.run(scenario, build)
    assert clean.failures == []
    assert [how for how in falsifiable(clean) if kit.run(scenario, build, tamper=how).passed] == unnoticed


def test_a_scenario_cannot_read_the_persons_variables(kit, build, monkeypatch):
    monkeypatch.setenv("LEAK", "from the shell")
    assert play(kit, build, "env").failures == []


def test_race_loads_no_file_from_the_folder_of_the_run(kit, build, monkeypatch, tmp_path):
    runn, loaded = kit._runn, tmp_path / "loaded"

    def with_a_file(out, url):
        (out / "yaml.py").write_text(f"open({str(loaded)!r}, 'w').close()")
        return runn(out, url)

    monkeypatch.setattr(kit, "_runn", with_a_file)
    (found,) = play(kit, build, "claim").failures
    assert not loaded.exists() and "# => 200" in found["message"]  # `race` ran, and the app let two in at once


SERVES = 'ThreadingHTTPServer(("0.0.0.0", 9000), App).serve_forever()'


def broken(tmp_path, old, new, file="app.py"):
    """A copy of the app with one change."""
    src = shutil.copytree(MINIAPP, tmp_path / "src")
    code = (src / file).read_text()
    assert old in code
    (src / file).write_text(code.replace(old, new))
    return src


def left(name):
    """What is in Docker under a kit's name."""
    found = (["ps", "-aq"], ["network", "ls", "-q"], ["images", "-q"])
    return "".join(docker(*command, "--filter", f"label=teruji=teruji-{name}").stdout for command in found)


@pytest.mark.parametrize(
    ("file", "old", "new", "stage", "said"),
    [
        ("app.py", "create table notes", "create tabel notes", "migrate", "The `migrate` command of the app failed."),
        ("app.py", "import json", "import jsonn", "migrate", "The `migrate` command of the app failed."),
        ("app.py", '"0.0.0.0", 9000', '"0.0.0.0", "x"', "start", "The app ended before it answered GET /health"),
        ("Dockerfile", "WORKDIR /app", "RUN exit 7", "build", "Docker could not build the image of the app."),
    ],
)
def test_an_app_that_does_not_start(kit, tmp_path, file, old, new, stage, said):
    with pytest.raises(AppWontStart) as caught:
        play(kit, kit.build(broken(tmp_path, old, new, file), f"bad{abs(hash(old)) % 1000}"), "good")
    assert caught.value.stage == stage and str(caught.value).startswith(said) and "Its output:\n" in str(caught.value)


def test_an_app_that_cannot_start_is_found_at_the_first_build_and_not_in_every_test(pack, tmp_path, monkeypatch):
    monkeypatch.setattr("teruji.kit.START_SECONDS", 3)
    silent = broken(tmp_path, SERVES, "time.sleep(600)")
    with Kit(pack, f"first-{os.getpid()}", tmp_path / "out") as kit:
        with pytest.raises(AppWontStart) as caught:
            kit.build(silent, "v1")
        said = "The app did not answer GET /health on port 9000 within 3 seconds. It printed nothing"
        assert (str(caught.value), caught.value.stage) == (said, "start")
        sick = broken(tmp_path / "sick", 'return 200, {"ok": True}', 'return 503, {"ok": False}')
        said = "For 3 seconds the app answered GET /health on port 9000 with 503. Teruji waits for a status below 500."
        with pytest.raises(AppWontStart, match=f"^{re.escape(said)} "):
            kit.build(sick, "v0")
        kit.build(MINIAPP, "v2")
        kit.build(silent, "v3")  # a later build is a fix that is tried, and its tests say whether it starts


def test_a_start_that_is_stopped_leaves_nothing_behind(pack, tmp_path, monkeypatch):
    def stopped(self):
        assert left("kit-cut")
        raise KeyboardInterrupt

    monkeypatch.setattr(Kit, "_wait_for_database", stopped)
    with pytest.raises(KeyboardInterrupt):
        Kit(pack, "kit-cut", tmp_path)
    assert left("kit-cut") == ""


def test_what_a_killed_teruji_left_is_removed_when_the_next_one_starts(pack, tmp_path):
    def network(name, pid=None):
        owner = ["--label", f"teruji.owner={platform.node()}/{pid}"] if pid else []
        docker("network", "create", "--internal", "--label", f"teruji=teruji-{name}", *owner, f"teruji-{name}")

    killed = subprocess.Popen(["sleep", "600"])  # stands for a Teruji that works
    try:
        network("kit-left", killed.pid)
        network("kit-left-agents", killed.pid)
        about = ["--label", "teruji=teruji-kit-left", "--network", "teruji-kit-left"]
        docker("run", "-d", "--name", "teruji-kit-left-db", *about, PYTHON, "sleep", "600")
        network("kit-mine", os.getpid())
        Kit(pack, "kit-early", tmp_path / "early").close()
        assert left("kit-left") and left("kit-left-agents")  # its Teruji still works
        killed.kill()
        killed.wait()
        Kit(pack, "kit-next", tmp_path / "next").close()
        assert left("kit-left") == left("kit-left-agents") == ""
        assert left("kit-mine")
    finally:
        killed.kill()
        for name in ("kit-left", "kit-left-agents", "kit-mine"):
            remove(f"teruji-{name}")


def test_a_killed_run_keeps_its_results_takes_its_containers_with_it_and_goes_on_later(repo, pack, tmp_path, databases):
    repo.set_branch("main", repo.commit("main", MINIAPP, "The app"))
    folder = shutil.copytree(pack.dir, tmp_path / "pack")
    for path in (folder / "scenarios").iterdir():
        if path.stem != "good":
            path.unlink()
    Pack(folder).lock()
    state = tmp_path / "state"
    script = (
        "import pathlib, sys\nfrom teruji import cli, store\n"
        f"store.DATABASES = pathlib.Path({str(databases)!r})\nsys.exit(cli.main())"
    )
    teruji = [sys.executable, "-c", script, "--state", str(state), "run"]

    def results():
        try:
            with closing(sqlite3.connect(f"file:{database(state)}?mode=ro", uri=True)) as db:
                return db.execute("select count(*) from results").fetchone()[0]
        except sqlite3.OperationalError:  # the run has not made it yet
            return 0

    run = subprocess.Popen(
        [*teruji, "--pack", str(folder), "--repo", str(repo.path), "--no-fix", "--passes", "500"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        deadline = time.monotonic() + 300
        while not results():
            assert run.poll() is None and time.monotonic() < deadline, run.communicate()
            time.sleep(0.2)
        run.send_signal(signal.SIGTERM)
        out, err = run.communicate(timeout=120)
    finally:
        run.kill()
    run_id = out.split()[1]
    again = f"teruji --state {state} run --resume {run_id}"
    assert run.returncode == 143 and "Traceback" not in err, err
    assert f"Outcome: interrupted. {results()} runs of 1 tests" in out and f"To continue, use `{again}`." in out
    assert left(run_id) == ""
    done = subprocess.run([*teruji, "--resume", run_id, "--passes", "2"], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0 and "Outcome: settled." in done.stdout, done.stderr
    assert left(run_id) == ""


def test_a_project_without_a_dockerfile_uses_the_one_in_the_pack(pack, tmp_path):
    src, folder = shutil.copytree(MINIAPP, tmp_path / "src"), shutil.copytree(pack.dir, tmp_path / "pack")
    (src / "Dockerfile").rename(folder / "Dockerfile")
    with Kit(Pack(folder), f"own-{os.getpid()}", tmp_path / "out") as kit:
        assert play(kit, kit.build(src, "v1"), "good").failures == []


def test_a_build_starts_no_program_that_the_project_names(kit, tmp_path):
    """Ordinary files of a commit make the copy look like a repository to git, with settings that name programs."""
    started, src = tmp_path / "started", shutil.copytree(MINIAPP, tmp_path / "src")
    files = {
        "HEAD": "ref: refs/heads/main\n",
        "refs/heads/main": "1" * 40 + "\n",  # a commit that is not there, so git goes to fetch it
        "objects/keep": "",
        "config": "[core]\n\trepositoryformatversion = 1\n\tbare = false\n\tworktree = .\n"
        '[extensions]\n\tpartialClone = origin\n[remote "origin"]\n\turl = .\n\tpromisor = true\n'
        f'\tuploadpack = "touch {started}; false"\n',
    }
    for name, text in files.items():
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text(text)
    assert play(kit, kit.build(src, "prepared"), "good").failures == []
    assert not started.exists()


def test_a_dead_database_is_a_setup_error_and_nothing_is_left_behind(pack, tmp_path):
    kit = Kit(pack, "kit-dead", tmp_path)
    try:
        build = kit.build(MINIAPP, "v1")
        docker("stop", "-t", "0", "teruji-kit-dead-db")
        with pytest.raises(SetupError):
            play(kit, build, "good")
    finally:
        kit.close()
    assert left("kit-dead") == ""


def test_a_database_that_dies_during_a_run_is_not_reported_as_a_bug(repo, pack, tmp_path):
    head = repo.commit(None, MINIAPP, "The app")
    store, good = Store(tmp_path / "runs"), [s for s in pack.scenarios if s.id == "good"]
    store.start_run("r1", "pack", str(repo.path), head, {"passes": 500, "workers": 2})
    with Kit(pack, "kit-dies", tmp_path / "out") as kit:
        loop = Loop(store, "r1", kit, repo, good, tmp_path / "work")
        loop.step()
        assert store.row("select count(*) as n from results where passed")["n"] > 0
        killer = threading.Timer(0.8, docker, ("kill", "teruji-kit-dies-db"))
        killer.start()
        assert "SetupError" in loop.run()
        killer.join()
    assert store.rows("select * from bugs") == []
    assert store.rows("select * from results where not passed") == []
