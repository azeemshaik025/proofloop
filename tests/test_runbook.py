import subprocess
from types import SimpleNamespace

import pytest
import yaml

from teruji.kit import Kit, runbook
from teruji.pack import Pack, PackError

PROOF = {"req": {"/x": {"get": {"body": None}}}, "test": "current.res.status == 404"}


def book(folder, steps, prelude=None):
    (folder / "bob.yml").write_text(yaml.safe_dump({"desc": "bob", "labels": ["private"], "steps": steps}))
    return runbook(folder / "bob.yml", {"prelude": prelude or {}}, "http://app", "postgres://db", "openapi.yml")


def test_a_scenario_gets_the_login_steps_that_it_names(tmp_path):
    steps = book(tmp_path, {"proof": PROOF | {"desc": "as alice"}}, {"alice": PROOF, "carol": PROOF})["steps"]
    assert list(steps) == ["alice", "proof"]


def test_a_race_step_starts_with_the_shell_that_every_computer_has(tmp_path):
    race = {"exec": {"command": "race", "stdin": "{}"}, "test": "true"}
    step = book(tmp_path, {"proof": race})["steps"]["proof"]
    assert step["exec"] == {"command": "TERUJI_STEP=proof race", "stdin": "{}", "shell": "sh"}


def test_a_step_name_cannot_carry_a_command(tmp_path):
    name = "proof; touch x; echo"
    race = {"exec": {"command": "race", "stdin": "{}"}, "test": "true"}
    with pytest.raises(PackError, match="bob.yml: step 'proof; touch x; echo': a name has only letters"):
        book(tmp_path, {name: race})
    with pytest.raises(PackError, match="a name has only letters"):
        book(tmp_path, {"proof": PROOF | {"desc": name}}, {name: race})


def test_a_login_step_cannot_do_what_a_step_of_a_scenario_cannot(tmp_path):
    with pytest.raises(PackError, match="step alice: unknown key `dump`"):
        book(tmp_path, {"proof": PROOF | {"desc": "as alice"}}, {"alice": {"dump": {"expr": "1", "out": "/etc/x"}}})


def test_a_header_value_keeps_its_quotes(tmp_path):
    etag = "{{ steps.first.res.headers.Etag[0] }}"
    headers = {"If-Match": '"abc"', "If-None-Match": etag, "X-Name": "'abc'", "Accept": "text/plain", "X-Count": 5}
    request = {"/x": {"get": {"body": None, "headers": headers}}}
    sent = book(tmp_path, {"proof": PROOF | {"req": request}})["steps"]["proof"]["req"]["/x"]["get"]["headers"]
    # runn takes the quotes off '"abc"' but not off '"abc" ', and sends no space
    assert sent == {"If-Match": '"abc" ', "If-None-Match": etag + " ", "X-Name": "'abc' ", "Accept": "text/plain"} | {
        "X-Count": 5,
        "X-Teruji-Step": "proof",
    }


def test_runn_does_not_follow_a_redirect(tmp_path):
    assert book(tmp_path, {"proof": PROOF})["runners"]["req"]["notFollowRedirect"] is True


def test_runn_gets_nothing_of_the_persons_environment(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(subprocess, "run", lambda *_, env, **how: seen.update(env) or SimpleNamespace(returncode=0))
    monkeypatch.setenv("GITHUB_TOKEN", "a token")
    assert Kit._runn(SimpleNamespace(runn="runn", bin=tmp_path / "bin"), tmp_path / "t", "http://app") == []
    assert seen == {"PATH": "../bin:/bin", "TERUJI_URL": "http://app"}


def test_an_api_file_that_points_outside_itself_starts_nothing(tmp_path, monkeypatch):
    (tmp_path / "app.yaml").write_text("{openapi: openapi.yml}")
    (tmp_path / "rules.yaml").write_text("{}")
    (tmp_path / "openapi.yml").write_text("paths: {/x: {$ref: 'http://example.com/x.yml'}}")
    monkeypatch.setattr("teruji.kit.docker", lambda *args, **how: pytest.fail("Docker was used"))
    with pytest.raises(PackError, match="a `\\$ref` must start with `#`"):
        Kit(Pack(tmp_path), "run", tmp_path / "out")
