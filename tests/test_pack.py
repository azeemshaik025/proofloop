import os
from types import SimpleNamespace

import pytest
import yaml

from teruji.check import check, demands_status
from teruji.pack import Pack, PackError, load_yaml

STEPS = {"proof": {"req": {"/x": {"get": {"body": None}}}, "test": "current.res.status in [403, 404]"}}


def scenario(path, rule="private", **changes):
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump({"desc": path.stem, "labels": [rule], "steps": STEPS, **changes}))


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "app.yaml").write_text(
        "{port: 80, health: /, migrate: x, env: {}, openapi: openapi.yml, source: [app]}"
    )
    (tmp_path / "openapi.yml").write_text("openapi: 3.1.0")
    (tmp_path / "rules.yaml").write_text("private: {source: docs/api.md, quote: Only the author can see a draft.}")
    scenario(tmp_path / "scenarios/bob.yml")
    scenario(tmp_path / "hidden/carol.yml")
    scenario(tmp_path / "hidden/visitor.yml")
    return tmp_path


def test_a_good_pack_has_no_problems(folder):
    assert Pack(folder).problems() == []


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"labels": ["other"]}, "id of one rule"),
        ({"runners": {"req": "http://x"}}, "unknown key `runners`"),
        ({"steps": {"a": STEPS["proof"]}}, "starts with `proof`"),
        ({"steps": {"proof": {"req": {}}}}, "needs a request and a `test`"),
        ({"steps": {**STEPS, "x": {"exec": {"command": "rm -rf /"}}}}, "may only run `race`"),
        (
            {"steps": {**STEPS, "x": {"exec": {"command": "race", "stdin": "", "shell": "x"}}}},
            "may only run `race`",
        ),
        ({"steps": {**STEPS, "x": {"include": "/etc/x.yml"}}}, "unknown key `include`"),
        ({"steps": {**STEPS, "x; id": STEPS["proof"]}}, "a name has only letters"),
        ({"steps": {**STEPS, 1: STEPS["proof"]}}, "mapping of named steps"),
        ({"steps": [STEPS["proof"]]}, "mapping of named steps"),
    ],
)
def test_reports_a_bad_scenario(folder, changes, expected):
    scenario(folder / "scenarios/bob.yml", **changes)
    assert any(expected in p for p in Pack(folder).problems())


@pytest.mark.parametrize(
    ("prelude", "expected"),
    [
        ({"x; id": STEPS["proof"]}, "a name has only letters"),
        ({"alice": {"dump": {"expr": "1", "out": "/etc/x"}}}, "unknown key `dump`"),
        ({"alice": {"exec": {"command": "id"}}}, "may only run `race`"),
        (["alice"], "mapping of named steps"),
    ],
)
def test_a_login_step_is_checked_like_the_step_of_a_scenario(folder, prelude, expected):
    app = yaml.safe_load((folder / "app.yaml").read_text())
    (folder / "app.yaml").write_text(yaml.safe_dump({**app, "prelude": prelude}))
    assert any(expected in p for p in Pack(folder).problems())


@pytest.mark.parametrize("ref", ["http://example.com/x.yml#/a", "other.yml#/a", "/etc/hosts"])
def test_an_api_file_points_only_into_itself(folder, ref):
    spec = "openapi: 3.1.0\nitself: &itself [*itself]\npaths: {/x: {get: {responses: {'404': {$ref: '%s'}}}}}"
    (folder / "openapi.yml").write_text(spec % "#/components/responses/Gone")
    assert Pack(folder).problems() == []
    (folder / "openapi.yml").write_text(spec % ref)
    assert Pack(folder).problems() == [f"openapi.yml: a `$ref` must start with `#`. These leave the file: {ref}"]


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ('{"paths": {"$ref": "http://example.com/x.yml", "$ref": "#/a"}}', "the key `$ref` is there twice"),
        ("paths: !!omap [{$ref: 'http://example.com/x.yml'}]", "`!!omap` is not plain data"),
    ],
)
def test_an_api_file_that_runn_could_read_in_another_way_is_refused(folder, spec, expected):
    (folder / "openapi.yml").write_text(spec)
    assert any(expected in p for p in Pack(folder).problems())


def test_every_rule_needs_a_scenario_and_two_hidden_variants(folder):
    (folder / "scenarios/bob.yml").unlink()
    (folder / "hidden/carol.yml").unlink()
    assert Pack(folder).problems() == [
        "rule private: needs a scenario",
        "rule private: needs 2 hidden variants, has 1",
    ]


def test_a_quote_must_be_in_its_source(folder, tmp_path):
    source = tmp_path / "repo"
    (source / "docs").mkdir(parents=True)
    (source / "docs/api.md").write_text("Only the author\ncan see a draft.")
    assert Pack(folder).guesses(source) == []
    (source / "docs/api.md").write_text("Anyone can see a draft.")
    assert Pack(folder).guesses(source) == ["private"]


