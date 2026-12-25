import json
import os
import re
import shutil
import subprocess
import sys
import threading
import tracemalloc
from contextlib import nullcontext
from dataclasses import replace
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest
import yaml

from teruji.agents import Answer
from teruji.check import DEMANDS_STATUS
from teruji.cli import main
from teruji.kit import CACHE, TOOLS, AppWontStart
from teruji.kit.proxy import STEP, Proxy
from teruji.pack import Pack, PackError
from teruji.profile import cli, draft, guide
from teruji.profile.detect import Found, spec

TEST = {"desc": "x", "expect": 404, "steps": {"proof": {"req": {"/a": {"get": {"body": None}}}, "test": "true"}}}
RULE = {
    "source": "docs.md",
    "quote": "Be\n  right.",
    "tests": {"one": TEST},
    "hidden": {"two": TEST, "three": TEST},
}
APP = {"port": 1, "health": "/", "openapi": "docs/api.yaml", "migrate": "x", "env": {}, "source": ["app"]}

WHY = {"language": "pom.xml", "database": "pom.xml"}
BARE = Found(language="java", database="postgresql", why=WHY)
FOUND = replace(BARE, dockerfile="Dockerfile", openapi="docs/api.yaml")
SPEC = "openapi: 3.0.3\npaths: {/a: {get: {}}}"


@pytest.fixture
def source(tmp_path):
    (tmp_path / "src/docs").mkdir(parents=True)
    (tmp_path / "src/docs/api.yaml").write_text("{}")
    return tmp_path / "src"


def write_draft(folder, app=APP, **promises):
    (folder / "promises").mkdir(parents=True, exist_ok=True)
    (folder / "app.yaml").write_text(yaml.safe_dump(app))
    for name, promise in promises.items():
        (folder / f"promises/{name}.yml").write_text(yaml.safe_dump(promise))


def test_a_draft_becomes_a_valid_pack(source, tmp_path):
    write_draft(tmp_path / "draft", right=RULE)
    draft.expand(tmp_path / "draft", source, tmp_path / "out", FOUND.profile("api-backend"))
    pack = Pack(tmp_path / "out")
    assert pack.problems() == []
    assert pack.rules == {"right": {"source": "docs.md", "quote": "Be right."}}
    assert [s.id for s in pack.hidden] == ["right--three", "right--two"]
    assert pack.scenarios[0].desc == "x. Expected: 404"


@pytest.mark.parametrize(
    ("app", "rule", "message"),
    [
        ({**APP, "openapi": "../../etc/hosts"}, RULE, "not a file in the repository"),
        (APP, {**RULE, "quotes": "x"}, "unknown key `quotes`"),
        (APP, {**RULE, "hidden": {"two": "x"}}, "`hidden` must hold named tests"),
        (APP, {**RULE, "hidden": {"two": TEST}}, "needs at least 2 in `hidden`, has 1"),
        (APP, {**RULE, "tests": {"one": {"steps": TEST["steps"]}}}, "one needs `desc` and `expect`"),
        (APP, {**RULE, "tests": {"one": {"desc": "x", "expect": 404}}}, "one needs `steps`"),
    ],
)
def test_a_bad_draft_is_explained(source, tmp_path, app, rule, message):
    write_draft(tmp_path / "draft", app, right=rule)
    with pytest.raises(PackError, match=message):
        draft.expand(tmp_path / "draft", source, tmp_path / "out", FOUND.profile("api-backend"))


def test_the_examples_in_the_guide_are_valid(source, tmp_path):
    (tmp_path / "draft/promises").mkdir(parents=True)
    path = tmp_path / "draft/promises/draft-hidden.yml"
    path.write_text(re.search(r"```yaml\n(.*?)```", guide.PROMISES, re.S)[1])
    first, wrong, waiting = draft.read_promises(tmp_path / "draft")
    assert wrong == [] and len(waiting) == 4
    app, finished = re.findall(r"```yaml\n(.*?)```", guide.TESTS, re.S)[:2]
    (tmp_path / "draft/app.yaml").write_text(app.replace("docs/openapi.yml", "docs/api.yaml"))
    path.write_text(finished)
    draft.expand(tmp_path / "draft", source, tmp_path / "out", FOUND.profile("api-backend"))
    assert Pack(tmp_path / "out").problems() == []
    last, *_ = draft.read_promises(tmp_path / "draft")
    for test in (t for p in last.values() for group in draft.LEAST for t in p[group].values()):
        del test["steps"]
    assert first == last


class Profiler:
    def __init__(self, *drafts):
        self.drafts, self.prompts = list(drafts), []

    def ask(self, role, prompt, system, schema, *, work, spent, **options):
        self.prompts.append(prompt)
        rule = self.drafts.pop(0)
        if rule is None:
            return Answer(None, "error_max_turns", 1, spent + 1, 9, "s", "fake")
        write_draft(work / "pack", right=rule)
        return Answer({"summary": "Done."}, "", 1, spent + 1, 9, "s", "fake")


