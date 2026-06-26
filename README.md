# agent-starter

**Production-safe LLM agent with human-in-the-loop gates, budget limits, and immutable audit logging.**

Most agent tutorials give you a loop that runs to completion. This one stops and asks before it does something irreversible.

Built by [CtrlGarage](https://ctrlgarage.dev) — independent AI/DevOps consultancy.

---

## The problem with bare agents

The OWASP LLM Top 10 (2025) calls it the "lethal trifecta" of agentic systems:

1. **Excessive agency** — tool permissions broader than needed
2. **No human oversight** — irreversible actions execute without review  
3. **No audit trail** — no record of what the agent did or why

This starter fixes all three out of the box.

---

## What's included

| Feature | Where |
|---|---|
| Agent loop with tool calling | `src/agent.py` |
| Tool registry — add your own tools | `src/tools.py` |
| Human-in-the-loop approval gate | `src/hitl.py` |
| Per-session budget enforcement | `src/budget.py` |
| Immutable SQLite audit log | `src/audit.py` |
| REST API (run, status, approve, reject) | `src/main.py` |

---

## Quick start

```bash
cp .env.example .env
# Add your OPENAI_API_KEY

docker compose up -d
open http://localhost:8000/docs
```

---

## Running an agent

```bash
# Start a session
curl -X POST http://localhost:8000/run \
  -H "Content-Type: application/json" \
  -d '{"task": "Calculate the compound interest on $10,000 at 5% for 10 years"}'

# Returns:
# {"session_id": "abc-123", "status": "queued", ...}

# Poll for result
curl http://localhost:8000/sessions/abc-123
```

---

## Human-in-the-loop

When the agent wants to call a tool marked `requires_approval=True` (write_file, send_email), it pauses and waits:

```bash
# 1. Check if approval is needed
curl http://localhost:8000/sessions/abc-123/pending

# Returns:
# {
#   "tool_name": "send_email",
#   "tool_args": {"to": "ceo@example.com", "subject": "...", "body": "..."},
#   "status": "pending"
# }

# 2. Approve or reject
curl -X POST http://localhost:8000/sessions/abc-123/approve
# or
curl -X POST http://localhost:8000/sessions/abc-123/reject
```

Wire to Slack for a one-click approve/reject in your ops channel (see the commented code in `src/hitl.py`).

---

## Adding tools

```python
# src/tools.py
class MyTool(BaseTool):
    name        = "my_tool"
    description = "Does something useful."
    requires_approval = False   # set True for irreversible actions
    schema = {
        "name": "my_tool",
        "description": "Does something useful.",
        "parameters": {
            "type": "object",
            "properties": {
                "input": {"type": "string", "description": "Input for the tool"}
            },
            "required": ["input"]
        }
    }

    async def execute(self, args: dict) -> ToolResult:
        result = do_something(args["input"])
        return ToolResult(output=str(result))

# Register it
TOOL_REGISTRY["my_tool"] = MyTool()
```

---

## Audit log

Every action is logged to SQLite — immutable, queryable, exportable:

```bash
# Full log for a session
curl http://localhost:8000/sessions/abc-123/log

# Direct SQLite query
sqlite3 data/audit.db "SELECT event_type, payload, datetime(ts, 'unixepoch') FROM agent_events WHERE session_id='abc-123'"
```

---

## Budget enforcement

Set `MAX_BUDGET_USD` in `.env`. The agent aborts with a clear message if LLM costs exceed the limit. Cost is tracked per-session using real token counts against model pricing tables in `src/agent.py`.

---

## Production checklist

- [ ] Wire HITL to Slack/PagerDuty (see `src/hitl.py` comments)
- [ ] Tighten `ALLOWED_DIRS` in file tools to your specific workspace path
- [ ] Set per-tool timeout limits (add `asyncio.wait_for` in `execute_tool`)
- [ ] Move session state from in-memory dict to Redis for multi-instance deployments
- [ ] Add authentication to the API (API key middleware or OAuth)
- [ ] Back up the `agent-db` volume containing the audit log

---

## Going further

Need help deploying agents safely in production — with your specific tools, approval workflows, and compliance requirements? [Book a free diagnostic with CtrlGarage](https://ctrlgarage.dev/book.html).

---

MIT License · [ctrlgarage.dev](https://ctrlgarage.dev)