def test_the_sources_of_a_pack_are_not_too_large_together(folder, monkeypatch):
    (folder / "docs").mkdir()
    (folder / "docs/api.md").write_text("Only the author can see a draft.")
    monkeypatch.setattr("teruji.pack.LARGEST", 3)
    with pytest.raises(PackError, match="^the sources in rules.yaml together: more than"):
        Pack(folder).guesses(folder)


def test_a_changed_file_is_named(folder):
    pack = Pack(folder)
    with pytest.raises(PackError, match="not approved"):
        pack.require_lock()
    pack.lock()
    pack.require_lock()
    scenario(folder / "hidden/carol.yml", desc="Changed")
    (folder / "hidden/new.yml").write_text("x: 1")
    with pytest.raises(PackError, match="hidden/carol.yml, hidden/new.yml"):
        pack.require_lock()


LINES = ["a0: &a0 []"]
LINES += [f"a{n}: &a{n} [{', '.join([f'*a{n - 1}'] * 10)}]" for n in range(1, 9)]


@pytest.mark.parametrize(
    "text",
    [
        "\n".join(LINES),
        "\n".join([*LINES, "]"]),  # what is wrong further down is not reached
        f"a: &a {'x' * 5000}\nb: [{'*a, ' * 5000}]",
        "a: &a [*a]",
    ],
)
def test_a_file_that_its_aliases_make_far_larger_is_refused(folder, text):
    (folder / "scenarios/bob.yml").write_text(f"{text}\ndesc: Bob\n")
    with pytest.raises(PackError, match="bob.yml: its aliases stand for more than 1,000,000 characters"):
        Pack(folder)


def test_a_named_pipe_is_not_waited_for(folder, two_seconds):
    os.mkfifo(folder / "scenarios/z.yml")
    with pytest.raises(PackError, match="^z.yml: not a file$"):
        Pack(folder)


def test_a_file_that_is_too_large_to_read_is_named(folder):
    (folder / "scenarios/z.yml").touch()
    os.truncate(folder / "scenarios/z.yml", 5 * 10**6 + 1)
    with pytest.raises(PackError, match="^z.yml: more than 5 MB. Teruji does not read that much$"):
        Pack(folder)


def test_a_missing_file_is_named(folder):
    (folder / "rules.yaml").unlink()
    with pytest.raises(PackError, match="^rules.yaml: .*No such file"):
        Pack(folder)


def test_a_file_may_be_large_by_itself():
    assert load_yaml(f"a: {'x' * 2_000_000}") == {"a": "x" * 2_000_000}


def test_an_alias_stands_for_what_it_names():
    assert load_yaml("a: &a {x: [1, 2]}\nb: *a\nc: {<<: *a, y: 3}") == {
        "a": {"x": [1, 2]}, "b": {"x": [1, 2]}, "c": {"x": [1, 2], "y": 3},
    }  # fmt: skip


@pytest.mark.parametrize("line", ["format: 2", "kind: web-frontend"])
def test_a_pack_it_cannot_run_is_refused(folder, line):
    app = yaml.safe_load((folder / "app.yaml").read_text())
    (folder / "app.yaml").write_text(yaml.safe_dump({**app, **yaml.safe_load(line)}))
    with pytest.raises(PackError, match="is not supported"):
        Pack(folder)


def test_a_corrected_api_file_or_dockerfile_is_checked_with_every_scenario(folder):
    passed, settled = SimpleNamespace(passed=True, traffic=list), set()
    kit = SimpleNamespace(build=lambda *_: None, snapshot=lambda _: {"t": "x"}, run=lambda *_: passed)
    runs = [check(kit, Pack(folder), folder, settled)["runs"] for _ in range(2)]
    for name in ("openapi.yml", "Dockerfile"):
        (folder / name).write_text("openapi: 3.0.3")
        runs.append(check(kit, Pack(folder), folder, settled)["runs"])
    assert runs == [runs[0], 0, runs[0], runs[0]] and runs[0]


def test_new_code_runs_every_scenario_but_falsifies_none_again(folder):
    record = {"step": "proof", "status": 404, "body": None, "race": False}
    tampered, settled = [], set()

    def run(scenario, build, tamper=None):
        tampered.extend([tamper] if tamper else [])
        return SimpleNamespace(passed=not tamper, traffic=lambda: [record])

    kit = SimpleNamespace(build=lambda *_: None, snapshot=lambda _: {"t": "x"}, run=run)
    runs = [check(kit, Pack(folder), folder, settled, version=v)["runs"] for v in ("one", "one", "two")]
    assert runs == [6, 0, 3] and len(tampered) == 3


