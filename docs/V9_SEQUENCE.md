# V9 runtime sequence

The following diagram describes the normal 30-minute request as implemented by the v9 code. It is not derived from any vendor's reconstructed diagram.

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

    User->>Agent: --once --minutes 30

    rect rgb(248, 250, 252)
        Note over Agent,MCP: MCP discovery
        Agent->>MCP: initialize / tools/list
        MCP->>Weather: Forward tools/list
        Weather-->>MCP: get_rain_forecast schema
        MCP-->>Agent: Discovered tool schema
    end

    rect rgb(245, 243, 255)
        Note over Agent,Provider: Phase 1 — Model inference and tool selection
        Agent->>LLM: Chat Completions: task + tool schema
        LLM->>Provider: Forward Chat Completions request
        Provider-->>LLM: Streamed tool call
        LLM-->>Agent: Tool call: get_rain_forecast
        LLM->>LLM: Record usage and update running token totals
    end

    rect rgb(236, 253, 245)
        Note over Agent,API: Phase 2 — MCP policy and weather execution
        Agent->>MCP: tools/call: minutes=30
        MCP->>MCP: Independent policy check: 30-minute maximum
        MCP->>Weather: Forward allowed tools/call
        Weather->>API: GET 15-minute rain forecast
        API-->>Weather: Forecast data
        Weather-->>MCP: Structured 15-minute windows
        MCP-->>Agent: Structured tool result
    end

    rect rgb(254, 249, 235)
        Note over Agent,Provider: Phase 3 — Final answer and accounting
        Agent->>LLM: Chat Completions: conversation + tool result
        LLM->>Provider: Forward Chat Completions request
        Provider-->>LLM: Streamed final answer
        LLM-->>Agent: Streamed final answer
        LLM->>LLM: Record usage and update running token totals
        Agent-->>User: Concise rain forecast
    end

    Note over MCP,Weather: For 60 minutes, the MCP Gateway denies the call<br/>before Weather MCP or Open-Meteo is contacted.
```

## Component responsibilities

- **Agent:** MCP discovery, model orchestration, tool-call dispatch, and final answer handling.
- **LLM Gateway:** Transparent Chat Completions forwarding and running prompt/completion/total token accounting.
- **LLM Provider:** Generates the tool call and final forecast response.
- **MCP Gateway:** Independent enforcement of the 30-minute forecast policy.
- **Weather MCP:** Live Open-Meteo retrieval and conversion into 15-minute forecast windows.
- **Open-Meteo:** External weather-data source.
