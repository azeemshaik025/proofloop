"""Every model call goes through `Agents.ask`. Another SDK would replace this file and `agent/`."""

import json
import math
import os
import queue
import secrets
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from teruji.agent import keyproxy
from teruji.kit import SetupError, contained, docker, owner
from teruji.loop import STOP

KEY_FILE = Path(os.environ.get("TERUJI_KEY_FILE", "~/.config/teruji/anthropic-key")).expanduser()
MODEL = "claude-opus-5-6"
MODELS = dict.fromkeys(("fixer", "reviewer", "suggester"), MODEL)
READ = ["Read", "Grep", "Glob"]
WRITE = [*READ, "Edit", "Write"]
SECONDS = 1500
STOPPED = "Teruji was stopped"
EXAMPLES = (".example", ".sample", ".template", ".dist")  # a .env file with such an ending holds no secrets
# Without the names of the files: they are the words of the project, and this is said as Teruji
COVERED = (
    "\n\nA file or folder whose name starts with .env may hold secrets. If it looks empty to you, it is not: the app "
    "runs with its real content, and you cannot change it."
)

SUMMARY = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary"],
    "properties": {"summary": {"type": "string", "description": "At most three sentences"}},
}


@dataclass
class Answer:
    data: dict | None  # what the agent returned, or None when it did not finish properly
    problem: str
    usd: float  # this call only
    total_usd: float  # the whole conversation, including earlier calls
    turns: int
    session: str | None
    model: str
    capped: bool = False  # stopped because `max_usd` was used up


class ModelError(SetupError):
    """A conversation broke off, or Teruji was stopped. `answer` holds what it cost until then."""

    def __init__(self, message: str, answer: Answer) -> None:
        self.answer = answer
        super().__init__(message)


def check_key(without: str = "") -> None:
    if not KEY_FILE.is_file():
        raise SetupError(
            f"this needs an Anthropic API key, and there is no file {KEY_FILE}. Create a key at "
            "https://platform.claude.com/settings/keys, save it in that file with nothing else in it, and run this "
            f"again. Teruji does not read ANTHROPIC_API_KEY.{without}"
        )


def secret(name: str) -> bool:
    """Such as .env and .env.production, but not .env.example, which says what the app needs."""
    return name.startswith(".env") and not name.endswith(EXAMPLES)


def withheld(work: Path) -> list[Path]:
    """The files and folders of a copy that no model may read. Not what is inside such a folder, and no links.

    A sandbox around Teruji can forbid a look at them too. `Path.is_symlink` stops at that in Python 3.13.
    """
    found: list[Path] = []
    for path in sorted(work.rglob(".env*")):
        if secret(path.name) and not os.path.islink(path) and not any(folder in path.parents for folder in found):
            found.append(path)
    return [path.relative_to(work) for path in found]


