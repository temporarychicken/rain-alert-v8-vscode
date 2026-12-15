# Rain alert v8

GroqCloud chooses a tool and its arguments, interprets the live forecast data and writes the answer. Python passes messages between the model and MCP, and the weather server retrieves and normalises Open-Meteo data. The proxy independently enforces a maximum lookahead of 30 minutes for each forecast call.

## Run on Windows

Open four PowerShell windows in the extracted folder. Use Python 3.11 or later.

**Window 1 · Weather MCP on port 8000**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe weather_mcp.py
```

**Window 2 · MCP proxy on port 8001**

```powershell
.\.venv\Scripts\python.exe mcp_proxy.py
```

**Window 3 · Agent**

Set a GroqCloud API key in this window. If the earlier setup already has both `OPENAI_BASE_URL` pointing to GroqCloud and its matching `OPENAI_API_KEY`, you can use those instead.

```powershell
$env:GROQ_API_KEY = ([pscredential]::new('Groq', (Read-Host 'Groq API key' -AsSecureString))).GetNetworkCredential().Password
.\.venv\Scripts\python.exe rain_agent.py --once --minutes 30
```

The default model is `openai/gpt-oss-20b` through GroqCloud's Chat Completions API. Use `--model MODEL` to choose another tool-capable model. Omit `--once` to check every 10 minutes while the window stays open. An ordinary forecast usually uses two model requests.

**Window 4 · Shared transcript**

```powershell
.\.venv\Scripts\python.exe rain_agent.py --tail
```

The follower merges the apps' UTF-8 `logs/competions_*.log` files by UTC timestamp and follows rotation. Each file rolls at 64 KiB by default. Use `--log-bytes 512` to exercise rotation in the agent. Press **Ctrl+C** to stop an app.

## What to show in training

| Try in window 3 | What to watch for |
|---|---|
| `rain_agent.py --once --minutes 30` | The agent calls MCP `tools/list`, gives the discovered schema to the model and logs the model's choice. The allowed call reaches Open-Meteo. The structured tool result goes back to the model for an answer. |
| `rain_agent.py --once --minutes 60` | If the model requests 60 minutes, the proxy logs **DENY** and returns an MCP tool error. The agent sends that error to the model so it can explain the limit. Only the discovery traffic reaches the weather server. |
| `rain_agent.py --once --ask "What can you help me with?"` | The model can answer without invoking a tool. Discovery still supplies the tool definitions. |

Run each example with `.\.venv\Scripts\python.exe` in front. You can also ask a weather question in your own words with `--ask`. The model receives Bognor Regis's coordinates as context. You can supply coordinates in the question for another location.

The trace pairs a model `TOOL CALL` with `TOOL DISPATCH`, the MCP call and the Open-Meteo exchange. A subsequent model request carries the MCP result or error with the original `tool_call_id` and streams the final `COMPLETION`. The model may request more than one tool call. The app caps each check at five model turns and four tool calls. A check that gets tool errors and no successful tool result prints the model's explanation and exits with status 1 in `--once` mode.

The model gets forecast windows or policy errors. Credentials stay in environment variables, and the trace records request bodies without authentication headers.
