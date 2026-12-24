"""Runs one agent inside its container. Talks to the host in JSON lines: a job comes in, events go out."""

import asyncio
import dataclasses
import json
import os
import sys

from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, create_sdk_mcp_server, query, tool


def say(event: str, **data) -> None:
    print(json.dumps({"event": event, **data}, default=str), flush=True)


async def try_change(_args):
    say("try")
    answer = json.loads(await asyncio.to_thread(sys.stdin.readline))
    return {"content": [{"type": "text", "text": answer["text"]}]}


async def main() -> None:
    job = json.loads(sys.stdin.readline())
    os.environ["ANTHROPIC_API_KEY"] = job["secret"]  # the key container passes on only the calls that carry it
    # Before the first call that costs money. Rootless Docker and Podman give a container another user than the person
    if closed := [f for f in (os.path.expanduser("~/.claude"), *job["writable"]) if not os.access(f, os.W_OK)]:
        raise PermissionError(f"this container cannot write to {', '.join(closed)}, so it calls no model")
    servers, tools = {}, list(job["tools"])
    if job["can_try"]:
        servers["app"] = create_sdk_mcp_server("app", tools=[tool("try_change", job["try_text"], {})(try_change)])
        tools.append("mcp__app__try_change")
    options = ClaudeAgentOptions(
        model=job["model"],
        system_prompt=job["system"],
        tools=job["tools"],
        allowed_tools=tools,
        mcp_servers=servers,
        strict_mcp_config=True,
        permission_mode="dontAsk",
        setting_sources=[],
        max_turns=job["max_turns"],
        max_budget_usd=job["max_usd"],
        output_format={"type": "json_schema", "schema": job["schema"]},
        resume=job.get("session"),
        verbatim_prompts=True,
        cwd="/work",
        add_dirs=["/evidence"],
        stderr=lambda line: say("stderr", line=line),
    )
    async for message in query(prompt=job["prompt"], options=options):
        if isinstance(message, ResultMessage):
            say(
                "result", outcome=message.subtype, is_error=message.is_error, usd=message.total_cost_usd,
                turns=message.num_turns, session=message.session_id, data=message.structured_output,
                text=message.result, errors=message.errors, api_error=message.api_error_status,
                stop=message.stop_reason,
            )  # fmt: skip
        else:
            body = dataclasses.asdict(message) if dataclasses.is_dataclass(message) else str(message)
            say("message", kind=type(message).__name__, body=body)


try:
    asyncio.run(main())
except Exception as exc:
    say("broken", error=f"{type(exc).__name__}: {exc}")
