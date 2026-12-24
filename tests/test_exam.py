import time
from types import SimpleNamespace

import pytest

from exam import Copy, Exam, plant, score
from teruji.loop import Settings


def row(copy, n, found=False, fixed=False, wrong=False, merged=None):
    merged = int(fixed or wrong) if merged is None else merged
    return {"copy": copy, "round": n, "found": found, "fixed": fixed, "wrong": wrong, "merged": merged,
            "limited": False, "outcome": "settled", "usd": 1.0, "seconds": 60}  # fmt: skip


def test_a_bug_counts_when_most_runs_agree_but_one_wrong_fix_or_false_alarm_is_enough():
    a, b, c = (Copy(x, "data", [], grade=print, added=x == "c") for x in "abc")
    fine, noisy = Copy("ok-1", "harmless", []), Copy("ok-2", "harmless", [])
    rows = [
        *(row(a, n, found=True, fixed=n < 3) for n in (1, 2, 3)),
        *(row(b, n, found=n == 1, wrong=n == 1) for n in (1, 2, 3)),
        *(row(c, n) for n in (1, 2, 3)),
        *(row(fine, n) for n in (1, 2, 3)),
        *(row(noisy, n, found=n == 2) for n in (1, 2, 3)),
    ]
    text = score(rows, [], [a, b, c, fine, noisy])
    assert "| Found, in most runs of the copy | 1 of 3 |" in text
    assert "| Truly fixed, in most runs of the copy | 1 of 3 |" in text
    assert "| False alarms, in any run | 1 of 2 |" in text
    assert "| Wrong fixes, in any run | 1 of 3 bugs, 3 merged fixes in all |" in text
    assert "| In the added draft and editor code | 0 | 0 | 1 |" in text
    assert "Never found: c." in text and "Runs disagree: a, b." in text


def test_only_complete_rounds_are_scored():
    a, b = Copy("a", "data", [], grade=print), Copy("b", "data", [], grade=print)
    first = [row(a, 1, found=True, fixed=True), row(b, 1, found=True, fixed=True)]
    text = score([*first, row(a, 2, found=True, wrong=True)], [], [a, b])
    assert "2 runs of 2 copies, 1 complete rounds" in text
    assert "| Truly fixed, in most runs of the copy | 2 of 2 |" in text
    assert "not scored: a-2 (wrong fix)." in text
    # A run that broke does not count against the framework, but it is named
    text = score([first[0]], [("b", 1)], [a, b])
    assert "| 1 of 1 |" in text and "Broke and are not scored: b-1." in text
    assert score([first[0]], [], [a, b]).startswith("PARTIAL")
    assert score([], [], [a, b])


def test_a_bug_must_match_the_code_once(tmp_path):
    (tmp_path / "app.py").write_text("x = 1\nx = 1\ny = 2\n")
    plant(Copy("a", "data", [("app.py", "y = 2", "y = 3")]), tmp_path)
    assert "y = 3" in (tmp_path / "app.py").read_text()
    with pytest.raises(ValueError, match="2 times"):
        plant(Copy("a", "data", [("app.py", "x = 1", "x = 3")]), tmp_path)


def test_a_run_that_breaks_is_continued_once_and_finished_runs_are_kept(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app/main.py").write_text("x = 1\n")
    copies = [Copy(f"ok-{n}", "harmless", [("main.py", "x = 1", f"y = {n}")]) for n in range(3)]
    exam = Exam(copies, SimpleNamespace(dir=tmp_path), tmp_path / "app", tmp_path / "exam")
    exam.pause, calls = 0, []
    exam.repo(None, "clean")  # `--verify` leaves files in the folder before the first run

    names = {exam.run_id(c, n): f"{c.id}-{n}" for c in copies for n in (1, 2)}
    assert not any(c.id in run_id for c in copies for run_id in names)

    def run_pack(store, run_id, pack, repo, work):
        calls.append(names[run_id])
        assert not any(c.id in f"{repo.path} {work}" for c in copies)
        assert repo.git("log", "--format=%s", "main").split("\n") == ["Blog API", ""]
        if calls[-1] == "ok-1-1" and calls.count("ok-1-1") == 1:
            outcome = "stopped: SetupError: gone"
        elif calls[-1] == "ok-2-1" and calls.count("ok-2-1") == 1:
            raise OSError("docker")
        else:
            outcome = "settled"
        work.mkdir(parents=True, exist_ok=True)
        store.update("runs", run_id, finished=time.time(), outcome=outcome)
        return outcome

    exam.run(run_pack, Settings(), rounds=1, parallel=1, budget=500)
    assert sorted(calls) == ["ok-0-1", "ok-1-1", "ok-1-1", "ok-2-1", "ok-2-1"]
    rows, unfinished = exam.results()
    assert len(rows) == 3 and unfinished == []
    exam.run(run_pack, Settings(), rounds=1, parallel=3, budget=500)
    assert len(calls) == 5
    exam.run(run_pack, Settings(max_usd=5), rounds=2, parallel=3, budget=10)
    assert len(calls) == 5
