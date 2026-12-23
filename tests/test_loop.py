import threading
from collections import Counter

import pytest
from fakes import FakeKit, app, make_loop

from teruji.loop import ESTIMATE_RUNS, RERUNS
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


def test_a_bug_too_rare_to_measure_needs_59_passes(repo, tmp_path):
    loop = make_loop(repo, tmp_path, app(repo, tmp_path, {"b": 1}), names="b", workers=1)
    loop.step()
    loop.kit.run = lambda scenario, build, run=loop.kit.run: run(scenario, {})
    loop.step()
    for _ in range(3):
        loop.step()
    (bug,) = bugs(loop)
    assert (bug["label"], bug["failure_rate"], bug["passes"]) == ("sometimes", 0, 59)


def test_a_failure_drops_the_runs_that_are_still_waiting(repo, tmp_path):
    loop = make_loop(repo, tmp_path, app(repo, tmp_path, {"a": 1}), FakeKit(delay=0.02), workers=2)
    worker = threading.Thread(target=loop.step, daemon=True)
    worker.start()
    worker.join(timeout=3)
    assert not worker.is_alive()
    assert len(loop.kit.calls) < 6


def test_two_scenarios_with_one_cause_get_a_bug_each(repo, tmp_path):
    loop = make_loop(repo, tmp_path, app(repo, tmp_path, {"a": 1, "b": 1}))
    assert loop.run() == "settled"
    assert sorted(b["scenario"] for b in bugs(loop)) == ["a", "b"]


def test_broken_setup_stops_the_run_without_reporting_a_bug(repo, tmp_path):
    loop = make_loop(repo, tmp_path, repo.sha("main"), workers=1)
    loop.step()
    loop.kit.broken = True
    assert loop.run() == "stopped: RuntimeError: database is gone"
    assert bugs(loop) == []
    loop.kit.broken = False
    loop.store.reopen("r1")
    assert loop.run() == "settled"
    loop.store.reopen("r1")
    assert loop.info["finished"]
    assert loop.run() == "settled"


def test_limits(repo, tmp_path):
    loop = make_loop(repo, tmp_path, repo.sha("main"), max_usd=2)
    loop.store.add("costs", run_id="r1", role="fixer", model="m", usd=2.5)
    assert loop.run() == "money limit"
    assert make_loop(repo, tmp_path, repo.sha("main"), run_id="r2", max_hours=0).run() == "time limit"


class Killed(BaseException):
    pass


@pytest.mark.parametrize("before", [True, False])
def test_killed_at_every_save_and_resumed(repo, tmp_path, before):
    head = app(repo, tmp_path, {"b": 1})
    plain = make_loop(repo, tmp_path, head, run_id="plain", workers=1)
    plain.run()
    saves = plain.store.row("select count(*) as n from results")["n"] + 3  # one bug, its label, its parking

    for n in range(saves):
        run_id, store = f"kill{n}", Store(tmp_path / "teruji.db")
        loop = make_loop(repo, tmp_path, head, run_id=run_id, store=store, workers=1)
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
        again = make_loop(repo, tmp_path, head, run_id=run_id, workers=1)
        assert again.run() == "settled"
        rows = again.store.rows("select scenario, purpose from results where run_id = ?", run_id)
        done = Counter(tuple(r) for r in rows)
        # More than this would mean that a saved result was measured again
        assert done["a", "clean"] == done["c", "clean"] == 5
        assert done["b", "confirm"] == RERUNS
        assert [b["state"] for b in again.store.rows("select state from bugs where run_id = ?", run_id)] == ["parked"]


def test_time_between_a_stop_and_a_restart_does_not_count(repo, tmp_path):
    loop = make_loop(repo, tmp_path, repo.sha("main"), max_hours=1)
    loop.step()
    day = 24 * 3600
    loop.store.db.execute("update runs set started = started - ?", (day,))
    loop.store.db.execute("update results set at = at - ?", (day,))
    loop.store.reopen("r1")
    assert loop.run() == "settled"
    assert loop.info["finished"] - loop.info["started"] < 60
