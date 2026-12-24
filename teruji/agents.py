"""Every model call goes through `Agents.ask`. Another SDK would replace this file and `agent/`."""

import json
import os
import queue
import secrets
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from teruji.kit import SetupError, contained, docker
from teruji.loop import STOP

KEY_FILE = Path(os.environ.get("TERUJI_KEY_FILE", "~/.config/teruji/anthropic-key")).expanduser()
MODEL = "claude-opus-5-6"
MODELS = dict.fromkeys(("fixer", "reviewer", "suggester"), MODEL)
READ = ["Read", "Grep", "Glob"]
WRITE = [*READ, "Edit", "Write"]
SECONDS = 1500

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
    """The model API failed, or Teruji was stopped. `answer` holds what the call cost until then."""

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


class Agents:
    def __init__(self, run_id: str, models: dict[str, str] | None = None) -> None:
        check_key()
        self.name = f"teruji-{run_id}-agents"
        self.models = {**MODELS, **(models or {})}
        self.secret = secrets.token_hex(16)
        self.close()
        label = ["--label", f"teruji={self.name}"]
        # On Linux a container sees who owns a file, so an agent has the user number of the person who runs Teruji
        self.user = os.getuid()
        self.image = f"teruji-agent:{self.user}"
        folder = str(Path(__file__).parent / "agent")
        docker("build", "-q", "-t", self.image, "--build-arg", f"USER_ID={self.user}", folder)
        docker("network", "create", "--internal", *label, self.name)
        # The key container's way to the model. On Docker's own network, every container and every build of
        # this computer could call it
        docker("network", "create", *label, f"{self.name}-out")
        mount = f"type=bind,src={KEY_FILE},dst=/key,readonly"
        docker(
            "run", "-d", "--name", f"{self.name}-key", *label, *contained(), "--network", f"{self.name}-out",
            "--mount", mount, "-e", "TERUJI_SECRET", self.image, "python", "/opt/keyproxy.py",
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
        mounts = [
            f"type=bind,src={work.resolve()},dst=/work,readonly",
            f"type=bind,src={evidence.resolve()},dst=/evidence,readonly",
            *(f"type=bind,src={(work / p).resolve()},dst=/work/{p}" for p in writable),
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
        job = {
            "model": model, "prompt": prompt, "system": system, "schema": schema, "session": session,
            "tools": WRITE if writable else READ, "can_try": bool(on_try), "try_text": try_text,
            "writable": [f"/work/{p}" for p in writable or []],
            "max_turns": max_turns, "max_usd": left,  # the SDK does not count what a resumed session spent before
        }  # fmt: skip
        container = f"{self.name}-{role}-{os.urandom(4).hex()}"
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
        result, last, deadline = None, "", time.monotonic() + SECONDS
        try:
            with (notes / "transcript.jsonl").open("a") as transcript:
                transcript.write(json.dumps({"event": "job", **job}) + "\n")
                process.stdin.write(json.dumps({**job, "secret": self.secret}) + "\n")
                process.stdin.flush()
                while (line := waited()) is not None:
                    transcript.write(line)
                    try:
                        event = json.loads(line)
                    except ValueError:
                        last = line.strip()
                        continue
                    if event["event"] == "try":
                        process.stdin.write(json.dumps({"text": on_try()}) + "\n")
                        process.stdin.flush()
                    elif event["event"] == "result":
                        result = event
                    elif event["event"] in ("broken", "stderr"):
                        last = event.get("error") or event.get("line") or last
        except queue.Empty:
            # The real cost is unknown, so count the most it can have been
            if STOP.is_set():
                problem = "Teruji was stopped"
                raise ModelError(problem, Answer(None, problem, left, max_usd, 0, session, model)) from None
            return Answer(None, f"no answer in {SECONDS} seconds", left, max_usd, 0, session, model)
        except BrokenPipeError:
            pass
        finally:
            docker("rm", "-f", container, check=False)
            process.wait()
        if result is None:
            raise SetupError(f"the {role} did not start or lost its connection: {last[-500:]}")
        total = result["usd"] or 0
        used = {"usd": max(0, total - spent), "total_usd": total, "turns": result["turns"]}
        # The agent program reports a failed call as a success with an error, and without a status if nothing answered
        if result["api_error"] or (result["is_error"] and result["outcome"] == "success"):
            problem = f"the model API failed ({result['api_error'] or 'no answer'}): {str(result['text'])[:300]}"
            raise ModelError(problem, Answer(None, problem, **used, session=result["session"], model=model))
        done = result["outcome"] == "success" and isinstance(result["data"], dict)
        problem = "" if done else f"{result['outcome']}: {result['errors'] or result['text']}"[:500]
        data = result["data"] if done else None
        capped = result["outcome"] == "error_max_budget_usd"
        return Answer(data, problem, **used, session=result["session"], model=model, capped=capped)