def drafted(source, tmp_path, monkeypatch, agent, checks):
    checks = iter(checks)
    monkeypatch.setattr(draft, "examine", lambda *args: next(checks))
    return draft.draft(
        agent, source, tmp_path / "out", tmp_path / "work", None, 5, FOUND, "api-backend", lambda line: None
    )


def test_problems_go_back_until_they_are_gone_and_a_failure_is_questioned_once(source, tmp_path, monkeypatch):
    corrected = {**RULE, "quote": "Be right."}
    agent = Profiler({**RULE, "extra": 1}, RULE, corrected, corrected)
    one, two = {"right--one": {"shown": "404"}}, {"right--two": {"shown": "500"}}
    checks = [("Fix the quote.", one), ("", one | two), ("", one)]
    ready, answers = drafted(source, tmp_path, monkeypatch, agent, checks)
    assert ready and len(answers) == 4 and answers[-1].total_usd == 4
    assert "unknown key `extra`" in agent.prompts[1]
    assert "Fix the quote." in agent.prompts[2] and "right--one" in agent.prompts[2]
    assert "right--two" in agent.prompts[3] and "right--one" not in agent.prompts[3]


def test_failures_that_did_not_fit_are_shown_next_time(source, tmp_path, monkeypatch):
    agent, broken = Profiler(RULE, RULE, RULE), {f"right--{n}": {"shown": "404"} for n in range(50)}
    drafted(source, tmp_path, monkeypatch, agent, [("", broken)] * 3)
    assert "right--39" in agent.prompts[1] and "right--40" not in agent.prompts[1]
    assert "right--40" in agent.prompts[2] and "right--39" not in agent.prompts[2]


def test_stops_after_five_corrections(source, tmp_path, monkeypatch):
    agent = Profiler(*[{**RULE, "quote": f"Try {n}"} for n in range(9)])
    ready, answers = drafted(source, tmp_path, monkeypatch, agent, [("Still wrong.", {})] * 9)
    assert not ready and len(answers) == 6


def test_stops_paying_when_the_agent_changes_nothing(source, tmp_path, monkeypatch):
    ready, answers = drafted(source, tmp_path, monkeypatch, Profiler(*[RULE] * 9), [("Still wrong.", {})] * 9)
    assert not ready and len(answers) == 2


def test_a_link_from_the_model_is_not_followed(source, tmp_path, monkeypatch):
    """The model works in a container, and Teruji reads what it wrote on the computer."""
    (tmp_path / "private.txt").write_text("SECRET")

    class Linker(Profiler):
        def ask(self, *args, work, **options):
            answer = super().ask(*args, work=work, **options)
            link = work / "pack/repo.md"
            link.unlink() if link.is_symlink() else link.symlink_to(tmp_path / "private.txt")
            return answer

    agent = Linker(RULE, RULE)
    ready, _ = drafted(source, tmp_path, monkeypatch, agent, [("", {}), ("", {})])
    assert not (tmp_path / "out/repo.md").exists() and ready
    assert "repo.md is a link" in agent.prompts[1] and str(tmp_path) not in agent.prompts[1]


def test_a_file_from_the_model_that_is_too_large_to_read_goes_back_to_it(source, tmp_path, monkeypatch):
    class Careless(Profiler):
        def ask(self, *args, work, **options):
            answer, file = super().ask(*args, work=work, **options), work / "pack/repo.md"
            if file.exists():
                file.unlink()
            else:
                file.touch()
                os.truncate(file, 60 * 10**6)
            return answer

    agent = Careless(RULE, RULE)
    tracemalloc.start()
    ready, _ = drafted(source, tmp_path, monkeypatch, agent, [("", {})])
    most = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert ready and "repo.md: more than 5 MB" in agent.prompts[1] and most < 30 * 10**6


def test_a_draft_does_not_go_where_a_link_leads(source, tmp_path, monkeypatch):
    for folder in ("mine/scenarios", "out"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "mine/scenarios/a.yml").write_text("1")
    (tmp_path / "out/pack").symlink_to(tmp_path / "mine")
    agent = Profiler(RULE)
    with pytest.raises(PackError, match="^pack is a link"):
        drafted(source, tmp_path, monkeypatch, agent, [("", {})])
    assert agent.prompts == []


def test_a_stopped_draft_goes_on_where_it_was(source, tmp_path, monkeypatch):
    ready, _ = drafted(source, tmp_path, monkeypatch, Profiler(RULE, None), [("Fix it.", {})])
    assert not ready
    agent = Profiler({**RULE, "quote": "Be right."})
    ready, answers = drafted(source, tmp_path, monkeypatch, agent, [("Fix it.", {}), ("", {})])
    assert ready and [a.total_usd for a in answers] == [3]
    assert agent.prompts == ["Fix it."]


