import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import count
from types import SimpleNamespace

import pytest
from fakes import FakeKit, app, make_fixing_loop, make_loop

from teruji.kit import AppWontStart, Build, Kit, Result, docker
from teruji.loop import ESTIMATE_RUNS, RERUNS
from teruji.report import report
from teruji.store import Store


def bugs(loop):
    return [dict(b) for b in loop.store.rows("select * from bugs order by id")]


def test_a_clean_app_settles_after_five_passes_each(repo, tmp_path):
    loop = make_loop(repo, tmp_path, repo.sha("main"))
    assert loop.run() == "settled"
    assert sorted(loop.kit.calls) == sorted("abc" * 5)
    assert bugs(loop) == []


def test_picks_fewest_passes_then_failed_then_least_recent(repo, tmp_path):
    loop = make_loop(repo, tmp_path, repo.sha("main"), workers=1)

    def result(name, passed, head=loop.head):
        loop.store.add("results", run_id="r1", head=head, scenario=name, purpose="clean", passed=passed,
                       failures=[], seconds=0, evidence="")  # fmt: skip

    assert loop.picks()[:3] == ["a", "b", "c"]
    result("a", True)
    assert loop.picks()[:3] == ["b", "c", "a"]
    result("c", False, head="older")
    assert loop.picks()[:2] == ["c", "b"]


def test_a_bug_that_always_fails(repo, tmp_path):
    loop = make_loop(repo, tmp_path, app(repo, tmp_path, {"b": 1}))
    assert loop.run() == "settled"
    (bug,) = bugs(loop)
    assert (bug["scenario"], bug["label"], bug["passes"], bug["state"]) == ("b", "always", 5, "parked")
    assert loop.kit.calls.count("a") == loop.kit.calls.count("c") == 5


def test_a_bug_that_sometimes_fails(repo, tmp_path):
    loop = make_loop(repo, tmp_path, app(repo, tmp_path, {"b": 0.4}), FakeKit(seed=3))
    loop.run()
    (bug,) = bugs(loop)
    assert bug["label"] == "sometimes"
    assert 0 < bug["failure_rate"] < 1 and bug["passes"] >= 5
    assert len(loop.outcomes(bug, "estimate")) == ESTIMATE_RUNS


def test_a_failure_that_never_comes_back_is_only_reported(repo, tmp_path):
    loop, agents = make_fixing_loop(repo, tmp_path, {}, [{}], names="b", workers=1)
    real, times = loop.kit.run, count(1)
    loop.kit.run = lambda scenario, _, tamper=None: real(scenario, {"b": next(times) == 1}, tamper)
    assert loop.run() == "settled"
    (bug,) = bugs(loop)
    assert (bug["label"], bug["failure_rate"], bug["state"]) == ("sometimes", 0, "parked")
    said = r"Not fixed: it failed in 1 of 2\d runs, but in none of the last 20, so no fix could be proven\n"
    assert re.search(said, report(loop.store, "r1")) and "Fails in" not in report(loop.store, "r1")
    assert agents.asked == []


def test_a_failure_drops_the_runs_that_are_still_waiting(repo, tmp_path, monkeypatch):
    loop = make_loop(repo, tmp_path, app(repo, tmp_path, {"a": 1}), workers=2)
    jobs, dropped, run = [], threading.Event(), loop.kit.run

    class Pool(ThreadPoolExecutor):
        def submit(self, *args):
            job = super().submit(*args)
            jobs.append(job)
            job.add_done_callback(lambda job: job.cancelled() and job is jobs[-1] and dropped.set())
            return job

    def play(scenario, build):
        # `a` fails at once. The others last until the last waiting run is dropped, or for a while if none ever is
        if scenario.id != "a":
            dropped.wait(timeout=1)
        return run(scenario, build)

    monkeypatch.setattr("teruji.loop.ThreadPoolExecutor", Pool)
    loop.kit.run = play
    worker = threading.Thread(target=loop.step, daemon=True)
    worker.start()
    worker.join(timeout=30)
    assert not worker.is_alive()
    # At most `a`, the run next to it, and the one that took the place of `a` before the rest was dropped
    assert len(jobs) == 8 and len(loop.kit.calls) <= 3


def test_two_scenarios_with_one_cause_get_a_bug_each(repo, tmp_path):
    loop = make_loop(repo, tmp_path, app(repo, tmp_path, {"a": 1, "b": 1}))
    assert loop.run() == "settled"
    assert sorted(b["scenario"] for b in bugs(loop)) == ["a", "b"]