class Agents:
    def __init__(self, run_id: str, models: dict[str, str] | None = None, *, max_usd: float) -> None:
        """`max_usd` is what the run may still spend. The key container counts every call and refuses more."""
        check_key()
        self.started = time.time()
        self.name = f"teruji-{run_id}-agents"
        self.models = {**MODELS, **(models or {})}
        if strange := sorted({m for m in self.models.values() if not keyproxy.known(m)}):
            raise SetupError(
                f"Teruji does not know what {' and '.join(strange)} costs, so it cannot hold a cost limit with it. "
                f"The models it knows: {', '.join(keyproxy.PRICES)}"
            )
        self.secret = secrets.token_hex(16)
        self.lock, self.busy, self.charged = threading.Lock(), set(), set()
        self.close()
        label = ["--label", f"teruji={self.name}"]
        # On Linux a container sees who owns a file, so an agent has the user number of the person who runs Teruji
        self.user = os.getuid()
        self.image = f"teruji-agent:{self.user}"
        folder = str(Path(__file__).parent / "agent")
        docker("build", "-q", "-t", self.image, "--build-arg", f"USER_ID={self.user}", folder)
        docker("network", "create", "--internal", *label, "--label", f"teruji.owner={owner()}", self.name)
        # The key container's way to the model. On Docker's own network, every container and every build of
        # this computer could call it
        docker("network", "create", *label, f"{self.name}-out")
        mount = f"type=bind,src={KEY_FILE},dst=/key,readonly"
        # Rounded up: when the key container refuses a call, the costs that the run wrote down have reached its limit
        limit = math.ceil(round(max_usd * 1_000_000, 3))
        docker(
            "run", "-d", "--name", f"{self.name}-key", *label, *contained(), "--network", f"{self.name}-out",
            "--mount", mount, "-e", "TERUJI_SECRET", "-e", f"TERUJI_LIMIT={limit}",
            "--log-driver", "json-file",  # `cost` reads what it counted from its log, whatever this Docker's default is
            self.image, "python", "/opt/keyproxy.py",
            env={"TERUJI_SECRET": self.secret},  # not in the command, which every user of this computer can read
        )  # fmt: skip
        docker("network", "connect", "--alias", "models", self.name, f"{self.name}-key")

    def close(self) -> None:
        label = f"label=teruji={self.name}"
        if ids := docker("ps", "-aq", "--filter", label).stdout.split():
            docker("rm", "-f", "-v", *ids)
        if ids := docker("network", "ls", "-q", "--filter", label).stdout.split():
            docker("network", "rm", *ids)

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def command(self, container: str, work: Path, writable: list[str], evidence: Path, home: Path) -> list[str]:
        """An agent sees its copy of the code, the evidence and its own notes. It can write to the last two lines."""
        copy = work.resolve()
        for p in writable:
            try:
                real = (copy / p).resolve(strict=True)
            except OSError:
                real = None
            # A model writes `source` in app.yaml, and a profile can come from somebody else. A link can be pointed
            # elsewhere after this look, and Docker reads a comma as the start of its next word
            if real != copy / p or not real.is_relative_to(copy) or {",", ":"} & set(p):
                raise SetupError(
                    f"a model may not write to {p!r} in {work}: it must be an existing folder or file there, no link, "
                    "and have no comma or colon in its name. For a fix, these names are `source` in app.yaml"
                )

        def cover(p: Path) -> str:
            """Not left out of the copy, because the app is built from it, and the fix is committed from it."""
            empty = "type=tmpfs" if os.path.isdir(copy / p) else "type=bind,src=/dev/null"
            name = str(p).replace('"', '""')  # Docker reads a line of CSV, and a name can have a comma or a quote
            return f'{empty},"dst=/work/{name}",readonly'

        mounts = [
            f"type=bind,src={copy},dst=/work,readonly",
            f"type=bind,src={evidence.resolve()},dst=/evidence,readonly",
            *(f"type=bind,src={copy / p},dst=/work/{p}" for p in writable),
            *(cover(p) for p in withheld(copy)),
            f"type=bind,src={home.resolve()},dst=/home/agent/.claude",
        ]
        env = {
            "ANTHROPIC_BASE_URL": "http://models:8080",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
        }
        return [
            "docker", "run", "-i", "--rm", "--name", container, "--label", f"teruji={self.name}",
            "--network", self.name, "--read-only", "--tmpfs", "/tmp", "--tmpfs", f"/home/agent:uid={self.user}",
            *contained("2g"),
            *(x for m in mounts for x in ("--mount", m)),
            *(x for k, v in env.items() for x in ("-e", f"{k}={v}")),
            self.image, "python", "-u", "/opt/runner.py",
        ]  # fmt: skip

    def cost(self, container: str) -> tuple[float, bool]:
        """What an agent that is over cost, and whether the key container refused it a call.

        It is charged for every call that the key container counted, that no running agent made and that nobody
        was charged for yet. The call of an agent that was removed in the middle of it is among them: the key
        container counts it when its answer ends.
        """
        with self.lock:
            calls = [json.loads(line) for line in docker("logs", f"{self.name}-key").stdout.splitlines()]
            self.busy.discard(container)
            new = [n for n, call in enumerate(calls) if call["caller"] not in self.busy and n not in self.charged]
            self.charged.update(new)
        refused = any("refused" in calls[n] for n in new if calls[n]["caller"] == container)
        return sum(calls[n].get("millionths", 0) for n in new) / 1_000_000, refused

    def counted(self) -> dict[str, float]:
        """What the key container has counted for every call until now, in dollars by model."""
        try:
            calls = [json.loads(line) for line in docker("logs", f"{self.name}-key").stdout.splitlines()]
        except SetupError:  # Docker is gone, or the key container with it
            return {}
        cost: dict[str, int] = {}
        for call in calls:
            role = call["caller"].removeprefix(f"{self.name}-").rpartition("-")[0]
            model = self.models.get(role, "unknown")
            cost[model] = cost.get(model, 0) + call.get("millionths", 0)
        return {model: millionths / 1_000_000 for model, millionths in cost.items()}

    def ask(
        self, role: str, prompt: str, system: str, schema: dict, *, work: Path, evidence: Path, notes: Path,
        max_turns: int, max_usd: float, writable: list[str] | None = None,
        on_try: Callable[[], str] | None = None, try_text: str = "", session: str | None = None, spent: float = 0,
    ) -> Answer:  # fmt: skip
        """Runs one agent to the end. `notes` keeps its transcript and what is needed to resume it.

        `on_try` answers the tool that `try_text` describes to the agent.
        `spent` and `max_usd` count the whole conversation when `session` continues an earlier one.
        """
        model, left = self.models[role], max_usd - spent
        if left <= 0:
            return Answer(None, "no money left", 0, spent, 0, session, model, capped=True)
        home = notes / "home"
        home.mkdir(parents=True, exist_ok=True)
        if withheld(work):
            system += COVERED
        job = {
            "model": model, "prompt": prompt, "system": system, "schema": schema, "session": session,
            "tools": WRITE if writable else READ, "can_try": bool(on_try), "try_text": try_text,
            "writable": [f"/work/{p}" for p in writable or []],
            "max_turns": max_turns, "max_usd": left,  # the SDK does not count what a resumed session spent before
        }  # fmt: skip
        container = f"{self.name}-{role}-{os.urandom(4).hex()}"
        self.busy.add(container)
        process = subprocess.Popen(
            self.command(container, work, writable or [], evidence, home),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )  # fmt: skip
        lines: queue.Queue[str | None] = queue.Queue()

        def read() -> None:
            for line in process.stdout:
                lines.put(line)
            lines.put(None)

        def waited() -> str | None:
            """The next line. A kill reaches only Python, so every second this looks whether Teruji was stopped."""
            while True:
                try:
                    return lines.get(timeout=1)
                except queue.Empty:
                    if STOP.is_set() or time.monotonic() > deadline:
                        raise

        threading.Thread(target=read, daemon=True).start()
        result, last, problem, deadline = None, "", "", time.monotonic() + SECONDS
        try:
            with (notes / "transcript.jsonl").open("a") as transcript:
                transcript.write(json.dumps({"event": "job", **job}) + "\n")
                # The key container counts a call for the name behind the secret
                process.stdin.write(json.dumps({**job, "secret": f"{self.secret}:{container}"}) + "\n")
                process.stdin.flush()
                while (line := waited()) is not None:
                    transcript.write(line)
                    try:
                        event = json.loads(line)
                    except ValueError:
                        last = line.strip()
                        continue
                    if event["event"] == "try":
                        asked = time.monotonic()
                        process.stdin.write(json.dumps({"text": on_try()}) + "\n")
                        process.stdin.flush()
                        deadline += time.monotonic() - asked  # building the app again is not the agent's time
                    elif event["event"] == "result":
                        result = event
                    elif event["event"] in ("broken", "stderr"):
                        last = event.get("error") or event.get("line") or last
        except queue.Empty:
            problem = STOPPED if STOP.is_set() else f"no answer in {SECONDS} seconds"
        except BrokenPipeError:
            pass
        except BaseException:
            self.busy.discard(container)  # nobody learns what it cost: the next agent that ends is charged
            raise
        finally:
            docker("rm", "-f", container, check=False)
            process.wait()
        # What the agent's own program says it cost is not used: the key container sees every call
        usd, refused = self.cost(container)
        turns, session = (result["turns"], result["session"]) if result else (0, session)
        used = {"usd": usd, "total_usd": spent + usd, "turns": turns, "session": session, "model": model}
        if problem == STOPPED:
            raise ModelError(problem, Answer(None, problem, **used))
        if refused:
            return Answer(None, "the money is used up, so the key container refuses calls", **used, capped=True)
        if result and result["stop"] == "refusal":  # it declines this bug, and may well answer for the next one
            problem = f"the model declined: {str(result['text'])[:400]}"
        if problem:
            return Answer(None, problem, **used)
        if result is None:
            problem = f"the {role} did not start or lost its connection: {last[-500:]}"
            raise ModelError(problem, Answer(None, problem, **used))
        # The agent program reports a failed call as a success with an error, and without a status if nothing answered
        if result["api_error"] or (result["is_error"] and result["outcome"] == "success"):
            problem = f"the model API failed ({result['api_error'] or 'no answer'}): {str(result['text'])[:300]}"
            if result["api_error"] == 403:
                problem += f". The key is in {KEY_FILE}"
            raise ModelError(problem, Answer(None, problem, **used))
        done = result["outcome"] == "success" and isinstance(result["data"], dict)
        problem = "" if done else f"{result['outcome']}: {result['errors'] or result['text']}"[:500]
        data = result["data"] if done else None
        capped = result["outcome"] == "error_max_budget_usd"
        return Answer(data, problem, **used, capped=capped)


def outlived(run_id: str, models: dict[str, str] | None = None) -> Agents | None:
    """The agents of a run whose Teruji was killed, only for `counted`. None if their key container is gone."""
    agents = object.__new__(Agents)
    agents.name, agents.models = f"teruji-{run_id}-agents", {**MODELS, **(models or {})}
    made = docker("inspect", "-f", "{{.Created}}", f"{agents.name}-key", check=False).stdout.strip()
    if not made:
        return None
    agents.started = datetime.fromisoformat(made).timestamp()
    return agents
