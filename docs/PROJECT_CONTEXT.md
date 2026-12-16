# Project context and handoff

## Purpose and current status

Rain Alert is a practical presales training lab. Its simple question about rain in Bognor Regis lets a presenter show exactly where model decisions, tool discovery, execution, and independent governance happen. V8 is the accepted baseline. The next activity is to open and continue the project in VS Code with Codex.

## Architecture

The agent discovers tools at runtime through MCP `tools/list`. It sends the question and the discovered tool name, description and input schema to GroqCloud, with automatic tool choice. The model can answer directly or request a tool with structured arguments. The agent sends the requested `tools/call` through the local MCP proxy.

The proxy permits weather calls up to 30 minutes and logs its decision. The weather server calls Open-Meteo and converts the vendor response into forecast windows. It returns structured data. The agent passes that data or the MCP policy error back to the model, tagged with the original model tool call ID. The model interprets the result and streams its answer. The weather alert threshold of 0.1 mm per window is a model instruction in v8.

The MCP leg uses JSON-RPC over Streamable HTTP. The model leg uses GroqCloud's OpenAI-compatible Chat Completions endpoint. The agent's role is orchestration. The proxy owns enforcement, and the weather tool owns deterministic data retrieval and normalisation.

All five v9 processes run in the same Windows environment: Weather MCP, MCP gateway, LLM gateway, agent and shared-log follower. See the README for current launch commands, API environment variables and demo scenarios. The [V9 runtime sequence](V9_SEQUENCE.md) shows MCP discovery, model inference, tool policy, weather execution and token accounting.

## How the demo evolved

| Version | Training milestone |
|---|---|
| v1 | A conventional Windows Python client launched an MCP subprocess over stdio and applied a fixed rain rule. |
| v2 | Separate consoles and Streamable HTTP made discovery and invocation visible. The agent retried startup while the server was unavailable. |
| v3 | An MCP proxy added the 30-minute execution policy. The tool schema continued to advertise up to 120 minutes. |
| v4 | A rolling transcript and a fourth console made the exchange observable. The proxy switched to the selector event loop on Windows to avoid the observed Proactor socket shutdown traceback. |
| v5–v6 | The transcript added real JSON-RPC bodies on both MCP hops and correlated Open-Meteo HTTP request and response logging. |
| v7 | GroqCloud provided an optional streamed summary of the Python app's forecast conclusion. The live trace confirmed API compatibility and showed text deltas and the final completion. |
| v8 | The model receives the task and discovered tool definitions before the weather call. It selects the tool and arguments, receives the forecast data or policy denial, and generates the answer. |
| v9 | The v9 architecture adds a separate LLM gateway on port 8002. The agent sends OpenAI-compatible Chat Completions requests to it by default. The gateway forwards requests to GroqCloud or another configured provider, asks for streamed usage metadata, and writes running prompt, completion and total token counts to the existing shared log. The MCP gateway remains independently responsible for forecast lookahead policy on port 8001. This keeps model-traffic governance and tool-execution governance separate while allowing both to be consolidated behind a future commercial AI gateway. |

## Accepted live v8 run

The Windows trace on 15 December 2026 at 11:23:06–07 UTC recorded two live GroqCloud requests around one MCP tool call. The first model turn, trace `7ba921489044`, selected `get_rain_forecast` with the Bognor Regis coordinates and `minutes: 30`. The proxy permitted tool trace `9472d02e6112`. Open-Meteo returned source data that became three 15-minute forecast windows, each containing 0 mm of rain. The second model turn, trace `ed410d97c313`, received the structured tool result under the original model call ID and returned a no-rain answer. The elapsed time from local task to completion was 1.520 seconds on that run.

[Sequence diagram from the live v8 log](rain-alert-v8-sequence.png)

The model called the returned windows “30-minute windows” even though their endpoints are 15 minutes apart. The no-rain conclusion matched the data. This is a useful example of checking generated wording against the structured tool result.

The pre-release integration checks also exercised a 60-minute proxy denial, dynamic selection from multiple test tools and a no-tool model answer using a simulated model stream. The actual Windows v8 log confirms the live allowed path and streamed completion.

## Trace and future work

- Keep tool discovery, model choice, tool execution, MCP gateway policy, LLM gateway usage and final model judgement distinct in logs and diagrams.
- Use only observed messages in log-derived diagrams. Group streamed deltas for readability and keep the relevant trace IDs.
- Record follow-up ideas in `ROADMAP.md`. The separate v9 MCP and LLM gateways remain candidates for future consolidation behind a unified AI gateway.
- The original ChatGPT conversation is the private historical record. This handoff captures the project decisions and verified behaviour without copying the full chat, raw logs or credentials.
