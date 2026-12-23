import json
import sys
from unittest.mock import Mock

import pytest

from teruji import cli
from teruji.store import Store


@pytest.mark.parametrize(("given", "limit"), [([], 2), (["--max-usd", "5"], 5)])
def test_a_resumed_run_keeps_every_limit_that_is_not_given(tmp_path, monkeypatch, given, limit):
    store = Store(tmp_path / "teruji.db")
    store.start_run("r1", "pack", "repo", "head", {"max_usd": 2, "passes": 1})
    store.update("runs", "r1", finished=1, outcome="money limit")
    (tmp_path / "r1").mkdir()
    for name in ("Pack", "Repo", "run_pack"):
        monkeypatch.setattr(cli, name, Mock())
    monkeypatch.setattr(sys, "argv", ["teruji", "--state", str(tmp_path), "run", "--resume", "r1", *given])
    assert cli.main() == 0
    assert json.loads(store.row("select settings from runs")["settings"]) == {"max_usd": limit, "passes": 1}
