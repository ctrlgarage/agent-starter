"""
audit.py — Immutable audit log for all agent actions
CtrlGarage · https://ctrlgarage.dev

Every agent event (session start, tool call, HITL decision, result) is
written to SQLite. The audit log is append-only — records are never updated.

This gives you:
  - Full reproducibility: replay any session step-by-step
  - Accountability: who approved what, when, for which session
  - Debugging: see exact tool inputs/outputs at each iteration
  - Compliance: EU AI Act requires audit trails for high-risk systems
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path

logger = logging.getLogger(__name__)


class AuditLog:
    def __init__(self, db_path: str):
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS agent_events (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id  TEXT    NOT NULL,
                    event_type  TEXT    NOT NULL,
                    payload     TEXT,
                    ts          REAL    NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_session ON agent_events(session_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_type ON agent_events(event_type)")
            conn.commit()

    async def log_event(self, session_id: str, event_type: str, payload: dict | None = None):
        """Append an event to the audit log."""
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO agent_events (session_id, event_type, payload, ts) VALUES (?, ?, ?, ?)",
                    (session_id, event_type, json.dumps(payload or {}), time.time()),
                )
                conn.commit()
        except Exception as e:
            logger.error("Audit log write failed: %s", e)

    def get_session_log(self, session_id: str) -> list[dict]:
        """Retrieve all events for a session, ordered by time."""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT event_type, payload, ts FROM agent_events WHERE session_id = ? ORDER BY ts",
                (session_id,),
            ).fetchall()
        return [
            {"event": r[0], "payload": json.loads(r[1]), "ts": r[2]}
            for r in rows
        ]

    def get_recent_sessions(self, limit: int = 50) -> list[dict]:
        """Return the most recent session start events."""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """SELECT session_id, payload, ts FROM agent_events
                   WHERE event_type = 'session_start'
                   ORDER BY ts DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [
            {"session_id": r[0], "task": json.loads(r[1]).get("task"), "started_at": r[2]}
            for r in rows
        ]

    def get_cost_summary(self) -> dict:
        """Aggregate total cost across all sessions."""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT payload FROM agent_events WHERE event_type = 'session_complete'"
            ).fetchall()
        total = sum(json.loads(r[0]).get("cost_usd", 0) for r in rows)
        return {"total_cost_usd": round(total, 6), "sessions": len(rows)}
