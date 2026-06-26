"""
main.py — FastAPI application for agent-starter
CtrlGarage · https://ctrlgarage.dev

Endpoints:
  POST /run                        — Start an agent session
  GET  /sessions/{id}              — Get session status + result
  GET  /sessions/{id}/log          — Full audit log for a session
  POST /sessions/{id}/approve      — Approve a pending HITL request
  POST /sessions/{id}/reject       — Reject a pending HITL request
  GET  /sessions/{id}/pending      — Get current pending HITL request
  GET  /sessions                   — List recent sessions
  GET  /health                     — Liveness check
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import redis.asyncio as aioredis
from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from .agent import run_agent, AgentSession
from .audit import AuditLog
from .budget import BudgetTracker
from .hitl import HITLGate

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger(__name__)

AGENT_SYSTEM_PROMPT = """You are a helpful, precise, and safe AI agent.

## Rules
- Use tools to gather information before answering. Do not guess.
- Be concise and factual. Do not pad responses.
- For irreversible actions (writing files, sending emails): clearly state what you intend to do and why before calling the tool.
- If you are uncertain, ask for clarification rather than proceeding.
- If a tool fails, explain what happened and what alternative approach you'll take.

## Safety
- Never attempt to access systems or data outside your assigned tools.
- If a task seems harmful or out of scope, decline and explain why.
"""

# ── App ────────────────────────────────────────────────────────────────────────
app = FastAPI(
    title="Agent Starter",
    description="Production-safe LLM agent with HITL approval gates, budget limits, and audit logging.",
    version="1.0.0",
)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

openai_client: AsyncOpenAI
redis_client: aioredis.Redis
audit: AuditLog
budget: BudgetTracker
hitl: HITLGate

# In-memory session cache (use Redis or DB for multi-instance prod deployments)
sessions: dict[str, AgentSession] = {}


@app.on_event("startup")
async def startup():
    global openai_client, redis_client, audit, budget, hitl
    openai_client = AsyncOpenAI()
    redis_client  = await aioredis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379"), decode_responses=True)
    audit  = AuditLog(os.getenv("DB_PATH", "./data/audit.db"))
    budget = BudgetTracker(redis_client)
    hitl   = HITLGate(redis_client)
    logger.info("Agent starter ready")


@app.on_event("shutdown")
async def shutdown():
    await redis_client.close()


# ── Models ─────────────────────────────────────────────────────────────────────
class RunRequest(BaseModel):
    task:          str          = Field(..., description="The task for the agent to complete")
    system_prompt: str | None   = Field(default=None, description="Override the default system prompt")
    model:         str          = Field(default="gpt-4o", description="LLM model to use")
    max_budget:    float        = Field(default=1.00, description="Max spend in USD before agent is halted")

class RunResponse(BaseModel):
    session_id: str
    status:     str
    message:    str


# ── Endpoints ──────────────────────────────────────────────────────────────────
@app.get("/health")
async def health():
    await redis_client.ping()
    return {"status": "ok"}


@app.post("/run", response_model=RunResponse, status_code=202)
async def run(req: RunRequest, background_tasks: BackgroundTasks):
    """Start an agent session. Runs asynchronously — poll /sessions/{id} for status."""
    import uuid
    session_id = str(uuid.uuid4())
    sessions[session_id] = AgentSession(session_id=session_id, task=req.task, status="queued")

    async def _run():
        b = BudgetTracker(redis_client, max_usd=req.max_budget)
        session = await run_agent(
            task=req.task,
            system_prompt=req.system_prompt or AGENT_SYSTEM_PROMPT,
            openai_client=openai_client,
            audit=audit,
            budget=b,
            hitl=hitl,
            session_id=session_id,
            model=req.model,
        )
        sessions[session_id] = session

    background_tasks.add_task(_run)
    return RunResponse(
        session_id=session_id,
        status="queued",
        message=f"Agent session started. Poll GET /sessions/{session_id} for status.",
    )


@app.get("/sessions/{session_id}")
async def get_session(session_id: str):
    """Get the current status and result of a session."""
    session = sessions.get(session_id)
    if not session:
        raise HTTPException(404, f"Session {session_id} not found")
    return {
        "session_id":     session.session_id,
        "status":         session.status,
        "task":           session.task,
        "result":         session.result,
        "iterations":     session.iterations,
        "cost_usd":       round(session.total_cost_usd, 6),
        "elapsed_s":      round(session.started_at and (__import__("time").time() - session.started_at), 1),
    }


@app.get("/sessions/{session_id}/log")
async def get_session_log(session_id: str):
    """Full immutable audit log for a session."""
    return {"session_id": session_id, "events": audit.get_session_log(session_id)}


@app.get("/sessions/{session_id}/pending")
async def get_pending_approval(session_id: str):
    """Returns the pending HITL approval request, if any."""
    pending = await hitl.get_pending(session_id)
    if not pending:
        return {"status": "none"}
    return pending


@app.post("/sessions/{session_id}/approve")
async def approve(session_id: str):
    """Approve a pending tool execution."""
    ok = await hitl.approve(session_id)
    if not ok:
        raise HTTPException(404, "No pending approval request for this session")
    await audit.log_event(session_id, "hitl_approved_via_api", {})
    return {"status": "approved", "session_id": session_id}


@app.post("/sessions/{session_id}/reject")
async def reject(session_id: str):
    """Reject a pending tool execution."""
    ok = await hitl.reject(session_id)
    if not ok:
        raise HTTPException(404, "No pending approval request for this session")
    await audit.log_event(session_id, "hitl_rejected_via_api", {})
    return {"status": "rejected", "session_id": session_id}


@app.get("/sessions")
async def list_sessions():
    """List recent sessions from the audit log."""
    return {"sessions": audit.get_recent_sessions()}