def test_the_agent_does_not_see_secrets_but_the_app_is_built_with_them(source, tmp_path, monkeypatch):
    for name in (".env", ".env.example", "docs/.env.production"):
        (source / name).write_text("KEY=1")
    agent, built, said = Profiler(RULE), [], []
    monkeypatch.setattr(draft, "examine", lambda kit_for, out, src, *rest: built.append(src) or ("", {}))
    draft.draft(agent, source, tmp_path / "out", tmp_path / "work", None, 5, FOUND, "api-backend", said.append)
    assert "Not shown to the model: .env, docs/.env.production" in said
    seen = {p.name for p in (tmp_path / "work/folder/repo").rglob(".env*")}
    assert seen == {".env.example"} and "has .env, docs/.env.production." in agent.prompts[0]
    assert built == [source]


def test_an_unfinished_answer_ends_the_draft(source, tmp_path, monkeypatch):
    ready, answers = drafted(source, tmp_path, monkeypatch, Profiler(None), [])
    assert not ready and answers[-1].problem == "error_max_turns"


def test_what_code_found_wins_and_the_agent_fills_in_the_rest(source, tmp_path):
    stack = {"language": "python", "framework": "spring"}
    write_draft(tmp_path / "draft", {**APP, "kind": "web-frontend", "stack": stack}, right=RULE)
    draft.expand(tmp_path / "draft", source, tmp_path / "out", FOUND.profile("api-backend"))
    app = Pack(tmp_path / "out").app
    assert app["kind"] == "api-backend" and app["memory"] == "1g" and app["port"] == 1
    assert app["stack"] == {"language": "java", "framework": "spring", "database": "postgresql", "migrations": None}


def test_the_agent_is_told_what_was_found_and_what_was_not(source, tmp_path, monkeypatch):
    agent = Profiler(RULE)
    drafted(source, tmp_path, monkeypatch, agent, [("", {})])
    assert "java (pom.xml)" in agent.prompts[0] and "Find out framework, migrations yourself" in agent.prompts[0]


def test_what_the_project_lacks_comes_from_the_agent(source, tmp_path):
    write_draft(tmp_path / "draft", right=RULE)
    (tmp_path / "draft/Dockerfile").write_text("FROM x")
    (tmp_path / "draft/openapi.yml").write_text(SPEC)
    draft.expand(tmp_path / "draft", source, tmp_path / "out", BARE.profile("api-backend"))
    pack = Pack(tmp_path / "out")
    assert pack.problems() == [] and pack.app["openapi"] == "openapi.yml"
    assert pack.app["drafted"] == ["Dockerfile", "openapi.yml"]
    assert (tmp_path / "out/Dockerfile").read_text() == "FROM x"


def test_a_dockerfile_in_the_profile_takes_the_place_of_the_projects_own(source, tmp_path):
    write_draft(tmp_path / "draft", right=RULE)
    (tmp_path / "draft/Dockerfile").write_text("FROM x")
    draft.expand(tmp_path / "draft", source, tmp_path / "out", FOUND.profile("api-backend"))
    assert (tmp_path / "out/Dockerfile").read_text() == "FROM x"
    assert Pack(tmp_path / "out").app["drafted"] == ["Dockerfile"]
    (tmp_path / "draft/Dockerfile").unlink()
    draft.expand(tmp_path / "draft", source, tmp_path / "out", FOUND.profile("api-backend"))
    assert not (tmp_path / "out/Dockerfile").exists() and Pack(tmp_path / "out").app["drafted"] == []


def test_what_the_profile_says_about_memory_and_crashes_wins(source, tmp_path):
    write_draft(tmp_path / "draft", {**APP, "memory": "2g", "crash_patterns": ["OutOfMemoryError"]}, right=RULE)
    draft.expand(tmp_path / "draft", source, tmp_path / "out", FOUND.profile("api-backend"))
    app = Pack(tmp_path / "out").app
    assert (app["memory"], app["crash_patterns"]) == ("2g", ["OutOfMemoryError"])


def test_an_api_file_that_is_out_of_date_is_replaced_by_one_that_judges_nothing(source, tmp_path):
    write_draft(tmp_path / "draft", right=RULE)
    draft.expand(tmp_path / "draft", source, tmp_path / "out", FOUND.profile("api-backend"), blind=True)
    pack = Pack(tmp_path / "out")
    assert pack.problems() == [] and pack.app["openapi"] == "openapi.yml"
    assert sorted(p.name for p in (tmp_path / "out").glob("openapi*")) == ["openapi.yml"]
    assert spec(tmp_path / "out/openapi.yml") == (3, [])
    paths = yaml.safe_load((tmp_path / "out/openapi.yml").read_text())["paths"]
    assert paths["/"]["get"] == paths["/{p1}/{p2}"]["post"] == {"responses": {"default": {"description": "any answer"}}}


