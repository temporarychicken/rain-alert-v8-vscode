# Rain alert v9

GroqCloud chooses a tool and its arguments, interprets the live forecast data and writes the answer. Python passes messages between the model and MCP, and the weather server retrieves and normalises Open-Meteo data. The MCP gateway independently enforces a maximum lookahead of 30 minutes for each forecast call. A separate LLM gateway forwards model traffic and maintains running token-utilisation totals in the shared transcript.

## Run on Windows

Open five PowerShell windows in the extracted folder. Use Python 3.11 or later.

**Window 1 · Weather MCP on port 8000**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe weather_mcp.py
```

**Window 2 · MCP gateway on port 8001**

```powershell
.\.venv\Scripts\python.exe mcp_proxy.py
```

**Window 3 · LLM gateway on port 8002**

Set the provider credential used upstream by the gateway. The agent itself sends a local placeholder API key and never needs the provider credential.

```powershell
$env:GROQ_API_KEY = ([pscredential]::new('Groq', (Read-Host 'Groq API key' -AsSecureString))).GetNetworkCredential().Password
.\.venv\Scripts\python.exe llm_gateway.py
```

**Window 4 · Agent**

```powershell
.\.venv\Scripts\python.exe rain_agent.py --once --minutes 30
```

The agent uses `http://127.0.0.1:8002/v1` by default. Set `LLM_GATEWAY_URL` to use another gateway. To bypass the gateway, set `RAIN_ALERT_DIRECT_LLM=1` and configure `OPENAI_BASE_URL` plus `OPENAI_API_KEY`, or use GroqCloud with `GROQ_API_KEY`.

**Window 5 · Shared transcript**

```powershell
.\.venv\Scripts\python.exe rain_agent.py --tail
```

The follower merges the apps' UTF-8 `logs/competions_*.log` files by UTC timestamp and follows rotation. Each file rolls at 64 KiB by default. Use `--log-bytes 512` to exercise rotation in the agent. Press **Ctrl+C** to stop an app.

## What to show in training

| Try in window 4 | What to watch for |
|---|---|
| `rain_agent.py --once --minutes 30` | The agent calls MCP `tools/list`, gives the discovered schema to the model and logs the model's choice. The allowed call reaches Open-Meteo. The structured tool result goes back to the model for an answer. |
| `rain_agent.py --once --minutes 60` | If the model requests 60 minutes, the proxy logs **DENY** and returns an MCP tool error. The agent sends that error to the model so it can explain the limit. Only the discovery traffic reaches the weather server. |
| `rain_agent.py --once --ask "What can you help me with?"` | The model can answer without invoking a tool. Discovery still supplies the tool definitions. |

Run each example with `.\.venv\Scripts\python.exe` in front. You can also ask a weather question in your own words with `--ask`. The model receives Bognor Regis's coordinates as context. You can supply coordinates in the question for another location.

The trace pairs a model `TOOL CALL` with `TOOL DISPATCH`, the MCP call and the Open-Meteo exchange. A subsequent model request carries the MCP result or error with the original `tool_call_id` and streams the final `COMPLETION`. The model may request more than one tool call. The app caps each check at five model turns and four tool calls. A check that gets tool errors and no successful tool result prints the model's explanation and exits with status 1 in `--once` mode.

The model gets forecast windows or policy errors. Credentials stay in environment variables, and the trace records request bodies without authentication headers.

The LLM gateway logs every completed or failed model call as `LLM TOKEN TOTAL [...]`, including prompt, completion, total and running token counts. It records usage whenever the provider includes usage metadata, while unavailable usage is logged explicitly as `null`.

## V9 runtime sequence

The normal 30-minute flow has three visible phases: model inference and tool selection, MCP policy and weather execution, and final answer synthesis with token accounting.

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Agent
    participant LLM as LLM Gateway
    participant Provider as LLM Provider
    participant MCP as MCP Gateway
    participant Weather as Weather MCP
    participant API as Open-Meteo

    User->>Agent: 30-minute rain question

    rect rgb(248, 250, 252)
        Note over Agent,MCP: MCP discovery
        Agent->>MCP: initialize
        MCP->>Weather: initialize
        Weather-->>MCP: MCP capabilities
        MCP-->>Agent: MCP capabilities
        Agent->>MCP: tools/list
        MCP->>Weather: tools/list
        Weather-->>MCP: get_rain_forecast schema
        MCP-->>Agent: Discovered tool schema
    end

    rect rgb(245, 243, 255)
        Note over Agent,Provider: Phase 1 — Inference and tool selection
        Agent->>LLM: POST /chat/completions
        LLM->>Provider: Chat Completions request
        Provider-->>LLM: HTTP 200, text/event-stream
        LLM-->>Agent: Streamed tool call
        Note right of LLM: 490 request tokens
        LLM->>LLM: Running total: 4,268 tokens
    end

    rect rgb(236, 253, 245)
        Note over Agent,API: Phase 2 — MCP policy and weather execution
        Agent->>MCP: tools/call, minutes=30<br/>Trace: 8f8fd8bf1386
        MCP->>MCP: Policy check: ALLOW
        MCP->>Weather: Forward tools/call
        Weather->>API: GET 15-minute forecast
        API-->>Weather: HTTP 200, zero rain
        Weather->>Weather: Create three 15-minute windows
        Weather-->>MCP: Structured RainForecast
        MCP-->>Agent: Structured tool result
    end

    rect rgb(254, 249, 235)
        Note over Agent,Provider: Phase 3 — Final synthesis and accounting
        Agent->>LLM: Conversation + structured tool result
        LLM->>Provider: Chat Completions request
        Provider-->>LLM: HTTP 200, text/event-stream
        LLM-->>Agent: Streamed final answer
        LLM->>LLM: Record 623 response-turn tokens
        LLM->>LLM: Running total: 4,891 tokens
        Agent-->>User: No rain forecast for next 30 minutes
    end

    Note over MCP,Weather: The 60-minute case is denied by the MCP Gateway<br/>before Weather MCP or Open-Meteo is contacted.
```

A fuller participant and responsibility description is in [V9 runtime sequence](docs/V9_SEQUENCE.md).
