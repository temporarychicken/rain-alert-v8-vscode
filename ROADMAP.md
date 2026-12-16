# Rain Alert roadmap

## Wish list

### Add an AI gateway to the model path

**Status** Parked for later.

Put an AI gateway between the rain agent and GroqCloud. The point of the lab extension would be to demonstrate policy and telemetry on model traffic alongside the existing 30-minute policy on MCP tool calls.

Possible first demo: route the model exchange through the gateway and show it in the shared trace. Token budgets and model routing are ideas to consider once the gateway work is picked up.

## Implemented

### V9 LLM gateway — token utilization tracking

The local LLM gateway forwards OpenAI-compatible Chat Completions traffic and records prompt, completion and total token usage in the shared rolling transcript. Running totals are maintained by the gateway process and written whenever a model call completes or fails upstream.

## Future work

### Unified AI gateway

Consider consolidating the separate MCP gateway and LLM gateway behind one commercial or open-source platform. Preserve separate MCP policy and LLM usage accounting rather than merging their observability or policy semantics.
