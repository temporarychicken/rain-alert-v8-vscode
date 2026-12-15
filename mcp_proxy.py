"""Forward local weather MCP traffic and enforce a 30-minute lookahead."""

import asyncio
import json
import logging
import sys
from contextlib import asynccontextmanager, closing

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from completion_log import DEFAULT_LOG_BYTES, LOG_DIR, TRACE_HEADER, CompletionLog, trace_id_from_header

HOST = "127.0.0.1"
PORT = 8001
UPSTREAM_URL = "http://127.0.0.1:8000/mcp"
TOOL = "get_rain_forecast"
DEFAULT_LOOKAHEAD_MINUTES = 30
MAX_LOOKAHEAD_MINUTES = 30
LOG = logging.getLogger("weather_proxy")

REQUEST_HEADERS = ("accept", "content-type", "mcp-protocol-version", "mcp-session-id")
RESPONSE_HEADERS = ("allow", "content-type", "mcp-protocol-version", "mcp-session-id")


@asynccontextmanager
async def lifespan(app: Starlette):
    timeout = httpx.Timeout(20.0, connect=3.0)
    with closing(CompletionLog(LOG_DIR, DEFAULT_LOG_BYTES)) as transcript:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            app.state.upstream = client
            app.state.transcript = transcript
            yield


def rpc_error(request_id, code: int, message: str) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}
    )


def deny_call(request_id, minutes, reason: str) -> JSONResponse:
    LOG.warning("DENY %s minutes=%r. %s", TOOL, minutes, reason)
    return JSONResponse(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "isError": True,
                "content": [{"type": "text", "text": f"Proxy policy denied: {reason}"}],
            },
        }
    )


async def forward_mcp(request: Request) -> Response:
    body = await request.body()
    transcript = request.app.state.transcript
    trace_id = trace_id_from_header(request.headers.get(TRACE_HEADER, ""))

    def deny(request_id, minutes, reason: str) -> JSONResponse:
        transcript.write(f"MCP POLICY [{trace_id}] DENY", f"{TOOL}. {reason}")
        return deny_call(request_id, minutes, reason)

    if request.method == "POST":
        try:
            message = json.loads(body)
        except (ValueError, UnicodeError):
            return rpc_error(None, -32700, "Invalid JSON.")
        if not isinstance(message, dict):
            return rpc_error(None, -32600, "Expected one MCP request object.")

        if message.get("method") == "tools/list":
            LOG.info("DISCOVER forwarding tools/list to %s.", UPSTREAM_URL)
        elif message.get("method") == "tools/call":
            params = message.get("params")
            if not isinstance(params, dict):
                return rpc_error(message.get("id"), -32602, "Expected tool call parameters.")
            if params.get("name") == TOOL:
                arguments = params.get("arguments", {})
                if not isinstance(arguments, dict):
                    return deny(message.get("id"), None, "Expected a tool arguments object.")
                minutes = arguments.get("minutes", DEFAULT_LOOKAHEAD_MINUTES)
                if type(minutes) is not int or minutes < 1:
                    return deny(message.get("id"), minutes, "Lookahead must be a positive integer.")
                if minutes > MAX_LOOKAHEAD_MINUTES:
                    return deny(
                        message.get("id"),
                        minutes,
                        f"Forecast lookahead exceeds the {MAX_LOOKAHEAD_MINUTES}-minute limit.",
                    )
                # Make the checked value explicit so upstream always uses that same value.
                params["arguments"] = {**arguments, "minutes": minutes}
                body = json.dumps(message).encode()
                transcript.write(f"MCP POLICY [{trace_id}] ALLOW", f"{TOOL} minutes={minutes}.")
                LOG.info("ALLOW %s minutes=%d. Forwarding to %s.", TOOL, minutes, UPSTREAM_URL)

    headers = {key: request.headers[key] for key in REQUEST_HEADERS if key in request.headers}
    headers[TRACE_HEADER] = trace_id
    transcript.write_http(f"MCP PROXY -> WEATHER [{trace_id}] {request.method} {UPSTREAM_URL}", body)
    try:
        upstream = await request.app.state.upstream.request(
            request.method, UPSTREAM_URL, headers=headers, content=body
        )
    except httpx.TimeoutException:
        LOG.warning("Weather server timed out at %s.", UPSTREAM_URL)
        transcript.write(f"MCP WEATHER -> PROXY [{trace_id}]", "Upstream timed out.")
        return Response("Weather server timed out.", status_code=504, media_type="text/plain")
    except httpx.RequestError as error:
        LOG.warning("Weather server unavailable at %s. %s", UPSTREAM_URL, error)
        transcript.write(f"MCP WEATHER -> PROXY [{trace_id}]", "Upstream connection failed.")
        return Response("Weather server unavailable.", status_code=503, media_type="text/plain")

    transcript.write_http(
        f"MCP WEATHER -> PROXY [{trace_id}] HTTP {upstream.status_code}", upstream.content
    )
    headers = {key: upstream.headers[key] for key in RESPONSE_HEADERS if key in upstream.headers}
    return Response(upstream.content, status_code=upstream.status_code, headers=headers)


app = Starlette(routes=[Route("/mcp", forward_mcp, methods=["GET", "POST", "DELETE"])], lifespan=lifespan)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    LOG.info("Starting MCP proxy at http://%s:%d/mcp. Upstream is %s.", HOST, PORT, UPSTREAM_URL)
    LOG.info("Policy: allow forecast lookahead of up to %d minutes.", MAX_LOOKAHEAD_MINUTES)
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=PORT, access_log=False))
    # Use the selector transport on Windows to avoid the Proactor socket-reset
    # callback during connection teardown. The proxy only needs TCP sockets.
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    if loop_factory is not None:
        LOG.info("Using the Windows selector event loop.")
    try:
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            runner.run(server.serve())
    except KeyboardInterrupt:
        pass