def test_the_last_search_finds_what_only_a_hidden_scenario_notices(repo, tmp_path):
    loop = make_loop(repo, tmp_path, app(repo, tmp_path, {"y": 1}), hidden="xyz", workers=1)
    assert loop.run() == "settled"
    (bug,) = bugs(loop)
    assert (bug["scenario"], bug["rule"], bug["label"], bug["state"]) == ("y", "rule", "always", "parked")
    # Hidden scenarios wait until the others are settled, and run once
    assert sorted(loop.kit.calls[:15]) == sorted("abc" * 5)
    assert Counter(loop.kit.calls[15:]) == {"x": 1, "y": 1 + RERUNS, "z": 1}


def test_the_last_search_can_be_turned_off(repo, tmp_path):
    loop = make_loop(repo, tmp_path, app(repo, tmp_path, {"y": 1}), hidden="xyz", hidden_passes=0)
    assert loop.run() == "settled"
    assert bugs(loop) == [] and set(loop.kit.calls) == set("abc")


def test_broken_setup_stops_the_run_without_reporting_a_bug(repo, tmp_path):
    loop = make_loop(repo, tmp_path, repo.sha("main"), workers=1)
    loop.step()
    loop.kit.broken = True
    assert loop.run() == "stopped: RuntimeError: database is gone"
    assert bugs(loop) == []
    assert "Traceback (most recent call last)" in (tmp_path / "work/error.txt").read_text()
    loop.kit.broken = False
    loop.store.reopen("r1")
    assert loop.run() == "settled"
    loop.store.reopen("r1")
    assert loop.info["finished"]
    assert loop.run() == "settled"


