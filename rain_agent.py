"""Run a model-driven weather check using tools discovered through MCP."""

import argparse
import asyncio
import json
import logging
import os
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from secrets import token_hex
from urllib.parse import urlsplit, urlunsplit

import httpx
from mcp import ClientSession, McpError
from mcp.client.streamable_http import streamable_http_client
from mcp.types import PaginatedRequestParams

from completion_log import (
    DEFAULT_LOG_BYTES, LOG_DIR, MIN_LOG_BYTES, TRACE_HEADER, CompletionLog, follow_logs,
)

MCP_URL = "http://127.0.0.1:8001/mcp"
GROQ_URL = "https://api.groq.com/openai/v1"
LLM_GATEWAY_URL = "http://127.0.0.1:8002/v1"
DEFAULT_MODEL = "openai/gpt-oss-20b"
DEFAULT_TASK = "Is rain expected in Bognor Regis in the next {minutes} minutes?"
CHECK_INTERVAL_MINUTES = 10
DISCOVERY_TIMEOUT_SECONDS = 5
RETRY_SECONDS = 3
MAX_MODEL_TURNS = 5
MAX_TOOL_CALLS = 4
CALL_TRACE = "rain-alert/trace"
LOG = logging.getLogger("rain_agent")

INSTRUCTIONS = """You are a weather assistant. Use live weather tools for forecast questions.
Select a tool based on its description and input schema. Send the requested lookahead as
asked. Bognor Regis has latitude 50.7831 and longitude -0.6733. For another place, ask for
coordinates if you have no reliable way to look them up.
Use the returned forecast data to decide and explain what to expect. For a rain alert,
treat at least 0.1 mm in a forecast window as significant. If a tool denies a request,
explain the denial; never silently substitute a shorter forecast or work around policy.
Ask before making a narrower or replacement call after a denial.
If forecast data are unavailable, say so. Keep the answer concise."""


class DiscoveryError(Exception):
    """The agent could not discover tools before starting a model conversation."""


async def discover_tools(session: ClientSession) -> list[dict]:
    """Convert the MCP tool catalogue into function definitions for the model."""
    tools = []
    cursor = None
    try:
        async with asyncio.timeout(DISCOVERY_TIMEOUT_SECONDS):
            await session.initialize()
            while True:
                params = PaginatedRequestParams(cursor=cursor) if cursor is not None else None
                page = await session.list_tools(params=params)
                for tool in page.tools:
                    tools.append({
                        "type": "function",
                        "function": {
                            "name": tool.name,
                            "description": tool.description or "",
                            "parameters": tool.inputSchema,
                        },
                    })
                cursor = page.nextCursor
                if not cursor:
                    break
    except Exception as error:
        raise DiscoveryError(f"No MCP tool catalogue at {MCP_URL} ({error or type(error).__name__}).") from error
    return tools


async def model_turn(client, model: str, messages: list[dict], tools: list[dict], transcript: CompletionLog) -> dict:
    """Read one streamed Chat Completions turn and assemble its text and tool calls."""
    payload = {
        "model": model, "messages": messages, "tools": tools, "tool_choice": "auto", "stream": True,
        "stream_options": {"include_usage": True},
        "max_completion_tokens": 1024,
    }
    if not tools:
        payload.pop("tools")
        payload.pop("tool_choice")
    trace_id = token_hex(6)
    base = urlsplit(str(client.base_url))
    url = urlunsplit(
        (base.scheme, base.netloc.rsplit("@", 1)[-1], base.path.rstrip("/") + "/chat/completions", "", "")
    )
    inbound = f"API LLM -> AGENT [{trace_id}]"
    transcript.write_http(f"API AGENT -> LLM [{trace_id}] POST {url}", json.dumps(payload).encode("utf-8"))

    reply = []
    calls = {}
    finish = None
    try:
        async with client.chat.completions.with_streaming_response.create(
            **payload, extra_headers={TRACE_HEADER: trace_id}
        ) as response:
            transcript.write(f"{inbound} HTTP {response.status_code}", response.headers.get("content-type", ""))
            stream = await response.parse()
            async for chunk in stream:
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                if choice.delta.content:
                    reply.append(choice.delta.content)
                    transcript.write(f"{inbound} TEXT DELTA", choice.delta.content)
                for update in choice.delta.tool_calls or []:
                    call = calls.setdefault(update.index, {
                        "id": "", "type": "function", "function": {"name": "", "arguments": ""},
                    })
                    if update.id:
                        call["id"] = update.id
                    if update.function:
                        call["function"]["name"] += update.function.name or ""
                        call["function"]["arguments"] += update.function.arguments or ""
                if choice.finish_reason:
                    finish = choice.finish_reason
                    break
    except Exception as error:
        status = getattr(error, "status_code", None)
        detail = f"HTTP {status}" if status else type(error).__name__
        message = f"Model request failed ({detail})."
        transcript.write(f"{inbound} ERROR", message)
        raise RuntimeError(message) from error

    answer = "".join(reply)
    assistant = {"role": "assistant", "content": answer or None}
    if finish == "tool_calls" and calls:
        assistant["tool_calls"] = [calls[index] for index in sorted(calls)]
        if any(not call["id"] or not call["function"]["name"] for call in assistant["tool_calls"]):
            raise RuntimeError("The model returned an incomplete tool call.")
        for call in assistant["tool_calls"]:
            transcript.write_http(f"{inbound} TOOL CALL", json.dumps(call).encode("utf-8"))
    elif finish == "stop" and answer.strip():
        transcript.write(f"{inbound} COMPLETION", answer)
    else:
        raise RuntimeError(f"The model did not finish an answer or a tool call ({finish or 'stream ended'}).")
    return assistant


