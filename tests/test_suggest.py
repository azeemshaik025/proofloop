import json

import pytest
import yaml
from fakes import FakeKit, make_fixing_loop

from teruji.pack import Pack
from teruji.report import report
from teruji.suggest import MAX_CASES, Suggester


def scenario(path, request="/a", rule="rule", **steps):
    path.parent.mkdir(parents=True, exist_ok=True)
    proof = {"req": {request: {"get": {"body": None}}}, "test": "current.res.status == 200"}
    path.write_text(yaml.safe_dump({"desc": path.stem, "labels": [rule], "steps": {**steps, "proof": proof}}))


@pytest.fixture
def pack(tmp_path):
    folder = tmp_path / "pack"
    scenario(folder / "scenarios/rule--one.yml")
    scenario(folder / "hidden/rule--two.yml", "/b")
    scenario(folder / "hidden/rule--three.yml", "/c")
    (folder / "app.yaml").write_text("{port: 80, health: /, migrate: x, env: {}, openapi: openapi.yml, source: [app]}")
    (folder / "openapi.yml").write_text("openapi: 3.1.0")
    (folder / "rules.yaml").write_text("rule: {source: docs, quote: Be right.}")
    Pack(folder).lock()
    return Pack(folder)


def writes(**files):
    def turn(work):
        for name, request in files.items():
            scenario(work / f"cases/rule--{name}.yml", request)

    return turn


def studied(repo, tmp_path, pack, *turns, bugs=None, fixed=None, **settings):
    """A run that finds and fixes `b`, then asks for suggestions."""
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1, **(bugs or {})}, [fixed or {}, *turns], **settings)
    loop.suggest = Suggester(agents, pack)
    assert loop.run() == "settled"
    return loop, agents


def cases(loop):
    return {c["name"]: c for c in loop.suggested()}


def test_a_suggestion_is_kept_for_a_person_and_changes_nothing_else(repo, tmp_path, pack):
    loop, agents = studied(repo, tmp_path, pack, writes(new="/new"), max_usd=4)
    assert agents.limits == [("fixer", 3), ("reviewer", 3), ("suggester", 2.5)]
    path = pack.dir / "discovered/rule--new.yml"
    assert path.read_text().startswith("# Suggested in run r1 after fixing b. Passes now.\n")
    assert yaml.safe_load(path.read_text())["labels"] == ["rule"]
    assert Pack(pack.dir).changed_since_lock() == [] and Pack(pack.dir).problems() == []
    assert not loop.store.rows("select * from results where scenario = 'rule--new'")
    assert loop.store.spent("r1") == 2.5


def test_a_failure_that_a_fix_brought_in_is_told_apart(repo, tmp_path, pack):
    before, after = {"rule--old": 1}, {"rule--old": 1, "rule--new": 1}
    turn = writes(old="/old", new="/new", fine="/fine")
    loop, _ = studied(repo, tmp_path, pack, turn, turn, bugs=before, fixed=after)
    found = cases(loop)
    assert [(found[f"rule--{n}"]["now"], found[f"rule--{n}"]["before"]) for n in ("old", "new", "fine")] == [
        (5, 5), (5, 0), (0, 0),
    ]  # fmt: skip
    text = report(loop.store, "r1")
    assert text.index("rule--new.yml") < text.index("rule--old.yml") < text.index("rule--fine.yml")
    assert "passed before the fixes of this run" in text


def test_no_session_gets_the_values_that_the_app_runs_with(repo, tmp_path, pack):
    app = yaml.safe_load((pack.dir / "app.yaml").read_text())
    login = {"req": {"/login": {"post": {"body": None}}}}
    app |= {"env": {"KEY": "made-up-7261"}, "seed": "KEY=made-up-7261 seed", "prelude": {"ann": login}}
    (pack.dir / "app.yaml").write_text(yaml.safe_dump(app))
    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, [{}, writes(new="/new")])
    got, ask = {}, agents.ask

    def seen(role, *said, **options):
        files = [p for name in ("work", "evidence", "notes") for p in options[name].rglob("*") if p.is_file()]
        got[role] = json.dumps(said) + "".join(p.read_text() for p in files)
        return ask(role, *said, **options)

    agents.ask, loop.suggest = seen, Suggester(agents, Pack(pack.dir))
    loop.run()
    assert got.keys() == {"fixer", "reviewer", "suggester"} and "/login" in got["suggester"]
    assert not [role for role, text in got.items() if "made-up-7261" in text]


