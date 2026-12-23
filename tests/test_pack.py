import pytest
import yaml

from teruji.pack import Pack, PackError

STEPS = {"proof": {"req": {"/x": {"get": {"body": None}}}, "test": "current.res.status == 404"}}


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
        ({"steps": [STEPS["proof"]]}, "mapping of named steps"),
    ],
)
def test_reports_a_bad_scenario(folder, changes, expected):
    scenario(folder / "scenarios/bob.yml", **changes)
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