async def invoke_tool(
    session: ClientSession, call: dict, available: set[str], transcript: CompletionLog
) -> dict:
    """Dispatch one model-selected tool and return its data or error."""
    function = call["function"]
    name = function["name"]
    if name not in available:
        return {"isError": True, "error": f"Tool {name!r} was not advertised by MCP."}
    try:
        arguments = json.loads(function["arguments"])
    except ValueError:
        return {"isError": True, "error": "The tool arguments must be a JSON object."}
    if not isinstance(arguments, dict):
        return {"isError": True, "error": "The tool arguments must be a JSON object."}

    trace_id = token_hex(6)
    transcript.write(f"TOOL DISPATCH [{trace_id}]", f"{name} · model call {call['id']}")
    try:
        result = await session.call_tool(name, arguments, meta={CALL_TRACE: trace_id})
    except (McpError, httpx.HTTPError) as error:
        return {"isError": True, "error": str(error)}
    if not result.isError and result.structuredContent is not None:
        return {"isError": False, "structuredContent": result.structuredContent}
    return {
        "isError": result.isError,
        "content": [item.model_dump(mode="json", exclude_none=True) for item in result.content],
    }


async def answer_task(
    session: ClientSession, llm, model: str, task: str, tools: list[dict], transcript: CompletionLog
) -> int:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    messages = [
        {"role": "system", "content": f"{INSTRUCTIONS}\nCurrent UTC time: {now}."},
        {"role": "user", "content": task},
    ]
    available = {tool["function"]["name"] for tool in tools}
    calls_remaining = MAX_TOOL_CALLS
    had_tool_error = False
    had_tool_success = False
    for turn in range(MAX_MODEL_TURNS):
        # Reserve the final turn for a reply, even when the model keeps asking for tools.
        active_tools = tools if calls_remaining and turn < MAX_MODEL_TURNS - 1 else []
        reply = await model_turn(llm, model, messages, active_tools, transcript)
        calls = reply.get("tool_calls", [])
        if not calls:
            LOG.info("%s", reply["content"])
            return int(had_tool_error and not had_tool_success)
        if not active_tools:
            raise RuntimeError("The model requested a tool after reaching the call limit.")

        messages.append(reply)
        for call in calls:
            if calls_remaining:
                calls_remaining -= 1
                result = await invoke_tool(session, call, available, transcript)
            else:
                result = {"isError": True, "error": "The tool call limit has been reached."}
            had_tool_error |= result["isError"]
            had_tool_success |= not result["isError"]
            messages.append({
                "role": "tool", "tool_call_id": call["id"], "content": json.dumps(result, ensure_ascii=False),
            })
    raise RuntimeError("The model did not answer within the turn limit.")


