# Rain Alert v9

This is an accepted reference implementation for demonstrating a model-driven agent, MCP discovery, tool execution, and an independent policy decision. Use v9 as the baseline. Read `README.md` for the Windows demo and `docs/PROJECT_CONTEXT.md` for the design rationale, version history and live-run evidence.

## Component boundaries

- `rain_agent.py` owns the run loop, MCP discovery, conversion of discovered tool schemas to model function definitions, dispatch of model-selected calls, and forwarding of tool results or errors to the model. The model chooses the tool and arguments, interprets the forecast and writes the answer.
- `mcp_proxy.py` implements the MCP gateway on `127.0.0.1:8001` and enforces a maximum forecast lookahead of 30 minutes. The weather tool advertises a 120-minute maximum. Keeping both limits visible is useful for the policy demonstration.
- `llm_gateway.py` implements the LLM gateway on `127.0.0.1:8002`. It transparently forwards Chat Completions traffic to GroqCloud or a configured OpenAI-compatible provider and records running prompt, completion and total token counts in the shared transcript.
- `weather_mcp.py` listens on `127.0.0.1:8000`. It fetches live Open-Meteo data and returns structured 15-minute forecast windows.
- `completion_log.py` writes and follows the rolling shared trace. Keep model calls, tool dispatch, proxy policy decisions and external requests traceable across processes.
- GroqCloud's OpenAI-compatible Chat Completions API is the v9 model path. The default model is `openai/gpt-oss-20b`.

## Working with the baseline

- Keep the Windows Python 3.11+ and five-window workflow in the README usable.
- Preserve the MCP allow path, the 60-minute denial, token totals in the shared trace, and the model's ability to answer without invoking a tool. Keep credentials in environment variables.
- Future unified AI gateway work may consolidate the MCP and LLM gateways, but v9 keeps them as separate processes.

## Suggested first Codex prompt

> Read AGENTS.md, README.md, docs/PROJECT_CONTEXT.md and ROADMAP.md. Briefly explain the successful v9 flow and how to reproduce the 30-minute allow and 60-minute deny checks. Leave the code as it is for this first look.
