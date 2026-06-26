"""
agent.py — Core agent loop with tool calling, budget enforcement, and HITL gates
CtrlGarage · https://ctrlgarage.dev

The agent loop:
  1. Call LLM with current messages + available tools
  2. If LLM returns a tool call:
     a. Check budget — abort if exceeded
     b. If tool requires_approval → pause, request human approval, wait
     c. Execute tool → append result to messages
     d. Repeat from step 1 (up to MAX_ITERATIONS)
  3. If LLM returns a final answer → return it
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessage

from .audit import AuditLog
from .budget import BudgetTracker
from .hitl import HITLGate
from .tools import TOOL_REGISTRY, ToolResult

logger = logging.getLogger(__name__)

MAX_ITERATIONS = int(os.getenv("MAX_ITERATIONS", "10"))
AGENT_MODEL    = os.getenv("AGENT_MODEL", "gpt-4o")

# Token cost estimates (USD per 1k tokens) — update as pricing changes
COST_TABLE = {
    "gpt-4o":          {"input": 0.0025, "output": 0.010},
    "gpt-4o-mini":     {"input": 0.00015, "output": 0.0006},
    "claude-sonnet-4-6": {"input": 0.003, "output": 0.015},
}


@dataclass
class AgentSession:
    session_id: str
    task: str
    model: str = AGENT_MODEL
    messages: list[dict] = field(default_factory=list)
    iterations: int = 0
    total_cost_usd: float = 0.0
    status: str = "running"   # running | completed | aborted | awaiting_approval
    result: str | None = None
    started_at: float = field(default_factory=time.time)


async def run_agent(
    task: str,
    system_prompt: str,
    openai_client: AsyncOpenAI,
    audit: AuditLog,
    budget: BudgetTracker,
    hitl: HITLGate,
    session_id: str | None = None,
    model: str = AGENT_MODEL,
    extra_tools: list[dict] | None = None,
) -> AgentSession:
    """
    Run the agent loop for a given task.
    Returns an AgentSession with the final result, cost, and iteration count.
    """
    session_id = session_id or str(uuid.uuid4())
    session = AgentSession(session_id=session_id, task=task, model=model)

    # Build tool definitions for the LLM
    available_tools = [
        {"type": "function", "function": tool.schema}
        for tool in TOOL_REGISTRY.values()
    ]
    if extra_tools:
        available_tools.extend(extra_tools)

    # Initial messages
    session.messages = [
        {"role": "system",  "content": system_prompt},
        {"role": "user",    "content": task},
    ]

    await audit.log_event(session_id, "session_start", {"task": task, "model": model})

    while session.iterations < MAX_ITERATIONS:
        session.iterations += 1
        logger.info("[%s] Iteration %d", session_id, session.iterations)

        # ── LLM call ──────────────────────────────────────────────────────────
        try:
            response = await openai_client.chat.completions.create(
                model=model,
                messages=session.messages,
                tools=available_tools,
                tool_choice="auto",
                temperature=0,
            )
        except Exception as e:
            await audit.log_event(session_id, "llm_error", {"error": str(e)})
            session.status = "aborted"
            session.result = f"LLM call failed: {e}"
            return session

        # ── Cost tracking ──────────────────────────────────────────────────────
        usage = response.usage
        if usage:
            costs = COST_TABLE.get(model, {"input": 0.003, "output": 0.015})
            call_cost = (
                (usage.prompt_tokens / 1000) * costs["input"] +
                (usage.completion_tokens / 1000) * costs["output"]
            )
            session.total_cost_usd += call_cost
            await budget.record_spend(session_id, call_cost)

            if not await budget.within_limit(session_id):
                await audit.log_event(session_id, "budget_exceeded", {"total_usd": session.total_cost_usd})
                session.status = "aborted"
                session.result = f"Agent aborted: budget limit reached (${session.total_cost_usd:.4f} spent)"
                return session

        choice = response.choices[0]
        message: ChatCompletionMessage = choice.message
        session.messages.append(message.model_dump(exclude_none=True))

        # ── Final answer ───────────────────────────────────────────────────────
        if choice.finish_reason == "stop" or not message.tool_calls:
            session.status = "completed"
            session.result = message.content
            await audit.log_event(session_id, "session_complete", {
                "result":      message.content,
                "iterations":  session.iterations,
                "cost_usd":    session.total_cost_usd,
            })
            return session

        # ── Tool calls ─────────────────────────────────────────────────────────
        for tool_call in message.tool_calls:
            fn_name  = tool_call.function.name
            fn_args  = json.loads(tool_call.function.arguments or "{}")
            call_id  = tool_call.id

            await audit.log_event(session_id, "tool_call", {
                "tool": fn_name, "args": fn_args, "call_id": call_id,
            })

            # ── HITL gate ──────────────────────────────────────────────────────
            tool_def = TOOL_REGISTRY.get(fn_name)
            if tool_def and tool_def.requires_approval:
                logger.info("[%s] HITL gate: %s — waiting for approval", session_id, fn_name)
                session.status = "awaiting_approval"

                approved = await hitl.request_and_wait(
                    session_id=session_id,
                    tool_name=fn_name,
                    tool_args=fn_args,
                    description=tool_def.description,
                )

                if not approved:
                    await audit.log_event(session_id, "tool_rejected", {"tool": fn_name, "call_id": call_id})
                    result = ToolResult(output="Tool call was rejected by human reviewer. Do not retry this action.", error=True)
                else:
                    await audit.log_event(session_id, "tool_approved", {"tool": fn_name, "call_id": call_id})
                    session.status = "running"
                    result = await execute_tool(fn_name, fn_args)
            else:
                result = await execute_tool(fn_name, fn_args)

            await audit.log_event(session_id, "tool_result", {
                "tool": fn_name, "call_id": call_id,
                "output": result.output[:500], "error": result.error,
            })

            # Append tool result to messages
            session.messages.append({
                "role":         "tool",
                "tool_call_id": call_id,
                "content":      result.output,
            })

    # Max iterations reached
    session.status = "aborted"
    session.result = f"Agent reached maximum iteration limit ({MAX_ITERATIONS}). Last response may be incomplete."
    await audit.log_event(session_id, "max_iterations_reached", {"iterations": session.iterations})
    return session


async def execute_tool(name: str, args: dict[str, Any]) -> ToolResult:
    """Execute a registered tool and return its result."""
    tool = TOOL_REGISTRY.get(name)
    if not tool:
        return ToolResult(output=f"Unknown tool: {name}", error=True)
    try:
        result = await tool.execute(args)
        return result
    except Exception as e:
        logger.exception("Tool execution error: %s", name)
        return ToolResult(output=f"Tool error: {e}", error=True)
