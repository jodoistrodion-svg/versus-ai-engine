from __future__ import annotations
import sqlite3
import os
from pathlib import Path
from typing import List, Dict, Any, Optional

DB_DIR = Path(__file__).parent / "data"
DB_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DB_DIR / "versus_unified.db"


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_connection() as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,          -- 'telegram', 'web', 'desktop'
            user_id TEXT NOT NULL,         -- '1377985336', 'yoshi', etc.
            role TEXT NOT NULL,            -- 'user', 'assistant', 'system'
            provider TEXT,
            model TEXT,
            content TEXT NOT NULL,
            latency_ms INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            user_id TEXT NOT NULL,
            description TEXT,
            state JSON,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        conn.commit()


def save_message(
    source: str,
    user_id: str,
    role: str,
    content: str,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    latency_ms: int = 0
) -> int:
    with get_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO messages (source, user_id, role, provider, model, content, latency_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (source, str(user_id), role, provider, model, content, latency_ms)
        )
        conn.commit()
        return cur.lastrowid


def get_history(user_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
    with get_connection() as conn:
        if user_id:
            rows = conn.execute(
                """
                SELECT id, source, user_id, role, provider, model, content, latency_ms, created_at
                FROM messages
                WHERE user_id = ? OR user_id = '1377985336' OR user_id = 'yoshi'
                ORDER BY id ASC LIMIT ?
                """,
                (str(user_id), limit)
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, source, user_id, role, provider, model, content, latency_ms, created_at
                FROM messages
                ORDER BY id ASC LIMIT ?
                """,
                (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

init_db()
