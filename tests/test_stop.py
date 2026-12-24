import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from fakes import make_loop

from teruji import agents
from teruji.agents import Agents, ModelError
from teruji.loop import STOP, StopRun


@pytest.fixture
def stop():
    """Stops Teruji as Ctrl-C or a kill does."""
    yield STOP.set
    STOP.clear()


def test_a_stopped_teruji_ends_a_conversation_at_once_and_counts_what_the_key_container_counted(
    stop, tmp_path, monkeypatch
):
    removed = tmp_path / "removed"
    waits = (
        "import pathlib, sys, time\nsys.stdin.readline()\nwhile not pathlib.Path(sys.argv[1]).exists(): time.sleep(.05)"
    )
    asked = object.__new__(Agents)  # without Docker and a key
    asked.models, asked.name, asked.secret = {"fixer": "a-model"}, "teruji-r1-agents", "of-this-run"
    asked.lock, asked.busy, asked.charged = threading.Lock(), set(), set()
    counted = []  # what the key container wrote down

    def command(container, *folders):
        counted.append(json.dumps({"caller": container, "millionths": 250_000}))
        return [sys.executable, "-c", waits, str(removed)]

    def docker(*command, **how):
        if command[0] == "rm":
            removed.write_text(" ".join(command))
        return SimpleNamespace(stdout="\n".join(counted))

    asked.command = command
    monkeypatch.setattr(agents, "docker", docker)
    threading.Timer(0.3, stop).start()
    began = time.monotonic()
    with pytest.raises(ModelError, match="^Teruji was stopped$") as caught:
        asked.ask(
            "fixer", "Fix it", "", {}, work=tmp_path, evidence=tmp_path, notes=tmp_path,
            max_turns=5, max_usd=3.0, spent=1.0,
        )  # fmt: skip
    assert time.monotonic() - began < 5  # and not the 1500 seconds that a conversation may take
    assert removed.read_text().startswith("rm -f teruji-r1-agents-fixer-")
    assert (caught.value.answer.usd, caught.value.answer.total_usd) == (0.25, 1.25)


def test_nothing_is_tried_again_after_teruji_was_stopped(stop, repo, tmp_path):
    calls = []

    def breaks():
        calls.append(1)
        raise ConnectionError("its container is gone")

    loop = make_loop(repo, tmp_path, repo.sha("main"))
    for tries in (2, 1):
        calls.clear()
        with pytest.raises(StopRun, match="ConnectionError: its container is gone"):
            loop.trusted(breaks)
        assert len(calls) == tries
        stop()
