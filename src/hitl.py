"""
hitl.py — Human-in-the-loop approval gate
CtrlGarage · https://ctrlgarage.dev

When an agent wants to execute a tool that requires_approval=True:
  1. Agent calls hitl.request_and_wait(session_id, tool_name, args)
  2. An approval request is stored in Redis with status "pending"
  3. The gate polls until: approved, rejected, or timeout
  4. The operator approves/rejects via POST /sessions/{id}/approve or /reject

In production, wire the approval request to:
  - Slack (send message with Approve/Reject buttons)
  - PagerDuty (create incident with action buttons)
  - Your internal ops tool
  - Email with a magic link
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid

import redis.asyncio as aioredis

logger = logging.getLogger(__name__)

HITL_TIMEOUT = int(os.getenv("HITL_TIMEOUT_SECONDS", "300"))  # 5 min default
POLL_INTERVAL = 2  # seconds between Redis polls


class HITLGate:
    def __init__(self, redis: aioredis.Redis):
        self.redis = redis

    def _key(self, session_id: str) -> str:
        return f"hitl:{session_id}:approval"

    async def request_and_wait(
        self,
        session_id: str,
        tool_name: str,
        tool_args: dict,
        description: str,
    ) -> bool:
        """
        Store an approval request and poll until approved/rejected/timeout.
        Returns True if approved, False if rejected or timed out.
        """
        approval_id = str(uuid.uuid4())
        payload = {
            "approval_id":  approval_id,
            "session_id":   session_id,
            "tool_name":    tool_name,
            "tool_args":    tool_args,
            "description":  description,
            "status":       "pending",
            "requested_at": time.time(),
        }
        key = self._key(session_id)
        await self.redis.setex(key, HITL_TIMEOUT + 60, json.dumps(payload))

        logger.info("[HITL] Waiting for approval — session=%s tool=%s", session_id, tool_name)

        # ── Notify your ops team here ──────────────────────────────────────────
        # await self._notify_slack(session_id, tool_name, tool_args)
        # await self._notify_pagerduty(session_id, tool_name, tool_args)

        # ── Poll for decision ──────────────────────────────────────────────────
        deadline = time.monotonic() + HITL_TIMEOUT
        while time.monotonic() < deadline:
            await asyncio.sleep(POLL_INTERVAL)
            raw = await self.redis.get(key)
            if not raw:
                logger.warning("[HITL] Approval record disappeared — treating as rejected")
                return False
            record = json.loads(raw)
            status = record.get("status")
            if status == "approved":
                logger.info("[HITL] Approved — session=%s tool=%s", session_id, tool_name)
                await self.redis.delete(key)
                return True
            elif status == "rejected":
                logger.info("[HITL] Rejected — session=%s tool=%s", session_id, tool_name)
                await self.redis.delete(key)
                return False

        # Timeout
        logger.warning("[HITL] Timeout waiting for approval — session=%s tool=%s", session_id, tool_name)
        await self.redis.delete(key)
        return False

    async def approve(self, session_id: str) -> bool:
        """Approve a pending HITL request. Called by the operator via API."""
        return await self._set_status(session_id, "approved")

    async def reject(self, session_id: str) -> bool:
        """Reject a pending HITL request. Called by the operator via API."""
        return await self._set_status(session_id, "rejected")

    async def get_pending(self, session_id: str) -> dict | None:
        """Return the current pending approval request, if any."""
        raw = await self.redis.get(self._key(session_id))
        return json.loads(raw) if raw else None

    async def _set_status(self, session_id: str, status: str) -> bool:
        key = self._key(session_id)
        raw = await self.redis.get(key)
        if not raw:
            return False
        record = json.loads(raw)
        record["status"] = status
        record["decided_at"] = time.time()
        await self.redis.setex(key, 300, json.dumps(record))
        return True

    # ── Optional: Slack notification ──────────────────────────────────────────
    # async def _notify_slack(self, session_id, tool_name, args):
    #     import httpx, os
    #     webhook = os.getenv("SLACK_WEBHOOK_URL")
    #     if not webhook: return
    #     msg = {
    #         "text": f"⚠ Agent approval required",
    #         "blocks": [
    #             {"type": "section", "text": {"type": "mrkdwn",
    #                 "text": f"*Agent wants to call `{tool_name}`*\n```{json.dumps(args, indent=2)[:800]}```"}},
    #             {"type": "section", "text": {"type": "mrkdwn",
    #                 "text": f"Session: `{session_id}`\nApprove: `POST /sessions/{session_id}/approve`\nReject: `POST /sessions/{session_id}/reject`"}}
    #         ]
    #     }
    #     async with httpx.AsyncClient() as c:
    #         await c.post(webhook, json=msg)
