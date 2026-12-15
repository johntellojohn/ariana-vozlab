"""SQLite request and call session log store for /admin observability."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class RequestLogStore:
    """Stores incoming voice sessions, tool/API requests, and turn latency metrics."""

    def __init__(self, data_dir: Path) -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = data_dir / "vozlab.db"
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS request_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    request_type TEXT NOT NULL,
                    tenant TEXT DEFAULT '',
                    agent_id TEXT DEFAULT '',
                    call_id TEXT DEFAULT '',
                    model TEXT DEFAULT '',
                    voice TEXT DEFAULT '',
                    speed REAL DEFAULT 1.0,
                    stt_ms INTEGER DEFAULT 0,
                    llm_ms INTEGER DEFAULT 0,
                    tts_ms INTEGER DEFAULT 0,
                    total_ms INTEGER DEFAULT 0,
                    status TEXT NOT NULL,
                    summary TEXT DEFAULT '',
                    error TEXT DEFAULT ''
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_request_logs_created_at ON request_logs(created_at DESC)"
            )
            conn.commit()

    def record(
        self,
        *,
        request_type: str,
        status: str,
        tenant: str = "",
        agent_id: str = "",
        call_id: str = "",
        model: str = "",
        voice: str = "",
        speed: float = 1.0,
        stt_ms: int = 0,
        llm_ms: int = 0,
        tts_ms: int = 0,
        total_ms: int = 0,
        summary: str = "",
        error: str = "",
    ) -> int:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO request_logs (
                    created_at, request_type, tenant, agent_id, call_id,
                    model, voice, speed, stt_ms, llm_ms, tts_ms, total_ms,
                    status, summary, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now_iso,
                    request_type,
                    tenant,
                    str(agent_id or ""),
                    call_id,
                    model,
                    voice,
                    float(speed),
                    int(stt_ms),
                    int(llm_ms),
                    int(tts_ms),
                    int(total_ms),
                    status,
                    summary[:500],
                    error[:500],
                ),
            )
            conn.commit()
            return int(cursor.lastrowid or 0)

    def list_recent(
        self,
        *,
        limit: int = 100,
        tenant: str = "",
        status: str = "",
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(500, int(limit)))
        clauses: list[str] = []
        params: list[Any] = []
        if tenant.strip():
            clauses.append("tenant LIKE ?")
            params.append(f"%{tenant.strip()}%")
        if status.strip():
            clauses.append("status = ?")
            params.append(status.strip())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM request_logs {where_sql} ORDER BY id DESC LIMIT ?"
        params.append(safe_limit)

        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def metrics_summary(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_requests,
                    SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS error_count,
                    ROUND(AVG(CASE WHEN request_type = 'voice_turn' AND total_ms > 0 THEN total_ms END), 0) AS avg_total_ms
                FROM request_logs
                """
            ).fetchone()
            return {
                "total_requests": int(row["total_requests"] or 0),
                "error_count": int(row["error_count"] or 0),
                "avg_total_ms": int(row["avg_total_ms"] or 0),
            }