class Shop(BaseHTTPRequestHandler):
    def do_GET(self):
        self.answer(200, {"items": [], "name": "Shop"})

    def do_POST(self):
        self.server.got = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.answer(409, {})

    def answer(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Location", "/api/orders/7")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


@pytest.fixture
def shop():
    server = HTTPServer(("127.0.0.1", 0), Shop)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


def passes(tmp_path, shop, request, test, tamper=None):
    """Whether the real runn passes this proof, with the API file that judges nothing."""
    runn = shutil.which("runn", path=os.pathsep.join([os.environ["PATH"], str(TOOLS), str(CACHE / "bin")]))
    if not runn:
        pytest.skip("runn is not installed")
    (tmp_path / "openapi.yml").write_text(json.dumps(draft.BLIND))
    request["headers"] = {STEP: "proof"}
    method = "post" if request["body"] else "get"
    with Proxy(lambda: HTTPConnection("127.0.0.1", shop.server_port, timeout=10), tamper=tamper) as proxy:
        http = {"endpoint": proxy.url, "skipValidateRequest": True, "openapi3": "openapi.yml"}
        steps = {"proof": {"req": {"/a/b/c?page=2": {method: request}}, "test": test}}
        (tmp_path / "book.yml").write_text(json.dumps({"desc": "x", "runners": {"req": http}, "steps": steps}))
        return not subprocess.run(
            [runn, "run", "book.yml"], cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, timeout=60
        ).returncode


def test_runn_accepts_every_answer_with_the_file_that_judges_nothing(tmp_path, shop):
    assert passes(tmp_path, shop, {"body": {"application/json": {"x": 1}}}, "current.res.status == 409")
    assert json.loads(shop.got) == {"x": 1}


def test_the_guide_shows_how_to_write_a_body_that_runn_takes_only_as_text(tmp_path, shop):
    body = yaml.safe_load(re.search(r"`body: (\{application/merge-patch.*?)`", guide.TESTS)[1])
    assert passes(tmp_path, shop, {"body": body}, "current.res.status == 409")
    assert shop.got == '{"address": "2 Side Street"}'


@pytest.mark.parametrize(
    ("proof", "demands"),
    [
        ("current.res.status == 200", True),
        ('current.res.status==200\n&& current.res.body.name == "Shop"', True),
        ("current.res.status == 200 || true", False),
        ("current.res.status == 200 && false\nor true", False),
        ("current.res.status == 200 && true ? true : true", False),
        ("current.res.status == 200 && true; true", False),
        ('current.res.status == 200 && true | string() != ""', False),
        ("current.res.status == 200 in [true, false]", False),
    ],
)
def test_only_a_proof_that_runn_fails_at_a_false_status_is_said_to_demand_it(tmp_path, shop, proof, demands):
    assert bool(DEMANDS_STATUS.fullmatch(proof)) == demands
    ends = [passes(tmp_path, shop, {"body": None}, proof, how) for how in (None, ("proof", "status"))]
    assert ends == [True, not demands]


def test_a_refusal_in_two_words_demands_its_status_as_well(tmp_path, shop):
    proof = "current.res.status >= 400 && current.res.status < 500"
    sent = {"body": {"application/json": {}}}
    assert DEMANDS_STATUS.fullmatch(proof) and passes(tmp_path, shop, sent, proof)
    assert not passes(tmp_path, shop, sent, proof, ("proof", "status"))


def test_every_proof_that_the_guide_shows_notices_a_false_answer(tmp_path, shop):
    proofs = re.findall(r"^ +- [^`]*`(.*)`$", guide.TESTS.partition("## What the check does")[2], re.M)
    ends = {how: [passes(tmp_path, shop, {"body": None}, p, how) for p in proofs] for how in (None, ("proof", "body"))}
    assert ends == {None: [True] * 3, ("proof", "body"): [False] * 3}


@pytest.mark.parametrize(
    ("own", "whose"), [(True, "the Dockerfile that you wrote"), (False, "the project's own Dockerfile")]
)
def test_a_build_that_fails_names_the_dockerfile_it_used(source, tmp_path, monkeypatch, own, whose):
    write_draft(tmp_path / "draft", right=RULE)
    if own:
        (tmp_path / "draft/Dockerfile").write_text("FROM x")
    draft.expand(tmp_path / "draft", source, tmp_path / "out", FOUND.profile("api-backend"))

    def check(*args):
        raise AppWontStart("build", "COPY failed: no such file")

    monkeypatch.setattr(draft, "check", check)
    must, _ = draft.examine(nullcontext, tmp_path / "out", source, set(), False)
    assert whose in must and "COPY failed" in must and ("in its place" in must) != own


def test_an_app_that_gives_no_answer_gets_the_likely_reason(source, tmp_path, monkeypatch):
    write_draft(tmp_path / "draft", right=RULE)
    draft.expand(tmp_path / "draft", source, tmp_path / "out", FOUND.profile("api-backend"))

    def check(*args):
        raise AppWontStart("start", "Serving on http://127.0.0.1:8888")

    monkeypatch.setattr(draft, "check", check)
    must, _ = draft.examine(nullcontext, tmp_path / "out", source, set(), False)
    app = Pack(tmp_path / "out").app
    assert f"no answer below 500 to GET {app['health']} on port {app['port']}" in must
    assert "it must listen on 0.0.0.0" in must and "Serving on http://127.0.0.1:8888" in must
    assert "what you wrote" not in must and "in its place" in must


def test_an_app_that_leaves_other_data_on_each_start_gets_the_way_out(source, tmp_path, monkeypatch):
    write_draft(tmp_path / "draft", right=RULE)
    draft.expand(tmp_path / "draft", source, tmp_path / "out", FOUND.profile("api-backend"))
    problems = ["two resets gave different data: cache, stamps", "x"]
    found = {"problems": problems, "guesses": [], "broken": [], "weak": []}
    monkeypatch.setattr(draft, "check", lambda *args: found)
    must, _ = draft.examine(nullcontext, tmp_path / "out", source, set(), False)
    assert must.startswith("The profile is not valid.\n- x\n\nThe app started twice on the same fresh database")
    assert "left different data: cache, stamps." in must and "two resets" not in must
    # Tables that only the health address writes must stay watched, so that way out comes first
    health = Pack(tmp_path / "out").app["health"]
    assert must.index(f"If GET {health} writes to the database") < must.index("`ignore_tables: [settings]`")


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"openapi.yml": SPEC}, "Dockerfile is missing"),
        ({"Dockerfile": "FROM x"}, "openapi.yml is missing"),
        ({"Dockerfile": "FROM x", "openapi.yml": "swagger: '2.0'\npaths: {/a: {}}"}, "not an OpenAPI 3 file"),
    ],
)
def test_a_missing_or_bad_file_is_explained(source, tmp_path, files, message):
    write_draft(tmp_path / "draft", right=RULE)
    for name, text in files.items():
        (tmp_path / "draft" / name).write_text(text)
    with pytest.raises(PackError, match=message):
        draft.expand(tmp_path / "draft", source, tmp_path / "out", BARE.profile("api-backend"))


