# V9 runtime sequence

The following diagram is based on the merged runtime log for the 30-minute 11:02:40 UTC run. Its MCP tool-call trace is `8f8fd8bf1386`.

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

    Note over MCP,Weather: For 60 minutes, the MCP Gateway denies the call<br/>before Weather MCP or Open-Meteo is contacted.
```

## Runtime evidence

- The first LLM turn used 388 prompt and 102 completion tokens: 490 total.
- The second LLM turn used 543 prompt and 80 completion tokens: 623 total.
- The second turn raised the gateway's running prompt/completion/total totals to 3,957 / 934 / 4,891.
- The MCP Gateway allowed `minutes=30` for trace `8f8fd8bf1386`.
- Weather MCP received three 15-minute forecast windows with `0.0 mm` rain from Open-Meteo.
- The final model answer stated that no rain was forecast for Bognor Regis in the next 30 minutes.

## Component responsibilities

- **Agent:** MCP discovery, model orchestration, tool-call dispatch, and final answer handling.
- **LLM Gateway:** Transparent Chat Completions forwarding and running prompt/completion/total token accounting.
- **LLM Provider:** Generates the tool call and final forecast response.
- **MCP Gateway:** Independent enforcement of the 30-minute forecast policy.
- **Weather MCP:** Live Open-Meteo retrieval and conversion into 15-minute forecast windows.
- **Open-Meteo:** External weather-data source.