def test_a_step_that_demands_its_status_never_runs_with_a_false_one(folder):
    record = {"step": "proof", "status": 200, "body": {}, "race": False}
    demands = {"proof": {**STEPS["proof"], "test": "current.res.status == 200 && len(current.res.body) == 0"}}
    scenario(folder / "hidden/carol.yml", steps=demands)
    tampered = {"body": [], "status": []}

    def run(scenario, build, tamper=None):
        if tamper:
            tampered[tamper[1]].append(scenario.id)
        return SimpleNamespace(passed=not tamper, traffic=lambda: [record])

    kit = SimpleNamespace(build=lambda *_: None, snapshot=lambda _: {"t": "x"}, run=run)
    assert check(kit, Pack(folder), folder, workers=1)["runs"] == 8
    assert tampered == {"body": ["bob", "carol", "visitor"], "status": ["bob", "visitor"]}


def test_a_step_that_only_the_prelude_has_can_run_with_a_false_status(folder):
    assert not demands_status(Pack(folder).scenarios[0], "proof-login")


def test_a_check_keeps_what_passed_while_it_runs(folder, monkeypatch):
    record = {"step": "proof", "status": 404, "body": None, "race": False}
    ran, told, stop, settled = [], [], [5], set()

    def run(scenario, build, tamper=None):
        if [len(ran)] == stop:
            raise KeyboardInterrupt
        ran.append((scenario.id, tamper))
        return SimpleNamespace(passed=not tamper, traffic=lambda: [record])

    kit = SimpleNamespace(build=lambda *_: None, snapshot=lambda _: {"t": "x"}, run=run)
    monkeypatch.setattr("teruji.check.PART", 1)
    with pytest.raises(KeyboardInterrupt):
        check(kit, Pack(folder), folder, settled, workers=1, progress=lambda *counts: told.append(counts))
    assert told == [(1, 3), (2, 3)]
    ran.clear(), stop.clear()
    assert check(kit, Pack(folder), folder, settled, workers=1)["runs"] == 2 and len({s for s, _ in ran}) == 1


@pytest.mark.parametrize(
    ("file", "change", "falsified"),
    [
        # Nothing compares a falsified run with the API description or looks at its tables
        ("app.yaml", {"ignore_tables": ["cache"]}, 0),
        ("app.yaml", {"docs": ["README.md"]}, 0),
        ("app.yaml", {"openapi": "api.yml"}, 0),
        ("openapi.yml", "openapi: 3.0.3", 0),
        ("app.yaml", {"env": {"MODE": "test"}}, 3),
        ("app.yaml", {"migrate": "y"}, 3),
        ("app.yaml", {"crash_patterns": ["panic"]}, 3),
        ("Dockerfile", "FROM scratch", 3),
    ],
)
def test_a_changed_profile_falsifies_every_scenario_again_only_if_that_could_end_differently(
    folder, file, change, falsified
):
    record = {"step": "proof", "status": 404, "body": None, "race": False}
    noticing = SimpleNamespace(passed=True, traffic=lambda: [record])
    kit = SimpleNamespace(
        build=lambda *_: None,
        snapshot=lambda _: {"t": "x"},
        run=lambda scenario, build, tamper=None: SimpleNamespace(passed=False) if tamper else noticing,
    )
    settled = set()
    assert check(kit, Pack(folder), folder, settled)["runs"] == 6
    (folder / "api.yml").write_text((folder / "openapi.yml").read_text())
    if isinstance(change, dict):
        change = yaml.safe_dump(yaml.safe_load((folder / file).read_text()) | change)
    (folder / file).write_text(change)
    assert check(kit, Pack(folder), folder, settled)["runs"] == 3 + falsified


def test_tables_that_two_resets_fill_differently_are_named(folder):
    resets = iter([{"posts": "a", "cache": "b", "stamps": "c"}, {"posts": "a", "cache": "x", "visits": "y"}])
    passed = SimpleNamespace(passed=True, traffic=list)
    kit = SimpleNamespace(build=lambda *_: None, snapshot=lambda _: next(resets), run=lambda *_: passed)
    assert check(kit, Pack(folder), folder)["problems"] == ["two resets gave different data: cache, stamps, visits"]


def test_an_app_that_keeps_its_data_elsewhere_is_noticed(folder):
    kit = SimpleNamespace(build=lambda *_: None, snapshot=lambda _: {})
    assert "keeps its data somewhere else" in check(kit, Pack(folder), folder)["problems"][0]


def test_a_person_can_be_the_source_of_a_rule(folder):
    (folder / "rules.yaml").write_text("private: {source: person, quote: Drafts are private.}")
    assert Pack(folder).guesses(folder / "src") == ["private"]
    (folder / "promises.md").write_text("- 2026-12-23: Drafts are\n  private.\n")
    assert Pack(folder).guesses(folder / "src") == []