def test_the_agent_is_asked_only_for_what_is_missing():
    assert draft.drafting(FOUND) == []
    text = "\n".join(draft.drafting(replace(BARE, dockerfile="api/Dockerfile", old_openapi="old.json")))
    assert "Start from api/Dockerfile" in text and "converting old.json" in text
    assert "The repository has no Dockerfile in its top folder, so write Dockerfile beside app.yaml. It is" in text
    assert "The repository has no OpenAPI 3 file, so write openapi.yml beside app.yaml, and leave" in text


@pytest.mark.parametrize(("spec_from_code", "doubts"), [(True, ["bug", "crash"]), (False, ["bug", "crash", "shape"])])
def test_only_a_spec_written_from_code_is_corrected(source, tmp_path, monkeypatch, spec_from_code, doubts):
    write_draft(tmp_path / "draft", right=RULE)
    draft.expand(tmp_path / "draft", source, tmp_path / "out", FOUND.profile("api-backend"))
    failed = {"bug": ["scenario"], "crash": ["api spec", "crash"], "shape": ["api spec"]}
    broken = [{"scenario": s, "validators": v, "shown": "x"} for s, v in failed.items()]
    report = {"problems": [], "guesses": [], "weak": [], "broken": broken}
    monkeypatch.setattr(draft, "check", lambda *args: report)
    must, left = draft.examine(nullcontext, tmp_path / "out", source, set(), spec_from_code)
    assert sorted(left) == doubts and ("shape" in must) == spec_from_code


class Spent(BaseException):  # not an error, so that `main` does not report it as a fault in Teruji
    pass


ASKED = []  # what `run` asked the person


def run(monkeypatch, *args, answer="n", agents=None):
    def spend(*_, **__):
        raise Spent

    monkeypatch.setattr(cli, "Agents", agents or spend)
    monkeypatch.setattr(cli, "ready", lambda say: None)
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda question: ASKED.append(question) or answer)
    monkeypatch.setattr("sys.argv", ["teruji", "profile", *map(str, args)])
    return main()


