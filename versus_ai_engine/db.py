from __future__ import annotations
import sqlite3
import os
import json
import time
from pathlib import Path
from typing import List, Dict, Any, Optional

DB_DIR = Path(__file__).parent / "data"
DB_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DB_DIR / "versus_unified.db"


class _AutoClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            return super().__exit__(exc_type, exc_val, exc_tb)
        finally:
            self.close()


def get_connection(timeout: float = 15.0) -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=timeout, check_same_thread=False, factory=_AutoClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db():
    with get_connection() as conn:
        # Schema Version Tracking Table (Point 30)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_versions (
            version INTEGER PRIMARY KEY,
            applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            description TEXT NOT NULL
        )
        """)

        # Users Table
        conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            username TEXT UNIQUE,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT DEFAULT '',
            provider TEXT NOT NULL,
            avatar_url TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_login_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        try:
            conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT DEFAULT ''")
        except Exception:
            pass
        try:
            conn.execute("ALTER TABLE users ADD COLUMN username TEXT DEFAULT ''")
        except Exception:
            pass

        # Legacy & Sync Messages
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

        # Projects Table
        conn.execute("""
        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            user_id TEXT NOT NULL DEFAULT 'yoshi',
            description TEXT DEFAULT '',
            system_prompt TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # Knowledge Sources Table
        conn.execute("""
        CREATE TABLE IF NOT EXISTS knowledge_sources (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            name TEXT NOT NULL,
            file_type TEXT NOT NULL,
            size_bytes INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'PENDING',
            error_message TEXT,
            raw_text TEXT,
            chunks_count INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
        """)

        # Knowledge Chunks Table for Search & RAG
        conn.execute("""
        CREATE TABLE IF NOT EXISTS knowledge_chunks (
            id TEXT PRIMARY KEY,
            source_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            content TEXT NOT NULL,
            page_number INTEGER DEFAULT 1,
            section_title TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (source_id) REFERENCES knowledge_sources(id) ON DELETE CASCADE
        )
        """)

        # SQLite FTS5 Table for Fast Knowledge Search
        try:
            conn.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
                chunk_id UNINDEXED,
                project_id UNINDEXED,
                source_name,
                content,
                tokenize='unicode61'
            )
            """)
            conn.execute("""
            CREATE TRIGGER IF NOT EXISTS trg_knowledge_chunks_ad
            AFTER DELETE ON knowledge_chunks
            BEGIN
                DELETE FROM knowledge_fts WHERE chunk_id = OLD.id;
            END;
            """)
        except Exception:
            pass  # Fallback if FTS5 is not loaded

        # Agent Profiles Table
        conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_profiles (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            role TEXT NOT NULL,
            description TEXT DEFAULT '',
            model_slug TEXT DEFAULT 'auto',
            provider_slug TEXT DEFAULT 'auto',
            instructions_source TEXT DEFAULT 'AGENTS.md',
            custom_instructions TEXT DEFAULT '',
            tool_permissions TEXT DEFAULT '["files","web_search"]',
            is_active INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # Teams & Team Members
        conn.execute("""
        CREATE TABLE IF NOT EXISTS teams (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            project_id TEXT,
            delegator_model TEXT DEFAULT 'auto',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        conn.execute("""
        CREATE TABLE IF NOT EXISTS team_members (
            id TEXT PRIMARY KEY,
            team_id TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            assigned_model TEXT,
            is_required INTEGER DEFAULT 1,
            FOREIGN KEY (team_id) REFERENCES teams(id) ON DELETE CASCADE,
            FOREIGN KEY (agent_id) REFERENCES agent_profiles(id) ON DELETE CASCADE
        )
        """)

        # Provider Connections & Credentials
        conn.execute("""
        CREATE TABLE IF NOT EXISTS provider_connections (
            provider_slug TEXT PRIMARY KEY,
            api_key_masked TEXT,
            api_key_encrypted TEXT,
            custom_base_url TEXT,
            status TEXT DEFAULT 'NOT_CONFIGURED',
            last_checked_at TIMESTAMP,
            last_error TEXT,
            latency_ms INTEGER DEFAULT 0
        )
        """)

        # Execution Sessions
        conn.execute("""
        CREATE TABLE IF NOT EXISTS execution_sessions (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            title TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'delegator',
            status TEXT NOT NULL DEFAULT 'IDLE',
            delegator_model TEXT DEFAULT 'auto',
            team_id TEXT,
            draft_prompt TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # Session Tasks & Events
        conn.execute("""
        CREATE TABLE IF NOT EXISTS session_tasks (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            parent_task_id TEXT,
            assigned_agent_id TEXT,
            assigned_model TEXT,
            title TEXT NOT NULL,
            prompt TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'QUEUED',
            result_text TEXT,
            error_message TEXT,
            tokens_in INTEGER DEFAULT 0,
            tokens_out INTEGER DEFAULT 0,
            latency_ms INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (session_id) REFERENCES execution_sessions(id) ON DELETE CASCADE
        )
        """)

        # Server-Gated Approvals
        conn.execute("""
        CREATE TABLE IF NOT EXISTS server_approvals (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            initiator_agent TEXT NOT NULL,
            action_name TEXT NOT NULL,
            target_scope TEXT NOT NULL,
            details_json TEXT NOT NULL,
            is_external_egress INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'PENDING',
            decided_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (session_id) REFERENCES execution_sessions(id) ON DELETE CASCADE
        )
        """)

        # Artifacts Table
        conn.execute("""
        CREATE TABLE IF NOT EXISTS session_artifacts (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            task_id TEXT,
            name TEXT NOT NULL,
            artifact_type TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (session_id) REFERENCES execution_sessions(id) ON DELETE CASCADE
        )
        """)

        # User Settings & Subscriptions
        conn.execute("""
        CREATE TABLE IF NOT EXISTS user_settings (
            user_id TEXT PRIMARY KEY,
            language TEXT DEFAULT 'ru',
            theme TEXT DEFAULT 'dark',
            routing_fallback_policy TEXT DEFAULT 'SAME_PROVIDER_FALLBACK',
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        conn.execute("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            user_id TEXT PRIMARY KEY,
            tier TEXT DEFAULT 'FREE',
            status TEXT DEFAULT 'REQUIRES_OWNER_CONFIG',
            billing_cycle TEXT DEFAULT 'MONTHLY',
            expires_at TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        conn.commit()

        # Seed default project if empty
        cur = conn.execute("SELECT COUNT(*) as cnt FROM projects")
        if cur.fetchone()["cnt"] == 0:
            conn.execute("""
            INSERT INTO projects (id, name, user_id, description, system_prompt)
            VALUES ('proj_versus', 'Versus', 'yoshi', 'Основной проект федерации 200 провайдеров и 1200 моделей', 'You are the Versus Supreme Orchestrator.')
            """)

        # Seed default team & agents from AGENTS.md
        cur = conn.execute("SELECT COUNT(*) as cnt FROM agent_profiles")
        if cur.fetchone()["cnt"] == 0:
            agents = [
                ("agent_delegator", "Делегатор", "Supreme Architect", "Ведёт задачу, распределяет подзадачи и контролирует результаты", "gemini-3.5-flash", "google_ai_studio", '["files","web_search","network"]'),
                ("agent_researcher", "Исследователь", "Research Specialist", "Сбор контекста, поиск фактов, анализ технической документации", "Meta-Llama-3.1-405B-Instruct", "sambanova", '["web_search"]'),
                ("agent_developer", "Разработчик", "Lead Code Architect", "Написание чистого, типизированного, модульного и проверенного кода", "qwen/qwen3.8-27b", "groqcloud", '["files"]'),
                ("agent_reviewer", "Ревьюер", "Code & Security Auditor", "Аудит синтаксиса, математических выкладок и безопасности решений", "llama3.1-70b", "cerebras", '["files"]')
            ]
            for a_id, name, role, desc, model, prov, perms in agents:
                conn.execute("""
                INSERT INTO agent_profiles (id, name, role, description, model_slug, provider_slug, tool_permissions)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (a_id, name, role, desc, model, prov, perms))

            conn.execute("""
            INSERT INTO teams (id, name, project_id, delegator_model)
            VALUES ('team_default', 'Versus Core Swarm', 'proj_versus', 'gemini-3.5-flash')
            """)

            for a_id in ["agent_researcher", "agent_developer", "agent_reviewer"]:
                conn.execute("""
                INSERT INTO team_members (id, team_id, agent_id, assigned_model, is_required)
                VALUES (?, 'team_default', ?, NULL, 1)
                """, (f"tm_{a_id}", a_id))

        # Seed default session if empty
        cur = conn.execute("SELECT COUNT(*) as cnt FROM execution_sessions")
        if cur.fetchone()["cnt"] == 0:
            conn.execute("""
            INSERT INTO execution_sessions (id, project_id, user_id, title, mode, status, delegator_model)
            VALUES ('sess_arch_review', 'proj_versus', 'yoshi', 'Разбор архитектуры', 'team', 'READY', 'gemini-3.5-flash')
            """)

        conn.commit()


# =========================================================================
# HELPER CRUD METHODS
# =========================================================================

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
    safe_limit = max(1, min(int(limit or 50), 500))
    with get_connection() as conn:
        if user_id:
            rows = conn.execute(
                """
                SELECT id, source, user_id, role, provider, model, content, latency_ms, created_at
                FROM messages
                WHERE user_id = ?
                ORDER BY id DESC LIMIT ?
                """,
                (str(user_id), safe_limit)
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, source, user_id, role, provider, model, content, latency_ms, created_at
                FROM messages
                ORDER BY id DESC LIMIT ?
                """,
                (safe_limit,)
            ).fetchall()
        return [dict(r) for r in reversed(rows)]


# ---------------- PROJECTS ----------------
def list_projects(user_id: Optional[str] = None) -> List[Dict[str, Any]]:
    with get_connection() as conn:
        if user_id:
            rows = conn.execute(
                "SELECT * FROM projects WHERE user_id = ? ORDER BY created_at DESC",
                (user_id,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM projects ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]


def get_project(project_id: str) -> Optional[Dict[str, Any]]:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return dict(row) if row else None


def create_project(project_id: str, name: str, description: str = "", system_prompt: str = "", user_id: str = "yoshi") -> Dict[str, Any]:
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO projects (id, name, description, system_prompt, user_id) VALUES (?, ?, ?, ?, ?)",
            (project_id, name, description, system_prompt, user_id)
        )
        conn.commit()
        return get_project(project_id) or {}


def update_project(project_id: str, name: str, description: str = "", system_prompt: str = "") -> Optional[Dict[str, Any]]:
    with get_connection() as conn:
        conn.execute(
            "UPDATE projects SET name = ?, description = ?, system_prompt = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (name, description, system_prompt, project_id)
        )
        conn.commit()
        return get_project(project_id)


def delete_project(project_id: str) -> bool:
    with get_connection() as conn:
        conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        conn.commit()
        return True


# ---------------- KNOWLEDGE SOURCES & CHUNKS ----------------
def list_knowledge_sources(project_id: str) -> List[Dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM knowledge_sources WHERE project_id = ? ORDER BY created_at DESC",
            (project_id,)
        ).fetchall()
        return [dict(r) for r in rows]


def add_knowledge_source(
    source_id: str,
    project_id: str,
    name: str,
    file_type: str,
    size_bytes: int,
    status: str = "PENDING",
    raw_text: str = ""
) -> Dict[str, Any]:
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO knowledge_sources (id, project_id, name, file_type, size_bytes, status, raw_text)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (source_id, project_id, name, file_type, size_bytes, status, raw_text)
        )
        conn.commit()
        row = conn.execute("SELECT * FROM knowledge_sources WHERE id = ?", (source_id,)).fetchone()
        return dict(row) if row else {}


def update_knowledge_source(
    source_id: str,
    status: str,
    chunks_count: int = 0,
    error_message: Optional[str] = None
):
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE knowledge_sources
            SET status = ?, chunks_count = ?, error_message = ?
            WHERE id = ?
            """,
            (status, chunks_count, error_message, source_id)
        )
        conn.commit()


def delete_knowledge_source(source_id: str) -> bool:
    with get_connection() as conn:
        try:
            conn.execute(
                "DELETE FROM knowledge_fts WHERE chunk_id IN (SELECT id FROM knowledge_chunks WHERE source_id = ?)",
                (source_id,),
            )
        except Exception:
            pass
        conn.execute("DELETE FROM knowledge_chunks WHERE source_id = ?", (source_id,))
        conn.execute("DELETE FROM knowledge_sources WHERE id = ?", (source_id,))
        conn.commit()
        return True


def insert_knowledge_chunks(chunks: List[Dict[str, Any]], source_name: str = ""):
    with get_connection() as conn:
        for c in chunks:
            conn.execute(
                """
                INSERT OR REPLACE INTO knowledge_chunks (id, source_id, project_id, chunk_index, content, page_number, section_title)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (c["id"], c["source_id"], c["project_id"], c["chunk_index"], c["content"], c.get("page_number", 1), c.get("section_title", ""))
            )
            try:
                conn.execute("DELETE FROM knowledge_fts WHERE chunk_id = ?", (c["id"],))
                conn.execute(
                    """
                    INSERT INTO knowledge_fts (chunk_id, project_id, source_name, content)
                    VALUES (?, ?, ?, ?)
                    """,
                    (c["id"], c["project_id"], source_name, c["content"])
                )
            except Exception:
                pass
        conn.commit()


def search_knowledge_chunks(project_id: str, query: str, limit: int = 5) -> List[Dict[str, Any]]:
    with get_connection() as conn:
        # First try SQLite FTS5 for high-performance BM25 keyword matching
        try:
            fts_query = " OR ".join([f'"{w}"' for w in query.replace('"', '').split() if len(w) > 2])
            if fts_query:
                rows = conn.execute(
                    """
                    SELECT c.id, c.source_id, c.project_id, c.chunk_index, c.content, c.page_number, c.section_title, s.name as source_name,
                           rank as score
                    FROM knowledge_fts f
                    JOIN knowledge_chunks c ON f.chunk_id = c.id
                    JOIN knowledge_sources s ON c.source_id = s.id
                    WHERE f.project_id = ? AND knowledge_fts MATCH ?
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    (project_id, fts_query, limit)
                ).fetchall()
                if rows:
                    return [dict(r) for r in rows]
        except Exception:
            pass

        # Fallback to LIKE keyword search if FTS5 not available or returned no rows
        words = [w.strip() for w in query.split() if len(w.strip()) > 3]
        if not words:
            words = [query.strip()]
        like_cond = " OR ".join(["c.content LIKE ?" for _ in words[:3]])
        params: List[Any] = [project_id] + [f"%{w}%" for w in words[:3]] + [limit]
        rows = conn.execute(
            f"""
            SELECT c.id, c.source_id, c.project_id, c.chunk_index, c.content, c.page_number, c.section_title, s.name as source_name, 1.0 as score
            FROM knowledge_chunks c
            JOIN knowledge_sources s ON c.source_id = s.id
            WHERE c.project_id = ? AND ({like_cond})
            LIMIT ?
            """,
            params
        ).fetchall()
        return [dict(r) for r in rows]


# ---------------- AGENTS & TEAMS ----------------
def list_agent_profiles() -> List[Dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM agent_profiles ORDER BY created_at ASC").fetchall()
        agents = []
        for r in rows:
            d = dict(r)
            try:
                d["tool_permissions"] = json.loads(d["tool_permissions"])
            except Exception:
                d["tool_permissions"] = ["files", "web_search"]
            agents.append(d)
        return agents


def save_agent_profile(
    agent_id: str,
    name: str,
    role: str,
    description: str,
    model_slug: str,
    provider_slug: str,
    instructions_source: str,
    custom_instructions: str,
    tool_permissions: List[str]
) -> Dict[str, Any]:
    with get_connection() as conn:
        perms_json = json.dumps(tool_permissions)
        conn.execute(
            """
            INSERT INTO agent_profiles (id, name, role, description, model_slug, provider_slug, instructions_source, custom_instructions, tool_permissions)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                role = excluded.role,
                description = excluded.description,
                model_slug = excluded.model_slug,
                provider_slug = excluded.provider_slug,
                instructions_source = excluded.instructions_source,
                custom_instructions = excluded.custom_instructions,
                tool_permissions = excluded.tool_permissions
            """,
            (agent_id, name, role, description, model_slug, provider_slug, instructions_source, custom_instructions, perms_json)
        )
        conn.commit()
        row = conn.execute("SELECT * FROM agent_profiles WHERE id = ?", (agent_id,)).fetchone()
        res = dict(row)
        res["tool_permissions"] = tool_permissions
        return res


def delete_agent_profile(agent_id: str) -> bool:
    with get_connection() as conn:
        conn.execute("DELETE FROM agent_profiles WHERE id = ?", (agent_id,))
        conn.commit()
        return True


def get_team(team_id: str = "team_default") -> Optional[Dict[str, Any]]:
    with get_connection() as conn:
        t_row = conn.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
        if not t_row:
            return None
        team = dict(t_row)
        m_rows = conn.execute(
            """
            SELECT tm.id as membership_id, tm.team_id, tm.agent_id, tm.assigned_model, tm.is_required,
                   a.name, a.role, a.description, a.model_slug, a.provider_slug, a.tool_permissions
            FROM team_members tm
            JOIN agent_profiles a ON tm.agent_id = a.id
            WHERE tm.team_id = ?
            """,
            (team_id,)
        ).fetchall()
        members = []
        for r in m_rows:
            d = dict(r)
            try:
                d["tool_permissions"] = json.loads(d["tool_permissions"])
            except Exception:
                d["tool_permissions"] = []
            members.append(d)
        team["members"] = members
        return team


def update_team(team_id: str, delegator_model: str, members: Optional[List[Dict[str, Any]]] = None):
    with get_connection() as conn:
        conn.execute("UPDATE teams SET delegator_model = ? WHERE id = ?", (delegator_model, team_id))
        if members is not None:
            conn.execute("DELETE FROM team_members WHERE team_id = ?", (team_id,))
            for m in members:
                m_id = m.get("id") or f"tm_{m['agent_id']}_{int(time.time()*1000)}"
                conn.execute(
                    "INSERT INTO team_members (id, team_id, agent_id, assigned_model, is_required) VALUES (?, ?, ?, ?, ?)",
                    (m_id, team_id, m["agent_id"], m.get("assigned_model"), m.get("is_required", 1))
                )
        conn.commit()


# ---------------- EXECUTION SESSIONS ----------------
def list_sessions(project_id: Optional[str] = None, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
    with get_connection() as conn:
        query = "SELECT * FROM execution_sessions WHERE 1=1"
        params: List[Any] = []
        if project_id:
            query += " AND project_id = ?"
            params.append(project_id)
        if user_id:
            query += " AND user_id = ?"
            params.append(user_id)
        query += " ORDER BY created_at DESC"
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]


def get_session(session_id: str) -> Optional[Dict[str, Any]]:
    with get_connection() as conn:
        s_row = conn.execute("SELECT * FROM execution_sessions WHERE id = ?", (session_id,)).fetchone()
        if not s_row:
            return None
        sess = dict(s_row)
        
        # Load tasks
        t_rows = conn.execute("SELECT * FROM session_tasks WHERE session_id = ? ORDER BY created_at ASC", (session_id,)).fetchall()
        sess["tasks"] = [dict(r) for r in t_rows]
        
        # Load approvals
        a_rows = conn.execute("SELECT * FROM server_approvals WHERE session_id = ? ORDER BY created_at ASC", (session_id,)).fetchall()
        approvals = []
        for r in a_rows:
            ad = dict(r)
            try:
                ad["details"] = json.loads(ad["details_json"])
            except Exception:
                ad["details"] = {}
            approvals.append(ad)
        sess["approvals"] = approvals

        # Load artifacts
        art_rows = conn.execute("SELECT * FROM session_artifacts WHERE session_id = ? ORDER BY created_at ASC", (session_id,)).fetchall()
        sess["artifacts"] = [dict(r) for r in art_rows]

        return sess


def create_session(
    session_id: str,
    project_id: str,
    title: str,
    mode: str = "delegator",
    delegator_model: str = "auto",
    user_id: str = "yoshi"
) -> Dict[str, Any]:
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO execution_sessions (id, project_id, user_id, title, mode, status, delegator_model)
            VALUES (?, ?, ?, ?, ?, 'READY', ?)
            """,
            (session_id, project_id, user_id or "yoshi", title, mode, delegator_model)
        )
        conn.commit()
        return get_session(session_id) or {}


def update_session_status(session_id: str, status: str, draft_prompt: Optional[str] = None):
    with get_connection() as conn:
        if draft_prompt is not None:
            conn.execute(
                "UPDATE execution_sessions SET status = ?, draft_prompt = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (status, draft_prompt, session_id)
            )
        else:
            conn.execute(
                "UPDATE execution_sessions SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (status, session_id)
            )
        conn.commit()


# ---------------- TASKS, APPROVALS & ARTIFACTS ----------------
def create_session_task(
    task_id: str,
    session_id: str,
    title: str,
    prompt: str,
    assigned_agent_id: Optional[str] = None,
    assigned_model: Optional[str] = None,
    status: str = "RUNNING",
    parent_task_id: Optional[str] = None
) -> Dict[str, Any]:
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_tasks (id, session_id, parent_task_id, assigned_agent_id, assigned_model, title, prompt, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (task_id, session_id, parent_task_id, assigned_agent_id, assigned_model, title, prompt, status)
        )
        conn.commit()
        row = conn.execute("SELECT * FROM session_tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else {}


def update_session_task(
    task_id: str,
    status: str,
    result_text: Optional[str] = None,
    error_message: Optional[str] = None,
    latency_ms: int = 0
):
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE session_tasks
            SET status = ?, result_text = COALESCE(?, result_text), error_message = COALESCE(?, error_message),
                latency_ms = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (status, result_text, error_message, latency_ms, task_id)
        )
        conn.commit()


def create_server_approval(
    approval_id: str,
    session_id: str,
    task_id: str,
    initiator_agent: str,
    action_name: str,
    target_scope: str,
    details: Dict[str, Any],
    is_external_egress: bool = False
) -> Dict[str, Any]:
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO server_approvals (id, session_id, task_id, initiator_agent, action_name, target_scope, details_json, is_external_egress, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING')
            """,
            (approval_id, session_id, task_id, initiator_agent, action_name, target_scope, json.dumps(details), 1 if is_external_egress else 0)
        )
        conn.commit()
        row = conn.execute("SELECT * FROM server_approvals WHERE id = ?", (approval_id,)).fetchone()
        return dict(row) if row else {}


def decide_server_approval(approval_id: str, decision: str) -> Optional[Dict[str, Any]]:
    # decision: 'APPROVED' or 'REJECTED'
    with get_connection() as conn:
        conn.execute(
            "UPDATE server_approvals SET status = ?, decided_at = CURRENT_TIMESTAMP WHERE id = ?",
            (decision.upper(), approval_id)
        )
        conn.commit()
        row = conn.execute("SELECT * FROM server_approvals WHERE id = ?", (approval_id,)).fetchone()
        return dict(row) if row else None


def add_session_artifact(
    artifact_id: str,
    session_id: str,
    name: str,
    artifact_type: str,
    content: str,
    task_id: Optional[str] = None
) -> Dict[str, Any]:
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_artifacts (id, session_id, task_id, name, artifact_type, content)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (artifact_id, session_id, task_id, name, artifact_type, content)
        )
        conn.commit()
        row = conn.execute("SELECT * FROM session_artifacts WHERE id = ?", (artifact_id,)).fetchone()
        return dict(row) if row else {}


# ---------------- SETTINGS & SUBSCRIPTIONS ----------------
def get_user_settings(user_id: str = "yoshi") -> Dict[str, Any]:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM user_settings WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            conn.execute("INSERT INTO user_settings (user_id, language, theme) VALUES (?, 'ru', 'dark')", (user_id,))
            conn.commit()
            return {"user_id": user_id, "language": "ru", "theme": "dark", "routing_fallback_policy": "SAME_PROVIDER_FALLBACK"}
        return dict(row)


def update_user_settings(user_id: str = "yoshi", language: str = "ru", theme: str = "dark", routing_fallback_policy: str = "SAME_PROVIDER_FALLBACK") -> Dict[str, Any]:
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO user_settings (user_id, language, theme, routing_fallback_policy)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                language = excluded.language,
                theme = excluded.theme,
                routing_fallback_policy = excluded.routing_fallback_policy,
                updated_at = CURRENT_TIMESTAMP
            """,
            (user_id, language, theme, routing_fallback_policy)
        )
        conn.commit()
        return get_user_settings(user_id)


def get_subscription_status(user_id: str = "yoshi") -> Dict[str, Any]:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM subscriptions WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            return {
                "tier": "FREE",
                "status": "REQUIRES_OWNER_CONFIG",
                "explanation": "Лимиты и правила использования публикуются в условиях тарифа до начала оплаты. Никаких автоматических списаний из интерфейса. Платёжный шлюз требует настройки конфигурации владельца.",
                "checkout_available": False
            }
        res = dict(row)
        res["checkout_available"] = False
        res["explanation"] = "Лимиты и правила использования публикуются в условиях тарифа до начала оплаты. Никаких автоматических списаний из интерфейса. Платёжный шлюз требует настройки конфигурации владельца."
        return res


# Initialize on import
init_db()
