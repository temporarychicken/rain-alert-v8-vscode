"""Transparent OpenAI-compatible LLM gateway with token utilization logging."""

import asyncio
import json
import logging
import os
import sys
from contextlib import asynccontextmanager, closing
from secrets import token_hex

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from completion_log import DEFAULT_LOG_BYTES, LOG_DIR, TRACE_HEADER, CompletionLog

HOST = "127.0.0.1"
PORT = 8002
GROQ_URL = "https://api.groq.com/openai/v1"
LOG = logging.getLogger("llm_gateway")

HOP_BY_HOP_HEADERS = {
    "connection", "content-length", "content-encoding", "host", "transfer-encoding",
}


def trace_id_from_request(request: Request) -> str:
    value = request.headers.get(TRACE_HEADER, "")
    if len(value) == 12 and value.isascii() and value.isalnum():
        return value
    return token_hex(6)


def upstream_url(path: str) -> str:
    base = os.environ.get("LLM_GATEWAY_UPSTREAM_URL", GROQ_URL).rstrip("/")
    suffix = path
    if suffix.startswith("/v1/"):
        suffix = suffix[3:]  # Keep /chat/completions; Groq's base already includes /openai/v1.
    if not suffix.startswith("/"):
        suffix = "/" + suffix
    return base + suffix


def upstream_api_key() -> str:
    return os.environ.get("GROQ_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""


def usage_from_payload(payload) -> dict | None:
    if not isinstance(payload, dict):
        return None
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None

    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    total = usage.get("total_tokens")
    if not any(isinstance(value, int) for value in (prompt, completion, total)):
        return None
    prompt = prompt if isinstance(prompt, int) else 0
    completion = completion if isinstance(completion, int) else 0
    total = total if isinstance(total, int) else prompt + completion
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }


def usage_from_sse(body: bytes) -> dict | None:
    usage = None
    for line in body.decode("utf-8", errors="replace").splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            parsed = json.loads(data)
        except ValueError:
            continue
        found = usage_from_payload(parsed)
        if found:
            usage = found
    return usage


@asynccontextmanager
async def lifespan(app: Starlette):
    timeout = httpx.Timeout(30.0, connect=5.0)
    with closing(CompletionLog(LOG_DIR, DEFAULT_LOG_BYTES)) as transcript:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            app.state.upstream = client
            app.state.transcript = transcript
            app.state.running_prompt_tokens = 0
            app.state.running_completion_tokens = 0
            app.state.running_total_tokens = 0
            app.state.token_lock = asyncio.Lock()
            yield


async def record_usage(app: Starlette, trace_id: str, usage: dict | None) -> None:
    async with app.state.token_lock:
        if usage:
            prompt = usage["prompt_tokens"]
            completion = usage["completion_tokens"]
            total = usage["total_tokens"]
            app.state.running_prompt_tokens += prompt
            app.state.running_completion_tokens += completion
            app.state.running_total_tokens += total

        record = {
            "usage": usage,
            "running_prompt_tokens": app.state.running_prompt_tokens,
            "running_completion_tokens": app.state.running_completion_tokens,
            "running_total_tokens": app.state.running_total_tokens,
        }
        app.state.transcript.write_http(f"LLM TOKEN TOTAL [{trace_id}]", json.dumps(record).encode("utf-8"))


async def proxy_llm(request: Request) -> Response:
    body = await request.body()
    transcript = request.app.state.transcript
    trace_id = trace_id_from_request(request)

    upstream_body = body
    if request.method == "POST" and request.url.path.endswith("/chat/completions"):
        try:
            payload = json.loads(body)
            if isinstance(payload, dict) and payload.get("stream") is True:
                payload["stream_options"] = {
                    **payload.get("stream_options", {}),
                    "include_usage": True,
                }
                upstream_body = json.dumps(payload).encode("utf-8")
        except (ValueError, UnicodeError):
            pass

    url = upstream_url(request.url.path)
    headers = {
        key: value
        for key, value in request.headers.items()
        if key.lower() not in HOP_BY_HOP_HEADERS
        and key.lower() not in {"authorization", TRACE_HEADER.lower()}
    }
    api_key = upstream_api_key()
    if api_key:
        headers["authorization"] = f"Bearer {api_key}"
    headers[TRACE_HEADER] = trace_id

    transcript.write_http(f"LLM AGENT -> GATEWAY [{trace_id}] {request.method} {request.url.path}", body)
    transcript.write_http(f"LLM GATEWAY -> PROVIDER [{trace_id}] {request.method} {url}", upstream_body)

    try:
        upstream = await request.app.state.upstream.send(
            request.app.state.upstream.build_request(
                request.method,
                url,
                headers=headers,
                content=upstream_body,
            ),
            stream=True,
        )
    except httpx.TimeoutException:
        transcript.write(f"LLM PROVIDER -> GATEWAY [{trace_id}]", "Upstream timed out.")
        await record_usage(request.app, trace_id, None)
        return Response("LLM provider timed out.", status_code=504, media_type="text/plain")
    except httpx.RequestError as error:
        transcript.write(f"LLM PROVIDER -> GATEWAY [{trace_id}]", f"Upstream connection failed: {error}")
        await record_usage(request.app, trace_id, None)
        return Response("LLM provider unavailable.", status_code=503, media_type="text/plain")

    response_headers = {
        key: value
        for key, value in upstream.headers.items()
        if key.lower() not in HOP_BY_HOP_HEADERS
    }
    response_headers[TRACE_HEADER] = trace_id
    transcript.write(f"LLM PROVIDER -> GATEWAY [{trace_id}] HTTP {upstream.status_code}", upstream.headers.get("content-type", ""))

    async def stream_response():
        chunks = bytearray()
        try:
            async for chunk in upstream.aiter_bytes():
                chunks.extend(chunk)
                yield chunk
        finally:
            await upstream.aclose()

        usage = usage_from_sse(bytes(chunks))
        if usage is None:
            try:
                usage = usage_from_payload(json.loads(bytes(chunks)))
            except ValueError:
                usage = None
        await record_usage(request.app, trace_id, usage)

    media_type = upstream.headers.get("content-type", "")
    if "text/event-stream" in media_type:
        return StreamingResponse(
            stream_response(),
            status_code=upstream.status_code,
            headers=response_headers,
            media_type="text/event-stream",
        )

    async def collect_response():
        chunks = bytearray()
        async for chunk in upstream.aiter_bytes():
            chunks.extend(chunk)
        await upstream.aclose()
        try:
            usage = usage_from_payload(json.loads(bytes(chunks)))
        except (ValueError, json.JSONDecodeError):
            usage = None
        await record_usage(request.app, trace_id, usage)
        return bytes(chunks)

    # Read the provider response so usage can be logged before returning to the agent.
    body = await collect_response()
    return Response(body, status_code=upstream.status_code, headers=response_headers)


app = Starlette(routes=[Route("/{path:path}", proxy_llm, methods=["GET", "POST", "DELETE", "PUT", "PATCH"])], lifespan=lifespan)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    LOG.info("Starting LLM gateway at http://%s:%d. Upstream is %s.", HOST, PORT, upstream_url(""))
    LOG.info("The gateway logs running token totals in the shared transcript.")
    uvicorn.run(app, host=HOST, port=PORT)