@pytest.fixture
def backend(repo, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # where `state` goes
    for name, text in {
        "package.json": '{"dependencies": {"express": "1", "pg": "8", "redis": "5"}}',
        "Dockerfile": "FROM node", "openapi.yml": "openapi: 3.0.0\npaths: {/a: {get: {}}}", "README.md": "Be right.",
    }.items():  # fmt: skip
        (tmp_path / "src" / name).write_text(text)
    repo.set_branch("main", repo.commit("main", tmp_path / "src", "Backend"))
    return repo


def test_an_unsupported_project_stops_before_money_is_spent(backend, tmp_path, monkeypatch, capsys):
    args = ["write", backend.path, tmp_path / "out"]
    assert run(monkeypatch, *args, answer="y") == 1
    assert "add --without redis" in capsys.readouterr().out


def test_a_look_makes_no_copy_of_secrets(repo, tmp_path, monkeypatch):
    for name in (".envrc", ".env.example"):
        (tmp_path / "src" / name).write_text("KEY=1")
    repo.set_branch("main", repo.commit("main", tmp_path / "src", "Settings"))
    copied = []
    monkeypatch.setattr(cli, "detect", lambda source: copied.extend(source.rglob(".env*")) or Found())
    run(monkeypatch, "look", repo.path)
    assert [p.name for p in copied] == [".env.example"]


def test_money_is_spent_only_after_a_yes(backend, tmp_path, monkeypatch, capsys):
    assert run(monkeypatch, "look", backend.path, "--without", "redis") == 0
    args = ["write", backend.path, tmp_path / "out", "--without", "redis"]
    assert run(monkeypatch, *args) == 1
    assert f"{SEEN}. Is that right, and shall the model write a profile for it?" in ASKED[-1]
    assert "paid with your Anthropic API key and sends your code to Anthropic" in " ".join(ASKED[-1].split())
    capsys.readouterr()
    with pytest.raises(SystemExit):
        run(monkeypatch, "write", "--help")
    assert "pack" not in capsys.readouterr().out
    with pytest.raises(Spent):
        run(monkeypatch, *args, answer="y")


def test_without_docs_an_agent_can_ask_but_nothing_is_paid_for(backend, tmp_path, monkeypatch, capsys):
    (tmp_path / "src/README.md").unlink()
    backend.set_branch("main", backend.commit("main", tmp_path / "src", "No docs"))
    assert run(monkeypatch, "look", backend.path, "--without", "redis") == 0
    assert "ask the person what it promises" in capsys.readouterr().out
    assert run(monkeypatch, "write", backend.path, tmp_path / "out", "--without", "redis", answer="y") == 2
    assert "there are none" in capsys.readouterr().err


def test_there_must_be_a_draft_to_go_on_with(backend, tmp_path, monkeypatch, capsys):
    args = ["write", backend.path, tmp_path / "out", "--resume", "profile-0000"]
    assert run(monkeypatch, *args, answer="y") == 2
    assert "there is no draft to go on with" in capsys.readouterr().err and not (tmp_path / "state").exists()


def test_a_draft_goes_on_only_where_teruji_saved_it(backend, tmp_path, monkeypatch, capsys):
    started = tmp_path / "state/profile-0000"
    (started / "src").mkdir(parents=True)
    (started / draft.SAVED).write_text('{"spent": 0}')
    assert run(monkeypatch, "write", backend.path, tmp_path / "out", "--resume", started.name, answer="y") == 2
    said = capsys.readouterr()
    assert f"Teruji does not know the files in {tmp_path / 'state'}." in said.err and said.out == ""


def test_a_stopped_draft_says_and_keeps_what_the_key_container_counted(backend, tmp_path, monkeypatch, capsys):
    limits, counts = [], [{"m": 1.25, "n": 0.5}, {"m": 1}, {}]  # Docker is gone at the end of the third start

    def agents(name, models, max_usd):
        limits.append(max_usd)
        return nullcontext(SimpleNamespace(counted=lambda: counts.pop(0)))

    def stopped(agents, source, out, work, *rest, **options):
        if not (work / draft.SAVED).is_file():
            (work / draft.SAVED).write_text('{"session": "s", "spent": 1}')  # what the first answer cost
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "draft", stopped)
    args = ["write", backend.path, tmp_path / "out", "--without", "redis", "--max-usd", "5"]
    assert run(monkeypatch, *args, answer="y", agents=agents) == 130
    name = next((tmp_path / "state").glob("profile-*")).name
    for _ in range(2):
        assert run(monkeypatch, *args, "--resume", name, answer="y", agents=agents) == 130
    assert limits == [5, 3.25, 2.25]
    assert re.findall(r"cost \$([\d.]+)", capsys.readouterr().out) == ["1.75", "2.75", "2.75"]


def test_a_folder_without_git_is_explained(tmp_path, monkeypatch, capsys):
    assert run(monkeypatch, "look", tmp_path) == 2
    assert "Teruji tests only code that is committed in git" in capsys.readouterr().err


def test_a_chosen_kind_is_compared_with_the_code(backend, monkeypatch, capsys):
    run(monkeypatch, "look", backend.path, "--kind", "web-frontend")
    assert "You chose web-frontend, but the code looks like api-backend." in capsys.readouterr().out
    run(monkeypatch, "look", backend.path, "--kind", "api-backend")
    assert "You chose" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("kind", "words"), [("web-frontend", "a web frontend"), ("iOS app", 'a project of the kind "ios-app"')]
)
def test_who_names_another_kind_hears_that_it_cannot_be_tested_yet(backend, monkeypatch, capsys, kind, words):
    assert run(monkeypatch, "look", backend.path, "--without", "redis", "--kind", kind) == 1
    text = capsys.readouterr().out
    assert f"Teruji cannot test {words} yet, only an API backend." in text
    assert "--kind" not in text and "format: 1" not in text


