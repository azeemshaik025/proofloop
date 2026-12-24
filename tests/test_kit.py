import json
import os
import shutil
import threading
from pathlib import Path

import pytest
import yaml

from teruji.kit import AppWontStart, Kit, SetupError, docker
from teruji.loop import Loop
from teruji.pack import Pack
from teruji.store import Store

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
    "claim": {"proof": {"exec": CLAIM, "test": "count(fromJSON(current.stdout).statuses, {# == 200}) == 1"}},
    "no-body": {"proof": {"req": {"/leaky": {"post": {"body": None}}}, "test": "current.res.status == 422"}},
    "outside": {"proof": get("/outside", "current.res.body.ok == false")},
    "away": {"proof": get("/away", "current.res.status == 302")},
    "env": {"proof": post("/notes", {"text": "{{ env.LEAK }}"}, "current.res.status == 422")},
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


def test_a_post_without_a_body_is_sent(kit, build):
    result = play(kit, build, "no-body")
    assert [f["validator"] for f in result.failures] == ["side effects"], result.failures
    assert [(r["method"], r["sent"]) for r in result.traffic()] == [("POST", None)]


def test_the_app_cannot_reach_the_internet(kit, build):
    assert play(kit, build, "outside").failures == []


def test_a_redirect_is_not_followed(kit, build):
    assert play(kit, build, "away").failures == []


def test_a_scenario_cannot_read_the_persons_variables(kit, build, monkeypatch):
    monkeypatch.setenv("LEAK", "from the shell")
    assert play(kit, build, "env").failures == []


@pytest.mark.parametrize(
    ("old", "new", "stage"),
    [
        ("create table notes", "create tabel notes", "migrate"),
        ("import json", "import jsonn", "migrate"),
        ('"0.0.0.0", 9000', '"0.0.0.0", "x"', "start"),
    ],
)
def test_an_app_that_does_not_start(kit, tmp_path, old, new, stage):
    src = shutil.copytree(MINIAPP, tmp_path / "src")
    code = (src / "app.py").read_text()
    assert old in code
    (src / "app.py").write_text(code.replace(old, new))
    with pytest.raises(AppWontStart) as caught:
        play(kit, kit.build(src, f"bad{abs(hash(old)) % 1000}"), "good")
    assert caught.value.stage == stage


def test_a_project_without_a_dockerfile_uses_the_one_in_the_pack(pack, tmp_path):
    src, folder = shutil.copytree(MINIAPP, tmp_path / "src"), shutil.copytree(pack.dir, tmp_path / "pack")
    (src / "Dockerfile").rename(folder / "Dockerfile")
    with Kit(Pack(folder), f"own-{os.getpid()}", tmp_path / "out") as kit:
        assert play(kit, kit.build(src, "v1"), "good").failures == []


def test_a_dead_database_is_a_setup_error_and_nothing_is_left_behind(pack, tmp_path):
    kit = Kit(pack, "kit-dead", tmp_path)
    try:
        build = kit.build(MINIAPP, "v1")
        docker("stop", "-t", "0", "teruji-kit-dead-db")
        with pytest.raises(SetupError):
            play(kit, build, "good")
    finally:
        kit.close()
    for command in (["ps", "-aq"], ["network", "ls", "-q"], ["images", "-q"]):
        assert docker(*command, "--filter", "label=teruji=teruji-kit-dead").stdout == ""


def test_a_database_that_dies_during_a_run_is_not_reported_as_a_bug(repo, pack, tmp_path):
    head = repo.commit(None, MINIAPP, "The app")
    store, good = Store(tmp_path / "teruji.db"), [s for s in pack.scenarios if s.id == "good"]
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
