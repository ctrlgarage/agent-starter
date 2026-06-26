"""
budget.py — Per-session spend tracking and budget enforcement
CtrlGarage · https://ctrlgarage.dev
"""
from __future__ import annotations
import os
import redis.asyncio as aioredis

MAX_BUDGET_USD = float(os.getenv("MAX_BUDGET_USD", "1.00"))


class BudgetTracker:
    def __init__(self, redis: aioredis.Redis, max_usd: float = MAX_BUDGET_USD):
        self.redis = redis
        self.max_usd = max_usd

    def _key(self, session_id: str) -> str:
        return f"budget:{session_id}"

    async def record_spend(self, session_id: str, amount_usd: float):
        key = self._key(session_id)
        await self.redis.incrbyfloat(key, amount_usd)
        await self.redis.expire(key, 86400)  # expire after 24h

    async def get_spent(self, session_id: str) -> float:
        val = await self.redis.get(self._key(session_id))
        return float(val) if val else 0.0

    async def within_limit(self, session_id: str) -> bool:
        return await self.get_spent(session_id) <= self.max_usd