@pytest.mark.parametrize(
    ("package", "question"),
    [
        (
            '{"dependencies": {"next": "1", "pg": "8"}}',
            "whatever else it has. Here it sees a web frontend in JavaScript (Next) with PostgreSQL, because it found "
            "next in package.json. Is that right? If not, what is it?",
        ),
        ('{"dependencies": {"lodash": "1"}}', "whatever else it has. What kind of project is this?"),
    ],
)
def test_a_person_is_asked_too_when_teruji_sees_no_api_backend(
    backend, tmp_path, monkeypatch, capsys, package, question
):
    (tmp_path / "src/package.json").write_text(package)
    backend.set_branch("main", backend.commit("main", tmp_path / "src", "Another project"))
    assert run(monkeypatch, "look", backend.path) == 1
    text = " ".join(capsys.readouterr().out.split())
    assert question in text and "wait for their answer" in text and "format: 1" not in text
    run(monkeypatch, "look", backend.path, "--kind", "api-backend")
    text = capsys.readouterr().out
    assert ("format: 1" in text) == ("pg" in package) and "wait for" not in text


def test_the_question_says_once_that_the_framework_is_not_known(backend, tmp_path, monkeypatch, capsys):
    (tmp_path / "src/package.json").write_text("{}")
    (tmp_path / "src/go.mod").write_text("require github.com/lib/pq v1.10.0\n")
    backend.set_branch("main", backend.commit("main", tmp_path / "src", "Another project"))
    assert run(monkeypatch, "look", backend.path, "--without", "redis") == 0
    assert (
        "Here it sees an API backend in Go with PostgreSQL, on a framework that Teruji does not know, because it found "
        "a database driver in go.mod. Is that right? If not, what is it?"
    ) in capsys.readouterr().out


def test_what_stops_the_project_comes_before_the_question(backend, monkeypatch, capsys):
    assert run(monkeypatch, "look", backend.path) == 1
    text = capsys.readouterr().out
    assert "add --without redis" in text and "Is that right?" not in text


@pytest.mark.parametrize("command", [["look"], ["write", "out"]])
def test_without_a_terminal_nothing_waits_for_an_answer(backend, tmp_path, command):
    name, *more = command
    args = [sys.executable, "-m", "teruji.cli", "profile", name, str(backend.path), *more, "--without", "redis"]
    silent, open_end = os.pipe()  # nobody writes into it, and it stays open
    home = {**os.environ, "HOME": str(tmp_path)}  # not the one of the person who starts the tests
    try:
        done = subprocess.run(args, stdin=silent, cwd=tmp_path, env=home, capture_output=True, text=True, timeout=60)
    finally:
        os.close(silent)
        os.close(open_end)
    if name == "look":
        assert done.returncode == 0 and "Is that right?" in done.stdout
    else:
        assert done.returncode == 2 and "nobody can say yes" in done.stderr and "Traceback" not in done.stderr


SEEN = "Teruji sees an API backend in JavaScript (Express) with PostgreSQL"


def test_a_look_asks_the_person_what_the_project_is_and_goes_on_only_with_the_answer(backend, monkeypatch, capsys):
    look = ["look", backend.path, "--without", "redis"]
    assert run(monkeypatch, *look) == 0
    text = " ".join(capsys.readouterr().out.split())
    assert (
        "Teruji tests only the API of a project, whatever else it has. Here it sees an API backend in JavaScript "
        "(Express) with PostgreSQL, because it found express in package.json. Is that right? If not, what is it?"
    ) in text
    assert "wait for their answer" in text and "format: 1" not in text
    # Agents took the answer "a web app, it has an API too" for the kind, and gave up on an API that can be tested
    assert "add --kind to the same command: api-backend if they say that it has an API, or else the kind" in text
    assert run(monkeypatch, *look, "--kind", "API backend") == 0
    text = capsys.readouterr().out
    assert "Is that right?" not in text
    stack = {"language": "javascript", "framework": "express", "database": "postgresql", "migrations": None}
    lines = {"format": 1, "kind": "api-backend", "stack": stack, "without": ["redis"]}
    assert yaml.safe_load(text[text.index("format: 1") :]) == lines


