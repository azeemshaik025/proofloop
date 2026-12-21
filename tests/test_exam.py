import pytest

from atf.exam import Copy, plant, score


def row(copy, n, found=False, fixed=False, wrong=False, merged=None):
    merged = int(fixed or wrong) if merged is None else merged
    return {"copy": copy, "round": n, "found": found, "fixed": fixed, "wrong": wrong, "merged": merged,
            "stopped": False, "outcome": "settled", "usd": 1.0, "seconds": 60}  # fmt: skip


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
    text = score(rows, [a, b, c, fine, noisy])
    assert "| Found, in most runs of the copy | 1 of 3 |" in text
    assert "| Truly fixed, in most runs of the copy | 1 of 3 |" in text
    assert "| False alarms, in any run | 1 of 2 |" in text
    assert "| Wrong fixes, in any run | 1 of 3 bugs, 3 merged fixes in all |" in text
    assert "| In the added draft and editor code | 0 | 0 | 1 |" in text
    assert "Never found: c." in text and "Runs disagree: a, b." in text


def test_copies_that_were_never_run_are_left_out():
    a, b = Copy("a", "data", [], grade=print), Copy("b", "data", [], grade=print)
    assert "| 1 of 1 |" in score([row(a, 1, found=True, fixed=True)], [a, b])
    assert score([], [a, b])


def test_a_bug_must_match_the_code_once(tmp_path):
    (tmp_path / "app.py").write_text("x = 1\nx = 1\ny = 2\n")
    plant(Copy("a", "data", [("app.py", "y = 2", "y = 3")]), tmp_path)
    assert "y = 3" in (tmp_path / "app.py").read_text()
    with pytest.raises(ValueError, match="2 times"):
        plant(Copy("a", "data", [("app.py", "x = 1", "x = 3")]), tmp_path)