def test_a_docker_that_hangs_is_reported_without_the_values_that_the_app_runs_with(repo, tmp_path, monkeypatch):
    (tmp_path / "docker").write_text("#!/bin/sh\nexec sleep 9\n")
    (tmp_path / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    loop = make_loop(repo, tmp_path, repo.sha("main"))
    start = ["run", "--rm", "--name", "teruji-r1-migrate-1", "-e", "KEY=made-up-7261", "image"]
    loop.kit.build = lambda *_: docker(*start, timeout=0.2)
    assert loop.run() == "stopped: TooSlow: docker run teruji-r1-migrate-1 did not end within 0.2 seconds"
    saved = [p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()]
    assert b"made-up-7261" not in b"".join([*saved, report(loop.store, "r1").encode()])


def test_a_late_answer_counts_only_when_nothing_else_ran():
    """A test is late here when another one runs beside it, as on a busy computer. One called `hang` always is."""
    kit, inside, calls = object.__new__(Kit), [], []
    kit.turns, kit.busy, kit.single, kit.hangs = threading.Condition(), 0, 0, set()

    def once(scenario, build, tamper):
        calls.append(scenario.id)
        inside.append(scenario.id)
        time.sleep(0.01)
        late = len(inside) > 1 or scenario.id.startswith("hang")
        inside.remove(scenario.id)
        return Result([{"validator": "time", "message": "no result after 60 seconds"}] if late else [])

    def failed(names):
        with ThreadPoolExecutor(5) as pool:
            results = pool.map(lambda name: kit.run(SimpleNamespace(id=name), Build("v1", "x")), names)
            return [name for name, result in zip(names, results, strict=True) if not result.passed]

    kit._once = once
    assert failed([name for n in range(5) for name in (f"a{n}", "hang", f"b{n}", f"c{n}")]) == ["hang"] * 5
    assert calls.count("hang") == 5 + 1  # that it also is late when it runs alone has to be seen only once
    assert len(calls) > 20 + 1
    calls.clear(), kit.hangs.clear()
    assert len(failed([f"hang{n}" for n in range(20)])) == 20 and len(calls) == 20 + 5


@pytest.mark.parametrize(
    ("stage", "hangs", "started", "seconds"),
    [("build", "build", False, 1.5), ("build", "build", True, 1), ("migrate", "run", False, 1)],
)
def test_a_step_of_the_app_that_never_ends_is_the_fault_of_the_app(
    tmp_path, monkeypatch, stage, hangs, started, seconds
):  # fmt: skip
    # So a fix that brings it is rejected, and does not end the run
    (tmp_path / "docker").write_text(
        f'#!/bin/sh\necho "$@" >> {tmp_path}/calls\n'
        f'case $1 in {hangs}) echo "Continue? [y/N]"; exec sleep 9;; inspect) echo true;; esac\n'
    )
    (tmp_path / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    monkeypatch.setitem(docker.__kwdefaults__, "timeout", 1)
    monkeypatch.setattr("teruji.kit.FIRST_BUILD_SECONDS", 1.5)
    kit = object.__new__(Kit)
    kit.started = started
    kit.name, kit.password, kit.app = "teruji-r1", "x", {"env": {}, "migrate": "./migrate"}
    kit.pack, kit.sql = SimpleNamespace(dir=tmp_path), lambda _: None
    with pytest.raises(AppWontStart) as caught:
        kit.build(tmp_path, "v1")
    said = f"The `{stage}` step of the app did not end within {seconds} seconds. Its output:\nContinue? [y/N]"
    assert (caught.value.stage, str(caught.value)) == (stage, said)
    assert stage == "build" or "rm -f teruji-r1-migrate-" in (tmp_path / "calls").read_text()


def test_an_app_that_does_not_start_stops_the_run_in_its_own_words(repo, tmp_path):
    tree = repo.export(repo.sha("main"), tmp_path / "broken")
    (tree / "app/main.py").write_text("BUGS = syntax error")
    loop = make_loop(repo, tmp_path, repo.commit(repo.sha("main"), tree, "Break the app"))
    assert loop.run() == "stopped: start failed: syntax error"  # and not the name of an error in Teruji's code
    assert not (tmp_path / "work/error.txt").exists() and bugs(loop) == []


def test_limits(repo, tmp_path):
    loop = make_loop(repo, tmp_path, repo.sha("main"), max_usd=2)
    loop.store.add("costs", run_id="r1", role="fixer", model="m", usd=2.5)
    assert loop.run() == "money limit"
    assert make_loop(repo, tmp_path, repo.sha("main"), run_id="r2", max_hours=0).run() == "time limit"


def test_costs_that_add_up_to_the_limit_end_the_run(repo, tmp_path):
    """For a computer, 0.7 + 0.1 is a hair less than 0.8."""
    loop = make_loop(repo, tmp_path, repo.sha("main"), max_usd=0.8)
    for usd in (0.7, 0.1):
        loop.store.add("costs", run_id="r1", role="fixer", model="m", usd=usd)
    assert loop.run() == "money limit"


class Killed(BaseException):
    pass


@pytest.mark.parametrize("before", [True, False])
def test_killed_at_every_save_and_resumed(repo, tmp_path, before):
    head = app(repo, tmp_path, {"b": 1, "y": 1})
    plain = make_loop(repo, tmp_path, head, run_id="plain", hidden="xyz", workers=1)
    plain.run()
    saves = plain.store.row("select count(*) as n from results")["n"] + 6  # two bugs, their labels, their parking

    for n in range(saves):
        run_id, store = f"kill{n}", Store(tmp_path / "runs")
        loop = make_loop(repo, tmp_path, head, run_id=run_id, store=store, hidden="xyz", workers=1)
        left = n

        def dying(real, before=before):
            def call(*args, **kwargs):
                nonlocal left
                left -= 1
                if left < 0 and before:
                    raise Killed
                done = real(*args, **kwargs)
                if left < 0:
                    raise Killed
                return done

            return call

        store.add, store.update = dying(store.add), dying(store.update)
        with pytest.raises(Killed):
            loop.run()
        again = make_loop(repo, tmp_path, head, run_id=run_id, hidden="xyz", workers=1)
        assert again.run() == "settled"
        rows = again.store.rows("select scenario, purpose from results where run_id = ?", run_id)
        done = Counter(tuple(r) for r in rows)
        # More than this would mean that a saved result was measured again
        assert done["a", "clean"] == done["c", "clean"] == 5
        assert done["x", "search"] == done["y", "search"] == done["z", "search"] == 1
        assert done["b", "confirm"] == done["y", "confirm"] == RERUNS
        found = again.store.rows("select scenario, state from bugs where run_id = ? order by id", run_id)
        assert [tuple(b) for b in found] == [("b", "parked"), ("y", "parked")]


def test_time_between_a_stop_and_a_restart_does_not_count(repo, tmp_path):
    loop = make_loop(repo, tmp_path, repo.sha("main"), max_hours=1)
    loop.step()
    day = 24 * 3600
    loop.store.db.execute("update runs set started = started - ?", (day,))
    loop.store.db.execute("update results set at = at - ?", (day,))
    loop.store.reopen("r1")
    assert loop.run() == "settled"
    assert loop.info["finished"] - loop.info["started"] < 60