def test_a_look_names_what_the_project_lacks_in_the_words_of_the_guide(repo, tmp_path, monkeypatch, capsys):
    (tmp_path / "src/package.json").write_text('{"dependencies": {"express": "1", "pg": "8"}}')
    repo.set_branch("main", repo.commit("main", tmp_path / "src", "Bare"))
    assert run(monkeypatch, "look", repo.path, "--kind", "api-backend") == 0
    text = capsys.readouterr().out
    assert "The project has no Dockerfile in its top folder and no OpenAPI 3 file." in text
    assert "`teruji profile guide tests` says how" in text and "without:" not in text
    assert run(monkeypatch, "guide", "tests") == 0
    guide = " ".join(capsys.readouterr().out.split())
    assert (
        "If `look` says that the project has no Dockerfile in its top folder, write Dockerfile beside app.yaml."
        in guide
    )
    assert "If `look` says that the project has no OpenAPI 3 file, write openapi.yml beside app.yaml" in guide
    assert "The repository has no" not in guide


def test_the_guide_names_the_ways_out_that_a_test_run_needs(monkeypatch, capsys):
    assert run(monkeypatch, "guide", "tests") == 0
    guide = " ".join(capsys.readouterr().out.split())
    assert "is used in place of the project's own" in guide and "`ignore_tables: [login_attempts]`" in guide
    assert "what the app writes on purpose even for a request that it refuses" in guide
    assert "let an earlier step make that request" in guide and "once the app is up, and that writes nothing" in guide
    assert '`migrate: ""`' in guide and "format: 1" in guide and "kind: api-backend" in guide
    assert "no real key or password in this file. The app has no internet, so a made-up one will do" in guide
    assert "If the project's own file is out of date, the check says so once and goes on without it." in guide
    assert "it starts the app on 127.0.0.1, where no request from outside the container reaches it" in guide
    assert "Before the first check, read how the app picks the address it listens on" in guide


def test_a_look_offers_no_choice_that_ends_in_a_refusal(backend, tmp_path, monkeypatch, capsys):
    (tmp_path / "src/package.json").write_text('{"dependencies": {"express": "1", "pg": "8", "react-dom": "1"}}')
    backend.set_branch("main", backend.commit("main", tmp_path / "src", "With a website"))
    assert run(monkeypatch, "look", backend.path) == 0
    assert "It could also be" not in capsys.readouterr().out


def test_a_look_at_a_folder_inside_a_repository_names_the_repository(tmp_path, monkeypatch, capsys):
    work = tmp_path / "work"
    (work / "api").mkdir(parents=True)
    (work / "api/package.json").write_text('{"dependencies": {"express": "1", "pg": "8"}}')
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-q", "-m", "First"]):
        subprocess.run(["git", "-c", "user.name=ci", "-c", "user.email=ci@example.com", *args], cwd=work, check=True)
    assert run(monkeypatch, "look", work / "api") == 2
    assert (
        f"Teruji tests a whole repository. If you mean that one, name its folder: {work}\n" in capsys.readouterr().err
    )


def test_the_paid_writer_is_not_in_the_list_of_commands(monkeypatch, capsys):
    for args, has in ((["--help"], False), (["write", "--help"], True)):
        with pytest.raises(SystemExit):
            run(monkeypatch, *args)
        text = capsys.readouterr().out
        assert bool(re.search(r"^\s+write\b|usage: teruji profile write", text, re.M)) == has
        assert "AI" not in text  # the terminal says "the model"


def test_the_guide_prints_the_whole_skill_and_its_parts(monkeypatch, capsys):
    shown = []
    for part in ([], ["promises"], ["tests"]):
        assert run(monkeypatch, "guide", *part) == 0
        shown.append(capsys.readouterr().out)
    steps = shown[0]
    assert steps.startswith("# Write a Teruji profile") and "`guide promises`" in steps and "`guide tests`" in steps
    # What `look` and `check` print for the agent to pass on
    for said in ("the lines that `look` printed", "what kind of project this is", "about 20 promises", "covers"):
        assert said in steps
    assert steps.index("wait for their answer") < steps.index("Write its `app.yaml`")
    assert "`--kind api-backend` if they say that it has an API" in steps
    assert "a request to the app can show" in shown[1] and "## app.yaml" in shown[2]


def test_the_skill_asks_for_a_pull_request_from_the_runs_of_the_profile(tmp_path, monkeypatch, capsys):
    command = re.search(r"`teruji (.*pull-request <run>)`", guide.steps())[1]
    monkeypatch.setattr(sys, "argv", ["teruji", *command.replace("<profile>", str(tmp_path)).split()])
    assert main() == 2 and f"there are no runs in {tmp_path / 'runs'}." in capsys.readouterr().err


def test_an_answer_says_what_is_right_today_only_for_old_docs(tmp_path, monkeypatch, capsys):
    write_draft(tmp_path, right=RULE)
    args = ["answer", tmp_path, "right", "docs", "--asked", "A or B?", "--said", "B"]
    assert run(monkeypatch, *args) == 0 and "Nothing tests this" in capsys.readouterr().out
    assert run(monkeypatch, *args, "--today", "Be left.") == 0
    assert "Be left." in capsys.readouterr().out and "Be left." in (tmp_path / "promises.md").read_text()
    args[3] = "app"
    assert run(monkeypatch, *args, "--today", "Be left.") == 2