def test_unusable_suggestions_go_back_once_and_are_then_dropped(repo, tmp_path, pack):
    def bad(work):
        scenario(work / "cases/rule--copy.yml", "/b")
        scenario(work / "cases/rule--one.yml", "/other")
        scenario(work / "cases/else--where.yml", "/w", rule="else")
        scenario(work / "cases/misnamed.yml", "/m")
        scenario(work / "cases/rule--blind.yml", "/blind")

    def corrected(work):
        for path in (work / "cases").glob("*.yml"):
            if path.stem != "rule--copy":
                path.unlink()
        scenario(work / "cases/rule--good.yml", "/good")

    loop, agents = make_fixing_loop(repo, tmp_path, {"b": 1}, [{}, bad, corrected])
    loop.kit, loop.suggest = FakeKit(blind={"rule--blind"}), Suggester(agents, pack)
    assert loop.run() == "settled"
    asked = agents.asked[-1][1]
    for problem in ("same requests as rule--two", "name is taken", "id of one rule", "file name", "are false"):
        assert problem in asked
    assert [p.stem for p in (pack.dir / "discovered").iterdir()] == ["rule--good"]
    assert "same requests" in cases(loop)["rule--copy"]["problem"]
    assert "1 suggestion could not be used" in report(loop.store, "r1")


def test_a_broken_setup_step_is_not_a_finding(repo, tmp_path, pack):
    loop, agents = make_fixing_loop(
        repo, tmp_path, {"b": 1, "rule--new": 1}, [{"rule--new": 1}, *[writes(new="/n")] * 2]
    )
    loop.kit, loop.suggest = FakeKit(failing_step="login"), Suggester(agents, pack)
    loop.run()
    assert "step login fails" in cases(loop)["rule--new"]["problem"]
    assert not (pack.dir / "discovered").exists()


def test_no_more_than_the_limit_is_kept(repo, tmp_path, pack):
    loop, _ = studied(repo, tmp_path, pack, writes(**{f"n{i}": f"/{i}" for i in range(MAX_CASES + 2)}))
    assert len(list((pack.dir / "discovered").iterdir())) == MAX_CASES


def test_nothing_to_suggest_is_asked_once_per_fix(repo, tmp_path, pack):
    loop, agents = studied(repo, tmp_path, pack, writes())
    assert loop.suggested() == []
    loop.store.reopen("r1")
    loop.run()
    assert [role for role, *_ in agents.asked].count("suggester") == 1
    assert "Suggested scenarios" not in report(loop.store, "r1")


def test_what_an_unfinished_agent_wrote_is_still_checked(repo, tmp_path, pack):
    def cut_off(work):
        writes(new="/new")(work)
        return "timeout"

    loop, _ = studied(repo, tmp_path, pack, cut_off)
    assert cases(loop)["rule--new"]["now"] == 0


def test_a_later_run_does_not_suggest_what_waits_for_a_person(repo, tmp_path, pack):
    scenario(pack.dir / "discovered/rule--waiting.yml", "/new")
    loop, agents = studied(repo, tmp_path, pack, writes(new="/new"), writes(new="/new"))
    assert "same requests as rule--waiting" in cases(loop)["rule--new"]["problem"]


def test_a_suggestion_that_is_a_link_is_not_read(repo, tmp_path, pack):
    """The model works in a container, and Teruji reads what it wrote on the computer."""
    (tmp_path / "private").write_text("[default]\nkey = made-up-7261\n")

    def turn(work):
        (work / "cases/rule--new.yml").unlink(missing_ok=True)
        (work / "cases/rule--new.yml").symlink_to(tmp_path / "private")

    loop, _ = studied(repo, tmp_path, pack, turn, turn)
    assert cases(loop)["rule--new"]["problem"] == "it is a link. Write the file itself"
    assert not (pack.dir / "discovered").exists()