async def run(args, llm, transcript: CompletionLog) -> int:
    task = args.ask if args.ask is not None else DEFAULT_TASK.format(minutes=args.minutes)
    timeout = httpx.Timeout(25.0, connect=DISCOVERY_TIMEOUT_SECONDS)

    async def trace_request(request: httpx.Request) -> None:
        trace_id = None
        if request.method == "POST":
            message = json.loads(request.content)
            if message.get("method") == "tools/call":
                trace_id = message.get("params", {}).get("_meta", {}).get(CALL_TRACE)
        trace_id = trace_id or token_hex(6)
        request.headers[TRACE_HEADER] = trace_id
        transcript.write_http(
            f"MCP AGENT -> PROXY [{trace_id}] {request.method} {request.url}", request.content,
        )

    async def trace_response(response: httpx.Response) -> None:
        trace_id = response.request.headers[TRACE_HEADER]
        media_type = response.headers.get("content-type", "").split(";", 1)[0]
        label = f"MCP PROXY -> AGENT [{trace_id}] HTTP {response.status_code}"
        if media_type in {"application/json", "text/plain"}:
            transcript.write_http(label, await response.aread())
        else:
            transcript.write(label, f"Body type: {media_type}" if media_type else "(no body)")

    hooks = {"request": [trace_request], "response": [trace_response]}
    async with httpx.AsyncClient(timeout=timeout, trust_env=False, event_hooks=hooks) as http:
        while True:
            transcript.write("OUT LOCAL task", task)
            discovered = False
            try:
                async with streamable_http_client(MCP_URL, http_client=http) as (reader, writer, _):
                    async with ClientSession(
                        reader, writer, read_timeout_seconds=timedelta(seconds=25)
                    ) as session:
                        tools = await discover_tools(session)
                        discovered = True
                        status = await answer_task(session, llm, args.model, task, tools, transcript)
            except Exception as error:
                while isinstance(error, BaseExceptionGroup) and len(error.exceptions) == 1:
                    error = error.exceptions[0]
                if not discovered and isinstance(error, (DiscoveryError, httpx.HTTPError, TimeoutError)):
                    message = str(error)
                    if not isinstance(error, DiscoveryError):
                        message = f"No MCP tool catalogue at {MCP_URL} ({error or type(error).__name__})."
                    LOG.warning("%s Retrying in %ds.", message, RETRY_SECONDS)
                    transcript.write("IN LOCAL connection", message)
                    await asyncio.sleep(RETRY_SECONDS)
                    continue
                LOG.error("Check failed: %s", error)
                transcript.write("IN LOCAL error", str(error))
                status = 1

            if args.once:
                return status
            await asyncio.sleep(CHECK_INTERVAL_MINUTES * 60)


async def run_agent(args, base_url: str, api_key: str, transcript: CompletionLog) -> int:
    from openai import AsyncOpenAI

    LOG.info("Model %s · MCP proxy %s", args.model, MCP_URL)
    async with AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=30.0, max_retries=0) as client:
        return await run(args, client, transcript)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Answer the task once and exit.")
    task = parser.add_mutually_exclusive_group()
    task.add_argument("--minutes", type=int, default=30, help="Lookahead for the default question.")
    task.add_argument("--ask", help="Give the model a different question.")
    parser.add_argument("--tail", action="store_true", help="Follow the shared transcript across rotation.")
    parser.add_argument("--log-bytes", type=int, default=DEFAULT_LOG_BYTES, help="Maximum bytes per log file.")
    model = parser.add_mutually_exclusive_group()
    model.add_argument("--model", help=f"Chat Completions model (default: {DEFAULT_MODEL}).")
    model.add_argument("--llm", dest="model", action="store_const", const=DEFAULT_MODEL, help=argparse.SUPPRESS)
    parser.set_defaults(model=DEFAULT_MODEL)
    args = parser.parse_args()
    if args.minutes < 1:
        parser.error("--minutes must be a positive integer.")
    if args.ask is not None and not args.ask.strip():
        parser.error("--ask needs a non-empty question.")
    if args.log_bytes < MIN_LOG_BYTES:
        parser.error(f"--log-bytes must be at least {MIN_LOG_BYTES}.")

    logging.basicConfig(
        stream=sys.stdout, level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S"
    )
    logging.getLogger("mcp").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        if args.tail:
            follow_logs(LOG_DIR)
            return 0
        configured_url = os.environ.get("OPENAI_BASE_URL")
        gateway_url = os.environ.get("LLM_GATEWAY_URL")
        if gateway_url:
            base_url = gateway_url.rstrip("/")
        elif os.environ.get("RAIN_ALERT_DIRECT_LLM") == "1":
            base_url = os.environ.get("OPENAI_BASE_URL") or GROQ_URL
        else:
            base_url = LLM_GATEWAY_URL

        if base_url == GROQ_URL:
            api_key = os.environ.get("GROQ_API_KEY")
        elif os.environ.get("RAIN_ALERT_DIRECT_LLM") == "1":
            api_key = os.environ.get("OPENAI_API_KEY")
        else:
            api_key = os.environ.get("LLM_GATEWAY_API_KEY") or "local-rain-agent"
        if not api_key:
            parser.error("Set GROQ_API_KEY, or set OPENAI_BASE_URL and its matching OPENAI_API_KEY.")
        with closing(CompletionLog(LOG_DIR, args.log_bytes)) as transcript:
            LOG.info("Text transcript: %s", LOG_DIR / "competions_*.log")
            return asyncio.run(run_agent(args, base_url, api_key, transcript))
    except KeyboardInterrupt:
        LOG.info("Stopped.")
        return 0
    except (ImportError, OSError, ValueError) as error:
        LOG.error("Could not start (%s). Check dependencies, log folder and API settings.", type(error).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
